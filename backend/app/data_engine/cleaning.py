"""Cleaning Studio operations (M03 / SRS §10).

Every operation is a pure function df -> (new_df, summary). The API layer turns
that into Preview (no write) or Apply (new immutable DatasetVersion).
"""
from __future__ import annotations

import re
import warnings
from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd

from ..core.errors import AppError, bad_request
from .utils import df_to_records, is_datetime, is_numeric, safe_float

HIGH_IMPACT_ROW_RATE = 0.10

OpFn = Callable[[pd.DataFrame, dict[str, Any]], tuple[pd.DataFrame, dict[str, Any]]]
OPERATIONS: dict[str, dict[str, Any]] = {}


def operation(name: str, description: str, params: dict[str, Any]) -> Callable[[OpFn], OpFn]:
    def deco(fn: OpFn) -> OpFn:
        OPERATIONS[name] = {"fn": fn, "description": description, "params": params}
        return fn

    return deco


def _require_columns(df: pd.DataFrame, cols: list[str]) -> None:
    missing = [c for c in cols if c not in df.columns]
    if missing:
        raise bad_request("COLUMN_NOT_FOUND", f"Columns not found: {', '.join(missing)}", columns=missing)


def _cols(df: pd.DataFrame, p: dict[str, Any], key: str = "columns", default_all: bool = False) -> list[str]:
    cols = p.get(key) or (list(df.columns) if default_all else [])
    if isinstance(cols, str):
        cols = [cols]
    if not cols:
        raise bad_request("PARAM_REQUIRED", f"'{key}' is required")
    _require_columns(df, cols)
    return list(cols)


# ---------------------------------------------------------------- missing values
@operation(
    "replace_missing_tokens",
    "Treat custom tokens (e.g. 'N/A', '-') as missing. 0 is never treated as missing by default.",
    {"tokens": "list[str]", "columns": "list[str] | all"},
)
def replace_missing_tokens(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    tokens = [str(t) for t in (p.get("tokens") or [])]
    if not tokens:
        raise bad_request("PARAM_REQUIRED", "'tokens' is required")
    cols = _cols(df, p, default_all=True)
    out = df.copy()
    changed = pd.Series(False, index=df.index)
    for c in cols:
        if is_numeric(df[c]):
            continue
        mask = df[c].astype("string").str.strip().isin(tokens) & df[c].notna()
        changed |= mask
        out.loc[mask, c] = None
    return out, {"changed_mask": changed}


@operation(
    "fill_missing",
    "Impute missing values. Time-series fills respect group_by and order_by.",
    {
        "columns": "list[str]",
        "strategy": "mean|median|mode|constant|new_category|ffill|bfill|interpolate",
        "value": "any (for constant)",
        "group_by": "str | null",
        "order_by": "str | null",
    },
)
def fill_missing(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    cols = _cols(df, p)
    strategy = p.get("strategy", "median")
    group_by, order_by = p.get("group_by"), p.get("order_by")
    for extra in (group_by, order_by):
        if extra:
            _require_columns(df, [extra])
    out = df.copy()
    changed = df[cols].isna().any(axis=1)
    fill_values: dict[str, Any] = {}
    for c in cols:
        s = out[c]
        if strategy in ("mean", "median"):
            if not is_numeric(s):
                raise bad_request("INVALID_STRATEGY", f"'{strategy}' requires a numeric column; '{c}' is not")
            v = s.mean() if strategy == "mean" else s.median()
            out[c] = s.fillna(v)
            fill_values[c] = safe_float(v)
        elif strategy == "mode":
            m = s.mode(dropna=True)
            v = m.iloc[0] if len(m) else None
            out[c] = s.fillna(v) if v is not None else s
            fill_values[c] = None if v is None else str(v)
        elif strategy == "constant":
            if "value" not in p:
                raise bad_request("PARAM_REQUIRED", "'value' is required for constant fill")
            v = p["value"]
            if is_numeric(s):
                try:
                    v = float(v)
                except (TypeError, ValueError) as e:
                    raise bad_request("INVALID_VALUE", f"Column '{c}' is numeric; value must be a number") from e
            out[c] = s.fillna(v)
            fill_values[c] = v
        elif strategy == "new_category":
            label = str(p.get("value") or "Missing")
            out[c] = s.astype("string").fillna(label)
            fill_values[c] = label
        elif strategy in ("ffill", "bfill", "interpolate"):
            work = out.sort_values(order_by, kind="stable") if order_by else out
            if strategy == "interpolate" and not is_numeric(s):
                raise bad_request("INVALID_STRATEGY", f"interpolate requires a numeric column; '{c}' is not")
            if group_by:
                g = work.groupby(group_by, sort=False, dropna=False)[c]
                if strategy == "ffill":
                    filled = g.ffill()
                elif strategy == "bfill":
                    filled = g.bfill()
                else:
                    filled = g.transform(lambda x: x.interpolate(limit_direction="both"))
            else:
                col = work[c]
                filled = (
                    col.ffill()
                    if strategy == "ffill"
                    else col.bfill()
                    if strategy == "bfill"
                    else col.interpolate(limit_direction="both")
                )
            out[c] = filled.reindex(out.index)
        else:
            raise bad_request("INVALID_STRATEGY", f"Unknown strategy '{strategy}'")
    return out, {"changed_mask": changed, "fill_values": fill_values}


@operation("drop_missing", "Drop rows with missing values in the selected columns.", {"columns": "list[str] | all", "how": "any|all"})
def drop_missing(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    cols = _cols(df, p, default_all=True)
    how = p.get("how", "any")
    if how not in ("any", "all"):
        raise bad_request("INVALID_VALUE", "'how' must be 'any' or 'all'")
    mask = df[cols].isna().any(axis=1) if how == "any" else df[cols].isna().all(axis=1)
    return df.loc[~mask].reset_index(drop=True), {"changed_mask": mask, "removed_rows": int(mask.sum())}


# ---------------------------------------------------------------- duplicates
@operation("drop_duplicates", "Remove exact or key-based duplicate rows.", {"subset": "list[str] | null", "keep": "first|last"})
def drop_duplicates(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    subset = p.get("subset") or None
    if subset:
        _require_columns(df, subset)
    keep = p.get("keep", "first")
    if keep not in ("first", "last"):
        raise bad_request("INVALID_VALUE", "'keep' must be 'first' or 'last'")
    mask = df.duplicated(subset=subset, keep=keep)
    return df.loc[~mask].reset_index(drop=True), {"changed_mask": mask, "removed_rows": int(mask.sum())}


# ---------------------------------------------------------------- outliers
def outlier_mask(s: pd.Series, method: str, threshold: float | None) -> pd.Series:
    x = pd.to_numeric(s, errors="coerce")
    valid = x.dropna()
    mask = pd.Series(False, index=s.index)
    if len(valid) < 4:
        return mask
    if method == "iqr":
        k = threshold or 1.5
        q1, q3 = np.percentile(valid, [25, 75])
        iqr = q3 - q1
        mask = (x < q1 - k * iqr) | (x > q3 + k * iqr)
    elif method == "zscore":
        k = threshold or 3.0
        std = valid.std()
        if std:
            mask = ((x - valid.mean()) / std).abs() > k
    elif method == "modified_zscore":
        k = threshold or 3.5
        med = valid.median()
        mad = (valid - med).abs().median()
        if mad:
            mask = (0.6745 * (x - med) / mad).abs() > k
    else:
        raise bad_request("INVALID_METHOD", f"Unknown outlier method '{method}'")
    return mask.fillna(False).astype(bool)


@operation(
    "flag_outliers",
    "Detect outliers (IQR / Z-score / Modified Z-score). Default action is flag (adds a boolean column); remove is high-impact.",
    {"column": "str", "method": "iqr|zscore|modified_zscore", "threshold": "float | null", "action": "flag|remove"},
)
def flag_outliers(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    col = p.get("column")
    if not col:
        raise bad_request("PARAM_REQUIRED", "'column' is required")
    _require_columns(df, [col])
    if not is_numeric(df[col]):
        raise bad_request("INVALID_COLUMN", f"'{col}' is not numeric")
    mask = outlier_mask(df[col], p.get("method", "iqr"), safe_float(p.get("threshold")))
    action = p.get("action", "flag")
    if action == "remove":
        return df.loc[~mask].reset_index(drop=True), {"changed_mask": mask, "removed_rows": int(mask.sum())}
    out = df.copy()
    out[f"{col}__outlier"] = mask
    return out, {"changed_mask": mask, "added_columns": [f"{col}__outlier"]}


# ---------------------------------------------------------------- types
@operation(
    "convert_type",
    "Convert a column to numeric / datetime / boolean / categorical / string. Unparseable values become missing.",
    {"column": "str", "target": "numeric|datetime|boolean|categorical|string", "format": "str | null", "dayfirst": "bool (datetime only; 05-03-2024 → 5 March)"},
)
def convert_type(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    col = p.get("column")
    target = p.get("target")
    if not col or not target:
        raise bad_request("PARAM_REQUIRED", "'column' and 'target' are required")
    _require_columns(df, [col])
    s = df[col]
    before_null = s.isna()
    if target == "numeric":
        cleaned = s.astype("string").str.replace(",", "", regex=False).str.strip() if not is_numeric(s) else s
        new = pd.to_numeric(cleaned, errors="coerce")
    elif target == "datetime":
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            new = pd.to_datetime(s, errors="coerce", format=p.get("format") or "mixed", dayfirst=bool(p.get("dayfirst")))
    elif target == "boolean":
        truthy = {"1", "true", "t", "yes", "y", "是"}
        falsy = {"0", "false", "f", "no", "n", "否"}
        low = s.astype("string").str.strip().str.lower()
        new = pd.Series(pd.NA, index=s.index, dtype="boolean")
        new[low.isin(truthy)] = True
        new[low.isin(falsy)] = False
    elif target == "categorical":
        new = s.astype("string")
    elif target == "string":
        new = s.astype("string")
    else:
        raise bad_request("INVALID_TARGET", f"Unknown target type '{target}'")
    coerced = new.isna() & ~before_null
    out = df.copy()
    out[col] = new
    return out, {"changed_mask": ~before_null, "coerced_to_missing": int(coerced.sum()), "new_dtype": str(new.dtype)}


# ---------------------------------------------------------------- numbers with units
NUM_UNIT_RE = re.compile(r"^\s*([-+]?\d[\d,]*(?:\.\d+)?)\s*(.*?)\s*$")


@operation(
    "extract_number",
    "Extract the number from text like '25坪' / '82.6 m2' and convert units with factors (unit → multiply by).",
    {"column": "str", "units": "dict[str, number] | null"},
)
def extract_number(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    col = p.get("column")
    if not col:
        raise bad_request("PARAM_REQUIRED", "'column' is required")
    _require_columns(df, [col])
    try:
        factors = {str(k).strip().lower(): float(v) for k, v in (p.get("units") or {}).items()}
    except (TypeError, ValueError):
        raise bad_request("INVALID_PARAM", "Each unit needs a numeric factor, e.g. m2 => 0.3025") from None
    s = df[col]
    before_null = s.isna()
    parts = s.astype("string").str.extract(NUM_UNIT_RE)
    num = pd.to_numeric(parts[0].str.replace(",", "", regex=False), errors="coerce")
    unit = parts[1].fillna("").str.strip().str.lower()
    factor = unit.map(lambda u: 1.0 if u == "" else factors.get(u, np.nan)).astype("float64")
    new = (num * factor).astype("Float64")
    unknown = unit[(unit != "") & ~unit.isin(list(factors)) & num.notna()]
    coerced = new.isna() & ~before_null
    out = df.copy()
    out[col] = new
    return out, {
        "changed_mask": ~before_null,
        "coerced_to_missing": int(coerced.sum()),
        "new_dtype": str(new.dtype),
        "units_found": {str(k) if k else "(無單位)": int(v) for k, v in unit[num.notna()].value_counts().items()},
        "unknown_units": {str(k): int(v) for k, v in unknown.value_counts().items()},
    }


# ---------------------------------------------------------------- categories
def suggest_category_mapping(s: pd.Series) -> dict[str, str]:
    """Group values that differ only by case/whitespace; map to the most frequent spelling."""
    raw = s.dropna().astype(str)
    counts = raw.value_counts()
    norm = counts.index.to_series().str.strip().str.lower()
    mapping: dict[str, str] = {}
    for _, group in counts.groupby(norm.values):
        if len(group) > 1 or group.index[0] != group.index[0].strip():
            canonical = group.idxmax().strip()
            for v in group.index:
                if v != canonical:
                    mapping[v] = canonical
    return mapping


@operation(
    "standardize_categories",
    "Apply a value mapping. If mapping is omitted, a case/whitespace normalisation mapping is suggested.",
    {"column": "str", "mapping": "dict[str, str] | null"},
)
def standardize_categories(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    col = p.get("column")
    if not col:
        raise bad_request("PARAM_REQUIRED", "'column' is required")
    _require_columns(df, [col])
    mapping = p.get("mapping") or suggest_category_mapping(df[col])
    as_str = df[col].astype("string")
    # Match keys ignoring leading/trailing whitespace, so "Neihu " is caught by a
    # mapping line typed as "Neihu=>內湖區" (the UI trims what users type).
    norm_map = {str(k).strip(): str(v).strip() for k, v in mapping.items()}
    stripped = as_str.str.strip()
    hit = stripped.isin(list(norm_map.keys())) & df[col].notna()
    new = as_str.copy()
    new[hit] = stripped[hit].map(norm_map)
    mask = hit & (new != as_str).fillna(False)
    out = df.copy()
    out[col] = new
    return out, {"changed_mask": mask, "mapping": mapping}


# ---------------------------------------------------------------- rules
@operation(
    "flag_invalid",
    "Rule-based invalid value detection (numeric/date range, required). Adds a boolean flag column.",
    {"column": "str", "min": "number|date|null", "max": "number|date|null", "required": "bool"},
)
def flag_invalid(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    col = p.get("column")
    if not col:
        raise bad_request("PARAM_REQUIRED", "'column' is required")
    _require_columns(df, [col])
    s = df[col]
    mask = pd.Series(False, index=df.index)
    if p.get("required"):
        mask |= s.isna()
    lo, hi = p.get("min"), p.get("max")
    if is_datetime(s):
        if lo is not None:
            mask |= s < pd.Timestamp(lo)
        if hi is not None:
            mask |= s > pd.Timestamp(hi)
    elif is_numeric(s):
        if lo is not None:
            mask |= s < float(lo)
        if hi is not None:
            mask |= s > float(hi)
    elif lo is not None or hi is not None:
        raise bad_request("INVALID_COLUMN", f"Range rules need a numeric or datetime column; '{col}' is neither")
    mask = mask.fillna(False).astype(bool)
    out = df.copy()
    out[f"{col}__invalid"] = mask
    return out, {"changed_mask": mask, "added_columns": [f"{col}__invalid"]}


# ---------------------------------------------------------------- columns
@operation("drop_columns", "Drop columns.", {"columns": "list[str]"})
def drop_columns(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    cols = _cols(df, p)
    return df.drop(columns=cols), {"changed_mask": pd.Series(False, index=df.index), "removed_columns": cols}


@operation("rename_column", "Rename a column.", {"column": "str", "new_name": "str"})
def rename_column(df: pd.DataFrame, p: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    col, new = p.get("column"), str(p.get("new_name") or "").strip()
    if not col or not new:
        raise bad_request("PARAM_REQUIRED", "'column' and 'new_name' are required")
    _require_columns(df, [col])
    if new in df.columns:
        raise bad_request("COLUMN_EXISTS", f"Column '{new}' already exists")
    return df.rename(columns={col: new}), {"changed_mask": pd.Series(False, index=df.index)}


# ---------------------------------------------------------------- run
def run_operation(df: pd.DataFrame, method: str, params: dict[str, Any], sample_rows: int = 20) -> tuple[pd.DataFrame, dict[str, Any]]:
    if method not in OPERATIONS:
        raise AppError("UNKNOWN_OPERATION", f"Unknown cleaning operation '{method}'", details={"available": list(OPERATIONS)})
    new_df, info = OPERATIONS[method]["fn"](df, params)
    mask: pd.Series = info.pop("changed_mask")
    affected = int(mask.sum())
    removed_rows = int(info.get("removed_rows", 0))
    removed_cols = info.get("removed_columns", [])
    rate = affected / len(df) if len(df) else 0.0

    touched = params.get("columns") or params.get("subset") or ([params["column"]] if params.get("column") else [])
    if isinstance(touched, str):
        touched = [touched]
    touched_cols = [c for c in touched if c in df.columns]
    before_after: dict[str, Any] = {
        "rows": [int(len(df)), int(len(new_df))],
        "columns": [int(df.shape[1]), int(new_df.shape[1])],
        "missing_cells": [int(df.isna().sum().sum()), int(new_df.isna().sum().sum())],
    }
    col_changes = {}
    for c in touched_cols[:20]:
        if c in new_df.columns:
            col_changes[c] = {
                "null_count": [int(df[c].isna().sum()), int(new_df[c].isna().sum())],
                "dtype": [str(df[c].dtype), str(new_df[c].dtype)],
            }

    idx = mask[mask].index[:sample_rows]
    sample_before = df.loc[idx].head(sample_rows)
    show_cols = [c for c in touched_cols if c in df.columns] or list(df.columns[:8])
    if len(new_df) == len(df):
        extra = [c for c in info.get("added_columns", [])]
        sample_after = new_df.loc[idx, [c for c in show_cols + extra if c in new_df.columns]]
    else:
        sample_after = pd.DataFrame(columns=show_cols)  # removed rows: nothing "after"

    high_impact = bool(removed_rows > 0 or removed_cols or rate > HIGH_IMPACT_ROW_RATE)
    summary = {
        "method": method,
        "params": params,
        "affected_rows": affected,
        "affected_rate": safe_float(rate),
        "high_impact": high_impact,
        "before_after": before_after,
        "column_changes": col_changes,
        "sample_before": df_to_records(sample_before[[c for c in show_cols if c in sample_before.columns]]),
        "sample_after": df_to_records(sample_after),
        "details": {k: v for k, v in info.items()},
    }
    return new_df, summary


def list_operations() -> list[dict[str, Any]]:
    return [{"name": k, "description": v["description"], "params": v["params"]} for k, v in OPERATIONS.items()]
