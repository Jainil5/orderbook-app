"""Readiness probe for GET /api/health.

Everything here is either already in memory or one filtered Supabase read, because
the health route is what an agent calls first and what an uptime check hits every
minute. The model is never called: ``ai.configured`` says whether the key exists,
not whether the provider answers.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from backend import db

# Supabase columns the code writes, mapped to the migration that adds them. A
# missing entry is not an error the API can fix — it is SQL waiting to be pasted.
REQUIRED_COLUMNS = {
    "order_items": {"cost_price": "001_supabase_alignment.sql"},
    "crm_reviews": {"ai_reviewer": "002_ai_reviewer.sql",
                    "status_analysis": "003_review_analysis_status.sql"},
}


def _columns(source: str) -> set[str]:
    """Column names of one Supabase table — read_raw keeps the rows cached."""
    return {key for row in db.read_raw(source) for key in row}


def _migrations() -> dict:
    out = {}
    for table, wanted in REQUIRED_COLUMNS.items():
        try:
            present = _columns(table)
        except db.StoreError:
            present = set()
        for column, migration in wanted.items():
            out[migration] = out.get(migration, True) and column in present
    return out


def _backlog() -> dict:
    """Reviews waiting for a verdict, and why the last ones could not be stored."""
    try:
        rows = db.read_raw("crm_reviews")
    except db.StoreError:
        return {"reviews_total": 0, "reviews_analysed": 0, "reviews_pending": 0}
    analysed = sum(1 for r in rows if r.get("ai_reviewer"))
    return {"reviews_total": len(rows), "reviews_analysed": analysed,
            "reviews_pending": len(rows) - analysed}


def probe() -> dict:
    started = time.perf_counter()
    st = db.status()
    body: dict = {"ok": False, "source": "none", "error": st["error"],
                  "time": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if not st["connected"]:
        body["error"] = st["error"] or "Supabase is not connected"
        body["checks_ms"] = round((time.perf_counter() - started) * 1000)
        return body

    from backend.services.model import AI_SALES_ANALYST_NAME, MODEL, is_configured

    try:
        counts = {table: len(db.read(table))
                  for table in ("products", "customers", "orders", "order_items")}
    except db.StoreError as exc:
        counts, body["error"] = {}, str(exc)

    store = db.get("settings", 1) or {}
    migrations = _migrations()
    body.update({
        "ok": not body.get("error"),
        "source": "supabase",
        "brand": st["brand"], "default_brand": st["default_brand"],
        "tenant_header": st["tenant_header"],
        # The rest of the body is this brand's data, so say how it was chosen:
        # the request's X-Brand-Id header, or the process default behind it.
        "tenant_source": "header" if st["brand"] and st["brand"] != st["process_brand"] \
            else "process",
        "brands": db.known_brands(),
        "business_name": store.get("business_name"),
        "currency": store.get("currency"),
        "products": counts.get("products", 0), "counts": counts,
        "ai": {"agent": AI_SALES_ANALYST_NAME, "model": MODEL,
               "configured": is_configured()},
        "migrations": {**migrations, "applied": sum(migrations.values()),
                       "outstanding": [name for name, done in migrations.items()
                                       if not done]},
        **_backlog(),
        "checks_ms": round((time.perf_counter() - started) * 1000),
    })
    return body
