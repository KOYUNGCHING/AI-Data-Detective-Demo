"""Dataset & version service: the single place that touches dataset metadata + files."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import select

from ..core.errors import AppError, not_found
from ..core.responses import new_id
from ..core.scope import current_workspace_id
from ..data_engine.sql_engine import view_name_for
from . import files
from .db import Chart, CleaningOperation, Dataset, DatasetVersion, FeatureSet, session_scope


def schema_of(df: pd.DataFrame) -> list[dict[str, str]]:
    return [{"name": str(c), "dtype": str(t)} for c, t in df.dtypes.items()]


def dataset_dict(d: Dataset) -> dict[str, Any]:
    return {
        "id": d.id,
        "workspace_id": d.workspace_id,
        "name": d.name,
        "sql_name": view_name_for(d.name),
        "original_filename": d.original_filename,
        "format": d.file_format,
        "size_bytes": d.size_bytes,
        "fingerprint": d.fingerprint,
        "active_version_id": d.active_version_id,
        "load_options": d.load_options,
        "owner_id": d.owner_id,
        "created_at": d.created_at.isoformat(),
    }


def version_dict(v: DatasetVersion) -> dict[str, Any]:
    return {
        "id": v.id,
        "dataset_id": v.dataset_id,
        "parent_id": v.parent_id,
        "version_number": v.version_number,
        "label": v.label,
        "schema": v.schema_,
        "semantic_overrides": v.semantic_overrides,
        "row_count": v.row_count,
        "column_count": v.column_count,
        "fingerprint": v.fingerprint,
        "created_at": v.created_at.isoformat(),
    }


def create_dataset(name: str, filename: str, fmt: str, upload_path: Path, df: pd.DataFrame, load_options: dict[str, Any]) -> tuple[Dataset, DatasetVersion]:
    """`upload_path` is a temp file; it is moved (not copied) into place as the immutable original."""
    ds_id = new_id("ds")
    ver_id = new_id("dv")
    orig = files.original_path(ds_id, filename.rsplit(".", 1)[-1])
    size, fingerprint = upload_path.stat().st_size, files.sha256_file(upload_path)
    os.replace(upload_path, orig)
    orig.chmod(0o444)  # immutable original (FR-DM-004)
    files.write_version(ver_id, df)
    with session_scope() as s:
        ds = Dataset(
            id=ds_id, workspace_id=current_workspace_id(), name=name, original_filename=filename[:255], file_format=fmt,
            size_bytes=size, original_file_ref=orig.name, fingerprint=fingerprint,
            active_version_id=ver_id, load_options=load_options,
        )
        ver = DatasetVersion(
            id=ver_id, dataset_id=ds_id, parent_id=None, version_number=1, label="original",
            schema_=schema_of(df), row_count=len(df), column_count=df.shape[1], storage_ref=f"{ver_id}.parquet",
            fingerprint=files.dataframe_fingerprint(df),
        )
        s.add(ds)
        s.flush()
        s.add(ver)
    return ds, ver


def list_datasets() -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.scalars(select(Dataset).where(Dataset.workspace_id == current_workspace_id()).order_by(Dataset.created_at.desc())).all()
        out = []
        for d in rows:
            item = dataset_dict(d)
            v = s.get(DatasetVersion, d.active_version_id) if d.active_version_id else None
            item["active_version"] = version_dict(v) if v else None
            out.append(item)
        return out


def get_dataset(dataset_id: str) -> Dataset:
    with session_scope() as s:
        d = s.get(Dataset, dataset_id)
        if d is None or d.workspace_id != current_workspace_id():  # workspace authorisation (NFR-SEC-01)
            raise not_found("Dataset", dataset_id)
        return d


def get_version(dataset_id: str, version_id: str | None = None) -> DatasetVersion:
    d = get_dataset(dataset_id)
    vid = version_id or d.active_version_id
    with session_scope() as s:
        v = s.get(DatasetVersion, vid) if vid else None
        if v is None or v.dataset_id != dataset_id:
            raise not_found("DatasetVersion", str(vid))
        return v


def get_version_by_id(version_id: str) -> tuple[Dataset, DatasetVersion]:
    with session_scope() as s:
        v = s.get(DatasetVersion, version_id)
        if v is None:
            raise not_found("DatasetVersion", version_id)
    return get_dataset(v.dataset_id), v


def list_versions(dataset_id: str) -> list[dict[str, Any]]:
    get_dataset(dataset_id)
    with session_scope() as s:
        vs = s.scalars(select(DatasetVersion).where(DatasetVersion.dataset_id == dataset_id).order_by(DatasetVersion.version_number)).all()
        ops = {o.output_version_id: o for o in s.scalars(select(CleaningOperation).where(CleaningOperation.dataset_id == dataset_id)).all()}
        out = []
        for v in vs:
            item = version_dict(v)
            op = ops.get(v.id)
            item["operation"] = {"id": op.id, "method": op.method, "params": op.params, "affected_rows": op.affected_rows} if op else None
            out.append(item)
        return out


def load_df(dataset_id: str, version_id: str | None = None) -> tuple[DatasetVersion, pd.DataFrame]:
    v = get_version(dataset_id, version_id)
    return v, files.read_version(v.id)


def add_version(dataset_id: str, parent: DatasetVersion, df: pd.DataFrame, label: str) -> DatasetVersion:
    ver_id = new_id("dv")
    files.write_version(ver_id, df)
    with session_scope() as s:
        n = len(s.scalars(select(DatasetVersion.id).where(DatasetVersion.dataset_id == dataset_id)).all())
        overrides = {k: v for k, v in (parent.semantic_overrides or {}).items() if k in df.columns}
        ver = DatasetVersion(
            id=ver_id, dataset_id=dataset_id, parent_id=parent.id, version_number=n + 1, label=label[:255],
            schema_=schema_of(df), semantic_overrides=overrides, row_count=len(df), column_count=df.shape[1],
            storage_ref=f"{ver_id}.parquet", fingerprint=files.dataframe_fingerprint(df),
        )
        s.add(ver)
        d = s.get(Dataset, dataset_id)
        assert d is not None
        d.active_version_id = ver_id
    return ver


def set_active_version(dataset_id: str, version_id: str) -> None:
    get_version(dataset_id, version_id)
    with session_scope() as s:
        d = s.get(Dataset, dataset_id)
        assert d is not None
        d.active_version_id = version_id


def set_semantic_overrides(dataset_id: str, version_id: str, overrides: dict[str, str | None]) -> dict[str, str]:
    from ..data_engine.profiling import SEMANTIC_TYPES

    v = get_version(dataset_id, version_id)
    cols = {c["name"] for c in v.schema_}
    current = dict(v.semantic_overrides or {})
    for col, t in overrides.items():
        if col not in cols:
            raise AppError("COLUMN_NOT_FOUND", f"Column '{col}' not found")
        if t is None or t == "":
            current.pop(col, None)
        elif t not in SEMANTIC_TYPES:
            raise AppError("INVALID_SEMANTIC_TYPE", f"Semantic type must be one of {SEMANTIC_TYPES}")
        else:
            current[col] = t
    with session_scope() as s:
        vv = s.get(DatasetVersion, v.id)
        assert vv is not None
        vv.semantic_overrides = current
    return current


def delete_dataset(dataset_id: str, keep_artifacts: bool = True) -> dict[str, Any]:
    """Delete dataset + versions. Charts/experiments are kept (marked orphaned) unless keep_artifacts=False."""
    get_dataset(dataset_id)
    with session_scope() as s:
        vs = s.scalars(select(DatasetVersion).where(DatasetVersion.dataset_id == dataset_id)).all()
        vids = [v.id for v in vs]
        d = s.get(Dataset, dataset_id)
        orig_ref = d.original_file_ref if d else None
        removed_charts = 0
        if not keep_artifacts:
            charts = s.scalars(select(Chart).where(Chart.dataset_version_id.in_(vids))).all()
            for c in charts:
                s.delete(c)
            removed_charts = len(charts)
        for o in s.scalars(select(CleaningOperation).where(CleaningOperation.dataset_id == dataset_id)).all():
            s.delete(o)
        for f in s.scalars(select(FeatureSet).where(FeatureSet.dataset_id == dataset_id)).all():
            s.delete(f)
        for v in vs:
            s.delete(v)
        if d:
            s.delete(d)
    for vid in vids:
        files.version_path(vid).unlink(missing_ok=True)
    if orig_ref:
        p = files.get_settings().originals_dir / orig_ref
        if p.exists():
            p.chmod(0o644)
            p.unlink()
    return {"deleted_versions": len(vids), "removed_charts": removed_charts, "artifacts_kept": keep_artifacts}
