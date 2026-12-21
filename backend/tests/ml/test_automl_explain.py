"""Phase 3 (AutoML with a sealed test set) and Phase 4 (SHAP) end-to-end tests (spec §39, §47)."""
from __future__ import annotations

import io
import time

import numpy as np
import pandas as pd
import pytest

API = "/api/v1"


def _ok(r):  # type: ignore[no-untyped-def]
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _wait(client, path: str, done=("completed", "failed", "cancelled", "closed"), key: str = "status", timeout: float = 150):  # type: ignore[no-untyped-def]
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = _ok(client.get(API + path))
        if d[key] in done:
            return d
        time.sleep(0.3)
    raise AssertionError(f"timeout waiting for {path}")


@pytest.fixture(scope="module")
def churn(client, samples):  # type: ignore[no-untyped-def]
    df = samples.customer_churn(500)
    up = _ok(client.post(f"{API}/datasets", files={"file": ("automl_churn.csv", io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}))
    return up["dataset"]["id"]


@pytest.fixture(scope="module")
def houses(client):  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(4)
    n = 400
    area = rng.uniform(5, 40, n)
    district = rng.choice(["大安區", "信義區", "文山區"], n)
    age = rng.integers(1, 50, n)
    rent = 800 * area + np.select([district == "大安區", district == "信義區"], [6000, 4000], 0) - 60 * age + rng.normal(0, 1500, n)
    df = pd.DataFrame({"area": area, "district": district, "age": age, "rent": rent})
    up = _ok(client.post(f"{API}/datasets", files={"file": ("houses.csv", io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}))
    return up["dataset"]["id"]


def test_plan_is_reviewable_and_excludes_leaks(client, houses) -> None:  # type: ignore[no-untyped-def]
    p = _ok(client.post(f"{API}/automl/studies/plan", json={"dataset_id": houses, "task_type": "regression", "target": "rent", "sampler": "random"}))
    assert p["features"] and "rent" not in p["features"] and p["metric"] == "rmse" and p["direction"] == "minimize"
    assert p["split"]["test_size"] > 0 and "never used" in p["test_policy"]
    assert all("random_state" not in sp for sp in p["search_spaces"].values())
    r = client.post(f"{API}/automl/studies/plan", json={"dataset_id": houses, "task_type": "regression", "target": "rent", "split": {"test_size": 0}})
    assert r.status_code == 400 and r.json()["error"]["code"] == "TEST_SET_REQUIRED"


def test_trials_never_touch_test_rows(client, houses) -> None:  # type: ignore[no-untyped-def]
    from app.ml import automl

    p = _ok(client.post(f"{API}/automl/studies/plan", json={"dataset_id": houses, "task_type": "regression", "target": "rent"}))
    X, y, df, dev, test = automl._prepare(p)
    assert len(set(dev) & set(test)) == 0 and len(dev) + len(test) == len(df) and len(test) > 0
    res = automl.evaluate_trial(X.iloc[dev].reset_index(drop=True), y.iloc[dev].reset_index(drop=True), df.iloc[dev].reset_index(drop=True), p, "ridge", {"alpha": 1.0})
    assert res["rows_seen"] == len(dev) and len(res["folds"]) == p["split"]["n_splits"]


def test_random_search_is_reproducible_and_tolerates_failures(client, churn, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.ml import automl

    base = {"dataset_id": churn, "task_type": "classification", "target": "Churn", "sampler": "random",
            "models": ["logistic_regression", "decision_tree_clf"], "budget": {"n_trials": 4, "timeout_s": 120}, "seed": 11}
    real = automl.evaluate_trial
    calls = {"n": 0}

    def flaky(*a, **k):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom")
        return real(*a, **k)

    monkeypatch.setattr(automl, "evaluate_trial", flaky)
    runs = []
    for _ in range(2):
        plan = _ok(client.post(f"{API}/automl/studies/plan", json=base))
        st = _ok(client.post(f"{API}/automl/studies", json=plan))
        _ok(client.post(f"{API}/automl/studies/{st['id']}/run"))
        runs.append(_wait(client, f"/automl/studies/{st['id']}"))
        calls["n"] = 0
    a, b = runs
    assert a["status"] == "completed" and a["summary"]["failed"] == 1 and a["summary"]["completed"] == 3
    assert [(t["model_id"], t["params"]) for t in a["trials"]] == [(t["model_id"], t["params"]) for t in b["trials"]]
    assert a["best_trial_id"] and a["summary"]["note"].endswith("has not been used.")


def test_tpe_promote_final_test_closes_study(client, houses) -> None:  # type: ignore[no-untyped-def]
    plan = _ok(client.post(f"{API}/automl/studies/plan", json={"dataset_id": houses, "task_type": "regression", "target": "rent",
                                                              "models": ["ridge", "random_forest_reg"], "budget": {"n_trials": 5, "timeout_s": 120}, "seed": 3}))
    st = _ok(client.post(f"{API}/automl/studies", json=plan))
    _ok(client.post(f"{API}/automl/studies/{st['id']}/run"))
    done = _wait(client, f"/automl/studies/{st['id']}")
    assert done["status"] == "completed" and done["summary"]["completed"] >= 1
    r = client.post(f"{API}/automl/studies/{st['id']}/final-test", json={"approve": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "NOT_PROMOTED"
    pr = _ok(client.post(f"{API}/automl/studies/{st['id']}/promote", json={}))
    exp = _wait(client, f"/experiments/{pr['experiment']['id']}")
    assert exp["status"] == "completed" and exp["config"]["seed"] == 3
    ft = _ok(client.post(f"{API}/automl/studies/{st['id']}/final-test", json={"approve": True}))
    assert ft["study"]["status"] == "closed" and "rmse" in ft["test_metrics"]
    assert client.post(f"{API}/automl/studies/{st['id']}/run").json()["error"]["code"] == "STUDY_CLOSED"
    assert client.post(f"{API}/automl/studies/{st['id']}/promote", json={}).json()["error"]["code"] == "STUDY_CLOSED"


def test_cancel_keeps_finished_trials(client, churn) -> None:  # type: ignore[no-untyped-def]
    plan = _ok(client.post(f"{API}/automl/studies/plan", json={"dataset_id": churn, "task_type": "classification", "target": "Churn",
                                                              "sampler": "random", "models": ["random_forest_clf"], "budget": {"n_trials": 60, "timeout_s": 600}}))
    st = _ok(client.post(f"{API}/automl/studies", json=plan))
    _ok(client.post(f"{API}/automl/studies/{st['id']}/run"))
    time.sleep(1.5)
    _ok(client.post(f"{API}/automl/studies/{st['id']}/cancel"))
    done = _wait(client, f"/automl/studies/{st['id']}", timeout=60)
    assert done["status"] == "cancelled" and done["summary"]["trials"] < 60


def _train(client, ds: str, model: str, task: str, target: str):  # type: ignore[no-untyped-def]
    e = _ok(client.post(f"{API}/experiments", json={"dataset_id": ds, "task_type": task, "target": target, "model_id": model,
                                                      "split": {"strategy": "holdout", "test_size": 0.2}}))
    _ok(client.post(f"{API}/experiments/{e['id']}/run"))
    return _wait(client, f"/experiments/{e['id']}")


@pytest.mark.parametrize("model", ["random_forest_reg", "ridge"])
def test_shap_global_local_additivity_and_mapping(client, houses, model) -> None:  # type: ignore[no-untyped-def]
    exp = _train(client, houses, model, "regression", "rent")
    x = _ok(client.post(f"{API}/experiments/{exp['id']}/explanations", json={"sample_size": 80, "background_size": 30}))
    x = _wait(client, f"/explanations/{x['id']}")
    assert x["status"] == "completed", x
    m = x["meta"]
    assert m["explainer"] == ("TreeExplainer" if "forest" in model else "LinearExplainer")
    assert m["additivity_ok"] and m["test_rows_used"] == 0 and m["caveats"]
    g = _ok(client.get(f"{API}/explanations/{x['id']}/global"))
    cols = [r["column"] for r in g["original_columns"]]
    assert set(cols) <= {"area", "district", "age"} and cols[0] == "area"
    assert any(r["original"] == "district" and r["feature"] != "district" for r in g["model_inputs"])  # one-hot mapped back
    assert {c["kind"] for c in g["charts"]} == {"shap_bar", "shap_beeswarm", "shap_dependence"} and g["charts"][0]["id"]
    rows = _ok(client.get(f"{API}/experiments/{exp['id']}/explainable-rows"))["rows"]
    loc = _ok(client.post(f"{API}/explanations/{x['id']}/local", json={"row_index": rows[0]}))
    assert abs(loc["additivity_error"]) < 1e-3 * max(1, abs(loc["prediction"])) and loc["chart"]["data"][0]["type"] == "waterfall"
    test_row = next(i for i in range(400) if i not in set(rows) and i < 400)
    r = client.post(f"{API}/explanations/{x['id']}/local", json={"row_index": test_row})
    assert r.status_code == 409 and r.json()["error"]["code"] == "TEST_ROW"


def test_shap_classification_permutation_fallback(client, churn) -> None:  # type: ignore[no-untyped-def]
    exp = _train(client, churn, "knn_clf", "classification", "Churn")
    x = _ok(client.post(f"{API}/experiments/{exp['id']}/explanations", json={"sample_size": 30, "background_size": 20}))
    x = _wait(client, f"/explanations/{x['id']}")
    assert x["status"] == "completed" and x["meta"]["explainer"] == "PermutationExplainer" and x["meta"]["model_output"] == "probability"
    assert x["meta"]["additivity_ok"]


@pytest.mark.parametrize("model,explainer,output", [("random_forest_clf", "TreeExplainer", "probability"),
                                                    ("logistic_regression", "LinearExplainer", "log-odds")])
def test_shap_classification_tree_and_linear(client, churn, model, explainer, output) -> None:  # type: ignore[no-untyped-def]
    exp = _train(client, churn, model, "classification", "Churn")
    started = _ok(client.post(f"{API}/experiments/{exp['id']}/explanations", json={"sample_size": 60}))
    x = _wait(client, f"/explanations/{started['id']}")
    assert x["status"] == "completed", x
    assert x["meta"]["explainer"] == explainer and x["meta"]["model_output"].startswith(output) and x["meta"]["additivity_ok"]
