"""Phase 3/4 API — AutoML studies (spec §37) and SHAP explanations (spec §45)."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..core.responses import ok
from ..ml import automl, explain, xai_extra

router = APIRouter(tags=["automl", "explainability"])


class PlanBody(BaseModel):
    dataset_id: str
    version_id: str | None = None
    task_type: Literal["classification", "regression"]
    target: str
    features: list[str] | None = None
    models: list[str] | None = None
    metric: str | None = None
    split: dict[str, Any] | None = None
    budget: str | dict[str, Any] = "quick"
    sampler: Literal["random", "tpe", "grid"] = "tpe"
    seed: int = 42
    name: str | None = Field(None, max_length=200)


@router.get("/automl/capabilities")
def capabilities(request: Request) -> dict[str, Any]:
    return ok(request, {"optuna": automl.optuna_available(), "shap": explain.shap_available(), "budgets": automl.BUDGET_PRESETS,
                        "samplers": list(automl.SAMPLERS), "max_trials": automl.MAX_TRIALS})


@router.post("/automl/studies/plan")
def plan(request: Request, body: PlanBody) -> dict[str, Any]:
    return ok(request, automl.plan(body.dataset_id, body.version_id, body.task_type, body.target, body.features, body.models,
                                   body.metric, body.split, body.budget, body.sampler, body.seed, body.name))


@router.post("/automl/studies")
def create(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    """Body = the reviewed plan (from /plan). It is re-validated before it is stored."""
    return ok(request, automl.create_study(body))


@router.get("/automl/studies")
def list_studies(request: Request, dataset_id: str | None = None) -> dict[str, Any]:
    return ok(request, automl.list_studies(dataset_id))


@router.get("/automl/studies/{sid}")
def get_study(request: Request, sid: str) -> dict[str, Any]:
    return ok(request, automl.get_study(sid))


@router.get("/automl/studies/{sid}/trials")
def trials(request: Request, sid: str) -> dict[str, Any]:
    return ok(request, automl.get_study(sid)["trials"])


@router.post("/automl/studies/{sid}/run")
def run(request: Request, sid: str) -> dict[str, Any]:
    return ok(request, automl.run_study(sid))


@router.post("/automl/studies/{sid}/cancel")
def cancel(request: Request, sid: str) -> dict[str, Any]:
    return ok(request, automl.cancel_study(sid))


class PromoteBody(BaseModel):
    trial_id: str | None = None


@router.post("/automl/studies/{sid}/promote")
def promote(request: Request, sid: str, body: PromoteBody) -> dict[str, Any]:
    return ok(request, automl.promote(sid, body.trial_id))


class FinalBody(BaseModel):
    approve: bool = False


@router.post("/automl/studies/{sid}/final-test")
def final_test(request: Request, sid: str, body: FinalBody) -> dict[str, Any]:
    """One-time final test of the promoted experiment; closes the study (spec §34.3)."""
    from .ml import FinalTestBody
    from .ml import final_test as exp_final_test

    exp_id = automl.close_after_final_test(sid)["experiment_id"]
    res = exp_final_test(request, exp_id, FinalTestBody(approve=body.approve))
    return ok(request, {"study": automl.mark_closed(sid, res["data"]["test_metrics"]), **res["data"]})


# ---------------------------------------------------------------- explanations
class ExplainBody(BaseModel):
    sample_size: int = Field(300, ge=20, le=explain.MAX_SAMPLE)
    background_size: int = Field(100, ge=10, le=explain.MAX_BACKGROUND)
    target_class: str | None = None


@router.post("/experiments/{exp_id}/explanations")
def create_explanation(request: Request, exp_id: str, body: ExplainBody) -> dict[str, Any]:
    return ok(request, explain.start(exp_id, body.sample_size, body.background_size, body.target_class))


@router.get("/experiments/{exp_id}/explanations")
def list_explanations(request: Request, exp_id: str) -> dict[str, Any]:
    return ok(request, explain.list_for(exp_id))


@router.get("/experiments/{exp_id}/explainable-rows")
def explainable_rows(request: Request, exp_id: str) -> dict[str, Any]:
    return ok(request, {"rows": explain.dev_rows(exp_id), "note": "Only development rows; the reserved test rows are never explained."})


@router.get("/explanations/{xid}")
def get_explanation(request: Request, xid: str) -> dict[str, Any]:
    return ok(request, explain.get(xid))


@router.get("/explanations/{xid}/global")
def global_explanation(request: Request, xid: str, top: int = 15) -> dict[str, Any]:
    return ok(request, explain.global_view(xid, max(3, min(top, 40))))


class LocalBody(BaseModel):
    row_index: int = Field(..., ge=0)


@router.post("/explanations/{xid}/local")
def local_explanation(request: Request, xid: str, body: LocalBody) -> dict[str, Any]:
    return ok(request, explain.local_view(xid, body.row_index))


# ---------------------------------------------------------------- Phase 4: PDP / ICE and cohorts (spec §42)
@router.get("/explanations/{xid}/options")
def explanation_options(request: Request, xid: str) -> dict[str, Any]:
    return ok(request, xai_extra.options(xid))


class PdpBody(BaseModel):
    feature: str
    grid_points: int = Field(20, ge=3, le=xai_extra.MAX_GRID)
    ice_lines: int = Field(30, ge=0, le=xai_extra.MAX_ICE)
    centered: bool = False


@router.post("/explanations/{xid}/pdp")
def explanation_pdp(request: Request, xid: str, body: PdpBody) -> dict[str, Any]:
    return ok(request, xai_extra.pdp(xid, body.feature, body.grid_points, body.ice_lines, body.centered))


class CohortBody(BaseModel):
    column: str
    bins: int = Field(4, ge=2, le=8)
    acknowledge_sensitive: bool = False


@router.post("/explanations/{xid}/cohorts")
def explanation_cohorts(request: Request, xid: str, body: CohortBody) -> dict[str, Any]:
    return ok(request, xai_extra.cohorts(xid, body.column, body.bins, body.acknowledge_sensitive))
