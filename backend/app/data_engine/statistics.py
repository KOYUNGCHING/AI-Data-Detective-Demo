"""Statistical tests (M05 / SRS §12).

Every result has: method, variables, sample_size, assumptions, statistic, p_value,
effect_size, ci, interpretation, limitations.
Wording rules: non-significant != "no difference"; correlation != causation.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats as sps

from ..core.errors import bad_request
from .utils import safe_float

TESTS: dict[str, dict[str, Any]] = {}
CORR_CAVEAT = "Correlation measures association only; it does not establish causation."
NONSIG_CAVEAT = "A non-significant result means the data do not provide enough evidence of an effect — not that there is no effect."


def test(name: str, label: str, needs: dict[str, str]) -> Callable:
    def deco(fn: Callable) -> Callable:
        TESTS[name] = {"fn": fn, "label": label, "needs": needs}
        return fn

    return deco


def _num(df: pd.DataFrame, col: str | None, role: str) -> pd.Series:
    if not col:
        raise bad_request("PARAM_REQUIRED", f"'{role}' is required")
    if col not in df.columns:
        raise bad_request("COLUMN_NOT_FOUND", f"Column '{col}' not found")
    s = pd.to_numeric(df[col], errors="coerce")
    if s.notna().sum() < 3:
        raise bad_request("INSUFFICIENT_DATA", f"Column '{col}' has fewer than 3 numeric values")
    return s


def _col(df: pd.DataFrame, col: str | None, role: str) -> pd.Series:
    if not col:
        raise bad_request("PARAM_REQUIRED", f"'{role}' is required")
    if col not in df.columns:
        raise bad_request("COLUMN_NOT_FOUND", f"Column '{col}' not found")
    return df[col]


def _normality(x: pd.Series, label: str) -> dict[str, Any]:
    x = x.dropna()
    if len(x) < 8:
        return {"name": f"Normality ({label})", "passed": None, "detail": "Too few observations to test"}
    sample = x.sample(min(len(x), 5000), random_state=0)
    stat, p = sps.shapiro(sample) if len(sample) <= 5000 else sps.normaltest(sample)
    detail = f"Shapiro-Wilk p={p:.4g}"
    if p > 0.05:
        return {"name": f"Normality ({label})", "passed": True, "detail": detail}
    if len(x) >= 30:
        # Not normal — but with n≥30 mean-based tests are usually robust. Shown as a caution (⚠), not a pass:
        # a ✓ next to p=2e-31 reads as "the data are normal".
        return {"name": f"Normality ({label})", "passed": None, "warning": True,
                "detail": detail + " — not normal; with n≥30 mean-based tests are usually robust, "
                          "but inspect the distribution or compare with a rank-based test (Mann-Whitney / Kruskal-Wallis)"}
    return {"name": f"Normality ({label})", "passed": False, "detail": detail + " — not normal and n<30: prefer a rank-based test"}


def _sig_text(p: float | None, alpha: float, effect_phrase: str) -> str:
    if p is None:
        return "The test could not produce a p-value."
    if p < alpha:
        return f"p = {p:.4g} < α = {alpha}: statistically significant evidence of {effect_phrase}."
    return f"p = {p:.4g} ≥ α = {alpha}: insufficient evidence of {effect_phrase}. This does not show that there is no effect."


def _result(method: str, variables: dict[str, Any], n: int | dict[str, int], assumptions: list[dict[str, Any]],
            statistic: Any, p: Any, effect: dict[str, Any] | None, ci: dict[str, Any] | None,
            interpretation: str, limitations: list[str]) -> dict[str, Any]:
    """Every test returns through here; the text is localised once at the end of run_test (see stats_zh)."""
    return {
        "method": method,
        "variables": variables,
        "sample_size": n,
        "assumptions": assumptions,
        "test_statistic": statistic,
        "p_value": safe_float(p),
        "effect_size": effect,
        "confidence_interval": ci,
        "interpretation": interpretation,
        "limitations": limitations,
    }


def _mean_ci(x: pd.Series, conf: float) -> tuple[float, float]:
    x = x.dropna()
    se = sps.sem(x)
    h = se * sps.t.ppf((1 + conf) / 2, len(x) - 1)
    return float(x.mean() - h), float(x.mean() + h)


def _two_groups(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.Series, pd.Series, str, str]:
    value = _num(df, p.get("value_column"), "value_column")
    group = _col(df, p.get("group_column"), "group_column").astype("string")
    levels = p.get("groups") or list(group.dropna().unique())
    if len(levels) != 2:
        raise bad_request("INVALID_GROUPS", f"Exactly 2 groups are required; found {len(levels)}. Pass 'groups' to choose two.", levels=[str(lv) for lv in levels[:20]])
    a = value[group == str(levels[0])].dropna()
    b = value[group == str(levels[1])].dropna()
    if len(a) < 2 or len(b) < 2:
        raise bad_request("INSUFFICIENT_DATA", "Each group needs at least 2 observations")
    return a, b, str(levels[0]), str(levels[1])


def _cohens_d(a: pd.Series, b: pd.Series) -> float:
    na, nb = len(a), len(b)
    pooled = np.sqrt(((na - 1) * a.var() + (nb - 1) * b.var()) / (na + nb - 2))
    return float((a.mean() - b.mean()) / pooled) if pooled else float("nan")


@test("descriptive", "Descriptive statistics + CI of the mean", {"value_column": "numeric"})
def descriptive(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    x = _num(df, p.get("value_column"), "value_column").dropna()
    conf = float(p.get("confidence", 0.95))
    lo, hi = _mean_ci(x, conf)
    return _result(
        "Descriptive statistics", {"value": x.name}, len(x), [_normality(x, str(x.name))], None, None, None,
        {"level": conf, "lower": lo, "upper": hi, "of": "mean"},
        f"Mean {x.mean():.4g} (SD {x.std():.4g}); {conf:.0%} CI for the mean [{lo:.4g}, {hi:.4g}].",
        ["The CI assumes independent observations; it reflects sampling uncertainty only."],
    ) | {"descriptive": {"mean": safe_float(x.mean()), "median": safe_float(x.median()), "std": safe_float(x.std()), "min": safe_float(x.min()), "max": safe_float(x.max())}}


def _corr(df: pd.DataFrame, p: dict[str, Any], method: str) -> dict[str, Any]:
    x = _num(df, p.get("x"), "x")
    y = _num(df, p.get("y"), "y")
    sub = pd.DataFrame({"x": x, "y": y}).dropna()
    alpha = float(p.get("alpha", 0.05))
    if method == "pearson":
        r, pv = sps.pearsonr(sub["x"], sub["y"])
        z = np.arctanh(r)
        se = 1 / np.sqrt(len(sub) - 3)
        ci = {"level": 0.95, "lower": float(np.tanh(z - 1.96 * se)), "upper": float(np.tanh(z + 1.96 * se)), "of": "r (Fisher z)"}
        assumptions = [_normality(sub["x"], p["x"]), _normality(sub["y"], p["y"]),
                       {"name": "Linearity", "passed": None, "detail": "Check the scatter plot; Pearson only captures linear association"}]
        label = "Pearson correlation"
    else:
        r, pv = sps.spearmanr(sub["x"], sub["y"])
        ci = None
        assumptions = [{"name": "Monotonic relationship", "passed": None, "detail": "Spearman captures monotonic association; check the scatter plot"}]
        label = "Spearman rank correlation"
    strength = "negligible" if abs(r) < 0.1 else "weak" if abs(r) < 0.3 else "moderate" if abs(r) < 0.5 else "strong"
    return _result(
        label, {"x": p["x"], "y": p["y"]}, len(sub), assumptions, safe_float(r), pv,
        {"name": "r", "value": safe_float(r), "magnitude": strength}, ci,
        f"{strength.capitalize()} {'positive' if r > 0 else 'negative'} association (r = {r:.3f}). " + _sig_text(safe_float(pv), alpha, "a non-zero correlation"),
        [CORR_CAVEAT, "Sensitive to outliers." if method == "pearson" else "Ties reduce precision.", NONSIG_CAVEAT],
    )


@test("pearson", "Pearson correlation", {"x": "numeric", "y": "numeric"})
def pearson(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    return _corr(df, p, "pearson")


@test("spearman", "Spearman correlation", {"x": "numeric", "y": "numeric"})
def spearman(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    return _corr(df, p, "spearman")


@test("ttest_one", "One-sample t-test", {"value_column": "numeric", "mu": "number"})
def ttest_one(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    x = _num(df, p.get("value_column"), "value_column").dropna()
    mu = float(p.get("mu", 0))
    alpha = float(p.get("alpha", 0.05))
    t, pv = sps.ttest_1samp(x, mu)
    lo, hi = _mean_ci(x, 0.95)
    d = (x.mean() - mu) / x.std() if x.std() else float("nan")
    return _result("One-sample t-test", {"value": x.name, "mu": mu}, len(x), [_normality(x, str(x.name))],
                   safe_float(t), pv, {"name": "Cohen's d", "value": safe_float(d)},
                   {"level": 0.95, "lower": lo, "upper": hi, "of": "mean"},
                   _sig_text(safe_float(pv), alpha, f"a mean different from {mu}"),
                   ["Assumes independent observations.", NONSIG_CAVEAT])


def _ttest_ind(df: pd.DataFrame, p: dict[str, Any], equal_var: bool) -> dict[str, Any]:
    a, b, la, lb = _two_groups(df, p)
    alpha = float(p.get("alpha", 0.05))
    t, pv = sps.ttest_ind(a, b, equal_var=equal_var)
    lev_stat, lev_p = sps.levene(a, b)
    diff = a.mean() - b.mean()
    if equal_var:
        sp = np.sqrt(((len(a) - 1) * a.var() + (len(b) - 1) * b.var()) / (len(a) + len(b) - 2))
        se = sp * np.sqrt(1 / len(a) + 1 / len(b))
        dof = len(a) + len(b) - 2
    else:
        va, vb = a.var() / len(a), b.var() / len(b)
        se = np.sqrt(va + vb)
        dof = (va + vb) ** 2 / (va**2 / (len(a) - 1) + vb**2 / (len(b) - 1))
    h = sps.t.ppf(0.975, dof) * se
    assumptions = [_normality(a, la), _normality(b, lb),
                   {"name": "Equal variances (Levene)", "passed": bool(lev_p > 0.05) if equal_var else None,
                    "detail": f"Levene p={lev_p:.4g}" + ("" if equal_var else " — Welch's test does not assume equal variances")}]
    return _result("Independent t-test (Student)" if equal_var else "Welch's t-test",
                   {"value": p["value_column"], "group": p["group_column"], "groups": [la, lb]},
                   {la: len(a), lb: len(b)}, assumptions, safe_float(t), pv,
                   {"name": "Cohen's d", "value": safe_float(_cohens_d(a, b))},
                   {"level": 0.95, "lower": float(diff - h), "upper": float(diff + h), "of": f"mean({la}) − mean({lb})"},
                   f"Mean difference {diff:.4g}. " + _sig_text(safe_float(pv), alpha, "a difference in means"),
                   ["Assumes independent observations between and within groups.", NONSIG_CAVEAT,
                    "Group differences are associations unless groups were randomly assigned."])


@test("ttest_ind", "Independent t-test (equal variances)", {"value_column": "numeric", "group_column": "categorical (2 groups)"})
def ttest_ind(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    return _ttest_ind(df, p, True)


@test("welch", "Welch's t-test", {"value_column": "numeric", "group_column": "categorical (2 groups)"})
def welch(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    return _ttest_ind(df, p, False)


@test("ttest_paired", "Paired t-test", {"x": "numeric (before)", "y": "numeric (after)"})
def ttest_paired(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    x, y = _num(df, p.get("x"), "x"), _num(df, p.get("y"), "y")
    sub = pd.DataFrame({"x": x, "y": y}).dropna()
    alpha = float(p.get("alpha", 0.05))
    t, pv = sps.ttest_rel(sub["x"], sub["y"])
    d = sub["x"] - sub["y"]
    lo, hi = _mean_ci(d, 0.95)
    dz = d.mean() / d.std() if d.std() else float("nan")
    return _result("Paired t-test", {"x": p["x"], "y": p["y"]}, len(sub), [_normality(d, "differences")],
                   safe_float(t), pv, {"name": "Cohen's dz", "value": safe_float(dz)},
                   {"level": 0.95, "lower": lo, "upper": hi, "of": "mean(x − y)"},
                   _sig_text(safe_float(pv), alpha, "a mean paired difference"),
                   ["Rows must represent matched pairs.", NONSIG_CAVEAT])


@test("chi_square", "Chi-square test of independence", {"x": "categorical", "y": "categorical"})
def chi_square(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    a = _col(df, p.get("x"), "x").astype("string")
    b = _col(df, p.get("y"), "y").astype("string")
    table = pd.crosstab(a, b)
    if table.shape[0] < 2 or table.shape[1] < 2:
        raise bad_request("INSUFFICIENT_DATA", "Both variables need at least 2 categories")
    if table.size > 400:
        raise bad_request("TOO_MANY_CATEGORIES", "Contingency table too large (>400 cells); group rare categories first")
    alpha = float(p.get("alpha", 0.05))
    chi2, pv, dof, expected = sps.chi2_contingency(table)
    n = int(table.to_numpy().sum())
    low_expected = float((expected < 5).mean())
    v = np.sqrt(chi2 / (n * (min(table.shape) - 1)))
    return _result("Chi-square test of independence", {"x": p["x"], "y": p["y"]}, n,
                   [{"name": "Expected counts ≥ 5", "passed": low_expected <= 0.2, "detail": f"{low_expected:.0%} of cells have expected count < 5"}],
                   {"chi2": safe_float(chi2), "dof": int(dof)}, pv, {"name": "Cramér's V", "value": safe_float(v)}, None,
                   _sig_text(safe_float(pv), alpha, "an association between the variables"),
                   [CORR_CAVEAT, NONSIG_CAVEAT]) | {"contingency_table": {"index": table.index.tolist(), "columns": table.columns.tolist(), "values": table.to_numpy().tolist()}}


@test("anova", "One-way ANOVA", {"value_column": "numeric", "group_column": "categorical (≥2 groups)"})
def anova(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    value = _num(df, p.get("value_column"), "value_column")
    group = _col(df, p.get("group_column"), "group_column").astype("string")
    groups = {str(g): value[group == g].dropna() for g in group.dropna().unique()}
    groups = {k: v for k, v in groups.items() if len(v) >= 2}
    if len(groups) < 2:
        raise bad_request("INSUFFICIENT_DATA", "Need at least 2 groups with ≥2 observations")
    if len(groups) > 50:
        raise bad_request("TOO_MANY_GROUPS", "More than 50 groups; aggregate categories first")
    alpha = float(p.get("alpha", 0.05))
    f, pv = sps.f_oneway(*groups.values())
    lev_stat, lev_p = sps.levene(*groups.values())
    allv = pd.concat(groups.values())
    ss_between = sum(len(v) * (v.mean() - allv.mean()) ** 2 for v in groups.values())
    ss_total = ((allv - allv.mean()) ** 2).sum()
    eta2 = ss_between / ss_total if ss_total else float("nan")
    limitations = [NONSIG_CAVEAT, "Group differences are associations unless groups were randomly assigned."]
    alternatives = None
    if lev_p <= 0.05:
        wf, wdf1, wdf2, wp = _welch_anova(list(groups.values()))
        kh, kp = sps.kruskal(*groups.values())
        alternatives = [
            {"name": "Welch's ANOVA", "statistic": safe_float(wf), "p_value": safe_float(wp),
             "detail": f"F({wdf1:.0f}, {wdf2:.1f}) — does not assume equal variances"},
            {"name": "Kruskal-Wallis", "statistic": safe_float(kh), "p_value": safe_float(kp),
             "detail": "rank-based — no normality or equal-variance assumption"},
        ]
        same = (wp <= alpha) == (pv <= alpha) == (kp <= alpha)
        limitations.insert(0, "Variances differ (Levene), so the classic ANOVA p-value may be off; "
                              "Welch's ANOVA and Kruskal-Wallis are shown as robustness checks"
                              + (" and agree with it." if same else " — they disagree with it, so trust them over the classic F-test."))
    res = _result("One-way ANOVA", {"value": p["value_column"], "group": p["group_column"]},
                   {k: len(v) for k, v in groups.items()},
                   [{"name": "Equal variances (Levene)", "passed": bool(lev_p > 0.05), "detail": f"Levene p={lev_p:.4g}"},
                    {"name": "Normality within groups", "passed": None, "detail": "Check per-group distributions; ANOVA is fairly robust for large balanced groups"}],
                   safe_float(f), pv, {"name": "η²", "value": safe_float(eta2)}, None,
                   _sig_text(safe_float(pv), alpha, "at least one group mean differing") + " ANOVA does not say which groups differ; use post-hoc tests.",
                   limitations)
    if alternatives:
        res["alternatives"] = alternatives
    return res


def _welch_anova(groups: list[pd.Series]) -> tuple[float, float, float, float]:
    """Welch's one-way ANOVA (unequal variances)."""
    n = np.array([len(g) for g in groups], float)
    m = np.array([g.mean() for g in groups], float)
    v = np.array([g.var(ddof=1) for g in groups], float)
    v = np.where(v > 0, v, np.finfo(float).eps)
    k = len(groups)
    w = n / v
    mw = (w * m).sum() / w.sum()
    a = (w * (m - mw) ** 2).sum() / (k - 1)
    tmp = (((1 - w / w.sum()) ** 2) / (n - 1)).sum()
    b = 1 + 2 * (k - 2) / (k ** 2 - 1) * tmp
    f = a / b
    df1, df2 = k - 1, (k ** 2 - 1) / (3 * tmp)
    return float(f), float(df1), float(df2), float(sps.f.sf(f, df1, df2))


@test("mann_whitney", "Mann-Whitney U test", {"value_column": "numeric", "group_column": "categorical (2 groups)"})
def mann_whitney(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    a, b, la, lb = _two_groups(df, p)
    alpha = float(p.get("alpha", 0.05))
    u, pv = sps.mannwhitneyu(a, b, alternative="two-sided")
    rbc = 1 - 2 * u / (len(a) * len(b))
    return _result("Mann-Whitney U test", {"value": p["value_column"], "group": p["group_column"], "groups": [la, lb]},
                   {la: len(a), lb: len(b)},
                   [{"name": "Independent samples", "passed": None, "detail": "Assumed from study design"}],
                   safe_float(u), pv, {"name": "rank-biserial r", "value": safe_float(rbc)}, None,
                   _sig_text(safe_float(pv), alpha, "a difference in distributions"),
                   ["Tests distribution shift, not specifically a difference in medians.", NONSIG_CAVEAT])


@test("wilcoxon", "Wilcoxon signed-rank test", {"x": "numeric (before)", "y": "numeric (after)"})
def wilcoxon(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    x, y = _num(df, p.get("x"), "x"), _num(df, p.get("y"), "y")
    sub = pd.DataFrame({"x": x, "y": y}).dropna()
    alpha = float(p.get("alpha", 0.05))
    w, pv = sps.wilcoxon(sub["x"], sub["y"])
    return _result("Wilcoxon signed-rank test", {"x": p["x"], "y": p["y"]}, len(sub),
                   [{"name": "Symmetric differences", "passed": None, "detail": "Assumes the distribution of differences is symmetric"}],
                   safe_float(w), pv, None, None, _sig_text(safe_float(pv), alpha, "a paired shift"),
                   ["Rows must represent matched pairs; zero differences are dropped.", NONSIG_CAVEAT])


@test("linear_regression", "Linear regression (OLS)", {"y": "numeric", "x": "list[numeric]"})
def linear_regression(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    import statsmodels.api as sm

    ycol = p.get("y")
    xcols = p.get("x") or []
    if isinstance(xcols, str):
        xcols = [xcols]
    if not xcols:
        raise bad_request("PARAM_REQUIRED", "'x' (one or more predictors) is required")
    y = _num(df, ycol, "y")
    X = pd.DataFrame({c: _num(df, c, "x") for c in xcols})
    sub = pd.concat([y.rename("__y"), X], axis=1).dropna()
    if len(sub) < len(xcols) + 3:
        raise bad_request("INSUFFICIENT_DATA", "Not enough complete rows for the number of predictors")
    model = sm.OLS(sub["__y"], sm.add_constant(sub[xcols])).fit()
    ci = model.conf_int()
    coefs = [{"term": t, "coef": safe_float(model.params[t]), "std_err": safe_float(model.bse[t]),
              "t": safe_float(model.tvalues[t]), "p_value": safe_float(model.pvalues[t]),
              "ci_lower": safe_float(ci.loc[t, 0]), "ci_upper": safe_float(ci.loc[t, 1])} for t in model.params.index]
    resid = model.resid
    jb_p = sps.jarque_bera(resid).pvalue
    assumptions = [
        {"name": "Residual normality (Jarque-Bera)", "passed": bool(jb_p > 0.05), "detail": f"p={jb_p:.4g}"},
        {"name": "Linearity & homoscedasticity", "passed": None, "detail": "Inspect residual vs fitted plot"},
    ]
    if len(xcols) > 1:
        from statsmodels.stats.outliers_influence import variance_inflation_factor
        Xc = sm.add_constant(sub[xcols]).to_numpy()
        vifs = {c: safe_float(variance_inflation_factor(Xc, i + 1)) for i, c in enumerate(xcols)}
        high = [c for c, v in vifs.items() if v and v > 10]
        assumptions.append({"name": "No severe multicollinearity (VIF<10)", "passed": not high, "detail": f"VIF: {vifs}"})
    return _result("Linear regression (OLS)", {"y": ycol, "x": xcols}, int(model.nobs), assumptions,
                   {"F": safe_float(model.fvalue)}, model.f_pvalue,
                   {"name": "R²", "value": safe_float(model.rsquared), "adjusted": safe_float(model.rsquared_adj)}, None,
                   f"R² = {model.rsquared:.3f} (adj. {model.rsquared_adj:.3f}). Coefficients describe conditional associations, not causal effects.",
                   [CORR_CAVEAT, "Omitted variables can bias coefficients.", NONSIG_CAVEAT]) | {"coefficients": coefs}


def run_test(df: pd.DataFrame, name: str, params: dict[str, Any]) -> dict[str, Any]:
    if name not in TESTS:
        raise bad_request("UNKNOWN_TEST", f"Unknown test '{name}'", available=list(TESTS))
    res = TESTS[name]["fn"](df, params)
    from . import stats_extra as sx

    if name == "linear_regression":
        res = sx.regression_extras(df, params, res)
    return _finalize(df, name, params, res)


def _finalize(df: pd.DataFrame, name: str, params: dict[str, Any], res: dict[str, Any]) -> dict[str, Any]:
    """Unified result contract (spec §29): missing handling, df, multiplicity hint, causal caveat,
    reproducibility metadata and default diagnostic charts on every method."""
    from . import stats_extra as sx

    alpha = float(params.get("alpha", 0.05))
    cols: list[str] = []
    for k, v in params.items():
        if k in ("alpha", "groups", "success", "p0", "mu", "confidence", "robust", "p_adjust"):
            continue
        for c in (v if isinstance(v, list) else [v]):
            if isinstance(c, str) and c in df.columns and c not in cols:
                cols.append(c)
    complete = int(df[cols].notna().all(axis=1).sum()) if cols else len(df)
    res["missing_handling"] = {"method": "listwise deletion", "rows_total": int(len(df)), "rows_complete": complete,
                               "rows_excluded": int(len(df) - complete),
                               "note": f"選取的欄位中有缺值的 {len(df) - complete} 列已排除（逐列刪除）。" if len(df) > complete else "選取的欄位沒有缺值。"}
    if "df" not in res and isinstance(res.get("test_statistic"), dict):
        dfv = {k: v for k, v in res["test_statistic"].items() if k in ("dof", "df", "df1", "df2")}
        if dfv:
            res["df"] = dfv
    res.setdefault("formula", None)
    res["alpha"] = alpha
    res["causal_caveat"] = "統計上的關聯或組間差異，除非是隨機分派或有可辨識的研究設計，否則不能當成因果證據。"
    res["multiplicity"] = {"note": "同一份資料做了好幾個檢定時，請到「多重比較」面板校正 p 值（Holm／Benjamini-Hochberg）。"}
    res["reproducibility"] = sx.reproducibility(alpha)
    if not res.get("charts"):
        try:
            if params.get("value_column") and params.get("group_column"):
                res["charts"] = [sx.group_ci_chart(sx._groups(df, params), params["value_column"])]
            elif params.get("value_column") and name in ("descriptive", "ttest_one"):
                res["charts"] = [sx.qq_chart(pd.to_numeric(df[params["value_column"]], errors="coerce"), params["value_column"])]
        except Exception:  # noqa: BLE001 — charts are a bonus, never a reason to fail the test
            res["charts"] = []
    from .stats_zh import localize

    return localize(res)


def list_tests() -> list[dict[str, Any]]:
    return [{"name": k, "label": v["label"], "needs": v["needs"]} for k, v in TESTS.items()]


from . import stats_extra as _register_extra  # noqa: E402,F401  (registers the Phase 2 methods)
