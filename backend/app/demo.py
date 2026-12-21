"""Northflank demo entrypoint: API and the built Vue SPA in one process/container."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .core.config import get_settings
from .main import create_app


settings = get_settings()
if settings.auth_mode == "local" and not settings.setup_token:
    raise RuntimeError(
        "ADD_SETUP_TOKEN is required for the public demo. "
        "Set it as a Northflank secret before deploying."
    )

dist = Path(os.environ.get("ADD_FRONTEND_DIST", "/app/frontend-dist")).resolve()
index = dist / "index.html"
if not index.is_file():
    raise RuntimeError(f"Frontend build not found at {index}")

app = create_app()
assets = dist / "assets"
if assets.is_dir():
    app.mount("/assets", StaticFiles(directory=assets), name="frontend-assets")


@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str) -> FileResponse:
    """Serve real static files when present and otherwise fall back to the Vue router."""
    if path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")
    candidate = (dist / path).resolve()
    if candidate.is_relative_to(dist) and candidate.is_file():
        return FileResponse(candidate)
    return FileResponse(index)
