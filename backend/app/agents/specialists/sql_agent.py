"""🗄 SQL engineer (AGENT_SPEC §8.4): answer with SQL, write SQL for the user, fix the user's SQL.

Pipeline: ground (real column values) → write → validate (AST) → EXPLAIN → run → repair from the error (≤ N attempts).
Also used by the analyst as `query_data` (answer_with_sql without a Session).
"""
from __future__ import annotations

import re
from typing import Any

from langchain_core.runnables import RunnableConfig

from ...core.config import get_settings
from ...core.errors import AppError
from ...storage import datasets as svc
from ...storage import files
from .. import run_context as rc
from ..common import Session, context_of, draft, last_user, run_id_of, sample_rows, tool_ctx
from ..llm import LLMError, parse_json
from ..prompts.templates import SQL_ANSWER, SQL_FIXER, SQL_SCHEMA, SQL_WRITER, data_block
from ..state import AgentState
from ..tools.registry import REGISTRY, ToolContext, ToolResult
from ..tools.sql_tools import explain, similar_values

WRITE_WORDS = ("幫我寫", "寫一個", "寫一段", "給我 sql", "給我sql", "sql 怎麼寫", "sql怎麼寫", "怎麼寫")
TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,}|[\u4e00-\u9fff]{2,}")


def value_hints(ctx: ToolContext, question: str, columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For text columns, the existing values that look like words in the question (「大安」→「大安區」)."""
    df = files.read_version(svc.get_version(ctx.dataset_id, ctx.version_id).id)
    tokens = [t for t in TOKEN_RE.findall(question) if t.lower() not in {c["name"].lower() for c in columns}]
    hints = []
    for c in columns:
        if c["semantic_type"] not in ("categorical", "text", "boolean") or c.get("unique", 0) > 300:
            continue
        for t in tokens[:12]:
            vals = [v for v in similar_values(df[c["name"]], t, 3) if v.get("score", 0) >= 0.66]
            if vals:
                hints.append({"column": c["name"], "you_wrote": t, "existing_values": [v["value"] for v in vals]})
    return hints[:10]


def _write(run_id: str, question: str, schema: list[dict[str, Any]], samples: list[dict[str, Any]], hints: list[dict[str, Any]],
           attempts: list[dict[str, Any]], prompt: str = SQL_WRITER, extra: str = "") -> dict[str, Any]:
    msgs = [{"role": "system", "content": prompt},
            {"role": "user", "content": (
                f"Question: {data_block(question, 1500)}\n\nTable `data` schema:\n{data_block(schema, 4000)}\n\n"
                f"Example rows (truncated):\n{data_block(samples, 1500)}"
                + (f"\n\nExisting values that match words in the question (use these exact values):\n{data_block(hints, 1200)}" if hints else "")
                + extra
                + "".join(f"\n\nAttempt {a['attempt']} failed.\nSQL: {a['sql']}\nError: {a['error']}\nFix the query." for a in attempts))}]
    node = "sql_subagent" if prompt is SQL_WRITER else "sql_fix"
    return parse_json(rc.llm_call(run_id, node, msgs, json_schema=SQL_SCHEMA, max_tokens=700).text) or {}


def answer_with_sql(run_id: str, ctx: ToolContext, question: str, columns: list[dict[str, Any]], samples: list[dict[str, Any]],
                    state: AgentState | None = None, session: Session | None = None) -> ToolResult:
    attempts: list[dict[str, Any]] = []
    schema = [{"name": c["name"], "type": c.get("dtype"), "semantic": c.get("semantic_type")} for c in columns]
    hints = value_hints(ctx, question, columns)
    n_max = get_settings().agent_max_code_attempts
    for n in range(1, n_max + 1):
        try:
            sql = str(_write(run_id, question, schema, samples, hints, attempts).get("sql", "")).strip().rstrip(";")
        except (LLMError, AttributeError) as e:
            if isinstance(e, LLMError) and ("no language model" in str(e) or "budget" in str(e)):
                raise AppError("NEEDS_LLM", "用一句話問資料需要連上語言模型才能自動寫 SQL；你可以直接貼 SQL，或在 backend/.env 設定 ADD_LLM_PROVIDER。") from e
            attempts.append({"attempt": n, "sql": "", "error": f"model output unusable: {str(e)[:200]}"})
            continue
        if not sql:
            attempts.append({"attempt": n, "sql": "", "error": "empty query"})
            continue
        ctx.progress(f"SQL 嘗試 {n}: {sql[:160]}")
        try:
            explain(ctx, sql)
            res = session.call("execute_sql", {"query": sql}, f"第 {n} 次嘗試") if session \
                else REGISTRY["execute_sql"].fn(ctx, REGISTRY["execute_sql"].parse({"query": sql}))
        except AppError as e:
            attempts.append({"attempt": n, "sql": sql, "error": f"{e.code}: {e.message}"})
            continue
        if res.summary.get("row_count", 0) == 0 and n < n_max and hints == [] and re.search(r"\bwhere\b", sql, re.I):
            attempts.append({"attempt": n, "sql": sql, "error": "query returned 0 rows — the WHERE values may not exist in the data"})
            continue
        res.summary.update({"question": question, "attempts": n, "sql": sql})
        if attempts:
            res.summary["repaired_errors"] = [a["error"][:200] for a in attempts]
        return res
    raise AppError("SQL_GENERATION_FAILED", f"Could not produce a valid query after {n_max} attempts.", details={"attempts": attempts})


def _mode(message: str, page_ctx: dict[str, Any]) -> str:
    m = message.strip().lower()
    if page_ctx.get("sql") and (page_ctx.get("error") or any(w in m for w in ("錯", "修", "error", "為什麼", "fix"))):
        return "fix"
    if m.startswith(("select ", "with ")):
        return "run"
    if any(w in m for w in WRITE_WORDS):
        return "write"
    return "answer"


def run(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = run_id_of(config)
    page_ctx = state.get("page_context") or {}
    message = page_ctx.get("subquestion") or last_user(state)
    s = Session(state, config, "sql")
    mode = _mode(message, page_ctx)
    code_drafts = list(state.get("code_drafts") or [])
    text, used_llm, must = "", False, []
    try:
        if mode == "run":
            res = s.call("execute_sql", {"query": message.strip().rstrip(";")}, "執行你提供的 SQL")
            text = f"查詢回傳 {res.summary.get('row_count')} 列" + ("（已截斷，只顯示部分列）" if res.summary.get("truncated") else "") + "，結果在下方表格。"
        elif mode == "answer":
            c = context_of(state)
            res = answer_with_sql(run_id, tool_ctx(state, run_id), message, c.columns, sample_rows(state), state, s)
            sql = res.summary["sql"]
            code_drafts.append({"language": "sql", "code": sql, "explanation": "回答這個問題用的查詢", "run": True})
            rc.emit(run_id, "code_draft", code_drafts[-1])
            try:
                msgs = [{"role": "system", "content": SQL_ANSWER},
                        {"role": "user", "content": f"Question:\n{data_block(message, 1500)}\n\nSQL:\n{data_block(sql, 2000)}\n\n"
                                                    f"Result:\n{data_block({k: res.summary.get(k) for k in ('row_count', 'truncated', 'columns', 'rows')}, 5000)}"}]
                text = rc.llm_call(run_id, "sql_answer", msgs, max_tokens=500).text.strip()
                used_llm = bool(text)
            except LLMError:
                text = ""
            if not text:
                text = f"查詢回傳 {res.summary.get('row_count')} 列，結果在下方表格。"
            if res.summary.get("row_count", 0) == 0:
                must.append("查詢沒有回傳任何資料列，條件可能過嚴或欄位值不同。")
            if res.summary.get("attempts", 1) > 1:
                text += f"\n\n（第 {res.summary['attempts']} 次嘗試才成功，前面的錯誤已自動修正。）"
            text += f"\n\n<details><summary>使用的 SQL</summary>\n\n```sql\n{sql}\n```\n</details>"
        else:  # write / fix need a model
            c = context_of(state)
            schema = [{"name": x["name"], "type": x.get("dtype"), "semantic": x.get("semantic_type")} for x in c.columns]
            hints = value_hints(tool_ctx(state, run_id), message, c.columns)
            extra = ""
            if mode == "fix":
                extra = f"\n\nThe user's SQL:\n{data_block(page_ctx.get('sql'), 4000)}\n\nError:\n{data_block(page_ctx.get('error') or '(none given)', 1500)}"
            attempts: list[dict[str, Any]] = []
            out: dict[str, Any] = {}
            for n in range(1, get_settings().agent_max_code_attempts + 1):
                try:
                    out = _write(run_id, message, schema, sample_rows(state), hints, attempts, SQL_FIXER, extra)
                except LLMError as e:
                    raise AppError("NEEDS_LLM", "寫 SQL 或修 SQL 需要語言模型（設定 ADD_LLM_PROVIDER）。") from e
                sql = str(out.get("sql", "")).strip().rstrip(";")
                try:
                    explain(tool_ctx(state, run_id), sql)
                    break
                except AppError as e:
                    attempts.append({"attempt": n, "sql": sql, "error": f"{e.code}: {e.message}"})
            else:
                raise AppError("SQL_GENERATION_FAILED", "幾次嘗試都沒有產生可以執行的 SQL。")
            used_llm = True
            code_drafts.append({"language": "sql", "code": sql, "explanation": str(out.get("explanation") or "")[:2000], "run": False})
            rc.emit(run_id, "code_draft", code_drafts[-1])
            head = "問題在這裡：" + str(out.get("diagnosis") or "") + "\n\n修正後的 SQL：" if mode == "fix" else "這是你要的 SQL（還沒有執行，可以放進 SQL Editor 再按執行）："
            text = f"{head}\n\n```sql\n{sql}\n```\n\n{out.get('explanation') or ''}".strip()
    except AppError as e:
        if e.code == "NEEDS_LLM":
            cols = "、".join(x["name"] for x in context_of(state).columns[:20])
            text = (f"{e.message}\n\n目前資料表叫 `data`，欄位有：{cols}。你也可以直接把 SQL 貼給我，我會先檢查再執行，例如：\n\n"
                    "```sql\nselect district, count(*) as n, avg(monthly_rent) as avg_rent\nfrom data group by district order by avg_rent desc\n```")
        else:
            text = f"這次沒有成功：{e.message}"
            must.append(f"SQL 失敗：{e.message}")
    out_state = s.updates()
    out_state.update({"drafts": draft(state, "sql", text, llm=used_llm, must_mention=must), "code_drafts": code_drafts})
    if s.extra.get("last_sql") is None and code_drafts:
        out_state["last_sql"] = code_drafts[-1]["code"]
    return out_state
