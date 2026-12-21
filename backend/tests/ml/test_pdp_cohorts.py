"""Phase 4 (spec §42.1, §42.3): PDP / ICE and cohort comparison on top of a SHAP explanation."""
from __future__ import annotations

import io

import numpy as np
import pandas as pd
import pytest

from .test_automl_explain import API, _ok, _wait

pytest.importorskip("shap")


def _explained(client, df: pd.DataFrame, task: str, target: str, features: list[str], model: str) -> str:  # type: ignore[no-untyped-def]
    ds = _ok(client.post(f"{API}/datasets", files={"file": ("x.csv", io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}))["dataset"]["id"]
    exp = _ok(client.post(f"{API}/experiments", json={"dataset_id": ds, "task_type": task, "target": target, "features": features, "model_id": model,
                                                       "seed": 1}))
    client.post(f"{API}/experiments/{exp['id']}/run")
    assert _wait(client, f"/experiments/{exp['id']}")["status"] == "completed"
    x = _ok(client.post(f"{API}/experiments/{exp['id']}/explanations", json={"sample_size": 120, "background_size": 30}))
    assert _wait(client, f"/explanations/{x['id']}")["status"] == "completed"
    return x["id"]


@pytest.fixture(scope="module")
def reg(client) -> str:  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(11)
    n = 300
    area = rng.uniform(8, 40, n)
    district = rng.choice(["大安區", "信義區", "萬華區"], n, p=[0.4, 0.35, 0.25])
    bonus = pd.Series(district).map({"大安區": 6000, "信義區": 4000, "萬華區": 0}).to_numpy()
    rent = area * 800 + bonus + rng.normal(0, 1500, n)
    df = pd.DataFrame({"area": area.round(1), "district": district, "floor": rng.integers(1, 15, n), "gender": rng.choice(["男", "女"], n),
                       "monthly_rent": rent.round()})
    return _explained(client, df, "regression", "monthly_rent", ["area", "district", "floor"], "random_forest_reg")


def test_options_list_inputs_and_flag_sensitive(client, reg) -> None:  # type: ignore[no-untyped-def]
    o = _ok(client.get(f"{API}/explanations/{reg}/options"))
    assert {c["column"] for c in o["pdp_columns"]} == {"area", "district", "floor"}
    by = {c["column"]: c for c in o["cohort_columns"]}
    assert by["gender"]["sensitive"] and not by["district"]["sensitive"]


def test_pdp_numeric_follows_the_signal(client, reg) -> None:  # type: ignore[no-untyped-def]
    p = _ok(client.post(f"{API}/explanations/{reg}/pdp", json={"feature": "area", "grid_points": 10, "ice_lines": 15}))
    assert p["kind"] == "numeric" and len(p["grid"]) == len(p["pdp"]) >= 5
    assert p["pdp"][-1] - p["pdp"][0] > 10_000  # +800 per ping across ~25 ping
    ice = [t for t in p["chart"]["data"] if t.get("legendgroup") == "ice"]
    assert len(ice) == 15 and p["rows_used"] == 120
    c = _ok(client.post(f"{API}/explanations/{reg}/pdp", json={"feature": "area", "centered": True}))
    assert c["pdp"][0] == pytest.approx(0, abs=1e-6)


def test_pdp_categorical_and_bad_feature(client, reg) -> None:  # type: ignore[no-untyped-def]
    p = _ok(client.post(f"{API}/explanations/{reg}/pdp", json={"feature": "district"}))
    assert p["kind"] == "categorical"
    by = dict(zip(p["grid"], p["pdp"], strict=True))
    assert by["大安區"] > by["萬華區"] + 2000
    r = client.post(f"{API}/explanations/{reg}/pdp", json={"feature": "monthly_rent"}).json()
    assert r["error"]["code"] == "UNKNOWN_FEATURE"


def test_cohorts_by_category_and_numeric_bins(client, reg) -> None:  # type: ignore[no-untyped-def]
    c = _ok(client.post(f"{API}/explanations/{reg}/cohorts", json={"column": "district"}))
    assert c["metric"] == "mae" and sum(r["n"] for r in c["cohorts"]) == c["rows_used"] == 120
    assert {r["cohort"] for r in c["cohorts"]} == {"大安區", "信義區", "萬華區"}
    assert all(r["mae"] is not None and r["mae"] >= 0 for r in c["cohorts"])
    assert {ch["id"] for ch in c["charts"]} == {"cohort_metric", "cohort_importance"}
    assert c["findings"]
    b = _ok(client.post(f"{API}/explanations/{reg}/cohorts", json={"column": "area", "bins": 3}))
    assert b["kind"] == "numeric" and len(b["cohorts"]) == 3
    lows = [float(r["cohort"].split(" – ")[0]) for r in b["cohorts"]]
    assert lows == sorted(lows)


def test_sensitive_cohort_needs_opt_in(client, reg) -> None:  # type: ignore[no-untyped-def]
    r = client.post(f"{API}/explanations/{reg}/cohorts", json={"column": "gender"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SENSITIVE_COLUMN"
    ok = _ok(client.post(f"{API}/explanations/{reg}/cohorts", json={"column": "gender", "acknowledge_sensitive": True}))
    assert ok["sensitive"] and ok["ethics_note"]


def test_classification_cohorts_report_accuracy_and_calibration(client) -> None:  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(5)
    n = 300
    x = rng.normal(size=n)
    seg = rng.choice(["A", "B"], n)
    y = np.where(x + (seg == "A") * 0.8 + rng.normal(0, 0.7, n) > 0.4, "yes", "no")
    xid = _explained(client, pd.DataFrame({"x": x.round(3), "seg": seg, "y": y}), "classification", "y", ["x", "seg"], "logistic_regression")
    c = _ok(client.post(f"{API}/explanations/{xid}/cohorts", json={"column": "seg"}))
    assert c["metric"] == "accuracy"
    for r in c["cohorts"]:
        assert 0 <= r["accuracy"] <= 1 and abs(r["calibration_gap"]) < 1
    p = _ok(client.post(f"{API}/explanations/{xid}/pdp", json={"feature": "x"}))
    assert p["output"].startswith("P(") and all(0 <= v <= 1 for v in p["pdp"])
