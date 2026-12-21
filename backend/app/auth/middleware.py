"""Request security (P0-FR-002 + Phase 6): who is calling, which workspace, what role, and the audit trail.

* `none` mode: the local user (owner) — the workspace comes from X-Workspace-ID / ?workspace_id=.
* `local` mode: a valid session cookie is required (except public auth routes); the selected workspace must be
  one the user is a member of (otherwise 404, the same answer as a missing workspace); writes need analyst+
  (comments: reviewer+; members / invitations: admin+); unsafe requests must carry X-Requested-With
  (a header cross-site forms cannot set — CSRF protection on top of SameSite=Lax cookies).
* Every unsafe request is written to the audit log (actor, workspace, action, resource, status, request id,
  IP, user agent — never request bodies, passwords or tokens).
"""
from __future__ import annotations

import re

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..core import responses
from ..core.config import get_settings
from ..core.scope import (
    DEFAULT_WORKSPACE_ID,
    LOCAL_USER_ID,
    ROLE_RANK,
    WORKSPACE_HEADER,
    reset_identity,
    reset_workspace,
    set_identity,
    set_workspace,
)
from ..storage.db import AuditEvent, session_scope, workspace_exists
from . import service

PUBLIC = {"/health", "/config", "/auth/status", "/auth/login", "/auth/register", "/auth/signup", "/auth/accept-invite", "/auth/logout"}
ACCOUNT_LEVEL = ("/me", "/auth/", "/workspaces")
SAFE = {"GET", "HEAD", "OPTIONS"}
_ID = re.compile(r"/[a-z]+_[0-9a-f]{8,}")


def _err(request: Request, status: int, code: str, msg: str) -> JSONResponse:
    return JSONResponse(status_code=status, content=responses._error_body(request, code, msg, True, None))


def _needed_role(rel: str) -> str:
    if re.match(r"^/workspaces/[^/]+/(members|invitations)", rel):
        return "admin"
    if rel.startswith("/comments"):
        return "reviewer"
    return "analyst"


def _audit(ws: str, actor: str, request: Request, rel: str, status: int) -> None:
    parts = rel.strip("/").split("/")
    with session_scope() as s:
        s.add(AuditEvent(workspace_id=ws or "-", actor_id=actor, action=f"{request.method} {_ID.sub('/{id}', rel)}"[:80],
                         resource_type=parts[0][:40] if parts else "", resource_id=(parts[1] if len(parts) > 1 else "")[:80], status_code=status,
                         summary={"path": rel[:200]}, request_id=responses.request_id(request),
                         ip=(request.client.host if request.client else "")[:60], user_agent=request.headers.get("user-agent", "")[:300]))


def install_security(app: FastAPI) -> None:
    prefix = get_settings().api_prefix

    @app.middleware("http")
    async def security(request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        if not path.startswith(prefix):
            return await call_next(request)
        rel = path[len(prefix):] or "/"
        mode = getattr(request.app.state, "auth_mode", "none")
        requested = (request.headers.get(WORKSPACE_HEADER, "") or request.query_params.get("workspace_id", "")).strip()
        unsafe = request.method not in SAFE
        actor, role, ws = LOCAL_USER_ID, "owner", requested or DEFAULT_WORKSPACE_ID

        if mode == "none":
            if ws != DEFAULT_WORKSPACE_ID and not await run_in_threadpool(workspace_exists, ws):
                return _err(request, 404, "WORKSPACE_NOT_FOUND", f"Workspace '{ws}' not found")
        else:
            public = rel in PUBLIC or rel.startswith("/assets/") or rel.startswith("/auth/invitations/")
            if unsafe and not request.headers.get("X-Requested-With"):
                return _err(request, 403, "CSRF_CHECK_FAILED", "Missing X-Requested-With header")
            user = await run_in_threadpool(service.user_for_token, request.cookies.get(service.COOKIE))
            if user is None and not public:
                return _err(request, 401, "AUTH_REQUIRED", "請先登入。")
            ws = ""
            if user is not None:
                actor = user.id
                ms = await run_in_threadpool(service.memberships, user.id)
                if requested:
                    m = next((x for x in ms if x["workspace_id"] == requested), None)
                    if m is None:
                        return _err(request, 404, "WORKSPACE_NOT_FOUND", f"Workspace '{requested}' not found")
                    ws, role = m["workspace_id"], m["role"]
                elif ms:
                    m = next((x for x in ms if x["workspace_id"] == DEFAULT_WORKSPACE_ID), ms[0])
                    ws, role = m["workspace_id"], m["role"]
                account = rel.startswith(ACCOUNT_LEVEL) and not re.match(r"^/workspaces/[^/]+/", rel)
                if not ws and not account and not public:
                    return _err(request, 403, "NO_WORKSPACE", "你還不是任何工作區的成員，請請管理員邀請你。")
                if unsafe and not account and ROLE_RANK.get(role, 0) < ROLE_RANK[_needed_role(rel)]:
                    return _err(request, 403, "FORBIDDEN", f"這個動作需要 {_needed_role(rel)} 以上的權限（你目前是 {role}）。")
                if unsafe and re.match(r"^/workspaces/[^/]+/(members|invitations)", rel) and ROLE_RANK.get(role, 0) < ROLE_RANK["admin"]:
                    return _err(request, 403, "FORBIDDEN", "管理成員需要 admin 以上的權限。")
            else:
                role = "viewer"
            ws = ws or DEFAULT_WORKSPACE_ID
        wtok, itok = set_workspace(ws), set_identity(actor, role)
        try:
            response = await call_next(request)
        finally:
            reset_workspace(wtok)
            reset_identity(itok)
        if unsafe and rel not in ("/auth/status",):
            try:
                await run_in_threadpool(_audit, ws, actor, request, rel, response.status_code)
            except Exception:  # noqa: BLE001 — auditing must never break the request
                pass
        return response
