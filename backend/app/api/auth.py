"""Phase 6 API — sign-in, first-run setup, invitations, members (spec §58)."""
from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from ..auth import service
from ..core.config import get_settings
from ..core.errors import AppError, not_found
from ..core.responses import ok
from ..core.scope import current_role, current_user_id, current_workspace_id, require_role

router = APIRouter(tags=["auth"])


def _mode(request: Request) -> str:
    return getattr(request.app.state, "auth_mode", "none")


def _set_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(service.COOKIE, token, max_age=get_settings().session_days * 86400, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https", path="/")


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


@router.get("/auth/status")
def status(request: Request) -> dict[str, Any]:
    mode = _mode(request)
    return ok(request, {"auth_mode": mode, "needs_setup": mode == "local" and not service.has_users(),
                        "allow_signup": get_settings().allow_signup, "setup_token_required": bool(get_settings().setup_token), "min_password": service.MIN_PASSWORD})


class Credentials(BaseModel):
    email: str = Field(..., max_length=255)
    password: str = Field(..., max_length=200)
    name: str = Field("", max_length=200)
    setup_token: str | None = Field(None, max_length=200)


@router.post("/auth/register")
def register(request: Request, response: Response, body: Credentials) -> dict[str, Any]:
    """First-run setup: the first account becomes owner of every existing workspace."""
    if _mode(request) != "local":
        raise AppError("AUTH_DISABLED", "帳號功能沒有啟用（ADD_AUTH_MODE=local）。")
    service.rate_limit(f"register:{_ip(request)}")
    expected = get_settings().setup_token
    if expected and not hmac.compare_digest((body.setup_token or "").strip(), expected):
        raise AppError("SETUP_TOKEN_INVALID", "設定碼不正確。請使用部署平台 Secret 中的 ADD_SETUP_TOKEN。", status_code=403)
    u = service.register_first(body.email, body.name, body.password)
    _set_cookie(request, response, service.create_session(u.id, get_settings().session_days, request.headers.get("user-agent", "")))
    return ok(request, {"user": service.user_dict(u)})


@router.post("/auth/signup")
def signup(request: Request, response: Response, body: Credentials) -> dict[str, Any]:
    if _mode(request) != "local" or not get_settings().allow_signup:
        raise AppError("SIGNUP_DISABLED", "目前只能透過邀請加入。", status_code=403)
    service.rate_limit(f"signup:{_ip(request)}")
    u = service.signup(body.email, body.name, body.password)
    _set_cookie(request, response, service.create_session(u.id, get_settings().session_days, request.headers.get("user-agent", "")))
    return ok(request, {"user": service.user_dict(u)})


@router.post("/auth/login")
def login(request: Request, response: Response, body: Credentials) -> dict[str, Any]:
    if _mode(request) != "local":
        raise AppError("AUTH_DISABLED", "帳號功能沒有啟用。")
    u = service.login(body.email, body.password, _ip(request))
    _set_cookie(request, response, service.create_session(u.id, get_settings().session_days, request.headers.get("user-agent", "")))
    return ok(request, {"user": service.user_dict(u)})


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict[str, Any]:
    service.end_session(request.cookies.get(service.COOKIE))
    response.delete_cookie(service.COOKIE, path="/")
    return ok(request, {"logged_out": True})


@router.get("/auth/invitations/{token}")
def invitation(request: Request, token: str) -> dict[str, Any]:
    return ok(request, service.invitation_preview(token))


class AcceptBody(BaseModel):
    token: str = Field(..., max_length=200)
    name: str = Field("", max_length=200)
    password: str = Field(..., max_length=200)


@router.post("/auth/accept-invite")
def accept(request: Request, response: Response, body: AcceptBody) -> dict[str, Any]:
    u = service.accept(body.token, body.name, body.password, _ip(request))
    _set_cookie(request, response, service.create_session(u.id, get_settings().session_days, request.headers.get("user-agent", "")))
    return ok(request, {"user": service.user_dict(u)})


# ---------------------------------------------------------------- members & invitations (admin+)
def _admin(request: Request, ws_id: str) -> None:
    if ws_id != current_workspace_id():
        raise not_found("Workspace", ws_id)
    if _mode(request) == "local":
        require_role("admin")


@router.get("/workspaces/{ws_id}/members")
def members(request: Request, ws_id: str) -> dict[str, Any]:
    if ws_id != current_workspace_id():
        raise not_found("Workspace", ws_id)
    if _mode(request) == "none":
        return ok(request, [{"user_id": "local", "email": "", "name": "Local user", "role": "owner", "joined_at": None}])
    return ok(request, service.members(ws_id))


class RoleBody(BaseModel):
    role: str


@router.patch("/workspaces/{ws_id}/members/{user_id}")
def set_role(request: Request, ws_id: str, user_id: str, body: RoleBody) -> dict[str, Any]:
    _admin(request, ws_id)
    return ok(request, service.set_role(ws_id, current_role(), user_id, body.role))


@router.delete("/workspaces/{ws_id}/members/{user_id}")
def remove(request: Request, ws_id: str, user_id: str) -> dict[str, Any]:
    _admin(request, ws_id)
    return ok(request, service.remove_member(ws_id, current_role(), user_id))


class InviteBody(BaseModel):
    email: str = Field(..., max_length=255)
    role: str = "analyst"


@router.post("/workspaces/{ws_id}/invitations")
def invite(request: Request, ws_id: str, body: InviteBody) -> dict[str, Any]:
    _admin(request, ws_id)
    if _mode(request) != "local":
        raise AppError("AUTH_DISABLED", "邀請成員需要先啟用帳號功能（ADD_AUTH_MODE=local）。")
    return ok(request, service.invite(ws_id, current_user_id(), current_role(), body.email, body.role))


@router.get("/workspaces/{ws_id}/invitations")
def list_invitations(request: Request, ws_id: str) -> dict[str, Any]:
    _admin(request, ws_id)
    return ok(request, service.invitations(ws_id))


@router.delete("/workspaces/{ws_id}/invitations/{invitation_id}")
def revoke(request: Request, ws_id: str, invitation_id: str) -> dict[str, Any]:
    _admin(request, ws_id)
    return ok(request, service.revoke(ws_id, invitation_id))
