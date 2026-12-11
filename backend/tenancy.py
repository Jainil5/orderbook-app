"""Tenant resolution: one request, one store.

Every Supabase table in this project holds all the demo brands, so a request has
to be scoped before the first read happens. The brand arrives in the
``X-Brand-Id`` header (``X-Tenant-Id`` is accepted as an alias) or in the
``?brand=`` query parameter that several routes already take, and
``db.scoped()`` holds it for the duration of the call so stores never share a
cached page or a row filter.

Nothing here authenticates the caller. The header names a tenant, it does not
prove one: anyone who can reach this API can name any store in the project, so
put a real token in front of it before exposing it beyond the machine it runs on.
"""
from __future__ import annotations

import json
from urllib.parse import parse_qs

from starlette.datastructures import Headers

from backend import db

TENANT_HEADERS = (db.TENANT_HEADER, "x-tenant-id")


def requested_brand(headers: Headers, query: dict[str, list[str]]) -> tuple[str | None, str | None]:
    """(brand, error) for the tenant a request names.

    The header wins so a client can pin its tenant once and still pass brand= to
    a route that takes it. A name that is not a store in this project is an
    error rather than an empty report: answering "no sales today" for a brand
    nobody owns is how a typo becomes a business decision.
    """
    raw, where = "", ""
    for name in TENANT_HEADERS:
        value = (headers.get(name) or "").strip()
        if value:
            raw, where = value, f"{name} header"
            break
    if not raw:
        values = query.get(db.BRAND_QUERY_PARAM) or []
        raw = (values[0] if values else "").strip()
        where = f"?{db.BRAND_QUERY_PARAM}"
    if not raw:
        return None, None
    brand = db.resolve_brand(raw)
    if brand is None:
        return None, (f"unknown brand {raw!r} in the {where}; "
                      "send a store this deployment serves")
    return brand, None


async def _send_error(send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class TenantMiddleware:
    """Plain ASGI rather than BaseHTTPMiddleware.

    The scope has to be set in the context every downstream read inherits, and a
    worker thread running a sync route copies the context it was queued with —
    both hold when the value is set here, around ``self.app``.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        brand, error = requested_brand(Headers(raw=scope.get("headers", [])), query)
        if error:
            await _send_error(send, 404, error)
            return

        if brand is None:
            await self.app(scope, receive, send)
            return

        with db.scoped(brand) as scoped_brand:
            scope["tenant_brand"] = scoped_brand
            await self.app(scope, receive, send)
