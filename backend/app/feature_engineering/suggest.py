"""Auto-suggest candidate features from schema, target and data types (M08 mode 3, SRS §15.3).

Rules are deliberately simple and explainable: every proposal says *why* it was suggested and what
the leakage risk is. When a target is given, proposals are ranked by mutual information estimated on
a sample — this is only a hint for ordering, not proof the feature helps (that is what CV is for).
"""
from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd
from sklearn.feature_selection import mutual_info_classif, mutual_info_regression

from ..data_engine.profiling import infer_semantic_type
from ..data_engine.utils import is_numeric, safe_float
from . import transforms as T

AMOUNT_RE = re.compile(r"(total|amount|charge|revenue|sales|spend|price|cost|金額|消費|營收|費用|總)", re.I)
DURATION_RE = re.compile(r"(month|tenure|year|day|count|qty|quantity|units|visits|orders|次數|數量|月|年資|天)", re.I)
MI_SAMPLE = 5000


def _semantics(df: pd.DataFrame, overrides: dict[str, str]) -> dict[str, str]:
    return {c: overrides.get(c) or infer_semantic_type(c, df[c]) for c in df.columns}


def _proposal(transform: str, columns: list[str], params: dict[str, Any], rationale: str, risk: str = "low") -> dict[str, Any]:
    spec = {"transform": transform, "columns": columns, "params": params}
    spec["name"] = T.default_name(spec)
    t = T.TRANSFORMS[transform]
    return {**spec, "label": t.label, "stateful": t.stateful, "rationale": rationale, "leakage_risk": risk,
            "prediction_time_available": "needs_review", "status": "draft"}


def suggest(df: pd.DataFrame, target: str | None, overrides: dict[str, str], task: str | None = None,
            max_n: int = 8) -> list[dict[str, Any]]:
    sem = _semantics(df, overrides)
    usable = [c for c in df.columns if c != target and sem[c] not in ("identifier", "text", "constant")]
    nums = [c for c in usable if sem[c] == "numeric" and is_numeric(df[c])]
    cats = [c for c in usable if sem[c] in ("categorical", "boolean")]
    dates = [c for c in usable if sem[c] == "datetime"]
    props: list[dict[str, Any]] = []

    for c in nums:
        x = pd.to_numeric(df[c], errors="coerce").dropna()
        if len(x) > 20 and x.min() >= 0 and safe_float(x.skew()) is not None and x.skew() > 1.0:
            props.append(_proposal("log1p", [c], {}, f"{c} 明顯右偏（偏態 {x.skew():.1f}），log 可以壓縮極端值，讓線性模型更穩定。"))

    amounts = [c for c in nums if AMOUNT_RE.search(c)]
    durations = [c for c in nums if DURATION_RE.search(c) and c not in amounts]
    for a in amounts[:2]:
        for b in durations[:2]:
            props.append(_proposal("ratio", [a, b], {}, f"{a} ÷ {b}：把累積量換成「每單位」的平均（例如平均月消費），常比原始總量更有鑑別力。"))

    for d in dates[:3]:
        props.append(_proposal("date_part", [d], {"parts": ["year", "month", "dayofweek", "is_weekend"]},
                               f"{d} 是日期，拆出月份、星期幾與週末，模型才看得到季節與週期。"))
    if len(dates) >= 2:
        a, b = dates[0], dates[1]
        props.append(_proposal("days_between", [b, a], {}, f"{b} 與 {a} 相差的天數（例如處理時間），請確認兩個日期在預測當下都已知。", "medium"))

    for c in cats:
        k = df[c].nunique(dropna=True)
        vc = df[c].astype("string").value_counts(normalize=True)
        if k > 15:
            props.append(_proposal("frequency_encode", [c], {}, f"{c} 有 {k} 個類別，頻率編碼用一個數字代表常見程度，比 one-hot 精簡。"))
        if k > 5 and (vc < 0.01).sum() >= 3:
            props.append(_proposal("rare_group", [c], {"min_share": 0.01}, f"{c} 有 {(vc < 0.01).sum()} 個占比 < 1% 的類別，合併成 Other 可減少雜訊。"))

    group_cols = [c for c in cats if 2 <= df[c].nunique(dropna=True) <= 50]
    for g in group_cols[:2]:
        for v in nums[:2]:
            props.append(_proposal("group_agg", [g, v], {"agg": "mean"},
                                   f"各 {g} 的平均 {v}：讓模型知道「這一群」的水準；只在訓練折計算，避免洩漏。", "medium"))

    seen: set[str] = set()
    uniq = []
    for p in props:
        # date_part / one_hot names are output *prefixes* equal to (or derived from) the source
        # column, so only check collisions for transforms that output exactly `name`.
        prefix_named = p["transform"] in ("date_part", "one_hot")
        if p["name"] not in seen and (prefix_named or p["name"] not in df.columns):
            seen.add(p["name"])
            uniq.append(p)
    if target and target in df.columns and uniq:
        _score(df, uniq, target, task)
        uniq.sort(key=lambda p: p.get("score") or 0, reverse=True)
    return uniq[:max_n]


def _score(df: pd.DataFrame, props: list[dict[str, Any]], target: str, task: str | None) -> None:
    work = df.loc[df[target].notna()]
    if len(work) > MI_SAMPLE:
        work = work.sample(MI_SAMPLE, random_state=0)
    y = work[target]
    classification = task == "classification" or not is_numeric(y) or y.nunique() <= 15
    for p in props:
        try:
            spec = {k: p[k] for k in ("name", "transform", "columns", "params")}
            out = T.transform_feature_set(work, [spec], T.fit_feature_set(work, [spec]))
            cols = T.output_columns(list(work.columns), out)
            X = out[cols].apply(lambda s: pd.to_numeric(s, errors="coerce") if is_numeric(s) else s.astype("category").cat.codes)
            X = X.fillna(X.median(numeric_only=True)).fillna(0)
            mi = (mutual_info_classif(X, y.astype("string"), random_state=0) if classification
                  else mutual_info_regression(X, pd.to_numeric(y, errors="coerce").fillna(y.median()), random_state=0))
            p["score"] = safe_float(float(np.max(mi)))
        except Exception:  # noqa: BLE001 — a proposal that cannot be scored is kept, just unranked
            p["score"] = None
    for p in props:
        p["score_note"] = "與目標的 mutual information（以全部資料抽樣估計，只用來排序，不代表模型一定會變好）"
