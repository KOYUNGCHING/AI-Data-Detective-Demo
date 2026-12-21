"""Phase 5 API — dashboards (spec §52)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..core.responses import ok
from ..investigation import dashboards as dsh

router = APIRouter(tags=["dashboards"])


class DashCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    case_id: str | None = None
    description: str = Field("", max_length=2000)


class Rev(BaseModel):
    revision: int


class DashPatch(Rev):
    title: str | None = Field(None, max_length=200)
    description: str | None = Field(None, max_length=2000)
    filters: list[dict[str, Any]] | None = None
    visibility: str | None = None
    case_id: str | None = None


class LayoutBody(Rev):
    layout: list[dict[str, Any]]


class WidgetBody(Rev):
    type: str
    title: str = Field("", max_length=300)
    source_id: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    w: int | None = None
    h: int | None = None


class WidgetPatch(Rev):
    title: str | None = Field(None, max_length=300)
    config: dict[str, Any] | None = None


@router.post("/dashboards")
def create(request: Request, body: DashCreate) -> dict[str, Any]:
    return ok(request, dsh.create(body.title, body.case_id, body.description))


@router.get("/dashboards")
def list_all(request: Request, case_id: str | None = None) -> dict[str, Any]:
    return ok(request, dsh.list_all(case_id))


@router.get("/dashboards/chart-sources")
def chart_sources(request: Request, dataset_id: str | None = None) -> dict[str, Any]:
    return ok(request, dsh.chart_sources(dataset_id))


@router.get("/dashboards/{did}")
def get(request: Request, did: str) -> dict[str, Any]:
    return ok(request, dsh.get(did))


@router.patch("/dashboards/{did}")
def update(request: Request, did: str, body: DashPatch) -> dict[str, Any]:
    patch = {k: v for k, v in body.model_dump(exclude={"revision"}).items() if v is not None}
    return ok(request, dsh.update(did, body.revision, patch))


@router.put("/dashboards/{did}/layout")
def layout(request: Request, did: str, body: LayoutBody) -> dict[str, Any]:
    return ok(request, dsh.save_layout(did, body.revision, body.layout))


@router.post("/dashboards/{did}/widgets")
def add_widget(request: Request, did: str, body: WidgetBody) -> dict[str, Any]:
    return ok(request, dsh.add_widget(did, body.revision, body.type, body.title, None, body.source_id, body.config, body.w, body.h))


@router.patch("/dashboard-widgets/{wid}")
def update_widget(request: Request, wid: str, body: WidgetPatch) -> dict[str, Any]:
    return ok(request, dsh.update_widget(wid, body.revision, body.model_dump(exclude={"revision"}, exclude_none=True)))


@router.delete("/dashboard-widgets/{wid}")
def delete_widget(request: Request, wid: str, revision: int) -> dict[str, Any]:
    return ok(request, dsh.delete_widget(wid, revision))


@router.delete("/dashboards/{did}")
def delete(request: Request, did: str) -> dict[str, Any]:
    return ok(request, dsh.delete(did))


@router.get("/dashboards/{did}/filter-columns")
def filter_columns(request: Request, did: str) -> dict[str, Any]:
    return ok(request, dsh.filter_columns(did))


class PublishBody(BaseModel):
    note: str = Field("", max_length=1000)


@router.post("/dashboards/{did}/publish")
def publish(request: Request, did: str, body: PublishBody) -> dict[str, Any]:
    return ok(request, dsh.publish(did, body.note))


@router.get("/dashboards/{did}/revisions")
def revisions(request: Request, did: str) -> dict[str, Any]:
    return ok(request, dsh.revisions(did))


@router.post("/dashboards/{did}/export")
def export(request: Request, did: str) -> dict[str, Any]:
    return ok(request, dsh.export_html(did))


@router.get("/dashboards/{did}/html")
def html(did: str, revision: int, download: bool = False) -> Response:
    headers = {"Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{did}-r{revision}.html"'
    return Response(content=dsh.exported_html(did, revision), media_type="text/html; charset=utf-8", headers=headers)
