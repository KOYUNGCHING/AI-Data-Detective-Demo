"""Detect columns that were *computed from the target* (e.g. rent_per_ping = rent / area).

A plain correlation check misses these: rent_per_ping alone correlates weakly with rent, but
rent_per_ping × area rebuilds rent almost exactly. For each candidate column we try one arithmetic
step with every other numeric column (×, ÷, +, −) and flag it when the result tracks the target
with |r| ≥ threshold. Regression (numeric target) only; deterministic; cheap on a sample.
"""
from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

from .utils import is_numeric

MAX_ROWS = 20_000
MAX_COLS = 60
MATCH_RATE = 0.9


def _f(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce").astype("float64")


def target_reconstruction(df: pd.DataFrame, columns: list[str], target: str,
                          threshold: float = 0.995) -> list[dict[str, Any]]:
    if not target or target not in df.columns or not is_numeric(df[target]):
        return []
    work = df if len(df) <= MAX_ROWS else df.sample(MAX_ROWS, random_state=0)
    y = _f(work[target])
    others = [c for c in work.columns if c != target and is_numeric(work[c])][:MAX_COLS]

    def _alone(o: str) -> float:
        x = _f(work[o])
        ok = x.notna() & y.notna()
        r = float(np.corrcoef(x[ok], y[ok])[0, 1]) if ok.sum() > 2 and x[ok].nunique() > 1 else 0.0
        return abs(r) if np.isfinite(r) else 0.0

    # A partner that already tracks the target on its own would make any column look guilty.
    others = [o for o in others if _alone(o) < threshold]
    found: list[dict[str, Any]] = []
    for c in columns[:MAX_COLS]:
        if c == target or c not in work.columns or not is_numeric(work[c]):
            continue
        s = _f(work[c])
        best: tuple[str, str, float] | None = None
        for o in others:
            if o == c:
                continue
            other = _f(work[o])
            for op, v in (("×", s * other), ("÷", s / other.where(other != 0)), ("+", s + other), ("−", s - other)):
                v = v.replace([np.inf, -np.inf], np.nan)
                ok = v.notna() & y.notna()
                if ok.sum() < 30 or v[ok].nunique() < 3:
                    continue
                r = float(np.corrcoef(v[ok], y[ok])[0, 1])
                # Dirty sentinels (e.g. rent = 9,999,999) wreck Pearson r while the formula still rebuilds almost
                # every row exactly, so a near-exact match on ≥ 90 % of rows counts as reconstruction too.
                match = float(((v[ok] - y[ok]).abs() <= 0.01 * y[ok].abs()).mean())
                score = abs(r) if np.isfinite(r) else 0.0
                if match >= MATCH_RATE:
                    score = max(score, threshold + (1 - threshold) * match)
                if score >= threshold and (best is None or score > best[2]):
                    best = (o, op, score)
        if best:
            found.append({"column": c, "other": best[0], "op": best[1], "r": best[2]})
    asked = set(columns)
    # report only when the blamed column is one the caller is actually using
    return [h for h in _blame(work, y, target, found) if h["column"] in asked]


def _blame(work: pd.DataFrame, y: pd.Series, target: str, hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`a × b ≈ target` is symmetric, so both a and b get a hit. Keep one per pair and blame the column
    that looks derived: its name shares a word with the target (rent_per_ping vs monthly_rent), else the
    one that on its own correlates *less* with the target (a raw driver like area correlates strongly)."""
    tokens = {t for t in re.split(r"[^0-9a-zA-Z\u4e00-\u9fff]+", target.lower()) if len(t) >= 3}

    def score(c: str) -> tuple[int, float]:
        named = int(any(t in c.lower() for t in tokens))
        x = _f(work[c])
        ok = x.notna() & y.notna()
        r = abs(float(np.corrcoef(x[ok], y[ok])[0, 1])) if ok.sum() > 2 else 0.0
        return named, -r if np.isfinite(r) else 0.0

    out: list[dict[str, Any]] = []
    done: set[frozenset[str]] = set()
    for h in hits:
        pair = frozenset((h["column"], h["other"]))
        if pair in done:
            continue
        done.add(pair)
        a, b = h["column"], h["other"]
        suspect, partner = (a, b) if score(a) >= score(b) else (b, a)
        out.append({**h, "column": suspect, "other": partner})
    return out


def _separates(v: pd.Series, yb: pd.Series, min_per_class: int = 20) -> bool:
    ok = v.notna() & yb.notna()
    a, b = v[ok & yb], v[ok & ~yb]
    if len(a) < min_per_class or len(b) < min_per_class or v[ok].nunique() < 3:
        return False
    return bool(a.min() > b.max() or a.max() < b.min())


def target_separation(df: pd.DataFrame, columns: list[str], target: str) -> list[dict[str, Any]]:
    """Binary classification counterpart of `target_reconstruction`: a numeric column — alone or after one
    ×, ÷, +, − with another column — that splits the two classes at a single threshold with no overlap
    is almost always a post-outcome field or something computed from the label."""
    if not target or target not in df.columns:
        return []
    work = df if len(df) <= MAX_ROWS else df.sample(MAX_ROWS, random_state=0)
    y = work[target]
    classes = sorted(y.dropna().astype(str).unique())
    if len(classes) != 2:
        return []
    yb = y.astype(str).eq(classes[1]).where(y.notna())
    yb = yb.astype("boolean").fillna(False).astype(bool) & y.notna()
    known = y.notna()
    yb_known = yb[known]
    sub = work.loc[known]
    others = [c for c in sub.columns if c != target and is_numeric(sub[c])][:MAX_COLS]
    # A partner that already separates the classes on its own would make *any* column look guilty.
    others = [o for o in others if not _separates(_f(sub[o]), yb_known)]
    found: list[dict[str, Any]] = []
    for c in columns[:MAX_COLS]:
        if c == target or c not in sub.columns or not is_numeric(sub[c]):
            continue
        s = _f(sub[c])
        if _separates(s, yb_known):
            found.append({"column": c, "other": None, "op": None})
            continue
        for o in others:
            if o == c:
                continue
            other = _f(sub[o])
            hit = None
            for op, v in (("×", s * other), ("÷", s / other.where(other != 0)), ("+", s + other), ("−", s - other)):
                if _separates(v.replace([np.inf, -np.inf], np.nan), yb_known):
                    hit = op
                    break
            if hit:
                found.append({"column": c, "other": o, "op": hit})
                break
    singles = [h for h in found if h["other"] is None]
    pairs = _blame(sub, yb_known.astype("float64"), target, [{**h, "r": 1.0} for h in found if h["other"] is not None])
    asked = set(columns)
    single_cols = {h["column"] for h in singles}
    # a pair whose blamed column already separates on its own adds nothing
    return singles + [h for h in pairs if h["column"] in asked and h["column"] not in single_cols]
