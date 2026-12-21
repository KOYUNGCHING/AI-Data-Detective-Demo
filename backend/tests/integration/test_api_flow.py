"""End-to-end API flows (SRS §38.3) through FastAPI's TestClient."""
from __future__ import annotations

import io
import time
from typing import Any

import pandas as pd


def _upload(client, df: pd.DataFrame, name: str) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    buf = io.BytesIO(df.to_csv(index=False).encode())
    r = client.post("/api/v1/datasets", files={"file": (name, buf, "text/csv")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] and body["request_id"].startswith("req_")
    return body["data"]


def _wait(client, exp_id: str, timeout: float = 120) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    t0 = time.time()
    while time.time() - t0 < timeout:
        e = client.get(f"/api/v1/experiments/{exp_id}").json()["data"]
        if e["status"] in ("completed", "failed", "cancelled"):
            return e
        time.sleep(0.3)
    raise AssertionError("experiment timed out")


def test_upload_clean_eda_flow(client, samples) -> None:  # type: ignore[no-untyped-def]
    up = _upload(client, samples.dirty_dataset(), "dirty.csv")
    ds_id, v1 = up["dataset"]["id"], up["version"]["id"]

    prev = client.get(f"/api/v1/datasets/{ds_id}/preview", params={"page_size": 10, "sort_by": "income", "sort_desc": True}).json()["data"]
    assert prev["total_rows"] == 412 and len(prev["rows"]) == 10

    prof = client.get(f"/api/v1/datasets/{ds_id}/profile").json()["data"]
    assert any(i["check"] == "duplicates" for i in prof["quality_issues"])

    # preview does not create a version
    p = client.post("/api/v1/cleaning/preview", json={"dataset_id": ds_id, "method": "drop_duplicates", "params": {}}).json()["data"]
    assert p["affected_rows"] == 12 and p["high_impact"]
    assert len(client.get(f"/api/v1/datasets/{ds_id}/versions").json()["data"]) == 1

    # high-impact apply needs confirmation
    r = client.post("/api/v1/cleaning/apply", json={"dataset_id": ds_id, "method": "drop_duplicates", "params": {}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    r = client.post("/api/v1/cleaning/apply", json={"dataset_id": ds_id, "method": "drop_duplicates", "params": {}, "confirm": True})
    v2 = r.json()["data"]["version"]
    assert v2["row_count"] == 400 and v2["parent_id"] == v1

    client.post("/api/v1/cleaning/apply", json={"dataset_id": ds_id, "method": "replace_missing_tokens", "params": {"tokens": ["N/A", "-"], "columns": ["age"]}, "confirm": True})
    r = client.post("/api/v1/cleaning/apply", json={"dataset_id": ds_id, "method": "convert_type", "params": {"column": "age", "target": "numeric"}, "confirm": True})
    assert r.json()["data"]["version"]["version_number"] == 4

    # original is untouched and can be restored (undo = switch version)
    orig = client.get(f"/api/v1/datasets/{ds_id}/preview", params={"version_id": v1}).json()["data"]
    assert orig["total_rows"] == 412
    assert client.post(f"/api/v1/datasets/{ds_id}/active-version", json={"version_id": v1}).json()["success"]
    client.post(f"/api/v1/datasets/{ds_id}/active-version", json={"version_id": r.json()["data"]["version"]["id"]})

    eda = client.post("/api/v1/eda/runs", json={"dataset_id": ds_id}).json()["data"]
    assert eda["charts"] and all(c["dataset_version_id"] == eda["dataset_version_id"] for c in eda["charts"])
    assert client.get(f"/api/v1/analysis-runs/{eda['id']}").json()["data"]["charts"]

    st = client.post("/api/v1/statistics/runs", json={"dataset_id": ds_id, "test": "pearson", "params": {"x": "age", "y": "income"}}).json()
    assert st["success"] and st["data"]["p_value"] is not None

    exp = client.get(f"/api/v1/datasets/{ds_id}/export", params={"format": "parquet"})
    assert exp.status_code == 200 and exp.content[:4] == b"PAR1"


def test_sql_flow(client, samples) -> None:  # type: ignore[no-untyped-def]
    up = _upload(client, samples.sales_transactions(500), "Sales 2024.csv")
    ds_id = up["dataset"]["id"]
    r = client.post("/api/v1/sql/execute", json={"dataset_id": ds_id, "query": "select Store, sum(Revenue) rev from sales_2024 group by Store order by rev desc"}).json()
    assert r["success"] and r["data"]["row_count"] == 4
    bad = client.post("/api/v1/sql/execute", json={"dataset_id": ds_id, "query": "drop table data"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "SQL_NOT_READ_ONLY"
    hist = client.get("/api/v1/sql/history", params={"dataset_id": ds_id}).json()["data"]
    assert {h["status"] for h in hist} == {"completed", "failed"}


def test_errors_do_not_leak_paths(client) -> None:  # type: ignore[no-untyped-def]
    r = client.get("/api/v1/datasets/ds_nope/profile")
    assert r.status_code == 404
    body = r.json()
    assert body["error"]["code"] == "NOT_FOUND" and "/" not in body["error"]["message"]
    r = client.post("/api/v1/datasets", files={"file": ("x.parquet", io.BytesIO(b"a,b\n1,2"), "application/octet-stream")})
    assert r.json()["error"]["code"] == "FORMAT_MISMATCH"


def test_ml_classification_compare_and_final_test(client, samples) -> None:  # type: ignore[no-untyped-def]
    up = _upload(client, samples.customer_churn(800), "churn.csv")
    ds_id = up["dataset"]["id"]
    feats = ["Region", "Contract", "Tenure_Months", "Monthly_Charges", "Support_Calls", "Signup_Date"]
    body = {"dataset_id": ds_id, "task_type": "classification", "target": "Churn", "features": feats,
            "model_id": "logistic_regression", "split": {"strategy": "stratified_kfold", "n_splits": 3, "test_size": 0.2}}
    a = client.post("/api/v1/experiments", json=body).json()["data"]
    client.post(f"/api/v1/experiments/{a['id']}/run")
    ea = _wait(client, a["id"])
    assert ea["status"] == "completed", ea
    val = ea["metrics"]["validation"]
    assert 0 <= val["f1_macro"] <= 1 and "roc_auc" in val
    assert ea["metrics"]["data_summary"]["test_rows_reserved"] == 160
    assert ea["repro"]["seed"] == 42 and ea["repro"]["environment"]["sklearn"]
    kinds = {c["title"] for c in ea["charts"]}
    assert any("Confusion" in k for k in kinds) and any("ROC" in k for k in kinds)

    b = client.post(f"/api/v1/experiments/{a['id']}/clone", json={"model_id": "random_forest_clf", "params": {"n_estimators": 50}}).json()["data"]
    assert b["config"]["split"] == ea["config"]["split"]
    client.post(f"/api/v1/experiments/{b['id']}/run")
    assert _wait(client, b["id"])["status"] == "completed"

    cmp_ = client.post("/api/v1/experiments/compare", json={"experiment_ids": [a["id"], b["id"]]}).json()["data"]
    assert cmp_["comparable"] and cmp_["best_experiment_id"] in (a["id"], b["id"])

    r = client.post(f"/api/v1/experiments/{a['id']}/final-test", json={})
    assert r.json()["error"]["code"] == "APPROVAL_REQUIRED"
    r = client.post(f"/api/v1/experiments/{a['id']}/final-test", json={"approve": True}).json()
    assert r["success"] and r["data"]["test_rows"] == 160
    r = client.post(f"/api/v1/experiments/{a['id']}/final-test", json={"approve": True})
    assert r.json()["error"]["code"] == "TEST_ALREADY_USED"


def test_ml_leakage_blocked(client, samples) -> None:  # type: ignore[no-untyped-def]
    df = samples.customer_churn(300)
    df["Churn_copy"] = df["Churn"]
    ds_id = _upload(client, df, "leaky.csv")["dataset"]["id"]
    e = client.post("/api/v1/experiments", json={"dataset_id": ds_id, "task_type": "classification", "target": "Churn",
                                                 "features": ["Tenure_Months", "Churn_copy"], "model_id": "decision_tree_clf"}).json()["data"]
    client.post(f"/api/v1/experiments/{e['id']}/run")
    done = _wait(client, e["id"])
    assert done["status"] == "failed"
    job = client.get(f"/api/v1/jobs/{done['job_id']}").json()["data"]
    assert "leakage" in (job["error"] or "").lower()


def test_ml_regression_clustering_anomaly(client, samples) -> None:  # type: ignore[no-untyped-def]
    ds_id = _upload(client, samples.sales_transactions(600), "sales.csv")["dataset"]["id"]
    feats = ["Store", "Product", "Quantity", "Unit_Price", "Discount"]
    runs = [
        {"task_type": "regression", "target": "Revenue", "features": feats, "model_id": "ridge"},
        {"task_type": "clustering", "features": ["Quantity", "Unit_Price", "Revenue"], "model_id": "kmeans", "params": {"n_clusters": 3}},
        {"task_type": "anomaly_detection", "features": ["Quantity", "Unit_Price", "Revenue"], "model_id": "isolation_forest"},
    ]
    for spec in runs:
        e = client.post("/api/v1/experiments", json={"dataset_id": ds_id, **spec}).json()
        assert e["success"], e
        client.post(f"/api/v1/experiments/{e['data']['id']}/run")
        done = _wait(client, e["data"]["id"])
        assert done["status"] == "completed", done
        if spec["task_type"] == "regression":
            assert "rmse" in done["metrics"]["validation"]
        elif spec["task_type"] == "clustering":
            assert done["metrics"]["unsupervised"]["silhouette"] is not None
        else:
            m = done["metrics"]["unsupervised"]
            assert m["anomaly_count"] > 0 and "accuracy" not in m and "precision" not in m


def test_unsupervised_rejects_target(client, samples) -> None:  # type: ignore[no-untyped-def]
    ds_id = _upload(client, samples.sales_transactions(100), "s.csv")["dataset"]["id"]
    r = client.post("/api/v1/experiments", json={"dataset_id": ds_id, "task_type": "clustering", "target": "Revenue", "model_id": "kmeans"})
    assert r.json()["error"]["code"] == "INVALID_TARGET"


def test_python_workspace_flow(client, samples) -> None:  # type: ignore[no-untyped-def]
    ds_id = _upload(client, samples.dirty_dataset(), "py.csv")["dataset"]["id"]
    st = client.get("/api/v1/python/status").json()["data"]
    assert st["mode"] == "local" and "df" in st["variables"]

    code = "clean = df.drop_duplicates()\nprint(len(df), len(clean))\nsave_dataframe(clean, 'dedup')\ndisplay(px.histogram(clean, x='score'))\nclean.head()"
    r = client.post("/api/v1/python/execute", json={"dataset_id": ds_id, "code": code}).json()
    assert r["success"], r
    run = r["data"]
    assert run["status"] == "completed" and "412 400" in run["stdout"]
    assert [o["type"] for o in run["outputs"]] == ["plotly", "dataframe"] and run["outputs"][0]["chart_id"]
    assert run["staged"][0]["rows"] == 400

    # staging alone does not create a version
    assert len(client.get(f"/api/v1/datasets/{ds_id}/versions").json()["data"]) == 1
    r = client.post(f"/api/v1/python/runs/{run['run_id']}/publish", json={"index": 0})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    r = client.post(f"/api/v1/python/runs/{run['run_id']}/publish", json={"index": 0, "confirm": True}).json()["data"]
    assert r["version"]["row_count"] == 400 and r["version"]["version_number"] == 2
    versions = client.get(f"/api/v1/datasets/{ds_id}/versions").json()["data"]
    assert versions[-1]["operation"]["method"] == "python_script"
    again = client.post(f"/api/v1/python/runs/{run['run_id']}/publish", json={"index": 0, "confirm": True})
    assert again.json()["error"]["code"] == "ALREADY_PUBLISHED"

    bad = client.post("/api/v1/python/execute", json={"dataset_id": ds_id, "code": "open('/etc/passwd').read()"}).json()["data"]
    assert bad["status"] == "failed" and "Sandbox" in bad["error"]["message"]

    hist = client.get("/api/v1/python/history", params={"dataset_id": ds_id}).json()["data"]
    assert {h["status"] for h in hist} == {"completed", "failed"}
    assert client.get(f"/api/v1/python/runs/{run['run_id']}").json()["data"]["code"] == code

    sc = client.post("/api/v1/python/scripts", json={"name": "dedup", "code": code}).json()["data"]
    client.post("/api/v1/python/scripts", json={"name": "dedup", "code": "1"})  # same name updates
    scripts = client.get("/api/v1/python/scripts").json()["data"]
    assert len(scripts) == 1 and scripts[0]["code"] == "1"
    assert client.delete(f"/api/v1/python/scripts/{sc['id']}").json()["success"]


def test_upload_limit_is_configurable(client) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    st = get_settings()
    original = st.max_upload_mb
    assert client.get("/api/v1/config").json()["data"]["max_upload_mb"] == original
    big = ("a,b\n" + "1,2\n" * 400_000).encode()  # ~1.6 MB
    try:
        st.max_upload_mb = 1
        r = client.post("/api/v1/datasets", files={"file": ("big.csv", io.BytesIO(big), "text/csv")})
        assert r.status_code == 413 and r.json()["error"]["code"] == "FILE_TOO_LARGE"
        st.max_upload_mb = 0  # 0 = no limit
        r = client.post("/api/v1/datasets", files={"file": ("big.csv", io.BytesIO(big), "text/csv")})
        assert r.status_code == 200 and r.json()["data"]["version"]["row_count"] == 400_000
    finally:
        st.max_upload_mb = original
    assert not list(st.tmp_dir.iterdir()), "temp upload files must be cleaned up"
