"""Workspaces and the current user (P0-FR-002). Membership and roles arrive with authentication (Phase 6);
until then the single local user can see every workspace and picks one with the X-Workspace-ID header."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from ..core.errors import not_found
from ..core.responses import new_id, ok
from ..core.scope import WORKSPACE_HEADER, current_role, current_user_id, current_workspace_id
from ..storage.db import Dataset, Membership, Workspace, session_scope

router = APIRouter(tags=["workspaces"])


def ws_dict(w: Workspace, datasets: int = 0) -> dict[str, Any]:
    return {"id": w.id, "name": w.name, "owner_id": w.owner_id, "settings": w.settings or {},
            "created_at": w.created_at.isoformat(), "dataset_count": datasets}


def _local(request: Request) -> bool:
    return getattr(request.app.state, "auth_mode", "none") == "local"


@router.get("/me")
def me(request: Request) -> dict[str, Any]:
    if _local(request):
        from ..auth import service
        from ..storage.db import User

        with session_scope() as s:
            u = s.get(User, current_user_id())
            user = service.user_dict(u) if u else None
        return ok(request, {"user": user, "auth_mode": "local", "workspace_id": current_workspace_id(), "role": current_role(),
                            "memberships": service.memberships(current_user_id()), "workspace_header": WORKSPACE_HEADER})
    return ok(request, {"user": {"id": current_user_id(), "name": "Local user", "email": ""}, "auth_mode": "none",
                        "workspace_id": current_workspace_id(), "role": current_role(), "workspace_header": WORKSPACE_HEADER})


@router.get("/workspaces")
def list_workspaces(request: Request) -> dict[str, Any]:
    with session_scope() as s:
        counts = dict(s.execute(select(Dataset.workspace_id, func.count()).group_by(Dataset.workspace_id)).all())
        q = select(Workspace).order_by(Workspace.created_at)
        if _local(request):  # only workspaces the user belongs to
            q = q.join(Membership, Membership.workspace_id == Workspace.id).where(Membership.user_id == current_user_id())
        return ok(request, [ws_dict(w, counts.get(w.id, 0)) for w in s.scalars(q).all()])


class WorkspaceCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)


@router.post("/workspaces")
def create_workspace(request: Request, body: WorkspaceCreate) -> dict[str, Any]:
    with session_scope() as s:
        w = Workspace(id=new_id("ws"), name=body.name.strip(), owner_id=current_user_id(), settings={})
        s.add(w)
        s.flush()
        if _local(request):
            s.add(Membership(workspace_id=w.id, user_id=current_user_id(), role="owner"))
        return ok(request, ws_dict(w))


@router.get("/workspaces/{ws_id}")
def get_workspace(request: Request, ws_id: str) -> dict[str, Any]:
    with session_scope() as s:
        w = s.get(Workspace, ws_id)
        if w is None or (_local(request) and s.get(Membership, (ws_id, current_user_id())) is None):
            raise not_found("Workspace", ws_id)
        return ok(request, ws_dict(w))
