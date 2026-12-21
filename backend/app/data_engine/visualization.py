"""Plotly chart-spec builders. Specs are plain JSON ({data, layout}) rendered by Plotly.js.

Charts carry aggregated / sampled data only — never the full dataset.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.palette import DIVERGING
from .utils import to_jsonable


def _layout(title: str, x: str | None = None, y: str | None = None, **extra: Any) -> dict[str, Any]:
    layout: dict[str, Any] = {"title": {"text": title}}
    if x:
        layout["xaxis"] = {"title": {"text": x}}
    if y:
        layout["yaxis"] = {"title": {"text": y}}
    layout.update(extra)
    return layout


def histogram(s: pd.Series, title: str, bins: int = 30) -> dict[str, Any]:
    x = pd.to_numeric(s, errors="coerce").dropna()
    counts, edges = np.histogram(x, bins=bins) if len(x) else (np.array([]), np.array([0, 1]))
    centers = (edges[:-1] + edges[1:]) / 2
    widths = np.diff(edges)
    return {
        "data": [{"type": "bar", "x": to_jsonable(centers), "y": to_jsonable(counts), "width": to_jsonable(widths), "name": s.name}],
        "layout": _layout(title, str(s.name), "Count", bargap=0.02),
    }


def box_from_stats(name: str, s: pd.Series, title: str) -> dict[str, Any]:
    x = pd.to_numeric(s, errors="coerce").dropna()
    if not len(x):
        return {"data": [], "layout": _layout(title)}
    q1, med, q3 = np.percentile(x, [25, 50, 75])
    iqr = q3 - q1
    lo = float(x[x >= q1 - 1.5 * iqr].min())
    hi = float(x[x <= q3 + 1.5 * iqr].max())
    return {
        "data": [{
            "type": "box", "name": name, "q1": [q1], "median": [med], "q3": [q3],
            "lowerfence": [lo], "upperfence": [hi], "mean": [float(x.mean())], "boxpoints": False,
        }],
        "layout": _layout(title, None, name),
    }


def bar_counts(labels: list[Any], counts: list[Any], title: str, x: str, y: str = "Count") -> dict[str, Any]:
    return {"data": [{"type": "bar", "x": to_jsonable(labels), "y": to_jsonable(counts)}], "layout": _layout(title, x, y)}


def line(xs: list[Any], ys: list[Any], title: str, x: str, y: str, name: str | None = None) -> dict[str, Any]:
    return {
        "data": [{"type": "scatter", "mode": "lines+markers", "x": to_jsonable(xs), "y": to_jsonable(ys), "name": name or y}],
        "layout": _layout(title, x, y),
    }


def heatmap(matrix: pd.DataFrame, title: str, zmin: float = -1, zmax: float = 1) -> dict[str, Any]:
    z = matrix.round(3).to_numpy()
    return {
        "data": [{
            "type": "heatmap", "z": to_jsonable(z), "x": list(map(str, matrix.columns)), "y": list(map(str, matrix.index)),
            "zmin": zmin, "zmax": zmax, "colorscale": DIVERGING,
            "text": to_jsonable(z), "texttemplate": "%{text}" if len(matrix) <= 12 else "",
        }],
        "layout": _layout(title, None, None, yaxis={"autorange": "reversed"}),
    }


def scatter(x: pd.Series, y: pd.Series, title: str, color: list[Any] | None = None, max_points: int = 5000) -> dict[str, Any]:
    df = pd.DataFrame({"x": x, "y": y}).dropna()
    if len(df) > max_points:
        df = df.sample(max_points, random_state=0)
    trace: dict[str, Any] = {"type": "scattergl", "mode": "markers", "x": to_jsonable(df["x"]), "y": to_jsonable(df["y"]), "marker": {"size": 5, "opacity": 0.6}}
    if color is not None:
        trace["marker"]["color"] = color
    return {"data": [trace], "layout": _layout(title, str(x.name), str(y.name))}


def grouped_box(df: pd.DataFrame, cat: str, num: str, title: str, max_groups: int = 12) -> dict[str, Any]:
    top = df[cat].astype("string").value_counts().head(max_groups).index
    traces = []
    for g in top:
        vals = pd.to_numeric(df.loc[df[cat].astype("string") == g, num], errors="coerce").dropna()
        if len(vals) > 2000:
            vals = vals.sample(2000, random_state=0)
        traces.append({"type": "box", "name": str(g), "y": to_jsonable(vals), "boxpoints": False})
    return {"data": traces, "layout": _layout(title, cat, num, showlegend=False)}
