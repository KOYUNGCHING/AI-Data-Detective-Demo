"""Live progress of a run: which LangGraph node is running, what it is doing, how long it took.

Every node is wrapped by `traced()`. The wrapper emits two events through the run's event stream
(persisted, replayed on reconnect, same as every other agent event):

    node_started   {span_id, node, label, detail, ts}
    node_completed {span_id, node, label, detail, status, duration_ms}

`status` is completed | failed | waiting (an approval interrupt paused the graph here).
The UI shows them as a timeline; the same spans can later be exported to Langfuse.
"""
from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphBubbleUp

from . import run_context as rc

# What each node is called in the UI, and what it says while it runs.
NODES: dict[str, tuple[str, str]] = {
    "load_context": ("讀取資料", "正在讀取資料集與對話記憶…"),
    "route": ("判斷意圖", "正在判斷你想做什麼…"),
    "supervisor": ("分派專家", "正在判斷該由哪位專家回答…"),
    "guide": ("導覽員", "正在查平台文件…"),
    "stats": ("統計顧問", "正在選擇並執行統計方法…"),
    "sql": ("SQL 工程師", "正在撰寫與檢查 SQL…"),
    "python": ("Python 工程師", "正在撰寫與執行程式…"),
    "ml": ("ML 教練", "正在診斷模型…"),
    "reviewer": ("審稿", "正在核對數字、出處與用語…"),
    "finalize": ("完成", "正在整理回答…"),
    "plan": ("規劃", "正在排出要用的工具與步驟…"),
    "approval": ("等待核准", "這一步會修改資料或訓練模型，等你核准…"),
    "execute": ("執行工具", "正在執行…"),
    "reflect": ("檢查", "正在檢查結果的可靠性…"),
    "compose": ("撰寫回答", "正在把結果寫成回答…"),
}

TOOL_LABELS: dict[str, str] = {
    "inspect_dataset": "檢查資料", "run_eda": "Auto EDA", "run_statistical_test": "統計檢定", "execute_sql": "執行 SQL",
    "query_data": "產生並執行 SQL", "preview_cleaning": "預覽清理", "apply_cleaning": "套用清理", "list_models": "列出模型",
    "train_model": "訓練模型", "clone_experiment": "沿用設定重新訓練", "compare_experiments": "比較實驗",
    "suggest_features": "建議特徵", "preview_features": "預覽特徵", "create_feature_set": "建立特徵集",
    "list_experiments": "列出實驗",
}

INTENT_LABELS: dict[str, str] = {
    "analysis": "資料分析", "eda": "資料分析", "sql": "查詢資料", "statistics": "統計檢定", "cleaning": "資料清理", "ml": "建模",
    "compare": "比較實驗", "features": "特徵工程", "chat": "一般問答",
}

Describe = Callable[[dict[str, Any]], str | None]
Summarise = Callable[[dict[str, Any], dict[str, Any]], str | None]


def _current_step(state: dict[str, Any]) -> dict[str, Any] | None:
    steps = (state.get("plan") or {}).get("steps") or []
    i = state.get("step_index", 0)
    return steps[i] if 0 <= i < len(steps) else None


def _describe_step(state: dict[str, Any]) -> str | None:
    step = _current_step(state)
    if not step:
        return None
    label = TOOL_LABELS.get(step["tool"], step["tool"])
    return f"{label}：{step['purpose']}" if step.get("purpose") else f"正在{label}…"


def _summarise(node: str, state: dict[str, Any], out: dict[str, Any]) -> str | None:
    """One line saying what the node decided, shown once it finishes."""
    out = out or {}
    if node == "route":
        intent = out.get("current_intent")
        return f"看起來是：{INTENT_LABELS.get(intent, intent)}" if intent else None
    if node == "supervisor":
        from .state import AGENTS

        a = out.get("agent")
        r = out.get("route") or {}
        if a in AGENTS:
            return f"交給{AGENTS[a]['name']}" + (f"：{r.get('reason')}" if r.get("reason") else "")
        return "需要先問你一個問題" if a == "__review__" and out.get("drafts") else None
    if node in ("guide", "stats", "sql", "python", "ml"):
        d = (out.get("drafts") or [])[-1:] or [{}]
        steps = [x for x in (out.get("steps_log") or []) if x.get("agent") == node]
        return f"完成（{len(steps)} 個工具步驟）" if d[0].get("text") else None
    if node == "reviewer":
        fx = (out.get("review") or {}).get("fixes") or []
        return "檢查通過" if not fx else "已校正：" + "、".join(sorted({f["code"] for f in fx}))
    if node == "plan":
        p = out.get("plan") or {}
        steps = p.get("steps") or []
        if p.get("clarification"):
            return "需要先問你一個問題"
        if not steps:
            return "計畫沒有任何步驟"
        return f"計畫已建立：{len(steps)} 個步驟（{'、'.join(TOOL_LABELS.get(s['tool'], s['tool']) for s in steps)}）"
    if node == "execute":
        step = _current_step(state)
        res = (out.get("tool_results") or [])[-1:] or [{}]
        label = TOOL_LABELS.get(step["tool"], step["tool"]) if step else "工具"
        return f"{label}：完成" if res[0].get("status") == "completed" else f"{label}：失敗 — {str(res[0].get('error') or '')[:120]}"
    if node == "reflect":
        d = (out.get("reflection") or {}).get("decision")
        return {"pass": "結果通過檢查", "revise": "發現可修正的問題，重新規劃", "stop": "有步驟失敗，直接說明原因"}.get(d or "", None)
    return None


def traced(node: str, fn: Callable[..., dict[str, Any]], describe: Describe | None = None) -> Callable[..., dict[str, Any]]:
    label, default_detail = NODES.get(node, (node, ""))

    def wrapper(state: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:  # LangGraph injects config by this type
        run_id = config["configurable"]["run_id"]
        span = f"{node}-{uuid.uuid4().hex[:8]}"
        detail = (describe(state) if describe else None) or default_detail
        rc.emit(run_id, "node_started", {"span_id": span, "node": node, "label": label, "detail": detail, "ts": time.time()})
        t0 = time.perf_counter()

        def done(status: str, text: str | None) -> None:
            rc.emit(run_id, "node_completed", {"span_id": span, "node": node, "label": label, "detail": text or detail,
                                               "status": status, "duration_ms": round((time.perf_counter() - t0) * 1000)})

        try:
            out = fn(state, config)
        except GraphBubbleUp:  # interrupt(): the graph pauses here and resumes after the approval
            done("waiting", NODES["approval"][1] if node == "approval" else detail)
            raise
        except Exception as e:
            done("failed", f"{label}失敗：{type(e).__name__}")
            raise
        done("completed", _summarise(node, state, out))
        return out

    wrapper.__name__ = getattr(fn, "__name__", node)
    return wrapper


def step_describer() -> Describe:
    return _describe_step
