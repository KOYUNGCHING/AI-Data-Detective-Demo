"""Server-side Chromium PDF rendering for immutable report delivery artifacts."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..core.config import get_settings
from ..core.errors import AppError


def _browser() -> str:
    configured = os.environ.get("ADD_PDF_CHROMIUM_PATH")
    candidates = [
        configured,
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("google-chrome"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise AppError("PDF_RENDERER_UNAVAILABLE", "伺服器未安裝 Chromium，無法產生正式 PDF artifact。", status_code=503)


def render_pdf(html: str) -> bytes:
    get_settings().tmp_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="report-pdf-", dir=get_settings().tmp_dir) as tmp:
        root = Path(tmp)
        source, output = root / "report.html", root / "report.pdf"
        source.write_text(html, encoding="utf-8")
        cmd = [
            _browser(), "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
            "--run-all-compositor-stages-before-draw", "--virtual-time-budget=6000",
            f"--print-to-pdf={output}", "--no-pdf-header-footer", source.as_uri(),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)  # noqa: S603
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AppError("PDF_RENDER_FAILED", f"PDF 產生失敗：{exc}", status_code=500) from exc
        if proc.returncode != 0 or not output.is_file() or output.stat().st_size < 1000:
            detail = (proc.stderr or proc.stdout or "Chromium did not create a PDF")[-1500:]
            raise AppError("PDF_RENDER_FAILED", f"PDF 產生失敗：{detail}", status_code=500)
        return output.read_bytes()
