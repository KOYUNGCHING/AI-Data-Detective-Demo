"""M06 — SQL workspace (read-only DuckDB). The Python workspace lives in api/python.py."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..core.config import get_settings
from ..core.errors import AppError
from ..core.responses import new_id, ok
from ..data_engine.sql_engine import execute_sql, view_name_for
from ..data_engine.utils import to_jsonable
from ..storage import datasets as svc
from ..storage import files, scope
from ..storage.db import QueryRecord, session_scope

router = APIRouter(tags=["code"])


class SQLRequest(BaseModel):
    dataset_id: str
    version_id: str | None = None
    query: str = Field(..., max_length=20_000)
    extra_dataset_ids: list[str] = Field(default_factory=list, description="Other datasets to expose (active versions)")


@router.get("/sql/tables")
def sql_tables(request: Request, dataset_id: str, version_id: str | None = None) -> dict[str, Any]:
    """Schema for editor hints: the selected dataset is exposed as `data` and by its sql_name."""
    d = svc.get_dataset(dataset_id)
    v = svc.get_version(dataset_id, version_id)
    others = []
    for item in svc.list_datasets():
        if item["id"] != dataset_id and item["active_version"]:
            others.append({"name": item["sql_name"], "dataset_id": item["id"], "columns": item["active_version"]["schema"]})
    return ok(request, {
        "primary": {"names": ["data", view_name_for(d.name)], "version_id": v.id, "columns": v.schema_},
        "others": others,
    })


@router.post("/sql/execute")
def sql_execute(request: Request, body: SQLRequest) -> dict[str, Any]:
    st = get_settings()
    d = svc.get_dataset(body.dataset_id)
    v = svc.get_version(body.dataset_id, body.version_id)
    df = files.read_version(v.id)
    tables = {"data": df, view_name_for(d.name): df}
    for other_id in body.extra_dataset_ids[:5]:
        od = svc.get_dataset(other_id)
        ov = svc.get_version(other_id)
        tables[view_name_for(od.name)] = files.read_version(ov.id)
    qid = new_id("q")
    try:
        res = execute_sql(body.query, tables, st.sql_row_limit, st.sql_timeout_s, st.sql_memory_limit)
    except AppError as e:
        with session_scope() as s:
            s.add(QueryRecord(id=qid, dataset_version_id=v.id, sql=body.query, status="failed", error=e.message))
        raise
    with session_scope() as s:
        s.add(QueryRecord(id=qid, dataset_version_id=v.id, sql=body.query, status="completed",
                          row_count=res.row_count, elapsed_ms=res.elapsed_ms))
    return ok(request, {
        "result_id": qid,
        "dataset_version_id": v.id,
        "columns": res.columns,
        "rows": to_jsonable(res.rows),
        "row_count": res.row_count,
        "truncated": res.truncated,
        "row_limit": st.sql_row_limit,
        "elapsed_ms": round(res.elapsed_ms, 1),
    })


@router.get("/sql/history")
def sql_history(request: Request, dataset_id: str | None = None, saved_only: bool = False, limit: int = 50) -> dict[str, Any]:
    with session_scope() as s:
        q = select(QueryRecord).where(QueryRecord.dataset_version_id.in_(scope.version_ids())).order_by(QueryRecord.created_at.desc()).limit(min(limit, 200))
        if dataset_id:
            q = q.where(QueryRecord.dataset_version_id.in_([x["id"] for x in svc.list_versions(dataset_id)]))
        if saved_only:
            q = q.where(QueryRecord.saved == 1)
        return ok(request, [{"id": r.id, "sql": r.sql, "name": r.name, "saved": bool(r.saved), "status": r.status,
                             "row_count": r.row_count, "elapsed_ms": r.elapsed_ms, "error": r.error,
                             "dataset_version_id": r.dataset_version_id, "created_at": r.created_at.isoformat()}
                            for r in s.scalars(q).all()])


class SaveQueryBody(BaseModel):
    dataset_id: str
    version_id: str | None = None
    name: str = Field(..., min_length=1, max_length=200)
    query: str = Field(..., max_length=20_000)


@router.post("/sql/saved")
def save_query(request: Request, body: SaveQueryBody) -> dict[str, Any]:
    v = svc.get_version(body.dataset_id, body.version_id)
    qid = new_id("q")
    with session_scope() as s:
        s.add(QueryRecord(id=qid, dataset_version_id=v.id, sql=body.query, name=body.name, saved=1, status="saved"))
    return ok(request, {"id": qid})
