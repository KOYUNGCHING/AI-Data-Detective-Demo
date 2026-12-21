"""Feature transformation catalog (M08 / SRS §15.2).

A feature is described by a JSON *spec*::

    {"name": "Revenue__log1p", "transform": "log1p", "columns": ["Revenue"], "params": {}}

Two kinds of transforms:

* **stateless** — each row is computed from that row alone (log, ratio, date parts, fixed bins, lags
  within the same frame). Safe to write into a dataset version.
* **stateful** — the transform *learns* something from the data (mean/std, quantile edges, category
  list, group means). It MUST be fit on the training fold only and then applied to validation/test
  (SRS §15.5). `fit_feature_set` / `transform_feature_set` keep fit and apply separate, and the ML
  pipeline (`pipeline.FeaturePrep`) calls them inside every fold.

Specs are applied in order, so a later spec may use a column created by an earlier one.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from ..core.errors import bad_request
from ..data_engine.utils import is_datetime, is_numeric, safe_float

MAX_SPECS = 30
MAX_ONE_HOT = 20
DATE_PARTS = ("year", "quarter", "month", "day", "dayofweek", "is_weekend", "hour")
GROUP_AGGS = ("mean", "median", "sum", "count", "min", "max", "std")
NAME_RE = re.compile(r"^[^\x00-\x1f]{1,120}$")

FitFn = Callable[[pd.DataFrame, dict[str, Any]], dict[str, Any]]
ApplyFn = Callable[[pd.DataFrame, dict[str, Any], dict[str, Any]], dict[str, pd.Series]]


@dataclass
class Transform:
    name: str
    label: str
    category: str  # numeric | categorical | datetime | interaction | aggregate | time_series
    stateful: bool
    n_columns: int | tuple[int, int]  # exact count or (min, max)
    column_kind: str  # numeric | categorical | datetime | any
    params: dict[str, str]
    description: str
    apply: ApplyFn
    fit: FitFn | None = None
    default_suffix: str = ""


TRANSFORMS: dict[str, Transform] = {}


def transform(name: str, label: str, category: str, *, stateful: bool, n_columns: int | tuple[int, int], column_kind: str,
              description: str, params: dict[str, str] | None = None, suffix: str = "",
              fit: FitFn | None = None) -> Callable[[ApplyFn], ApplyFn]:
    def deco(fn: ApplyFn) -> ApplyFn:
        TRANSFORMS[name] = Transform(name, label, category, stateful, n_columns, column_kind, params or {}, description,
                                     fn, fit, suffix or name)
        return fn

    return deco


# ---------------------------------------------------------------- helpers
def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce").astype(float)


def _cat(s: pd.Series) -> pd.Series:
    return s.astype("string")


def _dt(s: pd.Series) -> pd.Series:
    return s if is_datetime(s) else pd.to_datetime(s, errors="coerce")


def _clean(x: pd.Series) -> pd.Series:
    return x.replace([np.inf, -np.inf], np.nan)


# ---------------------------------------------------------------- numeric (stateless)
@transform("log1p", "log(1+x)", "numeric", stateful=False, n_columns=1, column_kind="numeric",
           description="壓縮右偏分布（金額、次數）。x ≤ -1 會變成缺失。")
def _log1p(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    x = _num(df[spec["columns"][0]])
    return {spec["name"]: _clean(np.log1p(x.where(x > -1)))}


@transform("sqrt", "平方根", "numeric", stateful=False, n_columns=1, column_kind="numeric",
           description="較溫和的右偏壓縮。負值會變成缺失。")
def _sqrt(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    x = _num(df[spec["columns"][0]])
    return {spec["name"]: np.sqrt(x.where(x >= 0))}


@transform("power", "次方（多項式）", "numeric", stateful=False, n_columns=1, column_kind="numeric",
           description="x² 或 x³，讓線性模型能學到曲線關係。", params={"degree": "2 | 3"})
def _power(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    d = int(spec["params"].get("degree", 2))
    if d not in (2, 3):
        raise bad_request("INVALID_PARAM", "degree must be 2 or 3")
    return {spec["name"]: _clean(_num(df[spec["columns"][0]]) ** d)}


@transform("bin_fixed", "自訂分箱", "numeric", stateful=False, n_columns=1, column_kind="numeric",
           description="依你給的切點分組（例如年齡 0,18,35,60,120）。切點固定，不會從資料學習。",
           params={"edges": "list[number]（遞增）", "labels": "list[str]（選填，數量 = 切點數 - 1）"})
def _bin_fixed(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    edges = [float(e) for e in spec["params"].get("edges") or []]
    if len(edges) < 2 or any(b <= a for a, b in zip(edges, edges[1:], strict=False)):
        raise bad_request("INVALID_PARAM", "edges must be at least 2 strictly increasing numbers")
    labels = spec["params"].get("labels") or None
    if labels and len(labels) != len(edges) - 1:
        raise bad_request("INVALID_PARAM", "labels must have len(edges) - 1 items")
    out = pd.cut(_num(df[spec["columns"][0]]), bins=edges, labels=labels, include_lowest=True)
    return {spec["name"]: out.astype("string")}


# ---------------------------------------------------------------- numeric (stateful)
def _fit_standardize(df: pd.DataFrame, spec: dict[str, Any]) -> dict[str, Any]:
    x = _num(df[spec["columns"][0]])
    return {"mean": safe_float(x.mean()), "std": safe_float(x.std(ddof=0))}


@transform("standardize", "標準化 (z-score)", "numeric", stateful=True, n_columns=1, column_kind="numeric",
           description="(x - 平均) / 標準差。平均與標準差只從訓練資料學習。", fit=_fit_standardize, suffix="z")
def _standardize(df: pd.DataFrame, spec: dict[str, Any], st: dict[str, Any]) -> dict[str, pd.Series]:
    std = st.get("std") or 0.0
    x = _num(df[spec["columns"][0]])
    return {spec["name"]: (x - (st.get("mean") or 0.0)) / std if std > 0 else x * 0.0}


def _fit_minmax(df: pd.DataFrame, spec: dict[str, Any]) -> dict[str, Any]:
    x = _num(df[spec["columns"][0]])
    return {"min": safe_float(x.min()), "max": safe_float(x.max())}


@transform("minmax", "Min-Max 縮放", "numeric", stateful=True, n_columns=1, column_kind="numeric",
           description="縮放到 0–1。最小值與最大值只從訓練資料學習，新資料可能超出 0–1。", fit=_fit_minmax)
def _minmax(df: pd.DataFrame, spec: dict[str, Any], st: dict[str, Any]) -> dict[str, pd.Series]:
    lo, hi = st.get("min"), st.get("max")
    x = _num(df[spec["columns"][0]])
    if lo is None or hi is None or hi <= lo:
        return {spec["name"]: x * 0.0}
    return {spec["name"]: (x - lo) / (hi - lo)}


def _fit_robust(df: pd.DataFrame, spec: dict[str, Any]) -> dict[str, Any]:
    x = _num(df[spec["columns"][0]])
    return {"median": safe_float(x.median()), "iqr": safe_float(x.quantile(0.75) - x.quantile(0.25))}


@transform("robust_scale", "Robust 縮放", "numeric", stateful=True, n_columns=1, column_kind="numeric",
           description="(x - 中位數) / IQR，對離群值較不敏感。", fit=_fit_robust, suffix="robust")
def _robust(df: pd.DataFrame, spec: dict[str, Any], st: dict[str, Any]) -> dict[str, pd.Series]:
    iqr = st.get("iqr") or 0.0
    x = _num(df[spec["columns"][0]])
    return {spec["name"]: (x - (st.get("median") or 0.0)) / iqr if iqr > 0 else x * 0.0}


def _fit_quantile_bins(df: pd.DataFrame, spec: dict[str, Any]) -> dict[str, Any]:
    n = int(spec["params"].get("n_bins", 4))
    if not 2 <= n <= 20:
        raise bad_request("INVALID_PARAM", "n_bins must be between 2 and 20")
    x = _num(df[spec["columns"][0]]).dropna()
    edges = sorted(set(np.quantile(x, np.linspace(0, 1, n + 1)).tolist())) if len(x) else []
    return {"edges": [safe_float(e) for e in edges]}


@transform("bin_quantile", "分位數分箱", "numeric", stateful=True, n_columns=1, column_kind="numeric",
           description="依訓練資料的分位數切成 n 組（每組筆數相近）。", params={"n_bins": "2–20，預設 4"},
           fit=_fit_quantile_bins, suffix="qbin")
def _bin_quantile(df: pd.DataFrame, spec: dict[str, Any], st: dict[str, Any]) -> dict[str, pd.Series]:
    edges = [e for e in st.get("edges") or [] if e is not None]
    x = _num(df[spec["columns"][0]])
    if len(edges) < 2:
        return {spec["name"]: pd.Series(pd.NA, index=df.index, dtype="string")}
    inner = edges[1:-1]  # open-ended outer bins so unseen extremes still get a bin
    codes = np.searchsorted(inner, x.to_numpy(), side="right")
    out = pd.Series([f"Q{c + 1}" for c in codes], index=df.index, dtype="string")
    return {spec["name"]: out.mask(x.isna())}


# ---------------------------------------------------------------- interactions (stateless)
def _pair(df: pd.DataFrame, spec: dict[str, Any]) -> tuple[pd.Series, pd.Series]:
    a, b = spec["columns"]
    return _num(df[a]), _num(df[b])


@transform("ratio", "相除 A / B", "interaction", stateful=False, n_columns=2, column_kind="numeric",
           description="例如 總消費 / 月數 = 平均月消費。B = 0 時為缺失。", suffix="per")
def _ratio(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    a, b = _pair(df, spec)
    return {spec["name"]: _clean(a / b.where(b != 0))}


@transform("product", "相乘 A × B", "interaction", stateful=False, n_columns=2, column_kind="numeric",
           description="交互作用，例如 單價 × 數量。", suffix="x")
def _product(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    a, b = _pair(df, spec)
    return {spec["name"]: _clean(a * b)}


@transform("difference", "相減 A − B", "interaction", stateful=False, n_columns=2, column_kind="numeric",
           description="例如 實際 − 預算。", suffix="minus")
def _difference(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    a, b = _pair(df, spec)
    return {spec["name"]: _clean(a - b)}


# ---------------------------------------------------------------- categorical (stateful)
def _fit_one_hot(df: pd.DataFrame, spec: dict[str, Any]) -> dict[str, Any]:
    k = int(spec["params"].get("top_k", 10))
    if not 1 <= k <= MAX_ONE_HOT:
        raise bad_request("INVALID_PARAM", f"top_k must be between 1 and {MAX_ONE_HOT}")
    vc = _cat(df[spec["columns"][0]]).value_counts()
    return {"categories": [str(c) for c in vc.index[:k]]}


@transform("one_hot", "One-hot 編碼", "categorical", stateful=True, n_columns=1, column_kind="categorical",
           description="每個常見類別一個 0/1 欄位（最多 top_k 個，其餘都是 0）。類別清單只從訓練資料學習。"
                       "訓練模型時系統本來就會自動 one-hot，這個主要用來在資料裡看得到結果。",
           params={"top_k": f"1–{MAX_ONE_HOT}，預設 10"}, fit=_fit_one_hot, suffix="is")
def _one_hot(df: pd.DataFrame, spec: dict[str, Any], st: dict[str, Any]) -> dict[str, pd.Series]:
    s = _cat(df[spec["columns"][0]])
    return {f"{spec['name']}_{c}": (s == c).fillna(False).astype(int) for c in st.get("categories", [])}


def _fit_frequency(df: pd.DataFrame, spec: dict[str, Any]) -> dict[str, Any]:
    vc = _cat(df[spec["columns"][0]]).value_counts(normalize=True)
    return {"freq": {str(k): float(v) for k, v in vc.items()}}


@transform("frequency_encode", "頻率編碼", "categorical", stateful=True, n_columns=1, column_kind="categorical",
           description="把類別換成它在訓練資料出現的比例；沒看過的類別 = 0。適合類別很多的欄位。", fit=_fit_frequency, suffix="freq")
def _frequency(df: pd.DataFrame, spec: dict[str, Any], st: dict[str, Any]) -> dict[str, pd.Series]:
    s = _cat(df[spec["columns"][0]])
    return {spec["name"]: s.map(st.get("freq", {})).astype(float).fillna(0.0).where(s.notna())}


def _fit_rare(df: pd.DataFrame, spec: dict[str, Any]) -> dict[str, Any]:
    share = float(spec["params"].get("min_share", 0.01))
    if not 0 < share < 0.5:
        raise bad_request("INVALID_PARAM", "min_share must be between 0 and 0.5")
    vc = _cat(df[spec["columns"][0]]).value_counts(normalize=True)
    return {"keep": [str(k) for k, v in vc.items() if v >= share]}


@transform("rare_group", "少數類別合併", "categorical", stateful=True, n_columns=1, column_kind="categorical",
           description="出現比例低於 min_share 的類別合併成 Other。", params={"min_share": "0–0.5，預設 0.01", "other_label": "預設 Other"},
           fit=_fit_rare, suffix="grouped")
def _rare(df: pd.DataFrame, spec: dict[str, Any], st: dict[str, Any]) -> dict[str, pd.Series]:
    s = _cat(df[spec["columns"][0]])
    other = str(spec["params"].get("other_label") or "Other")
    keep = set(st.get("keep", []))
    return {spec["name"]: s.where(s.isin(keep) | s.isna(), other)}


# ---------------------------------------------------------------- datetime (stateless)
@transform("date_part", "日期拆解", "datetime", stateful=False, n_columns=1, column_kind="datetime",
           description="拆出年、季、月、日、星期幾、是否週末、小時。", params={"parts": f"list，可選 {', '.join(DATE_PARTS)}"})
def _date_part(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    parts = spec["params"].get("parts") or ["year", "month", "dayofweek"]
    bad = [p for p in parts if p not in DATE_PARTS]
    if bad:
        raise bad_request("INVALID_PARAM", f"Unknown date parts {bad}; use {list(DATE_PARTS)}")
    d = _dt(df[spec["columns"][0]])
    out: dict[str, pd.Series] = {}
    for p in parts:
        if p == "is_weekend":
            v = (d.dt.day_of_week >= 5).astype("Int64").where(d.notna())
        else:  # keep the public part names ("dayofweek") but use pandas' non-deprecated accessors
            v = getattr(d.dt, {"dayofweek": "day_of_week", "dayofyear": "day_of_year"}.get(p, p)).astype("Int64")
        out[f"{spec['name']}_{p}"] = v.astype(float)
    return out


@transform("days_between", "日期間隔（天）", "datetime", stateful=False, n_columns=(1, 2), column_kind="datetime",
           description="兩個日期欄相差幾天（A − B）；只給一欄時，與你指定的固定參考日相減。"
                       "不提供「今天」：結果會隨執行日期改變，無法重現。",
           params={"reference_date": "YYYY-MM-DD（只有一欄時必填）"}, suffix="days")
def _days_between(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    cols = spec["columns"]
    a = _dt(df[cols[0]])
    if len(cols) == 2:
        b = _dt(df[cols[1]])
    else:
        ref = spec["params"].get("reference_date")
        if not ref:
            raise bad_request("PARAM_REQUIRED", "reference_date is required when only one date column is given")
        try:
            b = pd.Series(pd.Timestamp(ref), index=df.index)
        except ValueError as e:
            raise bad_request("INVALID_PARAM", f"reference_date '{ref}' is not a valid date") from e
        if a.dt.tz is not None:
            b = b.dt.tz_localize(a.dt.tz)
    return {spec["name"]: (a - b).dt.total_seconds() / 86400.0}


# ---------------------------------------------------------------- group aggregates (stateful)
def _fit_group(df: pd.DataFrame, spec: dict[str, Any]) -> dict[str, Any]:
    g, v = spec["columns"]
    agg = spec["params"].get("agg", "mean")
    if agg not in GROUP_AGGS:
        raise bad_request("INVALID_PARAM", f"agg must be one of {list(GROUP_AGGS)}")
    work = pd.DataFrame({"g": _cat(df[g]), "v": _num(df[v])}).dropna(subset=["g"])
    res = work.groupby("g")["v"].agg(agg)
    return {"values": {str(k): safe_float(x) for k, x in res.items()}, "agg": agg}


@transform("group_agg", "分組聚合", "aggregate", stateful=True, n_columns=2, column_kind="any",
           description="依第 1 欄分組，計算第 2 欄（數值）的統計量，再對回每一列。例如「各店平均營收」。"
                       "統計量只從訓練資料計算；第 2 欄不可以是目標欄位（那就是 target encoding 洩漏）。",
           params={"agg": f"{' | '.join(GROUP_AGGS)}，預設 mean"}, fit=_fit_group, suffix="by")
def _group_agg(df: pd.DataFrame, spec: dict[str, Any], st: dict[str, Any]) -> dict[str, pd.Series]:
    g = _cat(df[spec["columns"][0]])
    return {spec["name"]: g.map(st.get("values", {})).astype(float)}


# ---------------------------------------------------------------- time series (row-ordered, stateless)
def _shifted(df: pd.DataFrame, spec: dict[str, Any], op: Callable[[pd.core.groupby.SeriesGroupBy | pd.Series], pd.Series]) -> pd.Series:
    """Sort by order_by (stable), apply `op` per group on the value column, then restore the original row order."""
    p = spec["params"]
    order_by, group_by = p.get("order_by"), p.get("group_by")
    if not order_by:
        raise bad_request("PARAM_REQUIRED", "order_by (a time column) is required so 'previous' rows are well defined")
    for c in (order_by, group_by):
        if c and c not in df.columns:
            raise bad_request("COLUMN_NOT_FOUND", f"Column '{c}' not found")
    work = pd.DataFrame({"v": _num(df[spec["columns"][0]]), "o": df[order_by]}, index=df.index)
    if group_by:
        work["g"] = _cat(df[group_by]).fillna("<NA>")
    work = work.sort_values("o", kind="stable")
    res = op(work.groupby("g")["v"] if group_by else work["v"])
    return res.reindex(df.index)


@transform("lag", "前 n 期的值 (lag)", "time_series", stateful=False, n_columns=1, column_kind="numeric",
           description="依時間排序後取前 n 筆的值（可依群組，例如同一位客戶）。只用到過去的資料。",
           params={"order_by": "時間欄位（必填）", "group_by": "群組欄位（選填）", "periods": "1–365，預設 1"})
def _lag(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    n = int(spec["params"].get("periods", 1))
    if not 1 <= n <= 365:
        raise bad_request("INVALID_PARAM", "periods must be between 1 and 365")
    return {spec["name"]: _shifted(df, spec, lambda s: s.shift(n))}


@transform("rolling_mean", "移動平均（不含當期）", "time_series", stateful=False, n_columns=1, column_kind="numeric",
           description="前 window 筆的平均，不包含當期本身，避免用到「現在」的答案。",
           params={"order_by": "時間欄位（必填）", "group_by": "群組欄位（選填）", "window": "2–365，預設 3"}, suffix="roll")
def _rolling(df: pd.DataFrame, spec: dict[str, Any], _st: dict[str, Any]) -> dict[str, pd.Series]:
    w = int(spec["params"].get("window", 3))
    if not 2 <= w <= 365:
        raise bad_request("INVALID_PARAM", "window must be between 2 and 365")

    def op(s: Any) -> pd.Series:
        if isinstance(s, pd.Series):
            return s.shift(1).rolling(w, min_periods=1).mean()
        return s.transform(lambda x: x.shift(1).rolling(w, min_periods=1).mean())

    return {spec["name"]: _shifted(df, spec, op)}


# ---------------------------------------------------------------- engine
def default_name(spec: dict[str, Any]) -> str:
    t = TRANSFORMS[spec["transform"]]
    cols = spec["columns"]
    p = spec.get("params") or {}
    if spec["transform"] == "group_agg":
        return f"{cols[1]}__{p.get('agg', 'mean')}_by_{cols[0]}"
    if spec["transform"] == "lag":
        return f"{cols[0]}__lag{p.get('periods', 1)}"
    if spec["transform"] == "rolling_mean":
        return f"{cols[0]}__roll{p.get('window', 3)}"
    if spec["transform"] == "date_part":
        return cols[0]  # outputs are <column>_<part>
    if spec["transform"] == "one_hot":
        return f"{cols[0]}_is"  # outputs are <column>_is_<category>
    if spec["transform"] == "power":
        return f"{cols[0]}__pow{p.get('degree', 2)}"
    if len(cols) == 2:
        return f"{cols[0]}__{t.default_suffix}__{cols[1]}"
    return f"{cols[0]}__{t.default_suffix}"


def normalize_spec(raw: Any, available: list[str]) -> dict[str, Any]:
    """Validate one spec against the catalog and the columns available at this point of the chain."""
    if not isinstance(raw, dict):
        raise bad_request("INVALID_SPEC", "Each feature spec must be an object")
    name_t = raw.get("transform")
    if name_t not in TRANSFORMS:
        raise bad_request("UNKNOWN_TRANSFORM", f"Unknown transform '{name_t}'", available=list(TRANSFORMS))
    t = TRANSFORMS[name_t]
    cols = raw.get("columns") or []
    if isinstance(cols, str):
        cols = [cols]
    lo, hi = (t.n_columns, t.n_columns) if isinstance(t.n_columns, int) else t.n_columns
    if not lo <= len(cols) <= hi:
        need = str(lo) if lo == hi else f"{lo}–{hi}"
        raise bad_request("INVALID_SPEC", f"'{name_t}' needs {need} column(s), got {len(cols)}")
    missing = [c for c in cols if c not in available]
    if missing:
        raise bad_request("COLUMN_NOT_FOUND", f"Columns not found: {', '.join(missing)}", columns=missing)
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        raise bad_request("INVALID_SPEC", "params must be an object")
    spec = {"transform": name_t, "columns": [str(c) for c in cols], "params": params}
    name = str(raw.get("name") or "").strip() or default_name(spec)
    if not NAME_RE.match(name):
        raise bad_request("INVALID_NAME", "Feature name must be 1–120 printable characters")
    spec["name"] = name
    if raw.get("description"):
        spec["description"] = str(raw["description"])[:300]
    return spec


def normalize_specs(raw_specs: Any, columns: list[str]) -> list[dict[str, Any]]:
    if not isinstance(raw_specs, list) or not raw_specs:
        raise bad_request("PARAM_REQUIRED", "Add at least one feature")
    if len(raw_specs) > MAX_SPECS:
        raise bad_request("TOO_MANY_FEATURES", f"At most {MAX_SPECS} feature definitions per set")
    available = list(columns)
    out: list[dict[str, Any]] = []
    for raw in raw_specs:
        spec = normalize_spec(raw, available)
        if spec["name"] in available and spec["transform"] not in ("one_hot", "date_part"):
            raise bad_request("COLUMN_EXISTS", f"Column '{spec['name']}' already exists; choose another feature name")
        out.append(spec)
        available.append(spec["name"])  # later specs may use this one (exact names of multi-output specs resolve after fit)
    return out


def _apply_one(df: pd.DataFrame, spec: dict[str, Any], state: dict[str, Any]) -> pd.DataFrame:
    produced = TRANSFORMS[spec["transform"]].apply(df, spec, state)
    out = df.copy()
    for k, v in produced.items():
        out[k] = v.reindex(df.index)
    return out


def fit_feature_set(df: pd.DataFrame, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Learn the state of every stateful spec from `df` (the training data). Stateless specs get {}."""
    states: list[dict[str, Any]] = []
    work = df
    for spec in specs:
        t = TRANSFORMS[spec["transform"]]
        st = t.fit(work, spec) if t.fit else {}
        states.append(st)
        work = _apply_one(work, spec, st)
    return states


def transform_feature_set(df: pd.DataFrame, specs: list[dict[str, Any]], states: list[dict[str, Any]]) -> pd.DataFrame:
    work = df
    for spec, st in zip(specs, states, strict=True):
        work = _apply_one(work, spec, st)
    return work


def output_columns(before: list[str], after: pd.DataFrame) -> list[str]:
    seen = set(before)
    return [c for c in after.columns if c not in seen]


def source_columns(specs: list[dict[str, Any]], base_columns: list[str]) -> list[str]:
    """Columns of the *dataset* a feature set reads (including order_by / group_by params)."""
    base = set(base_columns)
    out: list[str] = []
    for s in specs:
        for c in [*s["columns"], s["params"].get("order_by"), s["params"].get("group_by")]:
            if c and c in base and c not in out:
                out.append(c)
    return out


def is_stateful(specs: list[dict[str, Any]]) -> bool:
    return any(TRANSFORMS[s["transform"]].stateful for s in specs)


def catalog() -> list[dict[str, Any]]:
    return [{"name": t.name, "label": t.label, "category": t.category, "stateful": t.stateful,
             "n_columns": t.n_columns if isinstance(t.n_columns, int) else list(t.n_columns), "column_kind": t.column_kind,
             "params": t.params, "description": t.description} for t in TRANSFORMS.values()]


def column_kind_ok(kind: str, s: pd.Series, semantic: str) -> bool:
    if kind == "any":
        return True
    if kind == "numeric":
        return is_numeric(s)
    if kind == "datetime":
        return semantic == "datetime"
    return semantic in ("categorical", "boolean", "text", "identifier") or not is_numeric(s)
