"""RQ worker entry point (spec §36): `python -m app.workers.worker [queue ...]`.

Queues: `ml` (train_model, automl_study), `xai` (explain_model), `default` (workflow_run).
docker compose runs `worker-ml` (ml + default) and `worker-xai` (xai); with no arguments one worker takes all three.

RQ forks a work horse per job (memory from one training run is returned to the OS afterwards), enforces the job
timeout, and on SIGTERM finishes the current job before exiting (graceful shutdown). A stale-heartbeat sweep runs
alongside so a job whose work horse was killed does not stay "running" forever.
"""
from __future__ import annotations

import logging
import sys
import threading

QUEUES = ("ml", "xai", "default")
SWEEP_S = 60.0


def load_job_kinds() -> None:
    """Import the modules that register job builders (the API process imports them through its routers)."""
    from ..api import ml  # noqa: F401  train_model
    from ..investigation import workflows  # noqa: F401  workflow_run
    from ..ml import automl, explain  # noqa: F401  automl_study, explain_model


def _sweeper(stop: threading.Event) -> None:
    from .jobs import recover_interrupted_jobs

    log = logging.getLogger("add.worker")
    while not stop.wait(SWEEP_S):
        try:
            n = recover_interrupted_jobs()
            if n:
                log.warning("marked %d job(s) with a stale heartbeat as interrupted", n)
        except Exception:  # noqa: BLE001
            log.exception("stale-job sweep failed")


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from rq import Worker

    from ..storage.db import init_db
    from .jobs import redis_conn

    queues = [q for q in (argv if argv is not None else sys.argv[1:]) if q] or list(QUEUES)
    unknown = set(queues) - set(QUEUES)
    if unknown:
        raise SystemExit(f"unknown queue(s): {', '.join(sorted(unknown))}; choose from {', '.join(QUEUES)}")
    init_db()
    load_job_kinds()
    stop = threading.Event()
    threading.Thread(target=_sweeper, args=(stop,), name="stale-sweep", daemon=True).start()
    try:
        Worker(queues, connection=redis_conn()).work(with_scheduler=False)
    finally:
        stop.set()


if __name__ == "__main__":
    main()
