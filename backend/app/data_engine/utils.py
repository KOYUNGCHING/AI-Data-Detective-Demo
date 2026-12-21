"""Small helpers shared by the data engine."""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd
from pandas.api import types as ptypes


def is_numeric(s: pd.Series) -> bool:
    return ptypes.is_numeric_dtype(s) and not ptypes.is_bool_dtype(s)


def is_bool(s: pd.Series) -> bool:
    return ptypes.is_bool_dtype(s)


def is_datetime(s: pd.Series) -> bool:
    return ptypes.is_datetime64_any_dtype(s)


def safe_float(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def to_jsonable(v: Any) -> Any:
    """Convert numpy / pandas scalars & containers into JSON-safe Python values."""
    if isinstance(v, dict):
        return {str(k): to_jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [to_jsonable(x) for x in v]
    if isinstance(v, np.ndarray):
        return [to_jsonable(x) for x in v.tolist()]
    if isinstance(v, (pd.Series, pd.Index)):
        # Without this, a Series fell through to str(v) and charts got one big string.
        return [to_jsonable(x) for x in v.tolist()]
    if v is None or v is pd.NA or v is pd.NaT:
        return None
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return safe_float(v)
    if isinstance(v, (pd.Timestamp, datetime, date)):
        return v.isoformat()
    if isinstance(v, pd.Timedelta):
        return str(v)
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return v if isinstance(v, str) else str(v)


def df_to_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    cols = list(df.columns)
    return [{str(c): to_jsonable(v) for c, v in zip(cols, row, strict=False)} for row in df.itertuples(index=False)]


def numeric_columns(df: pd.DataFrame, exclude: set[str] | None = None) -> list[str]:
    exclude = exclude or set()
    return [c for c in df.columns if c not in exclude and is_numeric(df[c])]
