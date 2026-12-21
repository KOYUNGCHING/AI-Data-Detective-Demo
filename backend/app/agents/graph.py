"""LangGraph main flow — v2 multi-agent (docs/specifications/AI_Data_Detective_AGENT_SPEC.md §4, §6).

START → load_context → supervisor ─┬→ guide ─────────────────────────────┐
                                   ├→ stats / sql / python / ml ─(action)→ approval → execute → reflect → compose ─┤
                                   └→ plan (analyst) ─┬→ approval ⇄ execute → reflect ─┬→ compose ──────────────────┤
                                                      └→ compose                       └→ plan (revise)            │
          after each specialist: handoff / next sub-question → supervisor, otherwise → reviewer → finalize → END

The analyst is the v1 planner/executor (plan, approval, execute, reflect, compose). Other specialists live in
agents/specialists/. Guards: tool / LLM / token / time budgets, retries, handoffs and sub-questions are all capped.
State holds lightweight references only (ids, compact summaries), never DataFrames.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ..core.config import get_settings
from ..core.errors import AppError
from ..core.responses import new_id
from . import run_context as rc
from .common import brief as _brief
from .common import context_of as _context
from .common import history as _history
from .common import last_user as _last_user
from .common import run_id_of as _run_id
from .common import sample_rows as _sample_rows
from .common import tool_ctx as _tool_ctx
from .llm import LLMError, parse_json
from .planning import ALL_TOOL_NAMES, intent_hint, normalize_and_validate, resolve_refs, rule_plan
from .progress import step_describer, traced
from .prompts.templates import PLANNER, RESPONDER, data_block, plan_schema
from .reviewer import finalize, reviewer
from .specialists import guide, ml_coach, python_agent, sql_agent, stats_agent
from .specialists.sql_agent import answer_with_sql
from .state import AGENTS, AgentState
from .supervisor import after_specialist, after_supervisor, supervisor
from .tools.registry import REGISTRY, catalog_for_prompt
from .zh import to_traditional


def _steps(state: AgentState) -> list[dict[str, Any]]:
    return (state.get("plan") or {}).get("steps") or []


# ------------------------------------------------------------------ nodes
def load_context(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    return {"plan": None, "step_index": 0, "tool_results": [], "artifacts": [], "pending_approval": None,
            "reflection": None, "retry_count": 0, "response": None, "revise_feedback": [],
            "agent": None, "route": {}, "queue": [], "handoffs": [], "handoff": None, "drafts": [], "citations": [],
            "code_drafts": [], "steps_log": [], "diagnosis_id": None, "review": None, "streamed": False,
            "task": state.get("task") or {}, "experiment_ids": state.get("experiment_ids") or [],
            "artifact_ids": state.get("artifact_ids") or [], "summary": state.get("summary") or ""}


def plan(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = _run_id(config)
    preset = (state.get("route") or {}).get("preset")
    if preset:  # a one-click action chosen by the user (e.g. an ML coach suggestion); it is still approved before it runs
        steps = [{"id": f"s{i}", "tool": st_["tool"], "args": st_.get("args") or {}, "purpose": st_.get("purpose") or "", "status": "pending"}
                 for i, st_ in enumerate(preset.get("steps") or [], 1) if st_.get("tool") in REGISTRY]
        result = {"intent": preset.get("intent", "action"), "goal": preset.get("goal"), "steps": steps, "source": "preset"}
        rc.emit(run_id, "plan_created", {"plan": _public_plan(result)})
        return {"plan": result, "step_index": 0, "current_intent": "action"}
    message = (state.get("page_context") or {}).get("subquestion") or _last_user(state)
    ctx = _context(state)
    hint = intent_hint(message)
    feedback = state.get("revise_feedback") or []
    result: dict[str, Any] | None = None
    errors: list[str] = []
    source = "rules"
    context_info = {
        "dataset": {"rows": ctx.row_count, "columns": [{k: c[k] for k in ("name", "dtype", "semantic_type", "unique", "null_rate")} for c in ctx.columns[:80]]},
        "task": ctx.task or None, "experiments_in_conversation": ctx.experiment_ids[-6:], "last_sql": ctx.last_sql,
        "conversation_summary": state.get("summary") or None, "router_hint": hint,
        "user_is_viewing_page": state.get("page_context") or None,
    }
    base_msgs = [
        {"role": "system", "content": PLANNER},
        {"role": "user", "content": (
            "Tools:\n" + json.dumps([*catalog_for_prompt(), {"name": "query_data", "description": "Answer a data question via SQL written by the SQL specialist",
                                                              "args": {"question": "string"}}], ensure_ascii=False)
            + f"\n\nContext:\n{data_block(context_info, 7000)}"
            + (f"\n\nRecent conversation:\n{data_block(_history(state), 2500)}" if _history(state) else "")
            + (f"\n\nThe previous attempt had problems — revise the plan:\n{data_block(feedback, 1500)}" if feedback else "")
            + f"\n\nUser message:\n{data_block(message, 2000)}\n\nReturn the JSON plan."
        )},
    ]
    try:
        raw = rc.llm_call(run_id, "planner", base_msgs, json_schema=plan_schema(ALL_TOOL_NAMES), max_tokens=900).text
        result, errors = normalize_and_validate(parse_json(raw), ctx)
        source = "llm"
        if errors:
            repair = [*base_msgs, {"role": "assistant", "content": raw},
                      {"role": "user", "content": "The plan is invalid:\n- " + "\n- ".join(errors[:8]) + "\nReturn a corrected JSON plan."}]
            raw2 = rc.llm_call(run_id, "planner_repair", repair, json_schema=plan_schema(ALL_TOOL_NAMES), max_tokens=900).text
            result, errors = normalize_and_validate(parse_json(raw2), ctx)
            source = "llm_repaired"
        if errors:
            result = None
    except LLMError as e:
        errors = [str(e)]
        result = None
    if result is None:
        result = rule_plan(message, ctx, hint)
        source = "rules" if not errors else "rules_fallback"
        result, extra = normalize_and_validate(result, ctx)
        if extra:  # should not happen; drop invalid steps defensively
            result["steps"] = []
            result["clarification"] = result.get("clarification") or "我不確定要怎麼處理這個問題，可以說得更具體一點嗎？"
    for i, s in enumerate(result["steps"], 1):
        s.update({"id": f"s{i}", "status": "pending"})
    result["source"] = source
    if errors and source.startswith("rules"):
        result["planner_errors"] = errors[:5]
    rc.emit(run_id, "plan_created", {"plan": _public_plan(result)})
    return {"plan": result, "step_index": 0, "current_intent": result.get("intent") or hint}


ANALYST_SOURCES = ("llm", "llm_repaired", "rules", "rules_fallback")


def _public_plan(p: dict[str, Any]) -> dict[str, Any]:
    return {"intent": p.get("intent"), "goal": p.get("goal"), "clarification": p.get("clarification"), "source": p.get("source"),
            "steps": [{"id": s["id"], "tool": s["tool"], "purpose": s.get("purpose"), "status": s.get("status"),
                       "args": s.get("args"), "error": s.get("error")} for s in p.get("steps", [])]}


def _needs_approval(step: dict[str, Any]) -> bool:
    spec = REGISTRY.get(step["tool"])
    return bool(spec and spec.needs_approval(step.get("args")) and not step.get("approved"))


def next_step(state: AgentState, config: RunnableConfig) -> str:
    run_id = _run_id(config)
    steps = _steps(state)
    i = state.get("step_index", 0)
    if rc.is_cancelled(run_id):
        return "compose"
    if i >= len(steps):
        return "reflect" if steps else "compose"
    if rc.budget_problem(run_id):
        return "reflect"
    return "approval" if _needs_approval(steps[i]) else "execute"


def approval(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = _run_id(config)
    plan_ = dict(state["plan"] or {})
    steps = [dict(s) for s in plan_.get("steps", [])]
    i = state.get("step_index", 0)
    step = steps[i]
    step["args"] = resolve_refs(step["args"], state.get("experiment_ids") or [])
    spec = REGISTRY[step["tool"]]
    try:
        summary = spec.approval_summary(_tool_ctx(state, run_id), spec.parse(step["args"])) if spec.approval_summary else {"title": step["tool"]}
    except AppError as e:
        step.update({"status": "failed", "error": e.message})
        steps[i] = step
        rc.emit(run_id, "tool_completed", {"step_id": step["id"], "tool": step["tool"], "status": "failed", "error": e.message})
        return {"plan": {**plan_, "steps": steps}, "step_index": i + 1}
    owner = plan_.get("source") if plan_.get("source") in AGENTS else "analyst"
    request = {"step_id": step["id"], "tool": step["tool"], "args": step["args"], "summary": summary, "side_effect": spec.side_effect,
               "agent": owner}
    decision = interrupt(request)  # pauses the graph; the runtime emits `approval_required` and resumes with the user's answer
    approved = bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)
    if approved:
        step["approved"] = True
        steps[i] = step
        return {"plan": {**plan_, "steps": steps}, "pending_approval": None}
    step["status"] = "rejected"
    for s in steps[i + 1 :]:
        s["status"] = "skipped"
    steps[i] = step
    rc.emit(run_id, "tool_completed", {"step_id": step["id"], "tool": step["tool"], "status": "rejected"})
    return {"plan": {**plan_, "steps": steps}, "step_index": len(steps), "pending_approval": None,
            "reflection": {"decision": "stop", "checks": [], "must_mention": [f"使用者拒絕了「{summary.get('title', step['tool'])}」，該步驟與後續步驟都未執行。"]}}


def after_approval(state: AgentState, config: RunnableConfig) -> str:
    steps = _steps(state)
    i = state.get("step_index", 0)
    if i < len(steps) and steps[i].get("approved") and steps[i].get("status") == "pending":
        return "execute"
    if any(s.get("status") == "rejected" for s in steps):
        return "compose"
    return next_step(state, config)


def execute(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = _run_id(config)
    plan_ = dict(state["plan"] or {})
    steps = [dict(s) for s in plan_.get("steps", [])]
    i = state.get("step_index", 0)
    step = steps[i]
    step["args"] = resolve_refs(step["args"], state.get("experiment_ids") or [])
    updates: dict[str, Any] = {}
    rc.meter(run_id).tool_calls += 1
    rc.emit(run_id, "tool_started", {"step_id": step["id"], "tool": step["tool"], "purpose": step.get("purpose"), "args": step["args"]})
    t0 = time.perf_counter()
    ctx = _tool_ctx(state, run_id, step["id"])
    try:
        if step["tool"] == "query_data":
            c = _context(state)
            res = answer_with_sql(run_id, ctx, step["args"]["question"], c.columns, _sample_rows(state), state)
            tool_name = "execute_sql"
        else:
            spec = REGISTRY[step["tool"]]
            res = spec.fn(ctx, spec.parse(step["args"]))
            tool_name = step["tool"]
        latency = (time.perf_counter() - t0) * 1000
        step.update({"status": "completed", "latency_ms": round(latency)})
        rc.log_tool(run_id, step["id"], tool_name, step["args"], "completed", latency, res.summary, None)
        tool_results = [*(state.get("tool_results") or []), {"step_id": step["id"], "tool": step["tool"], "status": "completed", "summary": res.summary}]
        artifacts = [*(state.get("artifacts") or []), *[{**a, "step_id": step["id"]} for a in res.artifacts]]
        for a in res.artifacts:
            rc.emit(run_id, "artifact_created", {"step_id": step["id"], **{k: v for k, v in a.items() if k not in ("rows", "result")}})
        updates.update({"tool_results": tool_results, "artifacts": artifacts,
                        "artifact_ids": [*(state.get("artifact_ids") or []), *[a.get("chart_id") or a.get("experiment_id") or a.get("result_id") for a in res.artifacts if a.get("chart_id") or a.get("experiment_id") or a.get("result_id")]][-200:]})
        st = res.state
        if "dataset_version_id" in st:
            updates["dataset_version_id"] = st["dataset_version_id"]
        if "experiment_ids" in st:
            updates["experiment_ids"] = [*(state.get("experiment_ids") or []), *st["experiment_ids"]][-50:]
        if st.get("task"):
            updates["task"] = st["task"]
        if "last_sql" in st:
            updates["last_sql"] = st["last_sql"]
        if "feature_set_id" in st:
            updates["feature_set_id"] = st["feature_set_id"]
        rc.emit(run_id, "tool_completed", {"step_id": step["id"], "tool": step["tool"], "status": "completed", "latency_ms": round(latency),
                                           "result": _brief(res.summary)})
    except AppError as e:
        latency = (time.perf_counter() - t0) * 1000
        step.update({"status": "failed", "error": e.message, "error_code": e.code})
        rc.log_tool(run_id, step["id"], step["tool"], step["args"], "failed", latency, None, f"{e.code}: {e.message}")
        updates["tool_results"] = [*(state.get("tool_results") or []), {"step_id": step["id"], "tool": step["tool"], "status": "failed",
                                                                          "error": e.message, "error_code": e.code}]
        rc.emit(run_id, "tool_completed", {"step_id": step["id"], "tool": step["tool"], "status": "failed", "error": e.message})
    except Exception as e:  # noqa: BLE001 — unexpected tool bug: record and continue to reflection
        latency = (time.perf_counter() - t0) * 1000
        step.update({"status": "failed", "error": "internal error", "error_code": "INTERNAL_ERROR"})
        rc.log_tool(run_id, step["id"], step["tool"], step["args"], "failed", latency, None, f"{type(e).__name__}: {str(e)[:300]}")
        updates["tool_results"] = [*(state.get("tool_results") or []), {"step_id": step["id"], "tool": step["tool"], "status": "failed", "error": "internal error"}]
        rc.emit(run_id, "tool_completed", {"step_id": step["id"], "tool": step["tool"], "status": "failed", "error": "internal error"})
    steps[i] = step
    updates.update({"plan": {**plan_, "steps": steps}, "step_index": i + 1})
    return updates


RECOVERABLE = {"COLUMN_NOT_FOUND", "INVALID_TOOL_ARGS", "PARAM_REQUIRED", "INVALID_STRATEGY", "INVALID_COLUMN", "INVALID_GROUPS",
               "UNKNOWN_TEST", "INVALID_TARGET", "MODEL_TASK_MISMATCH", "INSUFFICIENT_DATA", "NOT_FOUND"}


def reflect(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Deterministic reliability checks (SRS §27). Decide pass / revise / stop."""
    run_id = _run_id(config)
    st = get_settings()
    results = state.get("tool_results") or []
    checks: list[dict[str, Any]] = []
    must: list[str] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "passed": ok, "detail": detail})

    failed = [r for r in results if r["status"] == "failed"]
    check("tools_succeeded", not failed, f"{len(results) - len(failed)}/{len(results)} steps succeeded")
    for r in failed:
        must.append(f"步驟 {r['step_id']}（{r['tool']}）失敗：{r.get('error')}")
    for r in results:
        s = r.get("summary") or {}
        if r["tool"] in ("execute_sql", "query_data") and r["status"] == "completed":
            check("sql_returned_rows", s.get("row_count", 0) > 0, f"{s.get('row_count', 0)} rows")
            if s.get("row_count", 0) == 0:
                must.append("SQL 查詢沒有回傳任何資料列，條件可能過嚴或欄位值不同。")
            if s.get("truncated"):
                must.append("查詢結果已截斷，只顯示部分列。")
        if r["tool"] == "run_statistical_test" and r["status"] == "completed":
            n = s.get("sample_size")
            small = (isinstance(n, int) and n < 30) or (isinstance(n, dict) and min(n.values() or [0]) < 30)
            check("sample_size", not small, f"n={n}")
            if small:
                must.append("樣本數偏小（<30），檢定結果的可靠度有限。")
            failed_assumptions = [a["name"] for a in s.get("assumptions", []) if a.get("passed") is False]
            if failed_assumptions:
                must.append("未通過的檢定假設：" + "、".join(failed_assumptions))
            must += [str(x) for x in (s.get("limitations") or [])[:2]]
        if r["tool"] in ("train_model", "clone_experiment") and r["status"] == "completed":
            ws = s.get("warnings") or []
            check("ml_warnings", not ws, f"{len(ws)} warnings")
            must += [f"{w['code']}: {w['message']}" for w in ws]
            if s.get("status") != "completed":
                must.append(f"實驗狀態為 {s.get('status')}，沒有可用的指標。")
        if r["tool"] == "compare_experiments" and r["status"] == "completed" and not s.get("comparable"):
            must.append(s.get("note") or "這些實驗設定不同，指標不能直接比較。")
        if r["tool"] in ("preview_features",) and r["status"] == "completed":
            errs = [w for w in s.get("warnings") or [] if w.get("severity") == "error"]
            check("feature_leakage", not errs, f"{len(errs)} errors")
            must += [f"{w['code']}: {w['message']}" for w in errs]
        if r["tool"] == "run_eda" and r["status"] == "completed":
            must += [str(x) for x in (s.get("notes") or [])[:2]]
    problem = rc.budget_problem(run_id)
    if problem and problem != "cancelled":
        must.append(f"已達到執行上限：{problem}，部分步驟未執行。")
    check("within_budget", not problem, problem or "ok")

    recoverable = [r for r in failed if r.get("error_code") in RECOVERABLE]
    retry = state.get("retry_count", 0)
    can_llm = True
    try:
        from .llm import get_llm

        can_llm = get_llm().available
    except Exception:  # noqa: BLE001
        can_llm = False
    feedback = list(dict.fromkeys(f"{r['tool']}: {r.get('error')}" for r in recoverable))
    # Re-planning only helps if something changed: the same error again means the planner can't fix it (evaluation Q10).
    repeated = retry > 0 and set(feedback) <= set(state.get("revise_feedback") or [])
    if repeated:
        must.append("同一個錯誤重試後仍然發生，已停止重試。")
    replannable = (state.get("plan") or {}).get("source") in ANALYST_SOURCES
    if recoverable and retry < st.agent_max_retries and not problem and can_llm and not repeated and replannable:
        decision = "revise"
    else:
        decision = "pass" if not failed else "stop"
    reflection = {"decision": decision, "checks": checks, "must_mention": list(dict.fromkeys(must))[:12], "retry_count": retry}
    rc.emit(run_id, "reflection_completed", {"decision": decision, "checks": checks, "must_mention": reflection["must_mention"]})
    out: dict[str, Any] = {"reflection": reflection}
    if decision == "revise":
        out.update({"retry_count": retry + 1, "revise_feedback": feedback})
    return out


def after_reflect(state: AgentState, config: RunnableConfig) -> str:
    return "plan" if (state.get("reflection") or {}).get("decision") == "revise" else "compose"


# ------------------------------------------------------------------ compose
def compose(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Write the analyst's draft — or, after a specialist's approved action, the result of that action — into `drafts`.

    The final message, reviewer checks and Traditional-Chinese conversion happen in reviewer/finalize.
    """
    run_id = _run_id(config)
    message = (state.get("page_context") or {}).get("subquestion") or _last_user(state)
    plan_ = state.get("plan") or {}
    reflection = state.get("reflection") or {}
    owner = plan_.get("source") if plan_.get("source") in AGENTS else "analyst"
    action = owner != "analyst" or plan_.get("source") == "preset"
    step_ids = {s["id"] for s in plan_.get("steps", [])}
    results = [r for r in (state.get("tool_results") or []) if r.get("step_id") in step_ids] if action else (state.get("tool_results") or [])
    drafts = [dict(d) for d in (state.get("drafts") or [])]
    if rc.is_cancelled(run_id):
        text = "已依你的要求中止這次執行。" + ("已完成的步驟結果仍保留在下方。" if results else "")
        return {"drafts": [*drafts, {"agent": owner, "text": text}]}
    if action:  # result of an approved action
        text = template_answer(message, plan_, results, reflection, state, footer=False)
        for d in reversed(drafts):
            if d["agent"] == owner:
                d["text"] = (d.get("text") or "") + "\n\n" + text
                break
        else:
            drafts.append({"agent": owner, "text": text})
        return {"drafts": drafts}
    if plan_.get("clarification") and not plan_.get("steps"):
        return {"drafts": [*drafts, {"agent": "analyst", "text": plan_["clarification"], "kind": "clarification"}]}
    context = {"plan": _public_plan(plan_) if plan_ else None,
               "tool_results": [{k: v for k, v in r.items() if k != "step_id"} for r in results],
               "must_mention": reflection.get("must_mention", []), "task": state.get("task"),
               "experiments_in_conversation": (state.get("experiment_ids") or [])[-6:]}
    msgs = [{"role": "system", "content": RESPONDER},
            {"role": "user", "content": (
                (f"Conversation summary:\n{data_block(state.get('summary'), 1200)}\n\n" if state.get("summary") else "")
                + (f"Recent conversation:\n{data_block(_history(state), 2000)}\n\n" if _history(state) else "")
                + f"User message:\n{data_block(message, 2000)}\n\nTool results and checks:\n{data_block(context, 9000)}\n\nWrite the answer."
            )}]
    multi = bool(state.get("queue")) or len(drafts) > 0
    streamed, llm_used = False, False
    try:
        emit = (lambda ch: rc.emit(run_id, "message_delta", {"delta": to_traditional(ch)})) if not multi else (lambda _ch: None)
        text = rc.llm_stream(run_id, "responder", msgs, emit, max_tokens=1200).strip()
        streamed = llm_used = bool(text)
    except LLMError:
        text = ""
    if not text:
        text = template_answer(message, plan_, results, reflection, state)
    out: dict[str, Any] = {"drafts": [*drafts, {"agent": "analyst", "text": to_traditional(text) if llm_used else text, "llm": llm_used}]}
    if streamed and not multi:
        out["streamed"] = True
    return out


NUM_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


def groundedness(text: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    """Share of numbers in the answer that also appear in the tool results (rounding-tolerant)."""
    blob = json.dumps([r.get("summary") or {} for r in results], ensure_ascii=False, default=str)
    pool = {float(x.replace(",", "")) for x in NUM_RE.findall(blob) if len(x) < 30}
    nums = [float(x.replace(",", "")) for x in NUM_RE.findall(text) if len(x.replace("-", "").replace(".", "")) >= 2 or "." in x]
    nums = [n for n in nums if not (1 <= n <= 10 and n == int(n))]  # skip list numbering / small counts
    if not nums:
        return {"numbers": 0, "supported": 0, "score": None}

    def supported(n: float) -> bool:
        for p in pool:
            if abs(n - p) <= max(0.0051, abs(p) * 0.006) or abs(n - p * 100) <= 0.051 or abs(n / 100 - p) <= 0.00051:
                return True
        return False

    ok = sum(1 for n in nums if supported(n))
    return {"numbers": len(nums), "supported": ok, "score": round(ok / len(nums), 3)}


def explain_error(err: str) -> str:
    """Turn common engine errors into a Chinese explanation with the next step (evaluation round 2, Q10)."""
    m = re.search(r"requires a numeric column; '([^']+)' is not", err)
    if m:
        return (f"「{m.group(1)}」目前不是數值欄位（可能夾雜文字或單位，例如「39年」），中位數補值需要數字。"
                f"可以先把它轉成數字（風險中心的建議修正或清理的「抽取數字／轉換型別」），再補值。")
    m = re.search(r"Unknown column|not found.*column|column[s]? .*not in", err, re.I)
    if m:
        return f"找不到指定的欄位（{err[:120]}）。請確認欄位名稱，或先選對資料版本。"
    if "LEAKAGE" in err.upper() or "洩漏" in err:
        return f"{err[:200]}　移除被點名的欄位後再試一次。"
    return err[:240] or "原因不明，請看步驟列的錯誤訊息。"


TOOL_TITLES = {"apply_cleaning": "套用清理", "train_model": "訓練模型", "clone_experiment": "沿用設定重新訓練", "create_feature_set": "建立特徵集"}


def template_answer(message: str, plan_: dict[str, Any], results: list[dict[str, Any]], reflection: dict[str, Any], state: AgentState,
                    footer: bool = True) -> str:
    """Grounded, rule-based answer used when no language model is available."""
    if not plan_.get("steps"):
        return ("我可以幫你：概覽與 EDA（「幫我分析這份資料」）、用 SQL 回答問題（或直接貼 SQL）、統計檢定（「A 和 B 有相關嗎」）、"
                "清理資料（需你核准）、訓練與比較模型（「用 Random Forest 預測 Churn」、「換成 Logistic Regression，其他條件一樣」、「比較剛剛兩次」）。")
    lines: list[str] = []
    for r in results:
        s = r.get("summary") or {}
        t = r["tool"]
        if r["status"] != "completed":
            continue
        if t == "inspect_dataset":
            issues = s.get("quality_issues") or []
            lines.append(f"資料共 {s.get('rows')} 列、{s.get('columns')} 欄，缺失比例 {s.get('missing_rate', 0):.1%}，重複列 {s.get('duplicate_rows')}。"
                         + ("主要品質問題：" + "；".join(f"{i['column'] or '整份資料'} {i.get('message_zh') or i['message']}" for i in issues[:4]) + "。" if issues else ""))
        elif t == "run_eda":
            tops = s.get("top_correlations") or []
            lines.append(f"已產生 {len(s.get('chart_ids') or [])} 張 EDA 圖表。"
                         + (f"相關最強的組合是 {tops[0]['a']} 與 {tops[0]['b']}（Pearson r = {tops[0]['pearson']:.3f}），相關不代表因果。" if tops and tops[0].get("pearson") is not None else ""))
        elif t == "run_statistical_test":
            lines.append(f"{s.get('method')}：{s.get('interpretation')}")
        elif t in ("execute_sql", "query_data"):
            lines.append(f"查詢回傳 {s.get('row_count')} 列，結果顯示在下方表格。")
        elif t == "preview_cleaning":
            lines.append(f"預覽「{s.get('method')}」：會影響 {s.get('affected_rows')} 列（{(s.get('affected_rate') or 0):.1%}）。若要套用，請說「套用」。")
        elif t == "apply_cleaning":
            lines.append(f"已建立新版本 v{s.get('version_number')}（{s.get('rows')} 列 × {s.get('columns')} 欄），原版本保留。")
        elif t in ("train_model", "clone_experiment"):
            pm, val = s.get("primary_metric"), s.get("primary_metric_value")
            base = (s.get("baseline") or {}).get(pm)
            lines.append(f"實驗 {s.get('name')}（{s.get('experiment_id')}）完成：驗證集 {pm} = {val:.4f}" if isinstance(val, (int, float)) else f"實驗 {s.get('name')} 狀態：{s.get('status')}")
            if isinstance(base, (int, float)):
                lines[-1] += f"，baseline 為 {base:.4f}"
            lines[-1] += "。"
        elif t == "compare_experiments":
            best = next((x for x in s.get("rows", []) if x["id"] == s.get("best_experiment_id")), None)
            lines.append(f"比較 {len(s.get('rows', []))} 個實驗（{s.get('primary_metric')}）：" + (f"最佳為 {best['name']}（{best['primary_metric_value']:.4f}）。" if best and isinstance(best.get('primary_metric_value'), (int, float)) else "無法決定最佳者。"))
        elif t == "suggest_features":
            props = s.get("proposals") or []
            lines.append("建議的候選特徵：" + "；".join(f"{p['name']}（{p.get('rationale', '')}）" for p in props[:6]) + "。"
                         + "要建立的話請說「建立特徵集」，建立前會請你核准。" if props else "目前找不到適合自動建議的特徵。")
        elif t == "preview_features":
            ws = [w for w in s.get("warnings") or [] if w.get("severity") in ("error", "warning")]
            lines.append(f"預覽會新增 {len(s.get('new_columns') or [])} 個欄位：{'、'.join((s.get('new_columns') or [])[:8])}。"
                         + ("風險：" + "；".join(w["message"] for w in ws[:3]) if ws else "沒有發現洩漏風險。"))
        elif t == "create_feature_set":
            lines.append(f"已建立特徵集「{s.get('name')} v{s.get('version')}」（{s.get('feature_set_id')}），共 {len(s.get('output_columns') or [])} 個特徵。"
                         "訓練模型時說「用剛剛的特徵集」就會套用，會學習參數的特徵只在訓練折內計算。")
        elif t == "list_models":
            lines.append("可用模型：" + "、".join(m["name"] for m in s.get("models", []) if m.get("available")))
    # reflection.must_mention is returned alongside the text and shown by the UI as "可靠性檢查提醒"
    rejected = [s for s in plan_.get("steps", []) if s.get("status") == "rejected"]
    if rejected:
        lines.append(f"你拒絕了「{TOOL_TITLES.get(rejected[0]['tool'], rejected[0]['tool'])}」，所以這一步和之後的步驟都沒有執行，資料與實驗都沒有變動。")
    failed = [st for st in plan_.get("steps", []) if st.get("status") == "failed"]
    for st in failed[:2]:
        lines.append(f"「{st.get('purpose') or TOOL_TITLES.get(st['tool'], st['tool'])}」沒有成功：{explain_error(st.get('error') or '')}")
    if not lines:
        lines.append("這次沒有成功完成任何步驟。")
    if footer:
        lines.append("（目前沒有連上語言模型，以上為規則模式整理的結果。）")
    return "\n\n".join(lines)


# ------------------------------------------------------------------ build
def build_graph(checkpointer: Any) -> Any:
    g = StateGraph(AgentState)
    # every node is wrapped so the UI can show which step is running and how long it took (agents/progress.py)
    g.add_node("load_context", traced("load_context", load_context))
    g.add_node("supervisor", traced("supervisor", supervisor))
    g.add_node("guide", traced("guide", guide.run))
    g.add_node("stats", traced("stats", stats_agent.run))
    g.add_node("sql", traced("sql", sql_agent.run))
    g.add_node("python", traced("python", python_agent.run))
    g.add_node("ml", traced("ml", ml_coach.run))
    g.add_node("plan", traced("plan", plan))
    g.add_node("approval", traced("approval", approval, step_describer()))
    g.add_node("execute", traced("execute", execute, step_describer()))
    g.add_node("reflect", traced("reflect", reflect))
    g.add_node("compose", traced("compose", compose))
    g.add_node("reviewer", traced("reviewer", reviewer))
    g.add_node("finalize", traced("finalize", finalize))
    g.add_edge(START, "load_context")
    g.add_edge("load_context", "supervisor")
    g.add_conditional_edges("supervisor", after_supervisor,
                            {n: n for n in ("guide", "plan", "stats", "sql", "python", "ml", "reviewer")})
    after = {"approval": "approval", "supervisor": "supervisor", "reviewer": "reviewer"}
    for n in ("guide", "stats", "sql", "python", "ml", "compose"):
        g.add_conditional_edges(n, after_specialist, after)
    routes = {"approval": "approval", "execute": "execute", "reflect": "reflect", "compose": "compose"}
    g.add_conditional_edges("plan", next_step, routes)
    g.add_conditional_edges("execute", next_step, routes)
    g.add_conditional_edges("approval", after_approval, routes)
    g.add_conditional_edges("reflect", after_reflect, {"plan": "plan", "compose": "compose"})
    g.add_edge("reviewer", "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer)


def new_run_id() -> str:
    return new_id("ar")
