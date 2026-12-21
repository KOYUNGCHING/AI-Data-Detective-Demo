"""Background jobs — the Job contract (P0-FR-004).

States: queued → running → (waiting_approval →) completed | failed | cancelled.

Everything about a job lives in its `jobs` row: workspace, requester, stage, progress, logs, result refs,
error code, retries, a durable cancel flag and resource usage. Nothing a client or another process needs is
held only in memory.

Two backends (spec §36, setting `ADD_QUEUE_BACKEND`):
* `inline` (default, `./dev.sh`): a thread pool inside the API process.
* `rq`: the API only creates the Job row and enqueues it on Redis; `worker-ml` / `worker-xai` processes
  (`python -m app.workers.worker`) run it. A closure cannot cross processes, so every long job kind is
  registered with `@register(kind, queue)`: a builder `(ref_id, payload) -> (task, on_done)` that the worker
  calls to rebuild the task from the database. The payload must be JSON-serialisable.

Both backends share: a per-workspace limit on queued+running jobs, a heartbeat thread while a job runs,
retries for unexpected errors, a timeout, and recovery of jobs whose heartbeat went stale.

Cancellation is cooperative: tasks call `ctx.check_cancelled()` (also done by every `ctx.progress()`).
The request sets `cancel_requested=1` in the DB; an in-memory event is kept only as a fast path.
"""
from __future__ import annotations

import contextvars
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy import select

from ..core.config import get_settings
from ..core.errors import AppError
from ..core.responses import new_id
from ..core.scope import current_user_id, current_workspace_id
from ..storage.db import JOB_TERMINAL, Job, session_scope, utcnow
from ..storage.scope import get_scoped

log = logging.getLogger("add.jobs")

_executor: ThreadPoolExecutor | None = None
_cancel_flags: dict[str, threading.Event] = {}
_lock = threading.Lock()
MAX_LOG_LINES = 200
HEARTBEAT_S = 10.0
ACTIVE = ("queued", "running")

Task = Callable[["JobContext"], None]
Done = Callable[[str], None]
Builder = Callable[[str, dict[str, Any]], tuple[Task, Done | None]]
_BUILDERS: dict[str, tuple[Builder, str]] = {}


def register(kind: str, queue: str = "ml") -> Callable[[Builder], Builder]:
    """Register how to rebuild a job of `kind` from (ref_id, payload) — needed to run it in another process."""
    def deco(fn: Builder) -> Builder:
        _BUILDERS[kind] = (fn, queue)
        return fn
    return deco


def backend() -> str:
    return "rq" if get_settings().queue_backend == "rq" else "inline"


class JobCancelled(Exception):
    pass


def _log(j: Job, msg: str) -> None:
    j.logs = [*(j.logs or []), {"t": utcnow().isoformat(), "msg": msg}][-MAX_LOG_LINES:]


class JobContext:
    """Handle given to a running task."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        self._last_db_check = 0.0

    def check_cancelled(self) -> None:
        flag = _cancel_flags.get(self.job_id)
        if flag and flag.is_set():
            raise JobCancelled()
        now = time.monotonic()
        if now - self._last_db_check >= 1.0:  # durable flag: works even if another process asked
            self._last_db_check = now
            with session_scope() as s:
                j = s.get(Job, self.job_id)
                if j is not None and j.cancel_requested:
                    raise JobCancelled()

    def progress(self, value: float, message: str | None = None, stage: str | None = None) -> None:
        self.check_cancelled()
        with session_scope() as s:
            j = s.get(Job, self.job_id)
            if j:
                j.progress = max(0.0, min(1.0, value))
                j.heartbeat_at = utcnow()
                if stage:
                    j.stage = stage[:80]
                if message:
                    _log(j, message)

    def stage(self, name: str) -> None:
        self.progress(self._current_progress(), message=name, stage=name)

    def add_result(self, kind: str, ref: str) -> None:
        with session_scope() as s:
            j = s.get(Job, self.job_id)
            if j:
                j.result_refs = [*(j.result_refs or []), {"kind": kind, "id": ref}]

    def _current_progress(self) -> float:
        with session_scope() as s:
            j = s.get(Job, self.job_id)
            return j.progress if j else 0.0


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=get_settings().ml_max_workers, thread_name_prefix="add-job")
        return _executor


def job_dict(j: Job) -> dict[str, Any]:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {
        "id": j.id, "kind": j.kind, "ref_id": j.ref_id, "workspace_id": j.workspace_id, "requested_by": j.requested_by,
        "status": j.status, "stage": j.stage, "progress": j.progress, "logs": j.logs, "result_refs": j.result_refs or [],
        "error": j.error, "error_code": j.error_code, "retry_count": j.retry_count, "max_retries": j.max_retries,
        "cancel_requested": bool(j.cancel_requested), "resource_usage": j.resource_usage or {},
        "heartbeat_at": iso(j.heartbeat_at), "created_at": iso(j.created_at), "started_at": iso(j.started_at),
        "finished_at": iso(j.finished_at),
    }


def _check_quota(ws: str) -> None:
    limit = get_settings().max_jobs_per_workspace
    if limit <= 0:
        return
    with session_scope() as s:
        n = len(s.scalars(select(Job.id).where(Job.workspace_id == ws, Job.status.in_(ACTIVE))).all())
    if n >= limit:
        raise AppError("JOB_QUOTA_EXCEEDED", f"這個工作區已經有 {n} 個背景工作在排隊或執行（上限 {limit}），請等其中一個完成或取消後再試。",
                       status_code=429, details={"active_jobs": n, "limit": limit})


def submit(kind: str, ref_id: str, fn: Task | None = None, on_done: Done | None = None, max_retries: int = 0,
           payload: dict[str, Any] | None = None, before_dispatch: Callable[[str], None] | None = None) -> str:
    """Create a queued job in the current workspace and dispatch it.

    Registered kinds can omit `fn`/`on_done` (they are rebuilt from `payload`); with the rq backend they run in a
    worker process. `before_dispatch(job_id)` runs after the Job row exists but before any worker can pick it up:
    use it to store the job id / "queued" status on the owning record, so a fast worker cannot finish first and
    have its final status overwritten. `max_retries` applies only to unexpected exceptions; an AppError is final.
    """
    ws, user = current_workspace_id(), current_user_id()
    _check_quota(ws)
    job_id = new_id("job")
    remote = backend() == "rq" and kind in _BUILDERS
    with session_scope() as s:
        j = Job(id=job_id, kind=kind, ref_id=ref_id, status="queued", workspace_id=ws, requested_by=user,
                max_retries=max(0, max_retries), logs=[], result_refs=[], resource_usage={"backend": "rq" if remote else "inline"})
        _log(j, "queued" + (f" on Redis queue '{_BUILDERS[kind][1]}'" if remote else ""))
        s.add(j)
    if before_dispatch:
        before_dispatch(job_id)
    if remote:
        try:
            _enqueue(job_id, kind, ref_id, payload or {}, ws, user)
        except AppError:
            try:  # let the owning record (experiment, study…) leave its "queued" state so it can be re-run
                _, done = _BUILDERS[kind][0](ref_id, payload or {})
                if done:
                    done("failed")
            except Exception:  # noqa: BLE001
                log.exception("on_done after enqueue failure")
            raise
        return job_id
    if fn is None:
        if kind not in _BUILDERS:
            raise AppError("JOB_KIND_UNKNOWN", f"Unknown job kind '{kind}'")
        fn, on_done = _BUILDERS[kind][0](ref_id, payload or {})
    _cancel_flags[job_id] = threading.Event()
    ctx_vars = contextvars.copy_context()  # carry the workspace scope into the worker thread
    _get_executor().submit(ctx_vars.run, _run, job_id, fn, on_done)
    return job_id


# ---------------------------------------------------------------- Redis + RQ
def redis_conn():  # type: ignore[no-untyped-def]
    from redis import Redis

    return Redis.from_url(get_settings().redis_url)


_test_conn: Any = None  # tests inject a fakeredis connection here


def _enqueue(job_id: str, kind: str, ref_id: str, payload: dict[str, Any], ws: str, user: str) -> None:
    from rq import Queue

    st = get_settings()
    try:
        q = Queue(_BUILDERS[kind][1], connection=_test_conn or redis_conn())
        q.enqueue("app.workers.jobs.execute_queued", job_id, kind, ref_id, payload, ws, user,
                  job_id=job_id, job_timeout=st.job_timeout_s, result_ttl=3600, failure_ttl=86400,
                  description=f"{kind} {ref_id}")
    except Exception as e:  # noqa: BLE001 — Redis down: the job must not stay "queued" forever
        with session_scope() as s:
            j = s.get(Job, job_id)
            if j:
                j.status, j.error, j.error_code, j.finished_at = "failed", f"無法連線到 Redis：{type(e).__name__}", "QUEUE_UNAVAILABLE", utcnow()
                _log(j, "failed: queue unavailable")
        raise AppError("QUEUE_UNAVAILABLE", "背景工作佇列（Redis）連不上；請確認 redis 與 worker 服務有啟動。", status_code=503) from e


def execute_queued(job_id: str, kind: str, ref_id: str, payload: dict[str, Any], ws: str, user: str) -> str:
    """Entry point called by an RQ worker (in its forked work horse)."""
    from ..core.scope import use_workspace
    from ..storage.db import dispose_after_fork

    dispose_after_fork()
    with use_workspace(ws, user):
        builder = _BUILDERS[kind][0]
        try:
            fn, on_done = builder(ref_id, payload)
        except Exception as e:  # noqa: BLE001
            with session_scope() as s:
                j = s.get(Job, job_id)
                if j:
                    j.status, j.error, j.error_code, j.finished_at = "failed", f"{type(e).__name__}: {str(e)[:300]}", "JOB_BUILD_FAILED", utcnow()
            raise
        _run(job_id, fn, on_done)
    return job_id


def queue_status() -> dict[str, Any]:
    """For /health: which backend, whether Redis answers, how many workers are listening."""
    out: dict[str, Any] = {"backend": backend()}
    if out["backend"] != "rq":
        return out
    try:
        from rq import Queue, Worker

        conn = _test_conn or redis_conn()
        conn.ping()
        out["redis"] = "ok"
        out["workers"] = len(Worker.all(connection=conn))
        out["queued"] = {name: len(Queue(name, connection=conn)) for name in sorted({q for _, q in _BUILDERS.values()})}
    except Exception as e:  # noqa: BLE001
        out["redis"] = f"unavailable: {type(e).__name__}"
    return out


# ---------------------------------------------------------------- running a job (both backends)
class _Heartbeat:
    """Keeps `heartbeat_at` fresh while a task runs, even through long steps that never call ctx.progress()."""

    def __init__(self, job_id: str) -> None:
        self.job_id, self._stop = job_id, threading.Event()
        self._t = threading.Thread(target=self._loop, name=f"hb-{job_id}", daemon=True)

    def __enter__(self) -> _Heartbeat:
        self._t.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(HEARTBEAT_S):
            try:
                with session_scope() as s:
                    j = s.get(Job, self.job_id)
                    if j is None or j.status in JOB_TERMINAL:
                        return
                    j.heartbeat_at = utcnow()
            except Exception:  # noqa: BLE001 — a missed beat is not fatal
                log.debug("heartbeat failed for %s", self.job_id, exc_info=True)


def _run(job_id: str, fn: Task, on_done: Done | None) -> None:
    ctx = JobContext(job_id)
    status, error, code = "completed", None, None
    t0, cpu0 = time.monotonic(), time.thread_time()
    hb = _Heartbeat(job_id)
    try:
        ctx.check_cancelled()
        with session_scope() as s:
            j = s.get(Job, job_id)
            if j:
                j.status, j.started_at, j.heartbeat_at = "running", utcnow(), utcnow()
                _log(j, "running")
        hb.__enter__()
        while True:
            try:
                fn(ctx)
                break
            except (JobCancelled, AppError):
                raise
            except Exception as e:  # noqa: BLE001
                with session_scope() as s:
                    j = s.get(Job, job_id)
                    retry = j is not None and j.retry_count < j.max_retries
                    if retry and j is not None:
                        j.retry_count += 1
                        _log(j, f"attempt {j.retry_count} failed ({type(e).__name__}); retrying")
                if not retry:
                    raise
                ctx.check_cancelled()
    except JobCancelled:
        status, code = "cancelled", "CANCELLED"
    except AppError as e:
        status, error, code = "failed", e.message, e.code
    except Exception as e:  # noqa: BLE001
        log.exception("job %s failed", job_id)
        status, error, code = "failed", f"{type(e).__name__}: {str(e)[:300]}", "INTERNAL_ERROR"
    finally:
        hb.__exit__()
    with session_scope() as s:
        j = s.get(Job, job_id)
        if j:
            j.status, j.error, j.error_code, j.finished_at = status, error, code, utcnow()
            j.resource_usage = {**(j.resource_usage or {}), "wall_s": round(time.monotonic() - t0, 3),
                                "cpu_s": round(time.thread_time() - cpu0, 3)}
            if status == "completed":
                j.progress = 1.0
            _log(j, status + (f": {error}" if error else ""))
    _cancel_flags.pop(job_id, None)
    if on_done:
        try:
            on_done(status)
        except Exception:  # noqa: BLE001
            log.exception("on_done hook failed for job %s", job_id)


def get_job(job_id: str) -> dict[str, Any]:
    with session_scope() as s:
        return job_dict(get_scoped(s, Job, job_id))


def set_waiting_approval(job_id: str, message: str = "waiting for approval") -> None:
    with session_scope() as s:
        j = s.get(Job, job_id)
        if j and j.status not in JOB_TERMINAL:
            j.status = "waiting_approval"
            _log(j, message)


def cancel(job_id: str) -> dict[str, Any]:
    with session_scope() as s:
        j = get_scoped(s, Job, job_id)
        if j.status in JOB_TERMINAL:
            raise AppError("JOB_FINISHED", f"Job already {j.status}", status_code=409)
        j.cancel_requested = 1
        _log(j, "cancellation requested")
        if j.status in ("queued", "waiting_approval"):
            j.status, j.error_code, j.finished_at = "cancelled", "CANCELLED", utcnow()
    flag = _cancel_flags.get(job_id)
    if flag:
        flag.set()
    return get_job(job_id)


def recover_interrupted_jobs() -> int:
    """Mark jobs that can no longer finish as failed (INTERRUPTED).

    inline: after an API restart every queued/running job was lost with the thread pool.
    rq: queued jobs survive in Redis and running ones live in a worker, so only `running` jobs whose heartbeat
    is older than `job_stale_s` (worker killed, machine slept) are given up — the same check runs periodically.
    """
    from datetime import timedelta

    n = 0
    stale_before = utcnow() - timedelta(seconds=get_settings().job_stale_s)
    with session_scope() as s:
        if backend() == "rq":
            rows = [j for j in s.scalars(select(Job).where(Job.status == "running")).all()
                    if j.heartbeat_at is None or _aware(j.heartbeat_at) < stale_before]
            msg = "Worker stopped responding (no heartbeat)"
        else:
            rows = list(s.scalars(select(Job).where(Job.status.in_(ACTIVE))).all())
            msg = "Interrupted by server restart"
        for j in rows:
            j.status, j.error, j.error_code, j.finished_at = "failed", msg, "INTERRUPTED", utcnow()
            _log(j, f"failed: {msg.lower()}")
            n += 1
    return n


def _aware(d):  # type: ignore[no-untyped-def]
    from datetime import UTC

    return d if d.tzinfo else d.replace(tzinfo=UTC)


def shutdown() -> None:
    global _executor
    for f in _cancel_flags.values():
        f.set()
    if _executor:
        _executor.shutdown(wait=False, cancel_futures=True)
        _executor = None
