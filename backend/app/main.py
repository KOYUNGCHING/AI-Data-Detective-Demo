"""FastAPI entrypoint: `uvicorn app.main:app --reload` (from backend/)."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from .api import (
    agent,
    analysis,
    auth,
    automl,
    cleaning,
    code,
    collab,
    dashboards,
    datasets,
    features,
    investigation,
    ml,
    python,
    workflows,
    workspaces,
)
from .auth.middleware import install_security
from .core import responses
from .core.config import get_settings
from .storage.db import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    init_db()
    from .workers.jobs import recover_interrupted_jobs

    recover_interrupted_jobs()
    from .agents.runtime import get_runtime, reset_runtime

    get_runtime().recover()
    yield
    reset_runtime()
    from .workers.jobs import shutdown

    shutdown()


def create_app(auth_mode: str | None = None) -> FastAPI:
    st = get_settings()
    app = FastAPI(title=st.app_name, version="0.6.0", lifespan=lifespan,
                  description="Agentic Data Science & ML Workspace — API v1")
    app.add_middleware(
        CORSMiddleware, allow_origins=st.cors_origins, allow_credentials=True,
        allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Request-ID", "Content-Disposition"],
    )
    app.state.auth_mode = (auth_mode or st.auth_mode or "none").lower()
    install_security(app)  # added first → runs inside the request-id middleware
    responses.install(app)

    api = APIRouter(prefix=st.api_prefix)

    @api.get("/health", tags=["system"])
    def health(request: Request) -> dict[str, Any]:
        from .workers.jobs import queue_status

        return responses.ok(request, {"status": "ok", "version": app.version, "queue": queue_status()})

    @api.get("/config", tags=["system"])
    def public_config(request: Request) -> dict[str, Any]:
        cur = get_settings()
        return responses.ok(request, {"max_upload_mb": cur.max_upload_mb, "sandbox_mode": cur.sandbox_mode, "auth_mode": request.app.state.auth_mode})

    for r in (workspaces.router, datasets.router, cleaning.router, analysis.router, code.router, python.router, features.router, ml.router, agent.router, investigation.router, automl.router, dashboards.router, workflows.router, auth.router, collab.router):
        api.include_router(r)
    app.include_router(api)
    return app


app = create_app()
