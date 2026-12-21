"""M04/M05 — Auto EDA & statistics runs (each run is a persisted, versioned artifact)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..core.config import get_settings
from ..core.errors import AppError
from ..core.responses import new_id, ok
from ..data_engine import statistics
from ..data_engine.eda import run_eda
from ..data_engine.utils import to_jsonable
from ..storage import datasets as svc
from ..storage import scope
from ..storage.charts import get_charts, save_charts
from ..storage.db import AnalysisRun, session_scope

router = APIRouter(tags=["analysis"])


class EDARequest(BaseModel):
    dataset_id: str
    version_id: str | None = None
    columns: list[str] | None = None
    target: str | None = None
    max_charts: int | None = Field(None, ge=1, le=40)
    sample_size: int | None = Field(None, ge=100)


@router.post("/eda/runs")
def eda_run(request: Request, body: EDARequest) -> dict[str, Any]:
    st = get_settings()
    v, df = svc.load_df(body.dataset_id, body.version_id)
    result = run_eda(
        df, v.semantic_overrides, body.columns, body.target,
        sample_size=body.sample_size or st.eda_sample_size, max_charts=body.max_charts or st.eda_max_charts,
    )
    run_id = new_id("an")
    charts = save_charts("eda", run_id, v.id, result.pop("charts"))
    with session_scope() as s:
        s.add(AnalysisRun(id=run_id, dataset_version_id=v.id, type="eda", params=body.model_dump(),
                          result=to_jsonable(result), artifact_ids=[c["id"] for c in charts]))
    return ok(request, to_jsonable({"id": run_id, "dataset_version_id": v.id, **result, "charts": charts}))


@router.get("/statistics/tests")
def stat_tests(request: Request) -> dict[str, Any]:
    return ok(request, statistics.list_tests())


class StatRequest(BaseModel):
    dataset_id: str
    version_id: str | None = None
    test: str
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("/statistics/runs")
def stat_run(request: Request, body: StatRequest) -> dict[str, Any]:
    v, df = svc.load_df(body.dataset_id, body.version_id)
    result = to_jsonable(statistics.run_test(df, body.test, body.params))
    run_id = new_id("an")
    charts = save_charts("statistics", run_id, v.id, result.pop("charts", None) or [])
    with session_scope() as s:
        s.add(AnalysisRun(id=run_id, dataset_version_id=v.id, type=f"stat:{body.test}", params=body.model_dump(), result=result,
                          artifact_ids=[c["id"] for c in charts]))
    return ok(request, {"id": run_id, "dataset_version_id": v.id, **result, "charts": charts})


class RecommendRequest(BaseModel):
    question: str = Field(..., description="difference | proportion | association | prediction | time_to_event")
    outcome: str = Field(..., description="numeric | binary | categorical")
    predictor: str | None = Field(None, description="numeric | categorical")
    groups: int | None = Field(None, ge=1, le=100)
    paired: bool = False
    controls: bool = False
    small_sample: bool = False


@router.post("/statistics/recommend")
def stat_recommend(request: Request, body: RecommendRequest) -> dict[str, Any]:
    from ..data_engine.stats_extra import recommend

    return ok(request, recommend(**body.model_dump()))


class AdjustRequest(BaseModel):
    method: str = "holm"
    run_ids: list[str] = Field(default_factory=list, max_length=200)
    p_values: list[float] = Field(default_factory=list, max_length=500)


@router.post("/statistics/adjust")
def stat_adjust(request: Request, body: AdjustRequest) -> dict[str, Any]:
    """Multiple-testing correction (spec §27.1): original and adjusted p-values side by side."""
    from ..data_engine.stats_extra import ADJUST_METHODS, adjust_pvalues

    rows: list[dict[str, Any]] = []
    if body.run_ids:
        with session_scope() as s:
            for rid in body.run_ids:
                r = scope.get_scoped(s, AnalysisRun, rid, "AnalysisRun")
                res = r.result or {}
                rows.append({"run_id": r.id, "label": res.get("method") or r.type, "variables": res.get("variables"), "p_value": res.get("p_value")})
    rows += [{"run_id": None, "label": f"p{i + 1}", "variables": None, "p_value": pv} for i, pv in enumerate(body.p_values)]
    if not rows:
        raise AppError("PARAM_REQUIRED", "Give run_ids or p_values")
    adj = adjust_pvalues([r["p_value"] if isinstance(r["p_value"], (int, float)) else float("nan") for r in rows], body.method)
    for r, a in zip(rows, adj, strict=True):
        r["p_adjusted"] = a
        r["significant_raw"] = isinstance(r["p_value"], (int, float)) and r["p_value"] < 0.05
        r["significant_adjusted"] = a is not None and a < 0.05
    return ok(request, {"method": body.method, "method_label": ADJUST_METHODS.get(body.method, body.method), "rows": rows,
                        "note": "Holm controls the family-wise error rate (FWER); Benjamini-Hochberg controls the false discovery rate (FDR) and is less conservative."})


@router.get("/charts/{chart_id}")
def chart(request: Request, chart_id: str) -> dict[str, Any]:
    from ..storage.charts import get_chart

    return ok(request, get_chart(chart_id))


@router.get("/analysis-runs")
def list_runs(request: Request, dataset_id: str | None = None, limit: int = 50) -> dict[str, Any]:
    with session_scope() as s:
        q = select(AnalysisRun).where(AnalysisRun.dataset_version_id.in_(scope.version_ids())).order_by(AnalysisRun.created_at.desc()).limit(min(limit, 200))
        if dataset_id:
            vids = [x["id"] for x in svc.list_versions(dataset_id)]
            q = q.where(AnalysisRun.dataset_version_id.in_(vids))
        rows = s.scalars(q).all()
        return ok(request, [{"id": r.id, "type": r.type, "dataset_version_id": r.dataset_version_id,
                             "created_at": r.created_at.isoformat(), "artifact_ids": r.artifact_ids} for r in rows])


@router.get("/analysis-runs/{run_id}")
def get_run(request: Request, run_id: str) -> dict[str, Any]:
    with session_scope() as s:
        r = scope.get_scoped(s, AnalysisRun, run_id)
        data = {"id": r.id, "type": r.type, "dataset_version_id": r.dataset_version_id, "params": r.params,
                "created_at": r.created_at.isoformat(), **r.result}
        ids = list(r.artifact_ids or [])
    data["charts"] = get_charts(ids)
    return ok(request, data)
