"""Per-run side channel shared by graph nodes and the runtime: events, cancellation, budgets, traces.

Graph state is checkpointed, so it only holds lightweight, serialisable references. Anything live
(event sinks, cancel flags, meters) is kept here, keyed by agent_run_id from the LangGraph config.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from ..core.config import get_settings
from ..core.responses import new_id
from ..storage.db import AgentLLMCall, AgentToolCall, session_scope
from .llm import LLMClient, LLMError, LLMResult, Message, Meter, _last_usage, get_llm

_sinks: dict[str, Callable[[str, dict[str, Any]], None]] = {}
_cancel: dict[str, threading.Event] = {}
_meters: dict[str, Meter] = {}
_started: dict[str, float] = {}


class BudgetExceeded(Exception):
    pass


def register(run_id: str, sink: Callable[[str, dict[str, Any]], None]) -> None:
    _sinks[run_id] = sink
    _cancel.setdefault(run_id, threading.Event())
    _meters.setdefault(run_id, Meter())
    _started.setdefault(run_id, time.time())


def restart_clock(run_id: str) -> None:
    """Time spent waiting for a human approval does not count against the run's time budget."""
    _started[run_id] = time.time()


def unregister(run_id: str) -> None:
    _sinks.pop(run_id, None)


def emit(run_id: str, event: str, payload: dict[str, Any]) -> None:
    sink = _sinks.get(run_id)
    if sink:
        sink(event, payload)


def cancel(run_id: str) -> None:
    _cancel.setdefault(run_id, threading.Event()).set()


def is_cancelled(run_id: str) -> bool:
    f = _cancel.get(run_id)
    return bool(f and f.is_set())


def meter(run_id: str) -> Meter:
    return _meters.setdefault(run_id, Meter())


def elapsed(run_id: str) -> float:
    return time.time() - _started.get(run_id, time.time())


def budget_problem(run_id: str) -> str | None:
    st = get_settings()
    m = meter(run_id)
    if is_cancelled(run_id):
        return "cancelled"
    if m.tool_calls >= st.agent_max_tool_calls:
        return f"tool-call budget reached ({st.agent_max_tool_calls})"
    if elapsed(run_id) > st.agent_timeout_s:
        return f"time budget reached ({st.agent_timeout_s:.0f}s)"
    if m.tokens >= st.agent_max_tokens:
        return f"token budget reached ({st.agent_max_tokens})"
    return None


def llm_call(run_id: str, node: str, messages: list[Message], json_schema: dict[str, Any] | None = None,
             max_tokens: int = 1500, client: LLMClient | None = None) -> LLMResult:
    """Metered, budget-checked, traced LLM call. Raises LLMError (callers fall back to rules)."""
    st = get_settings()
    client = client or get_llm()
    if not client.available:
        raise LLMError("no language model configured")
    m = meter(run_id)
    if m.llm_calls >= st.agent_max_llm_calls or m.tokens >= st.agent_max_tokens:
        raise LLMError("LLM budget for this run is exhausted")
    m.llm_calls += 1
    status, err, res = "ok", None, None
    try:
        res = client.complete(messages, json_schema=json_schema, max_tokens=max_tokens)
        m.prompt_tokens += res.prompt_tokens
        m.completion_tokens += res.completion_tokens
        return res
    except LLMError as e:
        status, err = "error", str(e)[:500]
        raise
    finally:
        _log_llm(run_id, node, client, res, status, err)


def llm_stream(run_id: str, node: str, messages: list[Message], on_chunk: Callable[[str], None], max_tokens: int = 1500) -> str:
    st = get_settings()
    client = get_llm()
    if not client.available:
        raise LLMError("no language model configured")
    m = meter(run_id)
    if m.llm_calls >= st.agent_max_llm_calls:
        raise LLMError("LLM budget for this run is exhausted")
    m.llm_calls += 1
    t0 = time.perf_counter()
    parts: list[str] = []
    stream_usage = [0, 0]
    status, err = "ok", None
    try:
        for chunk in client.stream(messages, max_tokens=max_tokens):
            if is_cancelled(run_id):
                break
            parts.append(chunk)
            on_chunk(chunk)
        text = "".join(parts)
        usage = getattr(_last_usage, "value", None)  # set by providers that report usage at end of stream (Ollama)
        _last_usage.value = None
        p_tok, c_tok = usage if usage else (sum(len(x["content"]) for x in messages) // 4, len(text) // 4)
        m.prompt_tokens += p_tok
        m.completion_tokens += c_tok
        stream_usage[0], stream_usage[1] = p_tok, c_tok
        return text
    except LLMError as e:
        status, err = "error", str(e)[:500]
        raise
    finally:
        _log_llm(run_id, node, client, LLMResult("".join(parts), prompt_tokens=stream_usage[0], completion_tokens=stream_usage[1],
                                                 latency_ms=(time.perf_counter() - t0) * 1000, model=client.model), status, err)


def _log_llm(run_id: str, node: str, client: LLMClient, res: LLMResult | None, status: str, err: str | None) -> None:
    try:
        with session_scope() as s:
            s.add(AgentLLMCall(id=new_id("llm"), run_id=run_id, node=node, provider=client.provider, model=client.model,
                               prompt_tokens=res.prompt_tokens if res else 0, completion_tokens=res.completion_tokens if res else 0,
                               latency_ms=res.latency_ms if res else 0.0, status=status, error=err))
    except Exception:  # noqa: BLE001 — tracing must never break the run
        pass


def log_tool(run_id: str, step_id: str, tool: str, args: dict[str, Any], status: str, latency_ms: float,
             summary: dict[str, Any] | None, error: str | None) -> str:
    import json

    call_id = new_id("tc")
    try:
        with session_scope() as s:
            s.add(AgentToolCall(id=call_id, run_id=run_id, step_id=step_id, tool=tool,
                                args=json.loads(json.dumps(args, default=str)[:2000]) if len(json.dumps(args, default=str)) <= 2000 else {"truncated": json.dumps(args, default=str)[:2000]},
                                status=status, latency_ms=latency_ms,
                                output_summary={"keys": sorted((summary or {}).keys())[:30], "preview": json.dumps(summary, default=str, ensure_ascii=False)[:1500]} if summary else None,
                                error=error))
    except Exception:  # noqa: BLE001
        pass
    return call_id
