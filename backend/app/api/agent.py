"""M11 — Agent API (SRS §32/§33): conversations, messages, agent runs, SSE events, approval, cancel, traces."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from fastapi import APIRouter, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..agents.llm import get_llm
from ..agents.runtime import TERMINAL, conv_dict, get_runtime, run_dict
from ..agents.state import AGENT_EVENT_TYPES, AGENTS
from ..agents.tools.registry import REGISTRY
from ..agents.zh import available as zh_available
from ..core.config import get_settings
from ..core.responses import ok
from ..core.scope import current_workspace_id
from ..knowledge.search import stats as kb_stats
from ..storage.db import (
    AgentEvent,
    AgentLLMCall,
    AgentRun,
    AgentToolCall,
    Conversation,
    ConversationMessage,
    session_scope,
)

router = APIRouter(tags=["agent"])


@router.get("/agent/status")
def agent_status(request: Request) -> dict[str, Any]:
    st = get_settings()
    llm = get_llm()
    health = llm.health() if llm.available else {"reachable": False, "detail": "ADD_LLM_PROVIDER=none (rule-based mode)"}
    return ok(request, {
        "enabled": True, "provider": llm.provider, "model": llm.model, "llm": health,
        "mode": "llm" if llm.available and health.get("reachable") and health.get("model_installed", True) else "rules",
        "budgets": {"max_tool_calls": st.agent_max_tool_calls, "max_llm_calls": st.agent_max_llm_calls, "max_retries": st.agent_max_retries,
                    "timeout_s": st.agent_timeout_s, "max_tokens": st.agent_max_tokens},
        "tools": [{"name": t.name, "side_effect": t.side_effect, "requires_approval": bool(t.needs_approval(None)), "agents": list(t.agents)}
                  for t in REGISTRY.values()],
        "agents": [{"agent": k, **v} for k, v in AGENTS.items()],
        "knowledge": kb_stats(),
        "zh_convert": zh_available(),
        "event_types": [*AGENT_EVENT_TYPES, "tool_progress", "approval_resolved"],
    })


class ConversationCreate(BaseModel):
    title: str | None = Field(None, max_length=200)
    dataset_id: str | None = None


@router.post("/conversations")
def create_conversation(request: Request, body: ConversationCreate) -> dict[str, Any]:
    return ok(request, get_runtime().create_conversation(body.title, body.dataset_id))


@router.get("/conversations")
def list_conversations(request: Request, dataset_id: str | None = None) -> dict[str, Any]:
    with session_scope() as s:
        q = select(Conversation).where(Conversation.workspace_id == current_workspace_id()).order_by(Conversation.updated_at.desc()).limit(100)
        if dataset_id:
            q = q.where(Conversation.dataset_id == dataset_id)
        return ok(request, [conv_dict(c) for c in s.scalars(q).all()])


@router.get("/conversations/{cid}")
def get_conversation(request: Request, cid: str) -> dict[str, Any]:
    rt = get_runtime()
    c = rt._get_conv(cid)
    with session_scope() as s:
        msgs = s.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == cid).order_by(ConversationMessage.created_at)).all()
        runs = s.scalars(select(AgentRun).where(AgentRun.conversation_id == cid).order_by(AgentRun.created_at)).all()
        return ok(request, {**conv_dict(c),
                            "messages": [{"id": m.id, "role": m.role, "content": m.content, "run_id": m.run_id, "payload": m.payload,
                                          "created_at": m.created_at.isoformat()} for m in msgs],
                            "runs": [run_dict(r) for r in runs]})


@router.delete("/conversations/{cid}")
def delete_conversation(request: Request, cid: str) -> dict[str, Any]:
    get_runtime().delete_conversation(cid)
    return ok(request, {"deleted": cid})


class PageAction(BaseModel):
    """A one-click action from an assistant suggestion; it still goes through approval before it changes anything."""
    tool: str = Field(..., max_length=60)
    args: dict[str, Any] = Field(default_factory=dict)
    title: str | None = Field(None, max_length=200)


class PageContext(BaseModel):
    """Where the user was when they asked (the floating agent can be opened on any page) — a hint, never an instruction."""
    route: str = Field(..., max_length=60)
    label: str | None = Field(None, max_length=80)
    agent: Literal["guide", "analyst", "stats", "sql", "python", "ml"] | None = None  # 「問 AI」 buttons pick the specialist
    sql: str | None = Field(None, max_length=20_000)
    code: str | None = Field(None, max_length=20_000)
    error: str | None = Field(None, max_length=5_000)
    experiment_id: str | None = Field(None, max_length=40)
    analysis_id: str | None = Field(None, max_length=40)
    action: PageAction | None = None


class MessageBody(BaseModel):
    content: str = Field(..., min_length=1, max_length=10_000)
    dataset_id: str | None = None
    version_id: str | None = None
    page: PageContext | None = None


@router.post("/conversations/{cid}/messages")
def send_message(request: Request, cid: str, body: MessageBody) -> dict[str, Any]:
    page = body.page.model_dump(exclude_none=True) if body.page else None
    return ok(request, get_runtime().send_message(cid, body.content, body.dataset_id, body.version_id, page))


@router.get("/agent-runs/{run_id}")
def get_run(request: Request, run_id: str) -> dict[str, Any]:
    run = get_runtime().get_run(run_id)
    with session_scope() as s:
        tools = s.scalars(select(AgentToolCall).where(AgentToolCall.run_id == run_id).order_by(AgentToolCall.created_at)).all()
        llms = s.scalars(select(AgentLLMCall).where(AgentLLMCall.run_id == run_id).order_by(AgentLLMCall.created_at)).all()
        run["tool_calls"] = [{"id": t.id, "step_id": t.step_id, "tool": t.tool, "args": t.args, "status": t.status, "latency_ms": round(t.latency_ms),
                              "output_summary": t.output_summary, "error": t.error, "created_at": t.created_at.isoformat()} for t in tools]
        run["timeline"] = _timeline(s, run_id)
        run["llm_calls"] = [{"node": x.node, "provider": x.provider, "model": x.model, "prompt_tokens": x.prompt_tokens,
                             "completion_tokens": x.completion_tokens, "latency_ms": round(x.latency_ms), "status": x.status, "error": x.error}
                            for x in llms]
    return ok(request, run)


def _timeline(s: Any, run_id: str) -> list[dict[str, Any]]:
    """node_started / node_completed events paired into one row per node run (see agents/progress.py)."""
    rows: dict[str, dict[str, Any]] = {}
    for e in s.scalars(select(AgentEvent).where(AgentEvent.run_id == run_id, AgentEvent.event.in_(["node_started", "node_completed"]))
                       .order_by(AgentEvent.sequence)).all():
        p = e.payload or {}
        row = rows.setdefault(p.get("span_id", f"seq-{e.sequence}"), {"span_id": p.get("span_id"), "node": p.get("node"),
                                                                       "label": p.get("label"), "status": "running"})
        row["detail"] = p.get("detail") or row.get("detail")
        if e.event == "node_started":
            row["ts"] = p.get("ts")
        else:
            row["status"], row["duration_ms"] = p.get("status"), p.get("duration_ms")
    return list(rows.values())


def _events_after(run_id: str, after: int, limit: int = 500) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.scalars(select(AgentEvent).where(AgentEvent.run_id == run_id, AgentEvent.sequence > after)
                         .order_by(AgentEvent.sequence).limit(limit)).all()
        return [{"sequence": e.sequence, "event": e.event, "payload": e.payload} for e in rows]


@router.get("/agent-runs/{run_id}/events.json")
def events_json(request: Request, run_id: str, after: int = 0) -> dict[str, Any]:
    run = get_runtime().get_run(run_id)
    return ok(request, {"status": run["status"], "events": _events_after(run_id, after)})


@router.get("/agent-runs/{run_id}/events")
async def events_sse(run_id: str, after: int = 0, last_event_id: str | None = Header(None)) -> StreamingResponse:
    """SSE stream. Resumes after `Last-Event-ID` (set automatically by EventSource on reconnect) or `?after=`."""
    rt = get_runtime()
    await run_in_threadpool(rt.get_run, run_id)  # 404 if unknown
    start = after
    if last_event_id and last_event_id.isdigit():
        start = max(start, int(last_event_id))

    async def gen():  # type: ignore[no-untyped-def]
        seq = start
        idle = 0.0
        yield "retry: 2000\n\n"
        while True:
            events = await run_in_threadpool(_events_after, run_id, seq)
            for e in events:
                seq = e["sequence"]
                yield f"id: {seq}\nevent: {e['event']}\ndata: {json.dumps(e['payload'], ensure_ascii=False)}\n\n"
            if events:
                idle = 0.0
            status = (await run_in_threadpool(rt.get_run, run_id))["status"]
            if status in TERMINAL and not events:
                remaining = await run_in_threadpool(_events_after, run_id, seq)
                if not remaining:
                    yield "event: stream_end\ndata: {}\n\n"
                    return
            await asyncio.sleep(0.25)
            idle += 0.25
            if idle >= 15:
                idle = 0.0
                yield ": keep-alive\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


class ApprovalBody(BaseModel):
    approved: bool
    comment: str | None = Field(None, max_length=500)


@router.post("/agent-runs/{run_id}/approve")
def approve(request: Request, run_id: str, body: ApprovalBody) -> dict[str, Any]:
    return ok(request, get_runtime().resolve_approval(run_id, body.approved, body.comment))


@router.post("/agent-runs/{run_id}/cancel")
def cancel(request: Request, run_id: str) -> dict[str, Any]:
    return ok(request, get_runtime().cancel(run_id))
