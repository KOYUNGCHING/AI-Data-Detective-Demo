"""Statistics consultant tools (AGENT_SPEC §8.3, §9): choose a test from the data, check its assumptions."""
from __future__ import annotations

from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field
from scipy import stats as sps

from ...core.errors import AppError
from ...data_engine.profiling import infer_semantic_type
from ...data_engine.statistics import TESTS
from ...data_engine.stats_extra import recommend
from ...storage import datasets as svc
from .registry import ToolContext, ToolResult, tool

POST_HOC = {"welch_anova": "games_howell", "anova": "tukey_hsd", "kruskal": "dunn"}


def var_kind(s: pd.Series, name: str) -> str:
    sem = infer_semantic_type(name, s)
    if sem in ("numeric",) and pd.api.types.is_numeric_dtype(s) and s.nunique() > 2:
        return "numeric"
    if s.dropna().nunique() == 2:
        return "binary"
    return "categorical"


def normality(x: pd.Series) -> dict[str, Any]:
    x = pd.to_numeric(x, errors="coerce").dropna()
    if len(x) < 8:
        return {"n": int(len(x)), "skew": None, "shapiro_p": None, "normal_enough": None}
    sample = x.sample(min(len(x), 5000), random_state=0)
    p = float(sps.shapiro(sample).pvalue) if len(sample) >= 3 else None
    skew = float(sps.skew(x))
    # with n ≥ 30 the t-procedures tolerate mild non-normality; strong skew still matters
    ok = (abs(skew) < 1) if len(x) >= 30 else (p is not None and p >= 0.05)
    return {"n": int(len(x)), "skew": round(skew, 3), "shapiro_p": p, "normal_enough": bool(ok)}


def group_checks(df: pd.DataFrame, value: str, group: str) -> dict[str, Any]:
    v = pd.to_numeric(df[value], errors="coerce")
    g = df[group].astype("string")
    groups = {str(k): v[g == k].dropna() for k in g.dropna().unique()}
    groups = {k: x for k, x in groups.items() if len(x) > 0}
    sizes = {k: int(len(x)) for k, x in groups.items()}
    norm = {k: normality(x) for k, x in groups.items()}
    lev_p = None
    if len(groups) >= 2 and all(len(x) >= 2 for x in groups.values()):
        lev_p = float(sps.levene(*groups.values(), center="median").pvalue)
    return {"groups": len(groups), "sizes": sizes, "min_size": min(sizes.values()) if sizes else 0, "normality": norm,
            "levene_p": lev_p, "equal_variances": None if lev_p is None else lev_p >= 0.05,
            "all_normal_enough": all(n.get("normal_enough") for n in norm.values() if n.get("normal_enough") is not None)}


class ChooseArgs(BaseModel):
    goal: Literal["difference", "association", "proportion", "prediction"] = "difference"
    outcome: str = Field(..., description="Outcome column (numeric or categorical)")
    group: str | None = Field(None, description="Grouping / predictor column")
    paired: bool = False


def params_for(test: str, outcome: str, group: str | None) -> dict[str, Any]:
    needs = TESTS.get(test, {}).get("needs", {})
    p: dict[str, Any] = {}
    if "value_column" in needs:
        p["value_column"] = outcome
    if "group_column" in needs and group:
        p["group_column"] = group
    if "x" in needs and "y" in needs:
        if "list" in str(needs["x"]):
            p.update({"y": outcome, "x": [group] if group else []})
        else:
            p.update({"x": group or outcome, "y": outcome})
    return p


@tool("choose_test", "Choose a statistical test from the research question AND the data (types, groups, sizes, normality, variances).",
      ChooseArgs, "none", timeout_s=30, agents=("stats", "analyst"))
def choose_test(ctx: ToolContext, a: ChooseArgs) -> ToolResult:
    _v, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    for c in (a.outcome, a.group):
        if c and c not in df.columns:
            raise AppError("COLUMN_NOT_FOUND", f"Column not found: {c}")
    o_kind = var_kind(df[a.outcome], a.outcome)
    p_kind = var_kind(df[a.group], a.group) if a.group else None
    reasons: list[str] = []
    checks: dict[str, Any] = {}
    goal = a.goal
    if goal == "difference" and o_kind == "numeric" and p_kind == "numeric":
        goal = "association"
        reasons.append("兩個變數都是數值，改成看關聯（相關）")
    groups = None
    small = False
    if goal == "difference" and o_kind == "numeric" and a.group:
        checks = group_checks(df, a.outcome, a.group)
        groups, small = checks["groups"], checks["min_size"] < 30
        if groups < 2:
            raise AppError("INVALID_GROUPS", f"{a.group} 只有 {groups} 組，無法比較")
    if goal in ("difference", "proportion") and o_kind in ("binary", "categorical") and a.group:
        tab = pd.crosstab(df[a.outcome], df[a.group])
        small = bool((tab.values < 5).any())
        groups = int(tab.shape[1])
    rec = recommend(goal if goal != "proportion" else "proportion", o_kind, p_kind, groups, a.paired, False, small)
    chosen = rec["recommended"][0]["test"] if rec["recommended"] else None
    # data-driven adjustment: strongly skewed groups with small samples → rank-based test
    if chosen in ("welch", "ttest_ind") and checks and not checks["all_normal_enough"] and small:
        chosen = "mann_whitney"
        reasons.append("組內資料明顯偏態且樣本小，改用不需要常態假設的 Mann-Whitney U")
    if chosen in ("welch_anova", "anova") and checks and not checks["all_normal_enough"] and small:
        chosen = "kruskal"
        reasons.append("組內資料明顯偏態且樣本小，改用 Kruskal-Wallis")
    if chosen == "welch_anova" and checks and checks.get("equal_variances"):
        reasons.append(f"Levene 檢定 p = {checks['levene_p']:.3g}，變異數差異不大；Welch's ANOVA 仍然適用（也可以用一般 ANOVA）")
    if chosen:
        why = next((x["why"] for x in rec["recommended"] if x["test"] == chosen), None)
        if why:
            reasons.insert(0, why)
    return ToolResult(summary={
        "goal": goal, "outcome": a.outcome, "outcome_kind": o_kind, "group": a.group, "group_kind": p_kind,
        "recommended": chosen, "params": params_for(chosen, a.outcome, a.group) if chosen else {},
        "post_hoc": POST_HOC.get(chosen or ""), "reasons": reasons,
        "alternatives": [x["test"] for x in rec["alternatives"]], "requirements": rec["requirements"],
        "checks": {k: v for k, v in checks.items() if k != "normality"} | ({"skew": {k: n["skew"] for k, n in checks.get("normality", {}).items()}} if checks else {}),
    })


class AssumptionArgs(BaseModel):
    value_column: str
    group_column: str | None = None


@tool("check_assumptions", "Normality (skew, Shapiro) per group and equal variances (Levene) for a numeric column.",
      AssumptionArgs, "none", timeout_s=30, agents=("stats",))
def check_assumptions(ctx: ToolContext, a: AssumptionArgs) -> ToolResult:
    _v, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    if a.value_column not in df.columns or (a.group_column and a.group_column not in df.columns):
        raise AppError("COLUMN_NOT_FOUND", "Column not found")
    if a.group_column:
        return ToolResult(summary=group_checks(df, a.value_column, a.group_column))
    return ToolResult(summary={"normality": normality(df[a.value_column])})


EFFECT_BANDS = {  # (small, medium, large)
    "Cohen's d": (0.2, 0.5, 0.8), "Cohen's dz": (0.2, 0.5, 0.8), "Cohen's h": (0.2, 0.5, 0.8), "r": (0.1, 0.3, 0.5),
    "rank-biserial r": (0.1, 0.3, 0.5), "Cramér's V": (0.1, 0.3, 0.5), "η²": (0.01, 0.06, 0.14), "ω²": (0.01, 0.06, 0.14),
    "ε² (epsilon-squared)": (0.01, 0.06, 0.14), "R²": (0.02, 0.13, 0.26), "McFadden pseudo-R²": (0.02, 0.1, 0.2),
}


def effect_magnitude(effect: dict[str, Any] | None) -> str | None:
    if not effect or effect.get("value") is None or effect.get("name") not in EFFECT_BANDS:
        return None
    v = abs(float(effect["value"]))
    s, m, l_ = EFFECT_BANDS[effect["name"]]
    return "很小" if v < s else "小" if v < m else "中等" if v < l_ else "大"




class AnalysisArgs(BaseModel):
    analysis_id: str = Field(..., max_length=40)


@tool("get_analysis", "A statistical test result that was already run (method, p, effect size, assumptions, post-hoc), to explain it.",
      AnalysisArgs, "none", timeout_s=5, agents=("stats",))
def get_analysis(_ctx: ToolContext, a: AnalysisArgs) -> ToolResult:
    from ...storage.db import AnalysisRun, session_scope
    from ...storage.scope import get_scoped

    with session_scope() as s:
        r = get_scoped(s, AnalysisRun, a.analysis_id, "Analysis")
        if not str(r.type).startswith("stat:"):
            raise AppError("NOT_A_TEST", "這不是統計檢定的結果")
        res = dict(r.result or {})
    keep = {k: res.get(k) for k in ("method", "variables", "sample_size", "test_statistic", "p_value", "effect_size", "confidence_interval",
                                    "interpretation", "limitations", "post_hoc", "omnibus", "alpha")}
    keep["assumptions"] = [{"name": x.get("name"), "passed": x.get("passed")} for x in res.get("assumptions") or []]
    return ToolResult(summary={"analysis_id": a.analysis_id, **keep})
