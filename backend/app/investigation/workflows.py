"""Phase 5 — reusable workflows (spec §51).

A workflow is recorded from an existing dataset version: the cleaning operations that produced it (in order),
the statistics / EDA runs and saved SQL on it, and the experiment configurations trained on it. Re-running it
on another dataset first compares schemas (missing / extra / changed-type columns) and refuses to run while a
required column is missing and unmapped. The run itself is a background Job that creates new versions and
results in the target dataset — the original data is never changed.
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select

from ..core.errors import AppError
from ..core.responses import new_id
from ..core.scope import current_user_id, current_workspace_id
from ..data_engine import statistics
from ..data_engine.utils import to_jsonable
from ..storage import datasets as svc
from ..storage import files
from ..storage.db import (
    AnalysisRun,
    CleaningOperation,
    DatasetVersion,
    Experiment,
    FeatureSet,
    PythonRun,
    QueryRecord,
    Workflow,
    WorkflowRun,
    session_scope,
    utcnow,
)
from ..storage.scope import get_scoped
from ..workers import jobs

COLUMN_KEYS = {"column", "columns", "subset", "group_column", "value_column", "x", "y", "target", "features", "time_column"}
STEP_KINDS = ("cleaning", "python", "feature_set", "statistic", "eda", "sql", "experiment")


def _norm(c: str) -> str:
    return re.sub(r"[\s_\-]+", "", str(c)).lower()


def _lineage(dataset_id: str, version_id: str) -> list[DatasetVersion]:
    with session_scope() as s:
        chain = []
        v = s.get(DatasetVersion, version_id)
        while v is not None:
            chain.append(v)
            v = s.get(DatasetVersion, v.parent_id) if v.parent_id else None
        return list(reversed(chain))


def record(dataset_id: str, version_id: str | None, name: str, include: list[str] | None = None, description: str = "") -> dict[str, Any]:
    include = include or ["cleaning", "feature_set", "statistic", "eda", "sql", "experiment"]
    v = svc.get_version(dataset_id, version_id)
    chain = _lineage(dataset_id, v.id)
    root = chain[0]
    steps: list[dict[str, Any]] = []
    with session_scope() as s:
        if "cleaning" in include:
            ops = {o.output_version_id: o for o in s.scalars(select(CleaningOperation).where(CleaningOperation.dataset_id == dataset_id)).all()}
            for ver in chain[1:]:
                op = ops.get(ver.id)
                if op is None:
                    continue
                if op.method == "python_script":
                    run = s.get(PythonRun, (op.params or {}).get("run_id"))
                    staged = next((x for x in (run.staged or []) if x.get("published_version_id") == ver.id), None) if run else None
                    if run and staged:
                        steps.append({"kind": "python", "label": f"v{ver.version_number}：Python {staged.get('name')}",
                                      "code": run.code, "output_index": staged.get("index", 0), "output_name": staged.get("name")})
                    else:
                        steps.append({"kind": "note", "label": f"v{ver.version_number} 的 Python 程式或暫存輸出已不存在，無法記錄", "skippable": True})
                    continue
                steps.append({"kind": "cleaning", "label": f"v{ver.version_number}：{op.method}", "method": op.method, "params": op.params or {}})
        runs = s.scalars(select(AnalysisRun).where(AnalysisRun.dataset_version_id == v.id).order_by(AnalysisRun.created_at)).all()
        for r in runs:
            if r.type.startswith("stat:") and "statistic" in include:
                steps.append({"kind": "statistic", "label": f"統計：{(r.result or {}).get('method') or r.type[5:]}", "test": r.type[5:],
                              "params": (r.params or {}).get("params", {})})
            elif r.type == "eda" and "eda" in include:
                p = {k: (r.params or {}).get(k) for k in ("columns", "target", "max_charts") if (r.params or {}).get(k)}
                steps.append({"kind": "eda", "label": "Auto EDA", "params": p})
        if "sql" in include:
            for q in s.scalars(select(QueryRecord).where(QueryRecord.dataset_version_id == v.id, QueryRecord.saved == 1)).all():
                steps.append({"kind": "sql", "label": f"SQL：{q.name or q.id}", "name": q.name, "query": q.sql})
        recorded_sets: set[str] = set()
        if "feature_set" in include:
            for fs in s.scalars(select(FeatureSet).where(FeatureSet.dataset_id == dataset_id,
                                                         FeatureSet.base_version_id == v.id).order_by(FeatureSet.created_at)).all():
                steps.append({"kind": "feature_set", "label": f"特徵集：{fs.name} v{fs.version}", "source_id": fs.id,
                              "name": fs.name, "description": fs.description, "specs": fs.specs, "target": fs.target,
                              "acknowledge_leakage": bool((fs.validation or {}).get("acknowledged"))})
                recorded_sets.add(fs.id)
        if "experiment" in include:
            for e in s.scalars(select(Experiment).where(Experiment.dataset_version_id == v.id, Experiment.status == "completed")).all():
                cfg = dict(e.config or {})
                fs_cfg = cfg.get("feature_set") or {}
                fs_id = fs_cfg.get("id") or e.feature_set_id
                if fs_id and fs_id not in recorded_sets:
                    fs = s.get(FeatureSet, fs_id)
                    if fs:
                        steps.append({"kind": "feature_set", "label": f"特徵集：{fs.name} v{fs.version}", "source_id": fs.id,
                                      "name": fs.name, "description": fs.description, "specs": fs.specs, "target": fs.target,
                                      "acknowledge_leakage": bool((fs.validation or {}).get("acknowledged"))})
                        recorded_sets.add(fs_id)
                steps.append({"kind": "experiment", "label": f"實驗：{e.name}", "model_id": e.model_id,
                              "feature_set_ref": fs_id,
                              "config": {k: cfg.get(k) for k in ("task_type", "target", "features", "params", "split", "primary_metric", "seed", "acknowledge_leakage")}})
    if not [x for x in steps if x["kind"] != "note"]:
        raise AppError("EMPTY_WORKFLOW", "這個資料版本沒有可以記錄的步驟（清理、Feature Set、統計、EDA、已儲存的 SQL 或完成的實驗）。")
    wid = new_id("wf")
    with session_scope() as s:
        s.add(Workflow(id=wid, workspace_id=current_workspace_id(), name=name.strip()[:200] or "未命名流程", description=description[:2000],
                       source_dataset_id=dataset_id, source_version_id=v.id, input_schema=root.schema_, steps=to_jsonable(steps), created_by=current_user_id()))
    return get(wid)


def wf_dict(w: Workflow) -> dict[str, Any]:
    return {"id": w.id, "name": w.name, "description": w.description, "source_dataset_id": w.source_dataset_id,
            "source_version_id": w.source_version_id, "input_schema": w.input_schema, "steps": w.steps, "created_by": w.created_by,
            "created_at": w.created_at.isoformat()}


def run_dict(r: WorkflowRun) -> dict[str, Any]:
    return {"id": r.id, "workflow_id": r.workflow_id, "dataset_id": r.dataset_id, "input_version_id": r.input_version_id, "mapping": r.mapping,
            "status": r.status, "results": r.results, "output_version_id": r.output_version_id, "job_id": r.job_id, "error": r.error,
            "retry_of_run_id": r.retry_of_run_id, "start_step": r.start_step, "stopped_at": r.stopped_at.isoformat() if r.stopped_at else None,
            "created_at": r.created_at.isoformat()}


def get(wid: str) -> dict[str, Any]:
    with session_scope() as s:
        w = get_scoped(s, Workflow, wid, "Workflow")
        d = wf_dict(w)
        d["runs"] = [run_dict(r) for r in s.scalars(select(WorkflowRun).where(WorkflowRun.workflow_id == wid).order_by(WorkflowRun.created_at.desc())).all()]
        return d


def list_all() -> list[dict[str, Any]]:
    with session_scope() as s:
        return [wf_dict(w) for w in s.scalars(select(Workflow).where(Workflow.workspace_id == current_workspace_id()).order_by(Workflow.created_at.desc())).all()]


def delete(wid: str) -> dict[str, Any]:
    with session_scope() as s:
        s.delete(get_scoped(s, Workflow, wid, "Workflow"))
    return {"deleted": wid}


# ---------------------------------------------------------------- schema check
def required_columns(steps: list[dict[str, Any]], schema: list[dict[str, Any]]) -> set[str]:
    """Input columns the steps reference (columns created by earlier steps are not required from the input)."""
    names = {c["name"] for c in schema}
    used: set[str] = set()

    def walk(v: Any, key: str | None = None) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str) and key in COLUMN_KEYS and v in names:
            used.add(v)

    for st in steps:
        walk({k: v for k, v in st.items() if k not in ("label", "kind")})
        if st.get("kind") == "sql":
            used |= {n for n in names if re.search(rf"\b{re.escape(n)}\b", st.get("query", ""))}
    return used


def validate(wid: str, dataset_id: str, version_id: str | None, mapping: dict[str, str] | None = None) -> dict[str, Any]:
    wf = get(wid)
    v = svc.get_version(dataset_id, version_id)
    new_cols = {c["name"]: c["dtype"] for c in v.schema_}
    old_cols = {c["name"]: c["dtype"] for c in wf["input_schema"]}
    req = required_columns(wf["steps"], wf["input_schema"])
    mapping = {k: v_ for k, v_ in (mapping or {}).items() if v_}
    bad_map = {k: m for k, m in mapping.items() if m not in new_cols}
    missing, suggestions = [], {}
    for c in sorted(old_cols):
        if c in new_cols or c in mapping:
            continue
        cand = next((n for n in new_cols if _norm(n) == _norm(c)), None)
        if cand:
            suggestions[c] = cand
        missing.append({"column": c, "required": c in req, "suggestion": cand})
    added = sorted(set(new_cols) - set(old_cols) - set(mapping.values()))
    changed = [{"column": c, "was": old_cols[c], "now": new_cols[c]} for c in sorted(old_cols) if c in new_cols and _kind(old_cols[c]) != _kind(new_cols[c])]
    blocking = [m["column"] for m in missing if m["required"]]
    preview = [{"step": i + 1, "label": st["label"], "kind": st["kind"],
                "creates": "新資料版本" if st["kind"] in ("cleaning", "python") else "特徵集版本" if st["kind"] == "feature_set" else
                "分析紀錄" if st["kind"] in ("statistic", "eda") else "查詢紀錄" if st["kind"] == "sql" else
                "背景訓練工作" if st["kind"] == "experiment" else "（略過）"} for i, st in enumerate(wf["steps"])]
    return {"workflow_id": wid, "dataset_id": dataset_id, "version_id": v.id, "ok": not blocking and not bad_map,
            "missing": missing, "added": added, "type_changed": changed, "invalid_mapping": bad_map, "suggested_mapping": suggestions,
            "blocking_columns": blocking, "required_columns": sorted(req), "preview": preview,
            "note": "缺少的必要欄位要先對應到新資料的欄位，或停止。型態改變的欄位可能讓清理或統計結果不同。"}


def _kind(dtype: str) -> str:
    d = dtype.lower()
    return "numeric" if any(k in d for k in ("int", "float", "double", "decimal")) else "datetime" if "date" in d else "bool" if "bool" in d else "text"


def remap(v: Any, mapping: dict[str, str], key: str | None = None) -> Any:
    if isinstance(v, dict):
        return {k: remap(x, mapping, k) for k, x in v.items()}
    if isinstance(v, list):
        return [remap(x, mapping, key) for x in v]
    if isinstance(v, str) and key in COLUMN_KEYS:
        return mapping.get(v, v)
    return v


def _remap_sql(q: str, mapping: dict[str, str]) -> str:
    for old, new in mapping.items():
        q = re.sub(rf"\b{re.escape(old)}\b", f'"{new}"' if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", new) else new, q)
    return q


def _python_replay_code(code: str, mapping: dict[str, str]) -> str:
    """Let recorded code keep using source column names while publishing target-schema names."""
    if not mapping:
        return code
    to_source = {new: old for old, new in mapping.items()}
    to_target = dict(mapping)
    return ("_workflow_save_dataframe = save_dataframe\n"
            f"df = df.rename(columns={to_source!r})\n"
            "def save_dataframe(frame, name):\n"
            f"    return _workflow_save_dataframe(frame.rename(columns={to_target!r}), name)\n"
            f"{code}")


# ---------------------------------------------------------------- run
def start_run(wid: str, dataset_id: str, version_id: str | None, mapping: dict[str, str] | None, confirm: bool,
              skip_experiments: bool = False, *, start_step: int = 0, retry_of_run_id: str | None = None) -> dict[str, Any]:
    check = validate(wid, dataset_id, version_id, mapping)
    if not check["ok"]:
        raise AppError("WORKFLOW_SCHEMA_MISMATCH", "新資料缺少流程需要的欄位，請先對應或停止。", status_code=409,
                       details={"blocking_columns": check["blocking_columns"], "invalid_mapping": check["invalid_mapping"]})
    if not confirm:
        raise AppError("CONFIRMATION_REQUIRED", "重跑會在目標資料集建立新版本與分析紀錄，請確認預覽後再送出（confirm=true）。", status_code=409,
                       details={"preview": check["preview"]})
    get(wid)  # scope check: raises if the workflow is not in this workspace
    mapping = {k: v for k, v in (mapping or {}).items() if v}
    rid = new_id("wfr")
    with session_scope() as s:
        s.add(WorkflowRun(id=rid, workflow_id=wid, dataset_id=dataset_id, input_version_id=check["version_id"], mapping=mapping, status="queued",
                          results=[], retry_of_run_id=retry_of_run_id, start_step=start_step, created_by=current_user_id()))

    payload = {"workflow_id": wid, "dataset_id": dataset_id, "version_id": check["version_id"], "mapping": mapping,
               "skip_experiments": bool(skip_experiments), "start_step": start_step}

    def mark(job_id: str) -> None:
        with session_scope() as s:
            rr = s.get(WorkflowRun, rid)
            if rr:
                rr.job_id = job_id

    jobs.submit("workflow_run", rid, payload=payload, before_dispatch=mark)
    return get_run(rid)


@jobs.register("workflow_run", "default")
def _workflow_job(rid: str, payload: dict[str, Any]) -> tuple[Any, Any]:
    wid, dataset_id, mapping = payload["workflow_id"], payload["dataset_id"], payload.get("mapping") or {}
    skip_experiments = bool(payload.get("skip_experiments"))
    start_step = int(payload.get("start_step") or 0)
    check = {"version_id": payload["version_id"]}
    wf = get(wid)

    def task(ctx: jobs.JobContext) -> None:
        from ..api.cleaning import apply_operation
        from ..api.ml import ExperimentCreate, SplitSpec, create_experiment_core, run_experiment_core
        from ..api.python import PublishBody, publish_core, run_code
        from ..core.config import get_settings
        from ..data_engine.eda import run_eda
        from ..data_engine.sql_engine import execute_sql, view_name_for
        from ..feature_engineering import registry as fs_registry
        from ..storage.charts import save_charts

        results: list[dict[str, Any]] = []
        vid = check["version_id"]
        steps = wf["steps"]
        feature_sets: dict[str, str] = {}

        def push(**r: Any) -> None:
            results.append(to_jsonable(r))
            with session_scope() as s:
                rr = s.get(WorkflowRun, rid)
                if rr:
                    rr.results, rr.status = list(results), "running"

        for i, st in enumerate(steps):
            if i < start_step:
                continue
            ctx.progress(i / max(1, len(steps)), st["label"], stage=st["kind"])
            kind = st["kind"]
            input_vid = vid
            params_used: dict[str, Any] = {}
            try:
                if kind == "note":
                    push(step=i + 1, kind=kind, label=st["label"], status="skipped", input_version_id=vid,
                         output_version_id=vid, parameters={}, output_refs=[])
                    continue
                if kind == "cleaning":
                    params = remap(st["params"], mapping)
                    params_used = {"method": st["method"], **params}
                    res = apply_operation(dataset_id, vid, st["method"], params, confirm=True, label=f"workflow {wf['name']}: {st['method']}")
                    vid = res["version"]["id"]
                    push(step=i + 1, kind=kind, label=st["label"], status="completed", input_version_id=input_vid,
                         output_version_id=vid, parameters=params_used, output_refs=[{"kind": "dataset_version", "id": vid}],
                         affected_rows=res["summary"].get("affected_rows"))
                elif kind == "python":
                    replay_code = _python_replay_code(st["code"], mapping)
                    params_used = {"code": st["code"], "column_mapping": mapping, "output_index": st.get("output_index", 0),
                                   "output_name": st.get("output_name")}
                    py = run_code(dataset_id, vid, replay_code)
                    if py.get("status") != "completed":
                        raise AppError("PYTHON_REPLAY_FAILED", ((py.get("error") or {}).get("message") or "Python step failed"))
                    pub = publish_core(py["run_id"], PublishBody(index=int(st.get("output_index") or 0),
                                                                  label=f"workflow {wf['name']}: Python", confirm=True))
                    vid = pub["version"]["id"]
                    push(step=i + 1, kind=kind, label=st["label"], status="completed", input_version_id=input_vid,
                         output_version_id=vid, parameters=params_used,
                         output_refs=[{"kind": "python_run", "id": py["run_id"]}, {"kind": "dataset_version", "id": vid}])
                elif kind == "feature_set":
                    params_used = {"name": st["name"], "specs": remap(st["specs"], mapping), "target": remap(st.get("target"), mapping, "target")}
                    made = fs_registry.create_feature_set(dataset_id, vid, f"{st['name']} · workflow", params_used["specs"],
                                                          target=params_used["target"], description=st.get("description"),
                                                          acknowledge_leakage=bool(st.get("acknowledge_leakage")), created_by=current_user_id())
                    feature_sets[st["source_id"]] = made["id"]
                    push(step=i + 1, kind=kind, label=st["label"], status="completed", input_version_id=input_vid,
                         output_version_id=vid, parameters=params_used, output_refs=[{"kind": "feature_set", "id": made["id"]}],
                         feature_set_id=made["id"])
                elif kind == "statistic":
                    _, df = svc.load_df(dataset_id, vid)
                    params_used = remap(st["params"], mapping)
                    out = to_jsonable(statistics.run_test(df, st["test"], params_used))
                    aid = new_id("an")
                    charts = save_charts("statistics", aid, vid, out.pop("charts", None) or [])
                    with session_scope() as s:
                        s.add(AnalysisRun(id=aid, dataset_version_id=vid, type=f"stat:{st['test']}", params={"dataset_id": dataset_id, "test": st["test"], "params": remap(st["params"], mapping), "workflow_run": rid},
                                          result=out, artifact_ids=[c["id"] for c in charts]))
                    push(step=i + 1, kind=kind, label=st["label"], status="completed", input_version_id=input_vid,
                         output_version_id=vid, parameters={"test": st["test"], **params_used}, output_refs=[{"kind": "analysis_run", "id": aid}],
                         analysis_run_id=aid, p_value=out.get("p_value"), effect_size=out.get("effect_size"))
                elif kind == "eda":
                    v, df = svc.load_df(dataset_id, vid)
                    p = remap(st["params"], mapping)
                    params_used = p
                    out = run_eda(df, v.semantic_overrides, p.get("columns"), p.get("target"), sample_size=get_settings().eda_sample_size,
                                  max_charts=p.get("max_charts") or get_settings().eda_max_charts)
                    aid = new_id("an")
                    charts = save_charts("eda", aid, vid, out.pop("charts"))
                    with session_scope() as s:
                        s.add(AnalysisRun(id=aid, dataset_version_id=vid, type="eda", params={"dataset_id": dataset_id, **p, "workflow_run": rid},
                                          result=to_jsonable(out), artifact_ids=[c["id"] for c in charts]))
                    push(step=i + 1, kind=kind, label=st["label"], status="completed", input_version_id=input_vid,
                         output_version_id=vid, parameters=params_used, output_refs=[{"kind": "analysis_run", "id": aid}],
                         analysis_run_id=aid, charts=len(charts))
                elif kind == "sql":
                    st_ = get_settings()
                    ds = svc.get_dataset(dataset_id)
                    df = files.read_version(vid)
                    q = _remap_sql(st["query"], mapping)
                    params_used = {"query": q, "name": st.get("name")}
                    res = execute_sql(q, {"data": df, view_name_for(ds.name): df}, st_.sql_row_limit, st_.sql_timeout_s, st_.sql_memory_limit)
                    qid = new_id("q")
                    with session_scope() as s:
                        s.add(QueryRecord(id=qid, dataset_version_id=vid, sql=q, name=st.get("name"), saved=1, status="completed",
                                          row_count=res.row_count, elapsed_ms=res.elapsed_ms))
                    push(step=i + 1, kind=kind, label=st["label"], status="completed", input_version_id=input_vid,
                         output_version_id=vid, parameters=params_used, output_refs=[{"kind": "query", "id": qid}], query_id=qid, rows=res.row_count)
                elif kind == "experiment":
                    if skip_experiments:
                        push(step=i + 1, kind=kind, label=st["label"], status="skipped", input_version_id=vid,
                             output_version_id=vid, parameters={"reason": "skip_experiments"}, output_refs=[])
                        continue
                    cfg = remap(st["config"], mapping)
                    fs_id = feature_sets.get(st.get("feature_set_ref")) if st.get("feature_set_ref") else None
                    params_used = {**cfg, "model_id": st["model_id"], "feature_set_id": fs_id}
                    exp = create_experiment_core(ExperimentCreate(name=f"{wf['name']} · {st['label'][3:]}"[:200], dataset_id=dataset_id, version_id=vid,
                                                                  task_type=cfg["task_type"], target=cfg.get("target"), features=cfg.get("features"),
                                                                  feature_set_id=fs_id,
                                                                  model_id=st["model_id"], params=cfg.get("params") or {}, split=SplitSpec(**(cfg.get("split") or {})),
                                                                  primary_metric=cfg.get("primary_metric"), seed=int(cfg.get("seed") or 42),
                                                                  acknowledge_leakage=bool(cfg.get("acknowledge_leakage"))))
                    run_experiment_core(exp["id"])
                    push(step=i + 1, kind=kind, label=st["label"], status="queued", input_version_id=input_vid,
                         output_version_id=vid, parameters=params_used, output_refs=[{"kind": "experiment", "id": exp["id"]}], experiment_id=exp["id"])
            except jobs.JobCancelled:
                raise
            except AppError as e:
                push(step=i + 1, kind=kind, label=st["label"], status="failed", input_version_id=input_vid,
                     output_version_id=vid, parameters=params_used, output_refs=[], error=e.message)
                raise AppError("WORKFLOW_STEP_FAILED", f"第 {i + 1} 步（{st['label']}）失敗：{e.message}") from e
            except Exception as e:
                push(step=i + 1, kind=kind, label=st["label"], status="failed", input_version_id=input_vid,
                     output_version_id=vid, parameters=params_used, output_refs=[], error=str(e))
                raise AppError("WORKFLOW_STEP_FAILED", f"第 {i + 1} 步（{st['label']}）失敗：{e}") from e
        with session_scope() as s:
            rr = s.get(WorkflowRun, rid)
            if rr:
                rr.output_version_id = vid
        if vid != check["version_id"]:
            svc.set_active_version(dataset_id, vid)

    def on_done(status: str) -> None:
        with session_scope() as s:
            rr = s.get(WorkflowRun, rid)
            if rr:
                rr.status = status
                if rr.job_id:
                    j = jobs.get_job(rr.job_id)
                    rr.error = j.get("error")

    return task, on_done


def get_run(rid: str) -> dict[str, Any]:
    with session_scope() as s:
        r = get_scoped(s, WorkflowRun, rid, "WorkflowRun")
        d = run_dict(r)
    if d["job_id"]:
        d["job"] = jobs.get_job(d["job_id"])
    return d


def stop_run(rid: str) -> dict[str, Any]:
    with session_scope() as s:
        r = get_scoped(s, WorkflowRun, rid, "WorkflowRun")
        if r.status not in ("queued", "running") or not r.job_id:
            raise AppError("WORKFLOW_RUN_FINISHED", "這次執行已經結束，無法停止。", status_code=409)
        job_id = r.job_id
        r.stopped_at = utcnow()
    jobs.cancel(job_id)
    return get_run(rid)


def retry_failed_step(rid: str, confirm: bool) -> dict[str, Any]:
    if not confirm:
        raise AppError("CONFIRMATION_REQUIRED", "重試會從失敗步驟的輸入版本繼續執行，請確認後再送出。", status_code=409)
    with session_scope() as s:
        r = get_scoped(s, WorkflowRun, rid, "WorkflowRun")
        failed = next((x for x in reversed(r.results or []) if x.get("status") == "failed"), None)
        if failed is None:
            raise AppError("NO_FAILED_STEP", "這次執行沒有可重試的失敗步驟。", status_code=409)
        wid, dataset_id, mapping = r.workflow_id, r.dataset_id, dict(r.mapping or {})
        version_id = failed.get("input_version_id") or r.input_version_id
        start_step = int(failed["step"]) - 1
    return start_run(wid, dataset_id, version_id, mapping, True, False, start_step=start_step, retry_of_run_id=rid)


