"""M01/M02 — Dataset management & profiling endpoints."""
from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..core.config import get_settings
from ..core.errors import AppError
from ..core.responses import ok
from ..data_engine import loader
from ..data_engine.profiling import profile_dataframe
from ..data_engine.utils import df_to_records, is_numeric, to_jsonable
from ..storage import datasets as svc

router = APIRouter(prefix="/datasets", tags=["datasets"])


async def _save_upload(file: UploadFile) -> Path:
    """Stream the upload to a temp file in 1 MB chunks (never holds the whole file in memory)."""
    st = get_settings()
    limit = st.max_upload_mb * 1024 * 1024  # 0 = unlimited
    st.tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=st.tmp_dir, prefix="upload-")
    path = Path(name)
    total = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(1 << 20):
                total += len(chunk)
                if limit and total > limit:
                    raise AppError("FILE_TOO_LARGE", f"File exceeds the {st.max_upload_mb} MB limit (ADD_MAX_UPLOAD_MB)", status_code=413)
                out.write(chunk)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


@router.post("")
async def upload_dataset(
    request: Request,
    file: UploadFile = File(...),
    name: str | None = Form(None),
    encoding: str | None = Form(None),
    delimiter: str | None = Form(None),
    sheet_name: str | None = Form(None),
    header_row: int = Form(0),
    missing_tokens: str | None = Form(None, description="Comma-separated tokens treated as missing, e.g. 'N/A,-'"),
) -> dict[str, Any]:
    filename = file.filename or "upload.csv"
    tmp = await _save_upload(file)
    try:
        fmt = loader.detect_format(filename, loader.read_head(tmp, 8192))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    opts = loader.LoadOptions(
        encoding=encoding or None,
        delimiter=(delimiter.replace("\\t", "\t") if delimiter else None),
        sheet_name=sheet_name or None,
        header_row=header_row,
        missing_tokens=[t.strip() for t in (missing_tokens or "").split(",") if t.strip()],
    )
    try:
        df, resolved = await run_in_threadpool(loader.load_source, tmp, fmt, opts)
        ds, ver = await run_in_threadpool(svc.create_dataset, name or filename, filename, fmt, tmp, df, resolved)
    finally:
        tmp.unlink(missing_ok=True)  # already moved on success
    return ok(request, {"dataset": svc.dataset_dict(ds), "version": svc.version_dict(ver)})


@router.post("/inspect")
async def inspect_file(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    """Pre-upload helper: list Excel sheets / sniff CSV settings without saving anything."""
    filename = file.filename or "upload.csv"
    tmp = await _save_upload(file)
    try:
        head = loader.read_head(tmp)
        fmt = loader.detect_format(filename, head[:8192])
        info: dict[str, Any] = {"format": fmt, "size_bytes": tmp.stat().st_size}
        if fmt == "xlsx":
            info["sheets"] = loader.list_sheets(tmp)
        elif fmt == "csv":
            sample, enc = loader._decode_sample(head, None)
            info["encoding"] = enc
            info["delimiter"] = loader._sniff_delimiter(sample)
            info["head"] = sample.splitlines()[:5]
        return ok(request, info)
    finally:
        tmp.unlink(missing_ok=True)


@router.get("")
def list_datasets(request: Request) -> dict[str, Any]:
    return ok(request, svc.list_datasets())


@router.get("/{dataset_id}")
def get_dataset(request: Request, dataset_id: str) -> dict[str, Any]:
    d = svc.get_dataset(dataset_id)
    item = svc.dataset_dict(d)
    item["active_version"] = svc.version_dict(svc.get_version(dataset_id))
    return ok(request, item)


@router.delete("/{dataset_id}")
def delete_dataset(request: Request, dataset_id: str, keep_artifacts: bool = True) -> dict[str, Any]:
    return ok(request, svc.delete_dataset(dataset_id, keep_artifacts))


@router.get("/{dataset_id}/versions")
def list_versions(request: Request, dataset_id: str) -> dict[str, Any]:
    return ok(request, svc.list_versions(dataset_id))


class ActiveVersionBody(BaseModel):
    version_id: str


@router.post("/{dataset_id}/active-version")
def set_active(request: Request, dataset_id: str, body: ActiveVersionBody) -> dict[str, Any]:
    svc.set_active_version(dataset_id, body.version_id)
    return ok(request, {"active_version_id": body.version_id})


@router.get("/{dataset_id}/preview")
def preview(
    request: Request,
    dataset_id: str,
    version_id: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1),
    sort_by: str | None = None,
    sort_desc: bool = False,
    search: str | None = Query(None, description="Case-insensitive substring search across all columns"),
    filter_column: str | None = None,
    filter_value: str | None = None,
    columns: str | None = Query(None, description="Comma-separated column subset (column search)"),
) -> dict[str, Any]:
    page_size = min(page_size, get_settings().preview_page_size_max)
    v, df = svc.load_df(dataset_id, version_id)
    if columns:
        keep = [c for c in columns.split(",") if c in df.columns]
        if keep:
            df = df[keep]
    if filter_column and filter_value is not None:
        if filter_column not in df.columns:
            raise AppError("COLUMN_NOT_FOUND", f"Column '{filter_column}' not found")
        col = df[filter_column]
        if is_numeric(col):
            try:
                df = df[col == float(filter_value)]
            except ValueError:
                df = df.iloc[0:0]
        else:
            df = df[col.astype("string").str.contains(filter_value, case=False, regex=False, na=False)]
    if search:
        mask = pd.Series(False, index=df.index)
        for c in df.columns:
            mask |= df[c].astype("string").str.contains(search, case=False, regex=False, na=False)
        df = df[mask]
    if sort_by:
        if sort_by not in df.columns:
            raise AppError("COLUMN_NOT_FOUND", f"Column '{sort_by}' not found")
        df = df.sort_values(sort_by, ascending=not sort_desc, kind="stable", na_position="last")
    total = len(df)
    start = (page - 1) * page_size
    page_df = df.iloc[start : start + page_size]
    return ok(request, {
        "version_id": v.id,
        "columns": [{"name": str(c), "dtype": str(t)} for c, t in page_df.dtypes.items()],
        "rows": df_to_records(page_df),
        "page": page,
        "page_size": page_size,
        "total_rows": total,
        "total_pages": (total + page_size - 1) // page_size,
    })


@router.get("/{dataset_id}/profile")
def profile(request: Request, dataset_id: str, version_id: str | None = None) -> dict[str, Any]:
    v, df = svc.load_df(dataset_id, version_id)
    prof = profile_dataframe(df, v.semantic_overrides)
    prof["version_id"] = v.id
    prof["dataset_id"] = dataset_id
    return ok(request, to_jsonable(prof))


class SemanticOverrideBody(BaseModel):
    version_id: str | None = None
    overrides: dict[str, str | None]


@router.patch("/{dataset_id}/semantic-types")
def override_semantic(request: Request, dataset_id: str, body: SemanticOverrideBody) -> dict[str, Any]:
    v = svc.get_version(dataset_id, body.version_id)
    return ok(request, {"version_id": v.id, "semantic_overrides": svc.set_semantic_overrides(dataset_id, v.id, body.overrides)})


@router.get("/{dataset_id}/export")
def export(dataset_id: str, version_id: str | None = None, format: Literal["csv", "parquet", "xlsx"] = "csv") -> StreamingResponse:
    d = svc.get_dataset(dataset_id)
    v, df = svc.load_df(dataset_id, version_id)
    buf = io.BytesIO()
    if format == "csv":
        buf.write(df.to_csv(index=False).encode("utf-8-sig"))
        media = "text/csv"
    elif format == "parquet":
        df.to_parquet(buf, index=False)
        media = "application/octet-stream"
    else:
        if len(df) > 1_048_575:
            raise AppError("TOO_MANY_ROWS", "Excel supports at most 1,048,576 rows; export CSV or Parquet instead")
        out = df.copy()
        for c in out.columns:  # Excel cannot store tz-aware datetimes
            if isinstance(out[c].dtype, pd.DatetimeTZDtype):
                out[c] = out[c].dt.tz_localize(None)
        out.to_excel(buf, index=False, engine="openpyxl")
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    buf.seek(0)
    stem = svc.view_name_for(d.name) if hasattr(svc, "view_name_for") else "dataset"
    filename = f"{stem}_v{v.version_number}.{format}"
    return StreamingResponse(buf, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
