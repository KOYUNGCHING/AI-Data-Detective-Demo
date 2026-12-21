"""🐍 Python engineer (AGENT_SPEC §8.5): write → lint → run in the sandbox → repair from the traceback; saving data is approved."""
from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig

from ...core.config import get_settings
from ...core.errors import AppError
from ...sandbox.lint import lint
from .. import run_context as rc
from ..common import Session, draft, last_user, run_id_of
from ..llm import LLMError, parse_json
from ..prompts.templates import PYTHON_WRITER, data_block
from ..state import AgentState

WRITE_ONLY = ("幫我寫", "寫一段", "寫一個", "給我程式", "程式怎麼寫", "怎麼寫")
RUN_WORDS = ("跑", "執行", "算", "畫", "看看", "結果")
SNIPPETS = ("df.describe()", "df.groupby('district')['monthly_rent'].mean().sort_values()",
            "px.histogram(df, x='monthly_rent')", "save_dataframe(df.dropna(), 'no_missing')")


def _mode(message: str, pc: dict[str, Any]) -> str:
    m = message.lower()
    if pc.get("code") and (pc.get("error") or any(w in m for w in ("錯", "修", "error", "為什麼", "fix"))):
        return "fix"
    if any(w in m for w in WRITE_ONLY) and not any(w in m for w in RUN_WORDS):
        return "write"
    return "run"


def run(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    run_id = run_id_of(config)
    pc = state.get("page_context") or {}
    message = pc.get("subquestion") or last_user(state)
    mode = _mode(message, pc)
    s = Session(state, config, "python")
    code_drafts = list(state.get("code_drafts") or [])
    text, used_llm, must, extra = "", False, [], {}
    try:
        schema = s.call("get_schema", {}, "讀取欄位", quiet=True).summary
        attempts: list[dict[str, Any]] = []
        out: dict[str, Any] = {}
        result: dict[str, Any] | None = None
        code = ""
        for n in range(1, get_settings().agent_max_code_attempts + 1):
            msgs = [{"role": "system", "content": PYTHON_WRITER},
                    {"role": "user", "content": f"Task ({mode}):\n{data_block(message, 1500)}\n\nData `df` schema:\n{data_block(schema['columns'], 4000)}\n"
                                                + (f"\nThe user's code:\n{data_block(pc.get('code'), 5000)}\n\nError:\n{data_block(pc.get('error') or '(none)', 2000)}\n" if mode == "fix" else "")
                                                + "".join(f"\nAttempt {a['n']} failed:\n{data_block(a['code'], 3000)}\nProblem:\n{data_block(a['error'], 1500)}\nFix it.\n" for a in attempts)}]
            try:
                out = parse_json(rc.llm_call(run_id, "python_write", msgs, max_tokens=1400).text) or {}
            except LLMError as e:
                raise AppError("NEEDS_LLM", "寫 Python 需要語言模型（設定 ADD_LLM_PROVIDER）。") from e
            except ValueError:
                attempts.append({"n": n, "code": "", "error": "reply was not JSON {code, explanation}"})
                continue
            used_llm = True
            code = str(out.get("code") or "").strip()
            problems = lint(code)
            if problems:
                attempts.append({"n": n, "code": code, "error": "; ".join(f"line {p['line']}: {p['message']}" for p in problems)})
                continue
            if mode == "write":
                break
            try:
                result = s.call("run_python", {"code": code}, f"第 {n} 次執行").summary
                break
            except AppError as e:
                tb = "\n".join((e.details or {}).get("traceback_tail") or []) if hasattr(e, "details") else ""
                attempts.append({"n": n, "code": code, "error": f"{e.message}\n{tb}"[-1800:]})
        else:
            raise AppError("PYTHON_FAILED", f"試了 {len(attempts)} 次都沒有成功：{attempts[-1]['error'][:300] if attempts else ''}")
        code_drafts.append({"language": "python", "code": code, "explanation": str(out.get("explanation") or "")[:3000], "run": result is not None})
        rc.emit(run_id, "code_draft", code_drafts[-1])
        parts = [str(out.get("explanation") or "").strip(), f"```python\n{code}\n```"]
        if result:
            if result.get("stdout"):
                parts.append("**輸出**\n\n```text\n" + result["stdout"][-1500:] + "\n```")
            if result.get("charts"):
                parts.append(f"產生了 {len(result['charts'])} 張圖，顯示在下方。")
            if len(attempts):
                parts.append(f"（前 {len(attempts)} 次有錯誤，已依錯誤訊息自動修正。）")
            staged = result.get("staged") or []
            if staged:
                st0 = staged[0]
                parts.append(f"程式用 `save_dataframe` 準備了「{st0['name']}」（{st0['rows']} 列 × {st0['columns']} 欄）。要存成新的資料版本，請先核准。")
                extra["plan"] = {"intent": "action", "goal": "存成新資料版本", "source": "python",
                                 "steps": [{"id": "s1", "tool": "save_python_version", "args": {"run_id": result["run_id"], "index": 0,
                                                                                                "label": f"python: {st0['name']}"},
                                            "purpose": f"把「{st0['name']}」存成新版本", "status": "pending"}]}
                extra["step_index"] = 0
        else:
            parts.append("這段程式還沒有執行，可以按「放進 Python Editor」再執行。")
        text = "\n\n".join(p for p in parts if p)
    except AppError as e:
        if e.code == "NEEDS_LLM":
            text = (f"{e.message}\n\n你可以直接在 Python Editor 寫程式，資料已經載入為 `df`。常用的寫法：\n\n```python\n"
                    + "\n".join(SNIPPETS) + "\n```")
        else:
            text = f"這次沒有成功：{e.message}"
            must.append(f"Python 執行失敗：{e.message[:200]}")
    res = s.updates()
    res.update(extra)
    res.update({"drafts": draft(state, "python", text, llm=used_llm, must_mention=must), "code_drafts": code_drafts})
    return res
