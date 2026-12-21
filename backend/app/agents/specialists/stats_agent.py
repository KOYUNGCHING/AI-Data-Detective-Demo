"""📐 Statistics consultant (AGENT_SPEC §8.3): understand → choose (from the data) → run → post-hoc → check → interpret."""
from __future__ import annotations

import json
from typing import Any

from langchain_core.runnables import RunnableConfig

from ...core.errors import AppError
from .. import run_context as rc
from ..common import Session, context_of, draft, last_user, run_id_of
from ..llm import LLMError, parse_json
from ..planning import mentioned_columns
from ..prompts.templates import STATS_INTERPRET, STATS_UNDERSTAND, data_block
from ..state import AgentState
from ..tools.stats_tools import effect_magnitude

NAMED = [(("welch's anova", "welch anova"), "welch_anova"), (("anova", "變異數分析"), "anova"), (("kruskal",), "kruskal"),
         (("mann", "u 檢定"), "mann_whitney"), (("卡方", "chi"), "chi_square"), (("fisher",), "fisher_exact"),
         (("spearman",), "spearman"), (("pearson", "相關係數"), "pearson"), (("配對", "paired"), "ttest_paired"),
         (("welch",), "welch"), (("t 檢定", "t檢定", "t-test", "ttest"), "welch")]


def _named_test(m: str) -> str | None:
    for words, t in NAMED:
        if any(w in m for w in words):
            return t
    return None


def understand(run_id: str, message: str, ctx: Any) -> dict[str, Any]:
    names = [c["name"] for c in ctx.columns]
    kinds = {c["name"]: c["semantic_type"] for c in ctx.columns}
    try:
        msgs = [{"role": "system", "content": STATS_UNDERSTAND},
                {"role": "user", "content": f"Columns:\n{data_block([{k: c[k] for k in ('name', 'semantic_type', 'unique')} for c in ctx.columns[:80]], 4000)}\n\n"
                                            f"Case target: {ctx.task.get('target_column') if ctx.task else None}\n\nUser message:\n{data_block(message, 1500)}"}]
        out = parse_json(rc.llm_call(run_id, "stats_understand", msgs, max_tokens=300).text) or {}
        if out.get("outcome") in names and (not out.get("group") or out["group"] in names):
            return {"goal": out.get("goal") or "difference", "outcome": out["outcome"], "group": out.get("group"),
                    "paired": bool(out.get("paired")), "source": "llm"}
    except (LLMError, ValueError, TypeError, AttributeError):
        pass
    cols = mentioned_columns(message, names)
    target = (ctx.task or {}).get("target_column")
    if len(cols) == 1 and target and target in names and target != cols[0]:
        cols = [target, cols[0]]
    if len(cols) < 2:
        return {"missing": True, "found": cols}
    a, b = cols[0], cols[1]
    num = [c for c in (a, b) if kinds.get(c) == "numeric"]
    if len(num) == 1:  # numeric outcome compared across a categorical group
        outcome, group = num[0], b if num[0] == a else a
        goal = "difference"
    else:
        outcome, group, goal = a, b, "association"
    m = message.lower()
    if any(w in m for w in ("比例", "比率", "proportion")):
        goal = "proportion"
    return {"goal": goal, "outcome": outcome, "group": group, "paired": any(w in m for w in ("配對", "前後", "paired")), "source": "rules"}


def checks(res: dict[str, Any], alpha: float = 0.05) -> list[str]:
    """AGENT_SPEC §8.3 `check` rules → sentences the answer must contain."""
    out: list[str] = []
    n = res.get("sample_size")
    sizes = list(n.values()) if isinstance(n, dict) else [n] if isinstance(n, int) else []
    if sizes and min(sizes) < 30:
        out.append(f"樣本小（最小的一組 n = {min(sizes)}），結果的可靠度有限。")
    failed = [a["name"] for a in res.get("assumptions") or [] if a.get("passed") is False]
    if failed:
        out.append("未通過的假設：" + "、".join(failed) + "；請參考穩健性檢查或改用無母數方法。")
    p = res.get("p_value")
    mag = effect_magnitude(res.get("effect_size"))
    if isinstance(p, (int, float)) and p < alpha and mag == "很小":
        out.append("統計上顯著，但效果量很小，實際差異可能不重要。")
    if isinstance(p, (int, float)) and p >= alpha:
        out.append("不顯著不代表沒有差異，只代表這份資料的證據不足。")
    out.append("這是觀察資料，統計結果不能證明因果關係。")
    return out


def _fmt(x: Any, nd: int = 4) -> str:
    if isinstance(x, float):
        return f"{x:.{nd}g}" if abs(x) < 1e-3 or abs(x) >= 1e4 else f"{x:.{nd}f}".rstrip("0").rstrip(".")
    return str(x)


def template(choice: dict[str, Any], res: dict[str, Any], post: dict[str, Any] | None) -> str:
    eff = res.get("effect_size") or {}
    mag = effect_magnitude(eff)
    why = "；".join(choice.get("reasons") or [])
    lines = [f"**方法**：{res.get('method')}" + (f"（{why}）" if why else ""),
             f"**結果**：p = {_fmt(res.get('p_value'))}" + (f"，效果量 {eff.get('name')} = {_fmt(eff.get('value'))}（{mag}）" if eff.get("value") is not None else ""),
             f"**解讀**：{res.get('interpretation')}"]
    if post and post.get("pairs"):
        sig = [p for p in post["pairs"] if (p.get("p_adj") if p.get("p_adj") is not None else p.get("p_value", 1)) < 0.05]
        lines.append(f"**事後比較（{post.get('method')}）**：{len(sig)} 對有顯著差異" +
                     ("：" + "、".join(f"{p.get('a')} vs {p.get('b')}" for p in sig[:6]) if sig else ""))
    return "\n\n".join(lines)


def run(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = run_id_of(config)
    message = (state.get("page_context") or {}).get("subquestion") or last_user(state)
    s = Session(state, config, "stats")
    must: list[str] = []
    text, used_llm, evidence = "", False, {}
    try:
        aid = (state.get("page_context") or {}).get("analysis_id")
        if aid:  # 「請統計顧問解讀」 on a result card: explain what was already computed, do not re-run
            res = s.call("get_analysis", {"analysis_id": aid}, "讀取這個檢定結果").summary
            post = res.get("post_hoc")
            must = checks(res)
            evidence = {"results": [res]}
            try:
                msgs = [{"role": "system", "content": STATS_INTERPRET},
                        {"role": "user", "content": f"User question:\n{data_block(message, 1500)}\n\nResult:\n{data_block(json.loads(json.dumps(res, default=str)), 7000)}\n\n"
                                                    f"must_mention:\n{data_block(must, 1500)}\n\nWrite the answer."}]
                text = rc.llm_call(run_id, "stats_interpret", msgs, max_tokens=900).text.strip()
                used_llm = bool(text)
            except LLMError:
                text = ""
            if not text:
                text = template({"reasons": []}, res, post)
            out = s.updates()
            out["drafts"] = draft(state, "stats", text, llm=used_llm, must_mention=must, evidence=evidence)
            return out
        ctx = context_of(state)
        u = understand(run_id, message, ctx)
        if u.get("missing"):
            cands = [c["name"] for c in ctx.columns if c["semantic_type"] in ("numeric", "categorical", "boolean")][:12]
            text = ("要做哪一個檢定，我需要知道比較的是哪兩個欄位。例如：「不同 **district** 的 **monthly_rent** 平均有差異嗎？」\n\n"
                    f"可以用的欄位：{'、'.join(cands)}")
            out = s.updates()
            out["drafts"] = draft(state, "stats", text, kind="clarification")
            return out
        choice = s.call("choose_test", {k: u[k] for k in ("goal", "outcome", "group", "paired") if u.get(k) is not None}, "依資料選擇方法").summary
        test = choice["recommended"]
        named = _named_test(message.lower())
        results: list[dict[str, Any]] = []
        if named and named != test:
            from ..tools.stats_tools import params_for

            try:
                r0 = s.call("run_statistical_test", {"test": named, "params": params_for(named, u["outcome"], u.get("group"))}, f"你指定的方法：{named}")
                results.append(r0.summary)
                must.append(f"你指定的是 {r0.summary.get('method')}；依資料前提，建議方法是 {test}，兩者都已執行。")
            except AppError as e:
                must.append(f"你指定的 {named} 無法執行：{e.message}")
        r = s.call("run_statistical_test", {"test": test, "params": choice["params"]}, "執行建議的方法")
        res = r.summary
        results.append(res)
        post = None
        if choice.get("post_hoc") and isinstance(res.get("p_value"), (int, float)) and res["p_value"] < 0.05:
            try:
                pr = s.call("run_statistical_test", {"test": choice["post_hoc"], "params": choice["params"]}, "事後比較（已校正多重比較）")
                art = next((a for a in s.artifacts if a.get("analysis_id") == pr.summary.get("analysis_id")), {})
                post = (art.get("result") or {}).get("post_hoc")
                if post and len(post.get("pairs") or []) >= 3:
                    must.append(f"做了 {len(post['pairs'])} 組兩兩比較，p 值已用 {post.get('adjustment') or '多重比較校正'} 調整。")
            except AppError:
                pass
        must = [*must, *checks(res)]
        evidence = {"choice": {k: choice.get(k) for k in ("recommended", "reasons", "checks")}, "results": results,
                    "post_hoc": {k: post.get(k) for k in ("method", "pairs")} if post else None}
        try:
            msgs = [{"role": "system", "content": STATS_INTERPRET},
                    {"role": "user", "content": f"User question:\n{data_block(message, 1500)}\n\nChoice and results:\n{data_block(json.loads(json.dumps(evidence, default=str)), 7000)}\n\n"
                                                f"must_mention:\n{data_block(must, 1500)}\n\nWrite the answer."}]
            text = rc.llm_call(run_id, "stats_interpret", msgs, max_tokens=900).text.strip()
            used_llm = bool(text)
        except LLMError:
            text = ""
        if not text:
            text = template(choice, res, post)
    except AppError as e:
        text = f"這次的統計分析沒有完成：{e.message}"
    out = s.updates()
    out["drafts"] = draft(state, "stats", text, llm=used_llm, must_mention=must, evidence=evidence)
    return out
