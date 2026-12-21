"""Generate synthetic demo datasets (SRS §39). Run: python data/samples/generate_samples.py"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).parent
rng = np.random.default_rng(7)


def customer_churn(n: int = 3000) -> pd.DataFrame:
    tenure = rng.integers(1, 72, n)
    monthly = np.round(rng.normal(70, 25, n).clip(15, 150), 2)
    contract = rng.choice(["Month-to-month", "One year", "Two year"], n, p=[0.55, 0.25, 0.20])
    support_calls = rng.poisson(1.5, n)
    region = rng.choice(["North", "South", "East", "West"], n)
    logit = -1.2 - 0.04 * tenure + 0.015 * monthly + 0.35 * support_calls + np.where(contract == "Month-to-month", 1.2, -0.6)
    churn = rng.random(n) < 1 / (1 + np.exp(-logit))
    df = pd.DataFrame({
        "Customer_ID": np.arange(100001, 100001 + n), "Region": region, "Contract": contract, "Tenure_Months": tenure,
        "Monthly_Charges": monthly, "Total_Charges": np.round(tenure * monthly * rng.normal(1, 0.03, n), 2),
        "Support_Calls": support_calls, "Signup_Date": pd.Timestamp("2020-01-01") + pd.to_timedelta(rng.integers(0, 1800, n), unit="D"),
        "Churn": np.where(churn, "Yes", "No"),
    })
    df.loc[rng.choice(n, 120, replace=False), "Monthly_Charges"] = np.nan
    return df


def sales_transactions(n: int = 5000) -> pd.DataFrame:
    dates = pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.integers(0, 600, n), unit="D")
    product = rng.choice(["Laptop", "Phone", "Tablet", "Monitor", "Headset"], n, p=[0.2, 0.3, 0.15, 0.15, 0.2])
    base = pd.Series(product).map({"Laptop": 1200, "Phone": 800, "Tablet": 500, "Monitor": 300, "Headset": 90}).to_numpy()
    qty = rng.integers(1, 6, n)
    season = 1 + 0.25 * np.sin(2 * np.pi * dates.day_of_year.to_numpy() / 365)
    revenue = np.round(base * qty * season * rng.normal(1, 0.08, n), 2)
    revenue[rng.choice(n, 15, replace=False)] *= 12  # injected anomalies
    return pd.DataFrame({
        "Order_ID": [f"SO-{i:06d}" for i in range(n)], "Order_Date": dates, "Store": rng.choice(["Taipei", "Taichung", "Kaohsiung", "Tainan"], n),
        "Product": product, "Quantity": qty, "Unit_Price": base, "Revenue": revenue, "Discount": np.round(rng.choice([0, 0.05, 0.1, 0.2], n), 2),
    }).sort_values("Order_Date").reset_index(drop=True)


def dirty_dataset(n: int = 400) -> pd.DataFrame:
    df = pd.DataFrame({
        "id": np.arange(1, n + 1),
        "city": rng.choice(["Taipei", "taipei", " Taipei", "TAIPEI", "Tainan", "tainan ", "Kaohsiung"], n),
        "age": rng.integers(18, 80, n).astype(object),
        "income": np.round(rng.lognormal(10.5, 0.5, n), 0),
        "joined": pd.Series(pd.date_range("2021-01-01", periods=n, freq="D").strftime("%Y-%m-%d")),
        "score": rng.normal(60, 15, n).round(1),
        "constant_col": "same",
    })
    df.loc[rng.choice(n, 25, replace=False), "age"] = "N/A"
    df.loc[rng.choice(n, 10, replace=False), "age"] = "-"
    df.loc[rng.choice(n, 8, replace=False), "joined"] = "not a date"
    df.loc[rng.choice(n, 30, replace=False), "income"] = np.nan
    df.loc[rng.choice(n, 5, replace=False), "score"] = 999.0
    return pd.concat([df, df.sample(12, random_state=1)], ignore_index=True)


if __name__ == "__main__":
    customer_churn().to_csv(OUT / "customer_churn.csv", index=False)
    sales_transactions().to_csv(OUT / "sales_transactions.csv", index=False)
    dirty_dataset().to_csv(OUT / "dirty_dataset.csv", index=False)
    print("wrote samples to", OUT)
