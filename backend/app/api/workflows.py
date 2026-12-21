"""Phase 5 API — reusable workflows (spec §52)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..core.responses import ok
from ..investigation import workflows as wf

router = APIRouter(tags=["workflows"])


class RecordBody(BaseModel):
    dataset_id: str
    version_id: str | None = None
    name: str = Field(..., min_length=1, max_length=200)
    description: str = Field("", max_length=2000)
    include: list[str] | None = None


class TargetBody(BaseModel):
    dataset_id: str
    version_id: str | None = None
    mapping: dict[str, str] = Field(default_factory=dict)
    confirm: bool = False
    skip_experiments: bool = False


class ConfirmBody(BaseModel):
    confirm: bool = False


@router.post("/workflows")
def record(request: Request, body: RecordBody) -> dict[str, Any]:
    return ok(request, wf.record(body.dataset_id, body.version_id, body.name, body.include, body.description))


@router.get("/workflows")
def list_all(request: Request) -> dict[str, Any]:
    return ok(request, wf.list_all())


@router.get("/workflows/{wid}")
def get(request: Request, wid: str) -> dict[str, Any]:
    return ok(request, wf.get(wid))


@router.delete("/workflows/{wid}")
def delete(request: Request, wid: str) -> dict[str, Any]:
    return ok(request, wf.delete(wid))


@router.post("/workflows/{wid}/validate")
def validate(request: Request, wid: str, body: TargetBody) -> dict[str, Any]:
    return ok(request, wf.validate(wid, body.dataset_id, body.version_id, body.mapping))


@router.post("/workflows/{wid}/runs")
def run(request: Request, wid: str, body: TargetBody) -> dict[str, Any]:
    return ok(request, wf.start_run(wid, body.dataset_id, body.version_id, body.mapping, body.confirm, body.skip_experiments))


@router.get("/workflow-runs/{rid}")
def get_run(request: Request, rid: str) -> dict[str, Any]:
    return ok(request, wf.get_run(rid))


@router.post("/workflow-runs/{rid}/stop")
def stop_run(request: Request, rid: str) -> dict[str, Any]:
    return ok(request, wf.stop_run(rid))


@router.post("/workflow-runs/{rid}/retry")
def retry_run(request: Request, rid: str, body: ConfirmBody) -> dict[str, Any]:
    return ok(request, wf.retry_failed_step(rid, body.confirm))
