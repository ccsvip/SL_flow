"""Shared login brute-force guard.

In-memory lockout keyed by (username, client IP), used by both the
main login endpoints (app/api/routes/auth.py) and the OAuth authorize
login form (app/api/routes/oauth.py) so failed attempts count against
the same budget no matter which door they come through.

The backend runs as a single Uvicorn worker (see entrypoint.sh), so
process-local state is sufficient; if the deployment ever scales to
multiple workers/replicas, move this to Redis. Successful logins
clear the counter.
"""
from __future__ import annotations

import time

from fastapi import Request

_failed_logins: dict[tuple[str, str], tuple[int, float]] = {}


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def lockout_remaining(key: tuple[str, str]) -> float:
    entry = _failed_logins.get(key)
    if not entry:
        return 0.0
    _, locked_until = entry
    return max(0.0, locked_until - time.monotonic())


def register_failure(key: tuple[str, str]) -> None:
    from app.core.config import settings

    count, _ = _failed_logins.get(key, (0, 0.0))
    count += 1
    locked_until = 0.0
    if count >= settings.LOGIN_MAX_FAILED_ATTEMPTS:
        locked_until = time.monotonic() + settings.LOGIN_LOCKOUT_MINUTES * 60
    _failed_logins[key] = (count, locked_until)


def clear_failures(key: tuple[str, str]) -> None:
    _failed_logins.pop(key, None)


def login_key(username: str, request: Request) -> tuple[str, str]:
    return (username.strip().lower(), client_ip(request))
