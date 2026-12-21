"""Training pipeline (SRS §16.5).

Leakage discipline:
* Imputation / scaling / encoding live inside an sklearn Pipeline and are fit on the
  training fold only, then applied to the validation fold.
* A final test split is reserved up-front and is NOT touched while iterating; it can be
  evaluated exactly once via `evaluate_final_test` (requires explicit approval).
"""
from __future__ import annotations

import io
import platform
from typing import Any

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.base import clone
from sklearn.compose import ColumnTransformer
from sklearn.decomposition import PCA
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.model_selection import (
    GroupKFold,
    GroupShuffleSplit,
    KFold,
    StratifiedKFold,
    TimeSeriesSplit,
    train_test_split,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from ..core.errors import AppError
from ..core.palette import HIGHLIGHT
from ..data_engine import visualization as viz
from ..data_engine.leakage import target_reconstruction, target_separation
from ..data_engine.profiling import infer_semantic_type
from ..data_engine.utils import df_to_records, is_bool, is_datetime, is_numeric, safe_float, to_jsonable
from . import evaluation as ev
from .model_registry import ModelSpec

MAX_UNSUPERVISED_ROWS = 50_000
MAX_AGGLOMERATIVE_ROWS = 10_000


# ---------------------------------------------------------------- data prep
def expand_datetimes(X: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """Deterministic (non-learned) datetime → year/month/dayofweek expansion; safe before splitting."""
    notes = []
    out = X.copy()
    for c in list(out.columns):
        if is_datetime(out[c]):
            d = out.pop(c)
            out[f"{c}__year"] = d.dt.year
            out[f"{c}__month"] = d.dt.month
            out[f"{c}__dayofweek"] = d.dt.dayofweek
            notes.append(f"Datetime column '{c}' expanded to year/month/day-of-week.")
    for c in out.columns:
        if is_bool(out[c]):
            out[c] = out[c].astype("Float64").astype(float)
    return out, notes


def build_preprocessor(X: pd.DataFrame) -> tuple[ColumnTransformer, list[str], list[str]]:
    num = [c for c in X.columns if is_numeric(X[c])]
    cat = [c for c in X.columns if c not in num]
    for c in cat:
        X[c] = X[c].astype("object").where(X[c].notna(), np.nan)
    transformers = []
    if num:
        transformers.append(("num", Pipeline([("impute", SimpleImputer(strategy="median")), ("scale", StandardScaler())]), num))
    if cat:
        transformers.append(("cat", Pipeline([
            ("impute", SimpleImputer(strategy="most_frequent")),
            ("onehot", OneHotEncoder(handle_unknown="infrequent_if_exist", max_categories=30, sparse_output=False)),
        ]), cat))
    if not transformers:
        raise AppError("NO_FEATURES", "No usable feature columns")
    return ColumnTransformer(transformers, remainder="drop", verbose_feature_names_out=False), num, cat


def leakage_and_quality_checks(df: pd.DataFrame, features: list[str], target: str | None, task: str,
                               overrides: dict[str, str]) -> list[dict[str, Any]]:
    warnings_: list[dict[str, Any]] = []

    def w(code: str, msg: str, severity: str = "warning", **d: Any) -> None:
        warnings_.append({"code": code, "severity": severity, "message": msg, **d})

    for f in features:
        sem = overrides.get(f) or infer_semantic_type(f, df[f])
        if sem == "identifier":
            w("IDENTIFIER_FEATURE", f"'{f}' looks like an identifier; IDs rarely generalise and can leak row identity.", feature=f)
        if sem in ("constant",):
            w("CONSTANT_FEATURE", f"'{f}' is constant and carries no information.", "info", feature=f)
    if target:
        y = df[target]
        for f in features:
            x = df[f]
            if f.lower() == target.lower() or x.equals(y):
                w("TARGET_COPY", f"'{f}' is identical to the target — certain target leakage.", "error", feature=f)
                continue
            if is_numeric(x) and is_numeric(y) and task == "regression":
                r = x.corr(y)
                if r is not None and abs(r) > 0.98:
                    w("HIGH_TARGET_CORRELATION", f"'{f}' has |r|={abs(r):.3f} with the target — check it is available at prediction time.", feature=f)
            elif task == "classification":
                sub = pd.DataFrame({"x": x.astype("string"), "y": y.astype("string")}).dropna()
                nx = sub["x"].nunique()
                if 1 < nx < max(len(sub) * 0.5, 3) and (sub.groupby("x")["y"].nunique() == 1).all() and sub["y"].nunique() > 1:
                    w("PERFECT_PREDICTOR", f"'{f}' perfectly determines the target — possible leakage (e.g. a post-outcome field).", feature=f)
        if task == "regression":
            for hit in target_reconstruction(df, features, target):
                w("TARGET_DERIVED_FEATURE",
                  f"'{hit['column']}' {hit['op']} '{hit['other']}' rebuilds the target (|r|={hit['r']:.4f}) — "
                  f"'{hit['column']}' was probably computed from '{target}'. Remove it.", "error", feature=hit["column"])
        if task == "classification":
            for hit in target_separation(df, features, target):
                how = f"'{hit['column']}' {hit['op']} '{hit['other']}'" if hit["other"] else f"'{hit['column']}' alone"
                w("TARGET_DERIVED_FEATURE",
                  f"{how} splits the target classes perfectly at one threshold — '{hit['column']}' is probably a "
                  f"post-outcome field or computed from '{target}'. Remove it.", "error", feature=hit["column"])
        if task == "classification":
            vc = y.value_counts(normalize=True)
            if len(vc) and vc.min() < 0.1:
                w("CLASS_IMBALANCE", f"Minority class '{vc.idxmin()}' is {vc.min():.1%} of rows; prefer macro-F1 / PR-AUC / balanced accuracy over accuracy.", minority_share=safe_float(vc.min()))
            if y.nunique() > 50:
                w("MANY_CLASSES", f"Target has {y.nunique()} classes — is this really a classification task?")
    if len(df) < 100:
        w("SMALL_SAMPLE", f"Only {len(df)} rows — estimates will be noisy.")
    return warnings_


# ---------------------------------------------------------------- splits
def reserve_test(df: pd.DataFrame, target: str | None, task: str, split: dict[str, Any], seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Return (dev_idx, test_idx) as positional indices."""
    n = len(df)
    test_size = float(split.get("test_size", 0.2) or 0)
    idx = np.arange(n)
    if test_size <= 0:
        return idx, np.array([], dtype=int)
    strategy = split.get("strategy", "holdout")
    if strategy == "timeseries":
        tcol = split.get("time_column")
        order = np.argsort(pd.to_datetime(df[tcol], errors="coerce").to_numpy(), kind="stable") if tcol else idx
        cut = int(n * (1 - test_size))
        return np.sort(order[:cut]), np.sort(order[cut:])
    if strategy == "group_kfold":
        g = df[split["group_column"]].astype("string").fillna("__NA__")
        dev, test = next(GroupShuffleSplit(n_splits=1, test_size=test_size, random_state=seed).split(idx, groups=g))
        return dev, test
    strat = df[target] if (task == "classification" and target and df[target].value_counts().min() >= 2) else None
    dev, test = train_test_split(idx, test_size=test_size, random_state=seed, stratify=strat)
    return np.sort(dev), np.sort(test)


def iter_folds(X: pd.DataFrame, y: pd.Series, task: str, split: dict[str, Any], seed: int, df_dev: pd.DataFrame):  # type: ignore[no-untyped-def]
    strategy = split.get("strategy", "holdout")
    k = int(split.get("n_splits", 5))
    if strategy == "holdout":
        vs = float(split.get("validation_size", 0.2))
        strat = y if task == "classification" and y.value_counts().min() >= 2 else None
        tr, va = train_test_split(np.arange(len(X)), test_size=vs, random_state=seed, stratify=strat)
        yield tr, va
    elif strategy == "kfold":
        yield from KFold(k, shuffle=True, random_state=seed).split(X)
    elif strategy == "stratified_kfold":
        if task != "classification":
            raise AppError("INVALID_SPLIT", "Stratified K-Fold applies to classification only")
        yield from StratifiedKFold(k, shuffle=True, random_state=seed).split(X, y)
    elif strategy == "group_kfold":
        gcol = split.get("group_column")
        if not gcol or gcol not in df_dev.columns:
            raise AppError("INVALID_SPLIT", "Group K-Fold requires a valid group_column")
        yield from GroupKFold(k).split(X, y, groups=df_dev[gcol].astype("string").fillna("__NA__"))
    elif strategy == "timeseries":
        tcol = split.get("time_column")
        if not tcol or tcol not in df_dev.columns:
            raise AppError("INVALID_SPLIT", "TimeSeriesSplit requires a valid time_column")
        order = np.argsort(pd.to_datetime(df_dev[tcol], errors="coerce").to_numpy(), kind="stable")
        for tr, va in TimeSeriesSplit(k).split(order):
            yield order[tr], order[va]
    else:
        raise AppError("INVALID_SPLIT", f"Unknown split strategy '{strategy}'")


# ---------------------------------------------------------------- supervised
def _proba(pipe: Pipeline, X: pd.DataFrame) -> np.ndarray | None:
    if hasattr(pipe, "predict_proba"):
        try:
            return pipe.predict_proba(X)
        except (AttributeError, NotImplementedError):
            return None
    return None


def train_supervised(df: pd.DataFrame, cfg: dict[str, Any], spec: ModelSpec, params: dict[str, Any],
                     overrides: dict[str, str], progress) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    task, target, seed = cfg["task_type"], cfg["target"], int(cfg.get("seed", 42))
    split = cfg.get("split", {})
    features = cfg["features"]

    missing_target = int(df[target].isna().sum())
    df = df.loc[df[target].notna()].reset_index(drop=True)
    notes = [f"Dropped {missing_target} rows with missing target."] if missing_target else []
    warnings_ = leakage_and_quality_checks(df, features, target, task, overrides)
    if any(w["severity"] == "error" for w in warnings_) and not cfg.get("acknowledge_leakage"):
        errs = [w for w in warnings_ if w["severity"] == "error"]
        # The job log / experiment card only shows the message, so name the culprits in it.
        raise AppError("LEAKAGE_DETECTED",
                       "Target leakage detected — remove: " + "; ".join(w["message"] for w in errs),
                       details={"warnings": warnings_})

    if task == "classification":
        y_all = df[target].astype("string").astype(object)
    else:
        y_all = pd.to_numeric(df[target], errors="coerce")
        if y_all.isna().any():
            raise AppError("INVALID_TARGET", "Regression target must be numeric")

    fs = cfg.get("feature_set")
    if fs:
        # Feature set runs INSIDE the pipeline: stateful features are fit on each training fold only (SRS §15.5).
        from ..feature_engineering.pipeline import FeaturePrep

        raw_inputs = list(dict.fromkeys([*features, *(c for c in fs["source_columns"] if c != target)]))
        prep = FeaturePrep(fs["specs"], [*features, *fs["output_columns"]])
        X_all = df[raw_inputs].copy()
        notes.append(f"Feature set '{fs['name']} v{fs['version']}' adds {len(fs['output_columns'])} feature(s); stateful ones are fit per training fold.")
    else:
        X_all, dt_notes = expand_datetimes(df[features])
        notes += dt_notes
    dev_idx, test_idx = reserve_test(df, target, task, split, seed)
    X_dev, y_dev, df_dev = X_all.iloc[dev_idx].reset_index(drop=True), y_all.iloc[dev_idx].reset_index(drop=True), df.iloc[dev_idx].reset_index(drop=True)
    if fs:
        pre, num_cols, cat_cols = build_preprocessor(clone(prep).fit(X_dev).transform(X_dev))
        pipe = Pipeline([("features", prep), ("preprocess", pre), ("model", spec.factory(**params))])
    else:
        pre, num_cols, cat_cols = build_preprocessor(X_dev)
        for c in cat_cols:
            X_all[c] = X_all[c].astype("object").where(X_all[c].notna(), np.nan)
        pipe = Pipeline([("preprocess", pre), ("model", spec.factory(**params))])

    classes = sorted(y_dev.unique().tolist(), key=str) if task == "classification" else []
    if task == "classification" and len(classes) < 2:
        raise AppError("INVALID_TARGET", "Classification target needs at least 2 classes")

    fold_metrics, train_metrics = [], []
    pooled_true, pooled_pred, pooled_proba = [], [], []
    last = None
    folds = list(iter_folds(X_dev, y_dev, task, split, seed, df_dev))
    for i, (tr, va) in enumerate(folds):
        progress(0.1 + 0.6 * i / len(folds), f"fold {i + 1}/{len(folds)}: fitting on {len(tr)} rows")
        p = clone(pipe)
        p.fit(X_dev.iloc[tr], y_dev.iloc[tr])
        pred = p.predict(X_dev.iloc[va])
        ytr_pred = p.predict(X_dev.iloc[tr])
        if task == "classification":
            proba = _proba(p, X_dev.iloc[va])
            fold_metrics.append(ev.classification_metrics(y_dev.iloc[va].to_numpy(), pred, proba, classes))
            train_metrics.append(ev.classification_metrics(y_dev.iloc[tr].to_numpy(), ytr_pred, None, classes))
            if proba is not None:
                pooled_proba.append(proba)
        else:
            fold_metrics.append(ev.regression_metrics(y_dev.iloc[va].to_numpy(), pred, X_dev.shape[1]))
            train_metrics.append(ev.regression_metrics(y_dev.iloc[tr].to_numpy(), ytr_pred))
        pooled_true.append(y_dev.iloc[va].to_numpy())
        pooled_pred.append(pred)
        last = (p, tr, va)

    keys = fold_metrics[0].keys()
    agg = {k: safe_float(np.nanmean([m[k] for m in fold_metrics if m.get(k) is not None])) if any(m.get(k) is not None for m in fold_metrics) else None for k in keys}
    std = {k: safe_float(np.nanstd([m[k] for m in fold_metrics if m.get(k) is not None])) if len(fold_metrics) > 1 else None for k in keys}
    train_agg = {k: safe_float(np.nanmean([m[k] for m in train_metrics if m.get(k) is not None])) if any(m.get(k) is not None for m in train_metrics) else None for k in train_metrics[0]}

    yt = np.concatenate(pooled_true)
    yp = np.concatenate(pooled_pred)
    assert last is not None
    lp, ltr, lva = last
    if task == "classification":
        proba_all = np.concatenate(pooled_proba) if len(pooled_proba) == len(folds) else None
        charts = ev.classification_charts(yt.astype(object), yp.astype(object), proba_all, classes)
        baseline = ev.classification_baseline(y_dev.iloc[ltr].to_numpy(), y_dev.iloc[lva].to_numpy())
        scoring = "f1_macro"
        gap_key = "f1_macro"
    else:
        charts = ev.regression_charts(yt.astype(float), yp.astype(float))
        baseline = ev.regression_baseline(y_dev.iloc[ltr].to_numpy(), y_dev.iloc[lva].to_numpy())
        scoring = "neg_root_mean_squared_error"
        gap_key = "r2"

    # Diagnostics: overfitting & baseline (deterministic reflection checks, SRS §27)
    tr_s, va_s = train_agg.get(gap_key), agg.get(gap_key)
    if tr_s is not None and va_s is not None and tr_s - va_s > 0.15:
        warnings_.append({"code": "OVERFITTING", "severity": "warning", "message": f"Train {gap_key}={tr_s:.3f} vs validation {va_s:.3f}: the model may be overfitting."})
    if task == "classification" and agg.get("f1_macro") is not None and baseline["f1_macro"] is not None and agg["f1_macro"] <= baseline["f1_macro"] + 0.01:
        warnings_.append({"code": "NO_BETTER_THAN_BASELINE", "severity": "warning", "message": "Validation macro-F1 is not better than the majority-class baseline."})
    if task == "regression" and agg.get("rmse") is not None and baseline["rmse"] is not None and agg["rmse"] >= baseline["rmse"] * 0.99:
        warnings_.append({"code": "NO_BETTER_THAN_BASELINE", "severity": "warning", "message": "Validation RMSE is not better than predicting the mean."})

    progress(0.75, "computing permutation importance on the validation fold")
    Xv, yv = X_dev.iloc[lva], y_dev.iloc[lva]
    if len(Xv) > 2000:
        sel = np.random.default_rng(seed).choice(len(Xv), 2000, replace=False)
        Xv, yv = Xv.iloc[sel], yv.iloc[sel]
    pi = permutation_importance(lp, Xv, yv, n_repeats=5, random_state=seed, scoring=scoring, n_jobs=1)
    importances = sorted(
        [{"feature": f, "importance": safe_float(m), "std": safe_float(s)} for f, m, s in zip(X_dev.columns, pi.importances_mean, pi.importances_std, strict=True)],
        key=lambda d: d["importance"] or 0, reverse=True)
    charts.append(ev.importance_chart(importances))
    prepared_importances = None
    if "features" in lp.named_steps:
        # The chart above shuffles *raw* inputs, so derived features (area__log1p …) are invisible there.
        # Shuffle the feature-set output instead, using the fold's fitted FeaturePrep, to rank each model input.
        Xv_t = lp.named_steps["features"].transform(Xv)
        pi_t = permutation_importance(lp[1:], Xv_t, yv, n_repeats=5, random_state=seed, scoring=scoring, n_jobs=1)
        prepared_importances = sorted(
            [{"feature": str(f), "importance": safe_float(m), "std": safe_float(s)}
             for f, m, s in zip(Xv_t.columns, pi_t.importances_mean, pi_t.importances_std, strict=True)],
            key=lambda d: d["importance"] or 0, reverse=True)
        charts.append(ev.importance_chart(prepared_importances, "Permutation importance by model input (incl. derived features)"))

    progress(0.9, f"refitting on the full development set ({len(X_dev)} rows)")
    final = clone(pipe).fit(X_dev, y_dev)
    return {
        "metrics": {"validation": agg, "validation_std": std, "train": train_agg, "folds": fold_metrics, "baseline": baseline,
                    "n_folds": len(folds), "feature_importance": importances,
                    **({"feature_importance_prepared": prepared_importances} if prepared_importances else {})},
        "charts": charts,
        "warnings": warnings_,
        "notes": notes,
        "model": final,
        "bundle_extra": {"test_index": test_idx.tolist(), "classes": classes, "input_columns": list(X_dev.columns), "raw_input": bool(fs)},
        "data_summary": {"rows_used": int(len(df)), "dev_rows": int(len(dev_idx)), "test_rows_reserved": int(len(test_idx)),
                         "numeric_features": num_cols, "categorical_features": cat_cols,
                         **({"feature_set": {"id": fs["id"], "name": fs["name"], "version": fs["version"], "output_columns": fs["output_columns"]}} if fs else {})},
    }


# ---------------------------------------------------------------- unsupervised
def train_unsupervised(df: pd.DataFrame, cfg: dict[str, Any], spec: ModelSpec, params: dict[str, Any],
                       overrides: dict[str, str], progress) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    from sklearn import metrics as skm

    task, seed = cfg["task_type"], int(cfg.get("seed", 42))
    features = cfg["features"]
    warnings_ = leakage_and_quality_checks(df, features, None, task, overrides)
    notes: list[str] = []
    cap = MAX_AGGLOMERATIVE_ROWS if spec.id == "agglomerative" else MAX_UNSUPERVISED_ROWS
    work = df
    if len(df) > cap:
        work = df.sample(cap, random_state=seed)
        notes.append(f"Fitted on a random sample of {cap:,} of {len(df):,} rows (seed {seed}).")
    X, dt_notes = expand_datetimes(work[features])
    notes += dt_notes
    pre, num_cols, cat_cols = build_preprocessor(X)
    progress(0.2, "preprocessing")
    Z = pre.fit_transform(X)
    model = spec.factory(**params)
    progress(0.4, f"fitting {spec.name}")
    charts: list[dict[str, Any]] = []
    metrics: dict[str, Any] = {}
    pca = PCA(n_components=2, random_state=seed).fit(Z) if Z.shape[1] >= 2 else None
    proj = pca.transform(Z) if pca is not None else None
    if task == "clustering":
        labels = model.fit_predict(Z)
        uniq = sorted(set(labels.tolist()))
        valid = [u for u in uniq if u != -1]
        metrics["n_clusters"] = len(valid)
        metrics["noise_points"] = int((labels == -1).sum())
        if 2 <= len(valid) < len(Z):
            mask = labels != -1
            ss = min(5000, int(mask.sum()))
            metrics["silhouette"] = safe_float(skm.silhouette_score(Z[mask], labels[mask], sample_size=ss, random_state=seed))
            metrics["davies_bouldin"] = safe_float(skm.davies_bouldin_score(Z[mask], labels[mask]))
            metrics["calinski_harabasz"] = safe_float(skm.calinski_harabasz_score(Z[mask], labels[mask]))
        else:
            warnings_.append({"code": "DEGENERATE_CLUSTERING", "severity": "warning", "message": "Fewer than 2 clusters found; quality metrics are undefined. Try different parameters."})
        sizes = pd.Series(labels).value_counts().sort_index()
        charts.append({"kind": "cluster_size", "title": "Cluster sizes", "spec": viz.bar_counts([("noise" if k == -1 else f"cluster {k}") for k in sizes.index], sizes.tolist(), "Cluster sizes", "Cluster")})
        prof = X[num_cols].assign(__cluster=labels).groupby("__cluster").mean(numeric_only=True).round(4) if num_cols else pd.DataFrame()
        metrics["cluster_profiles"] = {str(k): to_jsonable(v) for k, v in prof.to_dict(orient="index").items()}
        if num_cols and len(prof):
            z = (prof - X[num_cols].mean()) / X[num_cols].std().replace(0, 1)
            charts.append({"kind": "cluster_profiles", "title": "Cluster profiles (standardised feature means)", "spec": viz.heatmap(z.rename(index=lambda k: f"cluster {k}"), "Cluster profiles (standardised feature means)", -2, 2)})
        if proj is not None:
            charts.append({"kind": "projection", "title": "PCA projection (2D) — illustrative only", "spec": {
                "data": [{"type": "scattergl", "mode": "markers", "x": to_jsonable(proj[labels == u, 0][:3000]), "y": to_jsonable(proj[labels == u, 1][:3000]),
                          "name": "noise" if u == -1 else f"cluster {u}", "marker": {"size": 5, "opacity": 0.7}} for u in uniq],
                "layout": {"title": {"text": "PCA projection (2D) — illustrative only"}, "xaxis": {"title": {"text": "PC1"}}, "yaxis": {"title": {"text": "PC2"}}},
            }})
        notes.append("2D projections only aid interpretation; they do not prove cluster quality in high dimensions.")
        out_labels = labels
    else:
        if spec.id == "lof":
            pred = model.fit_predict(Z)
            scores = -model.negative_outlier_factor_
        else:
            model.fit(Z)
            pred = model.predict(Z)
            scores = -model.score_samples(Z)
        flags = pred == -1
        metrics.update({"anomaly_count": int(flags.sum()), "anomaly_rate": safe_float(flags.mean()), "rows_scored": int(len(Z))})
        notes.append("No labels were used: precision/recall/accuracy cannot be computed. Anomalies are unusual records, not confirmed fraud or errors.")
        charts.append({"kind": "score_distribution", "title": "Anomaly score distribution", "spec": viz.histogram(pd.Series(scores, name="Anomaly score (higher = more unusual)"), "Anomaly score distribution")})
        if proj is not None:
            charts.append({"kind": "anomaly_scatter", "title": "Anomalies on PCA projection", "spec": {
                "data": [{"type": "scattergl", "mode": "markers", "x": to_jsonable(proj[~flags, 0][:4000]), "y": to_jsonable(proj[~flags, 1][:4000]), "name": "normal", "marker": {"size": 4, "opacity": 0.5}},
                         {"type": "scattergl", "mode": "markers", "x": to_jsonable(proj[flags, 0]), "y": to_jsonable(proj[flags, 1]), "name": "anomaly", "marker": {"size": 7, "color": HIGHLIGHT}}],
                "layout": {"title": {"text": "Anomalies on PCA projection"}, "xaxis": {"title": {"text": "PC1"}}, "yaxis": {"title": {"text": "PC2"}}},
            }})
        order = np.argsort(-scores)[:25]
        top = work.iloc[order].copy()
        top.insert(0, "__anomaly_score", np.round(scores[order], 4))
        metrics["top_anomalies"] = df_to_records(top[["__anomaly_score", *features]])
        out_labels = flags.astype(int)
    progress(0.9, "saving")
    return {
        "metrics": {"unsupervised": metrics},
        "charts": charts,
        "warnings": warnings_,
        "notes": notes,
        "model": Pipeline([("preprocess", pre), ("model", model)]),
        "bundle_extra": {"input_columns": list(X.columns), "label_counts": to_jsonable(pd.Series(out_labels).value_counts().to_dict())},
        "data_summary": {"rows_used": int(len(work)), "numeric_features": num_cols, "categorical_features": cat_cols},
    }


# ---------------------------------------------------------------- persistence
def environment_info() -> dict[str, str]:
    return {"python": platform.python_version(), "sklearn": sklearn.__version__, "pandas": pd.__version__, "numpy": np.__version__}


def save_bundle(artifact_id: str, model: Any, extra: dict[str, Any]) -> tuple[str, str]:
    """Persist a fitted model through the ArtifactStore; returns (key, sha256 checksum)."""
    from ..storage.artifacts import artifact_key, get_artifact_store

    store = get_artifact_store()
    key = artifact_key("models", artifact_id, "joblib")
    buf = io.BytesIO()
    joblib.dump({"model": model, **extra, "env": environment_info()}, buf)
    buf.seek(0)
    ref = store.put(buf, key, "application/x-joblib")
    return ref.key, ref.checksum


def load_trusted_bundle(ref: str, checksum: str) -> dict[str, Any]:
    """Only load bundles this server produced, verified by checksum (SRS §16.3 security)."""
    from ..storage.artifacts import get_artifact_store

    store = get_artifact_store()
    if not store.exists(ref) or store.checksum(ref) != checksum:
        raise AppError("ARTIFACT_INTEGRITY", "Model artifact missing or checksum mismatch; refusing to load", recoverable=False)
    with store.get(ref) as f:
        return joblib.load(f)
