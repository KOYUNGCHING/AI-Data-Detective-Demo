"""M09/M10 — Model catalog, experiments, background training, evaluation, comparison."""
from __future__ import annotations

from typing import Any, Literal

import numpy as np
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..core.errors import AppError
from ..core.responses import new_id, ok
from ..data_engine.utils import to_jsonable
from ..ml import evaluation as ev
from ..ml import training
from ..ml.model_registry import TASK_TYPES, catalog, get_model, validate_params
from ..storage import datasets as svc
from ..storage import files, scope
from ..storage.charts import get_charts, save_charts
from ..storage.db import Experiment, session_scope, utcnow
from ..workers import jobs

router = APIRouter(tags=["ml"])

SUPERVISED = {"classification", "regression"}


@router.get("/models/catalog")
def models_catalog(request: Request, task_type: str | None = None) -> dict[str, Any]:
    return ok(request, {"task_types": TASK_TYPES, "models": catalog(task_type)})


@router.get("/models/{model_id}/parameters")
def model_params(request: Request, model_id: str) -> dict[str, Any]:
    m = get_model(model_id)
    return ok(request, {"model_id": m.id, "parameters": m.params})


class SplitSpec(BaseModel):
    strategy: Literal["holdout", "kfold", "stratified_kfold", "group_kfold", "timeseries"] = "holdout"
    test_size: float = Field(0.2, ge=0.0, le=0.5, description="Final test share, reserved and untouched while iterating")
    validation_size: float = Field(0.2, gt=0.0, lt=0.9)
    n_splits: int = Field(5, ge=2, le=20)
    group_column: str | None = None
    time_column: str | None = None


class PreflightBody(BaseModel):
    dataset_id: str
    version_id: str | None = None
    task_type: str
    target: str | None = None
    features: list[str] = Field(default_factory=list)
    case_id: str | None = None


@router.post("/experiments/preflight")
def experiment_preflight(request: Request, body: PreflightBody) -> dict[str, Any]:
    """Warnings before training (spec §95 R-10): target codes, leakage suspects, data quality, open case risks."""
    from ..ml.preflight import preflight

    return ok(request, preflight(body.dataset_id, body.version_id, body.task_type, body.target, body.features, body.case_id))


class ExperimentCreate(BaseModel):
    name: str | None = None
    dataset_id: str
    version_id: str | None = None
    task_type: Literal["classification", "regression", "clustering", "anomaly_detection"]
    target: str | None = None
    features: list[str] | None = None
    feature_set_id: str | None = Field(None, description="Feature Registry set to add on top of `features` (fit inside each training fold)")
    model_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    split: SplitSpec = Field(default_factory=SplitSpec)
    primary_metric: str | None = None
    seed: int = 42
    acknowledge_leakage: bool = False


def exp_dict(e: Experiment, with_charts: bool = False) -> dict[str, Any]:
    d = {
        "id": e.id, "name": e.name, "dataset_id": e.dataset_id, "dataset_version_id": e.dataset_version_id,
        "task_type": e.task_type, "model_id": e.model_id, "config": e.config, "status": e.status, "metrics": e.metrics,
        "warnings": e.warnings, "chart_ids": e.chart_ids, "repro": e.repro, "job_id": e.job_id,
        "has_artifact": bool(e.artifact_ref), "artifact_checksum": e.artifact_checksum, "created_at": e.created_at.isoformat(),
    }
    if with_charts:
        d["charts"] = get_charts(list(e.chart_ids or []))
    return d


def _load_exp(exp_id: str) -> Experiment:
    with session_scope() as s:
        return scope.get_scoped(s, Experiment, exp_id)


@router.post("/experiments")
def create_experiment(request: Request, body: ExperimentCreate) -> dict[str, Any]:
    return ok(request, create_experiment_core(body))


def create_experiment_core(body: ExperimentCreate) -> dict[str, Any]:
    spec = get_model(body.model_id)
    if spec.task_type != body.task_type:
        raise AppError("MODEL_TASK_MISMATCH", f"{spec.name} is a {spec.task_type} model, not {body.task_type}")
    if not spec.available:
        raise AppError("MODEL_UNAVAILABLE", f"{spec.name} requires the '{spec.requires}' package, which is not installed")
    params = validate_params(spec, body.params)
    v = svc.get_version(body.dataset_id, body.version_id)
    cols = [c["name"] for c in v.schema_]
    if body.task_type in SUPERVISED:
        if not body.target or body.target not in cols:
            raise AppError("INVALID_TARGET", "A valid target column is required for supervised tasks")
    elif body.target:
        raise AppError("INVALID_TARGET", "Unsupervised tasks do not use a target (labels would leak into training)")
    features = body.features or [c for c in cols if c != body.target and (v.semantic_overrides or {}).get(c) != "identifier"]
    bad = [f for f in features if f not in cols]
    if bad:
        raise AppError("COLUMN_NOT_FOUND", f"Feature columns not found: {', '.join(bad)}")
    if body.target in features:
        raise AppError("TARGET_IN_FEATURES", "The target cannot also be a feature")
    if not features:
        raise AppError("NO_FEATURES", "Select at least one feature")
    fs_cfg = None
    if body.feature_set_id:
        from ..feature_engineering import registry as fs_reg
        from ..feature_engineering import validation as fs_val

        fs = fs_reg.get_feature_set(body.feature_set_id)
        if fs.dataset_id != body.dataset_id:
            raise AppError("FEATURE_SET_INCOMPATIBLE", "This feature set belongs to another dataset")
        fs_specs = fs_reg.compatible_specs(fs, cols)
        if body.target:
            _, df_chk = svc.load_df(body.dataset_id, v.id)
            errs = [w for w in fs_val.definition_checks(fs_specs, df_chk, body.target, v.semantic_overrides or {}) if w["severity"] == "error"]
            if errs and not body.acknowledge_leakage:
                raise AppError("LEAKAGE_DETECTED", "The feature set uses the target in a way that leaks it; fix the feature set first.",
                               details={"warnings": errs})
        clash = [c for c in fs.output_columns if c in features]
        if clash:
            features = [f for f in features if f not in clash]
        fs_cfg = {"id": fs.id, "name": fs.name, "version": fs.version, "specs": fs_specs, "source_columns": fs.source_columns,
                  "output_columns": fs.output_columns}
    split = body.split.model_dump()
    if body.task_type not in SUPERVISED:
        split = {"strategy": "none (unsupervised: fit on all rows)"}
    for k in ("group_column", "time_column"):
        if split.get(k) and split[k] not in cols:
            raise AppError("COLUMN_NOT_FOUND", f"{k} '{split[k]}' not found")
    config = {
        "task_type": body.task_type, "target": body.target, "features": features, "params": params, "split": split,
        "primary_metric": body.primary_metric or ev.PRIMARY_DEFAULTS[body.task_type], "seed": body.seed,
        "acknowledge_leakage": body.acknowledge_leakage, "feature_set": fs_cfg,
    }
    exp_id = new_id("exp")
    with session_scope() as s:
        n = len(s.scalars(select(Experiment.id).where(Experiment.dataset_id.in_(scope.dataset_ids()))).all())
        e = Experiment(id=exp_id, name=body.name or f"{spec.name} #{n + 1}", dataset_id=body.dataset_id, dataset_version_id=v.id,
                       feature_set_id=body.feature_set_id, task_type=body.task_type, model_id=body.model_id, config=config, status="created")
        s.add(e)
    return exp_dict(_load_exp(exp_id))


def _run_experiment(exp_id: str):  # type: ignore[no-untyped-def]
    def task(ctx: jobs.JobContext) -> None:
        with session_scope() as s:
            ee0 = s.get(Experiment, exp_id)
            if ee0:
                ee0.status = "running"
        e = _load_exp(exp_id)
        spec = get_model(e.model_id)
        cfg = dict(e.config)
        _, v = svc.get_version_by_id(e.dataset_version_id)
        ctx.progress(0.02, f"loading dataset version {v.id}")
        df = files.read_version(v.id)
        trainer = training.train_supervised if e.task_type in SUPERVISED else training.train_unsupervised
        if cfg.get("feature_set") and e.task_type not in SUPERVISED:
            # Unsupervised models fit on all rows anyway, so the feature set is applied once up-front.
            from ..feature_engineering import transforms as fs_t

            fs = cfg["feature_set"]
            df = fs_t.transform_feature_set(df, fs["specs"], fs_t.fit_feature_set(df, fs["specs"]))
            cfg["features"] = list(dict.fromkeys([*cfg["features"], *fs["output_columns"]]))
        out = trainer(df, cfg, spec, cfg["params"], v.semantic_overrides or {}, ctx.progress)
        ctx.check_cancelled()
        charts = save_charts("experiment", exp_id, v.id, out["charts"])
        ref, checksum = training.save_bundle(exp_id, out["model"], {**out["bundle_extra"], "config": cfg, "dataset_version_id": v.id})
        with session_scope() as s:
            ee = s.get(Experiment, exp_id)
            assert ee is not None
            ee.metrics = to_jsonable({**out["metrics"], "notes": out["notes"], "data_summary": out["data_summary"]})
            ee.warnings = to_jsonable(out["warnings"])
            ee.chart_ids = [c["id"] for c in charts]
            ee.artifact_ref, ee.artifact_checksum = ref, checksum
            ee.repro = {"seed": cfg["seed"], "split": cfg["split"], "params": cfg["params"], "features": cfg["features"],
                        "feature_set": {k: cfg["feature_set"][k] for k in ("id", "name", "version")} if cfg.get("feature_set") else None,
                        "dataset_version_id": v.id, "dataset_fingerprint": v.fingerprint, "environment": training.environment_info(),
                        "trained_at": utcnow().isoformat(), "test_evaluated_at": None}

    def on_done(status: str) -> None:
        with session_scope() as s:
            ee = s.get(Experiment, exp_id)
            if ee:
                ee.status = status

    return task, on_done


@router.post("/experiments/{exp_id}/run")
def run_experiment(request: Request, exp_id: str) -> dict[str, Any]:
    return ok(request, run_experiment_core(exp_id))


def run_experiment_core(exp_id: str) -> dict[str, Any]:
    e = _load_exp(exp_id)
    if e.status in ("queued", "running"):
        raise AppError("ALREADY_RUNNING", "Experiment is already running", status_code=409)
    if e.status == "completed":
        raise AppError("ALREADY_COMPLETED", "Experiment already completed; clone it to run a variant", status_code=409)
    def mark(job_id: str) -> None:
        with session_scope() as s:
            ee = s.get(Experiment, exp_id)
            assert ee is not None
            ee.status, ee.job_id = "queued", job_id

    job_id = jobs.submit("train_model", exp_id, before_dispatch=mark)
    return {"experiment_id": exp_id, "job_id": job_id, "status": "queued"}


@jobs.register("train_model", "ml")
def _train_job(exp_id: str, payload: dict[str, Any]) -> tuple[Any, Any]:
    return _run_experiment(exp_id)


class CloneBody(BaseModel):
    name: str | None = None
    model_id: str | None = None
    params: dict[str, Any] | None = None
    drop_features: list[str] | None = None  # e.g. a leakage suspect; everything else stays identical (comparable)


@router.post("/experiments/{exp_id}/clone")
def clone_experiment(request: Request, exp_id: str, body: CloneBody) -> dict[str, Any]:
    return ok(request, clone_experiment_core(exp_id, body))


def clone_experiment_core(exp_id: str, body: CloneBody) -> dict[str, Any]:
    """Copy an experiment, keeping dataset version / target / features / split / metric / seed (SRS §25.1 step 6)."""
    e = _load_exp(exp_id)
    cfg = dict(e.config)
    model_id = body.model_id or e.model_id
    spec = get_model(model_id)
    if spec.task_type != e.task_type:
        raise AppError("MODEL_TASK_MISMATCH", f"{spec.name} is a {spec.task_type} model")
    split = cfg["split"] if e.task_type in SUPERVISED else SplitSpec().model_dump()
    create = ExperimentCreate(
        name=body.name, dataset_id=e.dataset_id, version_id=e.dataset_version_id, task_type=e.task_type,  # type: ignore[arg-type]
        target=cfg.get("target"), features=[f for f in cfg["features"] if f not in set(body.drop_features or [])] or cfg["features"],
        feature_set_id=e.feature_set_id, model_id=model_id,
        params=body.params if body.params is not None else (cfg["params"] if model_id == e.model_id else {}),
        split=SplitSpec(**split), primary_metric=cfg["primary_metric"], seed=cfg["seed"],
        acknowledge_leakage=cfg.get("acknowledge_leakage", False),
    )
    return create_experiment_core(create)


@router.get("/experiments")
def list_experiments(request: Request, dataset_id: str | None = None) -> dict[str, Any]:
    with session_scope() as s:
        q = select(Experiment).where(Experiment.dataset_id.in_(scope.dataset_ids())).order_by(Experiment.created_at.desc())
        if dataset_id:
            q = q.where(Experiment.dataset_id == dataset_id)
        return ok(request, [exp_dict(e) for e in s.scalars(q).all()])


@router.get("/experiments/{exp_id}")
def get_experiment(request: Request, exp_id: str) -> dict[str, Any]:
    e = _load_exp(exp_id)
    d = exp_dict(e, with_charts=True)
    d["job"] = jobs.get_job(e.job_id) if e.job_id else None
    return ok(request, d)


@router.get("/experiments/{exp_id}/metrics")
def get_metrics(request: Request, exp_id: str) -> dict[str, Any]:
    e = _load_exp(exp_id)
    return ok(request, {"experiment_id": exp_id, "status": e.status, "metrics": e.metrics, "warnings": e.warnings})


@router.get("/experiments/{exp_id}/charts")
def get_exp_charts(request: Request, exp_id: str) -> dict[str, Any]:
    return ok(request, get_charts(list(_load_exp(exp_id).chart_ids or [])))


class FinalTestBody(BaseModel):
    approve: bool = False


@router.post("/experiments/{exp_id}/final-test")
def final_test(request: Request, exp_id: str, body: FinalTestBody) -> dict[str, Any]:
    """Evaluate the reserved test set exactly once (human approval required)."""
    e = _load_exp(exp_id)
    if e.task_type not in SUPERVISED:
        raise AppError("NOT_APPLICABLE", "Final test evaluation applies to supervised experiments only")
    if e.status != "completed" or not e.artifact_ref or not e.artifact_checksum:
        raise AppError("NOT_READY", "Experiment must be completed first", status_code=409)
    if (e.repro or {}).get("test_evaluated_at"):
        raise AppError("TEST_ALREADY_USED", "The final test set was already evaluated for this experiment; re-using it for tuning would bias results.", status_code=409)
    if not body.approve:
        raise AppError("APPROVAL_REQUIRED", "Evaluating the final test set is a one-time action. Re-submit with approve=true.", status_code=409)
    bundle = training.load_trusted_bundle(e.artifact_ref, e.artifact_checksum)
    test_idx = np.asarray(bundle.get("test_index", []), dtype=int)
    if not len(test_idx):
        raise AppError("NO_TEST_SET", "No test set was reserved (test_size=0)")
    cfg = e.config
    df = files.read_version(e.dataset_version_id)
    df = df.loc[df[cfg["target"]].notna()].reset_index(drop=True)
    if bundle.get("raw_input"):  # feature-set pipeline: the model's first step builds the features itself
        X = df[bundle["input_columns"]]
    else:
        X, _ = training.expand_datetimes(df[cfg["features"]])
        X = X[bundle["input_columns"]]
        for c in X.columns:
            if not training.is_numeric(X[c]):
                X[c] = X[c].astype("object").where(X[c].notna(), np.nan)
    Xt = X.iloc[test_idx]
    model = bundle["model"]
    if e.task_type == "classification":
        yt = df[cfg["target"]].astype("string").astype(object).iloc[test_idx].to_numpy()
        pred = model.predict(Xt)
        proba = training._proba(model, Xt)
        m = ev.classification_metrics(yt, pred, proba, bundle["classes"])
    else:
        yt = df[cfg["target"]].astype(float).iloc[test_idx].to_numpy()
        m = ev.regression_metrics(yt, model.predict(Xt), Xt.shape[1])
    with session_scope() as s:
        ee = s.get(Experiment, exp_id)
        assert ee is not None
        ee.metrics = {**(ee.metrics or {}), "test": m, "test_rows": int(len(test_idx))}
        ee.repro = {**(ee.repro or {}), "test_evaluated_at": utcnow().isoformat()}
    return ok(request, {"experiment_id": exp_id, "test_metrics": m, "test_rows": int(len(test_idx))})


class CompareBody(BaseModel):
    experiment_ids: list[str] = Field(..., min_length=2, max_length=10)


@router.post("/experiments/compare")
def compare(request: Request, body: CompareBody) -> dict[str, Any]:
    return ok(request, compare_core(body))


def compare_core(body: CompareBody) -> dict[str, Any]:
    exps = [_load_exp(i) for i in body.experiment_ids]
    ref = exps[0]
    differences: list[str] = []
    checks = {
        "dataset_version_id": lambda e: e.dataset_version_id,
        "task_type": lambda e: e.task_type,
        "target": lambda e: e.config.get("target"),
        "split": lambda e: e.config.get("split"),
        "primary_metric": lambda e: e.config.get("primary_metric"),
        "seed": lambda e: e.config.get("seed"),
        "features": lambda e: sorted(e.config.get("features", [])),
        "feature_set": lambda e: (e.config.get("feature_set") or {}).get("id"),
    }
    for name, fn in checks.items():
        if any(fn(e) != fn(ref) for e in exps[1:]):
            differences.append(name)
    hard = {"dataset_version_id", "task_type", "target", "split", "primary_metric"}
    comparable = not (hard & set(differences))
    pm = ref.config.get("primary_metric")
    rows = []
    for e in exps:
        val = (e.metrics or {}).get("validation") or (e.metrics or {}).get("unsupervised") or {}
        rows.append({"id": e.id, "name": e.name, "model_id": e.model_id, "status": e.status, "params": e.config.get("params"),
                     "metrics": {k: v for k, v in val.items() if isinstance(v, (int, float)) or v is None},
                     "primary_metric_value": val.get(pm), "warnings": len(e.warnings or []),
                     "feature_set": (lambda f: f"{f['name']} v{f['version']}" if f else None)(e.config.get("feature_set"))})
    done = [r for r in rows if r["primary_metric_value"] is not None]
    best = None
    for r in done:
        if best is None or ev.is_better(pm, r["primary_metric_value"], best["primary_metric_value"]):
            best = r
    metric_keys = sorted({k for r in rows for k in r["metrics"]})
    chart_spec = {"data": [{"type": "bar", "name": r["name"], "x": metric_keys, "y": [r["metrics"].get(k) for k in metric_keys]} for r in rows],
                  "layout": {"title": {"text": "Validation metrics by experiment"}, "barmode": "group"}}
    comp_id = new_id("cmp")
    chart = save_charts("comparison", comp_id, ref.dataset_version_id, [{"title": "Validation metrics by experiment", "spec": chart_spec, "kind": "comparison"}])[0]
    return {
        "id": comp_id, "comparable": comparable, "differences": differences, "primary_metric": pm,
        "lower_is_better": pm in ev.LOWER_IS_BETTER, "best_experiment_id": best["id"] if best and comparable else None,
        "rows": rows, "chart": chart,
        "note": None if comparable else "Experiments differ in " + ", ".join(sorted(hard & set(differences))) + "; metrics are not directly comparable.",
    }


@router.get("/jobs/{job_id}")
def get_job(request: Request, job_id: str) -> dict[str, Any]:
    return ok(request, jobs.get_job(job_id))


@router.post("/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str) -> dict[str, Any]:
    return ok(request, jobs.cancel(job_id))
