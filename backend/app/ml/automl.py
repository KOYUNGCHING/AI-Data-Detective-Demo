"""Phase 3 — AutoML / hyper-parameter search with a sealed test set (spec §34, ADR 0008).

1. `plan()` builds a reviewable plan (task, target, features, split, metric, candidate models, search spaces,
   budget, sampler, seed, baseline) — nothing runs.
2. `create_study()` stores the approved plan; `run_study()` executes it as a background Job.
3. Each trial fits on the *development* rows only (the same `reserve_test` split the experiments use) and is
   scored by cross-validation inside them. Test rows never reach fit, score or pruning.
4. `promote()` turns the best trial into a normal Experiment; `final_test()` evaluates it once and closes the
   study — further tuning needs a new study.
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.pipeline import Pipeline
from sqlalchemy import select

from ..core.errors import AppError
from ..core.responses import new_id
from ..core.scope import current_user_id, current_workspace_id
from ..data_engine.utils import safe_float, to_jsonable
from ..storage import datasets as svc
from ..storage import files
from ..storage.db import AutoMLStudy, AutoMLTrial, Experiment, session_scope, utcnow
from ..storage.scope import get_scoped
from ..workers import jobs
from . import evaluation as ev
from . import training
from .model_registry import REGISTRY, get_model, validate_params

SAMPLERS = ("random", "tpe", "grid")
BUDGET_PRESETS = {"quick": {"n_trials": 10, "timeout_s": 120}, "standard": {"n_trials": 30, "timeout_s": 600}, "full": {"n_trials": 80, "timeout_s": 1800}}
MAX_TRIALS = 200
SUPERVISED = ("classification", "regression")
FIXED_PARAMS = {"random_state", "seed", "n_jobs", "verbose", "max_iter"}


def optuna_available() -> bool:
    try:
        import optuna  # noqa: F401
    except ImportError:
        return False
    return True


# ---------------------------------------------------------------- plan
def search_space(model_id: str) -> dict[str, Any]:
    """Derive a bounded search space from the model's parameter schema (only safe, bounded parameters)."""
    spec = get_model(model_id)
    space: dict[str, Any] = {}
    for p in spec.params:
        if p["name"] in FIXED_PARAMS:
            continue  # seeds / iteration caps are fixed by the study, never searched
        t, d = p["type"], p.get("default")
        if t == "choice":
            space[p["name"]] = {"type": "categorical", "choices": p["choices"]}
        elif t == "bool":
            space[p["name"]] = {"type": "categorical", "choices": [True, False]}
        elif t in ("int", "float") and "min" in p:
            hi = p.get("max")
            if hi is None:
                if not isinstance(d, (int, float)) or d <= 0:
                    continue
                hi = d * 10
            lo = p["min"]
            log = bool(p.get("log_scale")) or (t == "float" and lo > 0 and hi / max(lo, 1e-12) >= 100)
            if t == "int" and hi - lo > 2000:
                hi = lo + 2000
            if p["name"] == "n_estimators":
                hi = min(hi, 500)  # keeps one trial affordable; widen deliberately if needed
            space[p["name"]] = {"type": t, "low": lo if not (log and lo <= 0) else (1e-4 if t == "float" else 1), "high": hi, "log": log}
    return space


def plan(dataset_id: str, version_id: str | None, task_type: str, target: str, features: list[str] | None, model_ids: list[str] | None,
         metric: str | None, split: dict[str, Any] | None, budget: str | dict[str, Any] = "quick", sampler: str = "tpe", seed: int = 42,
         name: str | None = None) -> dict[str, Any]:
    if task_type not in SUPERVISED:
        raise AppError("NOT_SUPPORTED", "AutoML currently supports classification and regression")
    if sampler not in SAMPLERS:
        raise AppError("INVALID_SAMPLER", f"sampler must be one of {', '.join(SAMPLERS)}")
    if sampler == "tpe" and not optuna_available():
        raise AppError("OPTIONAL_DEPENDENCY_MISSING", "TPE needs the 'optuna' package; install it or use sampler='random'.")
    v = svc.get_version(dataset_id, version_id)
    cols = [c["name"] for c in v.schema_]
    if target not in cols:
        raise AppError("INVALID_TARGET", f"Target '{target}' not found")
    df = files.read_version(v.id)
    excluded: list[dict[str, Any]] = []
    if features is None:  # leak-free default, same rules as the agent's train_model tool
        from ..data_engine.leakage import target_reconstruction, target_separation
        from ..data_engine.profiling import infer_semantic_type

        ov = v.semantic_overrides or {}
        features = [c for c in df.columns if c != target and (ov.get(c) or infer_semantic_type(c, df[c])) not in ("identifier", "text", "constant")]
        hits = target_reconstruction(df, features, target) if task_type == "regression" else target_separation(df, features, target)
        excluded = [{"column": h["column"], "reason": "computed from the target (leakage)"} for h in hits]
        features = [c for c in features if c not in {x["column"] for x in excluded}]
    features = [f for f in features if f in cols and f != target]
    if not features:
        raise AppError("NO_FEATURES", "No usable feature columns")
    warn = training.leakage_and_quality_checks(df.loc[df[target].notna()], features, target, task_type, v.semantic_overrides or {})
    errors = [w for w in warn if w["severity"] == "error"]
    if errors:
        raise AppError("LEAKAGE_DETECTED", "Remove leaking features before searching: " + "; ".join(w["message"] for w in errors), details={"warnings": warn})
    candidates = [m for m in (model_ids or [k for k, s in REGISTRY.items() if s.task_type == task_type and s.available and "dummy" not in k])]
    for m in candidates:
        spec = get_model(m)
        if spec.task_type != task_type or not spec.available:
            raise AppError("MODEL_TASK_MISMATCH", f"{m} is not an available {task_type} model")
    b = dict(BUDGET_PRESETS[budget]) if isinstance(budget, str) else {**BUDGET_PRESETS["quick"], **(budget or {})}
    b["n_trials"] = int(min(MAX_TRIALS, max(1, b["n_trials"])))
    b["timeout_s"] = float(min(7200, max(10, b["timeout_s"])))
    sp = {"strategy": "stratified_kfold" if task_type == "classification" else "kfold", "test_size": 0.2, "validation_size": 0.2, "n_splits": 3, **(split or {})}
    if sp["strategy"] == "holdout":
        sp["strategy"] = "stratified_kfold" if task_type == "classification" else "kfold"  # searches compare by CV, not one split
    if float(sp.get("test_size", 0)) <= 0:
        raise AppError("TEST_SET_REQUIRED", "AutoML needs a sealed final test set (test_size > 0) to give an unbiased final score.")
    metric = metric or ev.PRIMARY_DEFAULTS[task_type]
    return to_jsonable({
        "name": name or f"AutoML {task_type} · {target}", "dataset_id": dataset_id, "dataset_version_id": v.id, "task_type": task_type,
        "target": target, "features": features, "split": sp, "metric": metric, "direction": "minimize" if metric in ev.LOWER_IS_BETTER else "maximize",
        "models": candidates, "search_spaces": {m: search_space(m) for m in candidates}, "budget": b, "sampler": sampler, "seed": seed,
        "pruner": "median (after each fold)" if sampler == "tpe" else None, "warnings": warn, "excluded_features": excluded,
        "test_policy": "The final test rows are reserved before any trial and never used for fitting, scoring or pruning. "
                       "Evaluating them closes the study.",
        "estimated_fits": b["n_trials"] * int(sp.get("n_splits", 3)),
    })


# ---------------------------------------------------------------- study lifecycle
def study_dict(s: AutoMLStudy, with_trials: bool = False) -> dict[str, Any]:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    d = {"id": s.id, "name": s.name, "dataset_id": s.dataset_id, "dataset_version_id": s.dataset_version_id, "plan": s.plan,
         "status": s.status, "job_id": s.job_id, "best_trial_id": s.best_trial_id, "promoted_experiment_id": s.promoted_experiment_id,
         "summary": s.summary or {}, "closed_at": iso(s.closed_at), "created_at": iso(s.created_at), "updated_at": iso(s.updated_at)}
    if with_trials:
        with session_scope() as ss:
            d["trials"] = [trial_dict(t) for t in ss.scalars(select(AutoMLTrial).where(AutoMLTrial.study_id == s.id).order_by(AutoMLTrial.number)).all()]
    return d


def trial_dict(t: AutoMLTrial) -> dict[str, Any]:
    return {"id": t.id, "number": t.number, "model_id": t.model_id, "params": t.params, "status": t.status, "value": t.value,
            "value_std": t.value_std, "fold_values": t.fold_values, "metrics": t.metrics, "duration_s": t.duration_s,
            "failure_reason": t.failure_reason, "experiment_id": t.experiment_id}


def create_study(approved_plan: dict[str, Any]) -> dict[str, Any]:
    p = plan(approved_plan["dataset_id"], approved_plan.get("dataset_version_id"), approved_plan["task_type"], approved_plan["target"],
             approved_plan.get("features"), approved_plan.get("models"), approved_plan.get("metric"), approved_plan.get("split"),
             approved_plan.get("budget", "quick"), approved_plan.get("sampler", "tpe"), int(approved_plan.get("seed", 42)), approved_plan.get("name"))
    if approved_plan.get("search_spaces"):  # reviewed / narrowed spaces from the UI, still validated against the schema
        for m, space in approved_plan["search_spaces"].items():
            if m in p["search_spaces"]:
                allowed = p["search_spaces"][m]
                p["search_spaces"][m] = {k: v for k, v in space.items() if k in allowed}
    sid = new_id("study")
    with session_scope() as s:
        s.add(AutoMLStudy(id=sid, workspace_id=current_workspace_id(), dataset_id=p["dataset_id"], dataset_version_id=p["dataset_version_id"],
                          name=p["name"][:200], plan=p, status="approved", summary={}, created_by=current_user_id()))
    return get_study(sid)


def get_study(sid: str, with_trials: bool = True) -> dict[str, Any]:
    with session_scope() as s:
        return study_dict(get_scoped(s, AutoMLStudy, sid, "AutoMLStudy"), with_trials)


def list_studies(dataset_id: str | None = None) -> list[dict[str, Any]]:
    with session_scope() as s:
        q = select(AutoMLStudy).where(AutoMLStudy.workspace_id == current_workspace_id()).order_by(AutoMLStudy.created_at.desc())
        if dataset_id:
            q = q.where(AutoMLStudy.dataset_id == dataset_id)
        return [study_dict(x) for x in s.scalars(q).all()]


def _prepare(p: dict[str, Any]) -> tuple[pd.DataFrame, pd.Series, pd.DataFrame, np.ndarray, np.ndarray]:
    df = files.read_version(p["dataset_version_id"])
    target, task = p["target"], p["task_type"]
    df = df.loc[df[target].notna()].reset_index(drop=True)
    y_all = df[target].astype("string").astype(object) if task == "classification" else pd.to_numeric(df[target], errors="coerce")
    X_all, _ = training.expand_datetimes(df[p["features"]])
    dev_idx, test_idx = training.reserve_test(df, target, task, p["split"], int(p["seed"]))
    return X_all, y_all, df, dev_idx, test_idx


def evaluate_trial(X_dev: pd.DataFrame, y_dev: pd.Series, df_dev: pd.DataFrame, p: dict[str, Any], model_id: str, params: dict[str, Any],
                   report: Any = None) -> dict[str, Any]:
    """Cross-validate one configuration on development rows only. `report(fold, value)` may raise to prune."""
    spec = get_model(model_id)
    if any(x["name"] == "random_state" for x in spec.params):
        params = {**params, "random_state": int(p["seed"])}
    params = validate_params(spec, params)
    task, metric = p["task_type"], p["metric"]
    pre, _, cat_cols = training.build_preprocessor(X_dev)
    X_dev = X_dev.copy()
    for c in cat_cols:
        X_dev[c] = X_dev[c].astype("object").where(X_dev[c].notna(), np.nan)
    pipe = Pipeline([("preprocess", pre), ("model", spec.factory(**params))])
    classes = sorted(y_dev.unique().tolist(), key=str) if task == "classification" else []
    vals, all_m = [], []
    for i, (tr, va) in enumerate(training.iter_folds(X_dev, y_dev, task, p["split"], int(p["seed"]), df_dev)):
        m = clone(pipe).fit(X_dev.iloc[tr], y_dev.iloc[tr])
        pred = m.predict(X_dev.iloc[va])
        if task == "classification":
            met = ev.classification_metrics(y_dev.iloc[va].to_numpy(), pred, training._proba(m, X_dev.iloc[va]), classes)
        else:
            met = ev.regression_metrics(y_dev.iloc[va].to_numpy(), pred, X_dev.shape[1])
        all_m.append(met)
        val = met.get(metric)
        vals.append(safe_float(val))
        if report is not None and val is not None:
            report(i, float(val))
    clean = [v for v in vals if v is not None]
    if not clean:
        raise AppError("METRIC_UNAVAILABLE", f"Metric '{metric}' could not be computed for this configuration")
    agg = {k: safe_float(np.nanmean([x[k] for x in all_m if isinstance(x.get(k), (int, float))])) for k in all_m[0] if isinstance(all_m[0].get(k), (int, float))}
    return {"value": float(np.mean(clean)), "std": float(np.std(clean)), "folds": vals, "metrics": agg, "params": params, "rows_seen": int(len(X_dev))}


def _suggest(trial: Any, space: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, s in space.items():
        if s["type"] == "categorical":
            out[k] = trial.suggest_categorical(k, s["choices"])
        elif s["type"] == "int":
            out[k] = trial.suggest_int(k, int(s["low"]), int(s["high"]), log=bool(s["log"]) and s["low"] > 0)
        else:
            out[k] = trial.suggest_float(k, float(s["low"]), float(s["high"]), log=bool(s["log"]) and s["low"] > 0)
    return out


def _random_params(rng: np.random.Generator, space: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, s in space.items():
        if s["type"] == "categorical":
            out[k] = s["choices"][int(rng.integers(len(s["choices"])))]
        elif s["log"] and s["low"] > 0:
            v = float(np.exp(rng.uniform(np.log(s["low"]), np.log(s["high"]))))
            out[k] = int(round(v)) if s["type"] == "int" else v
        else:
            v = float(rng.uniform(s["low"], s["high"]))
            out[k] = int(round(v)) if s["type"] == "int" else v
    return out


def _grid(spaces: dict[str, dict[str, Any]], limit: int) -> list[tuple[str, dict[str, Any]]]:
    import itertools

    combos = []
    for m, space in spaces.items():
        axes = []
        for k, s in space.items():
            vals = s["choices"] if s["type"] == "categorical" else (
                sorted({int(round(x)) for x in np.geomspace(max(s["low"], 1e-9), s["high"], 3)}) if s["type"] == "int" and s["log"]
                else sorted({int(round(x)) for x in np.linspace(s["low"], s["high"], 3)}) if s["type"] == "int"
                else list(np.geomspace(s["low"], s["high"], 3)) if s["log"] else list(np.linspace(s["low"], s["high"], 3)))
            axes.append([(k, v) for v in vals])
        for c in itertools.product(*axes) if axes else [()]:
            combos.append((m, dict(c)))
    return combos[:limit]


def run_study(sid: str) -> dict[str, Any]:
    with session_scope() as s:
        st = get_scoped(s, AutoMLStudy, sid, "AutoMLStudy")
        if st.status in ("running",):
            raise AppError("ALREADY_RUNNING", "Study is already running", status_code=409)
        if st.status == "closed":
            raise AppError("STUDY_CLOSED", "The final test set was already used; create a new study with a new test protocol.", status_code=409)

    def mark(job_id: str) -> None:
        with session_scope() as s:
            st = s.get(AutoMLStudy, sid)
            if st:
                st.status, st.job_id, st.updated_at = "running", job_id, utcnow()

    jobs.submit("automl_study", sid, before_dispatch=mark)
    return get_study(sid)


@jobs.register("automl_study", "ml")
def _study_job(sid: str, payload: dict[str, Any]) -> tuple[Any, Any]:
    with session_scope() as s:
        st = s.get(AutoMLStudy, sid)
        if st is None:
            raise AppError("NOT_FOUND", f"AutoMLStudy {sid} not found", status_code=404)
        p = dict(st.plan)

    def task(ctx: jobs.JobContext) -> None:
        X_all, y_all, df, dev_idx, _test_idx = _prepare(p)
        X_dev, y_dev, df_dev = X_all.iloc[dev_idx].reset_index(drop=True), y_all.iloc[dev_idx].reset_index(drop=True), df.iloc[dev_idx].reset_index(drop=True)
        budget, deadline = p["budget"], time.monotonic() + float(p["budget"]["timeout_s"])
        maximize = p["direction"] == "maximize"
        with session_scope() as s:
            start_n = len(s.scalars(select(AutoMLTrial.id).where(AutoMLTrial.study_id == sid)).all())
        rng = np.random.default_rng(int(p["seed"]) + start_n)
        n_trials = int(budget["n_trials"])

        def record(n: int, model_id: str, params: dict[str, Any], res: dict[str, Any] | None, status: str, reason: str | None, t0: float) -> None:
            with session_scope() as s:
                s.add(AutoMLTrial(id=new_id("trial"), study_id=sid, number=n, model_id=model_id, params=to_jsonable(params), status=status,
                                  value=res["value"] if res else None, value_std=res["std"] if res else None, fold_values=res["folds"] if res else [],
                                  metrics=to_jsonable(res["metrics"]) if res else {}, duration_s=round(time.monotonic() - t0, 3), failure_reason=reason))
            ctx.progress(min(0.99, (n - start_n + 1) / n_trials), f"trial {n}: {model_id} {status}" + (f" {p['metric']}={res['value']:.4g}" if res else ""),
                         stage="searching")

        if p["sampler"] == "tpe":
            import optuna

            optuna.logging.set_verbosity(optuna.logging.WARNING)
            study = optuna.create_study(direction=p["direction"], sampler=optuna.samplers.TPESampler(seed=int(p["seed"])),
                                        pruner=optuna.pruners.MedianPruner(n_startup_trials=3, n_warmup_steps=0))

            def objective(trial: Any) -> float:
                ctx.check_cancelled()
                model_id = trial.suggest_categorical("model", p["models"])
                params = _suggest(trial, p["search_spaces"].get(model_id, {}))
                t0 = time.monotonic()

                def report(step: int, value: float) -> None:
                    trial.report(value, step)
                    if trial.should_prune():
                        raise optuna.TrialPruned()
                try:
                    res = evaluate_trial(X_dev, y_dev, df_dev, p, model_id, params, report)
                except optuna.TrialPruned:
                    record(start_n + trial.number, model_id, params, None, "pruned", "below the median of earlier trials at this fold", t0)
                    raise
                except jobs.JobCancelled:
                    raise
                except Exception as e:  # noqa: BLE001 — one bad configuration must not stop the study
                    record(start_n + trial.number, model_id, params, None, "failed", f"{type(e).__name__}: {str(e)[:200]}", t0)
                    return float("-inf") if maximize else float("inf")
                record(start_n + trial.number, model_id, res["params"], res, "completed", None, t0)
                return res["value"]

            remaining = max(1.0, deadline - time.monotonic())
            study.optimize(objective, n_trials=n_trials, timeout=remaining, catch=())
        else:
            configs = _grid(p["search_spaces"], n_trials) if p["sampler"] == "grid" else [
                (m, _random_params(rng, p["search_spaces"].get(m, {}))) for m in (p["models"][int(rng.integers(len(p["models"])))] for _ in range(n_trials))]
            for i, (model_id, params) in enumerate(configs):
                ctx.check_cancelled()
                if time.monotonic() > deadline:
                    break
                t0 = time.monotonic()
                try:
                    res = evaluate_trial(X_dev, y_dev, df_dev, p, model_id, params)
                    record(start_n + i, model_id, res["params"], res, "completed", None, t0)
                except jobs.JobCancelled:
                    raise
                except Exception as e:  # noqa: BLE001
                    record(start_n + i, model_id, params, None, "failed", f"{type(e).__name__}: {str(e)[:200]}", t0)

    def on_done(status: str) -> None:
        _summarize(sid, final_status=status)

    return task, on_done


def _summarize(sid: str, final_status: str | None = None) -> None:
    with session_scope() as s:
        st = s.get(AutoMLStudy, sid)
        if st is None:
            return
        trials = s.scalars(select(AutoMLTrial).where(AutoMLTrial.study_id == sid)).all()
        maximize = st.plan.get("direction") == "maximize"
        done = [t for t in trials if t.status == "completed" and t.value is not None and np.isfinite(t.value)]
        best = (max if maximize else min)(done, key=lambda t: t.value) if done else None
        per_model: dict[str, dict[str, Any]] = {}
        for t in done:
            cur = per_model.get(t.model_id)
            if cur is None or (t.value > cur["value"] if maximize else t.value < cur["value"]):
                per_model[t.model_id] = {"value": t.value, "std": t.value_std, "trial_id": t.id}
        st.best_trial_id = best.id if best else None
        st.summary = to_jsonable({
            "trials": len(trials), "completed": len(done), "failed": sum(t.status == "failed" for t in trials),
            "pruned": sum(t.status == "pruned" for t in trials), "best_value": best.value if best else None,
            "best_std": best.value_std if best else None, "best_model": best.model_id if best else None, "per_model": per_model,
            "metric": st.plan.get("metric"), "direction": st.plan.get("direction"),
            "note": "Scores are cross-validated on development rows; the final test set has not been used."})
        if final_status and st.status != "closed":
            st.status = {"completed": "completed", "cancelled": "cancelled", "failed": "failed"}.get(final_status, final_status)
        st.updated_at = utcnow()


def cancel_study(sid: str) -> dict[str, Any]:
    with session_scope() as s:
        st = get_scoped(s, AutoMLStudy, sid, "AutoMLStudy")
        if st.status != "running" or not st.job_id:
            raise AppError("NOT_RUNNING", f"Study is {st.status}", status_code=409)
        job_id = st.job_id
    jobs.cancel(job_id)
    return get_study(sid)


def promote(sid: str, trial_id: str | None = None) -> dict[str, Any]:
    from ..api.ml import ExperimentCreate, SplitSpec, create_experiment_core, run_experiment_core

    with session_scope() as s:
        st = get_scoped(s, AutoMLStudy, sid, "AutoMLStudy")
        if st.status == "closed":
            raise AppError("STUDY_CLOSED", "This study is closed.", status_code=409)
        tid = trial_id or st.best_trial_id
        t = s.get(AutoMLTrial, tid) if tid else None
        if t is None or t.study_id != sid or t.status != "completed":
            raise AppError("NO_TRIAL", "Pick a completed trial to promote.")
        p, model_id, params, number = dict(st.plan), t.model_id, dict(t.params), t.number
    split = {k: p["split"][k] for k in ("strategy", "test_size", "validation_size", "n_splits", "group_column", "time_column") if k in p["split"]}
    exp = create_experiment_core(ExperimentCreate(
        name=f"{p['name']} · trial {number}", dataset_id=p["dataset_id"], version_id=p["dataset_version_id"], task_type=p["task_type"],  # type: ignore[arg-type]
        target=p["target"], features=p["features"], model_id=model_id, params=params, split=SplitSpec(**split), primary_metric=p["metric"], seed=int(p["seed"])))
    run_experiment_core(exp["id"])
    with session_scope() as s:
        st = s.get(AutoMLStudy, sid)
        tt = s.get(AutoMLTrial, tid)
        if st and tt:
            st.promoted_experiment_id, tt.experiment_id, st.updated_at = exp["id"], exp["id"], utcnow()
    return {**get_study(sid), "experiment": exp}


def close_after_final_test(sid: str) -> dict[str, Any]:
    with session_scope() as s:
        st = get_scoped(s, AutoMLStudy, sid, "AutoMLStudy")
        if not st.promoted_experiment_id:
            raise AppError("NOT_PROMOTED", "Promote the best trial to an experiment first.", status_code=409)
        if st.status == "closed":
            raise AppError("STUDY_CLOSED", "The final test set was already evaluated for this study.", status_code=409)
        e = s.get(Experiment, st.promoted_experiment_id)
        if e is None or e.status != "completed":
            raise AppError("NOT_READY", "The promoted experiment must finish training first.", status_code=409)
        exp_id = e.id
    return {"experiment_id": exp_id}


def mark_closed(sid: str, test_metrics: dict[str, Any]) -> dict[str, Any]:
    with session_scope() as s:
        st = s.get(AutoMLStudy, sid)
        if st:
            st.status, st.closed_at, st.updated_at = "closed", utcnow(), utcnow()
            st.summary = {**(st.summary or {}), "final_test": to_jsonable(test_metrics)}
    return get_study(sid)
