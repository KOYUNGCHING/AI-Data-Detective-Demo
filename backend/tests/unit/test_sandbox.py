"""Sandbox behaviour and escape attempts (NFR-SEC-03). Each case spawns a real child process."""
from __future__ import annotations

import os
import sys

import numpy as np
import pandas as pd
import pytest

from app.sandbox.runner import SandboxLimits, run_local

DF = pd.DataFrame({"a": np.arange(60.0), "g": ["x", "y", "z"] * 20})


LINUX_ONLY = pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_AS / network namespaces are Linux-only; macOS relies on the Docker sandbox-runner")


def run(code: str, **kw):  # type: ignore[no-untyped-def]
    return run_local(code, DF, SandboxLimits(**({"timeout_s": 30} | kw)))


def test_last_expression_and_print() -> None:
    r = run("print('rows', len(df))\ndf.groupby('g')['a'].mean()")
    assert r.status == "completed" and "rows 60" in r.stdout
    assert r.outputs[0]["type"] == "dataframe" and r.outputs[0]["shape"] == [3, 1]


def test_plotly_and_save_dataframe() -> None:
    r = run("display(px.histogram(df, x='a'), title='hist')\nsave_dataframe(df[df.a > 10], 'filtered')")
    assert r.outputs[0]["type"] == "plotly" and r.outputs[0]["title"] == "hist"
    assert r.saved[0][0] == "filtered" and r.saved[0][1].shape == (49, 2)


def test_input_df_is_a_copy() -> None:
    run("df.drop(columns=['a'], inplace=True)")
    assert "a" in DF.columns


def test_error_traceback_only_user_frames() -> None:
    r = run("def f():\n    return 1 / 0\nf()")
    assert r.status == "failed" and r.error["type"] == "ZeroDivisionError"
    assert r.error["traceback"] == ["  line 3: f()", "  line 2: return 1 / 0"]
    assert "harness" not in str(r.error)


def test_secrets_not_inherited() -> None:
    os.environ["ADD_TEST_SECRET"] = "s3cr3t"
    try:
        r = run("import os\nprint(sorted(os.environ))")
    finally:
        del os.environ["ADD_TEST_SECRET"]
    assert "ADD_TEST_SECRET" not in r.stdout


def test_optional_ssl_import_degrades() -> None:
    # On macOS / Python 3.14, sklearn → joblib → asyncio does `try: import ssl except ImportError`.
    # A blocked import must look like a missing module there, not crash the import chain.
    code = ("import sys\n"
            "for m in [k for k in sys.modules if k.split('.')[0] in ('ssl', '_ssl', 'asyncio')]: del sys.modules[m]\n"
            "import asyncio\nprint('ok')")
    r = run(code)
    assert r.status == "completed", r.error
    # ...while importing it directly (not already loaded) is still refused.
    r = run("import sys\nsys.modules.pop('ssl', None)\nimport ssl")
    assert r.status == "failed" and "Sandbox" in r.error["message"]


def test_ml_libraries_usable() -> None:
    r = run("from sklearn.cluster import KMeans\nKMeans(2, n_init=2, random_state=0).fit(df[['a']]).inertia_ > 0")
    assert r.status == "completed", r.error


@pytest.mark.parametrize("code", [
    "import subprocess; subprocess.run(['id'])",
    "import os; os.system('id')",
    "import os; os.fork()",
    "import multiprocessing as m; m.Process(target=print).start()",
    "import socket; socket.socket()",
    "import sys; sys.modules['socket'].create_connection(('1.1.1.1', 80))",
    "pd.read_csv('http://example.com/a.csv')",
    "open('/etc/passwd').read()",
    "open('/tmp/add-escape', 'w').write('x')",
    "import os; os.listdir('/')",
    "import os; os.remove('/tmp/anything')",
    "import ctypes; ctypes.CDLL(None)",
    "import ctypes; ctypes.CDLL('libc.so.6')",
    "import ctypes; ctypes.pythonapi.PyRun_SimpleString(b'1')",
    "import ctypes; ctypes.string_at(id(1), 8)",
    "import ctypes; ctypes.c_long.from_address(id(1))",
    "import ctypes; b = ctypes.create_string_buffer(8); ctypes.memmove(b, id(1), 8)",
])
def test_escape_attempts_blocked(code: str) -> None:
    r = run(code)
    assert r.status == "failed"
    assert "Sandbox" in r.error["message"] or r.error["type"] in ("AttributeError", "PermissionError")


def test_wall_clock_timeout() -> None:
    r = run("import time\ntime.sleep(60)", timeout_s=2)
    assert r.status == "timeout"


def test_cpu_limit() -> None:
    r = run("while True: pass", timeout_s=30, cpu_seconds=2)
    assert r.status == "killed" and "CPU" in r.error["message"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS system C library path")
def test_macos_libc_allowed_but_dangerous_symbols_blocked() -> None:
    # threadpoolctl (via scikit-learn) needs libc on macOS; resolving system() from it must still fail.
    assert run("import ctypes\nctypes.CDLL('/usr/lib/libc.dylib')._dyld_image_count").status == "completed"
    r = run("import ctypes\nctypes.CDLL('/usr/lib/libc.dylib').system")
    assert r.status == "failed" and "Sandbox" in r.error["message"]


@LINUX_ONLY
def test_memory_limit() -> None:
    r = run("x = bytearray(4 * 1024 ** 3)", memory_mb=1024)
    assert r.status == "failed" and r.error["type"] == "MemoryError"


def test_stdout_is_capped() -> None:
    r = run("for i in range(200000): print(i)", max_stdout=10_000)
    assert len(r.stdout) == 10_000 and r.stdout_truncated


def test_output_count_capped() -> None:
    r = run("for i in range(50): display(i)", max_outputs=5)
    assert len(r.outputs) == 6 and r.outputs[-1]["type"] == "notice"


@LINUX_ONLY
def test_network_namespace_reported() -> None:
    r = run("1")
    assert "network_namespace" in r.isolation and r.isolation["rlimit_as"]
