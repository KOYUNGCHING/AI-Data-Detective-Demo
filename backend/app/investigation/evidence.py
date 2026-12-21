"""Evidence board (spec §10, Epic C1–C3).

An evidence item *points at* a tool result (chart, statistics run, SQL query, Python run, experiment,
feature set, risk finding, agent run, profile) and keeps a small snapshot of it, so a report can still be
rendered if the source is later deleted (tombstone) and so a reader sees which data version it came from.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select

from ..core.config import get_settings
from ..core.errors import AppError, not_found
from ..core.responses import new_id
from ..core.scope import current_user_id
from ..data_engine.profiling import profile_dataframe
from ..data_engine.sql_engine import execute_sql, view_name_for
from ..data_engine.utils import to_jsonable
from ..storage import datasets as svc
from ..storage import files
from ..storage.db import (
    AgentRun,
    AgentToolCall,
    AnalysisRun,
    Case,
    Chart,
    Dataset,
    DatasetVersion,
    EvidenceItem,
    EvidenceRevision,
    Experiment,
    FeatureSet,
    PythonRun,
    QueryRecord,
    RiskFinding,
    session_scope,
    utcnow,
)
from ..storage.scope import get_scoped, in_scope
from .cases import touch

SOURCE_TYPES = ("chart", "analysis_run", "query", "python_run", "experiment", "feature_set", "risk_finding", "agent_run", "profile")
STANCES = ("supports", "contradicts", "contextual", "inconclusive")
MAX_SPEC_BYTES = 400_000
CAUSAL_CAVEAT = "相關或差異不代表因果；可能有其他未控制的變數。"


def _rows(columns: list[str], rows: list[list[Any]], limit: int = 20) -> dict[str, Any]:
    return {"columns": columns, "rows": to_jsonable([list(r) for r in rows[:limit]]), "total_rows": len(rows)}


# ---------------------------------------------------------------- snapshot builders
def _snap_chart(s: Any, sid: str) -> tuple[dict[str, Any], str | None, list[str], dict[str, Any]]:
    c = get_scoped(s, Chart, sid, "Chart")
    spec = c.spec or {}
    too_big = len(json.dumps(spec, default=str)) > MAX_SPEC_BYTES
    snap = {"kind": "chart", "title": c.title, "chart_kind": c.source_kind, "spec": None if too_big else spec,
            "spec_dropped": too_big, "source_kind": c.source_kind, "source_artifact_id": c.source_artifact_id}
    lim = ["圖表可能來自抽樣資料，數值以原始分析為準。"] if c.source_kind == "eda" else []
    route = {"eda": ("/eda", {"run": c.source_artifact_id}), "experiment": ("/ml", {"experiment": c.source_artifact_id}),
             "comparison": ("/ml", {}), "python": ("/python", {"run": c.source_artifact_id}),
             "statistics": ("/statistics", {"run": c.source_artifact_id}), "explanation": ("/ml", {})}.get(c.source_kind, ("/eda", {}))
    return snap, c.dataset_version_id, lim + [CAUSAL_CAVEAT], {"route": route[0], "query": route[1]}


def _snap_analysis(s: Any, sid: str) -> tuple[dict[str, Any], str | None, list[str], dict[str, Any]]:
    r = get_scoped(s, AnalysisRun, sid, "AnalysisRun")
    res = r.result or {}
    if r.type.startswith("stat:"):
        keep = ("method", "variables", "sample_size", "test_statistic", "p_value", "effect_size", "confidence_interval",
                "interpretation", "limitations", "warning", "alternatives", "formula", "df", "missing_handling", "robust_se", "omnibus")
        snap = {"kind": "statistics", "test": r.type[5:], **{k: res.get(k) for k in keep if k in res},
                "assumptions": [{"name": a.get("name"), "passed": a.get("passed"), "detail": a.get("detail")} for a in res.get("assumptions", [])],
                "coefficients": (res.get("coefficients") or [])[:20], "chart_ids": list(r.artifact_ids or [])[:3]}
        if res.get("post_hoc"):
            ph = res["post_hoc"]
            snap["post_hoc"] = {**{k: ph.get(k) for k in ("method", "adjustment", "run", "skipped_reason")}, "pairs": (ph.get("pairs") or [])[:30]}
        lim = [str(x) for x in (res.get("limitations") or [])[:3]] or [CAUSAL_CAVEAT]
        if any(a.get("passed") is False for a in res.get("assumptions", [])):
            lim.insert(0, "有檢定假設未通過，請參考穩健性檢查。")
        return snap, r.dataset_version_id, lim, {"route": "/statistics", "query": {"run": r.id}}
    snap = {"kind": "eda", "summary": {k: res.get(k) for k in ("rows", "columns", "sample_size", "notes") if k in res},
            "top_correlations": ((res.get("correlations") or {}).get("top_pairs") or [])[:8], "chart_ids": list(r.artifact_ids or [])[:12]}
    return snap, r.dataset_version_id, ["EDA 是探索，不是驗證；值得注意的模式需要再檢定。"], {"route": "/eda", "query": {"run": r.id}}


def _snap_query(s: Any, sid: str) -> tuple[dict[str, Any], str | None, list[str], dict[str, Any]]:
    q = get_scoped(s, QueryRecord, sid, "Query")
    ds, v = svc.get_version_by_id(q.dataset_version_id)
    snap: dict[str, Any] = {"kind": "sql", "sql": q.sql, "name": q.name, "status": q.status}
    try:  # re-run read-only on the same immutable version to keep a small, reproducible result table
        st = get_settings()
        df = files.read_version(v.id)
        res = execute_sql(q.sql, {"data": df, view_name_for(ds.name): df}, row_limit=200,
                          timeout_s=st.sql_timeout_s, memory_limit=st.sql_memory_limit)
        snap["result"] = _rows([c["name"] for c in res.columns], res.rows)
        snap["truncated"] = res.truncated
    except AppError as e:
        snap["error"] = e.message
    return snap, v.id, ["查詢結果只反映這個資料版本；SQL 彙整不含統計檢定。"], {"route": "/sql", "query": {"query": q.id}}


def _snap_python(s: Any, sid: str) -> tuple[dict[str, Any], str | None, list[str], dict[str, Any]]:
    r = get_scoped(s, PythonRun, sid, "PythonRun")
    res = r.result or {}
    snap = {"kind": "python", "code": r.code[:4000], "status": r.status, "stdout": str(res.get("stdout") or "")[:3000],
            "chart_ids": list(r.chart_ids or [])[:8], "error": ((res.get("error") or {}) or {}).get("message")}
    return snap, r.dataset_version_id, ["自訂程式的結果需要讀者檢查程式碼本身。"], {"route": "/python", "query": {"run": r.id}}


def _snap_experiment(s: Any, sid: str) -> tuple[dict[str, Any], str | None, list[str], dict[str, Any]]:
    e = get_scoped(s, Experiment, sid, "Experiment")
    m = e.metrics or {}
    cfg = e.config or {}
    snap = {"kind": "experiment", "name": e.name, "model_id": e.model_id, "task_type": e.task_type, "status": e.status,
            "target": cfg.get("target"), "features": cfg.get("features", [])[:40], "split": cfg.get("split"),
            "primary_metric": cfg.get("primary_metric"), "validation": m.get("validation") or m.get("unsupervised"),
            "baseline": m.get("baseline"), "test": m.get("test"),
            "warnings": [{"code": w.get("code"), "severity": w.get("severity"), "message": w.get("message")} for w in (e.warnings or [])][:10],
            "chart_ids": list(e.chart_ids or [])[:6], "seed": cfg.get("seed")}
    lim = ["特徵重要性描述模型行為，不是因果效果。"]
    if not m.get("test"):
        lim.insert(0, "指標來自驗證集，尚未在最終測試集確認。")
    return snap, e.dataset_version_id, lim, {"route": "/ml", "query": {"experiment": e.id}}


def _snap_feature_set(s: Any, sid: str) -> tuple[dict[str, Any], str | None, list[str], dict[str, Any]]:
    f = get_scoped(s, FeatureSet, sid, "FeatureSet")
    snap = {"kind": "feature_set", "name": f.name, "version": f.version, "target": f.target, "outputs": (f.output_columns or [])[:40],
            "validation": {k: (f.validation or {}).get(k) for k in ("ok", "errors", "warnings", "summary") if k in (f.validation or {})}}
    return snap, f.base_version_id, ["特徵在訓練時於每個 fold 內重新擬合；這裡只記錄定義。"], {"route": "/features", "query": {"feature_set": f.id}}


def _snap_risk(s: Any, sid: str) -> tuple[dict[str, Any], str | None, list[str], dict[str, Any]]:
    r = get_scoped(s, RiskFinding, sid, "RiskFinding")
    snap = {"kind": "risk", "check_code": r.check_code, "dimension": r.dimension, "severity": r.severity, "title": r.title,
            "why": r.why, "recommendation": r.recommendation, "status": r.status, "scope": r.scope}
    return snap, (r.scope or {}).get("dataset_version_id"), [], {"route": "risks", "query": {"finding": r.id}}


def _snap_agent(s: Any, sid: str) -> tuple[dict[str, Any], str | None, list[str], dict[str, Any]]:
    r = get_scoped(s, AgentRun, sid, "AgentRun")
    tools = s.scalars(select(AgentToolCall).where(AgentToolCall.run_id == sid, AgentToolCall.status == "completed")).all()
    if not tools:  # spec §10.1: an agent conclusion must be tied to tool evidence
        raise AppError("AGENT_EVIDENCE_UNGROUNDED", "這次 Agent 回答沒有任何完成的工具呼叫，無法作為證據。請改加入它引用的圖表或檢定結果。")
    snap = {"kind": "agent", "question": r.user_message[:2000], "answer": str((r.outcome or {}).get("text", ""))[:6000],
            "tools": [{"tool": t.tool, "summary": t.output_summary} for t in tools][:12], "model": f"{r.model_provider}/{r.model_name}"}
    return snap, r.dataset_version_id, ["Agent 的文字是對工具結果的解讀，數字以下方工具輸出為準。"], {"route": "/", "query": {"agent": "open", "conversation": r.conversation_id}}


def _snap_profile(s: Any, sid: str) -> tuple[dict[str, Any], str | None, list[str], dict[str, Any]]:
    v = get_scoped(s, DatasetVersion, sid, "DatasetVersion")
    prof = profile_dataframe(files.read_version(v.id), v.semantic_overrides or {})
    issues = [{"check": i["check"], "severity": i["severity"], "column": i["column"], "message": i.get("message_zh") or i["message"]} for i in prof["quality_issues"]]
    snap = {"kind": "profile", "rows": prof["row_count"], "columns": prof["column_count"], "missing_rate": prof["missing_rate"],
            "duplicate_rows": prof["duplicate_rows"], "issues": issues[:25], "issue_count": len(issues)}
    return snap, v.id, [], {"route": "/profile", "query": {}}


BUILDERS = {"chart": _snap_chart, "analysis_run": _snap_analysis, "query": _snap_query, "python_run": _snap_python,
            "experiment": _snap_experiment, "feature_set": _snap_feature_set, "risk_finding": _snap_risk,
            "agent_run": _snap_agent, "profile": _snap_profile}
MODELS = {"chart": Chart, "analysis_run": AnalysisRun, "query": QueryRecord, "python_run": PythonRun, "experiment": Experiment,
          "feature_set": FeatureSet, "risk_finding": RiskFinding, "agent_run": AgentRun, "profile": DatasetVersion}


def default_title(snap: dict[str, Any]) -> str:
    k = snap.get("kind")
    if k == "statistics":
        return f"{snap.get('method') or snap.get('test')}：{', '.join(str(v) for v in (snap.get('variables') or {}).values() if v)}"[:200]
    if k == "experiment":
        return f"實驗 {snap.get('name')}"
    if k == "sql":
        return snap.get("name") or "SQL 查詢結果"
    if k == "risk":
        return snap.get("title") or "風險發現"
    if k == "agent":
        return "Agent 回答：" + snap.get("question", "")[:60]
    if k == "profile":
        return f"資料概況：{snap.get('rows')} 列 × {snap.get('columns')} 欄"
    return snap.get("title") or {"python": "Python 輸出", "eda": "EDA 結果", "feature_set": f"特徵集 {snap.get('name')}"}.get(k or "", "證據")


# ---------------------------------------------------------------- CRUD
def add_evidence(case_id: str, source_type: str, source_id: str, title: str | None = None, claim: str = "",
                 stance: str = "contextual", interpretation: str = "", limitations: list[str] | None = None,
                 hypothesis_id: str | None = None) -> dict[str, Any]:
    if source_type not in BUILDERS:
        raise AppError("INVALID_SOURCE_TYPE", f"source_type must be one of {', '.join(SOURCE_TYPES)}")
    if stance not in STANCES:
        raise AppError("INVALID_STANCE", f"stance must be one of {', '.join(STANCES)}")
    with session_scope() as s:
        c = get_scoped(s, Case, case_id, "Case")
        duplicate = s.scalars(select(EvidenceItem).where(EvidenceItem.case_id == case_id,
                                                         EvidenceItem.source_type == source_type,
                                                         EvidenceItem.source_id == source_id)).first()
        if duplicate:
            raise AppError("EVIDENCE_DUPLICATE", "同一個來源已經在這個案件的證據板中。", status_code=409,
                           details={"evidence_id": duplicate.id})
        snap, vid, lim, link = BUILDERS[source_type](s, source_id)
        if vid and c.dataset_id:
            v = s.get(DatasetVersion, vid)
            if v is None or v.dataset_id != c.dataset_id:
                raise AppError("EVIDENCE_OTHER_DATASET", "這個結果來自另一個資料集，不能加入此案件。", details={"dataset_version_id": vid})
        if hypothesis_id and hypothesis_id not in {h["id"] for h in c.hypotheses or []}:
            raise not_found("Hypothesis", hypothesis_id)
        pos = (s.scalar(select(func.max(EvidenceItem.position)).where(EvidenceItem.case_id == case_id)) or 0) + 1
        eid = new_id("ev")
        snapshot = {**to_jsonable(snap), "link": link}
        s.add(EvidenceItem(id=eid, case_id=case_id, title=(title or default_title(snap))[:300], claim=claim[:2000], stance=stance,
                           source_type=source_type, source_id=source_id, dataset_version_id=vid, snapshot=snapshot,
                           interpretation=interpretation[:5000], limitations=limitations if limitations is not None else lim[:3],
                           hypothesis_id=hypothesis_id, position=pos, created_by=current_user_id()))
        s.add(EvidenceRevision(id=new_id("evr"), evidence_id=eid, revision=1, source_type=source_type, source_id=source_id,
                               dataset_version_id=vid, snapshot=snapshot, change_summary={"kind": "created"},
                               created_by=current_user_id()))
        if hypothesis_id:
            c.hypotheses = [{**h, "evidence_ids": [*h.get("evidence_ids", []), eid]} if h["id"] == hypothesis_id else h for h in c.hypotheses]
    touch(case_id)
    return get_evidence(eid)


def evidence_dict(s: Any, e: EvidenceItem, case: Case | None = None) -> dict[str, Any]:
    case = case or s.get(Case, e.case_id)
    src = s.get(MODELS[e.source_type], e.source_id)
    source_status = "available" if src is not None and in_scope(s, src) else "deleted"
    version_status, version_number = None, None
    if e.dataset_version_id:
        v = s.get(DatasetVersion, e.dataset_version_id)
        version_number = v.version_number if v else None
        ds = s.get(Dataset, v.dataset_id) if v else None
        current = case.active_version_id if case else (ds.active_version_id if ds else None)
        version_status = "missing" if v is None else "current" if e.dataset_version_id == current else "older_version"
    return {"id": e.id, "case_id": e.case_id, "title": e.title, "claim": e.claim, "stance": e.stance, "source_type": e.source_type,
            "source_id": e.source_id, "dataset_version_id": e.dataset_version_id, "version_number": version_number,
            "version_status": version_status, "stale": version_status in ("older_version", "missing"),
            "source_status": source_status, "snapshot": e.snapshot,
            "interpretation": e.interpretation, "limitations": e.limitations or [], "hypothesis_id": e.hypothesis_id,
            "position": e.position, "created_by": e.created_by, "created_at": e.created_at.isoformat(), "updated_at": e.updated_at.isoformat()}


def get_evidence(eid: str) -> dict[str, Any]:
    with session_scope() as s:
        return evidence_dict(s, get_scoped(s, EvidenceItem, eid, "Evidence"))


def list_evidence(case_id: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        c = get_scoped(s, Case, case_id, "Case")
        rows = s.scalars(select(EvidenceItem).where(EvidenceItem.case_id == case_id).order_by(EvidenceItem.position)).all()
        return [evidence_dict(s, e, c) for e in rows]


EDITABLE = {"title", "claim", "stance", "interpretation", "limitations", "position", "hypothesis_id"}


def update_evidence(eid: str, patch: dict[str, Any]) -> dict[str, Any]:
    bad = set(patch) - EDITABLE
    if bad:
        raise AppError("FIELD_NOT_EDITABLE", f"Cannot edit: {', '.join(sorted(bad))}")
    if "stance" in patch and patch["stance"] not in STANCES:
        raise AppError("INVALID_STANCE", f"stance must be one of {', '.join(STANCES)}")
    with session_scope() as s:
        e = get_scoped(s, EvidenceItem, eid, "Evidence")
        c = s.get(Case, e.case_id)
        if "hypothesis_id" in patch and c is not None:
            hid = patch["hypothesis_id"]
            if hid and hid not in {h["id"] for h in c.hypotheses or []}:
                raise not_found("Hypothesis", hid)
            c.hypotheses = [{**h, "evidence_ids": [x for x in h.get("evidence_ids", []) if x != eid] + ([eid] if h["id"] == hid else [])}
                            for h in c.hypotheses or []]
        for k, v in patch.items():
            if k == "limitations":
                v = [str(x)[:500] for x in (v or []) if str(x).strip()][:10]
            setattr(e, k, v)
        e.updated_at = utcnow()
        case_id = e.case_id
    touch(case_id)
    return get_evidence(eid)


def remove_evidence(eid: str) -> dict[str, Any]:
    """Removes the item from the board only; the source artifact is untouched (spec §21)."""
    with session_scope() as s:
        e = get_scoped(s, EvidenceItem, eid, "Evidence")
        c = s.get(Case, e.case_id)
        if c is not None:
            c.hypotheses = [{**h, "evidence_ids": [x for x in h.get("evidence_ids", []) if x != eid]} for h in c.hypotheses or []]
        case_id = e.case_id
        s.delete(e)
    touch(case_id)
    return {"deleted": eid, "source_kept": True}


# ---------------------------------------------------------------- refresh and immutable history
def _flat(value: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            if key != "link":
                out.update(_flat(item, f"{prefix}.{key}" if prefix else key))
    else:
        out[prefix] = value
    return out


def _difference(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    a, b = _flat(old), _flat(new)
    changed = [{"path": k, "old": a.get(k), "new": b.get(k)} for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]
    return {"changed_count": len(changed), "changes": to_jsonable(changed[:100]), "truncated": len(changed) > 100}


def _rerun_analysis(source_id: str, dataset_id: str, version_id: str) -> str:
    from ..data_engine import statistics
    from ..data_engine.eda import run_eda
    from ..storage.charts import save_charts

    with session_scope() as s:
        old = get_scoped(s, AnalysisRun, source_id, "AnalysisRun")
        run_type, params = old.type, dict(old.params or {})
    v, df = svc.load_df(dataset_id, version_id)
    aid = new_id("an")
    if run_type.startswith("stat:"):
        result = to_jsonable(statistics.run_test(df, run_type[5:], params.get("params") or {}))
        charts = save_charts("statistics", aid, version_id, result.pop("charts", None) or [])
    elif run_type == "eda":
        result = run_eda(df, v.semantic_overrides, params.get("columns"), params.get("target"),
                         sample_size=get_settings().eda_sample_size,
                         max_charts=params.get("max_charts") or get_settings().eda_max_charts)
        charts = save_charts("eda", aid, version_id, result.pop("charts"))
        result = to_jsonable(result)
    else:
        raise AppError("EVIDENCE_NOT_RERUNNABLE", f"分析類型 {run_type} 尚不支援一鍵重跑。", status_code=409)
    with session_scope() as s:
        s.add(AnalysisRun(id=aid, dataset_version_id=version_id, type=run_type,
                          params={**params, "dataset_id": dataset_id, "refreshed_from": source_id},
                          result=result, artifact_ids=[c["id"] for c in charts]))
    return aid


def _rerun_source(source_type: str, source_id: str, dataset_id: str, version_id: str) -> tuple[str, str]:
    """Create a fresh source against the case's active version."""
    if source_type == "profile":
        return "profile", version_id
    if source_type == "analysis_run":
        return source_type, _rerun_analysis(source_id, dataset_id, version_id)
    if source_type == "chart":
        with session_scope() as s:
            chart = get_scoped(s, Chart, source_id, "Chart")
            kind, parent = chart.source_kind, chart.source_artifact_id
        if kind not in ("statistics", "eda"):
            raise AppError("EVIDENCE_NOT_RERUNNABLE", "這張圖不是可重跑的統計或 EDA 分析來源。", status_code=409)
        aid = _rerun_analysis(parent, dataset_id, version_id)
        with session_scope() as s:
            run = s.get(AnalysisRun, aid)
            if not run or not run.artifact_ids:
                raise AppError("EVIDENCE_RERUN_EMPTY", "重新分析後沒有產生圖表。", status_code=409)
            return "chart", str(run.artifact_ids[0])
    if source_type == "query":
        with session_scope() as s:
            old = get_scoped(s, QueryRecord, source_id, "Query")
            sql, name = old.sql, old.name
        st = get_settings()
        ds, frame = svc.get_dataset(dataset_id), files.read_version(version_id)
        result = execute_sql(sql, {"data": frame, view_name_for(ds.name): frame}, st.sql_row_limit, st.sql_timeout_s, st.sql_memory_limit)
        qid = new_id("q")
        with session_scope() as s:
            s.add(QueryRecord(id=qid, dataset_version_id=version_id, sql=sql, name=name, saved=1, status="completed",
                              row_count=result.row_count, elapsed_ms=result.elapsed_ms))
        return "query", qid
    if source_type == "python_run":
        from ..api.python import run_code

        with session_scope() as s:
            code = get_scoped(s, PythonRun, source_id, "PythonRun").code
        result = run_code(dataset_id, version_id, code)
        if result.get("status") != "completed":
            raise AppError("EVIDENCE_RERUN_FAILED", ((result.get("error") or {}).get("message") or "Python 重跑失敗"), status_code=409)
        return "python_run", result["run_id"]
    if source_type == "feature_set":
        from ..feature_engineering import registry

        with session_scope() as s:
            old = get_scoped(s, FeatureSet, source_id, "FeatureSet")
            name, specs, target, desc = old.name, old.specs, old.target, old.description
            acknowledged = bool((old.validation or {}).get("acknowledged"))
        made = registry.create_feature_set(dataset_id, version_id, f"{name} · refresh", specs, target=target,
                                           description=desc, acknowledge_leakage=acknowledged, created_by=current_user_id())
        return "feature_set", made["id"]
    if source_type == "experiment":
        from ..api.ml import ExperimentCreate, SplitSpec, create_experiment_core, run_experiment_core

        with session_scope() as s:
            old = get_scoped(s, Experiment, source_id, "Experiment")
            cfg, model_id, name, fsid = dict(old.config or {}), old.model_id, old.name, old.feature_set_id
        made = create_experiment_core(ExperimentCreate(name=f"{name} · refresh", dataset_id=dataset_id, version_id=version_id,
                                                        task_type=cfg["task_type"], target=cfg.get("target"), features=cfg.get("features"),
                                                        feature_set_id=fsid, model_id=model_id, params=cfg.get("params") or {},
                                                        split=SplitSpec(**(cfg.get("split") or {})), primary_metric=cfg.get("primary_metric"),
                                                        seed=int(cfg.get("seed") or 42), acknowledge_leakage=bool(cfg.get("acknowledge_leakage"))))
        run_experiment_core(made["id"])
        return "experiment", made["id"]
    raise AppError("EVIDENCE_NOT_RERUNNABLE", "這個來源需要人工判斷，不能安全地自動重跑。", status_code=409)


def refresh_evidence(eid: str, *, rerun: bool = True) -> dict[str, Any]:
    with session_scope() as s:
        e = get_scoped(s, EvidenceItem, eid, "Evidence")
        c = s.get(Case, e.case_id)
        if c is None or not c.dataset_id or not c.active_version_id:
            raise AppError("CASE_DATASET_REQUIRED", "案件需要有效的資料集與目前版本才能更新證據。")
        source_type, source_id = e.source_type, e.source_id
        dataset_id, version_id, case_id = c.dataset_id, c.active_version_id, c.id
    if rerun:
        source_type, source_id = _rerun_source(source_type, source_id, dataset_id, version_id)
    with session_scope() as s:
        e = get_scoped(s, EvidenceItem, eid, "Evidence")
        duplicate = s.scalars(select(EvidenceItem).where(EvidenceItem.case_id == e.case_id,
                                                         EvidenceItem.source_type == source_type,
                                                         EvidenceItem.source_id == source_id,
                                                         EvidenceItem.id != eid)).first()
        if duplicate:
            raise AppError("EVIDENCE_DUPLICATE", "重新執行的來源已經存在於證據板，未覆寫目前證據。", status_code=409,
                           details={"evidence_id": duplicate.id})
        snap, vid, lim, link = BUILDERS[source_type](s, source_id)
        new_snapshot = {**to_jsonable(snap), "link": link}
        diff = _difference(e.snapshot or {}, new_snapshot)
        latest = s.scalar(select(func.max(EvidenceRevision.revision)).where(EvidenceRevision.evidence_id == eid)) or 0
        if latest == 0:  # evidence created before migration 0006: preserve its current state before replacing it
            s.add(EvidenceRevision(id=new_id("evr"), evidence_id=eid, revision=1, source_type=e.source_type,
                                   source_id=e.source_id, dataset_version_id=e.dataset_version_id, snapshot=e.snapshot or {},
                                   change_summary={"kind": "backfilled_before_refresh"}, created_by=current_user_id()))
            latest = 1
        revision = latest + 1
        s.add(EvidenceRevision(id=new_id("evr"), evidence_id=eid, revision=revision, source_type=source_type,
                               source_id=source_id, dataset_version_id=vid, snapshot=new_snapshot,
                               change_summary=diff, created_by=current_user_id()))
        e.source_type, e.source_id, e.dataset_version_id, e.snapshot = source_type, source_id, vid, new_snapshot
        if not e.limitations:
            e.limitations = lim[:3]
        e.updated_at = utcnow()
    touch(case_id)
    return {"evidence": get_evidence(eid), "comparison": diff, "revision": revision}


def evidence_history(eid: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        get_scoped(s, EvidenceItem, eid, "Evidence")
        rows = s.scalars(select(EvidenceRevision).where(EvidenceRevision.evidence_id == eid)
                         .order_by(EvidenceRevision.revision.desc())).all()
        return [{"id": x.id, "revision": x.revision, "source_type": x.source_type, "source_id": x.source_id,
                 "dataset_version_id": x.dataset_version_id, "snapshot": x.snapshot, "change_summary": x.change_summary,
                 "created_by": x.created_by, "created_at": x.created_at.isoformat()} for x in rows]


def compare_revisions(eid: str, old_revision: int, new_revision: int) -> dict[str, Any]:
    with session_scope() as s:
        get_scoped(s, EvidenceItem, eid, "Evidence")
        rows = s.scalars(select(EvidenceRevision).where(EvidenceRevision.evidence_id == eid,
                                                         EvidenceRevision.revision.in_([old_revision, new_revision]))).all()
        by = {x.revision: x for x in rows}
        if old_revision not in by or new_revision not in by:
            raise not_found("EvidenceRevision", f"{eid}:{old_revision}/{new_revision}")
        return {"from_revision": old_revision, "to_revision": new_revision,
                "comparison": _difference(by[old_revision].snapshot or {}, by[new_revision].snapshot or {})}
