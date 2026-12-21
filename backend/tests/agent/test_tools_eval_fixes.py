"""Tool fixes from agent evaluation round 1 (docs/practical_test/agent-eval.md, issues #2–#4, #10–#12)."""
from __future__ import annotations

import io

import numpy as np
import pandas as pd
import pytest

from app.agents.tools.registry import REGISTRY, ToolContext, normalize_cleaning_params


@pytest.fixture(scope="module")
def rent_ds(client) -> tuple[str, str]:  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(0)
    n = 300
    area = rng.uniform(5, 40, n).round(1)
    rent = (area * 1200 + rng.normal(0, 2500, n)).round(-1)
    df = pd.DataFrame({"listing_id": [f"R{i}" for i in range(n)], "area": area, "rooms": rng.integers(1, 4, n),
                       "building_age": np.where(rng.random(n) < 0.1, np.nan, rng.integers(0, 50, n)),
                       "monthly_rent": rent, "rent_per_ping": (rent / area).round(1)})
    buf = io.BytesIO(df.to_csv(index=False).encode())
    d = client.post("/api/v1/datasets", files={"file": ("rent_eval.csv", buf, "text/csv")}).json()["data"]
    return d["dataset"]["id"], d["version"]["id"]


def ctx(ds: tuple[str, str]) -> ToolContext:
    return ToolContext(dataset_id=ds[0], version_id=ds[1], run_id="test")


def run(name: str, c: ToolContext, args: dict):  # type: ignore[no-untyped-def]
    spec = REGISTRY[name]
    return spec.fn(c, spec.parse(args))


def test_cleaning_params_repaired() -> None:  # Q10: {"column": ..., "value": "median"}
    assert normalize_cleaning_params("fill_missing", {"column": "building_age", "value": "median"}) == \
        {"columns": ["building_age"], "strategy": "median"}
    assert normalize_cleaning_params("convert_type", {"columns": ["a"], "target": "numeric"}) == {"column": "a", "target": "numeric"}
    assert normalize_cleaning_params("drop_duplicates", {"subset": "listing_id"}) == {"subset": ["listing_id"]}


def test_preview_cleaning_with_q10_args(rent_ds) -> None:  # type: ignore[no-untyped-def]
    res = run("preview_cleaning", ctx(rent_ds), {"method": "fill_missing", "params": {"column": "building_age", "value": "median"}})
    assert res.summary["affected_rows"] > 0


def test_training_excludes_leaky_default_feature_and_reports(rent_ds) -> None:  # type: ignore[no-untyped-def]
    args = {"task_type": "regression", "model_id": "ridge", "target": "monthly_rent", "split_strategy": "kfold", "n_splits": 3}
    approval = REGISTRY["train_model"].approval_summary(ctx(rent_ds), REGISTRY["train_model"].parse(args))
    assert "rent_per_ping" in approval["excluded_features"] and "rent_per_ping" not in approval["features"]
    res = run("train_model", ctx(rent_ds), args)
    assert res.summary["status"] == "completed"
    assert [x["column"] for x in res.summary["excluded_features"]] == ["rent_per_ping"]


def test_failed_experiment_has_reason_and_cannot_be_cloned(rent_ds) -> None:  # type: ignore[no-untyped-def]
    from app.core.errors import AppError

    bad = run("train_model", ctx(rent_ds), {"task_type": "regression", "model_id": "ridge", "target": "monthly_rent",
                                            "features": ["area", "rent_per_ping"], "split_strategy": "kfold", "n_splits": 3})
    assert bad.summary["status"] == "failed" and "rent_per_ping" in bad.summary["failure_reason"]
    with pytest.raises(AppError) as e:
        run("clone_experiment", ctx(rent_ds), {"experiment_id": bad.summary["experiment_id"], "model_id": "linear_regression"})
    assert e.value.code == "SOURCE_EXPERIMENT_FAILED" and "rent_per_ping" in e.value.message


def test_list_experiments_finds_best(rent_ds) -> None:  # type: ignore[no-untyped-def]
    res = run("list_experiments", ctx(rent_ds), {})
    s = res.summary
    assert s["count"] >= 2 and {r["status"] for r in s["experiments"]} >= {"completed", "failed"}
    best = next(r for r in s["experiments"] if r["experiment_id"] == s["best_completed_experiment_id"])
    assert best["status"] == "completed" and best["primary_metric"] == "rmse"


def test_sql_says_when_result_is_complete(rent_ds) -> None:  # type: ignore[no-untyped-def]  # Q2: LIMIT 50 ≠ truncated
    res = run("execute_sql", ctx(rent_ds), {"query": "SELECT rooms, AVG(monthly_rent) AS r FROM data GROUP BY rooms LIMIT 50"})
    assert res.summary["truncated"] is False and "沒有被截斷" in res.summary["completeness"]
