"""Accounts and sessions (ADR 0011).

* `ADD_AUTH_MODE=none` (default): one local user who owns every workspace — the behaviour before Phase 6.
* `ADD_AUTH_MODE=local`: email + password accounts. Passwords are hashed with scrypt (stdlib, salted,
  memory-hard); sessions are random tokens in an HttpOnly, SameSite=Lax cookie — only their SHA-256 is stored.
  The first account to register becomes owner of every existing workspace; later accounts join by invitation
  (or self sign-up into their own new workspace when ADD_ALLOW_SIGNUP=1).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from ..core.errors import AppError
from ..core.responses import new_id
from ..core.scope import ROLE_RANK
from ..storage.db import Invitation, Membership, User, UserSession, Workspace, session_scope, utcnow

COOKIE = "add_session"
ROLES = tuple(ROLE_RANK)
MIN_PASSWORD = 10
_N, _R, _P = 2 ** 14, 8, 1
_attempts: dict[str, list[float]] = {}
_lock = threading.Lock()


# ---------------------------------------------------------------- passwords
def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, h = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(got, base64.b64decode(h))
    except Exception:  # noqa: BLE001
        return False


def _check_password(pw: str) -> None:
    if len(pw) < MIN_PASSWORD:
        raise AppError("WEAK_PASSWORD", f"密碼至少要 {MIN_PASSWORD} 個字元。")


def rate_limit(key: str, limit: int = 10, window_s: float = 300) -> None:
    now = time.monotonic()
    with _lock:
        hits = [t for t in _attempts.get(key, []) if now - t < window_s]
        if len(hits) >= limit:
            raise AppError("TOO_MANY_ATTEMPTS", "嘗試次數太多，請稍後再試。", status_code=429)
        hits.append(now)
        _attempts[key] = hits


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------- users & sessions
def user_dict(u: User) -> dict[str, Any]:
    return {"id": u.id, "email": u.email, "name": u.name, "is_active": bool(u.is_active), "created_at": u.created_at.isoformat(),
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


def has_users() -> bool:
    with session_scope() as s:
        return bool(s.scalar(select(func.count()).select_from(User)))


def _norm_email(email: str) -> str:
    e = email.strip().lower()
    if "@" not in e or len(e) > 255:
        raise AppError("INVALID_EMAIL", "請輸入有效的 email。")
    return e


def create_user(email: str, name: str, password: str) -> User:
    email = _norm_email(email)
    _check_password(password)
    with session_scope() as s:
        if s.scalars(select(User).where(User.email == email)).first():
            raise AppError("EMAIL_TAKEN", "這個 email 已經有帳號了，請直接登入。", status_code=409)
        u = User(id=new_id("usr"), email=email, name=name.strip()[:200] or email.split("@")[0], password_hash=hash_password(password))
        s.add(u)
        s.flush()
        return u


def register_first(email: str, name: str, password: str) -> User:
    """The very first account owns every existing workspace (it claims the data made before accounts existed)."""
    if has_users():
        raise AppError("SETUP_DONE", "系統已經有帳號了；新成員請用邀請連結加入。", status_code=409)
    u = create_user(email, name, password)
    with session_scope() as s:
        for w in s.scalars(select(Workspace)).all():
            s.add(Membership(workspace_id=w.id, user_id=u.id, role="owner"))
            w.owner_id = u.id
    return u


def signup(email: str, name: str, password: str) -> User:
    u = create_user(email, name, password)
    with session_scope() as s:
        wid = new_id("ws")
        s.add(Workspace(id=wid, name=f"{u.name} 的工作區", owner_id=u.id, settings={}))
        s.add(Membership(workspace_id=wid, user_id=u.id, role="owner"))
    return u


def login(email: str, password: str, ip: str) -> User:
    email = email.strip().lower()
    rate_limit(f"login:{ip}:{email}")
    with session_scope() as s:
        u = s.scalars(select(User).where(User.email == email)).first()
        if u is None or not u.is_active or not verify_password(password, u.password_hash):
            raise AppError("INVALID_CREDENTIALS", "email 或密碼不正確。", status_code=401)
        u.last_login_at = utcnow()
        return u


def create_session(user_id: str, days: int, user_agent: str = "") -> str:
    token = secrets.token_urlsafe(32)
    with session_scope() as s:
        s.add(UserSession(id=_token_hash(token), user_id=user_id, expires_at=utcnow() + timedelta(days=days), user_agent=user_agent[:300]))
    return token


def user_for_token(token: str | None) -> User | None:
    if not token:
        return None
    with session_scope() as s:
        ss = s.get(UserSession, _token_hash(token))
        if ss is None or ss.expires_at < utcnow():
            return None
        u = s.get(User, ss.user_id)
        return u if u is not None and u.is_active else None


def end_session(token: str | None) -> None:
    if not token:
        return
    with session_scope() as s:
        ss = s.get(UserSession, _token_hash(token))
        if ss:
            s.delete(ss)


# ---------------------------------------------------------------- membership
def role_in(user_id: str, workspace_id: str) -> str | None:
    with session_scope() as s:
        m = s.get(Membership, (workspace_id, user_id))
        return m.role if m else None


def memberships(user_id: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(select(Membership, Workspace).join(Workspace, Workspace.id == Membership.workspace_id)
                         .where(Membership.user_id == user_id).order_by(Workspace.created_at)).all()
        return [{"workspace_id": w.id, "name": w.name, "role": m.role} for m, w in rows]


def members(workspace_id: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(select(Membership, User).join(User, User.id == Membership.user_id).where(Membership.workspace_id == workspace_id)
                         .order_by(Membership.created_at)).all()
        return [{"user_id": u.id, "email": u.email, "name": u.name, "role": m.role, "joined_at": m.created_at.isoformat()} for m, u in rows]


def _owners(s: Any, workspace_id: str) -> int:
    return int(s.scalar(select(func.count()).select_from(Membership).where(Membership.workspace_id == workspace_id, Membership.role == "owner")) or 0)


def set_role(workspace_id: str, actor_role: str, user_id: str, role: str) -> dict[str, Any]:
    if role not in ROLES:
        raise AppError("INVALID_ROLE", f"role must be one of {', '.join(ROLES)}")
    if role == "owner" and actor_role != "owner":
        raise AppError("FORBIDDEN", "只有 owner 可以指定新的 owner。", status_code=403)
    with session_scope() as s:
        m = s.get(Membership, (workspace_id, user_id))
        if m is None:
            raise AppError("NOT_FOUND", "這位成員不在工作區中", status_code=404)
        if m.role == "owner" and actor_role != "owner":
            raise AppError("FORBIDDEN", "只有 owner 可以變更 owner 的角色。", status_code=403)
        if m.role == "owner" and role != "owner" and _owners(s, workspace_id) <= 1:
            raise AppError("LAST_OWNER", "工作區至少要有一位 owner。", status_code=409)
        m.role = role
    return {"user_id": user_id, "role": role}


def remove_member(workspace_id: str, actor_role: str, user_id: str) -> dict[str, Any]:
    with session_scope() as s:
        m = s.get(Membership, (workspace_id, user_id))
        if m is None:
            raise AppError("NOT_FOUND", "這位成員不在工作區中", status_code=404)
        if m.role == "owner" and actor_role != "owner":
            raise AppError("FORBIDDEN", "只有 owner 可以移除 owner。", status_code=403)
        if m.role == "owner" and _owners(s, workspace_id) <= 1:
            raise AppError("LAST_OWNER", "不能移除最後一位 owner。", status_code=409)
        s.delete(m)
    return {"removed": user_id}


# ---------------------------------------------------------------- invitations
def invite(workspace_id: str, actor_id: str, actor_role: str, email: str, role: str, days: int = 7) -> dict[str, Any]:
    email = _norm_email(email)
    if role not in ROLES or role == "owner":
        raise AppError("INVALID_ROLE", "邀請的角色必須是 admin、analyst、reviewer 或 viewer。")
    if role == "admin" and actor_role != "owner":
        raise AppError("FORBIDDEN", "只有 owner 可以邀請 admin。", status_code=403)
    token = secrets.token_urlsafe(32)
    iid = new_id("inv")
    with session_scope() as s:
        s.add(Invitation(id=iid, workspace_id=workspace_id, email=email, role=role, token_hash=_token_hash(token), invited_by=actor_id,
                         expires_at=utcnow() + timedelta(days=days)))
    return {"id": iid, "email": email, "role": role, "token": token, "expires_in_days": days,
            "note": "這個連結只會顯示一次，請直接傳給對方；它只能使用一次，7 天後失效。"}


def invitations(workspace_id: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.scalars(select(Invitation).where(Invitation.workspace_id == workspace_id).order_by(Invitation.created_at.desc())).all()
        now = utcnow()
        return [{"id": i.id, "email": i.email, "role": i.role, "created_at": i.created_at.isoformat(), "expires_at": i.expires_at.isoformat(),
                 "status": "accepted" if i.accepted_at else "revoked" if i.revoked_at else "expired" if i.expires_at < now else "pending"} for i in rows]


def revoke(workspace_id: str, invitation_id: str) -> dict[str, Any]:
    with session_scope() as s:
        i = s.get(Invitation, invitation_id)
        if i is None or i.workspace_id != workspace_id:
            raise AppError("NOT_FOUND", "找不到這個邀請", status_code=404)
        if i.accepted_at:
            raise AppError("ALREADY_ACCEPTED", "這個邀請已經被接受了；請改成移除成員。", status_code=409)
        i.revoked_at = utcnow()
    return {"revoked": invitation_id}


def _valid_invitation(s: Any, token: str) -> Invitation:
    i = s.scalars(select(Invitation).where(Invitation.token_hash == _token_hash(token))).first()
    if i is None or i.revoked_at or i.accepted_at or i.expires_at < utcnow():
        raise AppError("INVALID_INVITATION", "這個邀請連結無效、已使用或已過期。", status_code=400)
    return i


def invitation_preview(token: str) -> dict[str, Any]:
    with session_scope() as s:
        i = _valid_invitation(s, token)
        w = s.get(Workspace, i.workspace_id)
        exists = s.scalars(select(User).where(User.email == i.email)).first() is not None
        return {"email": i.email, "role": i.role, "workspace": w.name if w else i.workspace_id, "account_exists": exists}


def accept(token: str, name: str, password: str, ip: str) -> User:
    rate_limit(f"invite:{ip}")
    with session_scope() as s:
        i = _valid_invitation(s, token)
        email, ws, role, iid = i.email, i.workspace_id, i.role, i.id
        existing = s.scalars(select(User).where(User.email == email)).first()
        existing_id, existing_hash = (existing.id, existing.password_hash) if existing else (None, None)
    if existing_id:
        if not verify_password(password, existing_hash or ""):
            raise AppError("INVALID_CREDENTIALS", "這個 email 已有帳號，請輸入該帳號的密碼來接受邀請。", status_code=401)
        uid = existing_id
    else:
        uid = create_user(email, name, password).id
    with session_scope() as s:
        i = s.get(Invitation, iid)
        assert i is not None
        if i.accepted_at:  # double-submit race: single use
            raise AppError("INVALID_INVITATION", "這個邀請已經被使用。", status_code=400)
        i.accepted_at = utcnow()
        if s.get(Membership, (ws, uid)) is None:
            s.add(Membership(workspace_id=ws, user_id=uid, role=role))
        u = s.get(User, uid)
        assert u is not None
        return u
