"""Phase 6 API — comments on cases / evidence / dashboards / reports / experiments, and the audit log (spec §56–§57)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..core.errors import AppError
from ..core.responses import new_id, ok
from ..core.scope import ROLE_RANK, current_role, current_user_id, current_workspace_id, require_role
from ..storage import db
from ..storage.db import AuditEvent, Comment, User, session_scope, utcnow
from ..storage.scope import get_scoped

router = APIRouter(tags=["collaboration"])
RESOURCES = {"case": db.Case, "evidence": db.EvidenceItem, "dashboard": db.Dashboard, "dashboard_widget": db.DashboardWidget,
             "report": db.Report, "experiment": db.Experiment, "workflow": db.Workflow}


def _names(s: Any, ids: set[str]) -> dict[str, str]:
    rows = s.scalars(select(User).where(User.id.in_(ids))).all() if ids else []
    return {u.id: u.name or u.email for u in rows}


def comment_dict(c: Comment, names: dict[str, str]) -> dict[str, Any]:
    return {"id": c.id, "resource_type": c.resource_type, "resource_id": c.resource_id, "parent_id": c.parent_id, "body": c.body,
            "author_id": c.author_id, "author": names.get(c.author_id, "本機使用者" if c.author_id == "local" else c.author_id),
            "resolved": bool(c.resolved), "created_at": c.created_at.isoformat(), "updated_at": c.updated_at.isoformat(),
            "can_edit": c.author_id == current_user_id() or ROLE_RANK.get(current_role(), 0) >= ROLE_RANK["admin"]}


class CommentBody(BaseModel):
    resource_type: str
    resource_id: str = Field(..., max_length=40)
    body: str = Field(..., min_length=1, max_length=5000)
    parent_id: str | None = None


@router.post("/comments")
def create(request: Request, body: CommentBody) -> dict[str, Any]:
    require_role("reviewer")
    model = RESOURCES.get(body.resource_type)
    if model is None:
        raise AppError("INVALID_RESOURCE", f"resource_type must be one of {', '.join(RESOURCES)}")
    with session_scope() as s:
        get_scoped(s, model, body.resource_id, body.resource_type)
        if body.parent_id:
            p = get_scoped(s, Comment, body.parent_id, "Comment")
            if p.resource_id != body.resource_id:
                raise AppError("INVALID_PARENT", "Reply must be on the same resource")
        c = Comment(id=new_id("cmt"), workspace_id=current_workspace_id(), resource_type=body.resource_type, resource_id=body.resource_id,
                    parent_id=body.parent_id, body=body.body.strip(), author_id=current_user_id())
        s.add(c)
        s.flush()
        return ok(request, comment_dict(c, _names(s, {c.author_id})))


@router.get("/comments")
def list_comments(request: Request, resource_type: str, resource_id: str) -> dict[str, Any]:
    model = RESOURCES.get(resource_type)
    if model is None:
        raise AppError("INVALID_RESOURCE", f"resource_type must be one of {', '.join(RESOURCES)}")
    with session_scope() as s:
        get_scoped(s, model, resource_id, resource_type)
        rows = s.scalars(select(Comment).where(Comment.workspace_id == current_workspace_id(), Comment.resource_type == resource_type,
                                               Comment.resource_id == resource_id).order_by(Comment.created_at)).all()
        names = _names(s, {c.author_id for c in rows})
        return ok(request, [comment_dict(c, names) for c in rows])


class CommentPatch(BaseModel):
    body: str | None = Field(None, min_length=1, max_length=5000)
    resolved: bool | None = None


@router.patch("/comments/{cid}")
def update(request: Request, cid: str, body: CommentPatch) -> dict[str, Any]:
    require_role("reviewer")
    with session_scope() as s:
        c = get_scoped(s, Comment, cid, "Comment")
        if body.body is not None:
            if c.author_id != current_user_id():
                raise AppError("FORBIDDEN", "只能修改自己的留言。", status_code=403)
            c.body = body.body.strip()
        if body.resolved is not None:
            c.resolved = int(body.resolved)
        c.updated_at = utcnow()
        return ok(request, comment_dict(c, _names(s, {c.author_id})))


@router.delete("/comments/{cid}")
def delete(request: Request, cid: str) -> dict[str, Any]:
    require_role("reviewer")
    with session_scope() as s:
        c = get_scoped(s, Comment, cid, "Comment")
        if c.author_id != current_user_id() and ROLE_RANK.get(current_role(), 0) < ROLE_RANK["admin"]:
            raise AppError("FORBIDDEN", "只能刪除自己的留言（admin 可以刪除任何留言）。", status_code=403)
        s.delete(c)
    return ok(request, {"deleted": cid})


@router.get("/audit-events")
def audit(request: Request, limit: int = 200, actor_id: str | None = None) -> dict[str, Any]:
    require_role("admin")
    with session_scope() as s:
        q = select(AuditEvent).where(AuditEvent.workspace_id == current_workspace_id()).order_by(AuditEvent.id.desc()).limit(min(limit, 1000))
        if actor_id:
            q = q.where(AuditEvent.actor_id == actor_id)
        rows = s.scalars(q).all()
        names = _names(s, {r.actor_id for r in rows})
        return ok(request, [{"id": r.id, "actor_id": r.actor_id, "actor": names.get(r.actor_id, r.actor_id), "action": r.action,
                             "resource_type": r.resource_type, "resource_id": r.resource_id, "status_code": r.status_code,
                             "request_id": r.request_id, "ip": r.ip, "created_at": r.created_at.isoformat()} for r in rows])
