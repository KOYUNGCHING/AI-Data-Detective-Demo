"""P0-FR-002/003/004: workspace scope, artifact store and the job contract."""
from __future__ import annotations

import io
import time
from pathlib import Path

import pandas as pd
import pytest

from app.core.errors import AppError
from app.core.scope import use_workspace
from app.storage.artifacts import LocalArtifactStore, artifact_key, validate_key

API = "/api/v1"


def _upload(client, name: str, headers: dict | None = None) -> str:  # type: ignore[no-untyped-def]
    df = pd.DataFrame({"a": [1, 2, 3, 4], "b": ["x", "y", "x", "z"]})
    r = client.post(f"{API}/datasets", files={"file": (name, io.BytesIO(df.to_csv(index=False).encode()), "text/csv")},
                    headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()["data"]["dataset"]["id"]


@pytest.fixture(scope="module")
def other_ws(client) -> str:  # type: ignore[no-untyped-def]
    r = client.post(f"{API}/workspaces", json={"name": "Scope test"})
    return r.json()["data"]["id"]


def test_unknown_workspace_header_is_rejected(client) -> None:  # type: ignore[no-untyped-def]
    r = client.get(f"{API}/datasets", headers={"X-Workspace-ID": "ws_nope"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "WORKSPACE_NOT_FOUND"
    assert r.json()["request_id"].startswith("req_")


def test_dataset_is_invisible_from_another_workspace(client, other_ws) -> None:  # type: ignore[no-untyped-def]
    ds = _upload(client, "scope_default.csv")
    h = {"X-Workspace-ID": other_ws}
    for path in (f"/datasets/{ds}", f"/datasets/{ds}/preview", f"/datasets/{ds}/profile", f"/datasets/{ds}/versions"):
        r = client.get(API + path, headers=h)
        assert r.status_code == 404, path
        assert r.json()["error"]["code"] == "NOT_FOUND"  # same answer as a non-existent ID
    assert ds not in [d["id"] for d in client.get(f"{API}/datasets", headers=h).json()["data"]]
    r = client.post(f"{API}/sql/execute", json={"dataset_id": ds, "query": "select 1"}, headers=h)
    assert r.status_code == 404
    # and the other way round
    ds2 = _upload(client, "scope_other.csv", h)
    assert client.get(f"{API}/datasets/{ds2}").status_code == 404
    assert client.get(f"{API}/datasets/{ds2}", headers=h).status_code == 200


def test_lists_are_filtered_by_workspace(client, other_ws) -> None:  # type: ignore[no-untyped-def]
    h = {"X-Workspace-ID": other_ws}
    default_ids = {d["id"] for d in client.get(f"{API}/datasets").json()["data"]}
    other_ids = {d["id"] for d in client.get(f"{API}/datasets", headers=h).json()["data"]}
    assert default_ids and other_ids and not (default_ids & other_ids)
    exps = client.get(f"{API}/experiments", headers=h).json()["data"]
    assert all(e["dataset_id"] in other_ids for e in exps)
    for path in ("/analysis-runs", "/sql/history", "/python/history", "/python/scripts", "/conversations"):
        assert client.get(API + path, headers=h).status_code == 200, path


def test_workspaces_api(client, other_ws) -> None:  # type: ignore[no-untyped-def]
    ids = [w["id"] for w in client.get(f"{API}/workspaces").json()["data"]]
    assert "ws_default" in ids and other_ws in ids
    me = client.get(f"{API}/me", headers={"X-Workspace-ID": other_ws}).json()["data"]
    assert me["workspace_id"] == other_ws


# ---------------------------------------------------------------- artifacts
@pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "a//b", "a/../../b", "", "a/", ".hidden"])
def test_artifact_keys_are_validated(bad: str) -> None:
    with pytest.raises(AppError):
        validate_key(bad)


def test_local_artifact_store_roundtrip(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path)
    key = artifact_key("reports", "rep_1", "html", workspace_id="ws_a")
    assert key == "ws_a/reports/rep_1.html"
    ref = store.put(b"<h1>hi</h1>", key, "text/html")
    assert ref.size == 11 and ref.checksum.startswith("sha256:") and store.checksum(key) == ref.checksum
    with store.get(ref) as f:
        assert f.read() == b"<h1>hi</h1>"
    (tmp_path / "exp_legacy.joblib").write_bytes(b"old")  # pre-v0.5 flat key keeps working
    assert store.exists("exp_legacy.joblib")
    store.delete(key)
    assert not store.exists(key)
    assert store.signed_url(key) is None


# ---------------------------------------------------------------- jobs
def _wait_job(job_id: str, timeout: float = 20) -> dict:
    from app.workers import jobs

    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get_job(job_id)
        if j["status"] in ("completed", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job timed out")


def test_job_contract_retry_results_and_usage(client) -> None:  # type: ignore[no-untyped-def]
    from app.workers import jobs

    calls = {"n": 0}

    def flaky(ctx: jobs.JobContext) -> None:
        calls["n"] += 1
        ctx.progress(0.5, "half way", stage="working")
        if calls["n"] == 1:
            raise RuntimeError("transient")
        ctx.add_result("dataset_version", "dv_123")

    j = _wait_job(jobs.submit("test_flaky", "ref_1", flaky, max_retries=1))
    assert j["status"] == "completed" and j["retry_count"] == 1 and j["progress"] == 1.0
    assert j["stage"] == "working" and j["result_refs"] == [{"kind": "dataset_version", "id": "dv_123"}]
    assert j["workspace_id"] == "ws_default" and j["requested_by"] == "local"
    assert "wall_s" in j["resource_usage"] and j["heartbeat_at"]


def test_job_app_error_is_final_with_code(client) -> None:  # type: ignore[no-untyped-def]
    from app.workers import jobs

    def bad(ctx: jobs.JobContext) -> None:
        raise AppError("BAD_INPUT", "nope")

    j = _wait_job(jobs.submit("test_bad", "ref_2", bad, max_retries=3))
    assert j["status"] == "failed" and j["error_code"] == "BAD_INPUT" and j["retry_count"] == 0


def test_job_cancel_uses_durable_flag(client) -> None:  # type: ignore[no-untyped-def]
    from app.storage.db import Job, session_scope
    from app.workers import jobs

    def slow(ctx: jobs.JobContext) -> None:
        for _ in range(400):
            ctx.check_cancelled()
            time.sleep(0.01)

    job_id = jobs.submit("test_slow", "ref_3", slow)
    jobs._cancel_flags.pop(job_id, None)  # simulate a different process: only the DB flag is left
    time.sleep(0.1)
    with session_scope() as s:
        s.get(Job, job_id).cancel_requested = 1  # type: ignore[union-attr]
    j = _wait_job(job_id)
    assert j["status"] == "cancelled" and j["error_code"] == "CANCELLED"


def test_job_is_scoped_to_its_workspace(client, other_ws) -> None:  # type: ignore[no-untyped-def]
    from app.workers import jobs

    with use_workspace(other_ws):
        job_id = jobs.submit("test_scoped", "ref_4", lambda ctx: None)
        assert _wait_job(job_id)["workspace_id"] == other_ws
    assert client.get(f"{API}/jobs/{job_id}").status_code == 404
    assert client.get(f"{API}/jobs/{job_id}", headers={"X-Workspace-ID": other_ws}).status_code == 200
