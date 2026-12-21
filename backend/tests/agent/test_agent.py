"""Agent tests (SRS §38.4): multi-turn context, approvals, cancel, SSE replay, plan repair, SQL self-repair,
fallback to rules, traceability, persistence across restarts. LLM behaviour is scripted (no network)."""
from __future__ import annotations

import io
import json
import re
import time
from typing import Any

import pytest

from app.agents.graph import groundedness
from app.agents.llm import ScriptedLLM, set_llm_override
from app.agents.planning import Context, normalize_and_validate, rule_plan


# ------------------------------------------------------------------ helpers
@pytest.fixture(scope="module")
def churn_ds(client, samples) -> str:  # type: ignore[no-untyped-def]
    buf = io.BytesIO(samples.customer_churn(700).to_csv(index=False).encode())
    return client.post("/api/v1/datasets", files={"file": ("agent_churn.csv", buf, "text/csv")}).json()["data"]["dataset"]["id"]


@pytest.fixture(autouse=True)
def no_llm():  # type: ignore[no-untyped-def]
    set_llm_override(ScriptedLLM(lambda p, m: None))  # every LLM call fails → rule mode, unless a test overrides
    yield
    set_llm_override(None)


def wait(client, run_id: str, until=("completed", "failed", "cancelled", "waiting_approval"), timeout: float = 180) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get(f"/api/v1/agent-runs/{run_id}").json()["data"]
        if st["status"] in until:
            return st
        time.sleep(0.15)
    raise AssertionError(f"run {run_id} timed out")


def say(client, conv: str, text: str, approve: bool | None = None) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    r = client.post(f"/api/v1/conversations/{conv}/messages", json={"content": text}).json()
    assert r["success"], r
    st = wait(client, r["data"]["agent_run_id"])
    if st["status"] == "waiting_approval" and approve is not None:
        client.post(f"/api/v1/agent-runs/{st['id']}/approve", json={"approved": approve})
        st = wait(client, st["id"], until=("completed", "failed", "cancelled"))
    return st


def new_conv(client, ds: str) -> str:  # type: ignore[no-untyped-def]
    return client.post("/api/v1/conversations", json={"dataset_id": ds}).json()["data"]["id"]


def tools_of(st: dict[str, Any]) -> list[tuple[str, str]]:
    return [(s["tool"], s["status"]) for s in (st["outcome"].get("plan") or st.get("plan") or {}).get("steps", [])]


# ------------------------------------------------------------------ unit
COLS = [{"name": n, "dtype": "x", "semantic_type": t, "unique": u, "null_rate": 0.0} for n, t, u in
        [("Customer_ID", "identifier", 700), ("Region", "categorical", 4), ("Tenure_Months", "numeric", 71),
         ("Monthly_Charges", "numeric", 500), ("Churn", "categorical", 2)]]


def test_rule_planner_examples() -> None:
    ctx = Context(COLS, 700)
    assert [s["tool"] for s in rule_plan("幫我分析這份資料", ctx)["steps"]] == ["inspect_dataset", "run_eda"]
    p = rule_plan("用 Tenure_Months 和 Region 預測 Churn，用隨機森林", ctx)
    assert p["steps"][0]["args"] == {"task_type": "classification", "target": "Churn", "model_id": "random_forest_clf", "features": ["Tenure_Months", "Region"]}
    assert rule_plan("比較剛剛兩次", ctx)["clarification"]
    ctx2 = Context(COLS, 700, task={"type": "classification", "target": "Churn"}, experiment_ids=["e1", "e2"])
    assert rule_plan("比較剛剛兩次", ctx2)["steps"][0]["args"] == {"experiment_ids": ["e1", "e2"]}
    assert rule_plan("換成 Logistic Regression，其他條件一樣", ctx2)["steps"][0]["tool"] == "clone_experiment"


def test_plan_validation_fixes_case_and_rejects_unknowns() -> None:
    plan, errs = normalize_and_validate({"intent": "ml", "steps": [
        {"tool": "train_model", "args": {"task_type": "classification", "model_id": "random_forest_clf", "target": "churn"}},
        {"tool": "drop_database", "args": {}},
        {"tool": "train_model", "args": {"task_type": "regression", "model_id": "kmeans", "target": "Churn"}},
    ]}, Context(COLS, 700))
    assert plan["steps"][0]["args"]["target"] == "Churn"
    assert any("unknown tool" in e for e in errs) and any("is for clustering" in e for e in errs)


def test_groundedness_score() -> None:
    results = [{"summary": {"p_value": 0.0312, "r": 0.4567, "row_count": 1234}}]
    assert groundedness("r = 0.457，p = 0.031，共 1,234 列", results)["score"] == 1.0
    assert groundedness("準確率 0.987", results)["score"] == 0.0


# ------------------------------------------------------------------ rule mode, end to end
def test_multi_turn_flow_rule_mode_with_approvals(client, churn_ds) -> None:  # type: ignore[no-untyped-def]
    conv = new_conv(client, churn_ds)
    st = say(client, conv, "幫我分析這份資料")
    assert st["status"] == "completed" and tools_of(st) == [("inspect_dataset", "completed"), ("run_eda", "completed")]
    assert any(a["type"] == "chart" for a in st["outcome"]["artifacts"])

    st = say(client, conv, "我想預測 Churn，用 Random Forest 訓練")
    assert st["status"] == "waiting_approval" and st["pending_approval"]["tool"] == "train_model"
    busy = client.post(f"/api/v1/conversations/{conv}/messages", json={"content": "hello"})
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "RUN_IN_PROGRESS"
    client.post(f"/api/v1/agent-runs/{st['id']}/approve", json={"approved": True})
    st = wait(client, st["id"], until=("completed", "failed"))
    exp_a = next(a["experiment_id"] for a in st["outcome"]["artifacts"] if a["type"] == "experiment")
    exp = client.get(f"/api/v1/experiments/{exp_a}").json()["data"]
    assert exp["status"] == "completed" and "Customer_ID" not in exp["config"]["features"]

    st = say(client, conv, "換成 Logistic Regression，其他條件一樣", approve=True)
    exp_b = next(a["experiment_id"] for a in st["outcome"]["artifacts"] if a["type"] == "experiment")
    a, b = (client.get(f"/api/v1/experiments/{x}").json()["data"] for x in (exp_a, exp_b))
    assert b["model_id"] == "logistic_regression"
    assert (a["config"]["split"], a["config"]["seed"], a["config"]["features"]) == (b["config"]["split"], b["config"]["seed"], b["config"]["features"])

    st = say(client, conv, "比較剛剛兩次")
    assert tools_of(st) == [("compare_experiments", "completed")]
    assert st["outcome"]["text"] and "（目前沒有連上語言模型" in st["outcome"]["text"]

    run = client.get(f"/api/v1/agent-runs/{st['id']}").json()["data"]
    assert run["tool_calls"][0]["tool"] == "compare_experiments" and run["tool_calls"][0]["status"] == "completed"

    # Context survives a restart (SQLite checkpointer): the new runtime still knows both experiments.
    from app.agents.runtime import reset_runtime

    reset_runtime()
    st = say(client, conv, "比較剛剛兩次")
    assert tools_of(st) == [("compare_experiments", "completed")]


def test_reject_and_cancel(client, churn_ds) -> None:  # type: ignore[no-untyped-def]
    conv = new_conv(client, churn_ds)
    before = len(client.get("/api/v1/experiments", params={"dataset_id": churn_ds}).json()["data"])
    st = say(client, conv, "用 Random Forest 預測 Churn", approve=False)
    assert st["status"] == "completed" and tools_of(st) == [("train_model", "rejected")]
    assert "拒絕" in st["outcome"]["text"]
    assert len(client.get("/api/v1/experiments", params={"dataset_id": churn_ds}).json()["data"]) == before

    r = client.post(f"/api/v1/conversations/{conv}/messages", json={"content": "用 Random Forest 預測 Churn"}).json()["data"]
    wait(client, r["agent_run_id"])
    client.post(f"/api/v1/agent-runs/{r['agent_run_id']}/cancel")
    st = wait(client, r["agent_run_id"], until=("completed", "failed", "cancelled"))
    assert st["status"] == "cancelled"


def test_sse_stream_order_and_resume(client, churn_ds) -> None:  # type: ignore[no-untyped-def]
    conv = new_conv(client, churn_ds)
    st = say(client, conv, "select Region, count(*) as n from data group by 1 order by n desc")
    assert tools_of(st) == [("execute_sql", "completed")]
    with client.stream("GET", f"/api/v1/agent-runs/{st['id']}/events") as r:
        body = "".join(r.iter_text())
    ids = [int(x) for x in re.findall(r"^id: (\d+)$", body, re.M)]
    names = re.findall(r"^event: (\w+)$", body, re.M)
    assert ids == sorted(ids) and len(ids) == len(set(ids)) and ids[0] == 1
    assert names[0] == "run_started" and "tool_completed" in names and names[-1] == "stream_end"
    with client.stream("GET", f"/api/v1/agent-runs/{st['id']}/events", headers={"Last-Event-ID": str(ids[-2])}) as r:
        resumed = [int(x) for x in re.findall(r"^id: (\d+)$", "".join(r.iter_text()), re.M)]
    assert resumed == [ids[-1]]


# ------------------------------------------------------------------ LLM mode (scripted)
def _user_text(messages: list[dict[str, str]]) -> str:
    m = re.search(r"User message:\n<data>\n(.*?)\n</data>", messages[1]["content"], re.S)
    return m.group(1) if m else ""


def test_llm_plan_repair_and_query_data(client, churn_ds) -> None:  # type: ignore[no-untyped-def]
    """Analyst path: an invalid LLM plan is repaired once; query_data uses the SQL engineer, which repairs its own SQL."""
    def responder(purpose: str, messages: list[dict[str, str]]) -> str | None:
        if purpose == "PLANNER":
            if len(messages) > 2:  # repair round
                return json.dumps({"intent": "sql", "goal": "churn by region", "steps": [
                    {"tool": "query_data", "args": {"question": "churn rate by Region"}, "purpose": "aggregate"}]})
            return json.dumps({"intent": "sql", "steps": [{"tool": "run_eda", "args": {"target": "churn_flag"}}]})  # invalid column
        if purpose == "SQL_WRITER":
            if "Attempt 1 failed" in messages[1]["content"]:
                return json.dumps({"sql": "SELECT Region, AVG(CASE WHEN Churn = 'Yes' THEN 1 ELSE 0 END) AS churn_rate FROM data GROUP BY Region ORDER BY churn_rate DESC"})
            return json.dumps({"sql": "SELECT region_name, COUNT(*) FROM data GROUP BY 1"})  # wrong column
        if purpose == "RESPONDER":
            return "各區流失率已計算完成，請看下方表格。"
        return None

    llm = ScriptedLLM(responder)
    set_llm_override(llm)
    conv = new_conv(client, churn_ds)
    st = say(client, conv, "幫我分析一下流失的情況，按地區整理")
    assert st["status"] == "completed", st
    assert st["outcome"]["plan"]["source"] == "llm_repaired" and st["outcome"]["agent"] == "analyst"
    assert tools_of(st) == [("query_data", "completed")]
    table = next(a for a in st["outcome"]["artifacts"] if a["type"] == "table")
    assert table["row_count"] == 4 and "churn_rate" in [c["name"] for c in table["columns"]]
    assert st["outcome"]["text"] == "各區流失率已計算完成，請看下方表格。"
    run = client.get(f"/api/v1/agent-runs/{st['id']}").json()["data"]
    assert [c["node"] for c in run["llm_calls"]] == ["supervisor", "planner", "planner_repair", "sql_subagent", "sql_subagent", "responder"]
    events = client.get(f"/api/v1/agent-runs/{st['id']}/events.json").json()["data"]["events"]
    assert "".join(e["payload"]["delta"] for e in events if e["event"] == "message_delta") == st["outcome"]["text"]
    planner_prompt = next(c for c in llm.calls if c[0] == "PLANNER")[1][1]["content"]
    assert "<data>\n幫我分析一下流失的情況，按地區整理\n</data>" in planner_prompt  # user text only inside a <data> block


def test_sql_engineer_answers_and_repairs(client, churn_ds) -> None:  # type: ignore[no-untyped-def]
    """A direct data question goes to the SQL engineer: write → EXPLAIN catches the bad column → repaired → answered."""
    def responder(purpose: str, messages: list[dict[str, str]]) -> str | None:
        if purpose == "SQL_WRITER":
            if "Attempt 1 failed" in messages[1]["content"]:
                return json.dumps({"sql": "SELECT Region, AVG(CASE WHEN Churn = 'Yes' THEN 1 ELSE 0 END) AS churn_rate FROM data GROUP BY Region"})
            return json.dumps({"sql": "SELECT region_name, COUNT(*) FROM data GROUP BY 1"})
        if purpose == "SQL_ANSWER":
            return "各地區流失率不同，詳見表格。"
        return None

    set_llm_override(ScriptedLLM(responder))
    st = say(client, new_conv(client, churn_ds), "各地區的流失率是多少？")
    assert st["status"] == "completed" and st["outcome"]["agent"] == "sql"
    assert tools_of(st) == [("execute_sql", "completed")]  # the failed draft never ran: EXPLAIN rejected it first
    assert st["outcome"]["text"].startswith("各地區流失率不同")
    assert "第 2 次嘗試才成功" in st["outcome"]["text"]
    draft = st["outcome"]["code_drafts"][0]
    assert draft["language"] == "sql" and "churn_rate" in draft["code"] and draft["run"] is True
    events = [e["event"] for e in client.get(f"/api/v1/agent-runs/{st['id']}/events.json").json()["data"]["events"]]
    assert "agent_selected" in events and "code_draft" in events and "review_completed" in events


def test_llm_garbage_falls_back_to_rules(client, churn_ds) -> None:  # type: ignore[no-untyped-def]
    set_llm_override(ScriptedLLM(lambda p, m: "Sure! Here is my plan: do some analysis." if p == "PLANNER" else None))
    conv = new_conv(client, churn_ds)
    st = say(client, conv, "幫我分析這份資料")
    assert st["status"] == "completed"
    assert st["outcome"]["plan"]["source"] == "rules_fallback"
    assert tools_of(st) == [("inspect_dataset", "completed"), ("run_eda", "completed")]


def test_agent_status_endpoint(client) -> None:  # type: ignore[no-untyped-def]
    d = client.get("/api/v1/agent/status").json()["data"]
    assert d["enabled"] and {"apply_cleaning", "train_model", "clone_experiment", "create_feature_set", "save_python_version"} == {
        t["name"] for t in d["tools"] if t["requires_approval"]}
    assert {a["agent"] for a in d["agents"]} == {"guide", "analyst", "stats", "sql", "python", "ml"}


def test_progress_timeline_events(client, churn_ds) -> None:  # type: ignore[no-untyped-def]
    """Every LangGraph node reports start / finish with a duration; approvals show as 'waiting'."""
    conv = new_conv(client, churn_ds)
    st = say(client, conv, "幫我分析這份資料")
    tl = client.get(f"/api/v1/agent-runs/{st['id']}").json()["data"]["timeline"]
    nodes = [r["node"] for r in tl]
    assert nodes[:3] == ["load_context", "supervisor", "plan"] and nodes[-4:] == ["reflect", "compose", "reviewer", "finalize"]
    assert nodes.count("execute") == 2  # inspect_dataset + run_eda, one row per tool
    assert all(r["status"] == "completed" and isinstance(r["duration_ms"], int) and r["label"] for r in tl)
    assert "計畫已建立：2 個步驟" in next(r["detail"] for r in tl if r["node"] == "plan")

    st = say(client, conv, "我想預測 Churn，用 Random Forest 訓練")
    tl = client.get(f"/api/v1/agent-runs/{st['id']}").json()["data"]["timeline"]
    assert tl[-1]["node"] == "approval" and tl[-1]["status"] == "waiting"
    client.post(f"/api/v1/agent-runs/{st['id']}/approve", json={"approved": False})
    wait(client, st["id"], until=("completed", "failed"))
    events = client.get(f"/api/v1/agent-runs/{st['id']}/events.json").json()["data"]["events"]
    started = [e["payload"]["span_id"] for e in events if e["event"] == "node_started"]
    finished = [e["payload"]["span_id"] for e in events if e["event"] == "node_completed"]
    assert started and sorted(started) == sorted(finished)  # every span is closed, also across the interrupt


def test_same_error_twice_stops_replanning(client, churn_ds) -> None:  # type: ignore[no-untyped-def]
    """Evaluation Q10: the planner repeated the same wrong call on every retry; stop after it repeats once."""
    plan = json.dumps({"intent": "cleaning", "steps": [{"tool": "preview_cleaning", "args": {
        "method": "fill_missing", "params": {"columns": ["Monthly_Charges"], "strategy": "magic"}}}]})
    llm = ScriptedLLM(lambda p, m: plan if p == "PLANNER" else ("無法完成。" if p == "RESPONDER" else None))
    set_llm_override(llm)
    st = say(client, new_conv(client, churn_ds), "用 magic 補 Monthly_Charges 的缺失值")
    assert st["status"] == "completed"
    planner_calls = [c for c in llm.calls if c[0] == "PLANNER"]
    assert len(planner_calls) == 2  # first plan + one revision, then stop (no third identical attempt)
    assert "同一個錯誤重試後仍然發生" in " ".join(st["outcome"]["reflection"]["must_mention"])
