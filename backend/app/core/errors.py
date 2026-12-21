"""Stable error codes and the AppError exception (SRS §32.1)."""
from __future__ import annotations

from typing import Any


class AppError(Exception):
    """An error that is safe to show to the user.

    Never put stack traces or server file paths in `message` or `details`.
    """

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        recoverable: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.recoverable = recoverable
        self.details = details or {}


def not_found(kind: str, ident: str) -> AppError:
    return AppError("NOT_FOUND", f"{kind} '{ident}' not found", status_code=404)


def bad_request(code: str, message: str, **details: Any) -> AppError:
    return AppError(code, message, status_code=400, details=details)
