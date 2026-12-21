"""Fixes from agent evaluation round 2 (docs/practical_test/agent-eval.md, scripts/agent_eval.py)."""
from __future__ import annotations

from app.agents.graph import explain_error
from app.agents.planning import Context, intent_hint, mentioned_columns, rule_plan
from app.agents.supervisor import route_rules

COLS = ["listing_id", "district", "room_type", "area", "rooms", "floor", "building_age", "has_elevator", "distance_to_mrt_m",
        "pet_allowed", "monthly_rent", "rent_per_ping"]


def test_chinese_words_find_english_columns() -> None:
    assert mentioned_columns("各行政區的租金有沒有顯著差異？", COLS) == ["district", "monthly_rent"]  # not rent_per_ping
    assert mentioned_columns("有電梯的房子租金比較高嗎？", COLS) == ["has_elevator", "monthly_rent"]
    assert mentioned_columns("坪數和屋齡有相關嗎", COLS) == ["area", "building_age"]
    assert mentioned_columns("monthly_rent 和 area 有相關嗎", COLS) == ["monthly_rent", "area"]  # explicit names still win


def test_comparative_question_is_a_test_not_an_experiment_comparison() -> None:
    q = "有電梯的房子租金比較高嗎？"
    assert intent_hint(q) == "statistics" and route_rules(q)[0] == "stats"
    assert route_rules("各行政區的租金有沒有顯著差異？")[0] == "stats"
    assert route_rules("這兩個模型哪個比較好")[0] != "stats"


def test_switch_model_then_compare() -> None:
    ctx = Context(columns=[{"name": c, "semantic_type": "numeric"} for c in COLS], row_count=100,
                  task={"type": "regression", "target": "monthly_rent"}, experiment_ids=["exp_rf"])
    plan = rule_plan("換成 Ridge 再跑一次，跟剛剛比較", ctx)
    assert [s["tool"] for s in plan["steps"]] == ["clone_experiment", "compare_experiments"]
    assert plan["steps"][0]["args"]["model_id"] == "ridge" and plan["steps"][1]["args"]["experiment_ids"] == ["previous", "last"]


def test_failed_step_is_explained_in_chinese() -> None:
    msg = explain_error("INVALID_STRATEGY: 'median' requires a numeric column; 'building_age' is not")
    assert "building_age" in msg and "轉成數字" in msg
