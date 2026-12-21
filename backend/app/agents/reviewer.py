"""Reviewer and finalize (AGENT_SPEC §6.5, §6.6).

The reviewer is deterministic: numbers must come from tool results, definitions need a source, required caveats must be
present, and the answer is converted to Taiwan Traditional Chinese. An LLM is used only to rewrite a draft once when it
contains numbers no tool produced.
"""
from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig

from . import run_context as rc
from .common import last_user, run_id_of
from .llm import LLMError
from .prompts.templates import REVIEWER_REWRITE, SUMMARIZER, data_block
from .state import AGENTS, AgentState
from .zh import to_traditional

NUM_RE = re.compile(r"(?<![A-Za-z_\d.])-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![A-Za-z_\d.])-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
CODE_RE = re.compile(r"```.*?```|`[^`\n]+`", re.S)
DEFINITION = ("是指", "定義為", "意思是", "指的是", "用來", "is defined", "means")


def _numbers(text: str) -> list[tuple[str, float]]:
    text = CODE_RE.sub(" ", text)
    out = []
    for raw in NUM_RE.findall(text):
        try:
            out.append((raw, float(raw.replace(",", ""))))
        except ValueError:
            continue
    return out


def _pool(blobs: list[Any]) -> set[float]:
    pool: set[float] = set()
    for b in blobs:
        s = b if isinstance(b, str) else json.dumps(b, ensure_ascii=False, default=str)
        for _, v in _numbers(s):
            pool.add(v)
    return pool


def _supported(n: float, pool: set[float]) -> bool:
    for p in pool:
        if abs(n - p) <= max(0.0051, abs(p) * 0.006) or abs(n - p * 100) <= 0.051 or abs(n / 100 - p) <= 0.00051:
            return True
        if p and abs(n - round(p)) < 0.5 and abs(p) >= 100 and abs(n - p) / abs(p) < 0.006:
            return True
    return False


def ungrounded(text: str, pool: set[float], exempt: set[float]) -> list[str]:
    """Numbers in the text that no tool produced (years, list numbers, small counts and numbers the user wrote are exempt)."""
    bad = []
    for raw, n in _numbers(text):
        if n in exempt or (n == int(n) and 0 <= n <= 12) or (n == int(n) and 1900 <= n <= 2100):
            continue
        if not _supported(n, pool):
            bad.append(raw)
    return list(dict.fromkeys(bad))


def _mentioned(item: str, text: str) -> bool:
    core = re.sub(r"[：:，,。\s]", "", item)[:10]
    return bool(core) and core in re.sub(r"[：:，,。\s]", "", text)


def reviewer(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = run_id_of(config)
    results = state.get("tool_results") or []
    drafts = [dict(d) for d in (state.get("drafts") or [])]
    citations = state.get("citations") or []
    pool = _pool([r.get("summary") or {} for r in results] + [c.get("text", "") for c in citations]
                 + [d.get("evidence") or {} for d in drafts])
    exempt = {v for _, v in _numbers(last_user(state))}
    fixes: list[dict[str, Any]] = []
    rewrites = 0
    for d in drafts:
        text = d.get("text") or ""
        if d.get("llm"):
            bad = ungrounded(text, pool, exempt)
            if bad and rewrites == 0:
                rewrites += 1
                try:
                    msgs = [{"role": "system", "content": REVIEWER_REWRITE},
                            {"role": "user", "content": f"Draft:\n{data_block(text, 6000)}\n\nNumbers without a source: {', '.join(bad)}\n\n"
                                                        f"Tool results:\n{data_block([r.get('summary') for r in results], 6000)}\n\nRewrite the draft."}]
                    new = rc.llm_call(run_id, "reviewer_rewrite", msgs, max_tokens=1200).text.strip()
                    if new:
                        text = new
                        bad = ungrounded(text, pool, exempt)
                except LLMError:
                    pass
            if bad:
                text += "\n\n⚠ 以下數字無法在工具結果中核對，請以下方表格與圖表為準：" + "、".join(bad[:8])
                fixes.append({"code": "UNGROUNDED_NUMBER", "agent": d["agent"], "numbers": bad[:8]})
            if d["agent"] in ("guide", "stats", "ml") and not d.get("citations") and any(w in text for w in DEFINITION):
                text += "\n\n（文中的說明為一般知識，非平台文件。）"
                fixes.append({"code": "NO_SOURCE", "agent": d["agent"]})
        missing = [m for m in (d.get("must_mention") or []) if not _mentioned(m, text)]
        if missing:
            text += "\n\n**注意**\n" + "\n".join(f"- {m}" for m in missing)
            fixes.append({"code": "MUST_MENTION_ADDED", "agent": d["agent"], "count": len(missing)})
        converted = to_traditional(text)
        if converted != text:
            fixes.append({"code": "ZH_CONVERTED", "agent": d["agent"]})
        d["text"] = converted
    review = {"passed": not any(f["code"] in ("UNGROUNDED_NUMBER", "NO_SOURCE") for f in fixes), "fixes": fixes, "rewrites": rewrites}
    rc.emit(run_id, "review_completed", {"passed": review["passed"], "fixes": fixes})
    return {"drafts": drafts, "review": review}


def _ui_artifacts(arts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen, out = set(), []
    for a in arts:
        key = (a.get("type"), a.get("chart_id") or a.get("experiment_id") or a.get("result_id") or a.get("analysis_id") or a.get("version_id")
               or a.get("code"))
        if key in seen:
            continue
        seen.add(key)
        out.append(a)
    return out[:40]


def _public_steps(state: AgentState) -> list[dict[str, Any]]:
    plan = state.get("plan") or {}
    steps = [{"id": s["id"], "tool": s["tool"], "purpose": s.get("purpose"), "status": s.get("status"), "args": s.get("args"),
              "error": s.get("error"), "agent": s.get("agent")} for s in (state.get("steps_log") or [])]
    steps += [{"id": s["id"], "tool": s["tool"], "purpose": s.get("purpose"), "status": s.get("status"), "args": s.get("args"),
               "error": s.get("error"), "agent": s.get("agent") or (plan.get("source") if plan.get("source") in AGENTS else "analyst")}
              for s in plan.get("steps", [])]
    return steps


def finalize(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    from .graph import groundedness  # local import: graph imports this module

    run_id = run_id_of(config)
    drafts = [d for d in (state.get("drafts") or []) if (d.get("text") or "").strip()]
    if rc.is_cancelled(run_id) and not drafts:
        drafts = [{"agent": state.get("agent") or "analyst", "text": "已依你的要求中止這次執行。"}]
    if not drafts:
        drafts = [{"agent": state.get("agent") or "analyst", "text": "這次沒有產生回答。"}]
    if len(drafts) == 1:
        text = drafts[0]["text"]
    else:
        parts = []
        for d in drafts:
            meta = AGENTS.get(d["agent"])
            parts.append((f"### {meta['icon']} {meta['name']}\n\n" if meta else "") + d["text"])
        text = "\n\n".join(parts)
    if not state.get("streamed"):
        rc.emit(run_id, "message_delta", {"delta": text})
    plan = state.get("plan") or {}
    agents_used = list(dict.fromkeys(d["agent"] for d in drafts if d["agent"] in AGENTS))
    results = state.get("tool_results") or []
    response = {
        "text": text, "artifacts": _ui_artifacts(state.get("artifacts") or []),
        "plan": {"intent": plan.get("intent") or state.get("current_intent"), "goal": plan.get("goal"), "clarification": plan.get("clarification"),
                 "source": plan.get("source"), "steps": _public_steps(state)} if (plan or state.get("steps_log")) else None,
        "reflection": state.get("reflection") or None, "groundedness": groundedness(text, results),
        "dataset_version_id": state.get("dataset_version_id"),
        "agent": agents_used[0] if agents_used else state.get("agent"), "agents": agents_used,
        "route": state.get("route") or None, "handoffs": state.get("handoffs") or [],
        "citations": state.get("citations") or [], "code_drafts": state.get("code_drafts") or [],
        "diagnosis_id": state.get("diagnosis_id"), "review": state.get("review"),
    }
    msg = AIMessage(content=text, additional_kwargs={"agent": response["agent"], "agents": agents_used})
    updates: dict[str, Any] = {"response": response, "messages": [msg]}
    updates.update(_maybe_summarise(state, run_id))
    return updates


def _maybe_summarise(state: AgentState, run_id: str) -> dict[str, Any]:
    msgs = [m for m in state.get("messages", []) if isinstance(m, (HumanMessage, AIMessage))]
    if len(msgs) < 16:
        return {}
    old = msgs[:-8]
    convo = "\n".join(f"{'user' if isinstance(m, HumanMessage) else 'assistant'}: {str(m.content)[:600]}" for m in old)
    prev = state.get("summary") or ""
    try:
        summary = rc.llm_call(run_id, "summarizer", [{"role": "system", "content": SUMMARIZER},
                                                     {"role": "user", "content": data_block(f"Previous summary: {prev}\n\n{convo}", 8000)}],
                              max_tokens=300).text.strip()
    except LLMError:
        summary = (prev + "\n" + convo)[-1500:]
    return {"summary": summary, "messages": [RemoveMessage(id=m.id) for m in old if m.id]}
