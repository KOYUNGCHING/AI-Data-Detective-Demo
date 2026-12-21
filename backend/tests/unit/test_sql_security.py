from __future__ import annotations

import pandas as pd
import pytest

from app.core.errors import AppError
from app.data_engine.sql_engine import execute_sql, view_name_for

TABLES = {"data": pd.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "x"]})}


def test_basic_aggregation() -> None:
    r = execute_sql("select b, sum(a) as s from data group by b order by b", TABLES)
    assert r.rows == [["x", 4], ["y", 2]]


def test_row_limit_truncates() -> None:
    big = {"data": pd.DataFrame({"a": range(100)})}
    r = execute_sql("select * from data", big, row_limit=10)
    assert r.row_count == 10 and r.truncated


@pytest.mark.parametrize("q,code", [
    ("select * from read_csv('/etc/passwd')", "SQL_FORBIDDEN_SOURCE"),
    ("select * from '/etc/passwd'", "SQL_UNKNOWN_TABLE"),
    ("select * from read_text('/etc/hosts')", "SQL_FORBIDDEN_SOURCE"),
    ("drop table data", "SQL_NOT_READ_ONLY"),
    ("delete from data", "SQL_NOT_READ_ONLY"),
    ("create table x as select 1", "SQL_NOT_READ_ONLY"),
    ("copy data to '/tmp/x.csv'", "SQL_NOT_READ_ONLY"),
    ("attach 'evil.db'", "SQL_NOT_READ_ONLY"),
    ("install httpfs", "SQL_NOT_READ_ONLY"),
    ("pragma version", "SQL_NOT_READ_ONLY"),
    ("select 1; select 2", "SQL_MULTIPLE_STATEMENTS"),
    ("select getenv('HOME')", "SQL_FORBIDDEN_FUNCTION"),
    ("select * from main.data", "SQL_FORBIDDEN_SOURCE"),
    ("select * from secrets", "SQL_UNKNOWN_TABLE"),
    ("select * into x from data", "SQL_NOT_READ_ONLY"),
    ("SELECT * FROM data WHERE a IN (SELECT 1 FROM read_parquet('x'))", "SQL_FORBIDDEN_SOURCE"),
])
def test_blocked(q: str, code: str) -> None:
    with pytest.raises(AppError) as e:
        execute_sql(q, TABLES)
    assert e.value.code == code


def test_cte_names_allowed() -> None:
    r = execute_sql("with t as (select a from data) select max(a) from t", TABLES)
    assert r.rows == [[3]]


def test_timeout() -> None:
    big = {"data": pd.DataFrame({"a": range(5000)})}
    with pytest.raises(AppError) as e:
        execute_sql("select sum(x.a * y.a + z.a) from data x, data y, data z", big, timeout_s=0.5)
    assert e.value.code == "SQL_TIMEOUT"


def test_view_name() -> None:
    assert view_name_for("Sales Data 2024.csv") == "sales_data_2024"
    assert view_name_for("2024.csv") == "t_2024"
