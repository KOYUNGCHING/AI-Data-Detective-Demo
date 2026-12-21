"""Phase 2 — professional statistics workspace (spec §27–§30).

Adds methods to the same registry as statistics.py (`@test`), post-hoc comparisons, multiplicity
correction, a method selector and diagnostic charts. Every number comes from scipy / statsmodels and is
cross-checked against them in tests/statistics.

Post-hoc rule (spec §31): pairwise comparisons are only reported when the omnibus test is significant and
every group has enough observations; otherwise the result says why they were skipped.
"""
from __future__ import annotations

import itertools
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats as sps

from ..core.errors import bad_request
from ..core.palette import HIGHLIGHT, PANEL, PRIMARY, SERIES
from .statistics import CORR_CAVEAT, NONSIG_CAVEAT, _col, _num, _result, _sig_text, _welch_anova, test
from .utils import safe_float, to_jsonable

ADJUST_METHODS = {"bonferroni": "Bonferroni", "holm": "Holm", "fdr_bh": "Benjamini-Hochberg (FDR)"}
GROUP_CAVEAT = "Group differences are associations unless groups were randomly assigned."


# ---------------------------------------------------------------- helpers
def _groups(df: pd.DataFrame, p: dict[str, Any], min_n: int = 2) -> dict[str, pd.Series]:
    value = _num(df, p.get("value_column"), "value_column")
    group = _col(df, p.get("group_column"), "group_column").astype("string")
    wanted = [str(g) for g in (p.get("groups") or [])]
    levels = wanted or [str(g) for g in group.dropna().unique()]
    out = {lv: value[group == lv].dropna() for lv in levels}
    out = {k: v for k, v in out.items() if len(v) >= min_n}
    if len(out) < 2:
        raise bad_request("INSUFFICIENT_DATA", f"Need at least 2 groups with ≥{min_n} observations")
    if len(out) > 50:
        raise bad_request("TOO_MANY_GROUPS", "More than 50 groups; aggregate categories first")
    return out


def adjust_pvalues(pvals: list[float], method: str) -> list[float]:
    from statsmodels.stats.multitest import multipletests

    if method not in ADJUST_METHODS:
        raise bad_request("INVALID_ADJUSTMENT", f"method must be one of {', '.join(ADJUST_METHODS)}")
    arr = np.asarray(pvals, float)
    ok = np.isfinite(arr)
    out = np.full_like(arr, np.nan)
    if ok.any():
        out[ok] = multipletests(arr[ok], method=method)[1]
    return [safe_float(x) for x in out]


def group_ci_chart(groups: dict[str, pd.Series], value: str, conf: float = 0.95) -> dict[str, Any]:
    names, means, err = [], [], []
    for k, v in groups.items():
        n = len(v)
        se = float(v.std(ddof=1) / np.sqrt(n)) if n > 1 else 0.0
        names.append(k)
        means.append(float(v.mean()))
        err.append(float(se * sps.t.ppf((1 + conf) / 2, n - 1)) if n > 1 else 0.0)
    return {"title": f"各組平均與 {conf:.0%} 信賴區間：{value}", "kind": "group_ci",
            "spec": {"data": [{"type": "scatter", "mode": "markers", "x": names, "y": to_jsonable(means), "name": "mean",
                               "error_y": {"type": "data", "array": to_jsonable(err), "visible": True}, "marker": {"size": 9, "color": PRIMARY}}],
                     "layout": {"title": {"text": f"Group means ± {conf:.0%} CI"}, "xaxis": {"title": {"text": "group"}, "type": "category"},
                                "yaxis": {"title": {"text": value}}}}}


def qq_chart(x: pd.Series, title: str) -> dict[str, Any]:
    x = pd.Series(x).dropna().astype(float)
    if len(x) > 2000:
        x = x.sample(2000, random_state=0)
    (osm, osr), (slope, intercept, _) = sps.probplot(x, dist="norm")
    line = [float(osm.min()), float(osm.max())]
    return {"title": f"Q-Q plot：{title}", "kind": "qq",
            "spec": {"data": [{"type": "scattergl", "mode": "markers", "x": to_jsonable(osm), "y": to_jsonable(osr), "name": "data", "marker": {"size": 4, "color": PRIMARY}},
                              {"type": "scatter", "mode": "lines", "x": line, "y": [slope * line[0] + intercept, slope * line[1] + intercept], "name": "normal", "line": {"color": HIGHLIGHT}}],
                     "layout": {"title": {"text": f"Normal Q-Q: {title}"}, "xaxis": {"title": {"text": "theoretical quantiles"}}, "yaxis": {"title": {"text": "sample quantiles"}}}}}


def forest_chart(rows: list[dict[str, Any]], est: str, lo: str, hi: str, title: str, ref: float, log: bool = False) -> dict[str, Any]:
    rows = [r for r in rows if r.get("term") not in ("const", "Intercept")]
    terms = [r["term"] for r in rows][::-1]
    x = [r[est] for r in rows][::-1]
    return {"title": title, "kind": "forest",
            "spec": {"data": [{"type": "scatter", "mode": "markers", "y": terms, "x": to_jsonable(x), "marker": {"size": 9, "color": PRIMARY},
                               "error_x": {"type": "data", "symmetric": False, "array": to_jsonable([r[hi] - r[est] for r in rows][::-1]),
                                           "arrayminus": to_jsonable([r[est] - r[lo] for r in rows][::-1])}}],
                     "layout": {"title": {"text": title}, "xaxis": {"type": "log" if log else "linear", "zeroline": False},
                                "shapes": [{"type": "line", "x0": ref, "x1": ref, "y0": -0.5, "y1": len(terms) - 0.5, "line": {"dash": "dot", "color": HIGHLIGHT}}],
                                "yaxis": {"automargin": True}, "height": max(260, 40 * len(terms) + 120)}}}


def residual_charts(fitted: pd.Series, resid: pd.Series, cooks: np.ndarray | None) -> list[dict[str, Any]]:
    idx = np.arange(len(fitted))
    if len(idx) > 3000:
        idx = np.random.default_rng(0).choice(len(idx), 3000, replace=False)
    f, r = np.asarray(fitted)[idx], np.asarray(resid)[idx]
    out = [{"title": "殘差 vs 預測值", "kind": "residual_fitted",
            "spec": {"data": [{"type": "scattergl", "mode": "markers", "x": to_jsonable(f), "y": to_jsonable(r), "marker": {"size": 4, "color": PRIMARY}}],
                     "layout": {"title": {"text": "Residuals vs fitted"}, "xaxis": {"title": {"text": "fitted"}}, "yaxis": {"title": {"text": "residual"}},
                                "shapes": [{"type": "line", "x0": float(np.min(f)), "x1": float(np.max(f)), "y0": 0, "y1": 0, "line": {"dash": "dot", "color": HIGHLIGHT}}]}}},
           qq_chart(pd.Series(resid), "residuals")]
    if cooks is not None:
        c = np.asarray(cooks)
        out.append({"title": "Cook's distance（影響點）", "kind": "cooks",
                    "spec": {"data": [{"type": "bar", "x": to_jsonable(np.arange(len(c))[:5000]), "y": to_jsonable(c[:5000]), "marker": {"color": SERIES[1]}}],
                             "layout": {"title": {"text": "Cook's distance"}, "xaxis": {"title": {"text": "row (complete cases)"}},
                                        "shapes": [{"type": "line", "x0": 0, "x1": int(min(len(c), 5000)), "y0": 4 / max(len(c), 1), "y1": 4 / max(len(c), 1), "line": {"dash": "dot", "color": HIGHLIGHT}}]}}})
    return out


def _with_charts(res: dict[str, Any], charts: list[dict[str, Any]]) -> dict[str, Any]:
    res["charts"] = [*(res.get("charts") or []), *charts]
    return res


# ---------------------------------------------------------------- omnibus tests
@test("welch_anova", "Welch's ANOVA (unequal variances)", {"value_column": "numeric", "group_column": "categorical (≥2 groups)"})
def welch_anova(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    groups = _groups(df, p)
    alpha = float(p.get("alpha", 0.05))
    f, df1, df2, pv = _welch_anova(list(groups.values()))
    allv = pd.concat(groups.values())
    ss_b = sum(len(v) * (v.mean() - allv.mean()) ** 2 for v in groups.values())
    ss_t = ((allv - allv.mean()) ** 2).sum()
    k, n = len(groups), len(allv)
    omega2 = (ss_b - (k - 1) * (ss_t - ss_b) / (n - k)) / (ss_t + (ss_t - ss_b) / (n - k)) if ss_t else float("nan")
    res = _result("Welch's ANOVA", {"value": p["value_column"], "group": p["group_column"]}, {g: len(v) for g, v in groups.items()},
                  [{"name": "Equal variances", "passed": None, "detail": "Not required by Welch's ANOVA"},
                   {"name": "Normality within groups", "passed": None, "detail": "Fairly robust for moderate group sizes; see Q-Q / Kruskal-Wallis"}],
                  {"F": safe_float(f), "df1": safe_float(df1), "df2": safe_float(df2)}, pv, {"name": "ω²", "value": safe_float(omega2)}, None,
                  _sig_text(safe_float(pv), alpha, "at least one group mean differing") + " Use Games-Howell for pairwise comparisons.",
                  [NONSIG_CAVEAT, GROUP_CAVEAT])
    res["df"] = {"df1": safe_float(df1), "df2": safe_float(df2)}
    return _with_charts(res, [group_ci_chart(groups, p["value_column"])])


@test("kruskal", "Kruskal-Wallis H test", {"value_column": "numeric", "group_column": "categorical (≥2 groups)"})
def kruskal(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    groups = _groups(df, p)
    alpha = float(p.get("alpha", 0.05))
    h, pv = sps.kruskal(*groups.values())
    n, k = sum(len(v) for v in groups.values()), len(groups)
    eps2 = (h - k + 1) / (n - k) if n > k else float("nan")
    res = _result("Kruskal-Wallis H test", {"value": p["value_column"], "group": p["group_column"]}, {g: len(v) for g, v in groups.items()},
                  [{"name": "Independent samples", "passed": None, "detail": "Assumed from study design"},
                   {"name": "Similar distribution shapes", "passed": None, "detail": "Needed to read it as a difference in medians"}],
                  {"H": safe_float(h), "df": k - 1}, pv, {"name": "ε² (epsilon-squared)", "value": safe_float(eps2)}, None,
                  _sig_text(safe_float(pv), alpha, "at least one group's distribution differing") + " Use Dunn's test for pairwise comparisons.",
                  ["Rank-based: compares distributions, not means.", NONSIG_CAVEAT, GROUP_CAVEAT])
    res["df"] = {"df": k - 1}
    return _with_charts(res, [group_ci_chart(groups, p["value_column"])])


# ---------------------------------------------------------------- post-hoc
def _omnibus_gate(groups: dict[str, pd.Series], kind: str, alpha: float) -> tuple[float, str, str | None]:
    vals = list(groups.values())
    if kind == "tukey":
        _, p = sps.f_oneway(*vals)
        name = "One-way ANOVA"
    elif kind == "games_howell":
        p = _welch_anova(vals)[3]
        name = "Welch's ANOVA"
    else:
        _, p = sps.kruskal(*vals)
        name = "Kruskal-Wallis"
    reason = None
    if not (p < alpha):
        reason = f"{name} p = {p:.4g} ≥ α = {alpha}: no evidence that any group differs, so pairwise comparisons are not run (they would only add false positives)."
    elif min(len(v) for v in vals) < 3:
        reason = "Some groups have fewer than 3 observations; pairwise comparisons would be unreliable."
    return float(p), name, reason


def _pairwise_result(method: str, label: str, p: dict[str, Any], groups: dict[str, pd.Series], omnibus: tuple[float, str, str | None],
                     pairs: list[dict[str, Any]], adjust_note: str, alpha: float, limitations: list[str]) -> dict[str, Any]:
    op, oname, reason = omnibus
    sig = [x for x in pairs if x["p_adj"] is not None and x["p_adj"] < alpha]
    if reason:
        interp = reason
    elif sig:
        interp = f"{len(sig)} of {len(pairs)} pairs differ after adjustment ({adjust_note}): " + "; ".join(f"{x['a']} vs {x['b']}" for x in sig[:8]) + "."
    else:
        interp = f"The omnibus test was significant, but no single pair differs after adjustment ({adjust_note})."
    res = _result(label, {"value": p["value_column"], "group": p["group_column"]}, {g: len(v) for g, v in groups.items()},
                  [{"name": f"Omnibus test ({oname})", "passed": reason is None, "detail": f"p={op:.4g}"}],
                  None, None, None, None, interp, [*limitations, NONSIG_CAVEAT, GROUP_CAVEAT])
    res["omnibus"] = {"method": oname, "p_value": safe_float(op), "significant": op < alpha}
    res["post_hoc"] = {"method": method, "adjustment": adjust_note, "run": reason is None, "skipped_reason": reason, "pairs": [] if reason else pairs}
    charts = [group_ci_chart(groups, p["value_column"])]
    if not reason:
        names = list(groups)
        mat = [[None if a == b else next((x["p_adj"] for x in pairs if {x["a"], x["b"]} == {a, b}), None) for b in names] for a in names]
        charts.append({"title": "成對比較（校正後 p 值）", "kind": "posthoc_matrix",
                       "spec": {"data": [{"type": "heatmap", "z": to_jsonable(mat), "x": names, "y": names, "colorscale": [[0, PRIMARY], [1, PANEL]],
                                          "zmin": 0, "zmax": 1, "texttemplate": "%{z:.3f}", "hoverongaps": False}],
                                "layout": {"title": {"text": f"{label}: adjusted p-values"}, "xaxis": {"type": "category"}, "yaxis": {"type": "category"}}}})
    return _with_charts(res, charts)


@test("tukey_hsd", "Post-hoc: Tukey HSD (after ANOVA)", {"value_column": "numeric", "group_column": "categorical (≥3 groups)"})
def tukey_hsd(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    groups = _groups(df, p)
    alpha = float(p.get("alpha", 0.05))
    gate = _omnibus_gate(groups, "tukey", alpha)
    pairs: list[dict[str, Any]] = []
    if not gate[2]:
        names = list(groups)
        r = sps.tukey_hsd(*groups.values())
        ci = r.confidence_interval(1 - alpha)
        for i, j in itertools.combinations(range(len(names)), 2):
            pairs.append({"a": names[i], "b": names[j], "diff": safe_float(r.statistic[i, j]), "p_adj": safe_float(r.pvalue[i, j]),
                          "ci_lower": safe_float(ci.low[i, j]), "ci_upper": safe_float(ci.high[i, j])})
    return _pairwise_result("tukey", "Tukey HSD", p, groups, gate, pairs, "Tukey (family-wise)", alpha,
                            ["Assumes equal variances; with unequal variances use Games-Howell."])


@test("games_howell", "Post-hoc: Games-Howell (after Welch's ANOVA)", {"value_column": "numeric", "group_column": "categorical (≥3 groups)"})
def games_howell(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    groups = _groups(df, p)
    alpha = float(p.get("alpha", 0.05))
    gate = _omnibus_gate(groups, "games_howell", alpha)
    pairs: list[dict[str, Any]] = []
    if not gate[2]:
        names, k = list(groups), len(groups)
        for a, b in itertools.combinations(names, 2):
            x, y = groups[a], groups[b]
            va, vb, na, nb = x.var(ddof=1) / len(x), y.var(ddof=1) / len(y), len(x), len(y)
            diff = float(x.mean() - y.mean())
            se = float(np.sqrt(va + vb))
            dfw = float((va + vb) ** 2 / (va ** 2 / (na - 1) + vb ** 2 / (nb - 1)))
            q = abs(diff) / se * np.sqrt(2)
            pv = float(sps.studentized_range.sf(q, k, dfw))
            crit = float(sps.studentized_range.ppf(1 - alpha, k, dfw)) / np.sqrt(2) * se
            pairs.append({"a": a, "b": b, "diff": diff, "p_adj": safe_float(min(1.0, pv)), "ci_lower": diff - crit, "ci_upper": diff + crit, "df": dfw})
    return _pairwise_result("games_howell", "Games-Howell", p, groups, gate, pairs, "Games-Howell (family-wise, unequal variances)", alpha, [])


@test("dunn", "Post-hoc: Dunn's test (after Kruskal-Wallis)", {"value_column": "numeric", "group_column": "categorical (≥3 groups)"})
def dunn(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    groups = _groups(df, p)
    alpha = float(p.get("alpha", 0.05))
    adjust = p.get("p_adjust", "holm")
    gate = _omnibus_gate(groups, "dunn", alpha)
    pairs: list[dict[str, Any]] = []
    if not gate[2]:
        allv = pd.concat(groups.values(), ignore_index=True)
        ranks = pd.Series(sps.rankdata(allv), index=allv.index)
        n = len(allv)
        ties = allv.value_counts()
        tie_term = float(((ties ** 3) - ties).sum()) / (12 * (n - 1))
        offs, mean_rank = 0, {}
        for g, v in groups.items():
            mean_rank[g] = float(ranks.iloc[offs:offs + len(v)].mean())
            offs += len(v)
        raw = []
        for a, b in itertools.combinations(groups, 2):
            se = np.sqrt((n * (n + 1) / 12 - tie_term) * (1 / len(groups[a]) + 1 / len(groups[b])))
            z = (mean_rank[a] - mean_rank[b]) / se
            raw.append((a, b, float(z), float(2 * sps.norm.sf(abs(z)))))
        adj = adjust_pvalues([r[3] for r in raw], adjust)
        pairs = [{"a": a, "b": b, "z": z, "p_raw": safe_float(pr), "p_adj": pa} for (a, b, z, pr), pa in zip(raw, adj, strict=True)]
    return _pairwise_result("dunn", "Dunn's test", p, groups, gate, pairs, ADJUST_METHODS.get(adjust, adjust), alpha,
                            ["Compares mean ranks, not means."])


# ---------------------------------------------------------------- categorical / proportions
def _binary(s: pd.Series, success: Any, role: str) -> tuple[pd.Series, str]:
    s = s.astype("string")
    levels = [str(x) for x in s.dropna().unique()]
    if success is None:
        if len(levels) != 2:
            raise bad_request("INVALID_PARAM", f"'{role}' must have exactly 2 values (found {len(levels)}); set 'success' to choose the event value", levels=levels[:20])
        success = sorted(levels)[-1]
    return (s == str(success)).where(s.notna()), str(success)


@test("fisher_exact", "Fisher's exact test (2×2, small samples)", {"x": "categorical (2 values)", "y": "categorical (2 values)"})
def fisher_exact(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    from statsmodels.stats.contingency_tables import Table2x2

    a = _col(df, p.get("x"), "x").astype("string")
    b = _col(df, p.get("y"), "y").astype("string")
    table = pd.crosstab(a, b)
    if table.shape != (2, 2):
        raise bad_request("INVALID_PARAM", f"Fisher's exact test needs a 2×2 table; got {table.shape[0]}×{table.shape[1]}. Use chi-square or filter to 2 categories.")
    alpha = float(p.get("alpha", 0.05))
    odds, pv = sps.fisher_exact(table.to_numpy())
    t = Table2x2(table.to_numpy().astype(float) + (0.5 if (table.to_numpy() == 0).any() else 0))
    lo, hi = t.oddsratio_confint(alpha)
    return _result("Fisher's exact test", {"x": p["x"], "y": p["y"]}, int(table.to_numpy().sum()),
                   [{"name": "Fixed margins / independent observations", "passed": None, "detail": "Exact test; no large-sample assumption"}],
                   None, pv, {"name": "odds ratio", "value": safe_float(odds)}, {"level": 1 - alpha, "lower": safe_float(lo), "upper": safe_float(hi), "of": "odds ratio"},
                   _sig_text(safe_float(pv), alpha, "an association between the two variables"),
                   [CORR_CAVEAT, NONSIG_CAVEAT]) | {"contingency_table": {"index": table.index.tolist(), "columns": table.columns.tolist(), "values": table.to_numpy().tolist()}}


@test("mcnemar", "McNemar test (paired yes/no)", {"x": "binary (before)", "y": "binary (after)"})
def mcnemar_test(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    from statsmodels.stats.contingency_tables import mcnemar

    xb, succ = _binary(_col(df, p.get("x"), "x"), p.get("success"), "x")
    yb, _ = _binary(_col(df, p.get("y"), "y"), succ, "y")
    sub = pd.DataFrame({"x": xb, "y": yb}).dropna().astype(bool)
    tab = pd.crosstab(sub["x"], sub["y"]).reindex(index=[False, True], columns=[False, True], fill_value=0)
    b, c = int(tab.loc[True, False]), int(tab.loc[False, True])
    exact = (b + c) < 25
    r = mcnemar(tab.to_numpy(), exact=exact, correction=not exact)
    alpha = float(p.get("alpha", 0.05))
    return _result("McNemar test", {"x": p["x"], "y": p["y"], "success": succ}, len(sub),
                   [{"name": "Paired observations", "passed": None, "detail": "Each row must be the same subject measured twice"},
                    {"name": "Enough discordant pairs", "passed": (b + c) >= 10, "detail": f"{b + c} discordant pairs ({'exact binomial' if exact else 'chi-square'} version used)"}],
                   safe_float(r.statistic), r.pvalue, {"name": "discordant ratio b/c", "value": safe_float(b / c) if c else None}, None,
                   _sig_text(safe_float(r.pvalue), alpha, "a change in the proportion of '" + succ + "'"),
                   ["Only discordant pairs carry information.", NONSIG_CAVEAT]) | {"discordant": {"yes_to_no": b, "no_to_yes": c}}


@test("proportion_one", "One-sample proportion test", {"value_column": "categorical", "success": "value counted as success", "p0": "number (0–1)"})
def proportion_one(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    from statsmodels.stats.proportion import proportion_confint

    s, succ = _binary(_col(df, p.get("value_column"), "value_column"), p.get("success"), "value_column")
    s = s.dropna().astype(bool)
    p0 = float(p.get("p0", 0.5))
    if not 0 < p0 < 1:
        raise bad_request("INVALID_PARAM", "'p0' must be between 0 and 1")
    k, n = int(s.sum()), len(s)
    alpha = float(p.get("alpha", 0.05))
    r = sps.binomtest(k, n, p0)
    lo, hi = proportion_confint(k, n, alpha=alpha, method="wilson")
    h = 2 * np.arcsin(np.sqrt(k / n)) - 2 * np.arcsin(np.sqrt(p0))
    return _result("One-sample proportion test (exact binomial)", {"value": p["value_column"], "success": succ, "p0": p0}, n,
                   [{"name": "Independent observations", "passed": None, "detail": "Assumed from study design"}],
                   {"successes": k, "proportion": safe_float(k / n)}, r.pvalue, {"name": "Cohen's h", "value": safe_float(h)},
                   {"level": 1 - alpha, "lower": safe_float(lo), "upper": safe_float(hi), "of": "proportion (Wilson)"},
                   f"Observed proportion {k / n:.3f} vs p0 = {p0}. " + _sig_text(safe_float(r.pvalue), alpha, "a proportion different from p0"),
                   [NONSIG_CAVEAT])


@test("proportion_two", "Two-sample proportion test", {"value_column": "categorical", "group_column": "categorical (2 groups)", "success": "value counted as success"})
def proportion_two(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    from statsmodels.stats.proportion import confint_proportions_2indep, proportions_ztest

    s, succ = _binary(_col(df, p.get("value_column"), "value_column"), p.get("success"), "value_column")
    g = _col(df, p.get("group_column"), "group_column").astype("string")
    levels = [str(x) for x in (p.get("groups") or g.dropna().unique())]
    if len(levels) != 2:
        raise bad_request("INVALID_GROUPS", f"Exactly 2 groups are required; found {len(levels)}. Pass 'groups' to choose two.", levels=levels[:20])
    a, b = s[g == levels[0]].dropna().astype(bool), s[g == levels[1]].dropna().astype(bool)
    counts, nobs = np.array([a.sum(), b.sum()]), np.array([len(a), len(b)])
    alpha = float(p.get("alpha", 0.05))
    z, pv = proportions_ztest(counts, nobs)
    lo, hi = confint_proportions_2indep(counts[0], nobs[0], counts[1], nobs[1], alpha=alpha, method="newcomb")
    pa, pb = counts / nobs
    h = 2 * np.arcsin(np.sqrt(pa)) - 2 * np.arcsin(np.sqrt(pb))
    small = bool((np.minimum(counts, nobs - counts) < 5).any())
    return _result("Two-sample proportion z-test", {"value": p["value_column"], "group": p["group_column"], "success": succ, "groups": levels},
                   {levels[0]: int(nobs[0]), levels[1]: int(nobs[1])},
                   [{"name": "≥5 successes and failures per group", "passed": not small, "detail": "Otherwise prefer Fisher's exact test"}],
                   safe_float(z), pv, {"name": "Cohen's h", "value": safe_float(h)},
                   {"level": 1 - alpha, "lower": safe_float(lo), "upper": safe_float(hi), "of": f"difference in proportion ({levels[0]} − {levels[1]})"},
                   f"{levels[0]}: {pa:.3f}, {levels[1]}: {pb:.3f}. " + _sig_text(safe_float(pv), alpha, "a difference in proportions"),
                   [NONSIG_CAVEAT, GROUP_CAVEAT]) | {"proportions": {levels[0]: safe_float(pa), levels[1]: safe_float(pb)}}


# ---------------------------------------------------------------- regression
def _design(df: pd.DataFrame, xcols: list[str]) -> pd.DataFrame:
    parts = []
    for c in xcols:
        if c not in df.columns:
            raise bad_request("COLUMN_NOT_FOUND", f"Column '{c}' not found")
        s = df[c]
        num = pd.to_numeric(s, errors="coerce")
        if num.notna().mean() >= 0.9 and s.nunique(dropna=True) > 2 or pd.api.types.is_bool_dtype(s):
            parts.append(num.astype(float).rename(c))
        else:
            d = pd.get_dummies(s.astype("string"), prefix=c, drop_first=True, dtype=float)
            d[s.isna().to_numpy()] = np.nan
            if d.shape[1] > 30:
                raise bad_request("TOO_MANY_CATEGORIES", f"'{c}' has too many categories for a regression term")
            parts.append(d)
    return pd.concat(parts, axis=1)


@test("logistic_regression", "Logistic regression (odds ratios)", {"y": "binary", "x": "list[numeric or categorical]"})
def logistic_regression(df: pd.DataFrame, p: dict[str, Any]) -> dict[str, Any]:
    import statsmodels.api as sm
    from sklearn.metrics import roc_auc_score

    xcols = p.get("x") or []
    xcols = [xcols] if isinstance(xcols, str) else list(xcols)
    if not xcols:
        raise bad_request("PARAM_REQUIRED", "'x' (one or more predictors) is required")
    yb, succ = _binary(_col(df, p.get("y"), "y"), p.get("success"), "y")
    X = _design(df, xcols)
    sub = pd.concat([yb.rename("__y"), X], axis=1).dropna()
    if len(sub) < 10 * max(1, X.shape[1]) and len(sub) < 30:
        raise bad_request("INSUFFICIENT_DATA", "Not enough complete rows for the number of predictors")
    y = sub["__y"].astype(float)
    Xc = sm.add_constant(sub.drop(columns="__y"), has_constant="add")
    alpha = float(p.get("alpha", 0.05))
    try:
        m = sm.Logit(y, Xc).fit(disp=0, maxiter=200)
    except Exception as e:  # noqa: BLE001 — perfect separation, singular matrix …
        raise bad_request("MODEL_FAILED", f"Logistic regression could not be fitted ({type(e).__name__}); a predictor may perfectly separate the outcome.") from e
    ci = m.conf_int(alpha)
    rows = [{"term": t, "coef": safe_float(m.params[t]), "std_err": safe_float(m.bse[t]), "z": safe_float(m.tvalues[t]), "p_value": safe_float(m.pvalues[t]),
             "odds_ratio": safe_float(np.exp(m.params[t])), "or_lower": safe_float(np.exp(ci.loc[t, 0])), "or_upper": safe_float(np.exp(ci.loc[t, 1]))}
            for t in m.params.index]
    prob = m.predict(Xc)
    auc = roc_auc_score(y, prob) if y.nunique() == 2 else float("nan")
    events = int(y.sum())
    epv = min(events, len(y) - events) / max(1, X.shape[1])
    assumptions = [{"name": "Events per variable ≥ 10", "passed": epv >= 10, "detail": f"{epv:.1f} events per predictor"},
                   {"name": "No (quasi-)separation", "passed": bool(np.isfinite(m.bse).all() and (m.bse < 50).all()), "detail": "Huge standard errors indicate separation"},
                   {"name": "Linearity in the log-odds", "passed": None, "detail": "Check numeric predictors (e.g. binned plots)"}]
    res = _result("Logistic regression", {"y": p["y"], "x": xcols, "success": succ}, int(m.nobs), assumptions,
                  {"LLR chi2": safe_float(m.llr), "df": int(m.df_model)}, m.llr_pvalue,
                  {"name": "McFadden pseudo-R²", "value": safe_float(m.prsquared)}, None,
                  f"Odds ratios describe how the odds of '{succ}' change per unit (or vs the reference category), holding the other terms fixed. "
                  f"Discrimination on the same data: AUC = {auc:.3f}.",
                  [CORR_CAVEAT, "Omitted variables can bias coefficients.", "AUC is in-sample; use the ML workspace for out-of-sample validation.", NONSIG_CAVEAT])
    res |= {"coefficients": rows, "formula": f"logit(P({p['y']} = {succ})) ~ " + " + ".join(xcols), "in_sample_auc": safe_float(auc)}
    return _with_charts(res, [forest_chart(rows, "odds_ratio", "or_lower", "or_upper", "Odds ratios (log scale)", 1.0, log=True)])


def regression_extras(df: pd.DataFrame, p: dict[str, Any], res: dict[str, Any]) -> dict[str, Any]:
    """Add HC3 robust SEs (optional), formula and residual / Cook's / forest diagnostics to linear_regression."""
    import statsmodels.api as sm

    xcols = p.get("x") or []
    xcols = [xcols] if isinstance(xcols, str) else list(xcols)
    y = pd.to_numeric(df[p["y"]], errors="coerce")
    X = pd.DataFrame({c: pd.to_numeric(df[c], errors="coerce") for c in xcols})
    sub = pd.concat([y.rename("__y"), X], axis=1).dropna()
    m = sm.OLS(sub["__y"], sm.add_constant(sub[xcols])).fit()
    res["formula"] = f"{p['y']} ~ " + " + ".join(xcols)
    res["df"] = {"model": safe_float(m.df_model), "residual": safe_float(m.df_resid)}
    coefs = res.get("coefficients") or []
    if str(p.get("robust", "")).upper() in ("HC3", "TRUE", "1"):
        r = m.get_robustcov_results(cov_type="HC3")
        ci = r.conf_int()
        names = list(m.params.index)
        coefs = [{**c, "std_err": safe_float(r.bse[i]), "t": safe_float(r.tvalues[i]), "p_value": safe_float(r.pvalues[i]),
                  "ci_lower": safe_float(ci[i, 0]), "ci_upper": safe_float(ci[i, 1])} for i, c in enumerate(coefs) if names[i] == c["term"]]
        res["coefficients"] = coefs
        res["robust_se"] = "HC3"
        res["limitations"] = ["Standard errors are heteroskedasticity-robust (HC3).", *res.get("limitations", [])]
    infl = m.get_influence()
    cooks = infl.cooks_distance[0]
    res["influential_rows"] = int((cooks > 4 / max(len(cooks), 1)).sum())
    try:
        from statsmodels.stats.diagnostic import het_breuschpagan

        bp = het_breuschpagan(m.resid, m.model.exog)[1]
        res["assumptions"] = [a for a in res["assumptions"] if not a["name"].startswith("Linearity")] + [
            {"name": "Constant variance (Breusch-Pagan)", "passed": bool(bp > 0.05), "detail": f"p={bp:.4g}" + ("" if bp > 0.05 else " — use robust (HC3) standard errors")},
            {"name": "Linearity", "passed": None, "detail": "Inspect the residual vs fitted plot"}]
    except Exception:  # noqa: BLE001
        pass
    return _with_charts(res, [*residual_charts(m.fittedvalues, m.resid, cooks),
                              forest_chart(coefs, "coef", "ci_lower", "ci_upper", "Coefficients with CI", 0.0)])


# ---------------------------------------------------------------- method selector (spec §28)
def recommend(question: str, outcome: str, predictor: str | None = None, groups: int | None = None,
              paired: bool = False, controls: bool = False, small_sample: bool = False) -> dict[str, Any]:
    """Rule table: research question + variable types → recommended test, alternatives, requirements."""
    q, o, pr = question, outcome, predictor or ""
    rec: list[tuple[str, str]] = []  # (test, why)
    alt: list[tuple[str, str]] = []
    unsuitable: list[tuple[str, str]] = []
    if q == "difference" and o == "numeric":
        if paired:
            rec = [("ttest_paired", "paired numeric before/after")]
            alt = [("wilcoxon", "differences clearly non-normal or ordinal")]
        elif (groups or 2) <= 2:
            rec = [("welch", "two independent groups; Welch does not assume equal variances")]
            alt = [("ttest_ind", "only if variances are known to be equal"), ("mann_whitney", "skewed data, outliers or small n")]
        else:
            rec = [("welch_anova", "≥3 groups; robust to unequal variances"), ("games_howell", "pairwise follow-up if significant")]
            alt = [("anova", "+ tukey_hsd if variances are equal"), ("kruskal", "+ dunn for skewed data or small groups")]
        if controls:
            rec = [("linear_regression", "difference while controlling for other variables (group as a dummy predictor)")] + rec
        unsuitable = [("chi_square", "the outcome is numeric, not categorical")]
    elif q in ("difference", "proportion") and o in ("binary", "categorical"):
        if paired:
            rec = [("mcnemar", "the same subjects measured twice on a yes/no outcome")]
        elif q == "proportion" and not pr:
            rec = [("proportion_one", "compare one proportion with a reference value")]
        elif o == "binary" and (groups or 2) <= 2:
            rec = [("fisher_exact" if small_sample else "proportion_two", "two groups, yes/no outcome" + (" with small counts" if small_sample else ""))]
            alt = [("chi_square", "equivalent for large samples"), ("fisher_exact", "any expected count < 5")]
        else:
            rec = [("chi_square", "categorical outcome across groups")]
            alt = [("fisher_exact", "2×2 table with small counts")]
        if controls:
            rec = [("logistic_regression", "binary outcome while controlling for other variables")] + rec
        unsuitable = [("anova", "requires a numeric outcome")]
    elif q == "association":
        if o == "numeric" and pr == "numeric":
            rec = [("pearson", "linear association between two numeric variables")]
            alt = [("spearman", "monotonic but non-linear, outliers or ordinal data")]
        else:
            rec = [("chi_square", "association between two categorical variables")]
            alt = [("fisher_exact", "2×2 table with small counts")]
    elif q == "prediction":
        rec = [("logistic_regression" if o in ("binary", "categorical") else "linear_regression", "explain an outcome with several predictors")]
        alt = [("ML workspace", "for out-of-sample predictive performance use 機器學習 instead")]
    elif q == "time_to_event":
        rec = []
        unsuitable = [("all current tests", "survival analysis (Kaplan-Meier / Cox) is planned as an experimental module")]
    else:
        raise bad_request("INVALID_PARAM", "question must be difference, proportion, association, prediction or time_to_event")
    from .statistics import TESTS

    def item(t: str, why: str) -> dict[str, Any]:
        info = TESTS.get(t, {})
        return {"test": t, "label": info.get("label", t), "needs": info.get("needs", {}), "why": why, "available": t in TESTS}

    return {"recommended": [item(*x) for x in rec], "alternatives": [item(*x) for x in alt],
            "not_suitable": [{"test": t, "why": w} for t, w in unsuitable],
            "requirements": REQUIREMENTS.get(q, []),
            "note": "建議只根據你描述的研究設計；專業模式可以忽略建議手動選擇，結果會保留假設檢查與警告。"}


REQUIREMENTS = {
    "difference": ["觀測值彼此獨立（同一個人只出現一次），配對資料除外", "每組至少數個觀測值；小樣本時檢定力很低", "比較 ≥3 組時，先看整體檢定再做事後比較"],
    "proportion": ["結果是是／否（或指定哪一個值算「成功」）", "每組成功與失敗次數都 ≥ 5，否則用 Fisher 精確檢定"],
    "association": ["兩個變數來自同一批觀測", "相關不代表因果"],
    "prediction": ["事件數／預測變數數 ≥ 10（邏輯斯迴歸）", "係數是條件關聯，不是因果效果"],
    "time_to_event": ["需要追蹤時間與事件是否發生的欄位"],
}


def reproducibility(alpha: float) -> dict[str, Any]:
    import scipy
    import statsmodels

    return {"scipy": scipy.__version__, "statsmodels": statsmodels.__version__, "numpy": np.__version__, "pandas": pd.__version__,
            "alpha": alpha, "random_seed": 0}
