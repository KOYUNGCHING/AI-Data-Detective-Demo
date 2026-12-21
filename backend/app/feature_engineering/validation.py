"""Feature validation (SRS §15.4): dtype, missing/inf, constant, distribution, target / future / group leakage.

Checks are deterministic. Where the system cannot be sure (e.g. whether a column is known at
prediction time) it says so and asks for a human decision instead of guessing.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..data_engine.leakage import target_reconstruction, target_separation
from ..data_engine.profiling import infer_semantic_type
from ..data_engine.utils import df_to_records, is_numeric, safe_float
from . import transforms as T


def _w(code: str, severity: str, message: str, **d: Any) -> dict[str, Any]:
    return {"code": code, "severity": severity, "message": message, **d}


def definition_checks(specs: list[dict[str, Any]], df: pd.DataFrame, target: str | None,
                      overrides: dict[str, str]) -> list[dict[str, Any]]:
    """Checks on the *definitions* — no computation needed."""
    out: list[dict[str, Any]] = []
    base = set(df.columns)
    for s in specs:
        t = T.TRANSFORMS[s["transform"]]
        srcs = [c for c in [*s["columns"], s["params"].get("order_by"), s["params"].get("group_by")] if c]
        if target and target in srcs:
            if s["transform"] == "group_agg" and s["columns"][1] == target:
                out.append(_w("TARGET_ENCODING_LEAK", "error",
                              f"「{s['name']}」用目標欄位 {target} 做分組統計 —— 這是 target encoding，會把答案帶進特徵。", feature=s["name"]))
            elif s["params"].get("order_by") == target or s["params"].get("group_by") == target:
                out.append(_w("TARGET_IN_SOURCE", "error", f"「{s['name']}」用目標欄位 {target} 排序或分組。", feature=s["name"]))
            elif s["transform"] in ("lag", "rolling_mean") and s["columns"][0] == target:
                out.append(_w("TARGET_HISTORY", "warning",
                              f"「{s['name']}」使用目標的過去值。只有在預測當下已知道前幾期結果時才合理，且必須用時間切分驗證。", feature=s["name"]))
            else:
                out.append(_w("TARGET_IN_SOURCE", "error", f"「{s['name']}」直接由目標欄位 {target} 計算 —— 確定洩漏。", feature=s["name"]))
        for c in srcs:
            if c in base and (overrides.get(c) or infer_semantic_type(c, df[c])) == "identifier" and s["transform"] != "group_agg":
                out.append(_w("IDENTIFIER_SOURCE", "warning", f"「{s['name']}」來自識別碼欄位 {c}，通常無法類推到新資料。", feature=s["name"]))
        if s["transform"] == "group_agg":
            g = s["columns"][0]
            if g in base:
                n = df[g].nunique(dropna=True)
                if n > 0.5 * max(len(df), 1):
                    out.append(_w("HIGH_CARDINALITY_GROUP", "warning",
                                  f"分組欄位 {g} 有 {n} 個不同值，大部分群組只有 1–2 筆；分組統計幾乎等於該列自己的值，容易過度擬合。", feature=s["name"]))
                if s["params"].get("agg", "mean") != "count":
                    out.append(_w("GROUP_LEAKAGE_RISK", "info",
                                  f"「{s['name']}」在訓練時只用訓練折的資料計算；如果同一個 {g} 會同時出現在訓練與測試，建議用 group_kfold 切分。", feature=s["name"]))
        if s["transform"] in ("lag", "rolling_mean"):
            out.append(_w("REQUIRES_TIME_SPLIT", "info",
                          f"「{s['name']}」依時間排序計算，評估模型時建議使用 timeseries 切分，避免用未來預測過去。", feature=s["name"]))
        if t.stateful:
            out.append(_w("FIT_IN_FOLD", "info",
                          f"「{s['name']}」（{t.label}）會從資料學習參數；用在模型訓練時，系統只在訓練折上學習。", feature=s["name"]))
    out.append(_w("PREDICTION_TIME_AVAILABILITY", "info",
                  "請確認每個來源欄位在「做預測的當下」就已經知道（例如退貨日期、結案狀態通常不是）。系統無法自動判斷這一點。"))
    return out


def output_checks(out_df: pd.DataFrame, new_cols: list[str], target: str | None, task: str | None) -> list[dict[str, Any]]:
    """Checks on the computed values of the new columns."""
    res: list[dict[str, Any]] = []
    n = max(len(out_df), 1)
    y = out_df[target] if target and target in out_df.columns else None
    for c in new_cols:
        s = out_df[c]
        miss = float(s.isna().mean())
        if miss == 1.0:
            res.append(_w("ALL_MISSING", "error", f"「{c}」全部是缺失值，請檢查參數或來源欄位。", feature=c))
            continue
        if miss > 0.3:
            res.append(_w("MANY_MISSING", "warning", f"「{c}」有 {miss:.0%} 缺失；訓練時會用中位數 / 眾數補。", feature=c))
        if s.nunique(dropna=True) <= 1:
            res.append(_w("CONSTANT_FEATURE", "warning", f"「{c}」只有一個值，沒有資訊量。", feature=c))
        if y is None:
            continue
        if is_numeric(s) and is_numeric(y) and (task in (None, "regression")):
            r = s.corr(pd.to_numeric(y, errors="coerce"))
            if r is not None and not np.isnan(r) and abs(r) > 0.98:
                res.append(_w("HIGH_TARGET_CORRELATION", "warning",
                              f"「{c}」與目標的相關 |r| = {abs(r):.3f}，幾乎等於答案；請確認它不是由結果推算出來的。", feature=c))
        elif task == "classification" or not is_numeric(y):
            sub = pd.DataFrame({"x": s.astype("string"), "y": y.astype("string")}).dropna()
            nx = sub["x"].nunique()
            if 1 < nx < max(len(sub) * 0.5, 3) and sub["y"].nunique() > 1 and (sub.groupby("x")["y"].nunique() == 1).all():
                res.append(_w("PERFECT_PREDICTOR", "warning", f"「{c}」的每個值都只對應一種目標類別 —— 可能是洩漏。", feature=c))
    if len(out_df) < 100:
        res.append(_w("SMALL_SAMPLE", "info", f"只有 {n} 列，分組統計與分箱的估計會很不穩定。"))
    return res


def column_stats(s: pd.Series) -> dict[str, Any]:
    d: dict[str, Any] = {"dtype": str(s.dtype), "missing_rate": safe_float(s.isna().mean()), "unique": int(s.nunique(dropna=True))}
    if is_numeric(s):
        x = pd.to_numeric(s, errors="coerce")
        d.update({"mean": safe_float(x.mean()), "std": safe_float(x.std()), "min": safe_float(x.min()), "max": safe_float(x.max())})
    else:
        d["top"] = [{"value": str(k), "count": int(v)} for k, v in s.astype("string").value_counts().head(5).items()]
    return d


def preview(df: pd.DataFrame, specs: list[dict[str, Any]], target: str | None, task: str | None,
            overrides: dict[str, str], sample_rows: int = 15) -> dict[str, Any]:
    """Fit on `df` (preview only) and report new columns, stats, before/after samples and validation."""
    states = T.fit_feature_set(df, specs)
    out = T.transform_feature_set(df, specs, states)
    new_cols = T.output_columns(list(df.columns), out)
    srcs = T.source_columns(specs, list(df.columns))
    warnings_ = definition_checks(specs, df, target, overrides) + output_checks(out, new_cols, target, task)
    if target and (task == "classification" or (task is None and not is_numeric(df[target]))):
        for hit in target_separation(df, [c for c in srcs if c != target], target):
            uses = [s["name"] for s in specs if hit["column"] in s["columns"]]
            how = f"{hit['column']} {hit['op']} {hit['other']}" if hit["other"] else f"{hit['column']} 本身"
            warnings_.append(_w(
                "TARGET_DERIVED_SOURCE", "error",
                f"{how} 在某個門檻就能把目標 {target} 的兩個類別完全分開 —— {hit['column']} 很可能是結果發生後才有的欄位，"
                f"或由目標算出來。受影響的特徵：{', '.join(uses) or '—'}。", feature=uses[0] if uses else hit["column"], source=hit["column"]))
    elif target and task in (None, "regression"):
        for hit in target_reconstruction(df, [c for c in srcs if c != target], target):
            uses = [s["name"] for s in specs if hit["column"] in s["columns"]]
            warnings_.append(_w(
                "TARGET_DERIVED_SOURCE", "error",
                f"來源欄位 {hit['column']} {hit['op']} {hit['other']} 與目標 {target} 的相關 |r| = {hit['r']:.4f}，"
                f"幾乎能還原答案 —— {hit['column']} 很可能是由目標算出來的（例如 租金 ÷ 坪數）。"
                f"受影響的特徵：{', '.join(uses) or '—'}。", feature=uses[0] if uses else hit["column"], source=hit["column"]))
    sample = out.head(sample_rows)
    return {
        "specs": specs,
        "new_columns": new_cols,
        "source_columns": srcs,
        "stateful": T.is_stateful(specs),
        "stateful_features": [s["name"] for s in specs if T.TRANSFORMS[s["transform"]].stateful],
        "column_stats": {c: column_stats(out[c]) for c in new_cols[:60]},
        "sample_before": df_to_records(sample[srcs[:12]]),
        "sample_after": df_to_records(sample[new_cols[:20]]),
        "warnings": warnings_,
        "has_errors": any(w["severity"] == "error" for w in warnings_),
        "rows": int(len(df)),
        "learned_state": states,
        "_frame": out,
    }
