"""Agent runtime: runs the graph in background threads, persists ordered events, handles approval and cancel.

* Checkpoints: SQLite (``<data_dir>/agent_checkpoints.db``) keyed by thread_id = conversation_id, so
  multi-turn context and pending approvals survive a server restart.
* Events (SRS §33) are stored with a per-run sequence number; the SSE endpoint replays from any
  sequence, so clients can reconnect, de-duplicate and keep order.
"""
from __future__ import annotations

import contextvars
import logging
import sqlite3
import threading
import time
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from sqlalchemy import func, select

from ..core.config import get_settings
from ..core.errors import AppError, not_found
from ..core.responses import new_id
from ..core.scope import current_workspace_id
from ..data_engine.utils import to_jsonable
from ..storage import datasets as svc
from ..storage.db import AgentEvent, AgentRun, Conversation, ConversationMessage, session_scope, utcnow
from ..storage.scope import get_scoped
from . import run_context as rc
from .graph import build_graph
from .llm import get_llm

log = logging.getLogger("add.agent")
TERMINAL = {"completed", "failed", "cancelled"}


class _EventWriter:
    """Persists events in order; coalesces message_delta chunks to keep the event table small."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.lock = threading.Lock()
        with session_scope() as s:
            self.seq = int(s.scalar(select(func.coalesce(func.max(AgentEvent.sequence), 0)).where(AgentEvent.run_id == run_id)) or 0)
        self.buf = ""
        self.buf_t = 0.0

    def __call__(self, event: str, payload: dict[str, Any]) -> None:
        with self.lock:
            if event == "message_delta":
                if not self.buf:
                    self.buf_t = time.time()
                self.buf += payload.get("delta", "")
                if len(self.buf) >= 48 or time.time() - self.buf_t > 0.15:
                    self._flush()
                return
            self._flush()
            self._write(event, payload)

    def flush(self) -> None:
        with self.lock:
            self._flush()

    def _flush(self) -> None:
        if self.buf:
            text, self.buf = self.buf, ""
            self._write("message_delta", {"delta": text})

    def _write(self, event: str, payload: dict[str, Any]) -> None:
        self.seq += 1
        with session_scope() as s:
            s.add(AgentEvent(run_id=self.run_id, sequence=self.seq, event=event,
                             payload=to_jsonable({"agent_run_id": self.run_id, "sequence": self.seq, **payload})))


class AgentRuntime:
    def __init__(self) -> None:
        st = get_settings()
        st.ensure_dirs()
        self._conn = sqlite3.connect(str(st.data_dir / "agent_checkpoints.db"), check_same_thread=False)
        self.checkpointer = SqliteSaver(self._conn)
        self.graph = build_graph(self.checkpointer)
        self._conv_locks: dict[str, threading.Lock] = {}
        self._threads: dict[str, threading.Thread] = {}

    # ---------------------------------------------------------------- conversations
    def create_conversation(self, title: str | None, dataset_id: str | None) -> dict[str, Any]:
        if dataset_id:
            svc.get_dataset(dataset_id)
        cid = new_id("conv")
        with session_scope() as s:
            c = Conversation(id=cid, workspace_id=current_workspace_id(), title=(title or "新對話")[:200], dataset_id=dataset_id)
            s.add(c)
            s.flush()
            return conv_dict(c)

    def delete_conversation(self, cid: str) -> None:
        self._get_conv(cid)
        with session_scope() as s:
            if s.scalars(select(AgentRun).where(AgentRun.conversation_id == cid, AgentRun.status.in_(["queued", "running"]))).first():
                raise AppError("RUN_IN_PROGRESS", "A run is in progress in this conversation; cancel it first.", status_code=409)
            for m in s.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == cid)).all():
                s.delete(m)
            c = s.get(Conversation, cid)
            if c:
                s.delete(c)
        try:
            self.checkpointer.delete_thread(cid)
        except Exception:  # noqa: BLE001
            log.warning("could not delete checkpoint thread %s", cid)

    def _get_conv(self, cid: str) -> Conversation:
        with session_scope() as s:
            c = s.get(Conversation, cid)
            if c is None or c.workspace_id != current_workspace_id():
                raise not_found("Conversation", cid)
            return c

    # ---------------------------------------------------------------- runs
    def send_message(self, cid: str, content: str, dataset_id: str | None, version_id: str | None,
                     page: dict[str, Any] | None = None) -> dict[str, Any]:
        conv = self._get_conv(cid)
        dataset_id = dataset_id or conv.dataset_id
        if not dataset_id:
            raise AppError("DATASET_REQUIRED", "Select a dataset before asking the agent.", status_code=400)
        v = svc.get_version(dataset_id, version_id)
        lock = self._conv_locks.setdefault(cid, threading.Lock())
        if not lock.acquire(blocking=False):
            raise AppError("RUN_IN_PROGRESS", "The agent is still working on the previous message.", status_code=409)
        try:
            with session_scope() as s:
                busy = s.scalars(select(AgentRun).where(AgentRun.conversation_id == cid,
                                                        AgentRun.status.in_(["queued", "running", "waiting_approval"]))).first()
                if busy:
                    msg = "Approve or reject the pending step first." if busy.status == "waiting_approval" else "The agent is still working on the previous message."
                    raise AppError("RUN_IN_PROGRESS", msg, status_code=409, details={"agent_run_id": busy.id, "status": busy.status})
            run_id = new_id("ar")
            llm = get_llm()
            with session_scope() as s:
                s.add(AgentRun(id=run_id, conversation_id=cid, trace_id=new_id("tr"), status="queued", dataset_id=dataset_id,
                               dataset_version_id=v.id, user_message=content[:10_000], model_provider=llm.provider, model_name=llm.model))
                msg_id = new_id("msg")
                s.add(ConversationMessage(id=msg_id, conversation_id=cid, role="user", content=content[:10_000], run_id=run_id))
                c = s.get(Conversation, cid)
                assert c is not None
                if c.title == "新對話":
                    c.title = content.strip().splitlines()[0][:40] or "新對話"
                c.dataset_id, c.updated_at = dataset_id, utcnow()
        finally:
            lock.release()

        config = self._config(cid, run_id)
        inp: dict[str, Any] = {"messages": [HumanMessage(content=content[:10_000])], "conversation_id": cid,
                               "workspace_id": current_workspace_id(), "dataset_id": dataset_id, "dataset_version_id": v.id,
                               "page_context": page}
        prev = self.graph.get_state(config).values
        if prev.get("dataset_id") and prev.get("dataset_id") != dataset_id:
            inp.update({"task": {}, "experiment_ids": [], "last_sql": None})  # new dataset: drop dataset-specific context
        self._start(run_id, inp, config, first=True)
        return {"agent_run_id": run_id, "message_id": msg_id, "conversation_id": cid}

    def _config(self, cid: str, run_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": cid, "run_id": run_id}, "recursion_limit": 80}

    def _start(self, run_id: str, inp: Any, config: dict[str, Any], first: bool) -> None:
        writer = _EventWriter(run_id)
        rc.register(run_id, writer)
        if first:
            writer("run_started", {"conversation_id": config["configurable"]["thread_id"]})
        ctx_vars = contextvars.copy_context()  # keep the request's workspace scope inside the agent thread
        t = threading.Thread(target=ctx_vars.run, args=(self._drive, run_id, inp, config, writer), daemon=True, name=f"agent-{run_id}")
        self._threads[run_id] = t
        t.start()

    def _drive(self, run_id: str, inp: Any, config: dict[str, Any], writer: _EventWriter) -> None:
        self._set(run_id, status="running")
        try:
            for _ in self.graph.stream(inp, config, stream_mode="updates"):
                pass
            snap = self.graph.get_state(config)
            interrupts = [i for t in snap.tasks for i in (t.interrupts or [])]
            writer.flush()
            if interrupts:
                req = interrupts[0].value
                self._set(run_id, status="waiting_approval", pending_approval=to_jsonable(req), plan=(snap.values.get("plan") or {}))
                writer("approval_required", {"approval": to_jsonable(req)})
                return
            values = snap.values
            resp = values.get("response") or {"text": ""}
            cancelled = rc.is_cancelled(run_id)
            with session_scope() as s:
                mid = new_id("msg")
                s.add(ConversationMessage(id=mid, conversation_id=config["configurable"]["thread_id"], role="assistant",
                                          content=resp.get("text", ""), run_id=run_id, payload=to_jsonable(resp)))
            m = rc.meter(run_id)
            self._set(run_id, status="cancelled" if cancelled else "completed", outcome=to_jsonable(resp), plan=values.get("plan") or {},
                      pending_approval=None, finished_at=utcnow(), llm_calls=m.llm_calls, tool_calls=m.tool_calls, tokens=m.tokens)
            writer("run_completed", {"message_id": mid, "status": "cancelled" if cancelled else "completed", "response": to_jsonable(resp),
                                     "usage": {"llm_calls": m.llm_calls, "tool_calls": m.tool_calls, "tokens": m.tokens}})
        except Exception as e:  # noqa: BLE001
            log.exception("agent run %s failed", run_id)
            writer.flush()
            msg = e.message if isinstance(e, AppError) else "The agent run failed unexpectedly."
            self._set(run_id, status="failed", error=f"{type(e).__name__}: {str(e)[:500]}", finished_at=utcnow())
            writer("run_failed", {"error": msg})
        finally:
            if self._status(run_id) != "waiting_approval":
                rc.unregister(run_id)

    def resolve_approval(self, run_id: str, approved: bool, comment: str | None = None) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run["status"] != "waiting_approval":
            raise AppError("NOT_WAITING", f"Run is {run['status']}, not waiting for approval", status_code=409)
        self._set(run_id, status="running", pending_approval=None)
        config = self._config(run["conversation_id"], run_id)
        writer = _EventWriter(run_id)
        rc.register(run_id, writer)
        rc.restart_clock(run_id)
        writer("approval_resolved", {"approved": approved, "comment": (comment or "")[:500]})
        self._start(run_id, Command(resume={"approved": approved, "comment": comment}), config, first=False)
        return {"agent_run_id": run_id, "approved": approved}

    def cancel(self, run_id: str) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run["status"] in TERMINAL:
            raise AppError("RUN_FINISHED", f"Run already {run['status']}", status_code=409)
        rc.cancel(run_id)
        if run["status"] == "waiting_approval":  # finish the graph cleanly as a rejection
            self.resolve_approval(run_id, approved=False, comment="cancelled")
        return {"agent_run_id": run_id, "cancel_requested": True}

    # ---------------------------------------------------------------- reads
    def _status(self, run_id: str) -> str:
        with session_scope() as s:
            r = s.get(AgentRun, run_id)
            return r.status if r else "missing"

    def _set(self, run_id: str, **fields: Any) -> None:
        with session_scope() as s:
            r = s.get(AgentRun, run_id)
            if r:
                for k, v in fields.items():
                    setattr(r, k, v)

    def get_run(self, run_id: str) -> dict[str, Any]:
        with session_scope() as s:
            return run_dict(get_scoped(s, AgentRun, run_id))

    def recover(self) -> None:
        """Runs interrupted by a restart cannot continue mid-node; pending approvals can (checkpointed)."""
        with session_scope() as s:
            for r in s.scalars(select(AgentRun).where(AgentRun.status.in_(["queued", "running"]))).all():
                r.status, r.error, r.finished_at = "failed", "Interrupted by server restart", utcnow()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass


def conv_dict(c: Conversation) -> dict[str, Any]:
    return {"id": c.id, "title": c.title, "dataset_id": c.dataset_id, "created_at": c.created_at.isoformat(), "updated_at": c.updated_at.isoformat()}


def run_dict(r: AgentRun) -> dict[str, Any]:
    return {"id": r.id, "conversation_id": r.conversation_id, "trace_id": r.trace_id, "status": r.status, "dataset_id": r.dataset_id,
            "dataset_version_id": r.dataset_version_id, "user_message": r.user_message, "plan": r.plan, "outcome": r.outcome,
            "pending_approval": r.pending_approval, "error": r.error, "model_provider": r.model_provider, "model_name": r.model_name,
            "usage": {"llm_calls": r.llm_calls, "tool_calls": r.tool_calls, "tokens": r.tokens},
            "created_at": r.created_at.isoformat(), "finished_at": r.finished_at.isoformat() if r.finished_at else None}


_runtime: AgentRuntime | None = None
_rt_lock = threading.Lock()


def get_runtime() -> AgentRuntime:
    global _runtime
    with _rt_lock:
        if _runtime is None:
            _runtime = AgentRuntime()
        return _runtime


def reset_runtime() -> None:
    global _runtime
    with _rt_lock:
        if _runtime is not None:
            _runtime.close()
        _runtime = None
