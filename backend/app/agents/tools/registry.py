"""Agent tools (SRS §26). Each tool declares: name, description, input schema, output, permissions,
timeout, side effects, retryability and logging policy. Tools wrap the same services the UI uses,
so the agent can never do something the manual workflow cannot — and never bypasses validation.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from ...core.errors import AppError
from ...core.responses import new_id
from ...data_engine import cleaning as cleaning_engine
from ...data_engine import statistics as stats_engine
from ...data_engine.eda import run_eda as eda_engine
from ...data_engine.profiling import profile_dataframe
from ...data_engine.sql_engine import execute_sql as sql_engine
from ...data_engine.sql_engine import view_name_for
from ...data_engine.utils import to_jsonable
from ...storage import datasets as svc
from ...storage import files
from ...storage.charts import save_charts
from ...storage.db import AnalysisRun, CleaningOperation, Experiment, QueryRecord, session_scope

SideEffect = Literal["none", "artifact", "persistent", "expensive"]


@dataclass
class ToolContext:
    dataset_id: str
    version_id: str
    run_id: str
    is_cancelled: Callable[[], bool] = lambda: False
    progress: Callable[[str], None] = lambda _msg: None


@dataclass
class ToolResult:
    summary: dict[str, Any]  # compact, JSON-safe, safe to show the LLM (no raw dataset dumps)
    artifacts: list[dict[str, Any]] = field(default_factory=list)  # for the UI: chart / table / experiment / comparison / version
    state: dict[str, Any] = field(default_factory=dict)  # updates to agent state (e.g. new version id, experiment ids)


@dataclass
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    fn: Callable[[ToolContext, Any], ToolResult]
    side_effect: SideEffect
    timeout_s: float
    retryable: bool
    needs_approval: Callable[[Any], bool] = lambda _a: False
    approval_summary: Callable[[ToolContext, Any], dict[str, Any]] | None = None
    agents: tuple[str, ...] = ("analyst",)  # which specialists may call it (AGENT_SPEC §7.1)
    log_policy: str = "inputs truncated to 2,000 chars; outputs logged as summaries, never raw rows"

    def schema(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "side_effect": self.side_effect,
                "args": self.args_model.model_json_schema()}

    def parse(self, args: dict[str, Any]) -> BaseModel:
        try:
            return self.args_model.model_validate(args or {})
        except ValidationError as e:
            msgs = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:5])
            raise AppError("INVALID_TOOL_ARGS", f"{self.name}: {msgs}") from e


REGISTRY: dict[str, ToolSpec] = {}

# v1 tools are shared with the specialists listed here (AGENT_SPEC §9)
DEFAULT_AGENTS: dict[str, tuple[str, ...]] = {
    "inspect_dataset": ("analyst", "stats", "ml"), "run_statistical_test": ("analyst", "stats"), "execute_sql": ("analyst", "sql"),
    "list_models": ("analyst", "ml"), "clone_experiment": ("analyst", "ml"), "list_experiments": ("analyst", "ml"),
    "compare_experiments": ("analyst", "ml"), "suggest_features": ("analyst", "ml"), "preview_features": ("analyst", "ml"),
    "create_feature_set": ("analyst", "ml"),
}


def tool(name: str, description: str, args_model: type[BaseModel], side_effect: SideEffect, timeout_s: float = 60,
         retryable: bool = True, needs_approval: Callable[[Any], bool] | None = None,
         approval_summary: Callable[[ToolContext, Any], dict[str, Any]] | None = None,
         agents: tuple[str, ...] | None = None) -> Callable:
    def deco(fn: Callable[[ToolContext, Any], ToolResult]) -> Callable:
        REGISTRY[name] = ToolSpec(name, description, args_model, fn, side_effect, timeout_s, retryable,
                                  needs_approval or (lambda _a: False), approval_summary, agents or DEFAULT_AGENTS.get(name, ("analyst",)))
        return fn

    return deco


def _cols(ctx: ToolContext) -> list[str]:
    return [c["name"] for c in svc.get_version(ctx.dataset_id, ctx.version_id).schema_]


def _check_columns(ctx: ToolContext, cols: list[str | None]) -> None:
    have = _cols(ctx)
    bad = [c for c in cols if c and c not in have]
    if bad:
        raise AppError("COLUMN_NOT_FOUND", f"Columns not found: {', '.join(bad)}. Available: {', '.join(have[:40])}")


# ------------------------------------------------------------------ read-only
class InspectArgs(BaseModel):
    columns: list[str] | None = Field(None, description="Optional subset of columns to describe")


@tool("inspect_dataset", "Schema, size, semantic types, missing values and data-quality issues of the current dataset version.",
      InspectArgs, "none", timeout_s=60)
def inspect_dataset(ctx: ToolContext, a: InspectArgs) -> ToolResult:
    v, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    if a.columns:
        _check_columns(ctx, a.columns)
        df = df[a.columns]
    prof = profile_dataframe(df, v.semantic_overrides)
    cols = []
    for c in prof["columns"]:
        item = {"name": c["name"], "semantic_type": c["semantic_type"], "null_rate": round(c["null_rate"], 4), "unique": c["unique_count"]}
        if c.get("numeric_stats"):
            ns = c["numeric_stats"]
            item.update({"mean": ns["mean"], "median": ns["median"], "min": ns["min"], "max": ns["max"]})
        elif c.get("top_values"):
            item["top_values"] = [t["value"] for t in c["top_values"][:3]]
        cols.append(item)
    issues = [{"column": i["column"], "check": i["check"], "severity": i["severity"], "message": i.get("message_zh") or i["message"]} for i in prof["quality_issues"][:15]]
    return ToolResult(summary=to_jsonable({"version_id": v.id, "version_number": v.version_number, "rows": prof["row_count"],
                                           "columns": prof["column_count"], "missing_rate": round(prof["missing_rate"], 4),
                                           "duplicate_rows": prof["duplicate_rows"], "column_profiles": cols, "quality_issues": issues}))


class EDAArgs(BaseModel):
    target: str | None = Field(None, description="Optional target column for bivariate analysis")
    columns: list[str] | None = None
    max_charts: int = Field(8, ge=1, le=20)


@tool("run_eda", "Automatic exploratory analysis: distributions, correlations, trends; creates charts.", EDAArgs, "artifact", timeout_s=120)
def run_eda(ctx: ToolContext, a: EDAArgs) -> ToolResult:
    _check_columns(ctx, [a.target, *(a.columns or [])])
    v, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    res = eda_engine(df, v.semantic_overrides, a.columns, a.target, max_charts=a.max_charts)
    run_id = new_id("an")
    charts = save_charts("eda", run_id, v.id, res.pop("charts"))
    with session_scope() as s:
        s.add(AnalysisRun(id=run_id, dataset_version_id=v.id, type="eda", params={**a.model_dump(), "agent_run_id": ctx.run_id},
                          result=to_jsonable(res), artifact_ids=[c["id"] for c in charts]))
    top_pairs = (res.get("correlations") or {}).get("top_pairs", [])[:5]
    biv = [b for b in res.get("bivariate", []) if b.get("kind") == "numeric×numeric"][:5]
    summary = {"analysis_id": run_id, "rows_analysed": res["sample_size"], "sampled": res["sampled"],
               "chart_ids": [c["id"] for c in charts], "chart_titles": [c["title"] for c in charts],
               "top_correlations": top_pairs, "target_relationships": biv, "notes": res["notes"],
               "skipped_columns": [c for c, t in res["semantic_types"].items() if t in ("identifier", "text", "constant")]}
    return ToolResult(summary=to_jsonable(summary), artifacts=[{"type": "chart", "chart_id": c["id"], "title": c["title"]} for c in charts])


class StatArgs(BaseModel):
    test: str = Field(..., description="One of: " + ", ".join(stats_engine.TESTS))
    params: dict[str, Any] = Field(default_factory=dict, description="Test parameters, e.g. {x, y} or {value_column, group_column}")


@tool("run_statistical_test", "Run a statistical test; returns assumptions, statistic, p-value, effect size, CI, limitations.",
      StatArgs, "artifact", timeout_s=60)
def run_statistical_test(ctx: ToolContext, a: StatArgs) -> ToolResult:
    cols = [v for k, v in a.params.items() if k in ("x", "y", "value_column", "group_column") and isinstance(v, str)]
    if isinstance(a.params.get("x"), list):
        cols += a.params["x"]
    _check_columns(ctx, cols)
    v, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    res = to_jsonable(stats_engine.run_test(df, a.test, a.params))
    run_id = new_id("an")
    with session_scope() as s:
        s.add(AnalysisRun(id=run_id, dataset_version_id=v.id, type=f"stat:{a.test}", params={**a.model_dump(), "agent_run_id": ctx.run_id}, result=res))
    keep = {k: res.get(k) for k in ("method", "variables", "sample_size", "test_statistic", "p_value", "effect_size",
                                    "confidence_interval", "interpretation", "limitations")}
    keep["assumptions"] = [{"name": x["name"], "passed": x["passed"], **({"warning": True} if x.get("warning") else {})}
                           for x in res.get("assumptions", [])]
    if res.get("alternatives"):
        keep["alternatives"] = res["alternatives"]
    return ToolResult(summary={"analysis_id": run_id, **keep}, artifacts=[{"type": "stat", "analysis_id": run_id, "result": res}])


class SQLArgs(BaseModel):
    query: str = Field(..., max_length=20_000, description="A single read-only SELECT query. The current dataset is the table `data`.")


@tool("execute_sql", "Run one read-only SQL query (DuckDB) on the current dataset version (table `data`).", SQLArgs, "none", timeout_s=30)
def execute_sql(ctx: ToolContext, a: SQLArgs) -> ToolResult:
    st = files.get_settings()
    d = svc.get_dataset(ctx.dataset_id)
    v = svc.get_version(ctx.dataset_id, ctx.version_id)
    df = files.read_version(v.id)
    qid = new_id("q")
    try:
        res = sql_engine(a.query, {"data": df, view_name_for(d.name): df}, min(st.sql_row_limit, 1000), st.sql_timeout_s, st.sql_memory_limit)
    except AppError as e:
        with session_scope() as s:
            s.add(QueryRecord(id=qid, dataset_version_id=v.id, sql=a.query, status="failed", error=e.message, name="agent"))
        raise
    with session_scope() as s:
        s.add(QueryRecord(id=qid, dataset_version_id=v.id, sql=a.query, status="completed", row_count=res.row_count, elapsed_ms=res.elapsed_ms, name="agent"))
    rows = to_jsonable(res.rows)
    return ToolResult(
        summary={"result_id": qid, "query": a.query, "row_count": res.row_count, "truncated": res.truncated,
                 "completeness": ("結果已截斷，只回傳部分列" if res.truncated else f"結果完整：共 {res.row_count} 列，沒有被截斷"),
                 "columns": [c["name"] for c in res.columns], "rows": rows[:20]},
        artifacts=[{"type": "table", "result_id": qid, "query": a.query, "columns": res.columns, "rows": rows[:200], "row_count": res.row_count}],
        state={"last_sql": a.query},
    )


# ------------------------------------------------------------------ cleaning
def _cleaning_param_guide() -> str:
    return "; ".join(f"{name}: {op['params']}" for name, op in cleaning_engine.OPERATIONS.items())


class CleaningArgs(BaseModel):
    method: str = Field(..., description="One of: " + ", ".join(cleaning_engine.OPERATIONS))
    params: dict[str, Any] = Field(default_factory=dict, description="Exact params per method — " + _cleaning_param_guide())

    def model_post_init(self, _ctx: Any) -> None:
        self.params = normalize_cleaning_params(self.method, self.params)


def normalize_cleaning_params(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Fix the shapes models get wrong most often (seen in evaluation Q10) instead of failing the step:
    `column` vs `columns`, a bare string where a list is expected, and `value: "median"` meaning a strategy."""
    op = cleaning_engine.OPERATIONS.get(method)
    if not op:
        return params
    want = op["params"]
    p = dict(params or {})
    if "columns" in want and "columns" not in p and "column" in p and "column" not in want:
        p["columns"] = p.pop("column")
    if "column" in want and "column" not in p and "columns" in p and "columns" not in want:
        cols = p.pop("columns")
        p["column"] = cols[0] if isinstance(cols, list) and cols else cols
    for key in ("columns", "subset", "tokens"):
        if key in want and isinstance(p.get(key), str):
            p[key] = [p[key]]
    if method == "fill_missing" and "strategy" not in p and str(p.get("value", "")).lower() in (
            "mean", "median", "mode", "ffill", "bfill", "interpolate", "new_category"):
        p["strategy"] = str(p.pop("value")).lower()
    return p


@tool("preview_cleaning", "Preview a cleaning operation (no data is changed): affected rows and before/after.", CleaningArgs, "none", timeout_s=60)
def preview_cleaning(ctx: ToolContext, a: CleaningArgs) -> ToolResult:
    _, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    _, summary = cleaning_engine.run_operation(df, a.method, a.params, sample_rows=5)
    keep = {k: summary[k] for k in ("method", "params", "affected_rows", "affected_rate", "high_impact", "before_after")}
    return ToolResult(summary=to_jsonable(keep))


def _cleaning_approval(ctx: ToolContext, a: CleaningArgs) -> dict[str, Any]:
    _, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    _, summary = cleaning_engine.run_operation(df, a.method, a.params, sample_rows=5)
    return to_jsonable({"title": f"套用清理：{a.method}", "method": a.method, "params": a.params,
                        "affected_rows": summary["affected_rows"], "high_impact": summary["high_impact"],
                        "before_after": summary["before_after"], "effect": "建立新的資料版本並設為使用中；原版本保留"})


@tool("apply_cleaning", "Apply a cleaning operation, creating a NEW dataset version (original kept). Always requires user approval.",
      CleaningArgs, "persistent", timeout_s=120, retryable=False, needs_approval=lambda _a: True, approval_summary=_cleaning_approval)
def apply_cleaning(ctx: ToolContext, a: CleaningArgs) -> ToolResult:
    v, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    new_df, summary = cleaning_engine.run_operation(df, a.method, a.params)
    new_v = svc.add_version(ctx.dataset_id, v, new_df, f"agent: {a.method}")
    with session_scope() as s:
        s.add(CleaningOperation(id=new_id("op"), dataset_id=ctx.dataset_id, input_version_id=v.id, output_version_id=new_v.id,
                                method=a.method, params=to_jsonable({**a.params, "agent_run_id": ctx.run_id}),
                                affected_rows=summary["affected_rows"], summary=to_jsonable({"before_after": summary["before_after"]})))
    return ToolResult(summary={"new_version_id": new_v.id, "version_number": new_v.version_number, "affected_rows": summary["affected_rows"],
                               "rows": new_v.row_count, "columns": new_v.column_count},
                      artifacts=[{"type": "version", "version_id": new_v.id, "version_number": new_v.version_number}],
                      state={"dataset_version_id": new_v.id})


# ------------------------------------------------------------------ ML
class ListModelsArgs(BaseModel):
    task_type: Literal["classification", "regression", "clustering", "anomaly_detection"] | None = None


@tool("list_models", "List available built-in models (id, name, task type) and their parameters.", ListModelsArgs, "none", timeout_s=5)
def list_models(ctx: ToolContext, a: ListModelsArgs) -> ToolResult:
    from ...ml.model_registry import catalog

    return ToolResult(summary={"models": [{"id": m["id"], "name": m["name"], "task_type": m["task_type"], "available": m["available"]}
                                          for m in catalog(a.task_type)]})


class TrainArgs(BaseModel):
    task_type: Literal["classification", "regression", "clustering", "anomaly_detection"]
    model_id: str
    target: str | None = None
    features: list[str] | None = Field(None, description="Omit to use all non-identifier columns except the target")
    params: dict[str, Any] = Field(default_factory=dict)
    split_strategy: Literal["holdout", "kfold", "stratified_kfold", "timeseries", "group_kfold"] | None = None
    n_splits: int = Field(5, ge=2, le=10)
    time_column: str | None = None
    group_column: str | None = None
    name: str | None = None
    feature_set_id: str | None = Field(None, description="Feature set to add (id, or 'last' for the most recent one of this dataset)")


def _wait_for_experiment(ctx: ToolContext, exp_id: str, timeout_s: float) -> Experiment:
    deadline = time.time() + timeout_s
    last_progress = -1.0
    while time.time() < deadline:
        with session_scope() as s:
            e = s.get(Experiment, exp_id)
            assert e is not None
            if e.status in ("completed", "failed", "cancelled"):
                return e
            job_id = e.job_id
        if ctx.is_cancelled():
            from ...workers import jobs

            if job_id:
                try:
                    jobs.cancel(job_id)
                except AppError:
                    pass
            raise AppError("RUN_CANCELLED", "Cancelled by user")
        if job_id:
            from ...workers import jobs

            j = jobs.get_job(job_id)
            if j["progress"] - last_progress >= 0.2:
                last_progress = j["progress"]
                ctx.progress(f"訓練進度 {j['progress']:.0%}")
        time.sleep(0.5)
    raise AppError("TOOL_TIMEOUT", f"Training did not finish within {timeout_s:.0f}s; it keeps running in the background (experiment {exp_id}).")


def _failure_reason(e: Experiment) -> str | None:
    if e.status not in ("failed", "cancelled") or not e.job_id:
        return None
    from ...workers import jobs

    try:
        return str(jobs.get_job(e.job_id).get("error") or "")[:600] or None
    except AppError:
        return None


def _experiment_result(e: Experiment) -> ToolResult:
    m = e.metrics or {}
    pm = e.config.get("primary_metric")
    val = m.get("validation") or m.get("unsupervised") or {}
    keep_keys = ["accuracy", "balanced_accuracy", "f1_macro", "roc_auc", "pr_auc", "rmse", "mae", "r2",
                 "silhouette", "davies_bouldin", "n_clusters", "anomaly_count", "anomaly_rate"]
    summary = {
        "experiment_id": e.id, "name": e.name, "model_id": e.model_id, "task_type": e.task_type, "status": e.status,
        "failure_reason": _failure_reason(e),
        "target": e.config.get("target"), "primary_metric": pm, "primary_metric_value": val.get(pm),
        "validation_metrics": {k: val[k] for k in keep_keys if k in val and val[k] is not None},
        "baseline": m.get("baseline"), "warnings": [{"code": w["code"], "message": w["message"]} for w in (e.warnings or [])],
        "top_features": [f["feature"] for f in (m.get("feature_importance") or [])[:5]],
        "split": e.config.get("split"), "data_summary": m.get("data_summary"),
    }
    arts = [{"type": "experiment", "experiment_id": e.id, "name": e.name, "status": e.status}]
    arts += [{"type": "chart", "chart_id": cid} for cid in (e.chart_ids or [])[:4]]
    return ToolResult(summary=to_jsonable(summary), artifacts=arts, state={"experiment_ids": [e.id], "task": {"type": e.task_type, "target": e.config.get("target")}})


def _default_features(ctx: ToolContext, a: TrainArgs) -> tuple[list[str], list[dict[str, str]]]:
    """Every usable column except the target, IDs, free text, constants — and columns that leak the target
    (evaluation Q7: the default used to include rent_per_ping, so training was blocked)."""
    from ...data_engine.leakage import target_reconstruction, target_separation
    from ...data_engine.profiling import infer_semantic_type

    v, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    ov = v.semantic_overrides or {}
    feats = [c for c in df.columns if c not in (a.target, a.time_column, a.group_column)
             and (ov.get(c) or infer_semantic_type(c, df[c])) not in ("identifier", "text", "constant")]
    excluded: list[dict[str, str]] = []
    if a.target and a.task_type in ("regression", "classification"):
        hits = target_reconstruction(df, feats, a.target) if a.task_type == "regression" else target_separation(df, feats, a.target)
        for h in hits:
            how = f"與 {h['other']} {h['op']} 後可還原目標" if h.get("other") else "本身就能完全分開目標類別"
            excluded.append({"column": h["column"], "reason": f"疑似由目標推算出來的欄位（{how}），已自動排除"})
        bad = {x["column"] for x in excluded}
        feats = [c for c in feats if c not in bad]
    return feats, excluded


def _train_approval(ctx: ToolContext, a: TrainArgs) -> dict[str, Any]:
    from ...ml.model_registry import get_model

    m = get_model(a.model_id)
    v = svc.get_version(ctx.dataset_id, ctx.version_id)
    excluded: list[dict[str, str]] = []
    features: Any = a.features
    if not features:
        feats, excluded = _default_features(ctx, a)
        features = f"（自動選擇 {len(feats)} 欄）" + "、".join(feats)
    return {"title": f"訓練模型：{m.name}", "task_type": a.task_type, "model": m.name, "target": a.target,
            "features": features, **({"excluded_features": "；".join(f"{x['column']}：{x['reason']}" for x in excluded)} if excluded else {}),
            "params": a.params or "（預設）",
            "split": a.split_strategy or "（依任務預設）", "rows": v.row_count,
            "feature_set": _feature_set_label(ctx, a.feature_set_id) or "（不使用）",
            "effect": "在背景執行訓練（運算成本較高），建立一個新實驗"}


@tool("train_model", "Create and run a model training experiment (background job), then return validation metrics and warnings. Requires approval.",
      TrainArgs, "expensive", timeout_s=900, retryable=False, needs_approval=lambda _a: True, approval_summary=_train_approval)
def train_model(ctx: ToolContext, a: TrainArgs) -> ToolResult:
    from ...api.ml import ExperimentCreate, SplitSpec, create_experiment_core, run_experiment_core

    _check_columns(ctx, [a.target, a.time_column, a.group_column, *(a.features or [])])
    features = a.features
    excluded: list[dict[str, str]] = []
    if not features:
        features, excluded = _default_features(ctx, a)
    default_split = "stratified_kfold" if a.task_type == "classification" else "kfold"
    split = SplitSpec(strategy=a.split_strategy or default_split, n_splits=a.n_splits, time_column=a.time_column, group_column=a.group_column)
    exp = create_experiment_core(ExperimentCreate(
        name=a.name, dataset_id=ctx.dataset_id, version_id=ctx.version_id, task_type=a.task_type, target=a.target,
        features=features, feature_set_id=_resolve_feature_set(ctx, a.feature_set_id), model_id=a.model_id, params=a.params, split=split))
    run_experiment_core(exp["id"])
    ctx.progress(f"實驗 {exp['id']} 已開始訓練")
    res = _experiment_result(_wait_for_experiment(ctx, exp["id"], 840))
    if excluded:
        res.summary["excluded_features"] = excluded
    return res


class CloneArgs(BaseModel):
    experiment_id: str = Field(..., description="Experiment to copy; 'last' means the most recent experiment in this conversation")
    model_id: str | None = None
    params: dict[str, Any] | None = None
    name: str | None = None
    drop_features: list[str] | None = Field(None, description="Features to leave out (everything else identical)")


def _clone_approval(ctx: ToolContext, a: CloneArgs) -> dict[str, Any]:
    return {"title": f"沿用實驗 {a.experiment_id} 的設定重新訓練", "model": a.model_id or "（相同模型）", "params": a.params or "（預設）",
            **({"drop_features": a.drop_features} if a.drop_features else {}),
            "effect": "沿用相同資料版本、目標、特徵、切分與 seed，在背景訓練新實驗" + ("（移除上面列出的特徵）" if a.drop_features else "")}


@tool("clone_experiment", "Re-run an experiment with the SAME dataset version, target, features, split and seed, optionally changing the model/params. Requires approval.",
      CloneArgs, "expensive", timeout_s=900, retryable=False, needs_approval=lambda _a: True, approval_summary=_clone_approval)
def clone_experiment(ctx: ToolContext, a: CloneArgs) -> ToolResult:
    from ...api.ml import CloneBody, clone_experiment_core, run_experiment_core

    with session_scope() as s:
        src = s.get(Experiment, a.experiment_id)
        if src is not None and src.status in ("failed", "cancelled"):  # evaluation Q8: copying a failed run fails again
            reason = _failure_reason(src)
            raise AppError("SOURCE_EXPERIMENT_FAILED",
                           f"來源實驗 {src.name}（{src.id}）的狀態是 {src.status}，沿用它的設定會再失敗"
                           + (f"；失敗原因：{reason}" if reason else "") + "。請改用 train_model 並修正設定（例如移除被點名的欄位）。")
    exp = clone_experiment_core(a.experiment_id, CloneBody(name=a.name, model_id=a.model_id, params=a.params, drop_features=a.drop_features))
    run_experiment_core(exp["id"])
    ctx.progress(f"實驗 {exp['id']} 已開始訓練")
    return _experiment_result(_wait_for_experiment(ctx, exp["id"], 840))


class ListExperimentsArgs(BaseModel):
    status: Literal["completed", "failed", "all"] = "all"
    limit: int = Field(20, ge=1, le=50)


@tool("list_experiments", "List this dataset's experiments (all conversations and the ML page): name, model, status, "
      "primary metric, split, feature set. Use for 'which experiment is best', 'what have I trained'.",
      ListExperimentsArgs, "none", timeout_s=10)
def list_experiments(ctx: ToolContext, a: ListExperimentsArgs) -> ToolResult:
    from sqlalchemy import select

    from ...ml.evaluation import LOWER_IS_BETTER

    with session_scope() as s:
        q = select(Experiment).where(Experiment.dataset_id == ctx.dataset_id).order_by(Experiment.created_at.desc())
        exps = [e for e in s.scalars(q).all() if a.status == "all" or e.status == a.status][: a.limit]
        rows = []
        for e in exps:
            pm = e.config.get("primary_metric")
            val = (e.metrics or {}).get("validation") or {}
            rows.append({"experiment_id": e.id, "name": e.name, "model_id": e.model_id, "status": e.status, "task_type": e.task_type,
                         "target": e.config.get("target"), "primary_metric": pm, "primary_metric_value": val.get(pm),
                         "split": (e.config.get("split") or {}).get("strategy"), "dataset_version_id": e.dataset_version_id,
                         "feature_set": (e.config.get("feature_set") or {}).get("name"), "created_at": e.created_at.isoformat()})
    done = [r for r in rows if r["status"] == "completed" and r["primary_metric_value"] is not None]
    best = None
    if done:
        pm = done[0]["primary_metric"]
        same = [r for r in done if r["primary_metric"] == pm]
        best = (min if pm in LOWER_IS_BETTER else max)(same, key=lambda r: r["primary_metric_value"])["experiment_id"]
    note = "不同實驗的資料版本、切分或特徵可能不同，比較前要確認設定一致（可用 compare_experiments）。"
    return ToolResult(summary=to_jsonable({"count": len(rows), "experiments": rows, "best_completed_experiment_id": best, "note": note}),
                      state={"experiment_ids": [r["experiment_id"] for r in reversed(done[:6])]})


class CompareArgs(BaseModel):
    experiment_ids: list[str] = Field(..., min_length=2, max_length=10)


@tool("compare_experiments", "Compare experiments (checks they share data version/target/split/metric) and create a comparison chart.",
      CompareArgs, "artifact", timeout_s=30)
def compare_experiments(ctx: ToolContext, a: CompareArgs) -> ToolResult:
    from ...api.ml import CompareBody, compare_core

    c = compare_core(CompareBody(experiment_ids=a.experiment_ids))
    rows = [{"id": r["id"], "name": r["name"], "model_id": r["model_id"], "primary_metric_value": r["primary_metric_value"]} for r in c["rows"]]
    return ToolResult(summary=to_jsonable({"comparison_id": c["id"], "comparable": c["comparable"], "differences": c["differences"],
                                           "primary_metric": c["primary_metric"], "lower_is_better": c["lower_is_better"],
                                           "best_experiment_id": c["best_experiment_id"], "rows": rows, "note": c["note"]}),
                      artifacts=[{"type": "chart", "chart_id": c["chart"]["id"], "title": c["chart"]["title"]}])


# ------------------------------------------------------------------ feature engineering (M08)
def _resolve_feature_set(ctx: ToolContext, ref: str | None) -> str | None:
    from ...feature_engineering import registry as fs_reg

    if not ref:
        return None
    if ref in ("last", "latest"):
        f = fs_reg.latest_for_dataset(ctx.dataset_id)
        if f is None:
            raise AppError("FEATURE_SET_NOT_FOUND", "這份資料還沒有任何特徵集，請先建立。")
        return f.id
    return fs_reg.get_feature_set(ref).id


def _feature_set_label(ctx: ToolContext, ref: str | None) -> str | None:
    from ...feature_engineering import registry as fs_reg

    fid = _resolve_feature_set(ctx, ref)
    if not fid:
        return None
    f = fs_reg.get_feature_set(fid)
    return f"{f.name} v{f.version}（{len(f.output_columns)} 個特徵）"


class SuggestFeaturesArgs(BaseModel):
    target: str | None = Field(None, description="Target column, used to rank proposals and to check leakage")
    max_n: int = Field(6, ge=1, le=12)


@tool("suggest_features", "Propose candidate engineered features (ratio, log, date parts, group aggregates, encodings) with rationale "
      "and leakage risk. Read-only; nothing is created.", SuggestFeaturesArgs, "none", timeout_s=60)
def suggest_features(ctx: ToolContext, a: SuggestFeaturesArgs) -> ToolResult:
    from ...feature_engineering import suggest as fs_sug

    _check_columns(ctx, [a.target])
    v, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    task = None
    if a.target:
        from ...data_engine.profiling import infer_semantic_type

        sem = (v.semantic_overrides or {}).get(a.target) or infer_semantic_type(a.target, df[a.target])
        task = "regression" if sem == "numeric" and df[a.target].nunique() > 15 else "classification"
    props = fs_sug.suggest(df, a.target, v.semantic_overrides or {}, task, a.max_n)
    brief = [{k: p.get(k) for k in ("name", "transform", "columns", "params", "rationale", "leakage_risk", "stateful", "score")} for p in props]
    return ToolResult(summary=to_jsonable({"target": a.target, "proposals": brief, "count": len(brief)}),
                      artifacts=[{"type": "feature_proposals", "target": a.target, "proposals": to_jsonable(brief)}],
                      state={"task": {"type": task, "target": a.target}} if a.target else {})


SPEC_HELP = ("List of feature specs: {transform, columns, params?, name?}. transform one of: "
             "log1p, sqrt, power, bin_fixed, standardize, minmax, robust_scale, bin_quantile, ratio, product, difference, "
             "one_hot, frequency_encode, rare_group, date_part, days_between, group_agg (columns=[group, value], params.agg), lag, rolling_mean")


class PreviewFeaturesArgs(BaseModel):
    specs: list[dict[str, Any]] = Field(..., description=SPEC_HELP)
    target: str | None = None


@tool("preview_features", "Preview engineered features (no data changed): new columns, statistics and leakage checks.",
      PreviewFeaturesArgs, "none", timeout_s=60)
def preview_features(ctx: ToolContext, a: PreviewFeaturesArgs) -> ToolResult:
    from ...feature_engineering import registry as fs_reg

    _check_columns(ctx, [a.target])
    p = fs_reg.preview_specs(ctx.dataset_id, ctx.version_id, a.specs, a.target, None)
    return ToolResult(summary={"new_columns": p["new_columns"][:30], "stateful_features": p["stateful_features"],
                               "warnings": [{"code": w["code"], "severity": w["severity"], "message": w["message"]} for w in p["warnings"]][:12],
                               "has_errors": p["has_errors"], "column_stats": dict(list(p["column_stats"].items())[:10])})


class CreateFeatureSetArgs(BaseModel):
    name: str = Field("agent_features", max_length=120)
    specs: list[dict[str, Any]] | None = Field(None, description=SPEC_HELP + ". Omit and set use_suggestions to take the top-N suggestions.")
    use_suggestions: int | None = Field(None, ge=1, le=10, description="Take the top-N proposals from suggest_features")
    target: str | None = None
    materialize: bool = Field(False, description="Also write the features into a new dataset version (exploration only)")


def _fs_specs(ctx: ToolContext, a: CreateFeatureSetArgs) -> list[dict[str, Any]]:
    if a.specs:
        return a.specs
    if not a.use_suggestions:
        raise AppError("INVALID_TOOL_ARGS", "create_feature_set needs specs or use_suggestions")
    from ...feature_engineering import suggest as fs_sug

    v, df = svc.load_df(ctx.dataset_id, ctx.version_id)
    props = fs_sug.suggest(df, a.target, v.semantic_overrides or {}, None, a.use_suggestions)
    if not props:
        raise AppError("NO_SUGGESTIONS", "找不到適合自動建議的特徵；可以指定欄位與轉換方式。")
    return [{k: p[k] for k in ("name", "transform", "columns", "params")} for p in props]


def _fs_approval(ctx: ToolContext, a: CreateFeatureSetArgs) -> dict[str, Any]:
    from ...feature_engineering import registry as fs_reg

    specs = _fs_specs(ctx, a)
    p = fs_reg.preview_specs(ctx.dataset_id, ctx.version_id, specs, a.target, None)
    risks = [w["message"] for w in p["warnings"] if w["severity"] in ("error", "warning")]
    return to_jsonable({"title": f"建立特徵集：{a.name}", "features": [f"{s['name']}（{s['transform']}）" for s in p["specs"]],
                        "new_columns": len(p["new_columns"]), "fit_in_fold": p["stateful_features"] or "（無）",
                        "risks": risks or "（沒有發現洩漏風險）", "has_errors": p["has_errors"],
                        "effect": "登錄到特徵庫（Feature Registry）" + ("，並寫成新的資料版本" if a.materialize else "；原始資料不變")})


@tool("create_feature_set", "Register a validated feature set in the Feature Registry (optionally materialize it as a new dataset version). "
      "Requires approval. Use its id (or 'last') as train_model.feature_set_id.",
      CreateFeatureSetArgs, "persistent", timeout_s=120, retryable=False, needs_approval=lambda _a: True, approval_summary=_fs_approval)
def create_feature_set(ctx: ToolContext, a: CreateFeatureSetArgs) -> ToolResult:
    from ...feature_engineering import registry as fs_reg

    _check_columns(ctx, [a.target])
    fs = fs_reg.create_feature_set(ctx.dataset_id, ctx.version_id, a.name, _fs_specs(ctx, a), target=a.target,
                                   materialize=a.materialize, confirm=True, created_by=f"agent:{ctx.run_id}")
    arts: list[dict[str, Any]] = [{"type": "feature_set", "feature_set_id": fs["id"], "name": fs["name"], "version": fs["version"],
                                   "output_columns": fs["output_columns"]}]
    st: dict[str, Any] = {"feature_set_id": fs["id"]}
    if fs.get("materialized_version"):
        mv = fs["materialized_version"]
        arts.append({"type": "version", "version_id": mv["id"], "version_number": mv["version_number"]})
        st["dataset_version_id"] = mv["id"]
    return ToolResult(summary={"feature_set_id": fs["id"], "name": fs["name"], "version": fs["version"],
                               "output_columns": fs["output_columns"][:30], "status": fs["status"],
                               "materialized_version_id": fs.get("materialized_version_id")},
                      artifacts=arts, state=st)


def tools_for(agent: str) -> list[str]:
    return [t.name for t in REGISTRY.values() if agent in t.agents]


def catalog_for_prompt(agent: str = "analyst") -> list[dict[str, Any]]:
    return [{"name": t.name, "description": t.description, "side_effect": t.side_effect,
             "requires_approval": bool(t.needs_approval(None)),
             "args": {k: _arg_hint(v) for k, v in t.args_model.model_json_schema().get("properties", {}).items()}}
            for t in REGISTRY.values() if agent in t.agents]


def _arg_hint(p: dict[str, Any]) -> str:
    t = p.get("type") or "/".join(x.get("type", "?") for x in p.get("anyOf", []) if isinstance(x, dict))
    enum = p.get("enum") or next((x.get("enum") for x in p.get("anyOf", []) if isinstance(x, dict) and x.get("enum")), None)
    desc = p.get("description", "")
    return f"{t}{' one of ' + str(enum) if enum else ''}{' — ' + desc if desc else ''}"


# v2 specialist tools register themselves on import (AGENT_SPEC §9)
from . import knowledge_tools, ml_tools, python_tools, sql_tools, stats_tools  # noqa: E402, F401, I001
