"""Phase 1 end-to-end: template → risk scan → fix → analysis → evidence → report (spec §24)."""
from __future__ import annotations

import pytest

API = "/api/v1"


def _ok(r):  # type: ignore[no-untyped-def]
    assert r.status_code == 200, r.text
    return r.json()["data"]


@pytest.fixture(scope="module")
def case(client):  # type: ignore[no-untyped-def]
    return _ok(client.post(f"{API}/cases/from-template/taipei_rentals"))


def test_templates_listed(client) -> None:  # type: ignore[no-untyped-def]
    ts = _ok(client.get(f"{API}/case-templates"))
    assert {t["id"] for t in ts} == {"taipei_rentals", "customer_churn", "sales_trend"}
    assert all(t["available"] for t in ts)


def test_report_templates_and_dashboard_scope(client, case) -> None:  # type: ignore[no-untyped-def]
    templates = _ok(client.get(f"{API}/report-templates"))
    assert [t["id"] for t in templates] == ["full", "executive", "data-quality", "model"]
    assert all(t["name"] and t["description"] for t in templates)
    dash = _ok(client.post(f"{API}/dashboards", json={"title": "案件摘要", "case_id": case["id"]}))
    rep = _ok(client.post(f"{API}/reports", json={"case_id": case["id"], "template_id": "executive", "dashboard_ids": [dash["id"]]}))
    visible = {s["key"] for s in rep["sections"] if s["visible"]}
    assert visible == {"executive_summary", "question_dataset", "evidence", "dashboards", "risks_limitations", "reproducibility"}
    assert next(s for s in rep["sections"] if s["key"] == "dashboards")["dashboard_ids"] == [dash["id"]]
    other = _ok(client.post(f"{API}/cases", json={"title": "另一案件"}))
    bad = client.post(f"{API}/reports", json={"case_id": other["id"], "dashboard_ids": [dash["id"]]})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "DASHBOARD_OTHER_CASE"


def test_template_creates_independent_case(client, case) -> None:  # type: ignore[no-untyped-def]
    assert case["template_id"] == "taipei_rentals" and case["target_column"] == "monthly_rent"
    assert case["dataset"]["name"].startswith("台北租屋調查案") and case["version"]["row_count"] > 1000
    assert len(case["hypotheses"]) == 3 and all(h["status"] == "untested" for h in case["hypotheses"])
    assert [s["key"] for s in case["steps"]] == ["define", "understand", "quality", "explore", "hypothesis", "model", "trust", "report"]
    assert case["steps"][0]["status"] == "completed" and case["next_action"]["step_key"] == "understand"
    # a second copy is a different dataset (template never shares data)
    other = _ok(client.post(f"{API}/cases/from-template/taipei_rentals"))
    assert other["dataset_id"] != case["dataset_id"]


def test_risk_scan_finds_quality_and_leakage(client, case) -> None:  # type: ignore[no-untyped-def]
    res = _ok(client.post(f"{API}/cases/{case['id']}/risk-scan"))
    codes = {r["check_code"] for r in res["items"]}
    assert {"DQ_DUPLICATE_IDS", "DQ_NUMBERS_WITH_UNITS", "DQ_BOOLEAN_LIKE"} <= codes, codes
    assert all(r["why"] and r["recommendation"] for r in res["items"])
    # dismissing anything needs a reason
    info = next(x for x in res["items"] if x["severity"] in ("info", "warning") and x["dimension"] == "data_quality"
                and x["check_code"] != "DQ_NUMBERS_WITH_UNITS")  # the units risk is used by the auto-fix test below
    assert client.patch(f"{API}/risks/{info['id']}", json={"action": "dismiss"}).status_code == 400
    d = _ok(client.patch(f"{API}/risks/{info['id']}", json={"action": "dismiss", "note": "已確認是真實資料"}))
    assert d["status"] == "dismissed"
    again = _ok(client.post(f"{API}/cases/{case['id']}/risk-scan"))
    assert next(x for x in again["items"] if x["id"] == info["id"])["status"] == "dismissed"  # stays dismissed


def test_auto_fix_needs_confirmation_and_resolves_on_rescan(client, case) -> None:  # type: ignore[no-untyped-def]
    items = _ok(client.get(f"{API}/cases/{case['id']}/risks"))["items"]
    units = next(r for r in items if r["check_code"] == "DQ_NUMBERS_WITH_UNITS" and r["status"] == "open")
    assert units["auto_fixable"] and units["auto_fix"]["method"] == "extract_number"
    prev = _ok(client.post(f"{API}/risks/{units['id']}/fix", json={}))
    assert prev["preview"]["affected_rows"] > 0
    before = _ok(client.get(f"{API}/cases/{case['id']}"))["active_version_id"]
    r = client.post(f"{API}/risks/{units['id']}/fix", json={"apply": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert _ok(client.get(f"{API}/cases/{case['id']}"))["active_version_id"] == before  # nothing changed
    done = _ok(client.post(f"{API}/risks/{units['id']}/fix", json={"apply": True, "confirm": True}))
    assert done["scan"]["resolved"] >= 1
    after = _ok(client.get(f"{API}/cases/{case['id']}"))
    assert after["active_version_id"] == done["version"]["id"] != before
    fixed = next(r for r in _ok(client.get(f"{API}/cases/{case['id']}/risks"))["items"] if r["id"] == units["id"])
    assert fixed["status"] == "resolved" and fixed["resolution"]["operation_id"]
    # with `area` numeric, rent_per_ping = rent / area becomes detectable as target-derived
    items = _ok(client.get(f"{API}/cases/{case['id']}/risks"))["items"]
    leak = [r for r in items if r["check_code"] == "LEAK_TARGET_DERIVED" and r["status"] == "open"]
    assert leak and leak[0]["scope"]["column"] == "rent_per_ping" and leak[0]["severity"] == "error"
    r = client.patch(f"{API}/risks/{leak[0]['id']}", json={"action": "dismiss", "note": "nah"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CANNOT_DISMISS"  # leakage cannot be waved away


def test_evidence_report_and_progress(client, case) -> None:  # type: ignore[no-untyped-def]
    cid, ds = case["id"], case["dataset_id"]
    stat = _ok(client.post(f"{API}/statistics/runs", json={"dataset_id": ds, "test": "anova",
                                                           "params": {"value_column": "monthly_rent", "group_column": "room_type"}}))
    h0 = case["hypotheses"][0]["id"]
    ev = _ok(client.post(f"{API}/cases/{cid}/evidence", json={
        "source_type": "analysis_run", "source_id": stat["id"], "claim": "不同房型的平均租金不同", "stance": "supports",
        "interpretation": "套房租金比較低，因此房型導致租金差異。", "hypothesis_id": h0}))
    assert ev["snapshot"]["kind"] == "statistics" and ev["version_status"] == "current" and ev["source_status"] == "available"
    assert ev["limitations"], "a default limitation is suggested"
    assert ev["snapshot"]["link"]["route"] == "/statistics"
    eda = _ok(client.post(f"{API}/eda/runs", json={"dataset_id": ds, "max_charts": 3}))
    chart_ev = _ok(client.post(f"{API}/cases/{cid}/evidence", json={"source_type": "chart", "source_id": eda["charts"][0]["id"]}))
    assert chart_ev["snapshot"]["spec"]
    sql = _ok(client.post(f"{API}/sql/saved", json={"dataset_id": ds, "name": "by room",
                                                    "query": f"select room_type, avg(monthly_rent) r from {_sql_name(client, ds)} group by 1"}))
    q_ev = _ok(client.post(f"{API}/cases/{cid}/evidence", json={"source_type": "query", "source_id": sql["id"]}))
    assert q_ev["snapshot"]["result"]["rows"]
    _ok(client.post(f"{API}/cases/{cid}/evidence", json={"source_type": "profile", "source_id": case["active_version_id"]}))

    # hypotheses: mark one as supported
    c = _ok(client.get(f"{API}/cases/{cid}"))
    hyps = [{**h, "status": "supported"} if h["id"] == h0 else h for h in c["hypotheses"]]
    c = _ok(client.patch(f"{API}/cases/{cid}", json={"hypotheses": hyps, "conclusion": "房型與行政區都和租金有關。"}))
    assert c["summary"]["untested_hypotheses"] == 2 and c["summary"]["evidence"] == 4
    assert next(h for h in c["hypotheses"] if h["id"] == h0)["evidence_ids"] == [ev["id"]]

    scan = _ok(client.post(f"{API}/cases/{cid}/risk-scan"))
    assert any(r["check_code"] == "XAI_CAUSAL_WORDING" for r in scan["items"] if r["status"] == "open")

    rep = _ok(client.post(f"{API}/reports", json={"case_id": cid}))
    assert [s["key"] for s in rep["sections"]][-2:] == ["risks_limitations", "reproducibility"]
    bad = [{**s, "visible": False} if s["key"] == "risks_limitations" else s for s in rep["sections"]]
    r = client.patch(f"{API}/reports/{rep['id']}", json={"revision": rep["revision"], "sections": bad})
    assert r.status_code == 400 and r.json()["error"]["code"] == "REPORT_SECTION_REQUIRED"
    secs = [{**s, "text": "**重點**：房型差異顯著。"} if s["key"] == "executive_summary" else s for s in rep["sections"]]
    rep2 = _ok(client.patch(f"{API}/reports/{rep['id']}", json={"revision": rep["revision"], "sections": secs}))
    assert rep2["revision"] == rep["revision"] + 1
    stale = client.patch(f"{API}/reports/{rep['id']}", json={"revision": rep["revision"], "title": "x"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"

    pv = _ok(client.get(f"{API}/reports/{rep['id']}/preview"))["html"]
    assert "（）" not in pv and 'class="status' in pv and "@page" in pv  # spec §95 R-04
    for must in ("<strong>重點</strong>", "風險與限制", "重現資訊", "不同房型的平均租金不同", "相關或差異不代表因果", "/api/v1/assets/plotly.min.js"):
        assert must in pv, must
    assert "<script>alert" not in pv
    done = _ok(client.post(f"{API}/reports/{rep['id']}/render"))
    assert done["status"] == "rendered" and done["artifact"]["checksum"].startswith("sha256:")
    html = client.get(f"{API}/reports/{rep['id']}/html", params={"download": True})
    assert html.status_code == 200 and "attachment" in html.headers["content-disposition"]
    assert "Plotly" in html.text and len(html.text) > 1_000_000  # plotly.js inlined → works offline
    prog = _ok(client.get(f"{API}/cases/{cid}"))
    st = {s["key"]: s["status"] for s in prog["steps"]}
    assert st["report"] == "completed" and st["explore"] == "completed" and st["understand"] == "completed"
    assert prog["summary"]["note"]

    home = _ok(client.get(f"{API}/home"))
    assert home["cases"] and home["reports"] and home["recent_evidence"]


def _sql_name(client, ds: str) -> str:  # type: ignore[no-untyped-def]
    d = _ok(client.get(f"{API}/datasets/{ds}"))
    return (d.get("dataset") or d)["sql_name"]


def test_html_is_escaped(client, case) -> None:  # type: ignore[no-untyped-def]
    c = _ok(client.post(f"{API}/cases", json={"title": "<script>alert(1)</script>", "dataset_id": case["dataset_id"]}))
    _ok(client.patch(f"{API}/cases/{c['id']}", json={"conclusion": "<img src=x onerror=alert(1)>"}))
    rep = _ok(client.post(f"{API}/reports", json={"case_id": c["id"]}))
    pv = _ok(client.get(f"{API}/reports/{rep['id']}/preview"))["html"]
    assert "<script>alert(1)" not in pv and "<img src=x" not in pv and "&lt;img" in pv


def test_case_scope_and_guards(client, case) -> None:  # type: ignore[no-untyped-def]
    ws = _ok(client.post(f"{API}/workspaces", json={"name": "Case scope"}))["id"]
    h = {"X-Workspace-ID": ws}
    assert client.get(f"{API}/cases/{case['id']}", headers=h).status_code == 404
    assert case["id"] not in [c["id"] for c in _ok(client.get(f"{API}/cases", headers=h))]
    assert client.post(f"{API}/cases/{case['id']}/risk-scan", headers=h).status_code == 404
    evs = _ok(client.get(f"{API}/cases/{case['id']}/evidence"))
    if evs:
        assert client.patch(f"{API}/evidence/{evs[0]['id']}", headers=h, json={"title": "x"}).status_code == 404
    # evidence from another dataset is refused
    other = _ok(client.post(f"{API}/cases/from-template/customer_churn"))
    run = _ok(client.post(f"{API}/statistics/runs", json={"dataset_id": other["dataset_id"], "test": "descriptive",
                                                          "params": {"value_column": "Monthly_Charges"}}))
    r = client.post(f"{API}/cases/{case['id']}/evidence", json={"source_type": "analysis_run", "source_id": run["id"]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "EVIDENCE_OTHER_DATASET"
    # skipping a required step needs a reason; optional steps don't
    assert client.post(f"{API}/cases/{case['id']}/steps/explore/complete", json={"action": "skip"}).status_code == 400
    p = _ok(client.post(f"{API}/cases/{case['id']}/steps/model/complete", json={"action": "skip"}))
    assert next(s for s in p["steps"] if s["key"] == "model")["status"] == "skipped"


def test_reset_template_case(client) -> None:  # type: ignore[no-untyped-def]
    c = _ok(client.post(f"{API}/cases/from-template/sales_trend"))
    _ok(client.post(f"{API}/cases/{c['id']}/risk-scan"))
    _ok(client.post(f"{API}/cases/{c['id']}/evidence", json={"source_type": "profile", "source_id": c["active_version_id"]}))
    r = _ok(client.post(f"{API}/cases/{c['id']}/reset"))
    assert r["summary"]["evidence"] == 0 and r["last_scan_at"] is None and r["active_version_id"] == c["active_version_id"]
    plain = _ok(client.post(f"{API}/cases", json={"title": "plain"}))
    assert client.post(f"{API}/cases/{plain['id']}/reset").status_code == 400


def test_preferences(client) -> None:  # type: ignore[no-untyped-def]
    assert client.put(f"{API}/preferences/ui_mode", json={"value": {"mode": "weird"}}).status_code == 400
    _ok(client.put(f"{API}/preferences/ui_mode", json={"value": {"mode": "guided"}}))
    assert _ok(client.get(f"{API}/preferences"))["ui_mode"]["mode"] == "guided"


def test_evidence_stale_refresh_history_and_duplicate_guard(client) -> None:  # type: ignore[no-untyped-def]
    c = _ok(client.post(f"{API}/cases/from-template/sales_trend"))
    ev = _ok(client.post(f"{API}/cases/{c['id']}/evidence", json={"source_type": "profile", "source_id": c["active_version_id"]}))
    duplicate = client.post(f"{API}/cases/{c['id']}/evidence", json={"source_type": "profile", "source_id": c["active_version_id"]})
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "EVIDENCE_DUPLICATE"
    cleaned = _ok(client.post(f"{API}/cleaning/apply", json={"dataset_id": c["dataset_id"], "method": "drop_duplicates",
                                                                 "params": {}, "confirm": True}))
    _ok(client.patch(f"{API}/cases/{c['id']}", json={"active_version_id": cleaned["version"]["id"]}))
    stale = _ok(client.get(f"{API}/cases/{c['id']}/evidence"))[0]
    assert stale["stale"] and stale["version_status"] == "older_version"
    refreshed = _ok(client.post(f"{API}/evidence/{ev['id']}/refresh", json={"rerun": True}))
    assert not refreshed["evidence"]["stale"] and refreshed["revision"] == 2
    assert refreshed["comparison"]["changed_count"] >= 0
    history = _ok(client.get(f"{API}/evidence/{ev['id']}/history"))
    assert [x["revision"] for x in history] == [2, 1]
    comparison = _ok(client.get(f"{API}/evidence/{ev['id']}/compare", params={"old_revision": 1, "new_revision": 2}))
    assert comparison["from_revision"] == 1 and "changes" in comparison["comparison"]


def test_formal_report_delivery_custom_template_lock_and_frozen_dashboard(client, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.investigation import pdf_renderer

    monkeypatch.setattr(pdf_renderer, "render_pdf", lambda html: b"%PDF-1.4\n% test formal artifact\n%%EOF")
    c = _ok(client.post(f"{API}/cases/from-template/sales_trend"))
    _ok(client.patch(f"{API}/cases/{c['id']}", json={"conclusion": "本期營收呈現穩定趨勢。"}))
    _ok(client.post(f"{API}/cases/{c['id']}/evidence", json={"source_type": "profile", "source_id": c["active_version_id"]}))
    dash = _ok(client.post(f"{API}/dashboards", json={"title": "封存前標題", "case_id": c["id"]}))
    dash = _ok(client.post(f"{API}/dashboards/{dash['id']}/widgets", json={"revision": dash["revision"], "type": "text",
                                                                                 "title": "管理結論", "config": {"markdown": "**正式數字**"}}))
    base = _ok(client.post(f"{API}/reports", json={"case_id": c["id"], "dashboard_ids": [dash["id"]]}))
    custom = _ok(client.post(f"{API}/report-templates", json={"name": "自訂交付範本", "description": "驗收",
                                                               "sections": base["sections"]}))
    assert not custom["built_in"]
    assert all(s["evidence_ids"] is None and not s["dashboard_ids"] for s in custom["sections"])
    rep = _ok(client.post(f"{API}/reports", json={"case_id": c["id"], "template_id": custom["id"],
                                                   "dashboard_ids": [dash["id"]]}))
    check = _ok(client.get(f"{API}/reports/{rep['id']}/check"))
    assert check["ready"], check
    delivery = _ok(client.post(f"{API}/reports/{rep['id']}/publish", json={"revision": rep["revision"], "lock": True}))
    assert delivery["report"]["status"] == "locked" and delivery["report"]["published_revision"] == rep["revision"]
    assert delivery["delivery"]["pdf_artifact"]["content_type"] == "application/pdf"
    locked = client.patch(f"{API}/reports/{rep['id']}", json={"revision": rep["revision"], "title": "不可改"})
    assert locked.status_code == 409 and locked.json()["error"]["code"] == "REPORT_LOCKED"
    _ok(client.patch(f"{API}/dashboards/{dash['id']}", json={"revision": dash["revision"], "title": "發布後的新標題"}))
    frozen = client.get(f"{API}/reports/{rep['id']}/revisions/{rep['revision']}/html")
    pdf = client.get(f"{API}/reports/{rep['id']}/revisions/{rep['revision']}/pdf")
    assert "封存前標題" in frozen.text and "發布後的新標題" not in frozen.text
    assert pdf.content.startswith(b"%PDF") and "attachment" in pdf.headers["content-disposition"]
    unlocked = _ok(client.post(f"{API}/reports/{rep['id']}/unlock"))
    assert unlocked["status"] == "draft" and unlocked["revision"] == rep["revision"] + 1 and not unlocked["locked_at"]
    _ok(client.delete(f"{API}/report-templates/{custom['id']}"))
