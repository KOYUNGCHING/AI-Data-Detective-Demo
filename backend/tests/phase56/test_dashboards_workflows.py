"""Phase 5: dashboards (spec §53) and workflows (spec §51)."""
from __future__ import annotations

import io
import time

import pandas as pd
import pytest

API = "/api/v1"


def _ok(r):  # type: ignore[no-untyped-def]
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _upload(client, df: pd.DataFrame, name: str) -> dict:  # type: ignore[no-untyped-def]
    return _ok(client.post(f"{API}/datasets", files={"file": (name, io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}))


@pytest.fixture(scope="module")
def setup(client, samples):  # type: ignore[no-untyped-def]
    up = _upload(client, samples.dirty_dataset(), "dash.csv")
    ds = up["dataset"]
    case = _ok(client.post(f"{API}/cases", json={"title": "dash case", "dataset_id": ds["id"]}))
    ev = _ok(client.post(f"{API}/cases/{case['id']}/evidence", json={"source_type": "profile", "source_id": up["version"]["id"]}))
    eda = _ok(client.post(f"{API}/eda/runs", json={"dataset_id": ds["id"], "max_charts": 2}))
    return {"ds": ds, "case": case, "ev": ev, "chart": eda["charts"][0]}


def test_dashboard_widgets_layout_filters_and_conflicts(client, setup) -> None:  # type: ignore[no-untyped-def]
    ds, case = setup["ds"], setup["case"]
    d = _ok(client.post(f"{API}/dashboards", json={"title": "租屋儀表板", "case_id": case["id"]}))
    r = d["revision"]
    d = _ok(client.post(f"{API}/dashboards/{d['id']}/widgets", json={"revision": r, "type": "chart", "source_id": setup["chart"]["id"]}))
    d = _ok(client.post(f"{API}/dashboards/{d['id']}/widgets", json={"revision": d["revision"], "type": "evidence", "source_id": setup["ev"]["id"]}))
    d = _ok(client.post(f"{API}/dashboards/{d['id']}/widgets", json={"revision": d["revision"], "type": "kpi", "config": {"dataset_id": ds["id"], "agg": "mean", "column": "score"}}))
    d = _ok(client.post(f"{API}/dashboards/{d['id']}/widgets", json={"revision": d["revision"], "type": "table", "config": {"dataset_id": ds["id"], "sql": "select city, count(*) n from data group by 1 order by 2 desc"}}))
    d = _ok(client.post(f"{API}/dashboards/{d['id']}/widgets", json={"revision": d["revision"], "type": "text", "config": {"markdown": "**重點**"}}))
    d = _ok(client.post(f"{API}/dashboards/{d['id']}/widgets", json={"revision": d["revision"], "type": "risk_summary"}))
    by = {w["type"]: w for w in d["widgets"]}
    assert set(by) == {"chart", "evidence", "kpi", "table", "text", "risk_summary"}
    assert by["chart"]["data"]["spec"] and by["chart"]["data"]["version_status"] == "current" and not by["chart"]["data"]["filterable"]
    assert by["kpi"]["data"]["filterable"] and isinstance(by["kpi"]["data"]["value"], float)
    assert by["table"]["data"]["rows"] and by["evidence"]["data"]["evidence"]["snapshot"]["kind"] == "profile"
    assert len(d["layout"]) == 6 and all(0 <= i["x"] and i["x"] + i["w"] <= 12 for i in d["layout"])
    # layout: overlapping input is compacted, ids validated, revision bumps
    lay = [{**i, "x": 0, "y": 0} for i in d["layout"]] + [{"widget_id": "wdg_bogus", "x": 0, "y": 0, "w": 3, "h": 2}]
    saved = _ok(client.put(f"{API}/dashboards/{d['id']}/layout", json={"revision": d["revision"], "layout": lay}))
    ys = sorted((i["y"], i["h"]) for i in saved["layout"])
    assert len(saved["layout"]) == 6 and all(ys[k][0] >= ys[k - 1][0] + ys[k - 1][1] for k in range(1, len(ys)))
    stale = client.put(f"{API}/dashboards/{d['id']}/layout", json={"revision": d["revision"], "layout": lay})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
    # filters apply to live widgets only
    before = by["kpi"]["data"]["value"]
    d2 = _ok(client.patch(f"{API}/dashboards/{d['id']}", json={"revision": saved["revision"], "filters": [{"column": "city", "op": "eq", "value": "Tainan"}]}))
    k2 = next(w for w in d2["widgets"] if w["type"] == "kpi")["data"]
    assert k2["value"] != before and k2["filters_applied"] and k2["rows"] < 400
    cols = _ok(client.get(f"{API}/dashboards/{d['id']}/filter-columns"))
    assert any(c["column"] == "city" and "Tainan" in c["values"] for c in cols)
    # a new data version marks snapshot widgets as old
    _ok(client.post(f"{API}/cleaning/apply", json={"dataset_id": ds["id"], "method": "drop_duplicates", "params": {}, "confirm": True}))
    d3 = _ok(client.get(f"{API}/dashboards/{d['id']}"))
    assert next(w for w in d3["widgets"] if w["type"] == "chart")["data"]["version_status"] == "older_version"
    assert next(w for w in d3["widgets"] if w["type"] == "kpi")["data"]["version_status"] == "current"
    # publish + export
    _ok(client.post(f"{API}/dashboards/{d['id']}/publish", json={"note": "v1"}))
    assert len(_ok(client.get(f"{API}/dashboards/{d['id']}/revisions"))) == 1
    ex = _ok(client.post(f"{API}/dashboards/{d['id']}/export"))
    html = client.get(f"{API}/dashboards/{d['id']}/html", params={"revision": ex["revision"]})
    assert html.status_code == 200 and "租屋儀表板" in html.text and "Plotly" in html.text and "<strong>重點</strong>" in html.text
    # delete widget, scope
    wid = by["text"]["id"]
    d4 = _ok(client.delete(f"{API}/dashboard-widgets/{wid}", params={"revision": d3["revision"]}))
    assert len(d4["widgets"]) == 5 and all(i["widget_id"] != wid for i in d4["layout"])
    ws = _ok(client.post(f"{API}/workspaces", json={"name": "dash scope"}))["id"]
    assert client.get(f"{API}/dashboards/{d['id']}", headers={"X-Workspace-ID": ws}).status_code == 404


def test_chart_sources_lists_workspace_charts(client, setup) -> None:  # type: ignore[no-untyped-def]
    items = _ok(client.get(f"{API}/dashboards/chart-sources", params={"dataset_id": setup["ds"]["id"]}))
    assert setup["chart"]["id"] in {c["id"] for c in items}
    first = next(c for c in items if c["id"] == setup["chart"]["id"])
    assert first["source_label"] == "Auto EDA" and first["version_number"] == 1 and "spec" not in first
    other = client.get(f"{API}/dashboards/chart-sources", params={"dataset_id": setup["ds"]["id"]}, headers={"X-Workspace-ID": "ws_nope"})
    assert other.status_code == 404


def test_bad_widgets_are_refused(client, setup) -> None:  # type: ignore[no-untyped-def]
    d = _ok(client.post(f"{API}/dashboards", json={"title": "x"}))
    r = client.post(f"{API}/dashboards/{d['id']}/widgets", json={"revision": d["revision"], "type": "kpi", "config": {"dataset_id": setup["ds"]["id"], "agg": "explode"}})
    assert r.status_code == 400
    r = client.post(f"{API}/dashboards/{d['id']}/widgets", json={"revision": d["revision"], "type": "risk_summary"})
    assert r.status_code == 400  # no case attached


def _wait_run(client, rid: str) -> dict:  # type: ignore[no-untyped-def]
    t0 = time.time()
    while time.time() - t0 < 120:
        r = _ok(client.get(f"{API}/workflow-runs/{rid}"))
        if r["status"] in ("completed", "failed", "cancelled"):
            return r
        time.sleep(0.3)
    raise AssertionError("workflow run timed out")


def test_workflow_record_validate_map_and_rerun(client, samples) -> None:  # type: ignore[no-untyped-def]
    a = _upload(client, samples.dirty_dataset(), "wf_a.csv")["dataset"]["id"]
    _ok(client.post(f"{API}/cleaning/apply", json={"dataset_id": a, "method": "drop_duplicates", "params": {}, "confirm": True}))
    _ok(client.post(f"{API}/cleaning/apply", json={"dataset_id": a, "method": "replace_missing_tokens", "params": {"tokens": ["N/A", "-"], "columns": ["age"]}, "confirm": True}))
    _ok(client.post(f"{API}/statistics/runs", json={"dataset_id": a, "test": "descriptive", "params": {"value_column": "income"}}))
    _ok(client.post(f"{API}/sql/saved", json={"dataset_id": a, "name": "by city", "query": "select city, avg(income) from data group by 1"}))
    wf = _ok(client.post(f"{API}/workflows", json={"dataset_id": a, "name": "清理＋描述統計"}))
    kinds = [s["kind"] for s in wf["steps"]]
    assert kinds == ["cleaning", "cleaning", "statistic", "sql"]

    b_df = samples.dirty_dataset().rename(columns={"income": "Income"})
    b = _upload(client, b_df, "wf_b.csv")["dataset"]["id"]
    chk = _ok(client.post(f"{API}/workflows/{wf['id']}/validate", json={"dataset_id": b}))
    assert not chk["ok"] and chk["blocking_columns"] == ["income"] and chk["suggested_mapping"] == {"income": "Income"}
    assert "Income" in chk["added"] and len(chk["preview"]) == 4
    r = client.post(f"{API}/workflows/{wf['id']}/runs", json={"dataset_id": b, "confirm": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "WORKFLOW_SCHEMA_MISMATCH"
    r = client.post(f"{API}/workflows/{wf['id']}/runs", json={"dataset_id": b, "mapping": {"income": "Income"}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    run = _wait_run(client, _ok(client.post(f"{API}/workflows/{wf['id']}/runs", json={"dataset_id": b, "mapping": {"income": "Income"}, "confirm": True}))["id"])
    assert run["status"] == "completed", run
    assert [x["status"] for x in run["results"]] == ["completed"] * 4
    assert all(x["input_version_id"] and x["output_version_id"] and "parameters" in x and "output_refs" in x for x in run["results"])
    versions = _ok(client.get(f"{API}/datasets/{b}/versions"))
    assert len(versions) == 3 and run["output_version_id"] == versions[-1]["id"]
    stat = next(x for x in run["results"] if x.get("analysis_run_id"))
    assert _ok(client.get(f"{API}/analysis-runs/{stat['analysis_run_id']}"))["variables"]["value"] == "Income"
    assert len(_ok(client.get(f"{API}/datasets/{a}/versions"))) == 3  # source untouched


def test_workflow_needs_steps(client, samples) -> None:  # type: ignore[no-untyped-def]
    c = _upload(client, samples.dirty_dataset(50), "wf_empty.csv")["dataset"]["id"]
    r = client.post(f"{API}/workflows", json={"dataset_id": c, "name": "empty"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "EMPTY_WORKFLOW"


def test_workflow_replays_python_feature_set_and_can_retry_failed_step(client, samples) -> None:  # type: ignore[no-untyped-def]
    from app.storage.db import Experiment, session_scope

    source_up = _upload(client, samples.dirty_dataset(80), "wf_python_source.csv")
    source = source_up["dataset"]["id"]
    code = "clean = df.assign(score=df['score'] * 2).drop_duplicates()\nsave_dataframe(clean, 'clean')"
    py = _ok(client.post(f"{API}/python/execute", json={"dataset_id": source, "code": code}))
    published = _ok(client.post(f"{API}/python/runs/{py['run_id']}/publish", json={"index": 0, "confirm": True}))
    fs = _ok(client.post(f"{API}/features/sets", json={"dataset_id": source, "version_id": published["version"]["id"],
                                                          "name": "score squared", "specs": [{"transform": "power", "columns": ["score"],
                                                                                                 "params": {"degree": 2}}]}))
    exp = _ok(client.post(f"{API}/experiments", json={"dataset_id": source, "version_id": published["version"]["id"],
                                                       "task_type": "clustering", "features": ["score", "age"],
                                                       "feature_set_id": fs["id"], "model_id": "kmeans"}))
    with session_scope() as s:
        s.get(Experiment, exp["id"]).status = "completed"  # type: ignore[union-attr]
    feature_only = _ok(client.post(f"{API}/workflows", json={"dataset_id": source, "version_id": published["version"]["id"],
                                                             "name": "standalone features", "include": ["feature_set"]}))
    assert [x["kind"] for x in feature_only["steps"]] == ["feature_set"]
    flow = _ok(client.post(f"{API}/workflows", json={"dataset_id": source, "version_id": published["version"]["id"],
                                                     "name": "Python and feature workflow"}))
    assert [x["kind"] for x in flow["steps"]] == ["python", "feature_set", "experiment"]

    target = _upload(client, samples.dirty_dataset(70).rename(columns={"score": "Score"}), "wf_python_target.csv")["dataset"]["id"]
    run = _wait_run(client, _ok(client.post(f"{API}/workflows/{flow['id']}/runs",
                                            json={"dataset_id": target, "mapping": {"score": "Score"},
                                                  "confirm": True, "skip_experiments": True}))["id"])
    assert run["status"] == "completed", run
    assert [x["status"] for x in run["results"]] == ["completed", "completed", "skipped"]
    assert run["results"][0]["output_refs"][0]["kind"] == "python_run"
    assert run["results"][1]["output_refs"][0]["kind"] == "feature_set"
    assert "Score" in {x["name"] for x in _ok(client.get(f"{API}/datasets/{target}/versions"))[-1]["schema"]}

    # A stale Python assumption fails only on this target; retry starts at the failed step and preserves its input version.
    bad_source = _upload(client, pd.DataFrame({"x": [1, 2, 3]}), "wf_retry_source.csv")["dataset"]["id"]
    bad_py = _ok(client.post(f"{API}/python/execute", json={"dataset_id": bad_source,
                                                            "code": "assert (df.x >= 0).all()\nsave_dataframe(df, 'ok')"}))
    _ok(client.post(f"{API}/python/runs/{bad_py['run_id']}/publish", json={"index": 0, "confirm": True}))
    bad_flow = _ok(client.post(f"{API}/workflows", json={"dataset_id": bad_source, "name": "retry workflow"}))
    bad_target = _upload(client, pd.DataFrame({"x": [-1, 2]}), "wf_retry_target.csv")["dataset"]["id"]
    failed = _wait_run(client, _ok(client.post(f"{API}/workflows/{bad_flow['id']}/runs",
                                               json={"dataset_id": bad_target, "confirm": True}))["id"])
    assert failed["status"] == "failed" and failed["results"][-1]["status"] == "failed"
    retry = _wait_run(client, _ok(client.post(f"{API}/workflow-runs/{failed['id']}/retry", json={"confirm": True}))["id"])
    assert retry["retry_of_run_id"] == failed["id"] and retry["start_step"] == failed["results"][-1]["step"] - 1
    assert retry["status"] == "failed"
