"""ML coach tools (AGENT_SPEC §8.6, §9): read an experiment, diagnose it, propose an AutoML plan."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from ...core.errors import AppError
from ...ml.diagnostics import diagnose
from ...storage import files
from .registry import ToolContext, ToolResult, tool


def _exp(eid: str) -> dict[str, Any]:
    from ...api.ml import _load_exp, exp_dict

    return exp_dict(_load_exp(eid))


class ExpArgs(BaseModel):
    experiment_id: str = Field(..., description="Experiment id")


def experiment_brief(e: dict[str, Any]) -> dict[str, Any]:
    m = e.get("metrics") or {}
    cfg = e.get("config") or {}
    imp = sorted([x for x in (m.get("feature_importance") or []) if x.get("importance") is not None],
                 key=lambda x: -(x["importance"] or 0))[:8]
    return {"experiment_id": e["id"], "name": e["name"], "status": e["status"], "task_type": e["task_type"], "model_id": e["model_id"],
            "target": cfg.get("target"), "features": cfg.get("features"), "params": cfg.get("params"), "primary_metric": cfg.get("primary_metric"),
            "split": cfg.get("split"), "validation": m.get("validation"), "validation_std": m.get("validation_std"), "train": m.get("train"),
            "baseline": m.get("baseline"), "top_importance": imp, "warnings": e.get("warnings"), "dataset_version_id": e["dataset_version_id"]}


@tool("get_experiment", "One experiment: config, train / validation / baseline metrics, CV spread, top feature importance, warnings.",
      ExpArgs, "none", timeout_s=10, agents=("ml",))
def get_experiment(_ctx: ToolContext, a: ExpArgs) -> ToolResult:
    return ToolResult(summary=experiment_brief(_exp(a.experiment_id)))


@tool("diagnose_experiment", "Deterministic diagnosis of an experiment (target sentinels, leakage, baseline, over/underfitting, "
      "imbalance, skew, cardinality, CV stability, tuning) with numeric evidence and actions.", ExpArgs, "none", timeout_s=60, agents=("ml",))
def diagnose_experiment(_ctx: ToolContext, a: ExpArgs) -> ToolResult:
    e = _exp(a.experiment_id)
    if e["status"] != "completed":
        raise AppError("EXPERIMENT_NOT_COMPLETED", f"實驗狀態是 {e['status']}，沒有可以診斷的指標")
    try:
        df = files.read_version(e["dataset_version_id"])
    except Exception:  # noqa: BLE001 — version files missing: skip data-based rules
        df = None
    findings = diagnose(e, df)
    return ToolResult(summary={"experiment_id": e["id"], "name": e["name"], "findings": findings},
                      artifacts=[{"type": "diagnosis", "experiment_id": e["id"], "findings": findings}])


class AutoMLArgs(BaseModel):
    experiment_id: str
    budget: Literal["quick", "standard", "thorough"] = "quick"


@tool("propose_automl_plan", "Build (not run) an AutoML search plan based on an experiment; the user reviews and runs it on the ML page.",
      AutoMLArgs, "none", timeout_s=30, agents=("ml", "analyst"))
def propose_automl_plan(_ctx: ToolContext, a: AutoMLArgs) -> ToolResult:
    from ...ml import automl

    e = _exp(a.experiment_id)
    cfg = e.get("config") or {}
    p = automl.plan(e["dataset_id"], e["dataset_version_id"], e["task_type"], cfg.get("target"), cfg.get("features"), None,
                    cfg.get("primary_metric"), cfg.get("split"), a.budget, "tpe" if automl.optuna_available() else "random", cfg.get("seed", 42),
                    f"AutoML（依 {e['name']}）")
    keep = {k: p.get(k) for k in ("name", "task_type", "target", "metric", "budget", "sampler", "models") if k in p}
    return ToolResult(summary={"plan": keep, "note": "計畫還沒有執行；到「機器學習 → AutoML」檢查後按「核准並執行」。"},
                      artifacts=[{"type": "automl_plan", "plan": p, "experiment_id": e["id"]}])
