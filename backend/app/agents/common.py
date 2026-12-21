"""Helpers shared by the main graph and every specialist (AGENT_SPEC §7)."""
from __future__ import annotations

import time
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig

from ..core.errors import AppError
from ..data_engine.profiling import infer_semantic_type
from ..data_engine.utils import df_to_records
from ..storage import datasets as svc
from ..storage import files
from . import run_context as rc
from .planning import Context
from .state import AgentState
from .tools.registry import REGISTRY, ToolContext, ToolResult


def run_id_of(config: RunnableConfig) -> str:
    return config["configurable"]["run_id"]


def context_of(state: AgentState) -> Context:
    v = svc.get_version(state["dataset_id"], state.get("dataset_version_id"))
    df = files.read_version(v.id)
    overrides = v.semantic_overrides or {}
    cols = []
    for c in df.columns:
        s = df[c]
        cols.append({"name": c, "dtype": str(s.dtype), "semantic_type": overrides.get(c) or infer_semantic_type(c, s),
                     "unique": int(s.nunique()), "null_rate": round(float(s.isna().mean()), 4)})
    return Context(columns=cols, row_count=len(df), task=state.get("task") or {}, experiment_ids=state.get("experiment_ids") or [],
                   last_sql=state.get("last_sql"))


def sample_rows(state: AgentState, n: int = 3) -> list[dict[str, Any]]:
    df = files.read_version(svc.get_version(state["dataset_id"], state.get("dataset_version_id")).id)
    return [{k: (str(v)[:40] if v is not None else None) for k, v in r.items()} for r in df_to_records(df.head(n))]


def history(state: AgentState, n: int = 6) -> str:
    msgs = [m for m in state.get("messages", []) if isinstance(m, (HumanMessage, AIMessage))][:-1][-n:]
    return "\n".join(f"{'user' if isinstance(m, HumanMessage) else 'assistant'}: {str(m.content)[:500]}" for m in msgs)


def last_user(state: AgentState) -> str:
    for m in reversed(state.get("messages", [])):
        if isinstance(m, HumanMessage):
            return str(m.content)
    return ""


def tool_ctx(state: AgentState, run_id: str, step_id: str = "") -> ToolContext:
    def progress(msg: str) -> None:
        rc.emit(run_id, "tool_progress", {"step_id": step_id, "message": msg})

    return ToolContext(dataset_id=state["dataset_id"] or "", version_id=state.get("dataset_version_id") or "", run_id=run_id,
                       is_cancelled=lambda: rc.is_cancelled(run_id), progress=progress)


def brief(summary: dict[str, Any]) -> dict[str, Any]:
    keys = ("analysis_id", "result_id", "experiment_id", "comparison_id", "new_version_id", "row_count", "rows", "columns",
            "p_value", "primary_metric", "primary_metric_value", "status", "best_experiment_id", "affected_rows", "attempts")
    return {k: summary[k] for k in keys if k in summary and not isinstance(summary[k], (list, dict))}


class Session:
    """A specialist's tool calls inside one node: events, metering, logging and the state updates they produce."""

    def __init__(self, state: AgentState, config: RunnableConfig, agent: str) -> None:
        self.state, self.run_id, self.agent = state, run_id_of(config), agent
        self.steps: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []
        self.artifacts: list[dict[str, Any]] = []
        self.extra: dict[str, Any] = {}
        self._n = len(state.get("steps_log") or [])

    def budget(self) -> str | None:
        return rc.budget_problem(self.run_id)

    def call(self, tool: str, args: dict[str, Any], purpose: str = "", quiet: bool = False) -> ToolResult:
        """Run one registered tool for this specialist. Raises AppError (already recorded) on failure."""
        spec = REGISTRY.get(tool)
        if spec is None or self.agent not in spec.agents:
            raise AppError("TOOL_NOT_ALLOWED", f"{self.agent} cannot use {tool}")
        if spec.needs_approval(None):
            raise AppError("NEEDS_APPROVAL", f"{tool} must go through approval")  # specialists propose; the executor runs it
        problem = self.budget()
        if problem:
            raise AppError("BUDGET", problem)
        self._n += 1
        sid = f"{self.agent[0]}{self._n}"
        step = {"id": sid, "tool": tool, "args": args, "purpose": purpose, "status": "pending", "agent": self.agent}
        rc.meter(self.run_id).tool_calls += 1
        if not quiet:
            rc.emit(self.run_id, "tool_started", {"step_id": sid, "tool": tool, "purpose": purpose, "args": args, "agent": self.agent})
        t0 = time.perf_counter()
        try:
            res = spec.fn(tool_ctx(self.state, self.run_id, sid), spec.parse(args))
        except AppError as e:
            ms = (time.perf_counter() - t0) * 1000
            step.update({"status": "failed", "error": e.message, "error_code": e.code})
            rc.log_tool(self.run_id, sid, tool, args, "failed", ms, None, f"{e.code}: {e.message}")
            self.results.append({"step_id": sid, "tool": tool, "status": "failed", "error": e.message, "error_code": e.code})
            self.steps.append(step)
            if not quiet:
                rc.emit(self.run_id, "tool_completed", {"step_id": sid, "tool": tool, "status": "failed", "error": e.message, "agent": self.agent})
            raise
        ms = (time.perf_counter() - t0) * 1000
        step.update({"status": "completed", "latency_ms": round(ms)})
        rc.log_tool(self.run_id, sid, tool, args, "completed", ms, res.summary, None)
        self.results.append({"step_id": sid, "tool": tool, "status": "completed", "summary": res.summary})
        for a in res.artifacts:
            self.artifacts.append({**a, "step_id": sid})
            rc.emit(self.run_id, "artifact_created", {"step_id": sid, **{k: v for k, v in a.items() if k not in ("rows", "result")}})
        for k in ("dataset_version_id", "last_sql", "feature_set_id", "task"):
            if k in res.state and res.state[k] is not None:
                self.extra[k] = res.state[k]
        if res.state.get("experiment_ids"):
            self.extra["experiment_ids"] = [*(self.state.get("experiment_ids") or []), *res.state["experiment_ids"]][-50:]
        self.steps.append(step)
        if not quiet:
            rc.emit(self.run_id, "tool_completed", {"step_id": sid, "tool": tool, "status": "completed", "latency_ms": round(ms),
                                                    "result": brief(res.summary), "agent": self.agent})
        return res

    def updates(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(self.extra)
        if self.results:
            out["tool_results"] = [*(self.state.get("tool_results") or []), *self.results]
        if self.artifacts:
            out["artifacts"] = [*(self.state.get("artifacts") or []), *self.artifacts]
        if self.steps:
            out["steps_log"] = [*(self.state.get("steps_log") or []), *self.steps]
        return out


def draft(state: AgentState, agent: str, text: str, **extra: Any) -> list[dict[str, Any]]:
    return [*(state.get("drafts") or []), {"agent": agent, "text": text, **extra}]
