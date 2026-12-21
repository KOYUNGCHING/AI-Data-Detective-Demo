"""Built-in model catalog with parameter schemas (SRS §16.2, §16.4)."""
from __future__ import annotations

import importlib.util
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..core.errors import AppError, not_found

TASK_TYPES = ["classification", "regression", "clustering", "anomaly_detection"]


@dataclass
class ModelSpec:
    id: str
    name: str
    task_type: str
    factory: Callable[..., Any]
    params: list[dict[str, Any]] = field(default_factory=list)
    requires: str | None = None
    description: str = ""
    supports_proba: bool = False

    @property
    def available(self) -> bool:
        return self.requires is None or importlib.util.find_spec(self.requires) is not None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "task_type": self.task_type, "source": "built-in",
            "available": self.available, "requires": self.requires, "description": self.description,
            "parameters": self.params, "supports_proba": self.supports_proba,
        }


def P(name: str, type_: str, default: Any, *, min: float | None = None, max: float | None = None,
      choices: list[Any] | None = None, nullable: bool = False, help: str = "", log: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {"name": name, "type": type_, "default": default, "help": help}
    if min is not None:
        d["min"] = min
    if max is not None:
        d["max"] = max
    if choices is not None:
        d["choices"] = choices
    if nullable:
        d["nullable"] = True
    if log:
        d["log_scale"] = True
    return d


def _sk(path: str) -> Callable[..., Any]:
    mod, cls = path.rsplit(".", 1)

    def make(**kw: Any) -> Any:
        return getattr(importlib.import_module(mod), cls)(**kw)

    return make


def _xgb(task: str) -> Callable[..., Any]:
    def make(**kw: Any) -> Any:
        import xgboost as xgb

        return (xgb.XGBClassifier if task == "classification" else xgb.XGBRegressor)(**kw)

    return make


SEED = P("random_state", "int", 42, min=0, max=2**31 - 1, help="Random seed")
N_EST = P("n_estimators", "int", 200, min=10, max=2000, help="Number of trees")
MAX_DEPTH = P("max_depth", "int", None, min=1, max=100, nullable=True, help="Max tree depth (empty = unlimited)")

REGISTRY: dict[str, ModelSpec] = {}


def _add(spec: ModelSpec) -> None:
    REGISTRY[spec.id] = spec


# ---- classification
_add(ModelSpec("logistic_regression", "Logistic Regression", "classification", _sk("sklearn.linear_model.LogisticRegression"),
               [P("C", "float", 1.0, min=1e-4, max=1e4, log=True, help="Inverse regularisation strength"),
                P("max_iter", "int", 1000, min=100, max=10000), P("class_weight", "choice", None, choices=[None, "balanced"], nullable=True)],
               description="Linear baseline; well-calibrated probabilities.", supports_proba=True))
_add(ModelSpec("decision_tree_clf", "Decision Tree", "classification", _sk("sklearn.tree.DecisionTreeClassifier"),
               [MAX_DEPTH, P("min_samples_leaf", "int", 1, min=1, max=1000), P("class_weight", "choice", None, choices=[None, "balanced"], nullable=True), SEED],
               supports_proba=True))
_add(ModelSpec("random_forest_clf", "Random Forest", "classification", _sk("sklearn.ensemble.RandomForestClassifier"),
               [N_EST, MAX_DEPTH, P("min_samples_leaf", "int", 1, min=1, max=1000), P("max_features", "choice", "sqrt", choices=["sqrt", "log2", None], nullable=True),
                P("class_weight", "choice", None, choices=[None, "balanced", "balanced_subsample"], nullable=True), P("n_jobs", "int", -1, min=-1, max=64), SEED],
               supports_proba=True))
_add(ModelSpec("svm_clf", "SVM (RBF)", "classification", _sk("sklearn.svm.SVC"),
               [P("C", "float", 1.0, min=1e-4, max=1e4, log=True), P("kernel", "choice", "rbf", choices=["rbf", "linear", "poly"]),
                P("probability", "bool", True, help="Enable probability estimates (slower)"), SEED],
               description="Scales poorly beyond ~20k rows.", supports_proba=True))
_add(ModelSpec("knn_clf", "K-Nearest Neighbors", "classification", _sk("sklearn.neighbors.KNeighborsClassifier"),
               [P("n_neighbors", "int", 5, min=1, max=200), P("weights", "choice", "uniform", choices=["uniform", "distance"])], supports_proba=True))
_add(ModelSpec("gradient_boosting_clf", "Gradient Boosting (HistGB)", "classification", _sk("sklearn.ensemble.HistGradientBoostingClassifier"),
               [P("learning_rate", "float", 0.1, min=0.001, max=1.0, log=True), P("max_iter", "int", 200, min=10, max=5000),
                P("max_depth", "int", None, min=1, max=50, nullable=True), P("l2_regularization", "float", 0.0, min=0.0, max=100.0), SEED],
               supports_proba=True))
_add(ModelSpec("xgboost_clf", "XGBoost", "classification", _xgb("classification"),
               [N_EST, P("learning_rate", "float", 0.1, min=0.001, max=1.0, log=True), P("max_depth", "int", 6, min=1, max=20),
                P("subsample", "float", 1.0, min=0.1, max=1.0), SEED], requires="xgboost", supports_proba=True))

# ---- regression
_add(ModelSpec("linear_regression", "Linear Regression", "regression", _sk("sklearn.linear_model.LinearRegression"), []))
_add(ModelSpec("ridge", "Ridge", "regression", _sk("sklearn.linear_model.Ridge"), [P("alpha", "float", 1.0, min=1e-6, max=1e4, log=True)]))
_add(ModelSpec("lasso", "Lasso", "regression", _sk("sklearn.linear_model.Lasso"), [P("alpha", "float", 1.0, min=1e-6, max=1e4, log=True), P("max_iter", "int", 5000, min=100, max=100000)]))
_add(ModelSpec("random_forest_reg", "Random Forest", "regression", _sk("sklearn.ensemble.RandomForestRegressor"),
               [N_EST, MAX_DEPTH, P("min_samples_leaf", "int", 1, min=1, max=1000), P("n_jobs", "int", -1, min=-1, max=64), SEED]))
_add(ModelSpec("gradient_boosting_reg", "Gradient Boosting (HistGB)", "regression", _sk("sklearn.ensemble.HistGradientBoostingRegressor"),
               [P("learning_rate", "float", 0.1, min=0.001, max=1.0, log=True), P("max_iter", "int", 200, min=10, max=5000),
                P("max_depth", "int", None, min=1, max=50, nullable=True), SEED]))
_add(ModelSpec("xgboost_reg", "XGBoost", "regression", _xgb("regression"),
               [N_EST, P("learning_rate", "float", 0.1, min=0.001, max=1.0, log=True), P("max_depth", "int", 6, min=1, max=20), SEED], requires="xgboost"))

# ---- clustering
_add(ModelSpec("kmeans", "K-Means", "clustering", _sk("sklearn.cluster.KMeans"),
               [P("n_clusters", "int", 4, min=2, max=50), P("n_init", "int", 10, min=1, max=50), SEED]))
_add(ModelSpec("dbscan", "DBSCAN", "clustering", _sk("sklearn.cluster.DBSCAN"),
               [P("eps", "float", 0.5, min=0.01, max=100.0, help="Neighbourhood radius (on scaled features)"), P("min_samples", "int", 5, min=1, max=500)]))
_add(ModelSpec("agglomerative", "Agglomerative", "clustering", _sk("sklearn.cluster.AgglomerativeClustering"),
               [P("n_clusters", "int", 4, min=2, max=50), P("linkage", "choice", "ward", choices=["ward", "complete", "average", "single"])],
               description="O(n²) memory: sampled to 10k rows."))
_add(ModelSpec("gaussian_mixture", "Gaussian Mixture", "clustering", _sk("sklearn.mixture.GaussianMixture"),
               [P("n_components", "int", 4, min=2, max=50), P("covariance_type", "choice", "full", choices=["full", "tied", "diag", "spherical"]), SEED]))

# ---- anomaly detection
_add(ModelSpec("isolation_forest", "Isolation Forest", "anomaly_detection", _sk("sklearn.ensemble.IsolationForest"),
               [N_EST, P("contamination", "float", 0.05, min=0.001, max=0.5, help="Expected anomaly share"), SEED]))
_add(ModelSpec("lof", "Local Outlier Factor", "anomaly_detection", _sk("sklearn.neighbors.LocalOutlierFactor"),
               [P("n_neighbors", "int", 20, min=2, max=500), P("contamination", "float", 0.05, min=0.001, max=0.5)]))
_add(ModelSpec("one_class_svm", "One-Class SVM", "anomaly_detection", _sk("sklearn.svm.OneClassSVM"),
               [P("nu", "float", 0.05, min=0.001, max=0.5), P("kernel", "choice", "rbf", choices=["rbf", "linear", "poly"])]))


def catalog(task_type: str | None = None) -> list[dict[str, Any]]:
    return [m.public() for m in REGISTRY.values() if task_type is None or m.task_type == task_type]


def get_model(model_id: str) -> ModelSpec:
    m = REGISTRY.get(model_id)
    if m is None:
        raise not_found("Model", model_id)
    return m


def validate_params(spec: ModelSpec, params: dict[str, Any]) -> dict[str, Any]:
    """Merge defaults with user params, validating type/range/choices."""
    known = {p["name"]: p for p in spec.params}
    unknown = set(params) - set(known)
    if unknown:
        raise AppError("UNKNOWN_PARAMETER", f"Unknown parameter(s) for {spec.name}: {', '.join(sorted(unknown))}")
    out: dict[str, Any] = {}
    for name, p in known.items():
        v = params.get(name, p["default"])
        if v is None or v == "":
            if p.get("nullable") or p["default"] is None:
                out[name] = None
                continue
            v = p["default"]
        t = p["type"]
        try:
            if t == "int":
                v = int(v)
            elif t == "float":
                v = float(v)
            elif t == "bool":
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes")
        except (TypeError, ValueError) as e:
            raise AppError("INVALID_PARAMETER", f"'{name}' must be {t}") from e
        if t in ("int", "float"):
            if "min" in p and v < p["min"]:
                raise AppError("INVALID_PARAMETER", f"'{name}' must be ≥ {p['min']}")
            if "max" in p and v > p["max"]:
                raise AppError("INVALID_PARAMETER", f"'{name}' must be ≤ {p['max']}")
        if t == "choice" and v not in p["choices"]:
            raise AppError("INVALID_PARAMETER", f"'{name}' must be one of {p['choices']}")
        out[name] = v
    return out
