"""Phase 1 API — cases, evidence, risk radar, reports, preferences and the home overview (spec §21)."""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..core.errors import AppError
from ..core.responses import ok
from ..core.scope import current_user_id, current_workspace_id
from ..data_engine import cleaning as cleaning_engine
from ..data_engine.utils import to_jsonable
from ..investigation import cases, evidence, reports, risk
from ..investigation.templates import list_templates
from ..storage import datasets as svc
from ..storage.db import Case, EvidenceItem, Report, RiskFinding, UserPreference, session_scope, utcnow
from ..storage.scope import get_scoped
from .cleaning import apply_operation

router = APIRouter(tags=["investigation"])


# ---------------------------------------------------------------- cases
class CaseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    objective: str = Field("", max_length=5000)
    case_type: str = "explore"
    dataset_id: str | None = None
    version_id: str | None = None
    target_column: str | None = None
    focus_columns: list[str] = Field(default_factory=list)
    success_criteria: str = Field("", max_length=5000)
    hypotheses: list[str] = Field(default_factory=list, max_length=30)


@router.get("/case-templates")
def templates(request: Request) -> dict[str, Any]:
    return ok(request, list_templates())


@router.post("/cases")
def create_case(request: Request, body: CaseCreate) -> dict[str, Any]:
    return ok(request, cases.create_case(**body.model_dump()))


@router.get("/cases")
def list_cases(request: Request, include_archived: bool = False) -> dict[str, Any]:
    return ok(request, cases.list_cases(include_archived))


@router.post("/cases/from-template/{template_id}")
def from_template(request: Request, template_id: str) -> dict[str, Any]:
    return ok(request, cases.create_from_template(template_id))


@router.get("/cases/{case_id}")
def get_case(request: Request, case_id: str) -> dict[str, Any]:
    return ok(request, cases.get_case(case_id))


@router.patch("/cases/{case_id}")
def update_case(request: Request, case_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return ok(request, cases.update_case(case_id, body))


@router.post("/cases/{case_id}/reset")
def reset_case(request: Request, case_id: str) -> dict[str, Any]:
    return ok(request, cases.reset_case(case_id))


class StepBody(BaseModel):
    action: Literal["complete", "skip", "reset"] = "complete"
    note: str | None = Field(None, max_length=2000)


@router.post("/cases/{case_id}/steps/{step_key}/complete")
def complete_step(request: Request, case_id: str, step_key: str, body: StepBody) -> dict[str, Any]:
    return ok(request, cases.set_step(case_id, step_key, body.action, body.note))


# ---------------------------------------------------------------- evidence
class EvidenceCreate(BaseModel):
    source_type: str
    source_id: str = Field(..., min_length=1, max_length=40)
    title: str | None = Field(None, max_length=300)
    claim: str = Field("", max_length=2000)
    stance: str = "contextual"
    interpretation: str = Field("", max_length=5000)
    limitations: list[str] | None = None
    hypothesis_id: str | None = None


class EvidenceRefresh(BaseModel):
    rerun: bool = True


@router.post("/cases/{case_id}/evidence")
def add_evidence(request: Request, case_id: str, body: EvidenceCreate) -> dict[str, Any]:
    return ok(request, evidence.add_evidence(case_id, **body.model_dump()))


@router.get("/cases/{case_id}/evidence")
def list_evidence(request: Request, case_id: str) -> dict[str, Any]:
    return ok(request, evidence.list_evidence(case_id))


@router.patch("/evidence/{evidence_id}")
def update_evidence(request: Request, evidence_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return ok(request, evidence.update_evidence(evidence_id, body))


@router.delete("/evidence/{evidence_id}")
def delete_evidence(request: Request, evidence_id: str) -> dict[str, Any]:
    return ok(request, evidence.remove_evidence(evidence_id))


@router.post("/evidence/{evidence_id}/refresh")
def refresh_evidence(request: Request, evidence_id: str, body: EvidenceRefresh) -> dict[str, Any]:
    return ok(request, evidence.refresh_evidence(evidence_id, rerun=body.rerun))


@router.get("/evidence/{evidence_id}/history")
def evidence_history(request: Request, evidence_id: str) -> dict[str, Any]:
    return ok(request, evidence.evidence_history(evidence_id))


@router.get("/evidence/{evidence_id}/compare")
def compare_evidence(request: Request, evidence_id: str, old_revision: int, new_revision: int) -> dict[str, Any]:
    return ok(request, evidence.compare_revisions(evidence_id, old_revision, new_revision))


# ---------------------------------------------------------------- risks
@router.post("/cases/{case_id}/risk-scan")
def risk_scan(request: Request, case_id: str) -> dict[str, Any]:
    return ok(request, risk.scan_case(case_id))


@router.get("/cases/{case_id}/risks")
def list_risks(request: Request, case_id: str, status: str | None = None) -> dict[str, Any]:
    return ok(request, risk.list_risks(case_id, status))


class RiskAction(BaseModel):
    action: Literal["dismiss", "reopen", "resolve"]
    note: str = Field("", max_length=1000)


@router.patch("/risks/{risk_id}")
def update_risk(request: Request, risk_id: str, body: RiskAction) -> dict[str, Any]:
    return ok(request, risk.update_risk(risk_id, body.action, body.note))


class FixBody(BaseModel):
    apply: bool = False
    confirm: bool = False
    params: dict[str, Any] | None = Field(None, description="Edited parameters (e.g. a reviewed category mapping)")


@router.post("/risks/{risk_id}/fix")
def fix_risk(request: Request, risk_id: str, body: FixBody) -> dict[str, Any]:
    """Preview (default) or apply the suggested cleaning on the case's version. Applying always needs
    confirm=true — the Risk Center never changes data on its own (spec §6.2, §23)."""
    with session_scope() as s:
        r = get_scoped(s, RiskFinding, risk_id, "RiskFinding")
        c = s.get(Case, r.case_id)
        if not r.auto_fix or c is None or not c.dataset_id:
            raise AppError("NO_AUTO_FIX", "這個問題沒有可自動套用的修正，請到 Cleaning Studio 手動處理。")
        fix, case_id, ds_id, vid = dict(r.auto_fix), c.id, c.dataset_id, c.active_version_id
    params = body.params if body.params is not None else fix["params"]
    if not body.apply:
        _, df = svc.load_df(ds_id, vid)
        _, summary = cleaning_engine.run_operation(df, fix["method"], params)
        return ok(request, {"method": fix["method"], "params": params, "note": fix.get("note"), "preview": to_jsonable(summary)})
    if not body.confirm:
        raise AppError("CONFIRMATION_REQUIRED", "套用修正會建立新的資料版本，請確認後再送出（confirm=true）。", status_code=409)
    res = apply_operation(ds_id, vid, fix["method"], params, confirm=True, label=f"risk fix: {fix['method']}")
    svc.set_active_version(ds_id, res["version"]["id"])
    cases.update_case(case_id, {"active_version_id": res["version"]["id"]})
    scan = risk.scan_case(case_id)
    with session_scope() as s:
        rr = s.get(RiskFinding, risk_id)
        if rr is not None and rr.status == "resolved":
            rr.resolved_by = current_user_id()
            rr.resolution = {**(rr.resolution or {}), "operation_id": res["operation_id"], "version_id": res["version"]["id"],
                             "method": fix["method"], "note": f"已套用 {fix['method']}，重新掃描後確認解決"}
    return ok(request, {"version": res["version"], "summary": res["summary"], "scan": scan["scan"], "risks": scan["summary"]})


# ---------------------------------------------------------------- reports
class ReportCreate(BaseModel):
    case_id: str
    title: str | None = Field(None, max_length=300)
    template_id: str = Field("full", max_length=40)
    dashboard_ids: list[str] = Field(default_factory=list, max_length=20)


class ReportPatch(BaseModel):
    revision: int
    title: str | None = Field(None, max_length=300)
    sections: list[dict[str, Any]] | None = None


class ReportTemplateCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str = Field("", max_length=2000)
    sections: list[dict[str, Any]]


class ReportPublish(BaseModel):
    revision: int
    lock: bool = True


@router.get("/report-templates")
def report_templates(request: Request) -> dict[str, Any]:
    return ok(request, reports.list_templates())


@router.post("/report-templates")
def create_report_template(request: Request, body: ReportTemplateCreate) -> dict[str, Any]:
    return ok(request, reports.create_template(body.name, body.description, body.sections))


@router.delete("/report-templates/{template_id}")
def delete_report_template(request: Request, template_id: str) -> dict[str, Any]:
    return ok(request, reports.delete_template(template_id))


@router.post("/reports")
def create_report(request: Request, body: ReportCreate) -> dict[str, Any]:
    return ok(request, reports.create_report(body.case_id, body.title, body.template_id, body.dashboard_ids))


@router.get("/reports")
def list_reports(request: Request, case_id: str | None = None) -> dict[str, Any]:
    return ok(request, reports.list_reports(case_id))


@router.get("/reports/{report_id}")
def get_report(request: Request, report_id: str) -> dict[str, Any]:
    return ok(request, reports.get_report(report_id))


@router.patch("/reports/{report_id}")
def update_report(request: Request, report_id: str, body: ReportPatch) -> dict[str, Any]:
    return ok(request, reports.update_report(report_id, body.revision, body.title, body.sections))


@router.delete("/reports/{report_id}")
def delete_report(request: Request, report_id: str) -> dict[str, Any]:
    return ok(request, reports.delete_report(report_id))


@router.get("/reports/{report_id}/preview")
def preview_report(request: Request, report_id: str) -> dict[str, Any]:
    return ok(request, {"html": reports.render_html(report_id, inline_plotly=False)})


@router.post("/reports/{report_id}/render")
def render_report(request: Request, report_id: str) -> dict[str, Any]:
    return ok(request, reports.render_report(report_id))


@router.get("/reports/{report_id}/check")
def check_report(request: Request, report_id: str) -> dict[str, Any]:
    return ok(request, reports.completeness(report_id))


@router.post("/reports/{report_id}/publish")
def publish_report(request: Request, report_id: str, body: ReportPublish) -> dict[str, Any]:
    return ok(request, reports.publish_report(report_id, body.revision, body.lock))


@router.post("/reports/{report_id}/unlock")
def unlock_report(request: Request, report_id: str) -> dict[str, Any]:
    return ok(request, reports.unlock_report(report_id))


@router.get("/reports/{report_id}/revisions")
def report_revisions(request: Request, report_id: str) -> dict[str, Any]:
    return ok(request, reports.revisions(report_id))


@router.get("/reports/{report_id}/revisions/{revision}/{kind}")
def report_revision_artifact(report_id: str, revision: int, kind: Literal["html", "pdf"], download: bool = False) -> Response:
    data, media_type = reports.revision_artifact(report_id, revision, kind)
    headers = {"Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"}
    if download or kind == "pdf":
        headers["Content-Disposition"] = f'attachment; filename="{report_id}-r{revision}.{kind}"'
    return Response(content=data, media_type=media_type, headers=headers)


@router.get("/reports/{report_id}/html")
def report_html(report_id: str, download: bool = False) -> Response:
    data, title = reports.rendered_html(report_id)
    headers = {"Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"}
    if download:
        safe = "".join(ch for ch in title if ch.isalnum() or ch in " -_")[:80].strip() or report_id
        headers["Content-Disposition"] = f"attachment; filename=\"{report_id}.html\"; filename*=UTF-8''{_quote(safe)}.html"
    return Response(content=data, media_type="text/html; charset=utf-8", headers=headers)


def _quote(s: str) -> str:
    from urllib.parse import quote

    return quote(s)


@lru_cache
def _plotly_js() -> bytes:
    from plotly.offline import get_plotlyjs

    return get_plotlyjs().encode("utf-8")


@router.get("/assets/plotly.min.js", include_in_schema=False)
def plotly_js() -> Response:
    return Response(content=_plotly_js(), media_type="application/javascript", headers={"Cache-Control": "public, max-age=86400"})


# ---------------------------------------------------------------- preferences & home
PREF_KEYS = {"ui_mode": {"professional", "guided"}}


class PrefBody(BaseModel):
    value: dict[str, Any]


@router.get("/preferences")
def get_prefs(request: Request) -> dict[str, Any]:
    with session_scope() as s:
        rows = s.scalars(select(UserPreference).where(UserPreference.user_id == current_user_id())).all()
        return ok(request, {r.key: r.value for r in rows})


@router.put("/preferences/{key}")
def put_pref(request: Request, key: str, body: PrefBody) -> dict[str, Any]:
    if key not in PREF_KEYS:
        raise AppError("UNKNOWN_PREFERENCE", f"Unknown preference '{key}'")
    allowed = PREF_KEYS[key]
    if allowed and body.value.get("mode") not in allowed:
        raise AppError("INVALID_PREFERENCE", f"mode must be one of {', '.join(sorted(allowed))}")
    with session_scope() as s:
        r = s.get(UserPreference, (current_user_id(), key))
        if r is None:
            s.add(UserPreference(user_id=current_user_id(), key=key, value=body.value, updated_at=utcnow()))
        else:
            r.value, r.updated_at = body.value, utcnow()
    return ok(request, {key: body.value})


@router.get("/home")
def home(request: Request) -> dict[str, Any]:
    """Professional home (spec §22.1): recent cases, open risks, recent evidence and reports."""
    recent = cases.list_cases()[:6]
    with session_scope() as s:
        case_ids = list(s.scalars(select(Case.id).where(Case.workspace_id == current_workspace_id())).all())
        titles = dict(s.execute(select(Case.id, Case.title).where(Case.id.in_(case_ids))).all())
        rs = s.scalars(select(RiskFinding).where(RiskFinding.case_id.in_(case_ids), RiskFinding.status == "open")).all()
        rs = sorted(rs, key=lambda r: (risk.SEVERITY_ORDER.get(r.severity, 9), -r.last_seen_at.timestamp()))[:8]
        ev = s.scalars(select(EvidenceItem).where(EvidenceItem.case_id.in_(case_ids)).order_by(EvidenceItem.created_at.desc()).limit(6)).all()
        reps = s.scalars(select(Report).where(Report.workspace_id == current_workspace_id()).order_by(Report.updated_at.desc()).limit(5)).all()
        return ok(request, {
            "cases": recent,
            "open_risks": [{**risk.risk_dict(r), "case_title": titles.get(r.case_id)} for r in rs],
            "recent_evidence": [{"id": e.id, "case_id": e.case_id, "case_title": titles.get(e.case_id), "title": e.title,
                                 "stance": e.stance, "source_type": e.source_type, "created_at": e.created_at.isoformat()} for e in ev],
            "reports": [{**reports.report_dict(r), "case_title": titles.get(r.case_id)} for r in reps],
        })
