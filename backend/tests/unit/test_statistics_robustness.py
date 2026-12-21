import numpy as np
import pandas as pd

from app.data_engine.statistics import TESTS, _welch_anova


def test_welch_anova_matches_statsmodels() -> None:
    from statsmodels.stats.oneway import anova_oneway

    rng = np.random.default_rng(1)
    g = [pd.Series(rng.normal(0, 1, 40)), pd.Series(rng.normal(0.5, 3, 25)), pd.Series(rng.normal(0.2, 0.5, 60))]
    f, df1, df2, p = _welch_anova(g)
    ref = anova_oneway([x.values for x in g], use_var="unequal")
    assert np.isclose(f, ref.statistic) and np.isclose(p, ref.pvalue) and np.isclose(df2, ref.df[1])


def test_anova_adds_alternatives_when_variances_differ() -> None:
    rng = np.random.default_rng(2)
    df = pd.DataFrame({"v": np.r_[rng.normal(0, 1, 50), rng.normal(0, 5, 50)], "g": ["a"] * 50 + ["b"] * 50})
    res = TESTS["anova"]["fn"](df, {"value_column": "v", "group_column": "g"})
    assert [a["name"] for a in res["alternatives"]] == ["Welch's ANOVA", "Kruskal-Wallis"]


def test_non_normal_large_sample_is_a_caution_not_a_pass() -> None:
    rng = np.random.default_rng(3)
    df = pd.DataFrame({"v": np.r_[rng.exponential(1, 200), rng.exponential(2, 200)], "g": ["x"] * 200 + ["y"] * 200})
    res = TESTS["welch"]["fn"](df, {"value_column": "v", "group_column": "g"})
    normal = [a for a in res["assumptions"] if a["name"].startswith("Normality")]
    assert all(a["passed"] is None and a["warning"] for a in normal)
