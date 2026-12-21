"""Phase 2 golden tests: every new method is cross-checked against scipy / statsmodels (spec §31)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scipy import stats as sps

from app.core.errors import AppError
from app.data_engine.statistics import run_test
from app.data_engine.stats_extra import adjust_pvalues, recommend


@pytest.fixture(scope="module")
def groups_df() -> pd.DataFrame:
    rng = np.random.default_rng(1)
    parts = [pd.DataFrame({"g": name, "v": rng.normal(mu, sd, n)}) for name, mu, sd, n in
             [("a", 10, 1, 40), ("b", 10.2, 1, 35), ("c", 12, 3, 50), ("d", 13, 4, 30)]]
    return pd.concat(parts, ignore_index=True)


def test_welch_anova_and_kruskal_match_references(groups_df) -> None:  # type: ignore[no-untyped-def]
    from statsmodels.stats.oneway import anova_oneway

    r = run_test(groups_df, "welch_anova", {"value_column": "v", "group_column": "g"})
    ref = anova_oneway(groups_df["v"], groups_df["g"], use_var="unequal")
    assert r["test_statistic"]["F"] == pytest.approx(ref.statistic, rel=1e-6) and r["p_value"] == pytest.approx(ref.pvalue, rel=1e-6)
    k = run_test(groups_df, "kruskal", {"value_column": "v", "group_column": "g"})
    h, p = sps.kruskal(*[x["v"] for _, x in groups_df.groupby("g")])
    assert k["test_statistic"]["H"] == pytest.approx(h) and k["p_value"] == pytest.approx(p)
    for res in (r, k):  # unified contract
        assert {"missing_handling", "reproducibility", "causal_caveat", "alpha", "charts"} <= set(res)
        assert res["charts"][0]["kind"] == "group_ci"


def test_tukey_matches_statsmodels(groups_df) -> None:  # type: ignore[no-untyped-def]
    from statsmodels.stats.multicomp import pairwise_tukeyhsd

    r = run_test(groups_df, "tukey_hsd", {"value_column": "v", "group_column": "g"})
    assert r["post_hoc"]["run"] and len(r["post_hoc"]["pairs"]) == 6
    ref = pairwise_tukeyhsd(groups_df["v"], groups_df["g"])
    ref_p = {(a, b): p for a, b, p in zip(ref.summary().data[1:] and [x[0] for x in ref.summary().data[1:]],
                                         [x[1] for x in ref.summary().data[1:]], ref.pvalues, strict=True)}
    for pr in r["post_hoc"]["pairs"]:
        assert pr["p_adj"] == pytest.approx(ref_p[(pr["a"], pr["b"])], abs=2e-3)
    assert any(c["kind"] == "posthoc_matrix" for c in r["charts"])


def test_games_howell_reference_value() -> None:
    # Two groups: Games-Howell reduces to Welch's t-test (q = |t|·√2, k = 2).
    rng = np.random.default_rng(3)
    df = pd.DataFrame({"g": ["x"] * 30 + ["y"] * 25 + ["z"] * 20,
                       "v": np.r_[rng.normal(0, 1, 30), rng.normal(1.5, 2, 25), rng.normal(0.2, 1, 20)]})
    r = run_test(df, "games_howell", {"value_column": "v", "group_column": "g"})
    assert r["post_hoc"]["run"]
    xy = next(p for p in r["post_hoc"]["pairs"] if {p["a"], p["b"]} == {"x", "y"})
    t = sps.ttest_ind(df.v[df.g == "x"], df.v[df.g == "y"], equal_var=False)
    q = abs(t.statistic) * np.sqrt(2)
    assert xy["p_adj"] == pytest.approx(sps.studentized_range.sf(q, 3, xy["df"]), rel=1e-9)
    assert xy["ci_lower"] < xy["diff"] < xy["ci_upper"]


def test_post_hoc_skipped_when_omnibus_not_significant() -> None:
    rng = np.random.default_rng(0)
    df = pd.DataFrame({"g": np.repeat(["a", "b", "c"], 30), "v": rng.normal(0, 1, 90)})
    for name in ("tukey_hsd", "games_howell", "dunn"):
        r = run_test(df, name, {"value_column": "v", "group_column": "g"})
        assert r["post_hoc"]["run"] is False and r["post_hoc"]["pairs"] == [] and "not run" in r["post_hoc"]["skipped_reason"]


def test_dunn_holm(groups_df) -> None:  # type: ignore[no-untyped-def]
    r = run_test(groups_df, "dunn", {"value_column": "v", "group_column": "g", "p_adjust": "holm"})
    pairs = r["post_hoc"]["pairs"]
    assert len(pairs) == 6
    assert [p["p_adj"] for p in pairs] == pytest.approx(adjust_pvalues([p["p_raw"] for p in pairs], "holm"))
    ab = next(p for p in pairs if {p["a"], p["b"]} == {"a", "b"})
    cd = next(p for p in pairs if {p["a"], p["b"]} == {"a", "d"})
    assert ab["p_adj"] > 0.05 and cd["p_adj"] < 0.05


def test_fisher_mcnemar_proportions() -> None:
    from statsmodels.stats.contingency_tables import mcnemar
    from statsmodels.stats.proportion import proportions_ztest

    df = pd.DataFrame({"x": ["t"] * 8 + ["c"] * 10, "y": ["yes"] * 7 + ["no"] * 1 + ["yes"] * 2 + ["no"] * 8})
    f = run_test(df, "fisher_exact", {"x": "x", "y": "y"})
    odds, p = sps.fisher_exact(pd.crosstab(df.x, df.y).to_numpy())
    assert f["p_value"] == pytest.approx(p) and f["effect_size"]["value"] == pytest.approx(odds)
    with pytest.raises(AppError):
        run_test(pd.DataFrame({"x": list("abc") * 4, "y": list("xy") * 6}), "fisher_exact", {"x": "x", "y": "y"})

    before = ["no"] * 20 + ["yes"] * 30 + ["no"] * 15 + ["yes"] * 5
    after = ["no"] * 20 + ["yes"] * 30 + ["yes"] * 15 + ["no"] * 5
    m = run_test(pd.DataFrame({"b": before, "a": after}), "mcnemar", {"x": "b", "y": "a", "success": "yes"})
    ref = mcnemar(np.array([[20, 15], [5, 30]]), exact=True)
    assert m["p_value"] == pytest.approx(ref.pvalue) and m["discordant"] == {"yes_to_no": 5, "no_to_yes": 15}

    one = run_test(pd.DataFrame({"r": ["y"] * 30 + ["n"] * 70}), "proportion_one", {"value_column": "r", "success": "y", "p0": 0.5})
    assert one["p_value"] == pytest.approx(sps.binomtest(30, 100, 0.5).pvalue)
    assert one["confidence_interval"]["lower"] < 0.3 < one["confidence_interval"]["upper"]
    two_df = pd.DataFrame({"r": ["y"] * 40 + ["n"] * 60 + ["y"] * 25 + ["n"] * 75, "g": ["A"] * 100 + ["B"] * 100})
    two = run_test(two_df, "proportion_two", {"value_column": "r", "group_column": "g", "success": "y"})
    z, p = proportions_ztest(np.array([40, 25]), np.array([100, 100]))
    assert two["p_value"] == pytest.approx(p) and two["test_statistic"] == pytest.approx(z)


def test_logistic_regression_matches_statsmodels() -> None:
    import statsmodels.api as sm

    rng = np.random.default_rng(5)
    n = 400
    x1 = rng.normal(0, 1, n)
    grp = rng.choice(["a", "b", "c"], n)
    logit = -0.5 + 1.2 * x1 + np.where(grp == "c", 0.8, 0)
    y = np.where(rng.random(n) < 1 / (1 + np.exp(-logit)), "yes", "no")
    df = pd.DataFrame({"y": y, "x1": x1, "grp": grp})
    r = run_test(df, "logistic_regression", {"y": "y", "x": ["x1", "grp"], "success": "yes"})
    X = sm.add_constant(pd.concat([df[["x1"]], pd.get_dummies(df.grp, prefix="grp", drop_first=True, dtype=float)], axis=1))
    ref = sm.Logit((df.y == "yes").astype(float), X).fit(disp=0)
    coefs = {c["term"]: c for c in r["coefficients"]}
    assert coefs["x1"]["odds_ratio"] == pytest.approx(np.exp(ref.params["x1"]), rel=1e-6)
    assert coefs["grp_c"]["p_value"] == pytest.approx(ref.pvalues["grp_c"], rel=1e-6)
    assert r["effect_size"]["value"] == pytest.approx(ref.prsquared) and 0.5 < r["in_sample_auc"] <= 1
    assert r["formula"].startswith("logit(P(y = yes))") and r["charts"][0]["kind"] == "forest"


def test_linear_regression_robust_and_diagnostics() -> None:
    import statsmodels.api as sm

    rng = np.random.default_rng(2)
    x = rng.uniform(0, 10, 300)
    y = 2 + 3 * x + rng.normal(0, 0.5 + 0.5 * x)  # heteroskedastic
    df = pd.DataFrame({"x": x, "y": y})
    r = run_test(df, "linear_regression", {"y": "y", "x": ["x"], "robust": "HC3"})
    ref = sm.OLS(df.y, sm.add_constant(df[["x"]])).fit(cov_type="HC3")
    c = next(c for c in r["coefficients"] if c["term"] == "x")
    assert c["std_err"] == pytest.approx(ref.bse["x"], rel=1e-6) and r["robust_se"] == "HC3"
    kinds = {ch["kind"] for ch in r["charts"]}
    assert {"residual_fitted", "qq", "cooks", "forest"} <= kinds
    assert any(a["name_en"].startswith("Constant variance") and a["passed"] is False for a in r["assumptions"])
    assert r["formula"] == "y ~ x" and r["df"]["residual"] == 298


def test_missing_handling_is_reported() -> None:
    df = pd.DataFrame({"v": [1.0, 2.0, None, 4.0, 5.0, 6.0], "g": ["a", "a", "a", "b", "b", None]})
    r = run_test(df, "mann_whitney", {"value_column": "v", "group_column": "g"})
    assert r["missing_handling"]["rows_excluded"] == 2 and r["missing_handling"]["rows_complete"] == 4


def test_adjustment_matches_statsmodels() -> None:
    from statsmodels.stats.multitest import multipletests

    ps = [0.001, 0.02, 0.03, 0.2, float("nan")]
    for m in ("bonferroni", "holm", "fdr_bh"):
        got = adjust_pvalues(ps, m)
        assert got[:4] == pytest.approx(list(multipletests(ps[:4], method=m)[1])) and got[4] is None
    with pytest.raises(AppError):
        adjust_pvalues([0.1], "sidak-ish")


def test_method_selector() -> None:
    r = recommend("difference", "numeric", groups=4)
    assert [x["test"] for x in r["recommended"]] == ["welch_anova", "games_howell"]
    assert {x["test"] for x in r["alternatives"]} >= {"anova", "kruskal"}
    assert recommend("difference", "numeric", paired=True)["recommended"][0]["test"] == "ttest_paired"
    assert recommend("difference", "binary", groups=2, small_sample=True)["recommended"][0]["test"] == "fisher_exact"
    assert recommend("difference", "binary", controls=True)["recommended"][0]["test"] == "logistic_regression"
    assert recommend("difference", "binary", paired=True)["recommended"][0]["test"] == "mcnemar"
    assert recommend("association", "numeric", "numeric")["recommended"][0]["test"] == "pearson"
    assert all(x["available"] for x in recommend("difference", "numeric", groups=2)["recommended"])


def test_api_saves_diagnostic_charts_and_adjusts(client) -> None:  # type: ignore[no-untyped-def]
    import io

    rng = np.random.default_rng(9)
    df = pd.DataFrame({"g": np.repeat(["a", "b", "c"], 40), "v": np.r_[rng.normal(0, 1, 40), rng.normal(1, 1, 40), rng.normal(0.3, 1, 40)]})
    up = client.post("/api/v1/datasets", files={"file": ("p2.csv", io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}).json()["data"]
    ds = up["dataset"]["id"]
    ids = []
    for t in ("welch_anova", "games_howell", "kruskal"):
        r = client.post("/api/v1/statistics/runs", json={"dataset_id": ds, "test": t, "params": {"value_column": "v", "group_column": "g"}}).json()["data"]
        assert r["charts"] and r["charts"][0]["id"].startswith("ch")
        ids.append(r["id"])
    run = client.get(f"/api/v1/analysis-runs/{ids[1]}").json()["data"]
    assert run["charts"] and run["post_hoc"]["pairs"]
    adj = client.post("/api/v1/statistics/adjust", json={"run_ids": ids, "method": "holm"}).json()["data"]
    assert len(adj["rows"]) == 3 and all(r["p_adjusted"] >= (r["p_value"] or 0) for r in adj["rows"] if r["p_adjusted"] is not None)
    rec = client.post("/api/v1/statistics/recommend", json={"question": "difference", "outcome": "numeric", "groups": 3}).json()["data"]
    assert rec["recommended"][0]["test"] == "welch_anova"
