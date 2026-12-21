"""Classification counterpart of test_target_derived: post-outcome / label-derived columns."""
import numpy as np
import pandas as pd

from app.data_engine.leakage import target_separation


def _frame(n: int = 600) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    tenure = rng.integers(1, 72, n).astype(float)
    charges = rng.uniform(20, 120, n)
    churn = np.where(rng.random(n) < 1 / (1 + np.exp((tenure - 24) / 10)), "Yes", "No")
    sign = np.where(churn == "Yes", 1.0, -1.0)
    return pd.DataFrame({
        "tenure": tenure, "charges": charges, "total": tenure * charges,
        "days_since_cancel": np.where(churn == "Yes", rng.uniform(1, 30, n), 0.0),  # post-outcome
        "refund_per_charge": sign * rng.uniform(5, 50, n),                          # signed by the label
        "net": sign * rng.uniform(5, 50, n) * charges,                              # signed by the label
        "churn": churn,
    })


def test_post_outcome_columns_flagged() -> None:
    hits = {h["column"] for h in target_separation(_frame(), ["tenure", "charges", "days_since_cancel", "net"], "churn")}
    assert hits == {"days_since_cancel", "net"}


def test_innocent_columns_not_blamed_through_a_leaky_partner() -> None:
    assert target_separation(_frame(), ["tenure", "charges", "total"], "churn") == []


def test_derived_ratio_flagged_and_its_partner_spared() -> None:
    df = _frame()
    df["churn_ratio"] = df["refund_per_charge"] / df["charges"]
    df = df.drop(columns=["refund_per_charge", "net", "days_since_cancel"])
    hits = target_separation(df, ["tenure", "charges", "churn_ratio"], "churn")
    assert [h["column"] for h in hits] == ["churn_ratio"]


def test_needs_binary_target() -> None:
    df = _frame().assign(churn=lambda d: np.where(d["tenure"] > 40, "a", np.where(d["tenure"] > 20, "b", "c")))
    assert target_separation(df, ["tenure"], "churn") == []
