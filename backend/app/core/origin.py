"""Derive the public origin (scheme://host) of the current request.

Production traffic flows Caddy -> frontend nginx -> backend; nginx
sets Host and X-Forwarded-Proto, so the public origin can be rebuilt
from those headers. Falls back to the ASGI base_url for direct
(local/dev) access.
"""
from __future__ import annotations

from fastapi import Request


def request_origin(request: Request) -> str:
    host = request.headers.get("host")
    if host:
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        # X-Forwarded-Proto may be a comma list when several proxies
        # chained; the first entry is the client-facing scheme.
        proto = proto.split(",")[0].strip()
        return f"{proto}://{host}"
    return str(request.base_url).rstrip("/")
