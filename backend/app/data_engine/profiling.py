"""Column profiling & data quality checks (M02 / SRS §9)."""
from __future__ import annotations

import re
import unicodedata
import warnings
from typing import Any

import numpy as np
import pandas as pd

from .utils import is_bool, is_datetime, is_numeric, safe_float, to_jsonable

SEMANTIC_TYPES = ["identifier", "numeric", "categorical", "boolean", "datetime", "text", "constant"]

ID_NAME_RE = re.compile(r"(^id$|_id$|^id_|uuid|編號|代號|代碼|^key$|_key$|_no$|_number$)", re.IGNORECASE)


def _date_parse_rate(s: pd.Series) -> float:
    sample = s.dropna().astype(str).head(500)
    if sample.empty:
        return 0.0
    # Require something date-like before trying (avoid parsing plain numbers as dates).
    if not sample.str.contains(r"[-/:年]|\d{4}", regex=True).mean() > 0.8:
        return 0.0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parsed = pd.to_datetime(sample, errors="coerce", format="mixed")
    return float(parsed.notna().mean())


def _numeric_parse_rate(s: pd.Series) -> float:
    sample = s.dropna().astype(str).str.replace(",", "", regex=False).str.strip().head(2000)
    if sample.empty:
        return 0.0
    return float(pd.to_numeric(sample, errors="coerce").notna().mean())


def infer_semantic_type(name: str, s: pd.Series) -> str:
    non_null = s.dropna()
    n = len(non_null)
    if n == 0:
        return "constant"
    nunique = int(non_null.nunique())
    if nunique <= 1:
        return "constant"
    if is_bool(s) or (nunique == 2 and set(map(str, non_null.unique())).issubset(
        {"0", "1", "True", "False", "true", "false", "Y", "N", "Yes", "No", "yes", "no"}
    )):
        return "boolean"
    if is_datetime(s):
        return "datetime"
    unique_ratio = nunique / n
    integer_like = is_numeric(s) and bool(np.all(np.mod(non_null.astype(float), 1) == 0))
    if ID_NAME_RE.search(name) and unique_ratio > 0.9 and (integer_like or not is_numeric(s)):
        return "identifier"
    if is_numeric(s):
        if integer_like and nunique <= 10 and n >= 50:
            return "categorical"
        return "numeric"
    # string-like
    if _date_parse_rate(s) > 0.9:
        return "datetime"
    if unique_ratio > 0.98 and n >= 50:
        avg_len = non_null.astype(str).str.len().mean()
        return "text" if avg_len > 30 else "identifier"
    avg_len = non_null.astype(str).str.len().mean()
    if avg_len > 50 and unique_ratio > 0.5:
        return "text"
    return "categorical"


def suggest_role(semantic: str) -> str:
    return {
        "identifier": "identifier (exclude from correlations & features)",
        "datetime": "time index / temporal feature",
        "constant": "drop candidate",
        "text": "free text (needs NLP features)",
    }.get(semantic, "feature")


# ---------------------------------------------------------------- extra quality heuristics
TRUTHY = frozenset({"1", "1.0", "true", "t", "yes", "y", "是"})
FALSY = frozenset({"0", "0.0", "false", "f", "no", "n", "否"})
MISSING_TOKENS = frozenset({"", "-", "--", "na", "n/a", "nan", "null", "none", "?"})
UNIT_RE = re.compile(r"^\s*[-+]?\d[\d,]*(?:\.\d+)?\s*([A-Za-z%°²³㎡\u4e00-\u9fff][A-Za-z0-9%°²³㎡/\u4e00-\u9fff]{0,5})?\s*$")
YMD_RE = re.compile(r"^\s*\d{4}[-/.]\d{1,2}[-/.]\d{1,2}")
XXY_RE = re.compile(r"^\s*(\d{1,2})[-/.](\d{1,2})[-/.]\d{4}")
ALIAS_SUFFIX_RE = re.compile(r"(區|市|縣|鄉|鎮|里|村|路|街)$")


def boolean_like(s: pd.Series) -> dict[str, int] | None:
    """Several spellings of yes/no (Y, yes, 1, 是, True …) in one column."""
    raw = s.dropna().astype(str).str.strip()
    raw = raw[~raw.str.lower().isin(MISSING_TOKENS)]  # "-", "N/A" … are missing, not a third answer
    if raw.empty or raw.nunique() <= 2:
        return None
    low = raw.str.lower()
    if not low.isin(TRUTHY | FALSY).all() or not low.isin(TRUTHY).any() or not low.isin(FALSY).any():
        return None
    return {str(k): int(v) for k, v in raw.value_counts().items()}


def units_in_numbers(s: pd.Series) -> dict[str, int] | None:
    """Numbers written with units ("25坪", "82.6 m2") — mostly numeric once the unit is removed."""
    raw = s.dropna().astype(str).head(5000)
    if raw.empty or raw.str.contains(r"\d{4}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|:", regex=True).mean() > 0.2:
        return None  # dates / times, not quantities
    m = raw.str.extract(UNIT_RE)
    matched = raw.str.match(UNIT_RE)
    units = m[0].dropna().str.strip()
    if matched.mean() < 0.8 or len(units) < max(3, 0.03 * len(raw)):
        return None
    return {str(k): int(v) for k, v in units.value_counts().head(8).items()}


def date_format_issues(s: pd.Series) -> dict[str, Any] | None:
    """Mixed layouts (2024-03-05 vs 05-03-2024) and day/month-ambiguous values that pandas reads month-first."""
    raw = s.dropna().astype(str).head(20000)
    if raw.empty:
        return None
    ymd = raw.str.match(YMD_RE)
    xxy = raw.str.extract(XXY_RE).dropna().astype(int)
    layouts = {"YYYY-MM-DD": int(ymd.sum()), "DD-MM-YYYY or MM-DD-YYYY": int(len(xxy))}
    layouts = {k: v for k, v in layouts.items() if v}
    ambiguous = int(((xxy[0] <= 12) & (xxy[1] <= 12) & (xxy[0] != xxy[1])).sum()) if len(xxy) else 0
    day_first_evidence = int((xxy[0] > 12).sum()) if len(xxy) else 0
    month_first_evidence = int((xxy[1] > 12).sum()) if len(xxy) else 0
    if len(layouts) < 2 and not ambiguous:
        return None
    return {"layouts": layouts, "ambiguous": ambiguous,
            "day_first_evidence": day_first_evidence, "month_first_evidence": month_first_evidence}


def alias_key(v: str) -> str:
    """Normalise a category label for alias grouping: width (NFKC), case, spaces, admin suffix (大安區 → 大安)."""
    k = unicodedata.normalize("NFKC", str(v)).strip().lower()
    k = re.sub(r"\s+", "", k)
    return ALIAS_SUFFIX_RE.sub("", k) if len(k) > 2 else k


def category_aliases(s: pd.Series, max_groups: int = 5) -> dict[str, list[str]] | None:
    raw = s.dropna().astype(str)
    vals = pd.Series(raw.unique())
    if vals.empty or len(vals) > 500:
        return None
    simple = vals.str.strip().str.lower()
    keys = vals.map(alias_key)
    out: dict[str, list[str]] = {}
    for k, idx in vals.groupby(keys).groups.items():
        members = vals[idx]
        if members.size > 1 and simple[idx].nunique() > 1:  # differ by more than case / whitespace
            out[str(k)] = sorted(members.tolist())[:6]
        if len(out) >= max_groups:
            break
    return out or None


def _iqr_outliers(s: pd.Series) -> int:
    x = pd.to_numeric(s, errors="coerce").dropna()
    if len(x) < 4:
        return 0
    q1, q3 = np.percentile(x, [25, 75])
    iqr = q3 - q1
    if iqr == 0:
        return 0
    return int(((x < q1 - 1.5 * iqr) | (x > q3 + 1.5 * iqr)).sum())


def profile_column(name: str, s: pd.Series, override: str | None = None) -> dict[str, Any]:
    n = len(s)
    nulls = int(s.isna().sum())
    non_null = s.dropna()
    nunique = int(non_null.nunique()) if n else 0
    inferred = infer_semantic_type(name, s)
    semantic = override or inferred
    col: dict[str, Any] = {
        "name": name,
        "physical_dtype": str(s.dtype),
        "semantic_type": semantic,
        "inferred_semantic_type": inferred,
        "semantic_overridden": override is not None,
        "null_count": nulls,
        "null_rate": safe_float(nulls / n) if n else 0.0,
        "unique_count": nunique,
        "unique_rate": safe_float(nunique / len(non_null)) if len(non_null) else 0.0,
        "sample_values": to_jsonable(non_null.drop_duplicates().head(5).tolist()),
        "role": suggest_role(semantic),
    }
    if is_numeric(s) and not is_bool(s):
        x = non_null.astype(float)
        if len(x):
            q = np.percentile(x, [0, 5, 25, 50, 75, 95, 100])
            col["numeric_stats"] = {
                "mean": safe_float(x.mean()),
                "std": safe_float(x.std()),
                "min": safe_float(q[0]),
                "p05": safe_float(q[1]),
                "q1": safe_float(q[2]),
                "median": safe_float(q[3]),
                "q3": safe_float(q[4]),
                "p95": safe_float(q[5]),
                "max": safe_float(q[6]),
                "skewness": safe_float(x.skew()),
                "kurtosis": safe_float(x.kurt()),
                "zeros": int((x == 0).sum()),
                "negatives": int((x < 0).sum()),
                "iqr_outliers": _iqr_outliers(x),
            }
    elif is_datetime(s):
        if len(non_null):
            col["datetime_stats"] = {"min": str(non_null.min()), "max": str(non_null.max())}
    if not (is_numeric(s) and semantic == "numeric"):
        vc = non_null.astype(str).value_counts().head(10)
        col["top_values"] = [
            {"value": str(k), "count": int(v), "proportion": safe_float(v / len(non_null))} for k, v in vc.items()
        ]
    return col


def quality_checks(df: pd.DataFrame, columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    n = len(df)

    def add(check: str, severity: str, message: str, column: str | None = None, **details: Any) -> None:
        from .messages_zh import zh

        issues.append({"check": check, "severity": severity, "column": column, "message": message, "message_zh": zh(check, message, details),
                       "details": details})

    dup = int(df.duplicated().sum()) if n else 0
    if dup:
        add("duplicates", "warning", f"{dup} exact duplicate rows", count=dup, rate=safe_float(dup / n))

    for col in columns:
        name = col["name"]
        s = df[name]
        if col["null_count"]:
            sev = "error" if col["null_rate"] > 0.5 else "warning" if col["null_rate"] > 0.05 else "info"
            add("missing", sev, f"{col['null_rate']:.1%} missing", name, count=col["null_count"], rate=col["null_rate"])
        if col["semantic_type"] == "constant" and n:
            add("constant", "warning", "Column has a single value (or is empty)", name)
        if col["semantic_type"] == "categorical" and col["unique_count"] > 50 and col["unique_rate"] > 0.5:
            add("high_cardinality", "info", f"{col['unique_count']} distinct values", name, unique=col["unique_count"])
        if col["semantic_type"] == "identifier" and n:
            nn_id = s.dropna()
            dup_ids = int(nn_id.duplicated().sum())
            if dup_ids:
                ex = nn_id[nn_id.duplicated(keep=False)].astype(str).value_counts().head(3)
                add("duplicate_ids", "warning",
                    f"{dup_ids} rows reuse an ID that appears earlier — duplicates with different values?",
                    name, count=dup_ids, ids=list(ex.index))
        low_card_int = (col["unique_count"] <= 10 and is_numeric(s)
                        and bool(np.all(np.mod(s.dropna().astype(float), 1) == 0)))
        if "numeric_stats" in col and col["numeric_stats"]["iqr_outliers"] and not low_card_int:
            # IQR is meaningless for a handful of integer levels (e.g. rooms = 1..4): skip it there.
            k = col["numeric_stats"]["iqr_outliers"]
            add("potential_outliers", "info", f"{k} values outside 1.5×IQR (flag only, not removed)", name, count=k)
        if not is_numeric(s) and not is_bool(s) and not is_datetime(s):
            spellings = boolean_like(s)
            if spellings:
                add("boolean_like", "warning",
                    f"{len(spellings)} spellings of yes/no — convert to boolean", name, spellings=spellings)
            units = units_in_numbers(s)
            if units:
                add("numbers_with_units", "warning",
                    "Numbers carry units (" + ", ".join(units) + ") — extract the number and convert units before analysis",
                    name, units=units)
        if not is_numeric(s) and not is_datetime(s):
            nn = s.dropna()
            if len(nn):
                num_rate = _numeric_parse_rate(nn)
                if 0.8 <= num_rate < 1.0:
                    add("invalid_types", "warning", f"{num_rate:.0%} of values are numeric; the rest are not", name, numeric_rate=num_rate)
                if col["semantic_type"] == "datetime":
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        bad = int(pd.to_datetime(nn.astype(str), errors="coerce", format="mixed").isna().sum())
                    if bad:
                        add("invalid_dates", "warning", f"{bad} values cannot be parsed as dates", name, count=bad)
                    fmt = date_format_issues(nn)
                    if fmt and len(fmt["layouts"]) > 1:
                        add("mixed_date_formats", "warning",
                            "Mixed date layouts: " + ", ".join(f"{k} ×{v}" for k, v in fmt["layouts"].items()), name, **fmt)
                    if fmt and fmt["ambiguous"]:
                        hint = ("other values have a day > 12 in front, so these are probably day-first"
                                if fmt["day_first_evidence"] and not fmt["month_first_evidence"] else
                                "set the format explicitly when converting")
                        add("ambiguous_dates", "warning",
                            f"{fmt['ambiguous']} dates like 05-03-2024 could be day- or month-first; "
                            f"automatic parsing reads them month-first — {hint}", name, **fmt)
                if col["semantic_type"] == "categorical":
                    raw = nn.astype(str)
                    norm = raw.str.strip().str.lower()
                    groups = raw.groupby(norm).nunique()
                    inconsistent = groups[groups > 1]
                    if len(inconsistent):
                        examples = {
                            k: sorted(raw[norm == k].unique().tolist())[:5] for k in inconsistent.index[:5]
                        }
                        add(
                            "inconsistent_categories",
                            "warning",
                            f"{len(inconsistent)} categories differ only by case/whitespace",
                            name,
                            examples=examples,
                        )
                    aliases = category_aliases(nn)
                    if aliases:
                        add("possible_aliases", "info",
                            f"{len(aliases)} groups look like the same category written differently "
                            "(e.g. 大安 / 大安區); review and merge with a mapping", name, examples=aliases)
    return issues


def profile_dataframe(df: pd.DataFrame, overrides: dict[str, str] | None = None) -> dict[str, Any]:
    overrides = overrides or {}
    columns = [profile_column(c, df[c], overrides.get(c)) for c in df.columns]
    issues = quality_checks(df, columns)
    total_cells = df.shape[0] * df.shape[1]
    return {
        "row_count": int(df.shape[0]),
        "column_count": int(df.shape[1]),
        "missing_cells": int(df.isna().sum().sum()),
        "missing_rate": safe_float(df.isna().sum().sum() / total_cells) if total_cells else 0.0,
        "duplicate_rows": int(df.duplicated().sum()) if len(df) else 0,
        "memory_bytes": int(df.memory_usage(deep=True).sum()),
        "columns": columns,
        "quality_issues": issues,
        "semantic_type_counts": pd.Series([c["semantic_type"] for c in columns]).value_counts().to_dict(),
    }
