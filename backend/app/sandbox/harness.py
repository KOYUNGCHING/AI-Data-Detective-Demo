"""Sandbox child process entrypoint.

Run as: python -I -B harness.py <job_dir>

This file must stay self-contained (it is executed with -I, so the `app` package is
not importable). It applies its own limits *before* any user code runs:

  1. resource limits (address space, CPU seconds, file size, open files, no core dumps)
  2. a new user + network namespace when the kernel allows it (no network at all)
  3. preloads the allowed libraries, loads the input DataFrame
  4. installs an audit hook (PEP 578) that refuses process spawning, sockets, ctypes,
     writes outside the job dir and reads outside the job dir / Python install

Audit hooks are defence-in-depth, not a security boundary on their own: the real
boundary in deployment is the sandbox-runner container (no network, read-only root,
non-root user, pids/memory caps). See docs/decisions/0002-python-sandbox.md.
"""
from __future__ import annotations

import ast
import io
import json
import os
import resource
import sys
import time
import traceback

JOB_DIR = os.path.realpath(sys.argv[1])
CELL = "<cell>"


def _load_config() -> dict:
    with open(os.path.join(JOB_DIR, "config.json"), encoding="utf-8") as f:
        return json.load(f)


CFG = _load_config()
ISOLATION: dict[str, object] = {}


# ------------------------------------------------------------------ 1. resource limits
def _limit(name: str, soft: int, hard: int | None = None) -> None:
    res = getattr(resource, name, None)
    if res is None:
        ISOLATION[name.lower()] = False
        return
    try:
        _, cur_hard = resource.getrlimit(res)
        hard = soft if hard is None else hard
        if cur_hard != resource.RLIM_INFINITY:
            soft, hard = min(soft, cur_hard), min(hard, cur_hard)
        resource.setrlimit(res, (soft, hard))
        ISOLATION[name.lower()] = soft
    except (ValueError, OSError):
        ISOLATION[name.lower()] = False


mb = 1024 * 1024
_limit("RLIMIT_AS", int(CFG["memory_mb"]) * mb)
_limit("RLIMIT_CPU", int(CFG["cpu_seconds"]), int(CFG["cpu_seconds"]) + 2)
_limit("RLIMIT_FSIZE", int(CFG["max_file_mb"]) * mb)
_limit("RLIMIT_NOFILE", 256)
_limit("RLIMIT_CORE", 0)

# ------------------------------------------------------------------ 2. network namespace
ISOLATION["network_namespace"] = False
if hasattr(os, "unshare") and hasattr(os, "CLONE_NEWNET"):
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
        ISOLATION["network_namespace"] = True
    except OSError:
        pass

# ------------------------------------------------------------------ 3. preload
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pyarrow  # noqa: E402,F401
import pyarrow.parquet  # noqa: E402,F401
import scipy.stats  # noqa: E402,F401

try:
    import plotly.express as px  # noqa: E402
    import plotly.graph_objects as go  # noqa: E402
    import plotly.io as pio  # noqa: E402
    # App palette as the default so px/go figures match the UI (the frontend supplies the dark theme).
    pio.templates["add"] = go.layout.Template(layout={"colorway": list(CFG.get("colorway") or [])})
    pio.templates.default = "add"
except ImportError:  # pragma: no cover
    px = go = pio = None  # type: ignore[assignment]

# Heavier libraries (sklearn, statsmodels) are imported lazily by user code; reads under site-packages are allowed.
import ctypes as _ctypes_mod  # noqa: E402 — needed by threadpoolctl/sklearn; usage is policed by the hook

for _mod in ("math", "statistics", "datetime", "re", "collections", "itertools", "functools", "json", "linecache"):
    try:
        __import__(_mod)
    except ImportError:
        pass

DF = pd.read_parquet(os.path.join(JOB_DIR, "input.parquet"))

# ------------------------------------------------------------------ 4. audit hook
class SandboxViolation(PermissionError):
    pass


class SandboxImportBlocked(ImportError):
    """Raised for blocked imports. An ImportError (not PermissionError) so that libraries which treat a
    module as optional — e.g. asyncio's ``try: import ssl except ImportError: ssl = None``, pulled in by
    joblib → scikit-learn on Python 3.14 — degrade gracefully instead of failing. Direct imports by user
    code still fail; network access stays blocked by the socket audit events."""


def _make_hook():  # type: ignore[no-untyped-def]
    """Build the audit hook from immutable values captured in a closure (no module-level policy to mutate)."""
    job_dir = JOB_DIR
    read_roots = tuple(sorted({os.path.realpath(p) for p in {
        sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix,
        *[p for p in sys.path if p and os.path.isdir(p)],
        "/usr/lib", "/usr/lib64", "/usr/local/lib", "/usr/share/zoneinfo",
    }} | {"/etc/localtime", "/dev/null", "/dev/urandom", "/proc/self", os.path.realpath("/proc/self"),
          "/sys/devices/system/cpu", "/sys/fs/cgroup"}))
    block_exact = frozenset({
        "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty", "os.kill",
        "os.killpg", "pty.spawn", "webbrowser.open", "builtins.input", "os.chroot", "os.setuid", "socket.__new__",
        "_posixsubprocess.fork_exec", "os.startfile", "mmap.__new__", "sys.remote_exec", "sys.addaudithook",
    })
    block_prefix = ("socket.", "urllib.Request", "ftplib.", "smtplib.", "imaplib.", "poplib.", "http.client.")
    block_imports = frozenset({"subprocess", "_posixsubprocess", "pty", "socket",
                               "_socket", "ssl", "_ssl", "urllib.request", "http.client", "ftplib", "smtplib", "webbrowser"})
    block_roots = frozenset({"subprocess", "socket"})  # multiprocessing import ok: spawning is blocked by event
    path_events = frozenset({"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.symlink", "os.link",
                             "os.truncate", "os.utime", "shutil.rmtree", "shutil.copyfile", "shutil.copytree", "shutil.move",
                             "os.listdir", "os.scandir", "os.chdir", "glob.glob"})
    list_events = frozenset({"os.listdir", "os.scandir", "glob.glob"})
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
    realpath, fsdecode, violation = os.path.realpath, os.fsdecode, SandboxViolation
    import_violation = SandboxImportBlocked
    # ctypes policy: native libraries may only come from site-packages (e.g. OpenBLAS used by threadpoolctl),
    # dangerous libc symbols cannot be resolved, and raw memory primitives are refused.
    lib_roots = tuple(sorted({realpath(p) for p in sys.path if p and os.path.isdir(p) and "-packages" in p}))
    # macOS: threadpoolctl (imported by scikit-learn) opens the system C library to list loaded BLAS/OpenMP
    # libraries. Allow exactly that library; its dangerous symbols are still refused by the dlsym check below.
    system_libs = frozenset({"/usr/lib/libc.dylib", "/usr/lib/libSystem.B.dylib", "/usr/lib/libSystem.dylib"}) \
        if sys.platform == "darwin" else frozenset()
    deny_symbols = frozenset({"system", "popen", "fork", "vfork", "clone", "clone3", "socket", "connect", "bind", "dlopen",
                              "mprotect", "ptrace", "kill", "setuid", "setgid", "prctl", "seccomp", "open", "openat", "creat",
                              "unlink", "rename", "chmod", "syscall", "mmap", "dlsym", "PySys_AddAuditHook", "PyRun_SimpleString"})
    deny_symbol_prefixes = ("exec", "posix_spawn", "spawn", "Py_", "PyEval", "PyRun", "_Py")
    c = _ctypes_mod
    deny_fn_ptrs = frozenset(getattr(c, n) for n in ("_memmove_addr", "_memset_addr", "_string_at_addr", "_wstring_at_addr", "_cast_addr") if hasattr(c, n))

    # memmove/memset are called without any audit event: replace them and hide their raw addresses.
    def _refuse(*_a, **_k):  # type: ignore[no-untyped-def]
        raise violation("Sandbox: raw memory access via ctypes is not allowed")

    import _ctypes as _c_impl

    for mod in (c, _c_impl):
        for attr in ("memmove", "memset"):
            if hasattr(mod, attr):
                setattr(mod, attr, _refuse)
        for attr in ("_memmove_addr", "_memset_addr", "_string_at_addr", "_wstring_at_addr"):
            if hasattr(mod, attr):
                delattr(mod, attr)

    def inside(path: str, roots) -> bool:  # type: ignore[no-untyped-def]
        return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)

    def real(p: object) -> str | None:
        if isinstance(p, int):
            return None
        try:
            return realpath(fsdecode(p))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return "/"

    def ctypes_check(event: str, args: tuple) -> None:
        if event == "ctypes.dlopen":
            name = args[0] if args else None
            path = real(name) if isinstance(name, (str, bytes, os.PathLike)) else None
            if not path or not (inside(path, lib_roots) or path in system_libs or str(name) in system_libs):
                raise violation(f"Sandbox: loading native libraries outside site-packages is not allowed ({name!r})")
        elif event in ("ctypes.dlsym", "ctypes.dlsym/handle"):
            sym = args[1] if len(args) > 1 else ""
            sym = sym.decode() if isinstance(sym, bytes) else str(sym)
            if sym in deny_symbols or sym.startswith(deny_symbol_prefixes):
                raise violation(f"Sandbox: native symbol '{sym}' is not allowed")
        elif event in ("ctypes.string_at", "ctypes.wstring_at", "ctypes.cdata", "ctypes.cdata/buffer", "ctypes.set_exception"):
            raise violation(f"Sandbox: '{event}' is not allowed")
        elif event == "ctypes.call_function" and args and args[0] in deny_fn_ptrs:
            raise violation("Sandbox: raw memory access via ctypes is not allowed")

    def hook(event: str, args: tuple) -> None:
        if event.startswith("ctypes."):
            ctypes_check(event, args)
            return
        if event in block_exact or event.startswith(block_prefix):
            raise violation(f"Sandbox: '{event}' is not allowed")
        if event == "import":
            name = args[0] if args else ""
            if name in block_imports or str(name).split(".")[0] in block_roots:
                raise import_violation(f"Sandbox: importing '{name}' is not allowed")
            return
        if event == "open":
            path = real(args[0])
            if path is None:
                return
            mode = args[1] if len(args) > 1 else "r"
            flags = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or bool(flags & write_flags)
            if writing and not inside(path, (job_dir,)):
                raise violation("Sandbox: writing files outside the sandbox working directory is not allowed")
            if not writing and not inside(path, (job_dir, *read_roots)):
                raise violation(f"Sandbox: reading '{path}' is not allowed; use the provided `df`")
            return
        if event in path_events:
            roots = (job_dir, *read_roots) if event in list_events else (job_dir,)
            for a in args[:2]:
                if isinstance(a, (str, bytes, os.PathLike)):
                    path = real(a)
                    if path and not inside(path, roots):
                        raise violation(f"Sandbox: '{event}' outside the sandbox is not allowed")

    return hook


# ------------------------------------------------------------------ output capture
class _Capped(io.TextIOBase):
    def __init__(self, limit: int) -> None:
        self.buf: list[str] = []
        self.size = 0
        self.limit = limit
        self.truncated = False

    def write(self, s: str) -> int:  # type: ignore[override]
        if self.size < self.limit:
            take = s[: self.limit - self.size]
            self.buf.append(take)
            self.size += len(take)
            if len(take) < len(s):
                self.truncated = True
        else:
            self.truncated = True
        return len(s)

    def getvalue(self) -> str:
        return "".join(self.buf)


OUTPUTS: list[dict] = []
SAVED: list[dict] = []
_STATE = {"bytes": 0}


def _jsonable(v):  # type: ignore[no-untyped-def]
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if np.isfinite(v) else None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        f = float(v)
        return f if np.isfinite(f) else None
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if v is pd.NaT or v is pd.NA:
        return None
    if isinstance(v, (pd.Timestamp, pd.Timedelta)):
        return str(v)
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return str(v)


def _add(item: dict) -> None:
    if len(OUTPUTS) >= CFG["max_outputs"]:
        if not OUTPUTS or OUTPUTS[-1].get("type") != "notice":
            OUTPUTS.append({"type": "notice", "text": f"Output limit reached ({CFG['max_outputs']} items); further display() calls were skipped."})
        return
    OUTPUTS.append(item)


def _table(obj) -> dict:  # type: ignore[no-untyped-def]
    frame = obj.to_frame() if isinstance(obj, pd.Series) else obj
    head = frame.head(CFG["max_rows"])
    index_named = not isinstance(head.index, pd.RangeIndex)
    if index_named:
        head = head.reset_index()
    cols = [str(c) for c in head.columns]
    return {
        "type": "dataframe",
        "shape": [int(frame.shape[0]), int(frame.shape[1])],
        "columns": [{"name": c, "dtype": str(t)} for c, t in zip(cols, head.dtypes.astype(str), strict=False)],
        "rows": [[_jsonable(v) for v in row] for row in head.itertuples(index=False)],
        "truncated": bool(len(frame) > CFG["max_rows"]),
    }


def display(obj, title: str | None = None) -> None:  # type: ignore[no-untyped-def]
    """Show a DataFrame / Series / Plotly figure / value in the output panel."""
    if isinstance(obj, (pd.DataFrame, pd.Series)):
        item = _table(obj)
    elif go is not None and isinstance(obj, go.Figure):
        item = {"type": "plotly", "spec": json.loads(pio.to_json(obj, validate=False))}
    elif isinstance(obj, dict) and isinstance(obj.get("data"), list):
        item = {"type": "plotly", "spec": json.loads(json.dumps(obj, default=_jsonable))}
    else:
        text = repr(obj)
        if len(text) > 20_000:
            text = text[:20_000] + " …"
        item = {"type": "text", "text": text}
    if item["type"] == "plotly":
        n = len(json.dumps(item["spec"]))
        if n > CFG["max_figure_bytes"]:
            item = {"type": "notice", "text": f"Figure skipped: {n / 1e6:.1f} MB exceeds the {CFG['max_figure_bytes'] / 1e6:.0f} MB limit. Aggregate or sample first."}
    if title:
        item["title"] = str(title)[:200]
    _add(item)


show = display


def save_dataframe(frame, name: str = "result") -> None:  # type: ignore[no-untyped-def]
    """Stage a DataFrame. It becomes a dataset version only after you click Save in the UI."""
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("save_dataframe() expects a pandas DataFrame")
    if len(SAVED) >= CFG["max_saved"]:
        raise RuntimeError(f"At most {CFG['max_saved']} DataFrames can be staged per run")
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(name))[:60] or "result"
    if any(s["name"] == safe for s in SAVED):
        raise ValueError(f"A DataFrame named '{safe}' was already staged in this run")
    out = frame.copy()
    out.columns = [str(c) for c in out.columns]
    for c in out.columns:
        if out[c].dtype == object:
            out[c] = out[c].map(lambda v: v if v is None or isinstance(v, str) or pd.isna(v) else str(v))
    fname = f"saved_{len(SAVED)}.parquet"
    out.to_parquet(os.path.join(JOB_DIR, fname), index=False)
    SAVED.append({"name": safe, "file": fname, "shape": [int(out.shape[0]), int(out.shape[1])]})


def _clean_tb(exc: BaseException) -> dict:
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == CELL]
    lines = [f"  line {f.lineno}: {f.line}" for f in frames]
    detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    if isinstance(exc, SyntaxError) and exc.filename == CELL:
        lines = [f"  line {exc.lineno}: {(exc.text or '').rstrip()}"]
    return {"type": type(exc).__name__, "message": detail[:2000], "traceback": lines[-10:],
            "line": frames[-1].lineno if frames else getattr(exc, "lineno", None)}


def main() -> None:
    import linecache

    with open(os.path.join(JOB_DIR, "code.py"), encoding="utf-8") as f:
        code = f.read()
    linecache.cache[CELL] = (len(code), None, code.splitlines(True), CELL)  # source lines for tracebacks
    out, err = _Capped(CFG["max_stdout"]), _Capped(CFG["max_stdout"])
    ns = {
        "__name__": "__main__", "__builtins__": __builtins__, "df": DF, "pd": pd, "np": np,
        "px": px, "go": go, "display": display, "show": show, "save_dataframe": save_dataframe,
    }
    error = None
    started = time.perf_counter()
    real_out, real_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err  # type: ignore[assignment]
    try:
        tree = ast.parse(code, filename=CELL, mode="exec")
        last = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last = ast.Expression(tree.body.pop().value)
        body = compile(tree, CELL, "exec")
        tail = compile(last, CELL, "eval") if last is not None else None
        sys.addaudithook(_make_hook())  # installed last; cannot be removed
        exec(body, ns)  # noqa: S102 — this *is* the sandbox
        if tail is not None:
            value = eval(tail, ns)  # noqa: S307
            if value is not None:
                display(value)
    except BaseException as e:  # noqa: BLE001 — includes SystemExit / KeyboardInterrupt from user code
        error = _clean_tb(e)
    finally:
        sys.stdout, sys.stderr = real_out, real_err
    elapsed = (time.perf_counter() - started) * 1000
    result = {
        "status": "failed" if error else "completed",
        "stdout": out.getvalue(), "stderr": err.getvalue(),
        "stdout_truncated": out.truncated or err.truncated,
        "outputs": OUTPUTS, "saved": SAVED, "error": error, "exec_ms": round(elapsed, 1), "isolation": ISOLATION,
    }
    with open(os.path.join(JOB_DIR, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, default=_jsonable)


if __name__ == "__main__":
    main()
