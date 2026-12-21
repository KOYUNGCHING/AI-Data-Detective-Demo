"""Artifact storage abstraction (P0-FR-003).

Model bundles, rendered reports and other large outputs go through an `ArtifactStore` so that moving from
the local disk to an S3-compatible object store (Phase 7) is a configuration change, not a refactor.

* Keys are server-generated, relative, and validated (no `..`, no absolute paths, safe characters only).
* New keys are prefixed with the workspace (`ws_x/models/exp_y.joblib`); authorization still happens in the
  service layer — the prefix is for organisation and lifecycle rules, never a security boundary.
* Keys written before v0.5 (flat names such as `exp_y.joblib`) stay readable.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

from ..core.config import get_settings
from ..core.errors import AppError
from ..core.scope import current_workspace_id

_KEY_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,250}$")


@dataclass(frozen=True)
class ArtifactRef:
    key: str
    size: int
    checksum: str
    content_type: str
    store: str = "local"

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def validate_key(key: str) -> str:
    if not _KEY_RE.match(key) or ".." in key.split("/") or "//" in key or key.endswith("/"):
        raise AppError("INVALID_ARTIFACT_KEY", "Artifact key is not allowed", status_code=400, recoverable=False)
    return key


def artifact_key(kind: str, ident: str, ext: str, workspace_id: str | None = None) -> str:
    ws = workspace_id or current_workspace_id()
    return validate_key(f"{ws}/{kind}/{ident}.{ext.lstrip('.')}")


class ArtifactStore(ABC):
    name = "abstract"

    @abstractmethod
    def put(self, stream: BinaryIO | bytes, key: str, content_type: str = "application/octet-stream") -> ArtifactRef: ...

    @abstractmethod
    def get(self, ref: ArtifactRef | str) -> BinaryIO: ...

    @abstractmethod
    def delete(self, ref: ArtifactRef | str) -> None: ...

    @abstractmethod
    def exists(self, ref: ArtifactRef | str) -> bool: ...

    def signed_url(self, ref: ArtifactRef | str, expires_in: int = 300) -> str | None:  # noqa: ARG002
        """Direct download URL, if the backend supports one. Local storage serves files through the API."""
        return None

    def local_path(self, ref: ArtifactRef | str) -> Path | None:
        """A filesystem path for libraries that need one (joblib, parquet), or None for remote stores."""
        return None

    def checksum(self, ref: ArtifactRef | str) -> str:
        h = hashlib.sha256()
        with self.get(ref) as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return "sha256:" + h.hexdigest()


def _key(ref: ArtifactRef | str) -> str:
    return validate_key(ref.key if isinstance(ref, ArtifactRef) else ref)


class LocalArtifactStore(ArtifactStore):
    name = "local"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _path(self, ref: ArtifactRef | str) -> Path:
        p = (self.root / _key(ref)).resolve()
        if self.root not in p.parents:
            raise AppError("INVALID_ARTIFACT_KEY", "Artifact key is not allowed", status_code=400, recoverable=False)
        return p

    def put(self, stream: BinaryIO | bytes, key: str, content_type: str = "application/octet-stream") -> ArtifactRef:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        h, size = hashlib.sha256(), 0
        src = io.BytesIO(stream) if isinstance(stream, bytes) else stream
        with tmp.open("wb") as out:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                out.write(chunk)
                h.update(chunk)
                size += len(chunk)
        os.replace(tmp, path)  # atomic: readers never see a half-written artifact
        return ArtifactRef(key=key, size=size, checksum="sha256:" + h.hexdigest(), content_type=content_type, store=self.name)

    def get(self, ref: ArtifactRef | str) -> BinaryIO:
        path = self._path(ref)
        if not path.is_file():
            raise AppError("ARTIFACT_NOT_FOUND", "Artifact not found", status_code=404)
        return path.open("rb")

    def delete(self, ref: ArtifactRef | str) -> None:
        path = self._path(ref)
        if path.is_file():
            path.unlink()

    def exists(self, ref: ArtifactRef | str) -> bool:
        return self._path(ref).is_file()

    def local_path(self, ref: ArtifactRef | str) -> Path:
        return self._path(ref)

    def reserve_path(self, key: str) -> Path:
        """Path to write directly (e.g. joblib.dump); call `ref_for()` afterwards."""
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def ref_for(self, key: str, content_type: str = "application/octet-stream") -> ArtifactRef:
        p = self._path(key)
        return ArtifactRef(key=key, size=p.stat().st_size, checksum=self.checksum(key), content_type=content_type, store=self.name)


class S3CompatibleArtifactStore(ArtifactStore):  # pragma: no cover — enabled in Phase 7
    name = "s3"

    def __init__(self) -> None:
        raise AppError("ARTIFACT_STORE_UNAVAILABLE",
                       "ADD_ARTIFACT_STORE=s3 is planned for the cloud deployment (Phase 7); use 'local' for now.",
                       status_code=500, recoverable=False)

    put = get = delete = exists = None  # type: ignore[assignment]


@lru_cache
def get_artifact_store() -> ArtifactStore:
    kind = os.environ.get("ADD_ARTIFACT_STORE", "local").lower()
    if kind == "s3":
        return S3CompatibleArtifactStore()
    return LocalArtifactStore(get_settings().artifacts_dir)
