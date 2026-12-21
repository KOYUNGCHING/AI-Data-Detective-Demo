"""Agent state and event contract (AGENT_SPEC §5, §12).

State holds references and small summaries only — never DataFrames, whole tables or chart JSON.
"""
from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

AGENT_EVENT_TYPES = [
    "run_started", "plan_created", "tool_started", "tool_completed", "approval_required",
    "message_delta", "artifact_created", "reflection_completed", "run_completed", "run_failed",
    "node_started", "node_completed",  # LangGraph progress timeline (agents/progress.py)
    # v2 (multi-agent)
    "agent_selected", "handoff", "citation", "code_draft", "diagnosis", "review_completed",
]

# AGENT_SPEC §4.2 — code, display name, one-line role
AGENTS: dict[str, dict[str, str]] = {
    "guide": {"name": "導覽員", "icon": "🧭", "role": "平台功能與方法知識"},
    "analyst": {"name": "分析師", "icon": "📊", "role": "多步驟資料工作"},
    "stats": {"name": "統計顧問", "icon": "📐", "role": "選方法、檢查假設、執行與解讀檢定"},
    "sql": {"name": "SQL 工程師", "icon": "🗄", "role": "查答案、寫 SQL、修 SQL"},
    "python": {"name": "Python 工程師", "icon": "🐍", "role": "寫、跑、修 Python"},
    "ml": {"name": "ML 教練", "icon": "🎓", "role": "教學、診斷、優化、特徵建議"},
}


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    conversation_id: str
    workspace_id: str
    dataset_id: str | None
    dataset_version_id: str | None
    current_intent: str | None
    plan: dict[str, Any] | None
    step_index: int
    selected_columns: list[str]
    feature_set_id: str | None
    experiment_ids: list[str]
    artifact_ids: list[str]
    tool_results: list[dict[str, Any]]
    artifacts: list[dict[str, Any]]
    pending_approval: dict[str, Any] | None
    reflection: dict[str, Any] | None
    retry_count: int
    response: dict[str, Any] | None
    task: dict[str, Any]
    last_sql: str | None
    summary: str
    revise_feedback: list[str]
    page_context: dict[str, Any] | None  # page the user asked from; a hint, never an instruction
    # ---- v2
    agent: str | None
    route: dict[str, Any]
    queue: list[dict[str, Any]]
    handoffs: list[dict[str, Any]]
    handoff: dict[str, Any] | None  # set by a specialist that wants someone else to continue
    drafts: list[dict[str, Any]]
    citations: list[dict[str, Any]]
    code_drafts: list[dict[str, Any]]
    steps_log: list[dict[str, Any]]  # public steps of every specialist in this run (UI + outcome.plan)
    diagnosis_id: str | None
    review: dict[str, Any] | None
    streamed: bool
