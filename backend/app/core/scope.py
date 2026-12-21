"""Request-scoped workspace context (P0-FR-002).

Until authentication lands (Phase 6) there is one local user, and the active workspace comes from the
`X-Workspace-ID` header (default: `ws_default`). The header only *selects* a workspace; every service
call still checks that the resource it touches belongs to that workspace (see storage/scope.py), so a
client can never reach another workspace's data by guessing IDs.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

DEFAULT_WORKSPACE_ID = "ws_default"
LOCAL_USER_ID = "local"
WORKSPACE_HEADER = "X-Workspace-ID"

_workspace: ContextVar[str] = ContextVar("workspace_id", default=DEFAULT_WORKSPACE_ID)
_user: ContextVar[str] = ContextVar("user_id", default=LOCAL_USER_ID)
_role: ContextVar[str] = ContextVar("role", default="owner")  # without authentication the local user owns everything

ROLE_RANK = {"viewer": 1, "reviewer": 2, "analyst": 3, "admin": 4, "owner": 5}


def current_workspace_id() -> str:
    return _workspace.get()


def current_user_id() -> str:
    return _user.get()


def current_role() -> str:
    return _role.get()


def set_identity(user_id: str, role: str) -> tuple[Token[str], Token[str]]:
    return _user.set(user_id), _role.set(role)


def reset_identity(tokens: tuple[Token[str], Token[str]]) -> None:
    _user.reset(tokens[0])
    _role.reset(tokens[1])


def require_role(minimum: str) -> None:
    from .errors import AppError

    if ROLE_RANK.get(current_role(), 0) < ROLE_RANK[minimum]:
        raise AppError("FORBIDDEN", f"這個動作需要 {minimum} 以上的權限（你目前是 {current_role()}）。", status_code=403)


def set_workspace(ws_id: str) -> Token[str]:
    return _workspace.set(ws_id)


def reset_workspace(token: Token[str]) -> None:
    _workspace.reset(token)


@contextmanager
def use_workspace(ws_id: str, user_id: str | None = None) -> Iterator[None]:
    """Run a block (e.g. a background job or agent thread) inside a workspace scope."""
    t = _workspace.set(ws_id)
    u = _user.set(user_id) if user_id else None
    try:
        yield
    finally:
        _workspace.reset(t)
        if u is not None:
            _user.reset(u)
