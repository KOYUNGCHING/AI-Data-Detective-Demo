"""sandbox-runner: a tiny HTTP service that runs jobs with the local harness.

Deployed as its own container on an internal-only network (no egress), read-only root FS,
non-root user, pids/memory caps — see infrastructure/compose.yaml. It never sees the
metadata DB or any secrets; it only receives code + one Parquet file per request.

    uvicorn app.sandbox.service:app --host 0.0.0.0 --port 8100
"""
from __future__ import annotations

import io
import json
import threading
from typing import Any

import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, UploadFile

from .runner import SandboxLimits, run_local, serialize_for_transport

app = FastAPI(title="AI Data Detective sandbox-runner", docs_url=None, redoc_url=None, openapi_url=None)
_slots = threading.BoundedSemaphore(2)
MAX_INPUT = 300 * 1024 * 1024
CAPS = SandboxLimits(timeout_s=120, memory_mb=4096, cpu_seconds=120, max_file_mb=500)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/run")
def run(code: str = Form(...), limits: str = Form("{}"), data: UploadFile = File(...)) -> dict[str, Any]:
    raw = data.file.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise HTTPException(413, "input too large")
    req = json.loads(limits or "{}")
    lim = SandboxLimits()
    for k in ("timeout_s", "memory_mb", "cpu_seconds", "max_file_mb", "max_stdout", "max_rows", "max_outputs", "max_figure_bytes", "max_saved"):
        if k in req:
            cap = getattr(CAPS, k)
            setattr(lim, k, type(cap)(min(float(req[k]), float(cap))))  # the runner enforces its own ceilings
    if not _slots.acquire(timeout=5):
        raise HTTPException(429, "sandbox busy")
    try:
        return serialize_for_transport(run_local(code, pd.read_parquet(io.BytesIO(raw)), lim))
    finally:
        _slots.release()
