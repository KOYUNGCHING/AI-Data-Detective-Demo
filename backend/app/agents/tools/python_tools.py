"""Python engineer tools (AGENT_SPEC §8.5, §9): lint, run in the sandbox, save a staged DataFrame as a version (approved)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from ...core.errors import AppError
from ...sandbox.lint import lint
from .registry import ToolContext, ToolResult, tool


class CodeArgs(BaseModel):
    code: str = Field(..., max_length=20_000)


@tool("lint_python", "Static check of Python before running: syntax, allowed imports, no file / system / network access.",
      CodeArgs, "none", timeout_s=5, agents=("python",))
def lint_python(_ctx: ToolContext, a: CodeArgs) -> ToolResult:
    problems = lint(a.code)
    return ToolResult(summary={"ok": not problems, "problems": problems})


@tool("run_python", "Run Python in the sandbox on a read-only copy of the data (`df`); returns stdout, errors, figures, staged DataFrames.",
      CodeArgs, "artifact", timeout_s=60, agents=("python",))
def run_python(ctx: ToolContext, a: CodeArgs) -> ToolResult:
    from ...api.python import run_code

    problems = lint(a.code)
    if problems:
        raise AppError("PYTHON_LINT", "；".join(f"第 {p['line']} 行：{p['message']}" for p in problems[:5]))
    p = run_code(ctx.dataset_id, ctx.version_id, a.code)
    err = p.get("error") or {}
    tbv = err.get("traceback") or []
    tb = [str(x) for x in (tbv if isinstance(tbv, list) else str(tbv).splitlines())][-20:]
    summary: dict[str, Any] = {"run_id": p["run_id"], "status": p["status"], "stdout": (p.get("stdout") or "")[-4000:],
                               "error": {"type": err.get("type"), "message": str(err.get("message") or "")[:500], "traceback_tail": tb} if err else None,
                               "staged": p.get("staged") or [], "charts": [c["id"] for c in p.get("charts") or []],
                               "tables": [o.get("title") or "table" for o in p.get("outputs") or [] if o.get("type") == "table"][:5]}
    arts = [{"type": "chart", "chart_id": c["id"], "title": c.get("title"), "spec": c.get("spec")} for c in p.get("charts") or []]
    arts.append({"type": "python_run", "run_id": p["run_id"], "status": p["status"], "stdout": summary["stdout"][-2000:], "staged": summary["staged"]})
    if p["status"] != "completed":
        raise AppError("PYTHON_RUNTIME_ERROR", f"{err.get('type') or p['status']}: {str(err.get('message') or '')[:300]}",
                       details={"traceback_tail": tb, "run_id": p["run_id"]})
    return ToolResult(summary=summary, artifacts=arts)


class PublishArgs(BaseModel):
    run_id: str
    index: int = 0
    label: str | None = Field(None, max_length=200)


def _publish_approval(_ctx: ToolContext, a: PublishArgs) -> dict[str, Any]:
    from ...storage.db import PythonRun, session_scope

    with session_scope() as s:
        r = s.get(PythonRun, a.run_id)
        item = next((x for x in (r.staged or []) if x["index"] == a.index), None) if r else None
    return {"title": "把 Python 產生的資料存成新版本", "name": (item or {}).get("name"), "rows": (item or {}).get("rows"),
            "columns": (item or {}).get("column_names"), "effect": "建立新的資料版本並設為目前版本；原始資料與舊版本都保留，可以切回去"}


@tool("save_python_version", "Save a DataFrame staged by run_python (save_dataframe) as a NEW dataset version. Requires approval.",
      PublishArgs, "persistent", timeout_s=60, retryable=False, needs_approval=lambda _a: True, approval_summary=_publish_approval,
      agents=("python",))
def save_python_version(_ctx: ToolContext, a: PublishArgs) -> ToolResult:
    from ...api.python import PublishBody, publish_core

    v = publish_core(a.run_id, PublishBody(index=a.index, label=a.label, confirm=True))["version"]
    return ToolResult(summary={"new_version_id": v["id"], "version_number": v.get("version_number"), "rows": v.get("row_count"),
                               "columns": v.get("column_count")},
                      artifacts=[{"type": "version", "version_id": v["id"], "version_number": v.get("version_number")}],
                      state={"dataset_version_id": v["id"]})
