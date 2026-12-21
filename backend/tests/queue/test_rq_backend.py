"""Phase 3 (spec §36): jobs run through Redis + RQ — enqueue in the API, execute in a worker, quota, cancel, recovery.

Uses fakeredis and RQ's SimpleWorker in burst mode, so no Redis server or extra process is needed.
"""
from __future__ import annotations

import io
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

fakeredis = pytest.importorskip("fakeredis")
rq = pytest.importorskip("rq")

API = "/api/v1"


@pytest.fixture()
def rq_mode(client, monkeypatch):  # type: ignore[no-untyped-def]
    from app.core.config import get_settings
    from app.workers import jobs

    conn = fakeredis.FakeStrictRedis()
    monkeypatch.setattr(get_settings(), "queue_backend", "rq")
    monkeypatch.setattr(jobs, "_test_conn", conn)
    yield conn


@pytest.fixture(scope="module")
def ds(client) -> str:  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(3)
    n = 160
    x = rng.normal(size=n)
    df = pd.DataFrame({"x": x.round(3), "z": rng.normal(size=n).round(3), "y": (2 * x + rng.normal(0, 0.3, n)).round(3)})
    r = client.post(f"{API}/datasets", files={"file": ("rq.csv", io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}).json()
    return r["data"]["dataset"]["id"]


def _exp(client, ds: str) -> str:  # type: ignore[no-untyped-def]
    e = client.post(f"{API}/experiments", json={"dataset_id": ds, "task_type": "regression", "target": "y", "features": ["x", "z"],
                                                 "model_id": "linear_regression"}).json()
    assert e["success"], e
    return e["data"]["id"]


def _work(conn, *queues: str) -> None:  # type: ignore[no-untyped-def]
    from rq import Queue, SimpleWorker

    SimpleWorker([Queue(q, connection=conn) for q in (queues or ("ml",))], connection=conn).work(burst=True)


def test_train_runs_in_worker(client, ds, rq_mode) -> None:  # type: ignore[no-untyped-def]
    exp_id = _exp(client, ds)
    run = client.post(f"{API}/experiments/{exp_id}/run").json()["data"]
    job = client.get(f"{API}/jobs/{run['job_id']}").json()["data"]
    assert job["status"] == "queued" and job["resource_usage"]["backend"] == "rq"
    assert client.get(f"{API}/experiments/{exp_id}").json()["data"]["status"] == "queued"  # nothing runs until a worker takes it
    q = client.get(f"{API}/health").json()["data"]["queue"]
    assert q["backend"] == "rq" and q["redis"] == "ok" and q["queued"]["ml"] == 1
    _work(rq_mode)
    job = client.get(f"{API}/jobs/{run['job_id']}").json()["data"]
    assert job["status"] == "completed", job
    assert job["heartbeat_at"] and job["resource_usage"]["wall_s"] >= 0
    exp = client.get(f"{API}/experiments/{exp_id}").json()["data"]
    assert exp["status"] == "completed" and exp["metrics"]


def test_quota_per_workspace(client, ds, rq_mode, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "max_jobs_per_workspace", 1)
    a, b = _exp(client, ds), _exp(client, ds)
    assert client.post(f"{API}/experiments/{a}/run").json()["success"]
    r = client.post(f"{API}/experiments/{b}/run")
    assert r.status_code == 429 and r.json()["error"]["code"] == "JOB_QUOTA_EXCEEDED"
    assert client.get(f"{API}/experiments/{b}").json()["data"]["status"] != "queued"  # a refused run leaves no half-queued record
    _work(rq_mode)
    assert client.post(f"{API}/experiments/{b}/run").json()["success"]  # room again once the first finished
    _work(rq_mode)


def test_cancel_while_queued_is_respected_by_worker(client, ds, rq_mode) -> None:  # type: ignore[no-untyped-def]
    exp_id = _exp(client, ds)
    job_id = client.post(f"{API}/experiments/{exp_id}/run").json()["data"]["job_id"]
    assert client.post(f"{API}/jobs/{job_id}/cancel").json()["data"]["status"] == "cancelled"
    _work(rq_mode)
    assert client.get(f"{API}/jobs/{job_id}").json()["data"]["status"] == "cancelled"
    assert client.get(f"{API}/experiments/{exp_id}").json()["data"]["status"] == "cancelled"


def test_stale_running_job_is_recovered(client, rq_mode) -> None:  # type: ignore[no-untyped-def]
    from app.core.responses import new_id
    from app.storage.db import Job, session_scope, utcnow
    from app.workers.jobs import recover_interrupted_jobs

    fresh, stale = new_id("job"), new_id("job")
    with session_scope() as s:
        s.add(Job(id=fresh, kind="train_model", ref_id="x", status="running", workspace_id="ws_default", heartbeat_at=utcnow(), logs=[]))
        s.add(Job(id=stale, kind="train_model", ref_id="x", status="running", workspace_id="ws_default",
                  heartbeat_at=utcnow() - timedelta(hours=1), logs=[]))
    assert recover_interrupted_jobs() >= 1
    with session_scope() as s:
        assert s.get(Job, stale).error_code == "INTERRUPTED"
        assert s.get(Job, fresh).status == "running"  # a live worker's job is left alone
        s.get(Job, fresh).status = "failed"


def test_redis_down_fails_fast(client, ds, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings
    from app.workers import jobs

    monkeypatch.setattr(get_settings(), "queue_backend", "rq")
    monkeypatch.setattr(get_settings(), "redis_url", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(jobs, "_test_conn", None)
    exp_id = _exp(client, ds)
    r = client.post(f"{API}/experiments/{exp_id}/run")
    assert r.status_code == 503 and r.json()["error"]["code"] == "QUEUE_UNAVAILABLE"
    assert client.get(f"{API}/experiments/{exp_id}").json()["data"]["status"] == "failed"  # not stuck in "queued"
    assert client.get(f"{API}/health").json()["data"]["queue"]["redis"].startswith("unavailable")


def test_worker_registers_every_long_job_kind() -> None:
    from app.workers import jobs, worker

    worker.load_job_kinds()
    assert {k: q for k, (_, q) in jobs._BUILDERS.items()} == {
        "train_model": "ml", "automl_study": "ml", "explain_model": "xai", "workflow_run": "default"}
    with pytest.raises(SystemExit):
        worker.main(["gpu"])


def test_explanation_runs_on_xai_queue(client, ds, rq_mode) -> None:  # type: ignore[no-untyped-def]
    pytest.importorskip("shap")
    exp_id = _exp(client, ds)
    client.post(f"{API}/experiments/{exp_id}/run")
    _work(rq_mode, "ml")
    x = client.post(f"{API}/experiments/{exp_id}/explanations", json={"sample_size": 40, "background_size": 20}).json()
    assert x["success"], x
    _work(rq_mode, "ml")  # nothing for the ml worker: explanations go to the xai queue
    assert client.get(f"{API}/explanations/{x['data']['id']}").json()["data"]["status"] == "queued"
    _work(rq_mode, "xai")
    assert client.get(f"{API}/explanations/{x['data']['id']}").json()["data"]["status"] == "completed"
