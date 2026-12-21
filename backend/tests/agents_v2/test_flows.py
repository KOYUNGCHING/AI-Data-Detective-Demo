"""AGENT_SPEC §17 — end-to-end runs through the API for every specialist, handoffs, review and actions (LLM scripted)."""
from __future__ import annotations

import io
import json
import time

import numpy as np
import pandas as pd
import pytest

from app.agents.llm import ScriptedLLM, set_llm_override
from tests.agent.test_agent import new_conv, say, tools_of, wait


@pytest.fixture(autouse=True)
def no_llm():  # type: ignore[no-untyped-def]
    set_llm_override(ScriptedLLM(lambda p, m: None))  # rule mode unless a test scripts replies
    yield
    set_llm_override(None)


@pytest.fixture(scope="module")
def churn(client, samples) -> str:  # type: ignore[no-untyped-def]
    buf = io.BytesIO(samples.customer_churn(600).to_csv(index=False).encode())
    return client.post("/api/v1/datasets", files={"file": ("v2_churn.csv", buf, "text/csv")}).json()["data"]["dataset"]["id"]


@pytest.fixture(scope="module")
def rent(client) -> str:  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(3)
    n = 500
    area = rng.uniform(8, 40, n)
    rent = np.round(area * 900 + rng.normal(0, 2500, n))
    rent[:10] = 9_999_999
    df = pd.DataFrame({"listing_id": np.arange(n), "district": rng.choice(["大安區", "信義區", "中山區"], n), "area": area.round(1),
                       "rooms": rng.integers(1, 4, n), "monthly_rent": rent, "rent_per_ping": (rent / area).round(1)})
    buf = io.BytesIO(df.to_csv(index=False).encode())
    return client.post("/api/v1/datasets", files={"file": ("v2_rent.csv", buf, "text/csv")}).json()["data"]["dataset"]["id"]


def events_of(client, run_id: str) -> list[dict]:  # type: ignore[no-untyped-def]
    return client.get(f"/api/v1/agent-runs/{run_id}/events.json").json()["data"]["events"]


def test_guide_capabilities_fast_and_without_data_tools(client, churn) -> None:  # type: ignore[no-untyped-def]
    t0 = time.time()
    st = say(client, new_conv(client, churn), "你可以做哪些事情？")
    assert st["status"] == "completed" and st["outcome"]["agent"] == "guide"
    assert tools_of(st) == [("list_capabilities", "completed")]
    text = st["outcome"]["text"]
    assert "統計顧問" in text and "ML 教練" in text and "Dashboard" in text
    assert time.time() - t0 < 10


def test_guide_answers_with_sources_in_rule_mode(client, churn) -> None:  # type: ignore[no-untyped-def]
    st = say(client, new_conv(client, churn), "SHAP 值是什麼意思？")
    assert st["outcome"]["agent"] == "guide"
    assert st["outcome"]["citations"] and st["outcome"]["citations"][0]["doc"] == "ml/shap.md"
    assert "平台文件內容" in st["outcome"]["text"]
    assert any(e["event"] == "citation" for e in events_of(client, st["id"]))


def test_guide_llm_answer_cites_and_is_traditional(client, churn) -> None:  # type: ignore[no-untyped-def]
    def r(p: str, m: list) -> str | None:  # type: ignore[type-arg]
        if p == "GUIDE":
            return "Welch t 检定不假设两组变异数相同 [1]；Student t 需要相同 [2]。"
        return None

    set_llm_override(ScriptedLLM(r))
    st = say(client, new_conv(client, churn), "Welch 和 Student t 檢定差在哪？")
    text = st["outcome"]["text"]
    assert "檢定不假設兩組變異數相同" in text  # simplified characters converted
    assert {c["doc"] for c in st["outcome"]["citations"]} >= {"stats/welch-t-test.md"}
    assert any(f["code"] == "ZH_CONVERTED" for f in st["outcome"]["review"]["fixes"])


def test_stats_consultant_chooses_runs_posthoc_and_caveats(client, churn) -> None:  # type: ignore[no-untyped-def]
    st = say(client, new_conv(client, churn), "不同 Region 的 Monthly_Charges 平均有差異嗎？")
    assert st["status"] == "completed" and st["outcome"]["agent"] == "stats"
    tools = [t for t, _ in tools_of(st)]
    assert tools[0] == "choose_test" and tools[1] == "run_statistical_test"
    choice = next(s for s in st["outcome"]["plan"]["steps"] if s["tool"] == "run_statistical_test")
    assert choice["args"]["test"] in ("welch_anova", "kruskal")
    assert "不能證明因果" in st["outcome"]["text"]  # must_mention made it into the answer
    assert any(a["type"] == "stat" for a in st["outcome"]["artifacts"])


def test_stats_asks_when_variables_missing(client, churn) -> None:  # type: ignore[no-untyped-def]
    st = say(client, new_conv(client, churn), "幫我做檢定")
    assert st["outcome"]["agent"] == "stats" and "哪兩個欄位" in st["outcome"]["text"]


def test_sql_engineer_runs_user_sql_and_needs_llm_to_write(client, churn) -> None:  # type: ignore[no-untyped-def]
    conv = new_conv(client, churn)
    st = say(client, conv, "select Region, count(*) as n from data group by 1")
    assert st["outcome"]["agent"] == "sql" and tools_of(st) == [("execute_sql", "completed")]
    st = say(client, conv, "幫我寫一個 SQL 算每個 Region 的平均 Monthly_Charges")
    assert "需要語言模型" in st["outcome"]["text"] and "from data" in st["outcome"]["text"]


def test_sql_engineer_write_mode_does_not_run(client, churn) -> None:  # type: ignore[no-untyped-def]
    set_llm_override(ScriptedLLM(lambda p, m: json.dumps({"sql": "select Region, avg(Monthly_Charges) as avg_charge from data group by Region",
                                                          "explanation": "依 Region 分組並計算平均"}) if p == "SQL_FIXER" else None))
    st = say(client, new_conv(client, churn), "幫我寫一個 SQL 算每個 Region 的平均 Monthly_Charges")
    assert tools_of(st) == []  # write mode: validated with EXPLAIN, never executed
    d = st["outcome"]["code_drafts"][0]
    assert d["run"] is False and "avg(Monthly_Charges)" in d["code"]


def test_python_engineer_runs_repairs_and_saving_needs_approval(client, churn) -> None:  # type: ignore[no-untyped-def]
    calls = {"n": 0}

    def r(p: str, m: list) -> str | None:  # type: ignore[type-arg]
        if p == "PYTHON_WRITER":
            calls["n"] += 1
            if calls["n"] == 1:
                return json.dumps({"code": "import os\nprint(os.getcwd())", "explanation": "x"})  # blocked by lint
            if calls["n"] == 2:
                return json.dumps({"code": "print(df['NoSuchColumn'].mean())", "explanation": "x"})  # runtime error
            return json.dumps({"code": "out = df[df['Monthly_Charges'] > 50]\nprint(len(out))\nsave_dataframe(out, 'high_charges')",
                               "explanation": "篩選月費大於 50 的客戶並保存"})
        return None

    set_llm_override(ScriptedLLM(r))
    conv = new_conv(client, churn)
    before = client.get(f"/api/v1/datasets/{churn}/versions").json()["data"]
    st = say(client, conv, "用 pandas 篩選 Monthly_Charges 大於 50 的客戶並存起來")
    assert st["status"] == "waiting_approval" and st["pending_approval"]["tool"] == "save_python_version"
    assert st["pending_approval"]["agent"] == "python"
    client.post(f"/api/v1/agent-runs/{st['id']}/approve", json={"approved": True})
    st = wait(client, st["id"], until=("completed", "failed"))
    assert st["status"] == "completed"
    steps = tools_of(st)
    assert ("run_python", "failed") in steps and ("run_python", "completed") in steps and ("save_python_version", "completed") in steps
    after = client.get(f"/api/v1/datasets/{churn}/versions").json()["data"]
    assert len(after) == len(before) + 1
    assert st["outcome"]["code_drafts"][0]["language"] == "python"


def test_ml_coach_diagnoses_and_action_needs_approval(client, rent) -> None:  # type: ignore[no-untyped-def]
    exp = client.post("/api/v1/experiments", json={"dataset_id": rent, "task_type": "regression", "target": "monthly_rent",
                                                    "features": ["area", "rooms", "rent_per_ping", "district"], "model_id": "linear_regression",
                                                    "acknowledge_leakage": True}).json()["data"]  # the user trained anyway
    client.post(f"/api/v1/experiments/{exp['id']}/run")
    for _ in range(200):
        e = client.get(f"/api/v1/experiments/{exp['id']}").json()["data"]
        if e["status"] in ("completed", "failed"):
            break
        time.sleep(0.2)
    assert e["status"] == "completed", {k: v for k, v in client.get(f"/api/v1/jobs/{e['job_id']}").json()["data"].items() if "error" in k or k == "message"}
    conv = new_conv(client, rent)
    st = say(client, conv, "我的模型為什麼不準？")
    assert st["outcome"]["agent"] == "ml" and st["outcome"]["diagnosis_id"] == exp["id"]
    diag = next(ev["payload"] for ev in events_of(client, st["id"]) if ev["event"] == "diagnosis")
    codes = [f["code"] for f in diag["findings"]]
    assert codes[:2] == ["TARGET_SENTINEL", "LEAKAGE_SUSPECT"]
    action = next(a for f in diag["findings"] for a in f["actions"] if a["tool"] == "clone_experiment")
    # the 「執行」 button sends the action; nothing runs before approval
    r = client.post(f"/api/v1/conversations/{conv}/messages", json={"content": f"執行建議：{action['title']}",
                                                                       "page": {"route": "/ml", "action": action}}).json()["data"]
    st = wait(client, r["agent_run_id"])
    assert st["status"] == "waiting_approval" and st["pending_approval"]["tool"] == "clone_experiment"
    assert st["pending_approval"]["summary"]["drop_features"] == ["rent_per_ping"]
    client.post(f"/api/v1/agent-runs/{st['id']}/approve", json={"approved": True})
    st = wait(client, st["id"], until=("completed", "failed"), timeout=240)
    assert st["status"] == "completed" and tools_of(st) == [("clone_experiment", "completed")]
    new_id = [x for x in client.get("/api/v1/experiments", params={"dataset_id": rent}).json()["data"] if x["id"] != exp["id"]][0]
    assert "rent_per_ping" not in new_id["config"]["features"] and new_id["config"]["split"] == e["config"]["split"]


def test_supervisor_splits_compound_question_and_merges(client, churn) -> None:  # type: ignore[no-untyped-def]
    def r(p: str, m: list) -> str | None:  # type: ignore[type-arg]
        if p == "SUPERVISOR":
            return json.dumps({"agent": "guide", "confidence": 0.9, "reason": "two parts", "sub_intents": [
                {"agent": "guide", "question": "Welch's ANOVA 是什麼？"},
                {"agent": "stats", "question": "不同 Region 的 Monthly_Charges 平均有差異嗎？"}]})
        return None

    set_llm_override(ScriptedLLM(r))
    st = say(client, new_conv(client, churn), "跟我說一下那個方法，然後用在我這份上看看")
    assert st["outcome"]["agents"] == ["guide", "stats"]
    assert "### 🧭 導覽員" in st["outcome"]["text"] and "### 📐 統計顧問" in st["outcome"]["text"]


def test_handoff_limits_and_viewer_page_hint(client, churn) -> None:  # type: ignore[no-untyped-def]
    st = say(client, new_conv(client, churn), "什麼是 Welch's ANOVA？幫我算我的資料")
    hs = st["outcome"]["handoffs"]
    assert len(hs) <= 2 and (not hs or hs[0]["from"] == "guide")


def test_reviewer_flags_invented_numbers(client, churn) -> None:  # type: ignore[no-untyped-def]
    set_llm_override(ScriptedLLM(lambda p, m: "資料共 600 列，模型準確率 0.987。" if p == "RESPONDER" else None))
    st = say(client, new_conv(client, churn), "幫我分析這份資料")
    assert "0.987" in st["outcome"]["text"] and "無法在工具結果中核對" in st["outcome"]["text"]
    assert any(f["code"] == "UNGROUNDED_NUMBER" for f in st["outcome"]["review"]["fixes"])


def test_stats_explains_existing_result_from_page(client, churn) -> None:  # type: ignore[no-untyped-def]
    r = client.post("/api/v1/statistics/runs", json={"dataset_id": churn, "test": "welch",
                                                     "params": {"value_column": "Monthly_Charges", "group_column": "Churn"}})
    aid = r.json()["data"]["id"]
    conv = new_conv(client, churn)
    res = client.post(f"/api/v1/conversations/{conv}/messages", json={"content": "幫我解讀這個結果",
                                                                        "page": {"route": "/statistics", "agent": "stats", "analysis_id": aid}}).json()["data"]
    st = wait(client, res["agent_run_id"])
    assert st["outcome"]["agent"] == "stats" and tools_of(st) == [("get_analysis", "completed")]  # explained, not re-run
    assert "Welch" in st["outcome"]["text"] and "不能證明因果" in st["outcome"]["text"]


def test_sql_fix_mode_from_editor(client, churn) -> None:  # type: ignore[no-untyped-def]
    seen: dict[str, str] = {}

    def r(p: str, m: list) -> str | None:  # type: ignore[type-arg]
        if p == "SQL_FIXER":
            seen["prompt"] = m[1]["content"]
            return json.dumps({"sql": "select Region, count(*) as n from data group by Region", "diagnosis": "欄位名稱是 Region，不是 region_name",
                               "explanation": "依 Region 分組計數"})
        return None

    set_llm_override(ScriptedLLM(r))
    conv = new_conv(client, churn)
    res = client.post(f"/api/v1/conversations/{conv}/messages", json={
        "content": "這段 SQL 為什麼錯？請幫我修正",
        "page": {"route": "/sql", "agent": "sql", "sql": "select region_name, count(*) from data group by 1", "error": "Binder Error: region_name"}}).json()["data"]
    st = wait(client, res["agent_run_id"])
    assert st["outcome"]["agent"] == "sql" and "欄位名稱是 Region" in st["outcome"]["text"]
    assert "region_name" in seen["prompt"] and "Binder Error" in seen["prompt"]  # the editor's SQL and error reached the model as data
    assert st["outcome"]["code_drafts"][0]["run"] is False
