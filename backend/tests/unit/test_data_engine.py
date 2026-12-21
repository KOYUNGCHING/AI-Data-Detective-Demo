from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.core.errors import AppError
from app.data_engine import cleaning, loader, statistics
from app.data_engine.eda import run_eda
from app.data_engine.profiling import infer_semantic_type, profile_dataframe


# ---------------------------------------------------------------- loader
def test_detect_format_rejects_mismatch() -> None:
    with pytest.raises(AppError) as e:
        loader.detect_format("x.parquet", b"a,b\n1,2")
    assert e.value.code == "FORMAT_MISMATCH"
    with pytest.raises(AppError):
        loader.detect_format("x.exe", b"MZ")
    assert loader.detect_format("x.csv", b"a,b\n1,2") == "csv"


def test_load_csv_sniffs_delimiter_and_encoding() -> None:
    raw = "名稱;數量\n蘋果;3\n香蕉;5\n".encode("cp950")
    df, opts = loader.load_bytes(raw, "csv", loader.LoadOptions())
    assert list(df.columns) == ["名稱", "數量"]
    assert opts["delimiter"] == ";"
    assert df["數量"].sum() == 8


def test_empty_file_rejected() -> None:
    with pytest.raises(AppError) as e:
        loader.load_bytes(b"", "csv", loader.LoadOptions())
    assert e.value.code == "EMPTY_FILE"


def test_duplicate_and_blank_columns_are_renamed() -> None:
    df, _ = loader.load_bytes(b"a,a,\n1,2,3\n", "csv", loader.LoadOptions())
    assert len(set(df.columns)) == 3


# ---------------------------------------------------------------- profiling
def test_integer_id_is_identifier_not_numeric() -> None:
    s = pd.Series(range(1000, 1200))
    assert infer_semantic_type("Customer_ID", s) == "identifier"
    assert infer_semantic_type("amount", pd.Series(np.random.default_rng(0).normal(size=200))) == "numeric"


def test_profile_detects_quality_issues(samples) -> None:  # type: ignore[no-untyped-def]
    df = samples.dirty_dataset()
    prof = profile_dataframe(df)
    checks = {i["check"] for i in prof["quality_issues"]}
    assert {"duplicates", "missing", "constant", "inconsistent_categories", "invalid_types"} <= checks
    by = {c["name"]: c for c in prof["columns"]}
    assert by["id"]["semantic_type"] == "identifier"


def test_semantic_override_is_respected() -> None:
    df = pd.DataFrame({"zip": [100, 200, 300, 400] * 20})
    prof = profile_dataframe(df, {"zip": "categorical"})
    assert prof["columns"][0]["semantic_type"] == "categorical"
    assert prof["columns"][0]["semantic_overridden"]


# ---------------------------------------------------------------- cleaning
def test_missing_tokens_do_not_touch_zero() -> None:
    df = pd.DataFrame({"a": ["1", "0", "N/A", "-"], "b": [0, 0, 1, 2]})
    out, s = cleaning.run_operation(df, "replace_missing_tokens", {"tokens": ["N/A", "-"]})
    assert out["a"].isna().sum() == 2
    assert out["b"].isna().sum() == 0
    assert s["affected_rows"] == 2


def test_fill_missing_median_and_grouped_ffill() -> None:
    df = pd.DataFrame({"g": ["a", "a", "b", "b"], "t": [1, 2, 1, 2], "v": [1.0, np.nan, np.nan, 4.0]})
    out, _ = cleaning.run_operation(df, "fill_missing", {"columns": ["v"], "strategy": "ffill", "group_by": "g", "order_by": "t"})
    assert out["v"].tolist()[:2] == [1.0, 1.0]
    assert np.isnan(out["v"].iloc[2])  # no leakage across groups
    out2, _ = cleaning.run_operation(df, "fill_missing", {"columns": ["v"], "strategy": "median"})
    assert out2["v"].isna().sum() == 0


def test_outliers_flag_by_default_and_remove_is_high_impact() -> None:
    df = pd.DataFrame({"x": [1, 2, 3, 2, 1, 2, 3, 100.0]})
    out, s = cleaning.run_operation(df, "flag_outliers", {"column": "x"})
    assert len(out) == len(df) and out["x__outlier"].sum() == 1
    out2, s2 = cleaning.run_operation(df, "flag_outliers", {"column": "x", "action": "remove"})
    assert len(out2) == 7 and s2["high_impact"]


def test_standardize_categories_suggestion() -> None:
    s = pd.Series(["Taipei", "Taipei", "taipei", " Taipei", "Tainan"])
    mapping = cleaning.suggest_category_mapping(s)
    assert mapping == {"taipei": "Taipei", " Taipei": "Taipei"}


def test_unknown_column_errors() -> None:
    with pytest.raises(AppError) as e:
        cleaning.run_operation(pd.DataFrame({"a": [1]}), "drop_columns", {"columns": ["zz"]})
    assert e.value.code == "COLUMN_NOT_FOUND"


# ---------------------------------------------------------------- stats
def test_welch_reports_required_fields() -> None:
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"g": ["a"] * 50 + ["b"] * 50, "v": np.r_[rng.normal(0, 1, 50), rng.normal(1, 2, 50)]})
    r = statistics.run_test(df, "welch", {"value_column": "v", "group_column": "g"})
    for k in ("method", "variables", "sample_size", "assumptions", "test_statistic", "p_value", "effect_size", "confidence_interval", "interpretation", "limitations"):
        assert k in r
    assert r["p_value"] < 0.05


def test_nonsignificant_wording_is_careful() -> None:
    rng = np.random.default_rng(2)
    df = pd.DataFrame({"x": rng.normal(size=30), "y": rng.normal(size=30)})
    r = statistics.run_test(df, "pearson", {"x": "x", "y": "y"})
    text = (r["interpretation_en"] + " ".join(r["limitations_en"])).lower()
    assert "causation" in text
    zh = r["interpretation"] + "".join(r["limitations"])
    assert "不能證明因果" in zh  # shown to users in Traditional Chinese (spec §95 R-02)
    if r["p_value"] >= 0.05:
        assert "does not show that there is no effect" in r["interpretation_en"]
        assert "不代表沒有差異或沒有效果" in r["interpretation"]


def test_chi_square_and_regression() -> None:
    rng = np.random.default_rng(3)
    df = pd.DataFrame({"a": rng.choice(["x", "y"], 200), "b": rng.choice(["p", "q", "r"], 200), "x1": rng.normal(size=200)})
    df["y"] = 2 * df["x1"] + rng.normal(size=200)
    assert statistics.run_test(df, "chi_square", {"x": "a", "y": "b"})["effect_size"]["name"] == "Cramér's V"
    reg = statistics.run_test(df, "linear_regression", {"y": "y", "x": ["x1"]})
    assert reg["effect_size"]["value"] > 0.6


# ---------------------------------------------------------------- eda
def test_eda_skips_identifiers_and_caps_charts(samples) -> None:  # type: ignore[no-untyped-def]
    df = samples.customer_churn(500)
    r = run_eda(df, target="Churn", max_charts=5)
    assert len(r["charts"]) <= 5
    assert r["semantic_types"]["Customer_ID"] == "identifier"
    assert "Customer_ID" not in r["univariate"]


def test_csv_encoding_detection_with_multibyte_cut_at_sample_boundary() -> None:
    rows = "名稱,數量\n" + "".join(f"蘋果{i},{i}\n" for i in range(60_000))
    raw = rows.encode("cp950")
    df, opts = loader.load_bytes(raw, "csv", loader.LoadOptions())
    assert opts["encoding"] in ("cp950", "big5") and len(df) == 60_000


def test_statistics_text_is_traditional_chinese() -> None:
    import re

    rng = np.random.default_rng(4)
    df = pd.DataFrame({"g": rng.choice(["a", "b", "c"], 300), "v": rng.normal(size=300), "w": rng.normal(size=300),
                       "c2": rng.choice(["x", "y"], 300)})
    df.loc[df["g"] == "a", "v"] += 1
    english = re.compile(r"(?:\b[A-Za-z][A-Za-z'-]*[ ,]+){5,}[A-Za-z]+")
    for test, params in [("anova", {"value_column": "v", "group_column": "g"}), ("welch_anova", {"value_column": "v", "group_column": "g"}),
                         ("kruskal", {"value_column": "v", "group_column": "g"}), ("games_howell", {"value_column": "v", "group_column": "g"}),
                         ("pearson", {"x": "v", "y": "w"}), ("chi_square", {"x": "g", "y": "c2"}), ("welch", {"value_column": "v", "group_column": "c2"})]:
        r = statistics.run_test(df, test, params)
        shown = " ".join([r["interpretation"], *r["limitations"], *(a["name"] for a in r["assumptions"])])
        assert not english.search(shown), (test, english.search(shown).group(0))
        assert r["interpretation_en"] and r["interpretation"] != r["interpretation_en"]
