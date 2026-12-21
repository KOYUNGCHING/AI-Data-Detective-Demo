"""Auto EDA (M04 / SRS §11). Controls chart count and samples large data."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from scipy import stats as sps

from . import visualization as viz
from .profiling import infer_semantic_type
from .utils import is_datetime, is_numeric, safe_float


def _semantic_map(df: pd.DataFrame, overrides: dict[str, str]) -> dict[str, str]:
    return {c: overrides.get(c) or infer_semantic_type(c, df[c]) for c in df.columns}


def univariate_numeric(s: pd.Series) -> dict[str, Any]:
    x = pd.to_numeric(s, errors="coerce").dropna()
    if not len(x):
        return {"count": 0}
    q1, q3 = np.percentile(x, [25, 75])
    return {
        "count": int(len(x)),
        "mean": safe_float(x.mean()),
        "median": safe_float(x.median()),
        "std": safe_float(x.std()),
        "variance": safe_float(x.var()),
        "min": safe_float(x.min()),
        "q1": safe_float(q1),
        "q3": safe_float(q3),
        "max": safe_float(x.max()),
        "iqr": safe_float(q3 - q1),
        "skewness": safe_float(x.skew()),
        "kurtosis": safe_float(x.kurt()),
    }


def run_eda(
    df_full: pd.DataFrame,
    overrides: dict[str, str] | None = None,
    columns: list[str] | None = None,
    target: str | None = None,
    sample_size: int = 50_000,
    max_charts: int = 16,
) -> dict[str, Any]:
    overrides = overrides or {}
    sampled = len(df_full) > sample_size
    df = df_full.sample(sample_size, random_state=42) if sampled else df_full
    if columns:
        keep = [c for c in columns if c in df.columns]
        if target and target in df.columns and target not in keep:
            keep.append(target)
        df = df[keep]
    sem = _semantic_map(df, overrides)

    charts: list[dict[str, Any]] = []
    univariate: dict[str, Any] = {}
    notes: list[str] = []
    if sampled:
        notes.append(f"圖表與統計是用 {len(df_full):,} 列中隨機抽樣的 {sample_size:,} 列計算（seed 42）。")

    def add_chart(kind: str, title: str, spec: dict[str, Any], columns_: list[str]) -> None:
        if len(charts) < max_charts:
            charts.append({"kind": kind, "title": title, "spec": spec, "columns": columns_})

    numeric_cols = [c for c, t in sem.items() if t == "numeric" and is_numeric(df[c])]
    cat_cols = [c for c, t in sem.items() if t in ("categorical", "boolean")]
    date_cols = [c for c, t in sem.items() if t == "datetime"]
    skipped = [c for c, t in sem.items() if t in ("identifier", "text", "constant")]
    if skipped:
        notes.append(f"已略過識別碼／文字／常數欄位：{'、'.join(skipped[:10])}{'…' if len(skipped) > 10 else ''}。")

    # ---- correlation first (most informative single chart)
    corr_cols = numeric_cols[:25]
    correlations: dict[str, Any] = {}
    if len(corr_cols) >= 2:
        pear = df[corr_cols].corr(method="pearson")
        spear = df[corr_cols].corr(method="spearman")
        add_chart("correlation_heatmap", "Correlation heatmap (Pearson)", viz.heatmap(pear, "Correlation heatmap (Pearson)"), corr_cols)
        pairs = []
        for i, a in enumerate(corr_cols):
            for b in corr_cols[i + 1 :]:
                pairs.append({"a": a, "b": b, "pearson": safe_float(pear.loc[a, b]), "spearman": safe_float(spear.loc[a, b])})
        pairs.sort(key=lambda p: abs(p["pearson"] or 0), reverse=True)
        correlations = {"top_pairs": pairs[:15], "method_note": "Correlation does not imply causation."}

    # ---- univariate
    for c in numeric_cols:
        univariate[c] = {"type": "numeric", **univariate_numeric(df[c])}
        add_chart("histogram", f"Distribution of {c}", viz.histogram(df[c], f"Distribution of {c}"), [c])
    for c in cat_cols:
        vc = df[c].astype("string").value_counts(dropna=True)
        top = vc.head(20)
        univariate[c] = {
            "type": "categorical",
            "cardinality": int(vc.size),
            "top": [{"value": str(k), "count": int(v), "proportion": safe_float(v / vc.sum())} for k, v in top.items()],
        }
        add_chart("bar", f"Frequency of {c}", viz.bar_counts(list(top.index), list(top.values), f"Frequency of {c} (top 20)", c), [c])
    for c in date_cols:
        d = pd.to_datetime(df[c], errors="coerce", format="mixed") if not is_datetime(df[c]) else df[c]
        d = d.dropna()
        if d.empty:
            continue
        span_days = (d.max() - d.min()).days
        freq = "D" if span_days <= 90 else "W" if span_days <= 730 else "MS"
        counts = d.dt.to_period({"D": "D", "W": "W", "MS": "M"}[freq]).value_counts().sort_index()
        univariate[c] = {"type": "datetime", "min": str(d.min()), "max": str(d.max()), "period": freq}
        add_chart("time_trend", f"Records over time ({c})", viz.line([str(p) for p in counts.index], list(counts.values), f"Records over time ({c})", c, "Count"), [c])

    # ---- bivariate with target
    bivariate: list[dict[str, Any]] = []
    if target and target in df.columns:
        t_sem = sem.get(target)
        for c in numeric_cols:
            if c == target:
                continue
            if t_sem == "numeric":
                sub = df[[c, target]].dropna()
                if len(sub) > 2:
                    r, p = sps.pearsonr(sub[c], sub[target])
                    bivariate.append({"x": c, "y": target, "kind": "numeric×numeric", "pearson_r": safe_float(r), "p_value": safe_float(p), "n": len(sub)})
                    add_chart("scatter", f"{c} vs {target}", viz.scatter(df[c], df[target], f"{c} vs {target}"), [c, target])
            elif t_sem in ("categorical", "boolean"):
                grp = df.groupby(df[target].astype("string"))[c].agg(["count", "mean", "median"]).reset_index()
                bivariate.append({"x": target, "y": c, "kind": "categorical×numeric", "groups": grp.to_dict(orient="records")})
                add_chart("box_by_group", f"{c} by {target}", viz.grouped_box(df, target, c, f"{c} by {target}"), [c, target])

    return {
        "row_count": int(len(df_full)),
        "sampled": sampled,
        "sample_size": int(len(df)),
        "semantic_types": sem,
        "univariate": univariate,
        "correlations": correlations,
        "bivariate": bivariate,
        "charts": charts,
        "notes": notes,
    }
