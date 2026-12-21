"""Spec §95 R-10 — pre-training check."""
from __future__ import annotations

import io

import numpy as np
import pandas as pd


def test_preflight_flags_sentinels_leakage_and_quality(client) -> None:  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(7)
    n = 400
    area = rng.uniform(8, 40, n)
    rent = np.round(area * 900 + rng.normal(0, 2500, n))
    rent[:6] = 9_999_999
    df = pd.DataFrame({"area": area.round(1), "rooms": rng.integers(1, 4, n), "monthly_rent": rent, "rent_per_ping": (rent / area).round(1),
                       "has_elevator": rng.choice(["yes", "Y", "是", "no", "否", "N"], n)})
    ds = client.post("/api/v1/datasets", files={"file": ("pf.csv", io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}).json()["data"]["dataset"]["id"]
    r = client.post("/api/v1/experiments/preflight", json={"dataset_id": ds, "task_type": "regression", "target": "monthly_rent",
                                                            "features": ["area", "rooms", "rent_per_ping", "has_elevator"]}).json()["data"]
    codes = [i["code"] for i in r["issues"]]
    assert r["blocking"] and codes[:2] == ["TARGET_SENTINEL", "LEAKAGE_SUSPECT"]
    assert r["leakage_features"] == ["rent_per_ping"]
    assert "DATA_QUALITY" in codes  # has_elevator spelled 6 ways
    clean = client.post("/api/v1/experiments/preflight", json={"dataset_id": ds, "task_type": "regression", "target": "area",
                                                                "features": ["rooms"]}).json()["data"]
    assert not clean["blocking"] and clean["leakage_features"] == []
    bad = client.post("/api/v1/experiments/preflight", json={"dataset_id": ds, "task_type": "regression", "target": "has_elevator",
                                                              "features": ["rooms"]}).json()["data"]
    assert bad["issues"][0]["code"] == "TARGET_NOT_NUMERIC"
