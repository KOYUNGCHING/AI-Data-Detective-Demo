"""🎓 ML coach (AGENT_SPEC §8.6): teach, diagnose, optimize, suggest features — advice comes from deterministic diagnostics."""
from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig

from ...core.errors import AppError
from .. import run_context as rc
from ..common import Session, draft, last_user, run_id_of
from ..llm import LLMError
from ..prompts.templates import ML_EXPLAIN, data_block
from ..state import AgentState

FEATURE_WORDS = ("加什麼特徵", "特徵工程", "特徵建議", "什麼特徵", "新特徵", "衍生")
TEACH_WORDS = ("是什麼", "什麼意思", "怎麼看", "怎麼解讀", "代表什麼", "為什麼")
DO_WORDS = ("幫我做", "幫我執行", "直接做", "執行建議", "幫我重新訓練", "幫我移除", "幫我重訓")


def _pick_experiment(s: Session, state: AgentState) -> str | None:
    pc = state.get("page_context") or {}
    if pc.get("experiment_id"):
        return str(pc["experiment_id"])
    if state.get("experiment_ids"):
        return state["experiment_ids"][-1]
    exps = s.call("list_experiments", {"status": "completed", "limit": 1}, "找最近完成的實驗").summary.get("experiments") or []
    return exps[0]["experiment_id"] if exps else None


def _template(brief: dict[str, Any], findings: list[dict[str, Any]]) -> str:
    pm = brief.get("primary_metric")
    v = (brief.get("validation") or {}).get(pm)
    head = f"我看了實驗 **{brief['name']}**（{brief['model_id']}，{pm} = {v:,.4g}）。" if isinstance(v, (int, float)) else f"我看了實驗 **{brief['name']}**。"
    if not findings:
        return head + "沒有發現明顯的問題。可以試試 AutoML 調參，或加入更有資訊的特徵。"
    lines = [head, "", "**診斷（依重要性）**"]
    for i, f in enumerate(findings, 1):
        mark = {"error": "🔴", "warning": "🟡", "info": "🔵"}[f["severity"]]
        lines.append(f"{i}. {mark} {f['title']}\n   - 建議：{f['advice'][0]}" + (f"\n   - {f['advice'][1]}" if len(f["advice"]) > 1 else ""))
    lines += ["", "最先處理第 1 項；每項建議旁邊的「執行」按鈕會先請你核准才動作。"]
    return "\n".join(lines)


def _features(s: Session, state: AgentState, run_id: str) -> tuple[str, bool]:
    target = (state.get("task") or {}).get("target_column")
    props = s.call("suggest_features", {"target": target, "max_n": 6} if target else {"max_n": 6}, "建議候選特徵").summary.get("proposals") or []
    if not props:
        return "目前找不到適合自動建議的特徵。可以到「特徵工程」頁手動設計。", False
    ok, bad = [], []
    for p in props[:6]:  # one preview per proposal, so a leakage error is attributed to the right feature
        spec = {"transform": p["transform"], "columns": p.get("columns") or [], "params": p.get("params") or {}, "name": p["name"]}
        try:
            warns = s.call("preview_features", {"specs": [spec], "target": target}, f"檢查 {p['name']}", quiet=True).summary.get("warnings") or []
        except AppError:
            continue
        (bad if any(w.get("severity") == "error" for w in warns) or p.get("leakage_risk") == "high" else ok).append(p)
    bad = {p["name"] for p in bad}
    text = "**建議的特徵**（已檢查洩漏）：\n" + "\n".join(f"- `{p['name']}`：{p.get('rationale', '')}" for p in ok)
    if bad:
        text += "\n\n已排除可能洩漏答案的：" + "、".join(sorted(x for x in bad if x))
    text += "\n\n要建立的話說「建立特徵集」（會先請你核准），訓練時選這個特徵集，會學參數的轉換只在訓練折內計算。"
    return text, False


def run(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = run_id_of(config)
    message = (state.get("page_context") or {}).get("subquestion") or last_user(state)
    m = message.lower()
    s = Session(state, config, "ml")
    text, used_llm, must, evidence, actions = "", False, [], {}, []
    citations = list(state.get("citations") or [])
    out_extra: dict[str, Any] = {}
    try:
        if any(w in m for w in FEATURE_WORDS):
            text, used_llm = _features(s, state, run_id)
        else:
            eid = _pick_experiment(s, state)
            if not eid:
                text = ("這份資料還沒有完成的實驗，我沒有東西可以診斷。先訓練一個模型（例如「用 Random Forest 預測 monthly_rent」），"
                        "或到「機器學習」頁建立實驗，再問我「這個模型為什麼不準」。")
            else:
                brief = s.call("get_experiment", {"experiment_id": eid}, "讀取實驗結果").summary
                findings = s.call("diagnose_experiment", {"experiment_id": eid}, "診斷模型").summary["findings"]
                out_extra["diagnosis_id"] = eid
                rc.emit(run_id, "diagnosis", {"experiment_id": eid, "findings": [{k: f[k] for k in ("code", "severity", "title", "actions")} for f in findings]})
                actions = [{**a, "code": f["code"]} for f in findings for a in f["actions"]]
                must = [f["title"] for f in findings if f["severity"] == "error"]
                evidence = {"experiment": brief, "findings": findings}
                docs: list[dict[str, Any]] = []
                if any(w in m for w in TEACH_WORDS):
                    docs = s.call("search_docs", {"query": message, "k": 3}, "查相關概念").summary["hits"]
                    for h in docs:
                        citations.append({k: h[k] for k in ("chunk_id", "doc", "title", "section", "page", "text")})
                        rc.emit(run_id, "citation", {k: h[k] for k in ("chunk_id", "doc", "title", "section", "page")})
                try:
                    msgs = [{"role": "system", "content": ML_EXPLAIN},
                            {"role": "user", "content": f"User question:\n{data_block(message, 1500)}\n\nExperiment:\n{data_block(brief, 3500)}\n\n"
                                                        f"Diagnosis (ordered):\n{data_block([{k: f[k] for k in ('code', 'severity', 'title', 'evidence', 'advice')} for f in findings], 5000)}"
                                                        + (f"\n\nDocumentation passages:\n{data_block([{'n': i + 1, 'title': d['title'], 'text': d['text']} for i, d in enumerate(docs)], 3000)}" if docs else "")
                                                        + "\n\nWrite the answer."}]
                    text = rc.llm_call(run_id, "ml_explain", msgs, max_tokens=1000).text.strip()
                    used_llm = bool(text)
                except LLMError:
                    text = ""
                if not text:
                    text = _template(brief, findings)
                runnable = [a for a in actions if a["tool"] in ("clone_experiment",)]
                if any(w in m for w in DO_WORDS) and runnable:
                    a = runnable[0]
                    out_extra["plan"] = {"intent": "action", "goal": a["title"], "source": "ml",
                                         "steps": [{"id": "s1", "tool": a["tool"], "args": a["args"], "purpose": a["title"], "status": "pending"}]}
                    out_extra["step_index"] = 0
                    text += f"\n\n我準備「{a['title']}」，請先核准。"
    except AppError as e:
        text = f"這次沒有完成：{e.message}"
    out = s.updates()
    out.update(out_extra)
    out.update({"drafts": draft(state, "ml", text, llm=used_llm, must_mention=must, evidence=evidence, actions=actions,
                                citations=[c["chunk_id"] for c in citations]),
                "citations": citations})
    return out
