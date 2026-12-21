"""Feature Engineering (M08): transforms, fit/transform separation, leakage checks, registry, ML integration, agent."""
from __future__ import annotations

import io
import time
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.feature_engineering import suggest as S
from app.feature_engineering import transforms as T
from app.feature_engineering import validation as V
from app.feature_engineering.pipeline import FeaturePrep


# ------------------------------------------------------------------ unit: transforms
def _df() -> pd.DataFrame:
    return pd.DataFrame({
        "cust": ["a", "a", "b", "b", "c", "c"],
        "store": ["S1", "S1", "S2", "S2", "S2", "S3"],
        "total": [100.0, 0.0, 50.0, 30.0, 10.0, -5.0],
        "months": [10, 0, 5, 3, 1, 2],
        "day": pd.to_datetime(["2024-01-01", "2024-01-06", "2024-01-02", "2024-01-03", "2024-01-07", "2024-02-01"]),
        "y": [1, 0, 1, 0, 1, 0],
    })


def run(df: pd.DataFrame, specs: list[dict[str, Any]]) -> pd.DataFrame:
    specs = T.normalize_specs(specs, list(df.columns))
    return T.transform_feature_set(df, specs, T.fit_feature_set(df, specs))


def test_known_answers() -> None:
    out = run(_df(), [
        {"transform": "ratio", "columns": ["total", "months"]},
        {"transform": "log1p", "columns": ["total"]},
        {"transform": "group_agg", "columns": ["store", "total"], "params": {"agg": "mean"}},
        {"transform": "date_part", "columns": ["day"], "params": {"parts": ["month", "dayofweek", "is_weekend"]}},
        {"transform": "days_between", "columns": ["day"], "params": {"reference_date": "2024-01-01"}},
    ])
    assert out["total__per__months"].tolist()[:3] == [10.0, pytest.approx(np.nan, nan_ok=True), 10.0]  # /0 → missing, not inf
    assert np.isnan(out["total__per__months"][1])
    assert out["total__log1p"][0] == pytest.approx(np.log1p(100))
    assert out["total__mean_by_store"].tolist() == [50.0, 50.0, 30.0, 30.0, 30.0, -5.0]
    assert out["day_month"].tolist() == [1, 1, 1, 1, 1, 2]
    assert out["day_is_weekend"].tolist() == [0, 1, 0, 0, 1, 0]  # 2024-01-06 is a Saturday
    assert out["day__days"].tolist() == [0, 5, 1, 2, 6, 31]


def test_lag_and_rolling_use_only_the_past() -> None:
    out = run(_df(), [
        {"transform": "lag", "columns": ["total"], "params": {"order_by": "day", "group_by": "cust"}},
        {"transform": "rolling_mean", "columns": ["total"], "params": {"order_by": "day", "window": 2}},
    ])
    assert np.isnan(out["total__lag1"][0]) and out["total__lag1"][1] == 100.0  # same customer, previous date
    # sorted by day: 100(1/1), 50(1/2), 30(1/3), 0(1/6), 10(1/7), -5(2/1); rolling excludes the current row
    assert np.isnan(out.loc[0, "total__roll2"]) and out.loc[2, "total__roll2"] == 100.0 and out.loc[3, "total__roll2"] == 75.0


def test_stateful_fit_only_on_training_rows() -> None:
    df = _df()
    specs = T.normalize_specs([{"transform": "standardize", "columns": ["total"]}], list(df.columns))
    train, test = df.iloc[:3], df.iloc[3:]
    st = T.fit_feature_set(train, specs)
    assert st[0]["mean"] == pytest.approx(train["total"].mean())  # learned from train only
    z = T.transform_feature_set(test, specs, st)["total__z"]
    assert z.tolist() == pytest.approx(((test["total"] - train["total"].mean()) / train["total"].std(ddof=0)).tolist())


def test_unseen_categories_are_handled() -> None:
    df = _df()
    specs = T.normalize_specs([{"transform": "frequency_encode", "columns": ["store"]},
                               {"transform": "rare_group", "columns": ["store"], "params": {"min_share": 0.3}}], list(df.columns))
    st = T.fit_feature_set(df.iloc[:4], specs)  # S3 never seen
    out = T.transform_feature_set(df, specs, st)
    assert out["store__freq"].iloc[5] == 0.0
    assert out["store__grouped"].iloc[5] == "Other"


def test_spec_validation_errors() -> None:
    cols = list(_df().columns)
    with pytest.raises(Exception, match="Unknown transform"):
        T.normalize_specs([{"transform": "magic", "columns": ["total"]}], cols)
    with pytest.raises(Exception, match="needs 2 column"):
        T.normalize_specs([{"transform": "ratio", "columns": ["total"]}], cols)
    with pytest.raises(Exception, match="not found"):
        T.normalize_specs([{"transform": "log1p", "columns": ["nope"]}], cols)
    with pytest.raises(Exception, match="already exists"):
        T.normalize_specs([{"transform": "log1p", "columns": ["total"], "name": "months"}], cols)
    with pytest.raises(Exception, match="order_by"):
        run(_df(), [{"transform": "lag", "columns": ["total"]}])
    # chaining: a later spec may use an earlier output
    out = run(_df(), [{"transform": "ratio", "columns": ["total", "months"]}, {"transform": "log1p", "columns": ["total__per__months"]}])
    assert "total__per__months__log1p" in out


def test_leakage_checks() -> None:
    df = _df()
    specs = T.normalize_specs([{"transform": "group_agg", "columns": ["store", "y"]},
                               {"transform": "log1p", "columns": ["y"]}], list(df.columns))
    codes = {w["code"]: w["severity"] for w in V.definition_checks(specs, df, "y", {})}
    assert codes["TARGET_ENCODING_LEAK"] == "error" and codes["TARGET_IN_SOURCE"] == "error"
    p = V.preview(df, T.normalize_specs([{"transform": "product", "columns": ["y", "months"], "name": "copy"}], list(df.columns)), None, None, {})
    assert not p["has_errors"]  # without a target there is nothing to leak


def test_feature_prep_keeps_fold_shapes_stable() -> None:
    df = pd.DataFrame({"c": ["a"] * 8 + ["b", "z"], "x": range(10)})
    specs = T.normalize_specs([{"transform": "one_hot", "columns": ["c"], "params": {"top_k": 2}}], list(df.columns))
    prep = FeaturePrep(specs, ["x", "c_is_a", "c_is_b", "c_is_z"]).fit(df.iloc[:8])  # fold only knows "a"
    out = prep.transform(df)
    assert list(out.columns) == ["x", "c_is_a", "c_is_b", "c_is_z"]
    assert out["c_is_b"].tolist() == [0] * 10  # unseen in fold → 0, not missing


def test_suggestions_are_explained_and_exclude_target(samples) -> None:  # type: ignore[no-untyped-def]
    df = samples.customer_churn(600)
    props = S.suggest(df, "Churn", {}, "classification")
    assert props and all(p["rationale"] and p["leakage_risk"] for p in props)
    assert all("Churn" not in p["columns"] and "Customer_ID" not in p["columns"] for p in props)
    assert any(p["transform"] == "ratio" and p["columns"] == ["Total_Charges", "Tenure_Months"] for p in props)
    assert props == sorted(props, key=lambda p: p.get("score") or 0, reverse=True)


# ------------------------------------------------------------------ API + ML
@pytest.fixture(scope="module")
def churn(client, samples) -> str:  # type: ignore[no-untyped-def]
    buf = io.BytesIO(samples.customer_churn(900).to_csv(index=False).encode())
    return client.post("/api/v1/datasets", files={"file": ("fe_churn.csv", buf, "text/csv")}).json()["data"]["dataset"]["id"]


SPECS = [
    {"transform": "ratio", "columns": ["Total_Charges", "Tenure_Months"]},
    {"transform": "group_agg", "columns": ["Contract", "Monthly_Charges"], "params": {"agg": "mean"}},
    {"transform": "standardize", "columns": ["Support_Calls"]},
    {"transform": "date_part", "columns": ["Signup_Date"], "params": {"parts": ["month"]}},
    {"transform": "one_hot", "columns": ["Region"], "params": {"top_k": 3}},
]


def _wait(client, exp_id: str) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    t0 = time.time()
    while time.time() - t0 < 120:
        e = client.get(f"/api/v1/experiments/{exp_id}").json()["data"]
        if e["status"] in ("completed", "failed", "cancelled"):
            return e
        time.sleep(0.3)
    raise AssertionError("timeout")


def test_preview_does_not_change_data(client, churn) -> None:  # type: ignore[no-untyped-def]
    before = client.get(f"/api/v1/datasets/{churn}/versions").json()["data"]
    p = client.post("/api/v1/features/preview", json={"dataset_id": churn, "specs": SPECS, "target": "Churn"}).json()
    assert p["success"], p
    d = p["data"]
    assert "Total_Charges__per__Tenure_Months" in d["new_columns"] and "Signup_Date_month" in d["new_columns"]
    assert set(d["stateful_features"]) == {"Monthly_Charges__mean_by_Contract", "Support_Calls__z", "Region_is"}
    assert d["sample_before"] and d["sample_after"] and not d["has_errors"]
    assert client.get(f"/api/v1/datasets/{churn}/versions").json()["data"] == before


def test_registry_versions_and_materialize_confirmation(client, churn) -> None:  # type: ignore[no-untyped-def]
    leak = client.post("/api/v1/features/sets", json={"dataset_id": churn, "name": "leaky", "target": "Churn",
                                                      "specs": [{"transform": "frequency_encode", "columns": ["Churn"]}]})
    assert leak.status_code == 409 and leak.json()["error"]["code"] == "LEAKAGE_DETECTED"
    a = client.post("/api/v1/features/sets", json={"dataset_id": churn, "name": "fe", "specs": SPECS, "target": "Churn"}).json()["data"]
    b = client.post("/api/v1/features/sets", json={"dataset_id": churn, "name": "fe", "specs": SPECS[:2], "target": "Churn"}).json()["data"]
    assert (a["version"], b["version"]) == (1, 2) and a["stateful"] and a["materialized_version_id"] is None
    names = [f["id"] for f in client.get("/api/v1/features/sets", params={"dataset_id": churn}).json()["data"]]
    assert a["id"] in names and b["id"] in names
    r = client.post("/api/v1/features/sets", json={"dataset_id": churn, "name": "view", "specs": SPECS, "materialize": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    m = client.post("/api/v1/features/sets", json={"dataset_id": churn, "name": "view", "specs": SPECS, "materialize": True, "confirm": True}).json()["data"]
    assert m["materialized_version"]["column_count"] == 9 + len(a["output_columns"])
    client.post(f"/api/v1/datasets/{churn}/active-version", json={"version_id": a["base_version_id"]})  # back to the original


def test_training_with_feature_set_fits_in_fold_and_final_test_works(client, churn) -> None:  # type: ignore[no-untyped-def]
    fs = client.post("/api/v1/features/sets", json={"dataset_id": churn, "name": "ml", "specs": SPECS, "target": "Churn"}).json()["data"]
    base = {"dataset_id": churn, "version_id": fs["base_version_id"], "task_type": "classification", "target": "Churn",
            "model_id": "logistic_regression", "features": ["Tenure_Months", "Monthly_Charges", "Contract"],
            "split": {"strategy": "stratified_kfold", "n_splits": 3}}
    ids = []
    for extra in ({}, {"feature_set_id": fs["id"]}):
        e = client.post("/api/v1/experiments", json={**base, **extra}).json()
        assert e["success"], e
        client.post(f"/api/v1/experiments/{e['data']['id']}/run")
        done = _wait(client, e["data"]["id"])
        assert done["status"] == "completed", done
        ids.append(done["id"])
    with_fs = client.get(f"/api/v1/experiments/{ids[1]}").json()["data"]
    assert with_fs["metrics"]["data_summary"]["feature_set"]["id"] == fs["id"]
    assert with_fs["repro"]["feature_set"]["version"] == fs["version"]
    ft = client.post(f"/api/v1/experiments/{ids[1]}/final-test", json={"approve": True}).json()
    assert ft["success"], ft
    cmp_ = client.post("/api/v1/experiments/compare", json={"experiment_ids": ids}).json()["data"]
    assert cmp_["comparable"] and "feature_set" in cmp_["differences"]
    clone = client.post(f"/api/v1/experiments/{ids[1]}/clone", json={"model_id": "random_forest_clf"}).json()["data"]
    assert clone["config"]["feature_set"]["id"] == fs["id"]


def test_feature_set_with_missing_columns_is_rejected(client, churn) -> None:  # type: ignore[no-untyped-def]
    fs = client.post("/api/v1/features/sets", json={"dataset_id": churn, "name": "dep", "specs": SPECS[:1]}).json()["data"]
    v2 = client.post("/api/v1/cleaning/apply", json={"dataset_id": churn, "version_id": fs["base_version_id"], "method": "drop_columns",
                                                     "params": {"columns": ["Total_Charges"]}, "confirm": True}).json()["data"]["version"]
    e = client.post("/api/v1/experiments", json={"dataset_id": churn, "version_id": v2["id"], "task_type": "classification", "target": "Churn",
                                                 "model_id": "logistic_regression", "feature_set_id": fs["id"]})
    assert e.json()["error"]["code"] == "FEATURE_SET_INCOMPATIBLE"
    client.post(f"/api/v1/datasets/{churn}/active-version", json={"version_id": fs["base_version_id"]})


def test_agent_suggests_then_creates_with_approval(client, churn) -> None:  # type: ignore[no-untyped-def]
    from app.agents.llm import ScriptedLLM, set_llm_override

    set_llm_override(ScriptedLLM(lambda p, m: None))  # rule mode, deterministic
    try:
        from tests.agent.test_agent import new_conv, say, tools_of  # reuse helpers

        conv = new_conv(client, churn)
        st = say(client, conv, "幫我想幾個新特徵來預測 Churn")
        assert tools_of(st) == [("suggest_features", "completed")]
        st = say(client, conv, "建立特徵集", approve=False)
        assert ("create_feature_set", "rejected") in tools_of(st)
        st = say(client, conv, "建立特徵集", approve=True)
        assert ("create_feature_set", "completed") in tools_of(st)
        sets = client.get("/api/v1/features/sets", params={"dataset_id": churn}).json()["data"]
        assert any(f["created_by"].startswith("agent:") for f in sets)
    finally:
        set_llm_override(None)
