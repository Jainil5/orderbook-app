"""Supabase-backed storage and the app's single data-access joint.

The service-role key stays on the server. Routers, analytics, and agents all use
this small API so Supabase string IDs and column names never leak into the UI.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import date, datetime, timezone

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


TABLES: dict[str, dict[str, tuple]] = {
    "settings": {
        "id": ("int", None),
        "business_name": ("str", "My Store"),
        "currency": ("str", "INR"),
        "tax_percent": ("float", 5.0),
    },
    "products": {
        "id": ("int", None),
        "name": ("str", None),
        "sku": ("str", None),
        "category": ("str", "General"),
        "price": ("float", 0.0),
        "cost_price": ("float", 0.0),
        "active": ("int", 1),
        "created_at": ("str", None),
    },
    "customers": {
        "id": ("int", None),
        "name": ("str", None),
        "phone": ("str", None),
        "email": ("str", None),
        "created_at": ("str", None),
    },
    "orders": {
        "id": ("int", None),
        "order_no": ("str", None),
        "customer_id": ("int", None),
        "channel": ("str", "counter"),
        "status": ("str", "open"),
        "subtotal": ("float", 0.0),
        "discount": ("float", 0.0),
        "tax": ("float", 0.0),
        "total": ("float", 0.0),
        "paid_amount": ("float", 0.0),
        "payment_method": ("str", "cash"),
        "note": ("str", None),
        "created_at": ("str", None),
        "updated_at": ("str", None),
    },
    "order_items": {
        "id": ("int", None),
        "order_id": ("int", None),
        "product_id": ("int", None),
        "name": ("str", None),
        "qty": ("int", 0),
        "unit_price": ("float", 0.0),
        "cost_price": ("float", 0.0),
        "line_total": ("float", 0.0),
    },
}

SOURCE_TABLES = {
    "products": "products",
    "customers": "customers",
    "orders": "orders",
    "order_items": "order_items",
}
FK_SOURCE_COL = {
    "orders": {"customer_id": "customers"},
    "order_items": {"order_id": "orders", "product_id": "products"},
    "payments": {"order_id": "orders"},
}
COL_TO_SB = {
    "products": {"active": "is_active"},
    "orders": {
        "order_no": "order_number",
        "channel": "order_type",
        "discount": "discount_total",
        "tax": "tax_total",
        "total": "grand_total",
        "paid_amount": "amount_paid",
        "note": "notes",
    },
    "order_items": {"name": "product_name_snapshot", "qty": "quantity"},
}
STATUS_MAP = {
    "completed": "delivered",
    "confirmed": "confirmed",
    "pending": "preparing",
    "draft": "open",
    "cancelled": "cancelled",
    "refunded": "cancelled",
}
STATUS_BACK = {
    "delivered": "completed",
    "open": "draft",
    "preparing": "pending",
}
# The store an unscoped request gets. A request that sends X-Brand-Id never uses
# this; it is the answer for this app's frontend, which names no tenant.
DEFAULT_BRAND_ID = os.getenv("DEFAULT_BRAND_ID", "demo-cubig-furniture").strip() \
    or "demo-cubig-furniture"
TIMESTAMP_TABLES = {"products", "customers", "orders", "payments"}
GLOBAL_TABLES = {"brands", "users"}
ORDER_COLUMN = {
    "brand_settings": "brand_id",
    "crm_loyalty_rules": "brand_id",
    "appointment_staff": "appointment_id",
    "service_job_staff": "service_job_id",
}


class StoreError(RuntimeError):
    """Supabase is unavailable or rejected a storage operation."""


class CrossTenantWrite(StoreError):
    """A write named a brand other than the one the call is scoped to.

    Separate from StoreError so the API can answer 403 instead of the 503 that
    means "the database is down".
    """


_LOCK = threading.RLock()
_STATE: dict = {
    "client": None,
    "brand": None,
    "keys": {},
    "cache": {},
    "raw_cache": {},
    "connected": False,
    "error": None,
}

# The tenant of the call in flight. A ContextVar rather than an argument because
# every reader, analytics frame and agent prompt already reaches storage through
# this module's dozen entry points; threading a brand parameter through all of
# them would give each one a way to be forgotten. A worker thread inherits the
# context of the request that queued it, so two requests for two stores never
# share a scope, and a script with no request at all falls back to _STATE.
_TENANT: ContextVar[str | None] = ContextVar("orderbook_tenant", default=None)

TENANT_HEADER = "x-brand-id"
BRAND_QUERY_PARAM = "brand"


def tenant() -> str | None:
    """The brand this call is scoped to, or None outside a request."""
    return _TENANT.get()


@contextmanager
def scoped(brand: str | None):
    """Scope every store read and write in this context to ``brand``."""
    token = _TENANT.set(brand or None)
    try:
        yield brand or None
    finally:
        _TENANT.reset(token)


def _scope_key() -> str:
    """Cache namespace for the current tenant. "*" is the unscoped dev process."""
    return str(active_brand() or "*")


def known_brands() -> list[str]:
    """Brand ids this Supabase project holds."""
    try:
        return sorted(str(row.get("id")) for row in read_raw("brands")
                      if row.get("id"))
    except StoreError:
        return []


def resolve_brand(value: str | None) -> str | None:
    """Normalise a requested brand id, or None when it is not a store here.

    Compared as text because a client can send an id the store keeps in another
    type, and an unknown tenant must fail closed rather than read somebody
    else's rows.
    """
    wanted = (value or "").strip()
    if not wanted:
        return None
    return wanted if wanted in known_brands() else None

# Seconds a cached read stays authoritative. A write made through this module
# drops the entry it touched, but a review imported in the Supabase dashboard, a
# scheduled job or a second uvicorn worker never comes through here — with no
# expiry every process served the snapshot taken at startup for its whole life,
# so a queue the database had already emptied could still look full. Set the
# environment variable to 0 to read the store on every call.
CACHE_TTL_SECONDS = float(os.getenv("OB_CACHE_TTL_SECONDS", "15"))


def _cached(kind: str, key: tuple, fetch):
    """The cached value for (kind, key), refetched once it has gone stale.

    Keys lead with the tenant namespace, so one brand's page of orders can never
    be served as another's. Callers hold _LOCK, as every reader here does.
    """
    entry = _STATE[kind].get(key)
    if (entry is None or CACHE_TTL_SECONDS <= 0
            or time.monotonic() - entry[0] > CACHE_TTL_SECONDS):
        entry = (time.monotonic(), fetch())
        _STATE[kind][key] = entry
    return entry[1]


def _invalidate(kind: str, name: str) -> None:
    """Drop a table or source from every tenant's cache.

    A write is visible to any tenant that can read the table — the unscoped dev
    process reads all four — so the entry is dropped everywhere rather than
    leaving a stale page behind. Only the writer's own entry would need this if
    Supabase row-level security separated the tenants.
    """
    cache = _STATE[kind]
    for key in [k for k in cache if k[1] == name]:
        cache.pop(key, None)


def _safe_error(exc: Exception, *secrets: str | None) -> str:
    text = str(exc)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def _execute(query, action: str, source: str):
    try:
        return query.execute()
    except StoreError:
        raise
    except Exception as exc:
        raise StoreError(
            f"Supabase {action} failed for {source}: "
            f"{_safe_error(exc, os.getenv('SUPABASE_URL'), os.getenv('SUPABASE_SECRET_KEY'), os.getenv('SUPABASE_SERVICE_ROLE_KEY'))}") from exc


def _iso_stamp(value) -> str:
    if value is None:
        return ""
    text = str(value)
    stamp = text[:10]
    try:
        day = date.fromisoformat(stamp)
    except ValueError:
        return text
    if len(text) > 11 and text[10] in " T":
        clock = text[11:19]
        return f"{day} {clock}" if len(clock) == 8 and clock.replace(":", "").isdigit() \
            else f"{day} 00:00:00"
    return f"{day} 00:00:00"


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def columns(table: str) -> list[str]:
    return list(TABLES[table])


def connect(url: str | None = None, key: str | None = None,
            brand: str | None = None, client=None) -> dict:
    """Connect and verify Supabase with a real read.

    ``client`` is injectable so tests can use an in-memory fake without network.
    """
    with _LOCK:
        _STATE.update(client=None, brand=brand, keys={}, cache={}, raw_cache={},
                      connected=False, error=None)
        try:
            if client is None:
                url = url or os.getenv("SUPABASE_URL")
                key = key or os.getenv("SUPABASE_SECRET_KEY") \
                    or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
                if not url or not key:
                    raise StoreError("SUPABASE_URL / SUPABASE_SECRET_KEY not set")
                from supabase import create_client
                client = create_client(url, key)
            client.table("brands").select("id").limit(1).execute()
            _STATE["client"] = client
            _STATE["connected"] = True
        except Exception as exc:
            _STATE["error"] = _safe_error(exc, url, key)
    return status()


def reset() -> None:
    """Clear the connection, brand scope, ID mappings, and cached reads."""
    with _LOCK:
        _STATE.update(client=None, brand=None, keys={}, cache={}, raw_cache={},
                      connected=False, error=None)


def disconnect() -> None:
    reset()


def status() -> dict:
    return {
        "connected": _STATE["connected"],
        "brand": active_brand(),
        "process_brand": _STATE["brand"],
        "default_brand": DEFAULT_BRAND_ID,
        "tenant_header": TENANT_HEADER,
        "error": _STATE["error"],
    }


def is_connected() -> bool:
    return _STATE["connected"]


def active_brand() -> str | None:
    """The brand reads and writes are scoped to right now: the request's tenant
    if there is one, otherwise the process scope set at connect."""
    return _TENANT.get() or _STATE["brand"]


def app_brand() -> str | None:
    """The tenant a request gets when it names none.

    Every table in the Supabase project holds all four demo brands, so an
    unscoped process blends four businesses into one profit and loss — the cafe
    dashboard used to rank a Mesh Office Chair first because furniture orders
    share the tables. A request that sends no X-Brand-Id header therefore still
    has to land on one store, and that is this value. ORDERBOOK_ALL_BRANDS=1
    leaves it unscoped for a developer comparing brands, not for a user.
    """
    if os.getenv("ORDERBOOK_ALL_BRANDS", "").strip().lower() in {"1", "true", "yes"}:
        return None
    return DEFAULT_BRAND_ID


def serves(brand: str | None) -> bool:
    """Whether ``brand`` is a store this deployment can talk about.

    Any brand in the project qualifies now that the tenant comes from the
    request; an unknown one still has to fail loudly, because reporting a name
    nobody owns as "no sales today" is the bug that started all this.
    """
    if not brand:
        return True
    known = known_brands()
    return brand in known if known else str(brand) == str(write_brand())


def set_brand(brand: str | None) -> None:
    """Set the process-wide default scope. Tests and the dev override use this;
    a request's tenant comes from the header and never needs it."""
    with _LOCK:
        _STATE.update(brand=brand, keys={}, cache={}, raw_cache={})


def default_brand() -> str:
    return DEFAULT_BRAND_ID


def write_brand() -> str:
    return active_brand() or DEFAULT_BRAND_ID


CURRENCY_SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}


def currency(brand_id: str | None = None) -> str:
    """Currency code of a brand's money, from brand_settings.

    Narration needs the code inside the payload it is given: a model shown bare
    numbers defaults to "$" and reports an Indian cafe's rupees as dollars.
    brand_settings is scoped by the active brand rather than the brand asked
    for, so the requested brand is looked up first.
    """
    wanted = str(brand_id or active_brand() or DEFAULT_BRAND_ID)
    try:
        rows = read_raw("brand_settings")
    except StoreError:
        return "INR"
    row = next((r for r in rows if str(r.get("brand_id")) == wanted),
               rows[0] if rows else None)
    return str((row or {}).get("currency_code") or "INR").strip() or "INR"


def currency_symbol(brand_id: str | None = None) -> str:
    """The character to print in front of an amount, e.g. "₹" for INR."""
    code = currency(brand_id)
    return CURRENCY_SYMBOLS.get(code, code + " ")


def _sb():
    if not _STATE["connected"]:
        raise StoreError(f"Supabase is not connected: {_STATE['error'] or 'unknown error'}")
    return _STATE["client"]


def _source(table: str) -> str:
    return SOURCE_TABLES.get(table, table)


def _fetch_raw(source: str) -> list[dict]:
    query = _sb().table(source).select("*")
    # active_brand(), not _STATE["brand"]: the cache key is the request's tenant,
    # so a fetch filtered by the process default would store one store's rows
    # under another store's namespace — the exact bleed the keying prevents.
    scope = active_brand()
    if scope and source not in GLOBAL_TABLES:
        query = query.eq("brand_id", scope)
    query = query.order(ORDER_COLUMN.get(source, "id"))
    return _execute(query, "read", source).data or []


def read_raw(source: str) -> list[dict]:
    """Read a non-core Supabase table without ID/schema adaptation.

    Cached per tenant for CACHE_TTL_SECONDS, so a row someone else changed
    reaches the API within a few seconds instead of never, and one tenant's page
    of rows is never handed to another.
    """
    with _LOCK:
        return deepcopy(_cached("raw_cache", (_scope_key(), source),
                                lambda: [dict(r) for r in _fetch_raw(source)]))


def clear_cache() -> None:
    with _LOCK:
        _STATE["cache"] = {}
        _STATE["raw_cache"] = {}


def _settings_rows() -> list[dict]:
    settings = _fetch_raw("brand_settings")
    brands = {b["id"]: b for b in _fetch_raw("brands")}
    selected = active_brand() or DEFAULT_BRAND_ID
    row = next((r for r in settings if r.get("brand_id") == selected), None)
    if row is None and settings:
        row = settings[0]
    if row is None:
        return []
    name = (row.get("receipt_header") or "").strip() \
        or brands.get(row.get("brand_id"), {}).get("name") or "My Store"
    try:
        tax = float(row.get("tax_rate_percent") or 0.0)
    except (TypeError, ValueError):
        tax = 0.0
    return [{
        "id": 1,
        "business_name": name,
        "currency": (row.get("currency_code") or "INR").strip() or "INR",
        "tax_percent": tax,
    }]


def _src_id(table: str, raw_id=None) -> str:
    if raw_id is not None and (not isinstance(raw_id, str) or not raw_id.isdigit()):
        return str(raw_id)
    prefix = {
        "orders": "o",
        "products": "p",
        "customers": "c",
        "order_items": "oi",
        "payments": "pay",
    }.get(table, "x")
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _to_int(table: str, raw_id) -> int | None:
    if raw_id is None or raw_id == "":
        return None
    pair = (table, raw_id)
    if pair not in _STATE["keys"]:
        _STATE["keys"][pair] = len(_STATE["keys"]) + 1
    return _STATE["keys"][pair]


def _to_src(table: str, value) -> str | None:
    if value is None or isinstance(value, str):
        return value
    for (source, raw), surrogate in _STATE["keys"].items():
        if source == table and surrogate == value:
            return raw
    return None


def map_id(table: str, raw_id) -> int | None:
    return _to_int(table, raw_id)


def source_id(table: str, value) -> str | None:
    return _to_src(table, value)


def _cast(table: str, raw: dict) -> dict:
    to_sb = COL_TO_SB.get(table, {})
    row = {}
    for col, (kind, default) in TABLES[table].items():
        value = raw.get(to_sb.get(col, col))
        if value is None or value == "":
            row[col] = default
        elif kind == "int":
            try:
                row[col] = int(float(value))
            except (TypeError, ValueError):
                row[col] = value
        elif kind == "float":
            try:
                row[col] = float(value)
            except (TypeError, ValueError):
                row[col] = value
        else:
            row[col] = value
    skip = set(to_sb.values()) | set(TABLES[table])
    for key, value in raw.items():
        if key not in skip:
            row[key] = value
    return row


def _normalize_source_row(table: str, raw: dict) -> dict:
    if table not in TABLES or table == "settings":
        return dict(raw)
    row = _cast(table, raw)
    row["id"] = _to_int(table, raw.get("id"))
    for col, ref in FK_SOURCE_COL.get(table, {}).items():
        row[col] = _to_int(ref, raw.get(col)) if raw.get(col) else None
    if table == "products":
        unavailable = str(row.get("unavailable") or "").lower() == "true"
        row["active"] = 0 if unavailable else int(bool(row.get("active")))
    elif table == "orders":
        row["status"] = STATUS_MAP.get(row["status"], row["status"])
        row["created_at"] = _iso_stamp(row["created_at"])
        row["updated_at"] = _iso_stamp(raw.get("service_date") or raw.get("created_at"))
    return row


def _mapped(table: str) -> list[dict]:
    if table == "settings":
        return _settings_rows()
    source = _source(table)
    return [_normalize_source_row(table, row) for row in _fetch_raw(source)]


def read(table: str) -> list[dict]:
    if table not in TABLES:
        raise KeyError(f"unknown core table: {table}")
    with _LOCK:
        return deepcopy(_cached("cache", (_scope_key(), table),
                                lambda: _mapped(table)))


def get(table: str, row_id) -> dict | None:
    return next((row for row in read(table) if row["id"] == row_id), None)


def _payment_status(total, paid) -> str:
    try:
        total = float(total or 0)
        paid = float(paid or 0)
    except (TypeError, ValueError):
        return "pending"
    if paid >= total and total > 0:
        return "paid"
    if paid > 0:
        return "partial"
    return "pending"


def _brand_for(table: str, fields: dict) -> str:
    owner = write_brand()
    asked = fields.get("brand_id")
    if asked and active_brand() is not None and str(asked) != str(owner):
        # A client that names a store in the body while its request is scoped to
        # another one is either confused or probing. Either way the row must not
        # land in the other tenant's books.
        raise CrossTenantWrite(
            f"refusing to write {table} for {asked}: this request is scoped to {owner}")
    if asked:
        return str(asked)
    if table in {"order_items", "payments"}:
        parent = get("orders", fields.get("order_id"))
        if parent and parent.get("brand_id"):
            return parent["brand_id"]
    return owner


def _mapped_fields(table: str, fields: dict) -> dict:
    to_sb = COL_TO_SB.get(table, {})
    payload = {}
    for key, value in fields.items():
        ref = FK_SOURCE_COL.get(table, {}).get(key)
        if ref and value is not None:
            value = _to_src(ref, value)
        if table == "products" and key == "active":
            value = bool(value)
        payload[to_sb.get(key, key)] = value
    return payload


def _insert_defaults(table: str, fields: dict, payload: dict) -> None:
    payload["brand_id"] = _brand_for(table, fields)
    if table == "products":
        payload.setdefault("is_active", True)
        payload.setdefault("unavailable", False)
    elif table == "customers":
        if not payload.get("name"):
            payload["name"] = payload.get("phone") or "Walk-in customer"
        payload.setdefault("status", "active")
        payload.setdefault("tags", [])
        payload.setdefault("marketing_consent", False)
        payload.setdefault("opted_out", False)
    elif table == "orders":
        payload["status"] = STATUS_BACK.get(payload.get("status"), payload.get("status", "draft"))
        payload.setdefault("payment_status", _payment_status(
            payload.get("grand_total"), payload.get("amount_paid")))
        payload.setdefault("fees_total", 0)
        payload.setdefault("order_kind", "sale")
        payload.setdefault("amount_paid", 0)
    elif table == "order_items":
        payload.setdefault("line_discount", 0)
        payload.setdefault("cost_price", 0)
    elif table == "payments":
        payload.setdefault("status", "paid")
    if table in TIMESTAMP_TABLES:
        payload.setdefault("created_at", datetime.now(timezone.utc).isoformat())


def insert(table: str, **fields) -> dict:
    client = _sb()
    source = _source(table)
    if table == "settings":
        raise StoreError("settings are derived from brand_settings and are not writable")
    payload = _mapped_fields(table, fields)
    _insert_defaults(table, fields, payload)
    payload["id"] = _src_id(source, payload.get("id"))
    result = _execute(client.table(source).insert(payload), "insert", source)
    raw = dict(result.data[0]) if result.data else payload
    if table not in TABLES:
        _invalidate("raw_cache", source)
        return raw
    row = _normalize_source_row(table, raw)
    _invalidate("cache", table)
    _invalidate("raw_cache", source)
    return row


def _tenant_filter(query, source: str):
    """Restrict a mutation to the rows of the tenant in scope.

    An id is not authority: ``_STATE["keys"]`` maps surrogate ints to source ids
    globally on purpose, so without this predicate a scoped request that guessed
    another store's int could update or delete a row it can never read. Reads
    already carry the same filter in ``_fetch_raw``, which is why the ids are
    the only leak left.
    """
    scope = active_brand()
    if scope and source not in GLOBAL_TABLES:
        return query.eq("brand_id", scope)
    return query


def update_raw(source: str, row_id, fields: dict) -> dict | None:
    query = _tenant_filter(_sb().table(source).update(fields).eq("id", row_id),
                           source)
    result = _execute(query, "update", source)
    _invalidate("raw_cache", source)
    return dict(result.data[0]) if result.data else None


def delete_raw(source: str, **filters) -> None:
    query = _tenant_filter(_sb().table(source).delete(), source)
    for key, value in filters.items():
        query = query.eq(key, value)
    _execute(query, "delete", source)
    _invalidate("raw_cache", source)


def update(table: str, row_id, **fields) -> dict | None:
    if table not in TABLES:
        return update_raw(table, row_id, fields)
    source = _source(table)
    src = _to_src(source, row_id)
    if src is None:
        return None
    patch = _mapped_fields(table, fields)
    if table == "orders":
        if "status" in patch:
            patch["status"] = STATUS_BACK.get(patch["status"], patch["status"])
        if "amount_paid" in patch and "payment_status" not in patch:
            current = get(table, row_id) or {}
            patch["payment_status"] = _payment_status(
                current.get("total"), patch.get("amount_paid"))
    query = _tenant_filter(_sb().table(source).update(patch).eq("id", src), source)
    result = _execute(query, "update", source)
    if not result.data:
        return None
    row = _normalize_source_row(table, result.data[0])
    _invalidate("raw_cache", source)
    key = (_scope_key(), table)
    entry = _STATE["cache"].get(key)
    if entry is not None:
        # Patch this tenant's cached page instead of dropping it, keeping its
        # original age so the entry still expires on schedule.
        _STATE["cache"][key] = (
            entry[0], [row if item["id"] == row_id else item for item in entry[1]])
    return row


@contextmanager
def transaction():
    """Serialize a logical write sequence inside this process.

    Supabase REST does not expose a cross-request transaction through this client.
    """
    with _LOCK:
        yield
