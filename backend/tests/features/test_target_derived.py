"""A column computed from the target (rent_per_ping = rent / area) must be caught, even though
it barely correlates with the target on its own; the raw driver (area) must not be blamed."""
import numpy as np
import pandas as pd

from app.data_engine.leakage import target_reconstruction


def _frame(n: int = 500) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    area = rng.uniform(5, 40, n)
    floor = rng.integers(1, 20, n).astype(float)
    rent = area * 1200 + rng.normal(0, 3000, n)
    return pd.DataFrame({"area": area, "floor": floor, "monthly_rent": rent, "rent_per_ping": rent / area})


def test_derived_column_is_blamed_not_its_partner() -> None:
    df = _frame()
    hits = target_reconstruction(df, ["area", "floor", "rent_per_ping"], "monthly_rent")
    assert [h["column"] for h in hits] == ["rent_per_ping"]
    assert hits[0]["other"] == "area" and hits[0]["r"] > 0.99


def test_clean_features_pass() -> None:
    df = _frame().drop(columns=["rent_per_ping"])
    assert target_reconstruction(df, ["area", "floor"], "monthly_rent") == []


def test_only_reports_columns_in_use() -> None:
    assert target_reconstruction(_frame(), ["area", "floor"], "monthly_rent") == []
