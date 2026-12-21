"""M08 — Feature Engineering: catalog, preview, auto-suggest and the Feature Registry."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..core.responses import ok
from ..data_engine.utils import to_jsonable
from ..feature_engineering import registry as reg
from ..feature_engineering import suggest as sug
from ..feature_engineering import transforms as T
from ..storage import datasets as svc

router = APIRouter(prefix="/features", tags=["features"])

Task = Literal["classification", "regression", "clustering", "anomaly_detection"]


class PreviewBody(BaseModel):
    dataset_id: str
    version_id: str | None = None
    specs: list[dict[str, Any]]
    target: str | None = None
    task_type: Task | None = None


class CreateBody(PreviewBody):
    name: str
    description: str | None = None
    materialize: bool = False
    confirm: bool = False
    acknowledge_leakage: bool = False


class SuggestBody(BaseModel):
    dataset_id: str
    version_id: str | None = None
    target: str | None = None
    task_type: Task | None = None
    max_n: int = Field(8, ge=1, le=20)


@router.get("/catalog")
def catalog(request: Request) -> dict[str, Any]:
    return ok(request, T.catalog())


@router.post("/preview")
def preview(request: Request, body: PreviewBody) -> dict[str, Any]:
    return ok(request, reg.preview_specs(body.dataset_id, body.version_id, body.specs, body.target, body.task_type))


@router.post("/suggest")
def suggest(request: Request, body: SuggestBody) -> dict[str, Any]:
    v, df = svc.load_df(body.dataset_id, body.version_id)
    target = body.target if body.target in df.columns else None
    props = sug.suggest(df, target, v.semantic_overrides or {}, body.task_type, body.max_n)
    return ok(request, to_jsonable({"input_version_id": v.id, "target": target, "proposals": props}))


@router.post("/sets")
def create_set(request: Request, body: CreateBody) -> dict[str, Any]:
    return ok(request, reg.create_feature_set(
        body.dataset_id, body.version_id, body.name, body.specs, target=body.target, task=body.task_type,
        description=body.description, materialize=body.materialize, confirm=body.confirm,
        acknowledge_leakage=body.acknowledge_leakage))


@router.get("/sets")
def list_sets(request: Request, dataset_id: str) -> dict[str, Any]:
    return ok(request, reg.list_feature_sets(dataset_id))


@router.get("/sets/{fs_id}")
def get_set(request: Request, fs_id: str) -> dict[str, Any]:
    return ok(request, reg.fs_dict(reg.get_feature_set(fs_id)))


@router.delete("/sets/{fs_id}")
def delete_set(request: Request, fs_id: str) -> dict[str, Any]:
    reg.delete_feature_set(fs_id)
    return ok(request, {"deleted": fs_id})
