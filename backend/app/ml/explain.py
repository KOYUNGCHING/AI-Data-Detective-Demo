"""Phase 4 — SHAP model explanations (spec §40–§47, ADR 0009).

* Runs as a background Job; explains a sample of *development* rows (never the reserved test rows).
* Explainer: TreeExplainer (tree_path_dependent) for tree ensembles, LinearExplainer for linear models, PermutationExplainer for
  anything else (hard caps on rows and evaluations). The choice, model output, background size, sample size
  and shap version are recorded.
* Explains the fitted pipeline: SHAP values are computed on the model's input features (after scaling /
  one-hot) and also aggregated back to the original columns, so an encoded column is never shown as if it
  were the raw value.
* Additivity is verified: base value + Σ contributions ≈ model output.
"""
from __future__ import annotations

import io
import json
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select

from ..core.errors import AppError
from ..core.palette import HIGHLIGHT, PRIMARY, SERIES
from ..core.responses import new_id
from ..data_engine.utils import safe_float, to_jsonable
from ..storage import files
from ..storage.artifacts import artifact_key, get_artifact_store
from ..storage.db import Experiment, Explanation, session_scope
from ..storage.scope import get_scoped
from ..workers import jobs
from . import training

TREE = ("RandomForest", "ExtraTrees", "DecisionTree", "GradientBoosting", "XGB", "LGBM")
LINEAR = ("LogisticRegression", "LinearRegression", "Ridge", "Lasso", "ElasticNet", "SGD")
MAX_SAMPLE, MAX_BACKGROUND, MAX_PERMUTATION_ROWS = 500, 100, 200
CAVEATS = [
    "特徵貢獻描述的是模型的行為，不是現實中的因果效果。",
    "高度相關的特徵可能互相分攤重要性；單看一個特徵的貢獻可能低估它。",
    "不同的背景資料（background）或抽樣可能改變結果。",
    "超出訓練資料範圍的輸入，解釋可能不可靠。",
]


def shap_available() -> bool:
    try:
        import shap  # noqa: F401
    except ImportError:
        return False
    return True


def _load(exp_id: str) -> tuple[Experiment, dict[str, Any]]:
    with session_scope() as s:
        e = get_scoped(s, Experiment, exp_id, "Experiment")
    if e.task_type not in ("classification", "regression"):
        raise AppError("NOT_SUPPORTED", "SHAP explanations are available for classification and regression experiments")
    if e.status != "completed" or not e.artifact_ref or not e.artifact_checksum:
        raise AppError("NOT_READY", "The experiment must be completed first", status_code=409)
    return e, training.load_trusted_bundle(e.artifact_ref, e.artifact_checksum)


def _inputs(e: Experiment, bundle: dict[str, Any]) -> tuple[pd.DataFrame, np.ndarray]:
    cfg = e.config
    df = files.read_version(e.dataset_version_id)
    df = df.loc[df[cfg["target"]].notna()].reset_index(drop=True)
    if bundle.get("raw_input"):
        X = df[bundle["input_columns"]]
    else:
        X, _ = training.expand_datetimes(df[cfg["features"]])
        X = X[bundle["input_columns"]].copy()
        for c in X.columns:
            if not training.is_numeric(X[c]):
                X[c] = X[c].astype("object").where(X[c].notna(), np.nan)
    test = set(int(i) for i in bundle.get("test_index", []))
    dev = np.array([i for i in range(len(X)) if i not in test], dtype=int)
    return X, dev


def _transformed(pipe: Any, X: pd.DataFrame) -> pd.DataFrame:
    pre = pipe[:-1]
    Xt = pre.transform(X)
    if hasattr(Xt, "toarray"):
        Xt = Xt.toarray()
    try:
        names = [str(n) for n in pre[-1].get_feature_names_out()]
    except Exception:  # noqa: BLE001
        names = [f"f{i}" for i in range(np.asarray(Xt).shape[1])]
    # Trees in sklearn split on float32 values; rounding here keeps SHAP's tree walk and model.predict identical.
    return pd.DataFrame(np.asarray(Xt, dtype=np.float32).astype(np.float64), columns=names, index=X.index)


def feature_mapping(transformed: list[str], originals: list[str]) -> dict[str, str]:
    """transformed model input → original column (one-hot `district_大安區` → `district`)."""
    by_len = sorted(originals, key=len, reverse=True)
    out = {}
    for t in transformed:
        base = t.split("__", 1)[1] if "__" in t and t.split("__", 1)[0] in ("num", "cat", "remainder") else t
        out[t] = next((o for o in by_len if base == o or base.startswith(o + "_")), base)
    return out


def _explainer(model: Any, background: pd.DataFrame, task: str, class_index: int) -> tuple[Any, str, str]:
    import shap

    name = type(model).__name__
    if any(k in name for k in TREE) and "HistGradientBoosting" not in name:
        try:
            # tree_path_dependent uses the training cover of each node as the background: exact and additive.
            # (shap 0.54's interventional mode broke additivity on one-hot inputs in our tests.)
            ex = shap.TreeExplainer(model, feature_perturbation="tree_path_dependent")
            boosted = any(k in name for k in ("GradientBoosting", "XGB", "LGBM"))
            out = ("raw (log-odds)" if boosted else "probability") if task == "classification" else "raw"
            return ex, "TreeExplainer", out
        except Exception:  # noqa: BLE001 — fall through to the model-agnostic explainer
            pass
    if any(k in name for k in LINEAR):
        ex = shap.LinearExplainer(model, background)
        return ex, "LinearExplainer", "log-odds" if task == "classification" else "raw"
    if task == "classification":
        def f(x: np.ndarray) -> np.ndarray:
            return model.predict_proba(pd.DataFrame(x, columns=background.columns))[:, class_index]
    else:
        def f(x: np.ndarray) -> np.ndarray:
            return model.predict(pd.DataFrame(x, columns=background.columns))
    return shap.PermutationExplainer(f, background.to_numpy()), "PermutationExplainer", "probability" if task == "classification" else "raw"


def _values(ex: Any, kind: str, X: pd.DataFrame, task: str, class_index: int) -> tuple[np.ndarray, float]:
    if kind == "PermutationExplainer":
        r = ex(X.to_numpy(), max_evals=max(2 * X.shape[1] + 1, 50), silent=True)
    else:
        r = ex(X, check_additivity=False) if kind == "TreeExplainer" else ex(X)  # we verify additivity ourselves
    vals, base = np.asarray(r.values), np.asarray(r.base_values)
    if vals.ndim == 3:  # (rows, features, classes)
        vals, base = vals[:, :, class_index], base[:, class_index] if base.ndim == 2 else base
    elif task == "classification" and kind == "TreeExplainer" and vals.ndim == 2 and base.ndim == 2:
        base = base[:, class_index]
    return vals, float(np.mean(base))


def _model_output(model: Any, kind: str, output: str, X: pd.DataFrame, task: str, class_index: int) -> np.ndarray:
    if task == "regression":
        return model.predict(X)
    if output.startswith("log-odds") or output.startswith("raw"):
        if hasattr(model, "decision_function"):
            d = model.decision_function(X)
            return d if d.ndim == 1 else d[:, class_index]
        p = np.clip(model.predict_proba(X)[:, class_index], 1e-12, 1 - 1e-12)
        return np.log(p / (1 - p))
    return model.predict_proba(X)[:, class_index]


def start(exp_id: str, sample_size: int = 300, background_size: int = 100, target_class: str | None = None) -> dict[str, Any]:
    if not shap_available():
        raise AppError("OPTIONAL_DEPENDENCY_MISSING", "SHAP needs the 'shap' package (pip install shap).")
    e, bundle = _load(exp_id)
    classes = [str(c) for c in bundle.get("classes", [])]
    if e.task_type == "classification":
        if target_class is not None and target_class not in classes:
            raise AppError("INVALID_CLASS", f"class must be one of {classes}")
        target_class = target_class or (classes[-1] if classes else None)
    cfg = {"sample_size": int(min(MAX_SAMPLE, max(20, sample_size))), "background_size": int(min(MAX_BACKGROUND, max(10, background_size))),
           "class": target_class, "seed": int((e.config or {}).get("seed", 42))}
    xid = new_id("xpl")
    with session_scope() as s:
        s.add(Explanation(id=xid, experiment_id=exp_id, status="queued", config=cfg, meta={}))

    def mark(job_id: str) -> None:
        with session_scope() as s:
            x = s.get(Explanation, xid)
            if x:
                x.job_id = job_id

    jobs.submit("explain_model", xid, before_dispatch=mark)
    return get(xid)


@jobs.register("explain_model", "xai")
def _explain_job(xid: str, payload: dict[str, Any]) -> tuple[Any, Any]:
    def task(ctx: jobs.JobContext) -> None:
        _compute(xid, ctx)

    def on_done(status: str) -> None:
        with session_scope() as s:
            x = s.get(Explanation, xid)
            if x and x.status not in ("completed",):
                j = jobs.get_job(x.job_id) if x.job_id else {}
                x.status, x.error = status, (j or {}).get("error")

    return task, on_done


def _compute(xid: str, ctx: jobs.JobContext) -> None:
    import shap

    with session_scope() as s:
        x = s.get(Explanation, xid)
        assert x is not None
        exp_id, cfg = x.experiment_id, dict(x.config)
    e, bundle = _load(exp_id)
    pipe = bundle["model"]
    model = pipe[-1]
    task = e.task_type
    classes = [str(c) for c in bundle.get("classes", [])]
    class_index = classes.index(cfg["class"]) if task == "classification" and cfg.get("class") in classes else 0
    if task == "classification" and hasattr(model, "classes_"):
        class_index = [str(c) for c in model.classes_].index(cfg["class"]) if cfg.get("class") in [str(c) for c in model.classes_] else class_index
    ctx.progress(0.05, "loading development rows (test rows excluded)", stage="prepare")
    X, dev = _inputs(e, bundle)
    rng = np.random.default_rng(cfg["seed"])
    sample = rng.choice(dev, size=min(cfg["sample_size"], len(dev)), replace=False)
    bg = rng.choice(dev, size=min(cfg["background_size"], len(dev)), replace=False)
    Xs, Xb = _transformed(pipe, X.iloc[sample]), _transformed(pipe, X.iloc[bg])
    ex, kind, output = _explainer(model, Xb, task, class_index)
    if kind == "PermutationExplainer" and len(Xs) > MAX_PERMUTATION_ROWS:
        Xs, sample = Xs.iloc[:MAX_PERMUTATION_ROWS], sample[:MAX_PERMUTATION_ROWS]
    ctx.progress(0.2, f"{kind} on {len(Xs)} rows × {Xs.shape[1]} model inputs", stage="shap")
    vals, base = _values(ex, kind, Xs, task, class_index)
    ctx.check_cancelled()
    out = _model_output(model, kind, output, Xs, task, class_index)
    add_err = float(np.max(np.abs(base + vals.sum(axis=1) - out))) if len(out) else 0.0
    mapping = feature_mapping(list(Xs.columns), list(X.columns))
    originals = list(dict.fromkeys(mapping.values()))
    agg = np.stack([np.abs(vals[:, [i for i, c in enumerate(Xs.columns) if mapping[c] == o]]).sum(axis=1) for o in originals], axis=1)
    payload = {"columns": list(Xs.columns), "mapping": mapping, "originals": originals, "values": vals.round(6).tolist(),
               "x_transformed": Xs.to_numpy().round(6).tolist(), "row_index": [int(i) for i in sample],
               "raw": to_jsonable(X.iloc[sample].astype(object).where(X.iloc[sample].notna(), None).to_dict(orient="records")),
               "base_value": base, "output": to_jsonable(out), "aggregated_abs": agg.round(6).tolist()}
    key = artifact_key("explanations", xid, "json")
    ref = get_artifact_store().put(json.dumps(payload, ensure_ascii=False, default=str).encode(), key, "application/json")
    meta = {"explainer": kind, "model_output": output, "class": cfg.get("class"), "rows_explained": int(len(Xs)), "background_rows": int(len(Xb)),
            "model_inputs": int(Xs.shape[1]), "original_columns": len(originals), "shap_version": shap.__version__,
            "additivity_max_error": safe_float(add_err), "additivity_ok": bool(add_err < 1e-3 * max(1.0, float(np.abs(out).max() if len(out) else 1))),
            "dataset_version_id": e.dataset_version_id, "model": type(model).__name__, "test_rows_used": 0, "caveats": CAVEATS}
    with session_scope() as s:
        xx = s.get(Explanation, xid)
        if xx:
            xx.status, xx.meta, xx.artifact = "completed", to_jsonable(meta), ref.to_dict()
    ctx.add_result("explanation", xid)


def get(xid: str) -> dict[str, Any]:
    with session_scope() as s:
        x = get_scoped(s, Explanation, xid, "Explanation")
        d = {"id": x.id, "experiment_id": x.experiment_id, "status": x.status, "config": x.config, "meta": x.meta, "job_id": x.job_id,
             "error": x.error, "created_at": x.created_at.isoformat()}
    if d["job_id"]:
        d["job"] = jobs.get_job(d["job_id"])
    return d


def list_for(exp_id: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        get_scoped(s, Experiment, exp_id, "Experiment")
        return [{"id": x.id, "status": x.status, "meta": x.meta, "created_at": x.created_at.isoformat()}
                for x in s.scalars(select(Explanation).where(Explanation.experiment_id == exp_id).order_by(Explanation.created_at.desc())).all()]


def _payload(xid: str) -> tuple[dict[str, Any], dict[str, Any]]:
    with session_scope() as s:
        x = get_scoped(s, Explanation, xid, "Explanation")
        if x.status != "completed" or not x.artifact:
            raise AppError("NOT_READY", f"Explanation is {x.status}", status_code=409)
        meta, key, exp_id = dict(x.meta), x.artifact["key"], x.experiment_id
    with get_artifact_store().get(key) as f:
        data = json.load(io.TextIOWrapper(f, encoding="utf-8"))
    data["experiment_id"] = exp_id
    return meta, data


def readable(name: str, original: str | None) -> str:
    """Model-input name → what a person reads (spec §95 R-13): `district_大安區` → `district = 大安區`,
    `building_age_infrequent_sklearn` → `building_age：少見類別`."""
    if not original or name == original:
        return name
    if name.startswith(original + "_"):
        rest = name[len(original) + 1:]
        if rest == "infrequent_sklearn":
            return f"{original}：少見類別"
        if rest in ("nan", "None", "missing_value"):
            return f"{original}：缺值"
        return f"{original} = {rest}"
    return name


def _short(label: str, n: int = 26) -> str:
    return label if len(label) <= n else label[: n - 1] + "…"


def global_view(xid: str, top: int = 15) -> dict[str, Any]:
    from ..storage.charts import save_charts

    meta, d = _payload(xid)
    vals, X = np.asarray(d["values"]), np.asarray(d["x_transformed"])
    cols = d["columns"]
    mean_abs = np.abs(vals).mean(axis=0)
    order = np.argsort(-mean_abs)[:top]
    agg = np.asarray(d["aggregated_abs"]).mean(axis=0)
    agg_order = np.argsort(-agg)[:top]
    rows = [{"feature": cols[i], "label": readable(cols[i], d["mapping"][cols[i]]), "original": d["mapping"][cols[i]], "mean_abs_shap": safe_float(mean_abs[i])} for i in order]
    agg_rows = [{"column": d["originals"][i], "mean_abs_shap": safe_float(agg[i])} for i in agg_order]
    bee = []
    for rank, i in enumerate(order[::-1]):
        x = X[:, i]
        span = (np.nanmax(x) - np.nanmin(x)) or 1.0
        color = ((x - np.nanmin(x)) / span).round(3)
        jitter = np.random.default_rng(i).uniform(-0.3, 0.3, len(x))
        label = readable(cols[i], d["mapping"].get(cols[i]))
        bee.append({"type": "scattergl", "mode": "markers", "x": to_jsonable(vals[:, i]), "y": to_jsonable(rank + jitter), "name": label, "showlegend": False,
                    "hovertemplate": "%{fullData.name}<br>SHAP = %{x:.4g}<extra></extra>",
                    "marker": {"size": 5, "color": to_jsonable(color), "colorscale": [[0, SERIES[2]], [1, SERIES[1]]], "cmin": 0, "cmax": 1,
                               **({"colorbar": {"title": {"text": "特徵值<br>高", "side": "top"}, "thickness": 10, "len": 0.6, "x": 1.02, "xpad": 6,
                                                "tickvals": [0, 1], "ticktext": ["低", "高"]}} if rank == len(order) - 1 else {})}})
    names = [_short(readable(cols[i], d["mapping"].get(cols[i]))) for i in order[::-1]]
    top_i = int(order[0]) if len(order) else 0
    raw_col = d["mapping"][cols[top_i]] if cols else None
    raw_x = [r.get(raw_col) for r in d["raw"]] if raw_col else []
    charts = [
        {"title": "平均 |SHAP|（依原始欄位彙總）", "kind": "shap_bar", "spec": {"data": [{"type": "bar", "orientation": "h", "y": [r["column"] for r in agg_rows][::-1], "x": [r["mean_abs_shap"] for r in agg_rows][::-1], "marker": {"color": PRIMARY}}],
                                                                       "layout": {"title": {"text": "Mean |SHAP| by original column"}, "yaxis": {"automargin": True}, "height": max(300, 26 * len(agg_rows) + 100)}}},
        {"title": "SHAP 摘要（beeswarm，模型輸入）", "kind": "shap_beeswarm", "spec": {"data": bee, "layout": {"title": {"text": "SHAP summary (each dot = one row)"}, "margin": {"r": 70},
                                                                       "yaxis": {"tickmode": "array", "tickvals": list(range(len(names))), "ticktext": names, "automargin": True},
                                                                       "xaxis": {"title": {"text": "SHAP value (impact on model output)"}, "zeroline": True}, "height": max(320, 28 * len(names) + 120)}}},
        {"title": f"相依圖：{readable(cols[top_i], raw_col) if cols else ''}", "kind": "shap_dependence", "spec": {"data": [{"type": "scattergl", "mode": "markers", "x": to_jsonable(raw_x), "y": to_jsonable(vals[:, top_i]), "marker": {"size": 5, "color": PRIMARY}}],
                                                                         "layout": {"title": {"text": f"Dependence: {readable(cols[top_i], raw_col) if cols else ''}"}, "xaxis": {"title": {"text": raw_col or ''}}, "yaxis": {"title": {"text": "SHAP value"}},
                                                                                    "shapes": [{"type": "line", "xref": "paper", "x0": 0, "x1": 1, "y0": 0, "y1": 0, "line": {"dash": "dot", "color": HIGHLIGHT}}]}}},
    ]
    with session_scope() as s:
        e = s.get(Experiment, d["experiment_id"])
        vid = e.dataset_version_id if e else None
    saved = save_charts("explanation", xid, vid, charts)
    with session_scope() as s:  # attach chart ids so evidence / reports can reference them
        x = s.get(Explanation, xid)
        if x:
            x.meta = {**(x.meta or {}), "chart_ids": [c["id"] for c in saved], "top_columns": agg_rows[:8]}
    return {"meta": meta, "model_inputs": rows, "original_columns": agg_rows, "charts": saved}


def local_view(xid: str, row_index: int) -> dict[str, Any]:
    """Explain one development row (dataset row number after dropping missing targets). Test rows are refused."""
    meta, d = _payload(xid)
    e, bundle = _load(d["experiment_id"])
    X, dev = _inputs(e, bundle)
    if row_index < 0 or row_index >= len(X):
        raise AppError("ROW_OUT_OF_RANGE", f"row_index must be between 0 and {len(X) - 1}")
    if row_index not in set(dev.tolist()):
        raise AppError("TEST_ROW", "這一列屬於保留的最終測試集；為了不偷看測試資料，不提供它的解釋。", status_code=409)
    pipe, model = bundle["model"], bundle["model"][-1]
    task = e.task_type
    classes = [str(c) for c in getattr(model, "classes_", [])]
    ci = classes.index(meta["class"]) if meta.get("class") in classes else 0
    rng = np.random.default_rng(int((e.config or {}).get("seed", 42)))
    bg = rng.choice(dev, size=min(int(meta.get("background_rows", 100)), len(dev)), replace=False)
    Xr, Xb = _transformed(pipe, X.iloc[[row_index]]), _transformed(pipe, X.iloc[bg])
    ex, kind, output = _explainer(model, Xb, task, ci)
    vals, base = _values(ex, kind, Xr, task, ci)
    out = float(_model_output(model, kind, output, Xr, task, ci)[0])
    mapping = d["mapping"]
    contrib = sorted([{"feature": c, "label": readable(c, mapping.get(c, c)), "original": mapping.get(c, c), "value": safe_float(Xr.iloc[0][c]),
                       "shap": safe_float(vals[0, i])}
                      for i, c in enumerate(Xr.columns)], key=lambda r: -abs(r["shap"] or 0))
    raw = X.iloc[row_index].astype(object).where(X.iloc[row_index].notna(), None).to_dict()
    top = contrib[:12]
    rest = sum((r["shap"] or 0) for r in contrib[12:])
    measure = ["absolute", *["relative"] * (len(top) + (1 if contrib[12:] else 0)), "total"]
    xs = ["基準值", *[_short(readable(r["feature"], r["original"]), 20) for r in top], *(["其他"] if contrib[12:] else []), "預測"]
    ys = [base, *[r["shap"] for r in top], *([rest] if contrib[12:] else []), out]
    chart = {"data": [{"type": "waterfall", "orientation": "v", "measure": measure, "x": xs, "y": to_jsonable(ys),
                       "increasing": {"marker": {"color": SERIES[1]}}, "decreasing": {"marker": {"color": SERIES[2]}}, "totals": {"marker": {"color": PRIMARY}}}],
             "layout": {"title": {"text": f"Row {row_index}: contributions ({output})"}, "xaxis": {"type": "category", "automargin": True}}}
    return {"row_index": row_index, "raw": to_jsonable(raw), "explainer": kind, "model_output": output, "class": meta.get("class"),
            "base_value": safe_float(base), "prediction": safe_float(out), "contributions": contrib,
            "additivity_error": safe_float(abs(base + float(np.sum(vals[0])) - out)), "chart": chart, "caveats": CAVEATS,
            "note": "SHAP 顯示這個模型如何得到這個預測；改變特徵值不保證現實結果會照著改變（不是反事實證明）。"}


def dev_rows(exp_id: str, limit: int = 200) -> list[int]:
    e, bundle = _load(exp_id)
    _, dev = _inputs(e, bundle)
    return [int(i) for i in dev[:limit]]
