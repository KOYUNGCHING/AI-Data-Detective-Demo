"""Spec §77 — Professional mode must not regress: every manual tool works without a case, without the agent,
with full manual control, and inside a non-default workspace."""
from __future__ import annotations

import io
import time

API = "/api/v1"


def _ok(r):  # type: ignore[no-untyped-def]
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_manual_flow_without_case_in_another_workspace(client, samples) -> None:  # type: ignore[no-untyped-def]
    ws = _ok(client.post(f"{API}/workspaces", json={"name": "Pro regression"}))["id"]
    h = {"X-Workspace-ID": ws}
    df = samples.customer_churn(600)
    up = _ok(client.post(f"{API}/datasets", headers=h, files={"file": ("churn.csv", io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}))
    ds = up["dataset"]["id"]
    # cleaning with explicit parameters
    v2 = _ok(client.post(f"{API}/cleaning/apply", headers=h, json={"dataset_id": ds, "method": "drop_duplicates", "params": {}, "confirm": True}))
    assert v2["version"]["version_number"] == 2
    # SQL editor directly
    q = _ok(client.post(f"{API}/sql/execute", headers=h, json={"dataset_id": ds, "query": "select count(*) n from data"}))
    assert q["rows"][0][0] > 0
    # any statistics method, chosen manually
    st = _ok(client.post(f"{API}/statistics/runs", headers=h, json={"dataset_id": ds, "test": "mann_whitney",
                                                                   "params": {"value_column": df.columns[3], "group_column": "Churn"}}))
    assert st["p_value"] is not None
    # ML with manual model / params / features / split / seed
    cat = _ok(client.get(f"{API}/models/catalog", params={"task_type": "classification"}))["models"]
    model = next(m for m in cat if m["available"] and m["id"].startswith("logistic"))
    feats = [c for c in df.columns if c not in ("Churn", "Customer_ID")][:4]
    e = _ok(client.post(f"{API}/experiments", headers=h, json={
        "dataset_id": ds, "task_type": "classification", "target": "Churn", "features": feats, "model_id": model["id"],
        "params": {}, "split": {"strategy": "holdout", "test_size": 0.2, "validation_size": 0.25}, "seed": 7}))
    assert e["config"]["seed"] == 7 and e["config"]["features"] == feats and e["config"]["split"]["strategy"] == "holdout"
    _ok(client.post(f"{API}/experiments/{e['id']}/run", headers=h))
    t0 = time.time()
    while time.time() - t0 < 120:
        cur = _ok(client.get(f"{API}/experiments/{e['id']}", headers=h))
        if cur["status"] in ("completed", "failed"):
            break
        time.sleep(0.3)
    assert cur["status"] == "completed", cur
    assert cur["job"]["workspace_id"] == ws  # the job contract carried the scope into the worker thread
    # the same experiment is invisible from the default workspace
    assert client.get(f"{API}/experiments/{e['id']}").status_code == 404
    # nothing above needed a case
    assert _ok(client.get(f"{API}/cases", headers=h)) == []
