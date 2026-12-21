"""SQL engineer tools (AGENT_SPEC §8.4, §9): schema, real column values, validation and EXPLAIN — all read-only."""
from __future__ import annotations

import difflib
from typing import Any

from pydantic import BaseModel, Field

from ...core.errors import AppError
from ...data_engine.profiling import infer_semantic_type
from ...data_engine.sql_engine import _connect, validate_sql, view_name_for
from ...storage import datasets as svc
from ...storage import files
from .registry import ToolContext, ToolResult, tool


def _df(ctx: ToolContext):  # type: ignore[no-untyped-def]
    return files.read_version(svc.get_version(ctx.dataset_id, ctx.version_id).id)


def schema_of(ctx: ToolContext, examples: int = 3) -> list[dict[str, Any]]:
    df = _df(ctx)
    out = []
    for c in df.columns:
        s = df[c]
        vals = [str(x)[:30] for x in s.dropna().astype(str).unique()[:examples]]
        out.append({"name": c, "dtype": str(s.dtype), "semantic_type": infer_semantic_type(c, s),
                    "null_rate": round(float(s.isna().mean()), 4), "unique": int(s.nunique()), "examples": vals})
    return out


class NoArgs(BaseModel):
    pass


@tool("get_schema", "Columns of the current dataset version: name, type, semantic type, missing rate, unique count, example values.",
      NoArgs, "none", timeout_s=10, agents=("sql", "python", "stats", "ml"))
def get_schema(ctx: ToolContext, _a: NoArgs) -> ToolResult:
    cols = schema_of(ctx)
    return ToolResult(summary={"table": "data", "rows": int(len(_df(ctx))), "columns": cols})


class ValuesArgs(BaseModel):
    column: str
    q: str | None = Field(None, description="Text to look for; returns the most similar existing values")
    k: int = Field(20, ge=1, le=100)


def similar_values(series, q: str | None, k: int) -> list[dict[str, Any]]:  # type: ignore[no-untyped-def]
    counts = series.dropna().astype(str).value_counts()
    if q:
        ql = q.strip().lower()
        scored = []
        for v, n in counts.items():
            vl = v.lower()
            score = 1.0 if vl == ql else 0.9 if (ql in vl or vl in ql) else difflib.SequenceMatcher(None, ql, vl).ratio()
            if score >= 0.5:
                scored.append((score, int(n), v))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [{"value": v, "count": n, "score": round(sc, 2)} for sc, n, v in scored[:k]]
    return [{"value": v, "count": int(n)} for v, n in counts.head(k).items()]


@tool("column_values", "Existing values of a column (most frequent, or most similar to `q`) — use before writing WHERE conditions.",
      ValuesArgs, "none", timeout_s=15, agents=("sql",))
def column_values(ctx: ToolContext, a: ValuesArgs) -> ToolResult:
    df = _df(ctx)
    if a.column not in df.columns:
        raise AppError("COLUMN_NOT_FOUND", f"Column not found: {a.column}")
    return ToolResult(summary={"column": a.column, "values": similar_values(df[a.column], a.q, a.k)})


class QueryArgs(BaseModel):
    query: str = Field(..., max_length=20_000)


def _tables(ctx: ToolContext) -> dict[str, Any]:
    d = svc.get_dataset(ctx.dataset_id)
    df = _df(ctx)
    return {"data": df, view_name_for(d.name): df}


@tool("validate_sql", "Check a query without running it: single read-only statement, known tables, no files or extensions.",
      QueryArgs, "none", timeout_s=5, agents=("sql",))
def validate_sql_tool(ctx: ToolContext, a: QueryArgs) -> ToolResult:
    tables = _tables(ctx)
    tree = validate_sql(a.query, set(tables))
    cols = {str(c.name) for c in tree.find_all(__import__("sqlglot").exp.Column)}
    have = {c.lower() for c in tables["data"].columns}
    unknown = sorted(c for c in cols if c.lower() not in have)
    return ToolResult(summary={"ok": True, "columns_used": sorted(cols), "unknown_names": unknown,
                               "note": "unknown_names may be aliases defined in the query" if unknown else ""})


def explain(ctx: ToolContext, query: str) -> None:
    """Plan the query in DuckDB (type and name errors) without reading result rows."""
    tables = _tables(ctx)
    tree = validate_sql(query, set(tables))
    con = _connect(files.get_settings().sql_memory_limit)
    try:
        for name, df in tables.items():
            con.register(name, df)
        con.execute("SET enable_external_access=false")
        con.execute("EXPLAIN " + tree.sql(dialect="duckdb")).fetchall()
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001 — DuckDB binder / type errors
        raise AppError("SQL_EXPLAIN_ERROR", str(e).splitlines()[0][:300]) from e
    finally:
        con.close()


@tool("explain_sql", "Plan a query with DuckDB EXPLAIN to catch name and type errors before running it.", QueryArgs, "none",
      timeout_s=15, agents=("sql",))
def explain_sql(ctx: ToolContext, a: QueryArgs) -> ToolResult:
    explain(ctx, a.query)
    return ToolResult(summary={"ok": True})
