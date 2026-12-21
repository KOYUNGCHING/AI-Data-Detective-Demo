"""ResourceScope service (P0-FR-002): resolve which workspace a resource belongs to and refuse anything
outside the current one.

Rules (see docs/adr/0005-schema-migration-and-scope.md):
* Root resources carry `workspace_id` directly: Dataset, Conversation, PythonScript, Job, Case, Report.
* Child resources resolve it through their parent: DatasetVersion/Experiment/FeatureSet/PythonRun/
  CleaningOperation → Dataset; AnalysisRun/Query/Chart → DatasetVersion → Dataset; AgentRun → Conversation;
  CaseStep/Evidence/RiskFinding → Case.
* Out-of-scope reads answer 404 (not 403), so the API never reveals that an ID exists elsewhere.
* `owner_id` = who is accountable (can be transferred); `created_by` = who created it (never changes).
"""
from __future__ import annotations

from typing import Any, TypeVar

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from ..core.errors import not_found
from ..core.scope import current_workspace_id
from . import db

T = TypeVar("T")

_DIRECT = (db.Dataset, db.Conversation, db.PythonScript, db.Job)
_VIA_DATASET = (db.DatasetVersion, db.Experiment, db.FeatureSet, db.PythonRun, db.CleaningOperation)
_VIA_VERSION = (db.AnalysisRun, db.QueryRecord, db.Chart)


def _extra_direct() -> tuple[type, ...]:
    return tuple(getattr(db, n) for n in ("Case", "Report", "ReportTemplate", "AutoMLStudy", "Dashboard", "Workflow", "Comment") if hasattr(db, n))


def _extra_via_case() -> tuple[type, ...]:
    return tuple(getattr(db, n) for n in ("CaseStep", "EvidenceItem", "RiskFinding") if hasattr(db, n))


def workspace_of(s: Session, obj: Any) -> str | None:
    """Workspace that owns `obj`, or None if it cannot be resolved (treated as out of scope)."""
    if obj is None:
        return None
    if isinstance(obj, _DIRECT + _extra_direct()):
        return obj.workspace_id
    if isinstance(obj, _VIA_DATASET):
        return workspace_of(s, s.get(db.Dataset, obj.dataset_id))
    if isinstance(obj, _VIA_VERSION):
        vid = getattr(obj, "dataset_version_id", None)
        return workspace_of(s, s.get(db.DatasetVersion, vid)) if vid else None
    if isinstance(obj, db.DashboardWidget):
        return workspace_of(s, s.get(db.Dashboard, obj.dashboard_id))
    if isinstance(obj, db.WorkflowRun):
        return workspace_of(s, s.get(db.Workflow, obj.workflow_id))
    if isinstance(obj, db.EvidenceRevision):
        return workspace_of(s, s.get(db.EvidenceItem, obj.evidence_id))
    if isinstance(obj, db.ReportRevision):
        return workspace_of(s, s.get(db.Report, obj.report_id))
    if isinstance(obj, db.AutoMLTrial):
        return workspace_of(s, s.get(db.AutoMLStudy, obj.study_id))
    if isinstance(obj, db.Explanation):
        return workspace_of(s, s.get(db.Experiment, obj.experiment_id))
    if isinstance(obj, db.AgentRun):
        return workspace_of(s, s.get(db.Conversation, obj.conversation_id))
    if isinstance(obj, _extra_via_case()):
        return workspace_of(s, s.get(db.Case, obj.case_id))  # type: ignore[attr-defined]
    return None


def in_scope(s: Session, obj: Any, workspace_id: str | None = None) -> bool:
    return obj is not None and workspace_of(s, obj) == (workspace_id or current_workspace_id())


def get_scoped(s: Session, model: type[T], ident: str, kind: str | None = None) -> T:
    """`s.get` that raises NOT_FOUND unless the row exists *and* belongs to the current workspace."""
    obj = s.get(model, ident)
    if not in_scope(s, obj):
        raise not_found(kind or model.__name__, ident)
    return obj  # type: ignore[return-value]


def dataset_ids() -> Select[Any]:
    return select(db.Dataset.id).where(db.Dataset.workspace_id == current_workspace_id())


def version_ids() -> Select[Any]:
    return select(db.DatasetVersion.id).where(db.DatasetVersion.dataset_id.in_(dataset_ids()))
