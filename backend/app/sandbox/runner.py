"""Runs user Python in a separate, resource-limited process (SRS §14, NFR-SEC-03).

Backends
--------
* ``local``  — spawns ``python -I harness.py`` on this machine. Kernel-enforced limits: address
  space, CPU seconds, file size, open files, wall-clock timeout (process-group kill) and, where
  the kernel allows unprivileged user namespaces, a private network namespace with no interfaces.
  Clean environment (no secrets), temp working dir. Intended for local single-user development.
* ``remote`` — POSTs the job to the ``sandbox-runner`` container (infrastructure/compose.yaml),
  which runs the same harness inside a network-less, read-only, non-root container. Use this
  for any shared / deployed setup.

Everything coming back from the child is treated as untrusted input and re-validated here.
"""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from ..core.errors import AppError
from ..core.palette import SERIES

HARNESS = Path(__file__).with_name("harness.py")
MAX_RESULT_BYTES = 25 * 1024 * 1024


@dataclass
class SandboxLimits:
    timeout_s: float = 30.0
    memory_mb: int = 2048
    cpu_seconds: int = 30
    max_file_mb: int = 200
    max_stdout: int = 100_000
    max_rows: int = 200
    max_outputs: int = 20
    max_figure_bytes: int = 5_000_000
    max_saved: int = 3

    def child_config(self) -> dict[str, Any]:
        return {
            "memory_mb": self.memory_mb, "cpu_seconds": self.cpu_seconds, "max_file_mb": self.max_file_mb,
            "max_stdout": self.max_stdout, "max_rows": self.max_rows, "max_outputs": self.max_outputs,
            "max_figure_bytes": self.max_figure_bytes, "max_saved": self.max_saved, "colorway": SERIES,
        }


@dataclass
class SandboxResult:
    status: str  # completed | failed | timeout | killed
    stdout: str = ""
    stderr: str = ""
    stdout_truncated: bool = False
    outputs: list[dict[str, Any]] = field(default_factory=list)
    saved: list[tuple[str, pd.DataFrame]] = field(default_factory=list)
    error: dict[str, Any] | None = None
    elapsed_ms: float = 0.0
    isolation: dict[str, Any] = field(default_factory=dict)


def _child_env(job_dir: str) -> dict[str, str]:
    # Explicit allowlist: nothing from the API process environment (DB URLs, API keys…) leaks in.
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": job_dir,
        "TMPDIR": job_dir,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "MPLCONFIGDIR": job_dir,
    }
    for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        env[k] = "1"
    return env


def _validate(raw: dict[str, Any], job_dir: Path, limits: SandboxLimits) -> SandboxResult:
    """Re-check the child's (untrusted) result."""
    status = raw.get("status") if raw.get("status") in ("completed", "failed") else "failed"
    outputs = []
    for o in (raw.get("outputs") or [])[: limits.max_outputs + 1]:
        if not isinstance(o, dict) or o.get("type") not in ("dataframe", "plotly", "text", "notice"):
            continue
        outputs.append(o)
    saved: list[tuple[str, pd.DataFrame]] = []
    for s in (raw.get("saved") or [])[: limits.max_saved]:
        fname = str(s.get("file", ""))
        if not fname.startswith("saved_") or "/" in fname or ".." in fname:
            continue
        p = job_dir / fname
        if p.is_file() and p.stat().st_size <= limits.max_file_mb * 1024 * 1024:
            try:
                saved.append((str(s.get("name", "result"))[:60], pd.read_parquet(p)))
            except Exception:  # noqa: BLE001 — corrupt output from user code
                continue
    err = raw.get("error")
    if err is not None and not isinstance(err, dict):
        err = {"type": "Error", "message": str(err)[:2000], "traceback": []}
    return SandboxResult(
        status=status, stdout=str(raw.get("stdout", ""))[: limits.max_stdout], stderr=str(raw.get("stderr", ""))[: limits.max_stdout],
        stdout_truncated=bool(raw.get("stdout_truncated")), outputs=outputs, saved=saved, error=err,
        isolation=raw.get("isolation") if isinstance(raw.get("isolation"), dict) else {},
    )


def run_local(code: str, df: pd.DataFrame, limits: SandboxLimits) -> SandboxResult:
    job = Path(tempfile.mkdtemp(prefix="add-sbx-"))
    try:
        os.chmod(job, 0o700)
        (job / "code.py").write_text(code, encoding="utf-8")
        (job / "config.json").write_text(json.dumps(limits.child_config()), encoding="utf-8")
        df.to_parquet(job / "input.parquet", index=False)
        started = time.perf_counter()
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(HARNESS), str(job)],
            cwd=job, env=_child_env(str(job)), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True, close_fds=True,
        )
        try:
            _, err_bytes = proc.communicate(timeout=limits.timeout_s)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            return SandboxResult(status="timeout", elapsed_ms=(time.perf_counter() - started) * 1000, error={
                "type": "TimeoutError", "message": f"Execution exceeded the {limits.timeout_s:g}s time limit and was stopped.", "traceback": []})
        finally:
            _kill_group(proc)  # also reaps anything the child may have left behind
        elapsed = (time.perf_counter() - started) * 1000
        result_file = job / "result.json"
        if not result_file.exists() or result_file.stat().st_size > MAX_RESULT_BYTES:
            return SandboxResult(status="killed", elapsed_ms=elapsed, error=_crash_error(proc.returncode, err_bytes, limits))
        try:
            raw = json.loads(result_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return SandboxResult(status="killed", elapsed_ms=elapsed, error={"type": "SandboxError", "message": "The sandbox produced an unreadable result.", "traceback": []})
        res = _validate(raw, job, limits)
        res.elapsed_ms = elapsed
        res.isolation = {**res.isolation, "backend": "local-process"}
        return res
    finally:
        shutil.rmtree(job, ignore_errors=True)


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def _crash_error(rc: int | None, stderr: bytes, limits: SandboxLimits) -> dict[str, Any]:
    tail = stderr.decode("utf-8", "replace")[-600:]
    if rc is not None and rc < 0 and -rc in (signal.SIGXCPU, signal.SIGKILL):
        msg = f"Execution stopped: CPU time limit ({limits.cpu_seconds}s) exceeded."
    elif "MemoryError" in tail or "Cannot allocate memory" in tail or "std::bad_alloc" in tail:
        msg = f"Execution stopped: memory limit ({limits.memory_mb} MB) exceeded."
    else:
        msg = "The sandbox process exited unexpectedly."
    return {"type": "SandboxError", "message": msg, "traceback": []}


# ---------------------------------------------------------------- remote (sandbox-runner container)
def run_remote(url: str, code: str, df: pd.DataFrame, limits: SandboxLimits) -> SandboxResult:
    import httpx

    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    try:
        r = httpx.post(
            f"{url.rstrip('/')}/run",
            data={"code": code, "limits": json.dumps(limits.child_config() | {"timeout_s": limits.timeout_s})},
            files={"data": ("input.parquet", buf.getvalue(), "application/octet-stream")},
            timeout=limits.timeout_s + 15,
        )
    except httpx.HTTPError as e:
        raise AppError("SANDBOX_UNAVAILABLE", "The Python sandbox service is not reachable.", status_code=503) from e
    if r.status_code != 200:
        raise AppError("SANDBOX_UNAVAILABLE", f"The Python sandbox service returned HTTP {r.status_code}.", status_code=503)
    body = r.json()
    saved = []
    for s in (body.get("saved") or [])[: limits.max_saved]:
        try:
            saved.append((str(s["name"])[:60], pd.read_parquet(io.BytesIO(base64.b64decode(s["parquet_b64"])))))
        except Exception:  # noqa: BLE001
            continue
    return SandboxResult(
        status=body.get("status", "failed"), stdout=str(body.get("stdout", ""))[: limits.max_stdout],
        stderr=str(body.get("stderr", ""))[: limits.max_stdout], stdout_truncated=bool(body.get("stdout_truncated")),
        outputs=[o for o in body.get("outputs", []) if isinstance(o, dict)][: limits.max_outputs + 1],
        saved=saved, error=body.get("error"), elapsed_ms=float(body.get("elapsed_ms", 0)),
        isolation={**(body.get("isolation") or {}), "backend": "sandbox-runner-container"},
    )


def serialize_for_transport(res: SandboxResult) -> dict[str, Any]:
    """Used by the sandbox-runner service to return a result (saved frames as base64 Parquet)."""
    saved = []
    for name, frame in res.saved:
        b = io.BytesIO()
        frame.to_parquet(b, index=False)
        saved.append({"name": name, "parquet_b64": base64.b64encode(b.getvalue()).decode()})
    return {"status": res.status, "stdout": res.stdout, "stderr": res.stderr, "stdout_truncated": res.stdout_truncated,
            "outputs": res.outputs, "saved": saved, "error": res.error, "elapsed_ms": res.elapsed_ms, "isolation": res.isolation}
