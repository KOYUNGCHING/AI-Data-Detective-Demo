"""Quality checks added after the taipei_rentals walkthrough (docs/practical_test)."""
import pandas as pd

from app.data_engine.profiling import profile_dataframe


def _checks(df: pd.DataFrame) -> dict[tuple[str, str | None], dict]:
    return {(i["check"], i["column"]): i for i in profile_dataframe(df)["quality_issues"]}


def test_duplicate_ids() -> None:
    df = pd.DataFrame({"listing_id": [f"R{i}" for i in range(60)] + ["R1", "R2"], "rent": range(62)})
    assert _checks(df)[("duplicate_ids", "listing_id")]["details"]["count"] == 2


def test_boolean_spellings_ignore_missing_tokens() -> None:
    vals = ["Y", "yes", "1", "是", "True", "N", "no", "0", "否", "False", "-"] * 10
    c = _checks(pd.DataFrame({"pet": vals}))
    assert ("boolean_like", "pet") in c
    assert "-" not in c[("boolean_like", "pet")]["details"]["spellings"]


def test_plain_yes_no_is_not_flagged() -> None:
    assert ("boolean_like", "churn") not in _checks(pd.DataFrame({"churn": ["Yes", "No"] * 50}))


def test_numbers_with_units() -> None:
    vals = ["25", "12.5", "30坪", "82.6 m2", "9.8", "14"] * 20
    units = _checks(pd.DataFrame({"area": vals}))[("numbers_with_units", "area")]["details"]["units"]
    assert set(units) == {"坪", "m2"}


def test_dates_mixed_and_ambiguous() -> None:
    vals = ["2024-03-05", "2024/3/6", "05-03-2024", "25-03-2024"] * 10
    c = _checks(pd.DataFrame({"listed_date": vals}))
    assert ("mixed_date_formats", "listed_date") in c
    amb = c[("ambiguous_dates", "listed_date")]["details"]
    assert amb["ambiguous"] == 10 and amb["day_first_evidence"] == 10


def test_low_cardinality_ints_skip_iqr() -> None:
    df = pd.DataFrame({"rooms": [1] * 80 + [2, 3, 4] * 7, "price": list(range(100)) + [10_000]})
    c = _checks(df)
    assert ("potential_outliers", "rooms") not in c
    assert ("potential_outliers", "price") in c


def test_category_aliases() -> None:
    vals = ["大安區", "大安", "信義區", "信義", "中山區"] * 10
    ex = _checks(pd.DataFrame({"district": vals}))[("possible_aliases", "district")]["details"]["examples"]
    assert ex["大安"] == ["大安", "大安區"] and "中山" not in ex


def test_extract_number_converts_units() -> None:
    from app.data_engine.cleaning import run_operation

    df = pd.DataFrame({"area": ["25", "30坪", "82.6 m2", "-", "10 ft2", None]})
    out, info = run_operation(df, "extract_number", {"column": "area", "units": {"m2": 0.3025, "坪": 1}})
    vals = out["area"].tolist()
    assert vals[0] == 25 and vals[1] == 30 and abs(vals[2] - 24.9865) < 1e-3
    assert pd.isna(vals[3]) and pd.isna(vals[4]) and pd.isna(vals[5])
    assert info["details"]["unknown_units"] == {"ft2": 1}
