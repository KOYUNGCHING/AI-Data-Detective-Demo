"""Phase 4 complements to SHAP (spec §42.1, §42.3): PDP / ICE and cohort comparison.

Both work on the rows of a completed SHAP explanation (development rows only — the reserved test rows are never
touched) and on the trusted model bundle, so they explain the same model, rows and class as the SHAP charts.

* PDP / ICE: set one input column to each value of a grid for every row, predict with the whole fitted Pipeline,
  then plot every row's curve (ICE, thin) and their mean (PDP, bold). Computed by hand rather than with
  sklearn's `partial_dependence` so it works for categorical columns and for pipelines that take raw input.
* Cohorts: group the explained rows by any column (categories, or quantile bins of a number) and compare
  size, prediction, actual value, error / calibration and which features drive the model in each group.
  Columns that look sensitive (gender, age, ethnicity…) need an explicit opt-in and carry an ethics note.
"""
from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

from ..core.errors import AppError
from ..core.palette import PRIMARY, SEQUENTIAL, SERIES
from ..data_engine.utils import safe_float
from ..storage import files
from . import training
from .explain import CAVEATS, _inputs, _load, _payload, _short, readable

NEUTRAL = SERIES[7]
MAX_GRID, MAX_ICE, MAX_COHORTS = 25, 40, 8
SENSITIVE = re.compile(r"gender|sex\b|^sex|age\b|^age|birth|race|ethnic|religio|nationality|marital|disab|pregnan|"
                       r"性別|年齡|年紀|出生|種族|族群|宗教|國籍|婚姻|身心障礙|懷孕", re.I)
ETHICS_NOTE = ("這個欄位可能涉及個人敏感特徵。分群結果只描述模型在這批資料上的行為差異，不代表該群體本身的特性；"
               "請不要用來對個人或群體做不利的決定，並注意樣本數小的群組結果不穩定。")
PDP_NOTE = ("PDP 是把所有列的這個欄位一起改成同一個值、看模型預測平均怎麼變；ICE 是每一列各自的曲線。"
            "它描述模型行為，不是因果；特徵之間高度相關時，部分組合在現實中可能不存在。")


def _context(xid: str) -> dict[str, Any]:
    meta, d = _payload(xid)
    e, bundle = _load(d["experiment_id"])
    X, dev = _inputs(e, bundle)
    rows = [int(i) for i in d["row_index"]]
    pipe = bundle["model"]
    task = e.task_type
    classes = [str(c) for c in getattr(pipe[-1], "classes_", [])]
    ci = classes.index(meta["class"]) if meta.get("class") in classes else (len(classes) - 1 if classes else 0)
    return {"meta": meta, "d": d, "e": e, "bundle": bundle, "X": X, "rows": rows, "pipe": pipe, "task": task, "classes": classes, "ci": ci}


def _predict(c: dict[str, Any], X: pd.DataFrame) -> np.ndarray:
    if c["task"] == "classification":
        return np.asarray(c["pipe"].predict_proba(X))[:, c["ci"]]
    return np.asarray(c["pipe"].predict(X), dtype=float)


def _output_label(c: dict[str, Any]) -> str:
    return f"P({c['meta'].get('class') or c['classes'][c['ci']]})" if c["task"] == "classification" else f"預測 {c['e'].config.get('target')}"


def options(xid: str) -> dict[str, Any]:
    c = _context(xid)
    df = _raw_rows(c)
    pdp_cols = [{"column": col, "kind": "numeric" if training.is_numeric(c["X"][col]) else "categorical"} for col in c["X"].columns]
    cohort_cols = [{"column": col, "kind": "numeric" if training.is_numeric(df[col]) else "categorical",
                    "sensitive": bool(SENSITIVE.search(str(col))), "distinct": int(df[col].nunique())} for col in df.columns]
    return {"pdp_columns": pdp_cols, "cohort_columns": cohort_cols, "rows": len(c["rows"]), "target": c["e"].config.get("target")}


# ---------------------------------------------------------------- PDP / ICE
def _grid(s: pd.Series, n: int) -> tuple[str, list[Any]]:
    nn = s.dropna()
    if training.is_numeric(nn) and nn.nunique() > 2:
        vals = np.unique(np.quantile(nn.astype(float), np.linspace(0.05, 0.95, n)))
        if nn.nunique() <= n and np.allclose(nn, np.round(nn)):
            vals = np.sort(nn.unique().astype(float))
        return "numeric", [float(v) for v in vals]
    top = nn.astype(object).value_counts().head(min(n, 15))
    return "categorical", list(top.index)


def pdp(xid: str, feature: str, grid_points: int = 20, ice_lines: int = 30, centered: bool = False) -> dict[str, Any]:
    c = _context(xid)
    X = c["X"]
    if feature not in X.columns:
        raise AppError("UNKNOWN_FEATURE", f"'{feature}' is not a model input; choose one of {list(X.columns)[:20]}")
    Xs = X.iloc[c["rows"]].reset_index(drop=True)
    kind, grid = _grid(X.iloc[c["rows"]][feature], max(3, min(grid_points, MAX_GRID)))
    if len(grid) < 2:
        raise AppError("CONSTANT_FEATURE", f"'{feature}' has a single value in the explained rows; nothing to vary")
    preds = np.empty((len(Xs), len(grid)))
    for j, v in enumerate(grid):
        Xg = Xs.copy()
        Xg[feature] = v
        preds[:, j] = _predict(c, Xg)
    if centered:
        preds = preds - preds[:, [0]]
    mean = preds.mean(axis=0)
    rng = np.random.default_rng(0)
    ice_idx = np.sort(rng.choice(len(Xs), size=min(max(0, ice_lines), MAX_ICE, len(Xs)), replace=False))
    xs = grid if kind == "numeric" else [str(g) for g in grid]
    label = readable(feature, feature)
    ylabel = ("相對第一個網格值的變化：" if centered else "") + _output_label(c)
    traces: list[dict[str, Any]] = [
        {"type": "scatter", "mode": "lines", "x": xs, "y": [safe_float(v) for v in preds[i]], "line": {"color": NEUTRAL, "width": 1},
         "opacity": 0.35, "hoverinfo": "skip", "showlegend": bool(k == 0), "name": "ICE（單列）", "legendgroup": "ice"}
        for k, i in enumerate(ice_idx)]
    traces.append({"type": "scatter", "mode": "lines+markers", "x": xs, "y": [safe_float(v) for v in mean], "name": "PDP（平均）",
                   "line": {"color": PRIMARY, "width": 3}, "marker": {"size": 8},
                   "hovertemplate": f"{label} = %{{x}}<br>平均 {ylabel} = %{{y:.4g}}<extra></extra>"})
    observed = X.iloc[c["rows"]][feature]
    rug = None
    if kind == "numeric":
        rug = {"type": "scatter", "mode": "markers", "x": [safe_float(v) for v in observed.dropna().astype(float)],
               "y": [float(np.nanmin(preds))] * int(observed.notna().sum()), "marker": {"symbol": "line-ns-open", "size": 8, "color": NEUTRAL},
               "name": "實際資料位置", "hoverinfo": "skip"}
        traces.append(rug)
    chart = {"data": traces, "layout": {
        "title": {"text": f"{_short(label, 30)} 的部分相依（PDP）與 ICE"},
        "xaxis": {"title": {"text": label}, **({"type": "category"} if kind == "categorical" else {})},
        "yaxis": {"title": {"text": ylabel}}, "legend": {"orientation": "h", "y": -0.2}, "hovermode": "closest"}}
    spread = float(np.max(mean) - np.min(mean))
    return {"feature": feature, "kind": kind, "grid": [safe_float(g) if kind == "numeric" else str(g) for g in grid],
            "pdp": [safe_float(v) for v in mean], "rows_used": int(len(Xs)), "ice_rows": [int(c["rows"][i]) for i in ice_idx],
            "centered": centered, "effect_range": safe_float(spread), "output": ylabel, "chart": chart,
            "summary": f"在 {len(Xs)} 列開發資料上，把 {label} 從 {xs[0]} 改到 {xs[-1]}，平均{_output_label(c)}的變化範圍是 {spread:.4g}。",
            "note": PDP_NOTE, "caveats": CAVEATS}


# ---------------------------------------------------------------- cohorts
def _raw_rows(c: dict[str, Any]) -> pd.DataFrame:
    """All dataset columns for the explained rows (same row numbering as the explanation)."""
    cfg = c["e"].config
    df = files.read_version(c["e"].dataset_version_id)
    df = df.loc[df[cfg["target"]].notna()].reset_index(drop=True)
    return df.iloc[c["rows"]].reset_index(drop=True)


def _groups(s: pd.Series, bins: int) -> tuple[str, pd.Series, list[str]]:
    """Group labels per row and their display order (numeric bins low → high; categories by size, 其他／缺值 last)."""
    if training.is_numeric(s) and s.nunique() > max(bins, 6):
        q = pd.qcut(s.astype(float), q=bins, duplicates="drop")
        name = {iv: f"{iv.left:.4g} – {iv.right:.4g}" for iv in q.cat.categories}
        labels = q.map(name).astype(object).where(q.notna(), "缺值")
        order = [name[iv] for iv in q.cat.categories] + (["缺值"] if q.isna().any() else [])
        return "numeric", labels.astype(str), order
    vals = s.astype(object).where(s.notna(), "缺值").astype(str)
    top = vals.value_counts().head(MAX_COHORTS - 1).index
    labels = vals.where(vals.isin(top), "其他")
    order = [g for g in labels.value_counts().index if g not in ("其他", "缺值")] + [g for g in ("其他", "缺值") if (labels == g).any()]
    return "categorical", labels, order


def cohorts(xid: str, column: str, bins: int = 4, acknowledge_sensitive: bool = False, top_features: int = 6) -> dict[str, Any]:
    c = _context(xid)
    raw = _raw_rows(c)
    if column not in raw.columns:
        raise AppError("UNKNOWN_COLUMN", f"'{column}' is not a column of this dataset version")
    sensitive = bool(SENSITIVE.search(column))
    if sensitive and not acknowledge_sensitive:
        raise AppError("SENSITIVE_COLUMN", f"「{column}」看起來是敏感欄位。{ETHICS_NOTE} 確認要比較的話，請勾選同意後再送出。", status_code=409,
                       details={"column": column, "ethics_note": ETHICS_NOTE})
    d, task, target = c["d"], c["task"], c["e"].config["target"]
    Xs = c["X"].iloc[c["rows"]].reset_index(drop=True)
    pred = _predict(c, Xs)
    y = raw[target]
    if task == "classification":
        cls = c["meta"].get("class") or c["classes"][c["ci"]]
        actual = (y.astype(str) == str(cls)).astype(float).to_numpy()
        label_pred = np.asarray(c["pipe"].predict(Xs)).astype(str)
        correct = (label_pred == y.astype(str).to_numpy()).astype(float)
    else:
        actual = pd.to_numeric(y, errors="coerce").to_numpy(dtype=float)
        correct = None
    agg = np.asarray(d["aggregated_abs"], dtype=float)  # rows × original columns, |SHAP| summed per original column
    originals = d["originals"]
    kind, groups, order = _groups(raw[column], max(2, min(bins, 8)))
    overall_imp = agg.mean(axis=0)
    top_idx = list(np.argsort(-overall_imp)[:max(3, min(top_features, 12))])

    def stats(mask: np.ndarray, name: str) -> dict[str, Any]:
        n = int(mask.sum())
        p, a = pred[mask], actual[mask]
        row: dict[str, Any] = {"cohort": name, "n": n, "share": safe_float(n / len(mask)), "mean_prediction": safe_float(p.mean()) if n else None,
                               "mean_actual": safe_float(np.nanmean(a)) if n else None}
        if task == "classification":
            row["accuracy"] = safe_float(correct[mask].mean()) if n and correct is not None else None
            row["calibration_gap"] = safe_float(p.mean() - np.nanmean(a)) if n else None
        else:
            err = p - a
            row["mae"] = safe_float(np.nanmean(np.abs(err))) if n else None
            row["rmse"] = safe_float(float(np.sqrt(np.nanmean(err ** 2)))) if n else None
            row["bias"] = safe_float(np.nanmean(err)) if n else None
        imp = agg[mask].mean(axis=0) if n else np.zeros(agg.shape[1])
        row["importance"] = {originals[i]: safe_float(imp[i]) for i in top_idx}
        row["top_features"] = [originals[i] for i in np.argsort(-imp)[:3]] if n else []
        row["small"] = n < 30
        return row

    table = [stats((groups == g).to_numpy(), g) for g in order]
    overall = stats(np.ones(len(groups), dtype=bool), "全部")
    metric = "accuracy" if task == "classification" else "mae"
    metric_label = "準確率" if task == "classification" else "平均絕對誤差（MAE）"
    feats = [originals[i] for i in top_idx]
    z = [[r["importance"][f] for f in feats] for r in table]
    names = [f"{r['cohort']}（n={r['n']}）" for r in table]
    charts = [
        {"id": "cohort_metric", "title": f"各群{metric_label}", "spec": {
            "data": [{"type": "bar", "orientation": "h", "y": names, "x": [r[metric] for r in table], "marker": {"color": PRIMARY},
                      "hovertemplate": f"%{{y}}<br>{metric_label} %{{x:.4g}}<extra></extra>"}],
            "layout": {"title": {"text": f"依 {column} 分群的{metric_label}"}, "yaxis": {"autorange": "reversed", "automargin": True},
                       "xaxis": {"title": {"text": metric_label}},
                       "shapes": [{"type": "line", "x0": overall[metric], "x1": overall[metric], "yref": "paper", "y0": 0, "y1": 1,
                                   "line": {"dash": "dot", "color": NEUTRAL}}] if overall[metric] is not None else [],
                       "annotations": [{"x": overall[metric], "y": 1.02, "yref": "paper", "text": "全部", "showarrow": False}] if overall[metric] is not None else []}}},
        {"id": "cohort_importance", "title": "各群最重要的特徵（平均 |SHAP|）", "spec": {
            "data": [{"type": "heatmap", "z": z, "x": [_short(readable(f, f), 18) for f in feats], "y": names, "colorscale": SEQUENTIAL,
                      "hovertemplate": "%{y}<br>%{x}：平均 |SHAP| %{z:.4g}<extra></extra>", "colorbar": {"title": {"text": "平均<br>|SHAP|"}, "thickness": 10}}],
            "layout": {"title": {"text": f"依 {column} 分群：特徵重要度"}, "yaxis": {"autorange": "reversed", "automargin": True}, "xaxis": {"automargin": True}}}},
    ]
    findings = []
    valid = [r for r in table if r[metric] is not None and not r["small"]]
    if len(valid) >= 2 and overall[metric]:
        worst = (min if task == "classification" else max)(valid, key=lambda r: r[metric])
        best = (max if task == "classification" else min)(valid, key=lambda r: r[metric])
        findings.append(f"{metric_label}最差的是「{worst['cohort']}」（{worst[metric]:.4g}），最好的是「{best['cohort']}」（{best[metric]:.4g}），全部為 {overall[metric]:.4g}。")
    for r in valid:
        if r["top_features"] and overall["top_features"] and r["top_features"][0] != overall["top_features"][0]:
            findings.append(f"在「{r['cohort']}」裡，模型最依賴 {r['top_features'][0]}，跟整體（{overall['top_features'][0]}）不同。")
    if any(r["small"] for r in table):
        findings.append("有些群組不到 30 列（表格中標示），數字容易受少數列影響。")
    return {"column": column, "kind": kind, "task": task, "metric": metric, "cohorts": table, "overall": overall, "features": feats,
            "charts": charts, "findings": findings[:5], "rows_used": int(len(groups)), "sensitive": sensitive,
            "ethics_note": ETHICS_NOTE if sensitive else None, "caveats": CAVEATS,
            "note": "只用 SHAP 解釋過的開發資料列；測試集不參與。誤差與重要度差異描述模型行為，不代表因果。"}
