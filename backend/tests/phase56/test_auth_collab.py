"""Phase 6: accounts, RBAC, invitations, comments and audit log (spec §59 security acceptance)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

API = "/api/v1"
H = {"X-Requested-With": "add-ui"}
PW = "correct horse battery"


@pytest.fixture(scope="module")
def app(client):  # type: ignore[no-untyped-def]  # `client` first: it sets up the data dir and DB
    from app.main import create_app

    return create_app(auth_mode="local")


def new(app):  # type: ignore[no-untyped-def]
    return TestClient(app)  # no lifespan: the session client already initialised the DB


def _ok(r):  # type: ignore[no-untyped-def]
    assert r.status_code == 200, r.text
    return r.json()["data"]


@pytest.fixture(scope="module")
def owner(app):  # type: ignore[no-untyped-def]
    c = new(app)
    st = _ok(c.get(f"{API}/auth/status"))
    assert st["auth_mode"] == "local" and st["needs_setup"]
    assert c.get(f"{API}/datasets").status_code == 401
    assert c.post(f"{API}/auth/register", json={"email": "o@x.tw", "password": PW}).status_code == 403  # no CSRF header
    assert c.post(f"{API}/auth/register", json={"email": "o@x.tw", "password": "short"}, headers=H).json()["error"]["code"] == "WEAK_PASSWORD"
    from app.core.config import get_settings

    get_settings().setup_token = "setup-code-123"  # public deployments (docs/DEPLOY_ORACLE.md)
    try:
        assert _ok(c.get(f"{API}/auth/status"))["setup_token_required"]
        bad = c.post(f"{API}/auth/register", json={"email": "O@X.tw", "password": PW, "setup_token": "guess"}, headers=H)
        assert bad.status_code == 403 and bad.json()["error"]["code"] == "SETUP_TOKEN_INVALID"
        assert _ok(c.get(f"{API}/auth/status"))["needs_setup"]  # nothing was created
        _ok(c.post(f"{API}/auth/register", json={"email": "O@X.tw", "name": "Owner", "password": PW, "setup_token": "setup-code-123"}, headers=H))
    finally:
        get_settings().setup_token = ""
    assert "add_session" in c.cookies
    assert c.post(f"{API}/auth/register", json={"email": "z@x.tw", "password": PW}, headers=H).status_code == 409  # only once
    return c


def _invite(owner, email: str, role: str) -> str:  # type: ignore[no-untyped-def]
    return _ok(owner.post(f"{API}/workspaces/ws_default/invitations", json={"email": email, "role": role}, headers=H))["token"]


def _join(app, token: str, name: str):  # type: ignore[no-untyped-def]
    c = new(app)
    prev = _ok(c.get(f"{API}/auth/invitations/{token}"))
    assert not prev["account_exists"]
    _ok(c.post(f"{API}/auth/accept-invite", json={"token": token, "name": name, "password": PW}, headers=H))
    return c


def test_owner_claims_existing_workspaces(owner) -> None:  # type: ignore[no-untyped-def]
    me = _ok(owner.get(f"{API}/me"))
    assert me["role"] == "owner" and me["user"]["email"] == "o@x.tw" and me["auth_mode"] == "local"
    assert any(w["id"] == "ws_default" for w in _ok(owner.get(f"{API}/workspaces")))
    assert _ok(owner.get(f"{API}/datasets")) is not None


def test_roles_are_enforced(app, owner) -> None:  # type: ignore[no-untyped-def]
    viewer = _join(app, _invite(owner, "v@x.tw", "viewer"), "Viewer")
    reviewer = _join(app, _invite(owner, "r@x.tw", "reviewer"), "Reviewer")
    analyst = _join(app, _invite(owner, "a@x.tw", "analyst"), "Analyst")
    assert _ok(viewer.get(f"{API}/me"))["role"] == "viewer"
    assert viewer.get(f"{API}/datasets").status_code == 200
    r = viewer.post(f"{API}/cases", json={"title": "nope"}, headers=H)
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"
    case = _ok(analyst.post(f"{API}/cases", json={"title": "team case"}, headers=H))
    assert reviewer.post(f"{API}/cases", json={"title": "x"}, headers=H).status_code == 403
    # comments: reviewer+ may write, viewer may read
    cm = _ok(reviewer.post(f"{API}/comments", json={"resource_type": "case", "resource_id": case["id"], "body": "請補上效果量"}, headers=H))
    assert cm["author"] == "Reviewer"
    assert viewer.post(f"{API}/comments", json={"resource_type": "case", "resource_id": case["id"], "body": "x"}, headers=H).status_code == 403
    reply = _ok(analyst.post(f"{API}/comments", json={"resource_type": "case", "resource_id": case["id"], "body": "已補", "parent_id": cm["id"]}, headers=H))
    assert reply["parent_id"] == cm["id"]
    assert analyst.patch(f"{API}/comments/{cm['id']}", json={"body": "改別人的"}, headers=H).status_code == 403
    assert _ok(analyst.patch(f"{API}/comments/{cm['id']}", json={"resolved": True}, headers=H))["resolved"]
    assert len(_ok(viewer.get(f"{API}/comments", params={"resource_type": "case", "resource_id": case["id"]}))) == 2
    # admin-only endpoints
    assert analyst.get(f"{API}/audit-events").status_code == 403
    assert analyst.post(f"{API}/workspaces/ws_default/invitations", json={"email": "q@x.tw", "role": "viewer"}, headers=H).status_code == 403
    events = _ok(owner.get(f"{API}/audit-events"))
    assert any(e["action"] == "POST /cases" and e["actor"] == "Analyst" for e in events)
    assert all("password" not in str(e) for e in events)


def test_membership_removal_is_immediate_and_last_owner_protected(app, owner) -> None:  # type: ignore[no-untyped-def]
    temp = _join(app, _invite(owner, "t@x.tw", "analyst"), "Temp")
    assert temp.get(f"{API}/datasets").status_code == 200
    uid = _ok(temp.get(f"{API}/me"))["user"]["id"]
    _ok(owner.delete(f"{API}/workspaces/ws_default/members/{uid}", headers=H))
    r = temp.get(f"{API}/datasets", headers={"X-Workspace-ID": "ws_default"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "WORKSPACE_NOT_FOUND"
    oid = _ok(owner.get(f"{API}/me"))["user"]["id"]
    r = owner.patch(f"{API}/workspaces/ws_default/members/{oid}", json={"role": "analyst"}, headers=H)
    assert r.status_code == 409 and r.json()["error"]["code"] == "LAST_OWNER"


def test_invitation_single_use_and_revoke(app, owner) -> None:  # type: ignore[no-untyped-def]
    tok = _invite(owner, "s@x.tw", "viewer")
    _join(app, tok, "Single")
    assert new(app).post(f"{API}/auth/accept-invite", json={"token": tok, "password": PW}, headers=H).json()["error"]["code"] == "INVALID_INVITATION"
    inv = _ok(owner.post(f"{API}/workspaces/ws_default/invitations", json={"email": "rv@x.tw", "role": "viewer"}, headers=H))
    _ok(owner.delete(f"{API}/workspaces/ws_default/invitations/{inv['id']}", headers=H))
    assert new(app).get(f"{API}/auth/invitations/{inv['token']}").status_code == 400
    assert any(i["status"] == "revoked" for i in _ok(owner.get(f"{API}/workspaces/ws_default/invitations")))


def test_login_logout_and_rate_limit(app, owner) -> None:  # type: ignore[no-untyped-def]
    c = new(app)
    assert c.post(f"{API}/auth/login", json={"email": "o@x.tw", "password": "wrong password!"}, headers=H).status_code == 401
    _ok(c.post(f"{API}/auth/login", json={"email": "o@x.tw", "password": PW}, headers=H))
    assert c.get(f"{API}/datasets").status_code == 200
    _ok(c.post(f"{API}/auth/logout", headers=H))
    assert c.get(f"{API}/datasets").status_code == 401
    codes = [new(app).post(f"{API}/auth/login", json={"email": "brute@x.tw", "password": "x" * 12}, headers=H).status_code for _ in range(12)]
    assert codes[-1] == 429


def test_cross_workspace_isolation(app, owner) -> None:  # type: ignore[no-untyped-def]
    other = _join(app, _invite(owner, "iso@x.tw", "analyst"), "Iso")
    ws = _ok(other.post(f"{API}/workspaces", json={"name": "Iso private"}, headers=H))["id"]
    assert owner.get(f"{API}/datasets", headers={"X-Workspace-ID": ws}).status_code == 404  # owner of ws_default, not a member here
    assert ws not in [w["id"] for w in _ok(owner.get(f"{API}/workspaces"))]


def test_none_mode_unchanged(client) -> None:  # type: ignore[no-untyped-def]
    me = _ok(client.get(f"{API}/me"))
    assert me["auth_mode"] == "none" and me["role"] == "owner"
    assert client.post(f"{API}/cases", json={"title": "still works without login"}).status_code == 200
