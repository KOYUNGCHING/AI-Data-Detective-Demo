"""Feature Registry service: create / list / load versioned feature sets, and materialize them."""
from __future__ import annotations

from typing import Any

import pandas as pd
from sqlalchemy import select

from ..core.errors import AppError, not_found
from ..core.responses import new_id
from ..data_engine.utils import to_jsonable
from ..storage import datasets as svc
from ..storage.db import FeatureSet, session_scope
from . import transforms as T
from . import validation as V


def fs_dict(f: FeatureSet) -> dict[str, Any]:
    return {
        "id": f.id, "dataset_id": f.dataset_id, "base_version_id": f.base_version_id, "name": f.name, "version": f.version,
        "description": f.description, "specs": f.specs, "source_columns": f.source_columns, "output_columns": f.output_columns,
        "target": f.target, "stateful": bool(f.stateful), "validation": f.validation, "status": f.status,
        "materialized_version_id": f.materialized_version_id, "created_by": f.created_by, "created_at": f.created_at.isoformat(),
    }


def get_feature_set(fs_id: str) -> FeatureSet:
    with session_scope() as s:
        f = s.get(FeatureSet, fs_id)
        if f is None:
            raise not_found("FeatureSet", fs_id)
    svc.get_dataset(f.dataset_id)  # workspace authorisation
    return f


def latest_for_dataset(dataset_id: str) -> FeatureSet | None:
    with session_scope() as s:
        return s.scalars(select(FeatureSet).where(FeatureSet.dataset_id == dataset_id).order_by(FeatureSet.created_at.desc())).first()


def list_feature_sets(dataset_id: str) -> list[dict[str, Any]]:
    svc.get_dataset(dataset_id)
    with session_scope() as s:
        rows = s.scalars(select(FeatureSet).where(FeatureSet.dataset_id == dataset_id).order_by(FeatureSet.created_at.desc())).all()
        return [fs_dict(f) for f in rows]


def preview_specs(dataset_id: str, version_id: str | None, raw_specs: Any, target: str | None, task: str | None) -> dict[str, Any]:
    v, df = svc.load_df(dataset_id, version_id)
    if target and target not in df.columns:
        raise AppError("COLUMN_NOT_FOUND", f"Target '{target}' not found")
    specs = T.normalize_specs(raw_specs, list(df.columns))
    res = V.preview(df, specs, target, task, v.semantic_overrides or {})
    res.pop("_frame")
    res["input_version_id"] = v.id
    res["learned_state"] = [_brief_state(s) for s in res["learned_state"]]
    return to_jsonable(res)


def _brief_state(st: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in st.items():
        if isinstance(v, dict) and len(v) > 10:
            out[k] = {**dict(list(v.items())[:10]), "…": f"共 {len(v)} 項"}
        elif isinstance(v, list) and len(v) > 10:
            out[k] = [*v[:10], f"…共 {len(v)} 項"]
        else:
            out[k] = v
    return out


def create_feature_set(dataset_id: str, version_id: str | None, name: str, raw_specs: Any, *, target: str | None = None,
                       task: str | None = None, description: str | None = None, materialize: bool = False,
                       confirm: bool = False, acknowledge_leakage: bool = False, created_by: str = "user") -> dict[str, Any]:
    v, df = svc.load_df(dataset_id, version_id)
    name = (name or "").strip()[:200]
    if not name:
        raise AppError("PARAM_REQUIRED", "Give the feature set a name")
    if target and target not in df.columns:
        raise AppError("COLUMN_NOT_FOUND", f"Target '{target}' not found")
    specs = T.normalize_specs(raw_specs, list(df.columns))
    res = V.preview(df, specs, target, task, v.semantic_overrides or {})
    errors = [w for w in res["warnings"] if w["severity"] == "error"]
    if errors and not acknowledge_leakage:
        raise AppError("LEAKAGE_DETECTED", "這組特徵有確定的洩漏或錯誤，請先修正（或明確確認後再送出）。",
                       status_code=409, details={"warnings": to_jsonable(errors)})
    stateful = T.is_stateful(specs)
    if materialize and stateful and not confirm:
        raise AppError("CONFIRMATION_REQUIRED",
                       "寫入資料版本時，會學習參數的特徵（標準化、分位數分箱、編碼、分組統計）會用「全部資料」計算，"
                       "只適合探索；訓練模型請直接選用這個特徵集，系統會在每個訓練折內重新學習。確認後請帶 confirm=true。",
                       status_code=409, details={"stateful_features": res["stateful_features"]})
    with session_scope() as s:
        prev = s.scalars(select(FeatureSet).where(FeatureSet.dataset_id == dataset_id, FeatureSet.name == name)).all()
        version = max([p.version for p in prev], default=0) + 1
    fs_id = new_id("fs")
    validation = {"warnings": res["warnings"], "has_errors": bool(errors), "acknowledged": bool(errors and acknowledge_leakage),
                  "column_stats": res["column_stats"], "rows_checked": res["rows"]}
    mat_version = None
    if materialize:
        out: pd.DataFrame = res["_frame"]
        mat_version = svc.add_version(dataset_id, v, out, f"features: {name} v{version}")
    with session_scope() as s:
        s.add(FeatureSet(
            id=fs_id, dataset_id=dataset_id, base_version_id=v.id, name=name, version=version, description=description,
            specs=to_jsonable(specs), source_columns=res["source_columns"], output_columns=res["new_columns"], target=target,
            stateful=int(stateful), validation=to_jsonable(validation), status="acknowledged_risk" if errors else "validated",
            materialized_version_id=mat_version.id if mat_version else None, created_by=created_by,
        ))
    out_d = fs_dict(get_feature_set(fs_id))
    if mat_version:
        out_d["materialized_version"] = svc.version_dict(mat_version)
    return out_d


def delete_feature_set(fs_id: str) -> None:
    get_feature_set(fs_id)
    with session_scope() as s:
        f = s.get(FeatureSet, fs_id)
        if f:
            s.delete(f)


def compatible_specs(fs: FeatureSet, columns: list[str]) -> list[dict[str, Any]]:
    """Re-validate a stored set against another dataset version (e.g. after cleaning)."""
    missing = [c for c in fs.source_columns if c not in columns]
    if missing:
        raise AppError("FEATURE_SET_INCOMPATIBLE",
                       f"特徵集「{fs.name} v{fs.version}」需要的欄位在這個資料版本不存在：{', '.join(missing)}",
                       details={"missing": missing})
    return T.normalize_specs(fs.specs, columns)
