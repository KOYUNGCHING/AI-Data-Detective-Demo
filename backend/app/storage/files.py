"""File storage for originals (immutable), dataset versions (Parquet) and artifacts.

All paths are generated server-side from IDs; user-supplied filenames are never
used to build a path (prevents path traversal — NFR-SEC-08).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pandas as pd

from ..core.config import get_settings


def original_path(dataset_id: str, ext: str) -> Path:
    safe_ext = ext.lower().lstrip(".")
    if safe_ext not in {"csv", "xlsx", "parquet", "tsv", "txt"}:
        safe_ext = "bin"
    return get_settings().originals_dir / f"{dataset_id}.{safe_ext}"


def version_path(version_id: str) -> Path:
    return get_settings().versions_dir / f"{version_id}.parquet"


def artifact_path(artifact_id: str, ext: str) -> Path:
    return get_settings().artifacts_dir / f"{artifact_id}.{ext}"


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def dataframe_fingerprint(df: pd.DataFrame) -> str:
    """Content fingerprint of a DataFrame (schema + values)."""
    h = hashlib.sha256()
    h.update("|".join(f"{c}:{t}" for c, t in df.dtypes.astype(str).items()).encode())
    h.update(pd.util.hash_pandas_object(df, index=False).values.tobytes())
    return "sha256:" + h.hexdigest()


def write_version(version_id: str, df: pd.DataFrame) -> Path:
    path = version_path(version_id)
    if path.exists():
        raise FileExistsError("dataset versions are immutable")
    df.to_parquet(path, index=False)
    return path


def read_version(version_id: str, columns: list[str] | None = None) -> pd.DataFrame:
    return pd.read_parquet(version_path(version_id), columns=columns)
