"""Read-only SQL over dataset versions with DuckDB (M06 / SRS §13, NFR-SEC-02).

Defence in depth — not a "starts with SELECT" check:
1. Parse with sqlglot (DuckDB dialect); exactly one statement; must be a query.
2. Walk the AST: every table reference must be an allowed dataset view or a CTE;
   no table functions (read_csv, read_parquet, glob, ...), no denylisted functions.
3. Execute in a fresh in-memory DuckDB with data registered from Python,
   external access disabled, extension autoload/install disabled, config locked,
   memory/thread limits, a wall-clock timeout (interrupt) and a row cap.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any

import duckdb
import pandas as pd
import sqlglot
from sqlglot import exp

from ..core.errors import AppError

DENY_FUNCTIONS = {
    "read_csv", "read_csv_auto", "read_parquet", "parquet_scan", "read_json", "read_json_auto", "read_ndjson",
    "read_text", "read_blob", "glob", "sniff_csv", "parquet_metadata", "parquet_schema", "getenv", "current_setting",
    "duckdb_settings", "duckdb_extensions", "duckdb_secrets", "load_extension", "install_extension", "query",
    "query_table", "iceberg_scan", "delta_scan", "sqlite_scan", "postgres_scan", "mysql_scan", "read_xlsx",
    "pragma_table_info", "duckdb_databases", "duckdb_tables", "duckdb_views", "duckdb_functions",
}

ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Subquery)


def view_name_for(dataset_name: str) -> str:
    base = re.sub(r"\.[A-Za-z0-9]+$", "", dataset_name)
    name = re.sub(r"[^0-9A-Za-z_]", "_", base).strip("_").lower() or "dataset"
    if name[0].isdigit():
        name = f"t_{name}"
    return name


@dataclass
class SQLResult:
    columns: list[dict[str, str]]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    elapsed_ms: float


def validate_sql(sql: str, allowed_tables: set[str]) -> exp.Expression:
    text = sql.strip().rstrip(";").strip()
    if not text:
        raise AppError("SQL_EMPTY", "Query is empty")
    try:
        statements = [s for s in sqlglot.parse(text, read="duckdb") if s is not None]
    except sqlglot.errors.ParseError as e:
        msg = str(e).splitlines()[0][:300]
        raise AppError("SQL_PARSE_ERROR", f"SQL syntax error: {msg}") from e
    if len(statements) != 1:
        raise AppError("SQL_MULTIPLE_STATEMENTS", "Only one statement per execution is allowed")
    tree = statements[0]
    root = tree
    if not isinstance(root, ALLOWED_ROOTS):
        raise AppError("SQL_NOT_READ_ONLY", f"Only read-only queries are allowed (got {type(root).__name__.upper()})")

    for node in tree.walk():
        if isinstance(node, (exp.Command, exp.Pragma, exp.Copy, exp.Attach, exp.Detach, exp.Insert, exp.Update,
                             exp.Delete, exp.Create, exp.Drop, exp.Alter, exp.Set, exp.Use, exp.Merge, exp.Transaction,
                             exp.Commit, exp.Rollback, exp.Install, exp.Into)):
            raise AppError("SQL_NOT_READ_ONLY", f"Statement element not allowed: {type(node).__name__}")

    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    allowed = {t.lower() for t in allowed_tables} | cte_names

    for table in tree.find_all(exp.Table):
        # A table whose "this" is a function call is a table function: read_csv('...') etc.
        if not isinstance(table.this, exp.Identifier):
            raise AppError("SQL_FORBIDDEN_SOURCE", "Table functions and file paths are not allowed as data sources")
        if table.args.get("db") or table.args.get("catalog"):
            raise AppError("SQL_FORBIDDEN_SOURCE", "Qualified (schema/catalog) table names are not allowed")
        name = table.name.lower()
        if name not in allowed:
            raise AppError("SQL_UNKNOWN_TABLE", f"Unknown table '{table.name}'. Available: {', '.join(sorted(allowed_tables))}")

    for fn in tree.find_all(exp.Func):
        fname = (fn.sql_name() if not isinstance(fn, exp.Anonymous) else str(fn.this)).lower()
        if fname in DENY_FUNCTIONS or fname.startswith("read_") or fname.endswith("_scan"):
            raise AppError("SQL_FORBIDDEN_FUNCTION", f"Function '{fname}' is not allowed")
    return tree


def _connect(memory_limit: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    con.execute("SET allow_community_extensions=false")
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute("SET threads=2")
    return con


def execute_sql(
    sql: str,
    tables: dict[str, pd.DataFrame],
    row_limit: int = 5000,
    timeout_s: float = 10.0,
    memory_limit: str = "1GB",
) -> SQLResult:
    tree = validate_sql(sql, set(tables))
    inner = tree.sql(dialect="duckdb")
    wrapped = f"SELECT * FROM ({inner}) AS __q LIMIT {int(row_limit) + 1}"

    con = _connect(memory_limit)
    try:
        for name, df in tables.items():
            con.register(name, df)
        # Lock down AFTER registering in-memory data.
        con.execute("SET enable_external_access=false")
        con.execute("SET lock_configuration=true")

        result: dict[str, Any] = {}

        def run() -> None:
            try:
                cur = con.execute(wrapped)
                result["columns"] = [{"name": d[0], "type": str(d[1])} for d in cur.description]
                result["rows"] = cur.fetchall()
            except Exception as e:  # noqa: BLE001
                result["error"] = e

        start = time.perf_counter()
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout_s)
        if t.is_alive():
            con.interrupt()
            t.join(2)
            raise AppError("SQL_TIMEOUT", f"Query exceeded the {timeout_s:g}s time limit and was cancelled")
        elapsed = (time.perf_counter() - start) * 1000
        if "error" in result:
            e = result["error"]
            msg = str(e).splitlines()[0][:400]
            raise AppError("SQL_EXECUTION_ERROR", msg)
        rows = result["rows"]
        truncated = len(rows) > row_limit
        rows = rows[:row_limit]
        return SQLResult(columns=result["columns"], rows=[list(r) for r in rows], row_count=len(rows), truncated=truncated, elapsed_ms=elapsed)
    finally:
        con.close()
