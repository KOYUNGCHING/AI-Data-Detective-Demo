"""Metrics & evaluation charts (M10 / SRS §17)."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from sklearn import metrics as skm

from ..core.palette import SEQUENTIAL
from ..data_engine import visualization as viz
from ..data_engine.utils import safe_float, to_jsonable

PRIMARY_DEFAULTS = {"classification": "f1_macro", "regression": "rmse", "clustering": "silhouette", "anomaly_detection": "anomaly_rate"}
LOWER_IS_BETTER = {"rmse", "mae", "mse", "log_loss", "davies_bouldin"}


# ---------------------------------------------------------------- classification
def classification_metrics(y_true: np.ndarray, y_pred: np.ndarray, proba: np.ndarray | None, classes: list[Any]) -> dict[str, Any]:
    m: dict[str, Any] = {
        "accuracy": skm.accuracy_score(y_true, y_pred),
        "balanced_accuracy": skm.balanced_accuracy_score(y_true, y_pred),
    }
    for avg in ("macro", "micro", "weighted"):
        m[f"precision_{avg}"] = skm.precision_score(y_true, y_pred, average=avg, zero_division=0)
        m[f"recall_{avg}"] = skm.recall_score(y_true, y_pred, average=avg, zero_division=0)
        m[f"f1_{avg}"] = skm.f1_score(y_true, y_pred, average=avg, zero_division=0)
    if proba is not None and len(classes) >= 2 and len(np.unique(y_true)) >= 2:
        try:
            if len(classes) == 2:
                m["roc_auc"] = skm.roc_auc_score(y_true == classes[1], proba[:, 1])
                m["pr_auc"] = skm.average_precision_score(y_true == classes[1], proba[:, 1])
            else:
                m["roc_auc"] = skm.roc_auc_score(y_true, proba, multi_class="ovr", labels=classes)
            m["log_loss"] = skm.log_loss(y_true, proba, labels=classes)
        except ValueError:
            pass
    return {k: safe_float(v) for k, v in m.items()}


def classification_baseline(y_train: np.ndarray, y_val: np.ndarray) -> dict[str, Any]:
    majority = pd.Series(y_train).mode().iloc[0]
    pred = np.full(len(y_val), majority, dtype=object)
    yv = np.asarray(y_val, dtype=object)
    return {
        "strategy": f"always predict majority class '{majority}'",
        "accuracy": safe_float(skm.accuracy_score(yv, pred)),
        "f1_macro": safe_float(skm.f1_score(yv, pred, average="macro", zero_division=0)),
    }


def classification_charts(y_true: np.ndarray, y_pred: np.ndarray, proba: np.ndarray | None, classes: list[Any]) -> list[dict[str, Any]]:
    charts: list[dict[str, Any]] = []
    labels = [str(c) for c in classes]
    cm = skm.confusion_matrix(y_true, y_pred, labels=classes)
    charts.append({"kind": "confusion_matrix", "title": "Confusion matrix (validation)", "spec": {
        "data": [{"type": "heatmap", "z": cm.tolist(), "x": labels, "y": labels, "colorscale": SEQUENTIAL,
                  "text": cm.tolist(), "texttemplate": "%{text}", "showscale": False}],
        "layout": {"title": {"text": "Confusion matrix (validation)"}, "xaxis": {"title": {"text": "Predicted"}},
                   "yaxis": {"title": {"text": "Actual"}, "autorange": "reversed"}},
    }})
    dist = pd.Series(y_true).astype(str).value_counts().reindex(labels).fillna(0)
    charts.append({"kind": "class_distribution", "title": "Class distribution (validation)",
                   "spec": viz.bar_counts(labels, dist.tolist(), "Class distribution (validation)", "Class")})
    if proba is not None and len(classes) == 2 and len(np.unique(y_true)) == 2:
        pos = y_true == classes[1]
        fpr, tpr, _ = skm.roc_curve(pos, proba[:, 1])
        auc = skm.auc(fpr, tpr)
        idx = np.linspace(0, len(fpr) - 1, min(len(fpr), 300)).astype(int)
        charts.append({"kind": "roc", "title": f"ROC curve (AUC={auc:.3f})", "spec": {
            "data": [{"type": "scatter", "mode": "lines", "x": to_jsonable(fpr[idx]), "y": to_jsonable(tpr[idx]), "name": "ROC"},
                     {"type": "scatter", "mode": "lines", "x": [0, 1], "y": [0, 1], "line": {"dash": "dash"}, "name": "Chance"}],
            "layout": {"title": {"text": f"ROC curve (AUC={auc:.3f})"}, "xaxis": {"title": {"text": "False positive rate"}}, "yaxis": {"title": {"text": "True positive rate"}}},
        }})
        prec, rec, thr = skm.precision_recall_curve(pos, proba[:, 1])
        idx = np.linspace(0, len(rec) - 1, min(len(rec), 300)).astype(int)
        charts.append({"kind": "pr_curve", "title": "Precision-Recall curve", "spec": {
            "data": [{"type": "scatter", "mode": "lines", "x": to_jsonable(rec[idx]), "y": to_jsonable(prec[idx]), "name": "PR"}],
            "layout": {"title": {"text": "Precision-Recall curve"}, "xaxis": {"title": {"text": "Recall"}}, "yaxis": {"title": {"text": "Precision"}}},
        }})
        if len(thr):
            tidx = np.linspace(0, len(thr) - 1, min(len(thr), 200)).astype(int)
            charts.append({"kind": "threshold", "title": "Threshold vs precision / recall", "spec": {
                "data": [{"type": "scatter", "mode": "lines", "x": to_jsonable(thr[tidx]), "y": to_jsonable(prec[tidx]), "name": "Precision"},
                         {"type": "scatter", "mode": "lines", "x": to_jsonable(thr[tidx]), "y": to_jsonable(rec[tidx]), "name": "Recall"}],
                "layout": {"title": {"text": "Threshold vs precision / recall"}, "xaxis": {"title": {"text": f"Threshold for class '{classes[1]}'"}}},
            }})
        charts.append({"kind": "probability_distribution", "title": "Predicted probability by actual class", "spec": {
            "data": [{"type": "histogram", "x": to_jsonable(proba[y_true == c, 1]), "name": f"actual {c}", "opacity": 0.6, "nbinsx": 30} for c in classes],
            "layout": {"title": {"text": "Predicted probability by actual class"}, "barmode": "overlay", "xaxis": {"title": {"text": f"P({classes[1]})"}}},
        }})
    return charts


# ---------------------------------------------------------------- regression
def regression_metrics(y_true: np.ndarray, y_pred: np.ndarray, n_features: int | None = None) -> dict[str, Any]:
    mse = skm.mean_squared_error(y_true, y_pred)
    r2 = skm.r2_score(y_true, y_pred)
    m = {"mae": skm.mean_absolute_error(y_true, y_pred), "mse": mse, "rmse": float(np.sqrt(mse)), "r2": r2}
    n = len(y_true)
    if n_features is not None and n - n_features - 1 > 0:
        m["adjusted_r2"] = 1 - (1 - r2) * (n - 1) / (n - n_features - 1)
    return {k: safe_float(v) for k, v in m.items()}


def regression_baseline(y_train: np.ndarray, y_val: np.ndarray) -> dict[str, Any]:
    pred = np.full(len(y_val), float(np.mean(y_train)))
    return {"strategy": "always predict the training mean", **{k: v for k, v in regression_metrics(y_val, pred).items() if k != "adjusted_r2"}}


def regression_charts(y_true: np.ndarray, y_pred: np.ndarray) -> list[dict[str, Any]]:
    yt, yp = pd.Series(y_true, name="Actual"), pd.Series(y_pred, name="Predicted")
    resid = yt - yp
    lo, hi = float(min(yt.min(), yp.min())), float(max(yt.max(), yp.max()))
    pva = viz.scatter(yt, yp, "Predicted vs actual")
    pva["data"].append({"type": "scatter", "mode": "lines", "x": [lo, hi], "y": [lo, hi], "line": {"dash": "dash"}, "name": "y = x"})
    rs = viz.scatter(yp, resid.rename("Residual"), "Residuals vs predicted")
    return [
        {"kind": "pred_vs_actual", "title": "Predicted vs actual", "spec": pva},
        {"kind": "residual_scatter", "title": "Residuals vs predicted", "spec": rs},
        {"kind": "residual_distribution", "title": "Residual distribution", "spec": viz.histogram(resid.rename("Residual"), "Residual distribution")},
    ]


def importance_chart(importances: list[dict[str, Any]], title: str = "Permutation importance (validation)") -> dict[str, Any]:
    top = importances[:20][::-1]
    return {"kind": "feature_importance", "title": title, "spec": {
        "data": [{"type": "bar", "orientation": "h", "x": [i["importance"] for i in top], "y": [i["feature"] for i in top],
                  "error_x": {"type": "data", "array": [i["std"] for i in top]}}],
        "layout": {"title": {"text": title}, "xaxis": {"title": {"text": "Mean score decrease when shuffled"}}, "margin": {"l": 140}},
    }}


def is_better(metric: str, a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return False
    return a < b if metric in LOWER_IS_BETTER else a > b
