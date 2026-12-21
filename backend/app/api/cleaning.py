"""M03 — Cleaning Studio: preview → confirm → new immutable version."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..core.errors import AppError
from ..core.responses import new_id, ok
from ..data_engine import cleaning
from ..data_engine.utils import to_jsonable
from ..storage import datasets as svc
from ..storage.db import CleaningOperation, session_scope

router = APIRouter(prefix="/cleaning", tags=["cleaning"])


class CleaningRequest(BaseModel):
    dataset_id: str
    version_id: str | None = None
    method: str
    params: dict[str, Any] = Field(default_factory=dict)
    confirm: bool = False
    label: str | None = None


@router.get("/operations")
def operations(request: Request) -> dict[str, Any]:
    return ok(request, cleaning.list_operations())


@router.get("/suggest-mapping")
def suggest_mapping(request: Request, dataset_id: str, column: str, version_id: str | None = None) -> dict[str, Any]:
    _, df = svc.load_df(dataset_id, version_id)
    if column not in df.columns:
        raise AppError("COLUMN_NOT_FOUND", f"Column '{column}' not found")
    return ok(request, {"column": column, "mapping": cleaning.suggest_category_mapping(df[column])})


@router.post("/preview")
def preview(request: Request, body: CleaningRequest) -> dict[str, Any]:
    v, df = svc.load_df(body.dataset_id, body.version_id)
    _, summary = cleaning.run_operation(df, body.method, body.params)
    summary["input_version_id"] = v.id
    return ok(request, to_jsonable(summary))


@router.post("/apply")
def apply(request: Request, body: CleaningRequest) -> dict[str, Any]:
    return ok(request, apply_operation(body.dataset_id, body.version_id, body.method, body.params, body.confirm, body.label))


def apply_operation(dataset_id: str, version_id: str | None, method: str, params: dict[str, Any], confirm: bool,
                    label: str | None = None) -> dict[str, Any]:
    """Run a cleaning operation and save the result as a new immutable version (also used by the Risk Center)."""
    v, df = svc.load_df(dataset_id, version_id)
    new_df, summary = cleaning.run_operation(df, method, params)
    if summary["high_impact"] and not confirm:
        raise AppError(
            "CONFIRMATION_REQUIRED",
            "This is a high-impact change (removes rows/columns or affects >10% of rows). Re-submit with confirm=true.",
            status_code=409,
            details={"affected_rows": summary["affected_rows"], "before_after": summary["before_after"]},
        )
    new_v = svc.add_version(dataset_id, v, new_df, label or f"{method}")
    op_id = new_id("op")
    with session_scope() as s:
        s.add(CleaningOperation(
            id=op_id, dataset_id=dataset_id, input_version_id=v.id, output_version_id=new_v.id,
            method=method, params=to_jsonable(params), affected_rows=summary["affected_rows"],
            summary=to_jsonable({k: summary[k] for k in ("before_after", "column_changes", "details", "affected_rate")}),
        ))
    return {"operation_id": op_id, "version": svc.version_dict(new_v), "summary": to_jsonable(summary)}


@router.get("/history")
def history(request: Request, dataset_id: str) -> dict[str, Any]:
    svc.get_dataset(dataset_id)
    with session_scope() as s:
        ops = s.scalars(select(CleaningOperation).where(CleaningOperation.dataset_id == dataset_id).order_by(CleaningOperation.created_at)).all()
        return ok(request, [{
            "id": o.id, "method": o.method, "params": o.params, "affected_rows": o.affected_rows,
            "input_version_id": o.input_version_id, "output_version_id": o.output_version_id,
            "summary": o.summary, "created_at": o.created_at.isoformat(),
        } for o in ops])
