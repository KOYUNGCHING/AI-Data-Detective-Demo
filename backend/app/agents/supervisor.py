"""Supervisor: decides which specialist answers (AGENT_SPEC §6.2).

Rules first (cheap, deterministic, also the no-LLM mode); an LLM classifier only when no specific rule matched.
Handoffs and queued sub-questions come back here; every limit is enforced here, so specialists never loop.
"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.runnables import RunnableConfig

from ..core.config import get_settings
from . import run_context as rc
from .common import last_user, run_id_of
from .llm import LLMError, parse_json
from .planning import COMPARATIVE
from .prompts.templates import SUPERVISOR, data_block
from .state import AGENTS, AgentState
from .tools.registry import REGISTRY

REVIEW = "__review__"
LLM_THRESHOLD = 0.7  # below this the LLM classifier is asked (only the generic "analyst" default is below it)
NODE_OF = {"guide": "guide", "analyst": "plan", "stats": "stats", "sql": "sql", "python": "python", "ml": "ml", REVIEW: "reviewer"}

GREETING = ("你好", "您好", "哈囉", "嗨", "hello", "hi ", "hey", "早安", "午安", "晚安")
META = ("你能做什麼", "你可以做", "你會什麼", "你會做什麼", "能幫我什麼", "可以幫我什麼", "怎麼用", "如何使用", "使用說明", "功能有哪些",
        "有哪些功能", "你是誰", "教我用", "這個平台", "這個網站", "help")
DEFINE = ("是什麼", "什麼是", "什麼意思", "意思是", "的定義", "差別", "差在哪", "差異在", "有什麼不同", "為什麼要", "公式", "證明", "原理",
          "怎麼解讀", "如何解讀", "怎麼看", "代表什麼", "適合用在", "什麼時候用", "what is", "difference between")
DATA_POINTER = ("我的資料", "這份資料", "這份", "這個結果", "這個檢定", "這張圖", "幫我算", "幫我做", "幫我跑", "我的模型", "這個模型", "這個實驗", "我的實驗", "剛剛", "剛才",
                "目前的", "這次的")
FEATURE_CMD = ("想幾個新特徵", "幾個新特徵", "建立特徵集", "建議特徵", "候選特徵", "特徵建議", "新特徵", "衍生欄位", "衍生變數")
ML = ("過擬合", "過度擬合", "overfit", "欠擬合", "underfit", "不準", "準確率太低", "怎麼優化", "優化模型", "提升準確", "更準", "變好", "調參",
      "超參數", "學習曲線", "特徵重要性", "shap", "模型診斷", "診斷", "模型表現", "哪個模型比較適合", "加什麼特徵", "特徵工程怎麼", "怎麼改善",
      "baseline", "基準")
STATS = ("檢定", "顯著", "p值", "p 值", "p-value", "信賴區間", "效果量", "anova", "卡方", "t 檢定", "t-test", "ttest", "相關係數",
         "假設檢查", "事後比較", "常態", "有沒有差異", "有差異嗎", "差異顯著", "有相關嗎", "相關嗎", "有沒有關係", "mann", "kruskal", "welch")
PYTHON = ("python", "pandas", "程式碼", "寫程式", "這段程式", "traceback", "plotly", "numpy", "寫一段程式", "dataframe")
SQL = ("sql", "查詢語法", "寫一個查詢", "這段查詢", "這個查詢", "select ", "group by", "join")
ANALYST = ("清理", "清洗", "缺失值", "補值", "重複", "離群", "訓練", "預測", "分析這份", "分析資料", "概覽", "eda", "比較", "換成", "其他條件一樣",
           "套用", "建立模型")
QUERY = ("多少", "平均", "每個", "各個", "各區", "排名", "前幾", "最多", "最少", "總共", "幾筆", "幾個", "比例", "總和", "中位數")


def _has(m: str, words: tuple[str, ...]) -> bool:
    return any(w in m for w in words)


def route_rules(message: str, page: str | None = None) -> tuple[str, float, str]:
    """Rule router (AGENT_SPEC §6.2 table). Returns (agent, confidence, reason)."""
    m = f" {message.strip().lower()} "
    pointer = _has(m, DATA_POINTER)
    if _has(m, META) or (len(message.strip()) <= 12 and _has(m, GREETING)):
        return "guide", 0.95, "問平台功能或打招呼"
    if message.strip().lower().startswith(("select ", "with ")):
        return "sql", 0.95, "使用者直接給了 SQL"
    if _has(m, FEATURE_CMD) and not _has(m, ("怎麼", "為什麼", "建議加什麼")):
        return "analyst", 0.85, "建立或建議特徵（執行流程）"
    if _has(m, DEFINE) and not pointer:
        return "guide", 0.85, "問定義或方法說明"
    if page == "/python" or _has(m, PYTHON):
        return "python", 0.9, "Python 程式相關"
    if page == "/sql" or _has(m, SQL):
        return "sql", 0.9, "SQL 相關"
    if _has(m, ML) or (page in ("/ml", "/features") and _has(m, ("為什麼", "怎麼改", "怎麼辦", "如何改善"))):
        return "ml", 0.85, "模型診斷或優化"
    if _has(m, STATS) or page == "/statistics" or (COMPARATIVE.search(m) and not _has(m, ("模型", "實驗", "model"))):
        return "stats", 0.85, "統計檢定"
    if _has(m, ANALYST):
        return "analyst", 0.8, "資料處理或建模流程"
    if _has(m, QUERY):
        return "sql", 0.7, "直接查詢資料"
    return "analyst", 0.6, "一般資料請求"


def _llm_route(run_id: str, message: str, page: str | None, summary: str) -> dict[str, Any] | None:
    schema = {"type": "object", "properties": {
        "agent": {"type": "string", "enum": list(AGENTS)}, "confidence": {"type": "number"},
        "sub_intents": {"type": "array", "items": {"type": "object", "properties": {"agent": {"type": "string", "enum": list(AGENTS)},
                                                                                     "question": {"type": "string"}}}},
        "reason": {"type": "string"}, "clarification": {"type": "string"}}, "required": ["agent", "confidence"]}
    roster = {k: v["role"] for k, v in AGENTS.items()}
    msgs = [{"role": "system", "content": SUPERVISOR},
            {"role": "user", "content": f"Specialists:\n{json.dumps(roster, ensure_ascii=False)}\n\nPage: {page or '-'}\n"
                                        + (f"Conversation summary:\n{data_block(summary, 1200)}\n" if summary else "")
                                        + f"\nUser message:\n{data_block(message, 2000)}\n\nReturn the JSON routing decision."}]
    try:
        out = parse_json(rc.llm_call(run_id, "supervisor", msgs, json_schema=schema, max_tokens=300).text)
    except (LLMError, ValueError, TypeError):
        return None
    if not isinstance(out, dict) or out.get("agent") not in AGENTS:
        return None
    subs = [s for s in (out.get("sub_intents") or []) if isinstance(s, dict) and s.get("agent") in AGENTS and str(s.get("question", "")).strip()]
    try:
        conf = float(out.get("confidence", 0.0))
    except (TypeError, ValueError):
        conf = 0.0
    return {"agent": out["agent"], "confidence": max(0.0, min(conf, 1.0)), "sub_intents": subs[: get_settings().agent_max_subtasks],
            "reason": str(out.get("reason", ""))[:200], "clarification": str(out.get("clarification") or "")[:300]}


def _select(run_id: str, agent: str, route: dict[str, Any]) -> None:
    if agent in AGENTS:
        rc.emit(run_id, "agent_selected", {"agent": agent, "name": AGENTS[agent]["name"], "confidence": route.get("confidence"),
                                           "source": route.get("source"), "reason": route.get("reason")})


def supervisor(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = run_id_of(config)
    st = get_settings()
    page_ctx = dict(state.get("page_context") or {})
    # 1. a specialist asked someone else to continue
    ho = state.get("handoff")
    if ho:
        done = list(state.get("handoffs") or [])
        frm, to = state.get("agent"), ho.get("to")
        ok = to in AGENTS and len(done) < st.agent_max_handoffs and to != frm and not any(h["from"] == to and h["to"] == frm for h in done)
        if not ok:
            return {"handoff": None, "agent": REVIEW}
        done.append({"from": frm, "to": to, "reason": str(ho.get("reason", ""))[:200]})
        rc.emit(run_id, "handoff", done[-1])
        page_ctx["handoff"] = ho.get("payload") or {}
        route = {**(state.get("route") or {}), "agent": to, "source": "handoff", "reason": done[-1]["reason"]}
        _select(run_id, to, route)
        return {"handoff": None, "handoffs": done, "agent": to, "route": route, "page_context": page_ctx, "plan": None, "step_index": 0}
    # 2. the next queued sub-question
    queue = list(state.get("queue") or [])
    if queue and state.get("agent"):
        nxt = queue.pop(0)
        page_ctx["subquestion"] = nxt["question"]
        route = {"agent": nxt["agent"], "confidence": 1.0, "source": "queue", "reason": "下一個子問題"}
        _select(run_id, nxt["agent"], route)
        return {"queue": queue, "agent": nxt["agent"], "route": route, "page_context": page_ctx, "plan": None, "step_index": 0}
    # 3. first decision of this run
    message = last_user(state)
    page = page_ctx.get("route") or page_ctx.get("page")
    action = page_ctx.get("action")
    spec = REGISTRY.get(action.get("tool")) if isinstance(action, dict) else None
    if spec is not None and (spec.needs_approval(None) or spec.side_effect == "none"):  # one-click action from a suggestion (always approved first)
        route = {"agent": "analyst", "confidence": 1.0, "source": "action", "reason": "執行建議",
                 "preset": {"intent": "action", "goal": action.get("title") or action["tool"],
                            "steps": [{"tool": action["tool"], "args": action.get("args") or {}, "purpose": action.get("title") or ""}]}}
        _select(run_id, "analyst", route)
        return {"agent": "analyst", "route": route, "current_intent": "action"}
    forced = page_ctx.get("agent")
    if forced in AGENTS:
        route = {"agent": forced, "confidence": 1.0, "source": "user", "reason": "使用者指定"}
        _select(run_id, forced, route)
        return {"agent": forced, "route": route}
    agent, conf, reason = route_rules(message, page)
    route: dict[str, Any] = {"agent": agent, "confidence": conf, "source": "rules", "reason": reason}
    queue = []
    if conf < LLM_THRESHOLD:
        llm = _llm_route(run_id, message, page, state.get("summary") or "")
        if llm:
            if llm["confidence"] < 0.55 and llm["clarification"]:
                route = {"agent": REVIEW, "confidence": llm["confidence"], "source": "llm", "reason": "需要釐清"}
                drafts = [*(state.get("drafts") or []), {"agent": "supervisor", "text": llm["clarification"], "kind": "clarification"}]
                return {"agent": REVIEW, "route": route, "drafts": drafts}
            subs = llm["sub_intents"]
            if len(subs) > 1:
                agent = subs[0]["agent"]
                queue = subs[1:]
                page_ctx["subquestion"] = subs[0]["question"]
            else:
                agent = llm["agent"]
            route = {"agent": agent, "confidence": llm["confidence"], "source": "llm", "reason": llm["reason"],
                     "sub_intents": [s["agent"] for s in subs]}
    _select(run_id, agent, route)
    out: dict[str, Any] = {"agent": agent, "route": route, "queue": queue, "current_intent": agent}
    if page_ctx != (state.get("page_context") or {}):
        out["page_context"] = page_ctx
    return out


def after_supervisor(state: AgentState) -> str:
    return NODE_OF.get(state.get("agent") or "analyst", "plan")


def after_specialist(state: AgentState) -> str:
    """After a specialist (or the analyst's compose): run its proposed actions, hand off, continue the queue, or review."""
    plan = state.get("plan") or {}
    steps = plan.get("steps") or []
    i = state.get("step_index", 0)
    if plan.get("source") == state.get("agent") and i < len(steps) and steps[i].get("status") == "pending":
        return "approval"
    if state.get("handoff") or state.get("queue"):
        return "supervisor"
    return "reviewer"
