"""🧭 Guide (AGENT_SPEC §8.1): platform features, how-to and method knowledge, always with sources (RAG)."""
from __future__ import annotations

import re
from typing import Any

from langchain_core.runnables import RunnableConfig

from ...core.errors import AppError
from .. import run_context as rc
from ..common import Session, draft, last_user, run_id_of
from ..llm import LLMError
from ..prompts.templates import GUIDE, data_block
from ..state import AgentState
from ..supervisor import GREETING, META, STATS

NEEDS_DATA = ("我的資料", "這份資料", "幫我算", "幫我跑", "幫我做", "我的模型", "這個模型", "我的實驗")
FILLER = re.compile(r"(請問|請|可以|能不能|告訴我|幫我|一下|是什麼|什麼是|什麼意思|嗎|呢|？|\?|。|，)")


def _capabilities_text(cap: dict[str, Any]) -> str:
    pages = "\n".join(f"- **{p['title']}**（`{p['path']}`）：{'；'.join(p['can'])}" for p in cap["pages"] if p["path"] not in ("/", "/tutorial"))
    agents = "\n".join(f"- {a['name']}：{a['role']}" for a in cap["assistant"])
    return (f"我是 AI Data Detective 的助手，可以在對話中幫你做這些事：\n\n{agents}\n\n平台上各頁可以做的事：\n\n{pages}\n\n"
            "第一次用的話，可以從頂端「🎮 教學」開始，或在「案件」開一個範例案件。")


def run(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = run_id_of(config)
    page_ctx = state.get("page_context") or {}
    message = page_ctx.get("subquestion") or last_user(state)
    m = f" {message.lower()} "
    s = Session(state, config, "guide")
    citations = list(state.get("citations") or [])
    text, used_llm = "", False
    handoff = None
    try:
        if any(w in m for w in META) or (len(message.strip()) <= 12 and any(w in m for w in GREETING)):
            cap = s.call("list_capabilities", {}, "列出平台與助手能做的事").summary
            text = _capabilities_text(cap)
            if any(w in m for w in GREETING) and not any(w in m for w in META):
                text = "你好！" + text
        else:
            queries = [message]
            short = FILLER.sub(" ", message).strip()
            if short and short != message:
                queries.append(short)
            hits: list[dict[str, Any]] = []
            seen = set()
            for q in queries[:3]:
                for h in s.call("search_docs", {"query": q, "k": 4}, f"查文件：{q[:40]}").summary["hits"]:
                    if h["chunk_id"] not in seen:
                        seen.add(h["chunk_id"])
                        hits.append(h)
            hits = sorted(hits, key=lambda h: -h["score"])[:6]
            if hits:
                numbered = [{"n": i + 1, "title": h["title"], "section": h["section"], "page": h["page"], "text": h["text"]} for i, h in enumerate(hits)]
                try:
                    msgs = [{"role": "system", "content": GUIDE},
                            {"role": "user", "content": f"Question:\n{data_block(message, 1500)}\n\nPassages:\n{data_block(numbered, 7000)}\n\nWrite the answer."}]
                    text = rc.llm_call(run_id, "guide_answer", msgs, max_tokens=900).text.strip()
                    used_llm = bool(text)
                except LLMError:
                    text = ""
                cited = sorted({int(x) for x in re.findall(r"\[(\d+)\]", text)} & set(range(1, len(hits) + 1))) if text else []
                use = [hits[i - 1] for i in cited] or hits[:3]
                if not text:
                    top = hits[:2]
                    text = "\n\n".join(f"**{h['title']}｜{h['section']}**\n\n{h['text'].strip()}" for h in top)
                    link = next((h["page"] for h in top if h.get("page")), None)
                    text += (f"\n\n相關頁面：`{link}`" if link else "") + "\n\n（以上為平台文件內容。）"
                for h in use:
                    c = {k: h[k] for k in ("chunk_id", "doc", "title", "section", "page", "text")}
                    citations.append(c)
                    rc.emit(run_id, "citation", {k: v for k, v in c.items() if k != "text"})
            else:
                text = "平台文件沒有寫到這個問題。"
                try:
                    msgs = [{"role": "system", "content": GUIDE},
                            {"role": "user", "content": f"Question:\n{data_block(message, 1500)}\n\nPassages: (none found)\n\nWrite the answer."}]
                    extra = rc.llm_call(run_id, "guide_answer", msgs, max_tokens=600).text.strip()
                    if extra:
                        text += "以下是一般知識，僅供參考：\n\n" + extra
                        used_llm = True
                except LLMError:
                    text += "可以換個說法，或到頂端「🎮 教學」看各頁的用法。"
        if any(w in m for w in NEEDS_DATA):
            to = "stats" if any(w in m for w in STATS) else "analyst"
            handoff = {"to": to, "reason": "需要用你的資料計算", "payload": {"docs": [c["chunk_id"] for c in citations[-4:]]}}
    except AppError as e:
        text = f"查詢平台文件時出了問題：{e.message}"
    out = s.updates()
    out.update({"drafts": draft(state, "guide", text, llm=used_llm, citations=[c["chunk_id"] for c in citations]),
                "citations": citations, "handoff": handoff})
    return out
