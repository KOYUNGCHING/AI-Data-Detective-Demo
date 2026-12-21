"""Cases, steps, hypotheses, progress and the single next action (spec §8, Epic B)."""
from __future__ import annotations

import shutil
from typing import Any

from sqlalchemy import func, select

from ..core.errors import AppError, not_found
from ..core.responses import new_id
from ..core.scope import current_user_id, current_workspace_id
from ..data_engine import loader
from ..storage import datasets as svc
from ..storage.db import (
    AnalysisRun,
    Case,
    CaseStep,
    Dataset,
    DatasetVersion,
    EvidenceItem,
    Experiment,
    Report,
    RiskFinding,
    session_scope,
    utcnow,
)
from ..storage.scope import get_scoped
from .templates import SAMPLES_DIR, TEMPLATES

CASE_TYPES = ("clean", "explore", "hypothesis", "predict", "cluster", "anomaly", "custom")
STEP_STATUSES = ("not_started", "ready", "in_progress", "needs_attention", "completed", "skipped")
HYPOTHESIS_STATUSES = ("untested", "supported", "refuted", "inconclusive")

# (key, title, optional, page route, what to do, why it matters, done when)
STEPS: list[tuple[str, str, bool, str, str, str, str]] = [
    ("define", "定義問題", False, "case", "寫下調查問題、目標欄位與成功條件。", "問題不清楚，就無法判斷分析是否回答了它。", "調查問題已填寫"),
    ("understand", "了解資料", False, "risks", "執行一次風險掃描（含資料品質 Profiling）。", "先知道資料長什麼樣子、哪裡有問題，再決定怎麼處理。", "已完成第一次風險掃描"),
    ("quality", "處理品質問題", False, "risks", "逐項處理資料品質的錯誤與警告，或說明為什麼保留。", "髒資料會讓後面的統計與模型結果失真。", "沒有未處理的資料品質錯誤／警告"),
    ("explore", "探索重要關係", False, "/eda", "執行 Auto EDA 或 SQL，把有意義的圖表加入證據板。", "探索能產生值得驗證的假設。", "有 EDA／SQL／Python 結果或證據"),
    ("hypothesis", "驗證假設", False, "/statistics", "對每個假設跑適合的統計檢定，並記錄效果量與限制。", "圖表上的差異可能只是隨機波動。", "有統計檢定結果，且沒有未檢驗的假設"),
    ("model", "建立或比較模型", True, "/ml", "建立基準與候選模型，在驗證集上比較。", "只有預測型問題需要；其他案件可以略過。", "有完成的實驗"),
    ("trust", "檢查可信度與限制", False, "risks", "在最新結果之後重新掃描，處理錯誤並寫下限制。", "確認沒有洩漏、假設違反或不可比較的結果。", "最新掃描在所有分析之後，且沒有未處理的錯誤"),
    ("report", "產生報告", False, "reports", "建立報告、選擇證據並產生 HTML。", "把問題、證據、限制與重現資訊交付給別人。", "報告已產生"),
]
STEP_INFO = {k: {"title": t, "optional": o, "route": r, "action": a, "why": w, "done_when": d} for k, t, o, r, a, w, d in STEPS}


def _hyp(text: str) -> dict[str, Any]:
    return {"id": new_id("hyp"), "text": text.strip()[:500], "status": "untested", "evidence_ids": [], "note": ""}


# ---------------------------------------------------------------- create / read / update
def create_case(title: str, objective: str = "", case_type: str = "explore", dataset_id: str | None = None,
                version_id: str | None = None, target_column: str | None = None, focus_columns: list[str] | None = None,
                success_criteria: str = "", hypotheses: list[str] | None = None, template_id: str | None = None,
                settings: dict[str, Any] | None = None) -> dict[str, Any]:
    if case_type not in CASE_TYPES:
        raise AppError("INVALID_CASE_TYPE", f"case_type must be one of {', '.join(CASE_TYPES)}")
    vid = None
    if dataset_id:
        v = svc.get_version(dataset_id, version_id)  # scope check
        vid = v.id
        cols = {c["name"] for c in v.schema_}
        if target_column and target_column not in cols:
            raise AppError("COLUMN_NOT_FOUND", f"Target column '{target_column}' not found")
        focus_columns = [c for c in (focus_columns or []) if c in cols]
    cid = new_id("case")
    with session_scope() as s:
        s.add(Case(id=cid, workspace_id=current_workspace_id(), title=title.strip()[:200] or "未命名案件",
                   objective=objective.strip(), case_type=case_type, dataset_id=dataset_id, active_version_id=vid,
                   target_column=target_column or None, focus_columns=focus_columns or [], success_criteria=success_criteria,
                   hypotheses=[_hyp(h) for h in (hypotheses or []) if h.strip()], template_id=template_id,
                   settings={"mode": "professional", **(settings or {})}, created_by=current_user_id(), limitations=[]))
        s.flush()
        for i, (key, title_, optional, *_rest) in enumerate(STEPS):
            s.add(CaseStep(id=new_id("cst"), case_id=cid, position=i, key=key, title=title_, optional=int(optional), artifact_refs=[]))
    return get_case(cid)


def _load(s: Any, case_id: str) -> Case:
    return get_scoped(s, Case, case_id, "Case")


def case_dict(c: Case) -> dict[str, Any]:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {"id": c.id, "workspace_id": c.workspace_id, "title": c.title, "objective": c.objective, "case_type": c.case_type,
            "dataset_id": c.dataset_id, "active_version_id": c.active_version_id, "target_column": c.target_column,
            "focus_columns": c.focus_columns or [], "success_criteria": c.success_criteria, "hypotheses": c.hypotheses or [],
            "conclusion": c.conclusion, "limitations": c.limitations or [], "status": c.status, "template_id": c.template_id,
            "settings": c.settings or {}, "last_scan_at": iso(c.last_scan_at), "created_by": c.created_by,
            "created_at": iso(c.created_at), "updated_at": iso(c.updated_at)}


def list_cases(include_archived: bool = False) -> list[dict[str, Any]]:
    with session_scope() as s:
        q = select(Case).where(Case.workspace_id == current_workspace_id()).order_by(Case.updated_at.desc())
        if not include_archived:
            q = q.where(Case.status != "archived")
        cases = s.scalars(q).all()
        ids = [c.id for c in cases]
        ev = dict(s.execute(select(EvidenceItem.case_id, func.count()).where(EvidenceItem.case_id.in_(ids)).group_by(EvidenceItem.case_id)).all())
        risk_rows = s.execute(select(RiskFinding.case_id, RiskFinding.severity, func.count())
                              .where(RiskFinding.case_id.in_(ids), RiskFinding.status == "open")
                              .group_by(RiskFinding.case_id, RiskFinding.severity)).all()
        out = []
        for c in cases:
            d = case_dict(c)
            d["evidence_count"] = ev.get(c.id, 0)
            d["open_risks"] = {sev: n for cid, sev, n in risk_rows if cid == c.id}
            ds = s.get(Dataset, c.dataset_id) if c.dataset_id else None
            d["dataset_name"] = ds.name if ds else None
            out.append(d)
    for d in out:
        d["progress"] = progress(d["id"])["summary"]
    return out


def get_case(case_id: str) -> dict[str, Any]:
    with session_scope() as s:
        c = _load(s, case_id)
        d = case_dict(c)
        if c.dataset_id:
            ds = s.get(Dataset, c.dataset_id)
            v = s.get(DatasetVersion, c.active_version_id) if c.active_version_id else None
            d["dataset"] = {"id": ds.id, "name": ds.name, "active_version_id": ds.active_version_id} if ds else None
            d["version"] = ({"id": v.id, "version_number": v.version_number, "label": v.label, "row_count": v.row_count,
                             "column_count": v.column_count, "columns": [x["name"] for x in v.schema_]} if v else None)
            d["version_drift"] = bool(ds and v and ds.active_version_id != v.id)
    d.update(progress(case_id))
    return d


UPDATABLE = {"title", "objective", "case_type", "target_column", "focus_columns", "success_criteria", "conclusion",
             "limitations", "status", "settings", "hypotheses", "active_version_id", "dataset_id"}


def update_case(case_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    bad = set(patch) - UPDATABLE
    if bad:
        raise AppError("FIELD_NOT_EDITABLE", f"Cannot edit: {', '.join(sorted(bad))}")
    with session_scope() as s:
        c = _load(s, case_id)
        if "dataset_id" in patch and patch["dataset_id"] != c.dataset_id:
            v = svc.get_version(patch["dataset_id"])
            c.dataset_id, c.active_version_id = patch["dataset_id"], v.id
        if "active_version_id" in patch and patch["active_version_id"]:
            if not c.dataset_id:
                raise AppError("DATASET_REQUIRED", "Attach a dataset first")
            c.active_version_id = svc.get_version(c.dataset_id, patch["active_version_id"]).id
        if "case_type" in patch and patch["case_type"] not in CASE_TYPES:
            raise AppError("INVALID_CASE_TYPE", f"case_type must be one of {', '.join(CASE_TYPES)}")
        if "status" in patch and patch["status"] not in ("draft", "active", "completed", "archived"):
            raise AppError("INVALID_STATUS", "status must be draft, active, completed or archived")
        if "hypotheses" in patch:
            patch["hypotheses"] = _clean_hypotheses(patch["hypotheses"], c.hypotheses or [])
        if "target_column" in patch and patch["target_column"] and c.active_version_id:
            _, v = svc.get_version_by_id(c.active_version_id)
            if patch["target_column"] not in {x["name"] for x in v.schema_}:
                raise AppError("COLUMN_NOT_FOUND", f"Target column '{patch['target_column']}' not found")
        for k in ("title", "objective", "case_type", "target_column", "focus_columns", "success_criteria", "conclusion",
                  "limitations", "status", "hypotheses"):
            if k in patch:
                setattr(c, k, patch[k])
        if "settings" in patch:
            c.settings = {**(c.settings or {}), **(patch["settings"] or {})}
        c.updated_at = utcnow()
    return get_case(case_id)


def _clean_hypotheses(items: list[Any], old: list[dict[str, Any]]) -> list[dict[str, Any]]:
    known = {h["id"]: h for h in old}
    out = []
    for h in items or []:
        if isinstance(h, str):
            h = {"text": h}
        text = str(h.get("text", "")).strip()
        if not text:
            continue
        base = known.get(h.get("id")) or _hyp(text)
        status = h.get("status", base["status"])
        if status not in HYPOTHESIS_STATUSES:
            raise AppError("INVALID_HYPOTHESIS_STATUS", f"status must be one of {', '.join(HYPOTHESIS_STATUSES)}")
        out.append({**base, "text": text[:500], "status": status, "note": str(h.get("note", base.get("note", "")))[:1000],
                    "evidence_ids": list(h.get("evidence_ids", base.get("evidence_ids", [])))})
    return out


def touch(case_id: str) -> None:
    with session_scope() as s:
        c = s.get(Case, case_id)
        if c:
            c.updated_at = utcnow()


# ---------------------------------------------------------------- steps & progress
def _signals(case_id: str) -> dict[str, Any]:
    with session_scope() as s:
        c = _load(s, case_id)
        vids: list[str] = []
        if c.dataset_id:
            vids = list(s.scalars(select(DatasetVersion.id).where(DatasetVersion.dataset_id == c.dataset_id)).all())
        runs = s.scalars(select(AnalysisRun).where(AnalysisRun.dataset_version_id.in_(vids))).all() if vids else []
        exps = s.scalars(select(Experiment).where(Experiment.dataset_id == c.dataset_id)).all() if c.dataset_id else []
        ev = s.scalars(select(EvidenceItem).where(EvidenceItem.case_id == case_id)).all()
        risks = s.scalars(select(RiskFinding).where(RiskFinding.case_id == case_id, RiskFinding.status == "open")).all()
        reports = s.scalars(select(Report).where(Report.case_id == case_id)).all()
        steps = s.scalars(select(CaseStep).where(CaseStep.case_id == case_id).order_by(CaseStep.position)).all()
        latest_work = max([r.created_at for r in runs] + [e.created_at for e in exps if e.status == "completed"], default=None)
        return {
            "case": case_dict(c), "steps": [(st.key, st.manual_status, st.note, st.id) for st in steps],
            "has_eda": any(r.type == "eda" for r in runs) or any(e.source_type in ("chart", "query", "python_run") for e in ev),
            "stat_runs": sum(1 for r in runs if r.type.startswith("stat:")),
            "completed_experiments": sum(1 for e in exps if e.status == "completed"),
            "dq_open": [r.severity for r in risks if r.dimension == "data_quality" and r.severity in ("warning", "error", "blocked")],
            "errors_open": sum(1 for r in risks if r.severity in ("error", "blocked")),
            "warnings_open": sum(1 for r in risks if r.severity == "warning"),
            "rendered_report": any(r.status == "rendered" for r in reports),
            "has_report": bool(reports),
            "scan_after_work": bool(c.last_scan_at and (latest_work is None or c.last_scan_at >= latest_work)),
            "evidence": len(ev),
        }


def progress(case_id: str) -> dict[str, Any]:
    sig = _signals(case_id)
    c = sig["case"]
    hyps = c["hypotheses"]
    untested = [h for h in hyps if h["status"] == "untested"]
    auto: dict[str, str] = {
        "define": "completed" if c["objective"].strip() else "ready",
        "understand": "completed" if c["last_scan_at"] else ("ready" if c["dataset_id"] else "not_started"),
        "quality": ("not_started" if not c["last_scan_at"] else "completed" if not sig["dq_open"]
                    else "needs_attention" if "error" in sig["dq_open"] or "blocked" in sig["dq_open"] else "in_progress"),
        "explore": "completed" if sig["has_eda"] else "ready" if c["dataset_id"] else "not_started",
        "hypothesis": ("completed" if sig["stat_runs"] and not untested else "in_progress" if sig["stat_runs"] else "ready"),
        "model": "completed" if sig["completed_experiments"] else "ready",
        "trust": ("not_started" if not c["last_scan_at"] else "needs_attention" if sig["errors_open"]
                  else "completed" if sig["scan_after_work"] else "in_progress"),
        "report": "completed" if sig["rendered_report"] else "in_progress" if sig["has_report"] else "ready",
    }
    steps = []
    for key, manual, note, sid in sig["steps"]:
        info = STEP_INFO[key]
        status = manual or auto[key]
        if key == "model" and c["case_type"] not in ("predict", "cluster", "anomaly", "custom") and status == "ready" and not manual:
            status = "skipped"  # optional and irrelevant for this case type — can still be done
        steps.append({"id": sid, "key": key, "status": status, "auto_status": auto[key], "manual": manual is not None,
                      "note": note, **info})
    done = [x for x in steps if x["status"] in ("completed", "skipped")]
    nxt = next((x for x in steps if x["status"] not in ("completed", "skipped")), None)
    return {
        "steps": steps,
        "next_action": ({"step_key": nxt["key"], "title": nxt["title"], "action": nxt["action"], "why": nxt["why"],
                         "route": nxt["route"], "status": nxt["status"]} if nxt else None),
        "summary": {
            "steps_done": len(done), "steps_total": len(steps),
            "open_errors": sig["errors_open"], "open_warnings": sig["warnings_open"],
            "untested_hypotheses": len(untested), "evidence": sig["evidence"],
            "report_ready": sig["rendered_report"],
            "note": "完成度只代表流程進度，不代表結果正確；請同時看未處理的風險與未檢驗的假設。",
        },
    }


def set_step(case_id: str, step_key: str, action: str, note: str | None = None) -> dict[str, Any]:
    if action not in ("complete", "skip", "reset"):
        raise AppError("INVALID_ACTION", "action must be complete, skip or reset")
    with session_scope() as s:
        _load(s, case_id)
        st = s.scalars(select(CaseStep).where(CaseStep.case_id == case_id, CaseStep.key == step_key)).first()
        if st is None:
            raise not_found("CaseStep", step_key)
        if action == "skip" and not st.optional and not (note or "").strip():
            raise AppError("REASON_REQUIRED", "Skipping a required step needs a short reason.")
        st.manual_status = {"complete": "completed", "skip": "skipped", "reset": None}[action]
        if note is not None:
            st.note = note[:2000]
        st.updated_at = utcnow()
    touch(case_id)
    return progress(case_id)


# ---------------------------------------------------------------- templates
def create_from_template(template_id: str) -> dict[str, Any]:
    t = TEMPLATES.get(template_id)
    if t is None:
        raise not_found("CaseTemplate", template_id)
    src = SAMPLES_DIR / t.file
    if not src.is_file():
        raise AppError("TEMPLATE_DATA_MISSING", f"Sample file {t.file} is missing; regenerate it with {t.generator}", status_code=500)
    ds_id = _import_sample(src, f"{t.title}（範例）")
    return create_case(title=t.title, objective=t.objective, case_type=t.case_type, dataset_id=ds_id, target_column=t.target,
                       focus_columns=t.focus_columns, success_criteria=t.success_criteria, hypotheses=t.hypotheses,
                       template_id=t.id, settings={"learning_goals": t.learning_goals, "traps": t.traps})


def _import_sample(src: Any, name: str) -> str:
    from ..core.config import get_settings

    tmp = get_settings().tmp_dir / f"{new_id('tpl')}{src.suffix}"
    shutil.copyfile(src, tmp)  # each case gets its own copy: other workspaces are never touched
    try:
        fmt = loader.detect_format(src.name, loader.read_head(tmp, 8192))
        df, resolved = loader.load_source(tmp, fmt, loader.LoadOptions())
        ds, _ = svc.create_dataset(name, src.name, fmt, tmp, df, resolved)
    finally:
        tmp.unlink(missing_ok=True)
    return ds.id


def reset_case(case_id: str) -> dict[str, Any]:
    """Back to the initial state: original data version, untested hypotheses, no evidence / risks / reports / manual steps.
    Dataset versions and experiments stay in the professional workspace history (nothing is deleted from it)."""
    with session_scope() as s:
        c = _load(s, case_id)
        if not c.template_id:
            raise AppError("NOT_A_TEMPLATE", "Only example cases can be reset.")
        if c.dataset_id:
            first = s.scalars(select(DatasetVersion).where(DatasetVersion.dataset_id == c.dataset_id)
                              .order_by(DatasetVersion.version_number)).first()
            ds = s.get(Dataset, c.dataset_id)
            if first and ds:
                ds.active_version_id = c.active_version_id = first.id
        for model in (EvidenceItem, RiskFinding, Report):
            for row in s.scalars(select(model).where(model.case_id == case_id)).all():  # type: ignore[attr-defined]
                s.delete(row)
        for st in s.scalars(select(CaseStep).where(CaseStep.case_id == case_id)).all():
            st.manual_status, st.note, st.artifact_refs = None, "", []
        t = TEMPLATES.get(c.template_id)
        c.hypotheses = [_hyp(h) for h in (t.hypotheses if t else [])]
        c.conclusion, c.limitations, c.last_scan_at, c.status, c.updated_at = "", [], None, "active", utcnow()
    return get_case(case_id)
