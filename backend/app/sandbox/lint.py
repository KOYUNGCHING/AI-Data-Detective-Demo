"""Static checks before agent-written Python reaches the sandbox (AGENT_SPEC §8.5).

The sandbox is the real boundary (separate process / container, no network, limits); this lint rejects obviously
unsafe or out-of-contract code early, with a message the agent can use to rewrite it.
"""
from __future__ import annotations

import ast
from typing import Any

ALLOWED_IMPORTS = {"pandas", "numpy", "scipy", "statsmodels", "sklearn", "plotly", "math", "statistics", "re", "datetime",
                   "collections", "itertools", "functools", "json"}
BANNED_CALLS = {"eval", "exec", "compile", "__import__", "open", "globals", "locals", "vars", "getattr", "setattr", "delattr",
                "input", "breakpoint", "exit", "quit"}
BANNED_ATTRS = {"system", "popen", "remove", "unlink", "rmtree", "to_csv", "to_parquet", "to_excel", "to_pickle", "read_csv",
                "read_excel", "read_parquet", "read_json", "read_sql", "read_pickle", "read_html", "write_html", "write_image"}


def lint(code: str) -> list[dict[str, Any]]:
    """Return a list of problems ({line, code, message}); empty means OK to run."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [{"line": e.lineno or 0, "code": "SYNTAX_ERROR", "message": f"語法錯誤：{e.msg}"}]
    out: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for mod in mods:
                if mod.split(".")[0] not in ALLOWED_IMPORTS:
                    out.append({"line": line, "code": "IMPORT_NOT_ALLOWED", "message": f"不可以 import {mod}（只能用 {', '.join(sorted(ALLOWED_IMPORTS))}）"})
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in BANNED_CALLS:
            out.append({"line": line, "code": "CALL_NOT_ALLOWED", "message": f"不可以呼叫 {node.func.id}()"})
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                out.append({"line": line, "code": "DUNDER", "message": f"不可以存取 {node.attr}"})
            elif node.attr in BANNED_ATTRS:
                out.append({"line": line, "code": "IO_NOT_ALLOWED", "message": f"不可以讀寫檔案或執行系統指令（{node.attr}）；要保存資料請用 save_dataframe(frame, name)"})
    return out
