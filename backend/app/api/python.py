"""M07 — Python workspace: sandboxed execution, run history, saved scripts, explicit publish."""
from __future__ import annotations

import hashlib
import threading
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..core.config import get_settings
from ..core.errors import AppError
from ..core.responses import new_id, ok
from ..core.scope import current_workspace_id
from ..data_engine.loader import normalize_columns
from ..data_engine.utils import to_jsonable
from ..sandbox.runner import SandboxLimits, SandboxResult, run_local, run_remote
from ..storage import datasets as svc
from ..storage import files, scope
from ..storage.charts import save_charts
from ..storage.db import CleaningOperation, PythonRun, PythonScript, session_scope, utcnow

router = APIRouter(prefix="/python", tags=["python"])

_slots: threading.BoundedSemaphore | None = None
_slots_lock = threading.Lock()
MAX_STORED_RESULT = 2_000_000  # bytes of JSON kept per run for history replay

ISOLATION_LEVEL = {
    "local": "process — kernel limits (memory, CPU, file size, timeout, no network namespace when available) + audit-hook guardrails. For local single-user use.",
    "remote": "container — sandbox-runner without network, read-only root FS, non-root user.",
}


def _semaphore() -> threading.BoundedSemaphore:
    global _slots
    with _slots_lock:
        if _slots is None:
            _slots = threading.BoundedSemaphore(get_settings().sandbox_concurrency)
        return _slots


def _limits() -> SandboxLimits:
    st = get_settings()
    return SandboxLimits(timeout_s=st.sandbox_timeout_s, memory_mb=st.sandbox_memory_mb, cpu_seconds=int(st.sandbox_timeout_s))


def execute_code(code: str, df: Any) -> SandboxResult:
    st = get_settings()
    if st.sandbox_mode == "disabled":
        raise AppError("SANDBOX_DISABLED", "Python execution is disabled on this server (ADD_SANDBOX_MODE=disabled).", status_code=503, recoverable=False)
    sem = _semaphore()
    if not sem.acquire(timeout=10):
        raise AppError("SANDBOX_BUSY", "All Python sandboxes are busy. Try again in a moment.", status_code=429)
    try:
        if st.sandbox_mode == "remote":
            return run_remote(st.sandbox_url, code, df, _limits())
        return run_local(code, df, _limits())
    finally:
        sem.release()


@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    st = get_settings()
    lim = _limits()
    return ok(request, {
        "mode": st.sandbox_mode, "isolation": ISOLATION_LEVEL.get(st.sandbox_mode, "disabled"),
        "limits": {"timeout_s": lim.timeout_s, "memory_mb": lim.memory_mb, "max_rows_displayed": lim.max_rows,
                   "max_outputs": lim.max_outputs, "max_saved_dataframes": lim.max_saved},
        "variables": {"df": "copy of the selected dataset version (pandas DataFrame)", "pd": "pandas", "np": "numpy",
                      "px": "plotly.express", "go": "plotly.graph_objects",
                      "display(obj)": "show a DataFrame, Series, Plotly figure or value",
                      "save_dataframe(frame, name)": "stage a DataFrame; it becomes a dataset version only after you publish it"},
        "stateless": True,
    })


class ExecuteBody(BaseModel):
    dataset_id: str
    version_id: str | None = None
    code: str = Field(..., min_length=1, max_length=100_000)


def _payload(run_id: str, version_id: str, res: SandboxResult, staged: list[dict[str, Any]], charts: list[dict[str, Any]]) -> dict[str, Any]:
    chart_iter = iter(charts)
    outputs = []
    for o in res.outputs:
        if o.get("type") == "plotly":
            c = next(chart_iter, None)
            outputs.append({**o, "chart_id": c["id"] if c else None})
        else:
            outputs.append(o)
    return to_jsonable({
        "run_id": run_id, "dataset_version_id": version_id, "status": res.status, "stdout": res.stdout, "stderr": res.stderr,
        "stdout_truncated": res.stdout_truncated, "outputs": outputs, "error": res.error, "elapsed_ms": round(res.elapsed_ms, 1),
        "isolation": res.isolation, "staged": staged,
    })


@router.post("/execute")
def execute(request: Request, body: ExecuteBody) -> dict[str, Any]:
    return ok(request, run_code(body.dataset_id, body.version_id, body.code))


def run_code(dataset_id: str, version_id: str | None, code: str) -> dict[str, Any]:
    """Run code in the sandbox, stage saved DataFrames, keep charts and the run record (also used by the Python agent)."""
    v, df = svc.load_df(dataset_id, version_id)
    res = execute_code(code, df)
    run_id = new_id("py")

    staged = []
    for i, (name, frame) in enumerate(res.saved):
        frame = normalize_columns(frame)
        path = files.artifact_path(f"{run_id}_{i}", "parquet")
        frame.to_parquet(path, index=False)
        staged.append({"index": i, "name": name, "rows": int(frame.shape[0]), "columns": int(frame.shape[1]),
                       "column_names": [str(c) for c in frame.columns][:50], "file": path.name, "published_version_id": None})

    figs = [{"title": (o.get("title") or (o["spec"].get("layout", {}).get("title", {}) or {}).get("text") or "Python figure")
             if isinstance(o.get("spec"), dict) else "Python figure", "spec": o["spec"], "kind": "python"}
            for o in res.outputs if o.get("type") == "plotly" and isinstance(o.get("spec"), dict)]
    charts = save_charts("python", run_id, v.id, figs) if figs else []

    payload = _payload(run_id, v.id, res, staged, charts)
    stored = payload if len(str(payload)) <= MAX_STORED_RESULT else {**payload, "outputs": [], "outputs_dropped": True}
    with session_scope() as s:
        s.add(PythonRun(id=run_id, dataset_id=dataset_id, dataset_version_id=v.id, code=code, status=res.status,
                        elapsed_ms=res.elapsed_ms, result=stored, staged=staged, chart_ids=[c["id"] for c in charts]))
    payload["charts"] = charts
    return payload


@router.get("/history")
def history(request: Request, dataset_id: str | None = None, limit: int = 50) -> dict[str, Any]:
    with session_scope() as s:
        q = select(PythonRun).where(PythonRun.dataset_id.in_(scope.dataset_ids())).order_by(PythonRun.created_at.desc()).limit(min(limit, 200))
        if dataset_id:
            q = q.where(PythonRun.dataset_id == dataset_id)
        return ok(request, [{
            "id": r.id, "code": r.code, "status": r.status, "elapsed_ms": r.elapsed_ms, "dataset_version_id": r.dataset_version_id,
            "staged": len(r.staged or []), "error": ((r.result or {}).get("error") or {}).get("message"),
            "created_at": r.created_at.isoformat(),
        } for r in s.scalars(q).all()])


@router.get("/runs/{run_id}")
def get_run(request: Request, run_id: str) -> dict[str, Any]:
    with session_scope() as s:
        r = scope.get_scoped(s, PythonRun, run_id)
        return ok(request, {**(r.result or {}), "code": r.code, "staged": r.staged, "created_at": r.created_at.isoformat()})


class PublishBody(BaseModel):
    index: int = 0
    label: str | None = Field(None, max_length=200)
    confirm: bool = False


@router.post("/runs/{run_id}/publish")
def publish(request: Request, run_id: str, body: PublishBody) -> dict[str, Any]:
    return ok(request, publish_core(run_id, body))


def publish_core(run_id: str, body: PublishBody) -> dict[str, Any]:
    """Explicitly turn a staged DataFrame into a new dataset version (SRS §14)."""
    with session_scope() as s:
        r = scope.get_scoped(s, PythonRun, run_id)
        staged = list(r.staged or [])
        dataset_id, parent_vid, code = r.dataset_id, r.dataset_version_id, r.code
    item = next((x for x in staged if x["index"] == body.index), None)
    if item is None:
        raise AppError("NOT_FOUND", f"No staged DataFrame #{body.index} in this run", status_code=404)
    if item.get("published_version_id"):
        raise AppError("ALREADY_PUBLISHED", "This DataFrame was already saved as a dataset version", status_code=409,
                       details={"version_id": item["published_version_id"]})
    if not body.confirm:
        raise AppError("CONFIRMATION_REQUIRED", "Saving creates a new dataset version and makes it active. Re-submit with confirm=true.",
                       status_code=409, details={"rows": item["rows"], "columns": item["columns"]})
    path = files.get_settings().artifacts_dir / item["file"]
    if not path.exists():
        raise AppError("STAGED_DATA_MISSING", "The staged DataFrame is no longer available; run the code again.", status_code=410)
    import pandas as pd

    frame = pd.read_parquet(path)
    _, parent = svc.get_version_by_id(parent_vid)
    new_v = svc.add_version(dataset_id, parent, frame, body.label or f"python: {item['name']}")
    with session_scope() as s:
        s.add(CleaningOperation(
            id=new_id("op"), dataset_id=dataset_id, input_version_id=parent_vid, output_version_id=new_v.id, method="python_script",
            params={"run_id": run_id, "output": item["name"], "code_sha256": hashlib.sha256(code.encode()).hexdigest()},
            affected_rows=int(frame.shape[0]), summary={"rows": [parent.row_count, int(frame.shape[0])], "columns": [parent.column_count, int(frame.shape[1])]},
        ))
        r = s.get(PythonRun, run_id)
        assert r is not None
        r.staged = [{**x, "published_version_id": new_v.id} if x["index"] == body.index else x for x in staged]
    return {"version": svc.version_dict(new_v)}


class ScriptBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    code: str = Field(..., max_length=100_000)
    dataset_id: str | None = None


def _script_dict(x: PythonScript) -> dict[str, Any]:
    return {"id": x.id, "name": x.name, "code": x.code, "dataset_id": x.dataset_id,
            "created_at": x.created_at.isoformat(), "updated_at": x.updated_at.isoformat()}


@router.get("/scripts")
def list_scripts(request: Request) -> dict[str, Any]:
    with session_scope() as s:
        return ok(request, [_script_dict(x) for x in s.scalars(select(PythonScript).where(PythonScript.workspace_id == current_workspace_id()).order_by(PythonScript.updated_at.desc())).all()])


@router.post("/scripts")
def save_script(request: Request, body: ScriptBody) -> dict[str, Any]:
    with session_scope() as s:
        existing = s.scalars(select(PythonScript).where(PythonScript.workspace_id == current_workspace_id(), PythonScript.name == body.name)).first()
        if existing:
            existing.code, existing.dataset_id, existing.updated_at = body.code, body.dataset_id, utcnow()
            return ok(request, _script_dict(existing))
        x = PythonScript(id=new_id("pys"), workspace_id=current_workspace_id(), name=body.name, code=body.code, dataset_id=body.dataset_id)
        s.add(x)
        s.flush()
        return ok(request, _script_dict(x))


@router.delete("/scripts/{script_id}")
def delete_script(request: Request, script_id: str) -> dict[str, Any]:
    with session_scope() as s:
        x = scope.get_scoped(s, PythonScript, script_id)
        s.delete(x)
    return ok(request, {"deleted": script_id})
