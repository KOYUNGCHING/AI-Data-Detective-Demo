"""Demo main line end to end (spec §78), in its own workspace — catches breakage that only shows when the
features are chained: case template → risk fix (Chinese text) → pre-training check → train without the leaky
column → SHAP → PDP → cohorts → evidence → dashboard with all six widget types → report.
"""
from __future__ import annotations

import re
import time

import pytest

API = "/api/v1"
CJK = re.compile(r"[\u4e00-\u9fff]")
ENGLISH_DQ = re.compile(r"exact duplicate rows|spellings of yes/no|Numbers carry units|values outside 1\.5×IQR|missing$")


@pytest.fixture(scope="module")
def call(client):  # type: ignore[no-untyped-def]
    ws = client.post(f"{API}/workspaces", json={"name": "demo main line"}).json()["data"]["id"]

    def _call(method: str, path: str, ok: bool = True, **kw):  # type: ignore[no-untyped-def]
        r = client.request(method, API + path, headers={"X-Workspace-ID": ws}, **kw)
        if not ok:
            return r
        assert r.status_code == 200, f"{method} {path}: {r.text[:400]}"
        return r.json()["data"]
    return _call


def _wait(call, path: str, timeout: float = 150) -> dict:  # type: ignore[no-untyped-def]
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = call("GET", path)
        if d["status"] in ("completed", "failed", "cancelled"):
            return d
        time.sleep(0.3)
    raise AssertionError(f"timeout: {path}")


def test_demo_main_line(call) -> None:  # type: ignore[no-untyped-def]
    pytest.importorskip("shap")
    case = call("POST", "/cases/from-template/taipei_rentals")
    cid, ds = case["id"], case["dataset_id"]

    # 1. risk center: Chinese titles, apply the unit fix, leakage appears
    risks = call("POST", f"/cases/{cid}/risk-scan")["items"]
    dq = [r for r in risks if r["dimension"] == "data_quality"]
    assert dq and all(CJK.search(r["title"]) and not ENGLISH_DQ.search(r["title"]) for r in dq), [r["title"] for r in dq]
    units = next(r for r in dq if r["check_code"] == "DQ_NUMBERS_WITH_UNITS")
    call("POST", f"/risks/{units['id']}/fix", json={"apply": True, "confirm": True})
    risks = call("GET", f"/cases/{cid}/risks")["items"]
    assert any(r["check_code"] == "LEAK_TARGET_DERIVED" and r["status"] == "open" for r in risks)

    # 2. pre-training check on the case's target with every column
    vid = call("GET", f"/cases/{cid}")["active_version_id"]
    cols = [c["name"] for c in call("GET", f"/datasets/{ds}/profile")["columns"]]
    feats = [c for c in cols if c not in ("monthly_rent", "listing_id")]
    pre = call("POST", "/experiments/preflight", json={"dataset_id": ds, "version_id": vid, "task_type": "regression", "target": "monthly_rent",
                                                       "features": feats, "case_id": cid})
    assert "rent_per_ping" in pre["leakage_features"] and pre["blocking"]
    assert all(CJK.search(i["title"]) for i in pre["issues"])

    # 3. train without the leaky column (the platform refuses it otherwise)
    clean = [f for f in feats if f not in pre["leakage_features"]]
    exp = call("POST", "/experiments", json={"dataset_id": ds, "version_id": vid, "task_type": "regression", "target": "monthly_rent",
                                             "features": clean, "model_id": "random_forest_reg", "params": {"n_estimators": 60}, "seed": 7})
    call("POST", f"/experiments/{exp['id']}/run")
    done = _wait(call, f"/experiments/{exp['id']}")
    assert done["status"] == "completed", done.get("error")

    # 4. SHAP → PDP → cohorts
    x = call("POST", f"/experiments/{exp['id']}/explanations", json={"sample_size": 120, "background_size": 30})
    assert _wait(call, f"/explanations/{x['id']}")["status"] == "completed"
    g = call("GET", f"/explanations/{x['id']}/global")
    top = g["original_columns"][0]["column"]
    opts = call("GET", f"/explanations/{x['id']}/options")
    feature = top if any(c["column"] == top for c in opts["pdp_columns"]) else "area"
    p = call("POST", f"/explanations/{x['id']}/pdp", json={"feature": feature})
    assert p["pdp"] and p["summary"]
    coh = call("POST", f"/explanations/{x['id']}/cohorts", json={"column": "district"})
    assert sum(r["n"] for r in coh["cohorts"]) == coh["rows_used"] and coh["findings"]

    # 5. evidence + dashboard with all six widget types
    ev = call("POST", f"/cases/{cid}/evidence", json={"source_type": "experiment", "source_id": exp["id"], "claim": "隨機森林可以預測租金"})
    eda = call("POST", "/eda/runs", json={"dataset_id": ds, "max_charts": 2})
    d = call("POST", "/dashboards", json={"title": "台北租屋儀表板", "case_id": cid})
    for w in ({"type": "chart", "source_id": eda["charts"][0]["id"]}, {"type": "evidence", "source_id": ev["id"]},
              {"type": "kpi", "config": {"dataset_id": ds, "agg": "mean", "column": "monthly_rent"}},
              {"type": "table", "config": {"dataset_id": ds, "sql": "select district, avg(monthly_rent) r from data group by 1 order by 2 desc"}},
              {"type": "text", "config": {"markdown": "**重點**：行政區與坪數最重要。"}}, {"type": "risk_summary"}):
        d = call("POST", f"/dashboards/{d['id']}/widgets", json={"revision": d["revision"], **w})
    by = {w["type"]: w for w in d["widgets"]}
    assert set(by) == {"chart", "evidence", "kpi", "table", "text", "risk_summary"}
    assert all(not w["data"].get("error") for w in d["widgets"]), [w["data"].get("error") for w in d["widgets"]]
    assert by["kpi"]["title"] == "平均 monthly_rent"
    assert not ENGLISH_DQ.search(str(by["risk_summary"]["data"]))

    # 6. report template + embedded dashboard: renders, and the risk section is in Chinese
    templates = call("GET", "/report-templates")
    assert {t["id"] for t in templates} == {"full", "executive", "data-quality", "model"}
    rep = call("POST", "/reports", json={"case_id": cid, "template_id": "model", "dashboard_ids": [d["id"]]})
    assert rep["template_id"] == "model"
    dash_section = next(s for s in rep["sections"] if s["key"] == "dashboards")
    assert dash_section["visible"] and dash_section["dashboard_ids"] == [d["id"]]
    html = call("GET", f"/reports/{rep['id']}/preview")["html"]
    assert "風險與限制" in html and "台北租屋儀表板" in html and 'class="dashboard-grid"' in html and not ENGLISH_DQ.search(html)
    assert call("POST", f"/reports/{rep['id']}/render")["status"] == "rendered"
