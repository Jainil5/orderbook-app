"""Deterministic analytics. Every number here is computed from the Supabase
data; the AI layer only narrates this dict and never computes anything itself."""
from datetime import date, timedelta

import pandas as pd

from backend import db
STATUSES = ["open", "confirmed", "preparing", "ready", "delivered", "cancelled"]
_WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
_OPEN_STATUSES = ["open", "confirmed", "preparing", "ready"]

# The app's single data source: the Supabase project configured in .env.
SOURCE_TABLES = (
    "appointment_staff", "appointments", "attendance", "audit_log",
    "brand_members", "brand_settings", "brands", "crm_campaigns",
    "crm_complaints", "crm_interactions", "crm_loyalty_entries",
    "crm_loyalty_rules", "crm_memberships", "crm_reviews", "crm_segments",
    "customer_addresses", "customers", "expenses", "field_visits",
    "inventory_items", "inventory_movements", "leads", "offers",
    "order_items", "orders", "payments", "product_ingredients",
    "product_media", "product_variants", "products", "purchase_order_items",
    "purchase_orders", "refunds", "returns", "service_job_staff",
    "service_jobs", "services", "shifts", "shipments", "staff",
    "stock_adjustments", "suppliers", "tasks", "users",
)
_BRAND_PREFIXES = {"demo-brewery-cafe": "Brewery Cafe",
                   "demo-cubig-furniture": "Cubig Furniture",
                   "demo-chocofit": "ChocoFit", "demo-drip": "DRIP"}

# What each Supabase table offers and what analytics can be built from it.
# `maps` names the existing app metric the column feeds; `new` names analytics
# the column unlocks once wired; `unused` marks datasets not yet connected.
COLUMN_CATALOG: dict[str, dict] = {
    "orders": {
        "columns": {
            "id": "maps: order identity (string id -> surrogate int)",
            "brand_id": "new: per-brand filtering / brand comparison",
            "order_number": "maps: order_no",
            "status": "maps: status bucket — completed/delivered->delivered, cancelled/refunded->cancelled, draft/pending/confirmed->open",
            "payment_status": "new: receivables aging (paid/partial/pending/refunded)",
            "customer_id": "maps: customer join key; empty rows are walk-ins",
            "customer_name_snapshot": "maps: customer display label",
            "subtotal": "maps: subtotal",
            "discount_total": "maps: discount",
            "tax_total": "maps: tax",
            "fees_total": "new: fee surcharges excluded from margin",
            "grand_total": "maps: total",
            "notes": "unused so far: free text",
            "created_at": "maps: day/time series key",
            "table_tag": "new: floor/seat utilisation",
            "delivery_notes": "unused so far",
            "order_type": "new: channel mix (dine_in/takeaway/delivery/online)",
            "service_date": "new: fulfilment-date vs order-date lag",
            "guests": "new: covers per dine-in, revenue per cover",
            "delivery_address": "new: delivery geography",
            "payment_method": "maps: payment mix",
            "payment_reference": "unused so far",
            "deposit_percent": "new: prepayment policy effectiveness",
            "amount_paid": "maps: paid_amount -> outstanding receivables",
            "offer_code_snapshot": "new: promo attribution / discount effectiveness",
            "public_token": "unused so far",
            "parent_order_id": "new: split/repeat order chains",
            "order_kind": "new: sale vs adjustment breakdown",
        },
        "analyses": ["revenue/orders/AOV/margin trends", "channel mix",
                     "covers & revenue per cover", "receivables & deposits",
                     "promo attribution", "per-brand comparison"],
    },
    "order_items": {
        "columns": {
            "id": "maps: line identity",
            "brand_id": "maps: brand scope",
            "order_id": "maps: order join key",
            "product_id": "maps: product join key",
            "product_name_snapshot": "maps: name (line label)",
            "quantity": "maps: qty",
            "unit_price": "maps: unit_price",
            "line_discount": "new: line-level discounting depth",
            "line_total": "maps: line_total",
            "product_image_url_snapshot": "unused by analytics (UI)",
            "modifier_labels": "new: add-on attach rate & premium capture",
            "variant_id": "new: variant size/colour demand",
        },
        "analyses": ["top products & low-margin lines", "modifier attach revenue",
                     "variant demand", "line discount leakage"],
    },
    "products": {
        "columns": {
            "id": "maps: product identity",
            "brand_id": "maps: brand scope",
            "name": "maps: name",
            "description": "unused so far",
            "sku": "maps: sku",
            "category": "maps: category rollups",
            "price": "maps: price",
            "cost_price": "maps: cost_price -> margin",
            "unit": "new: unit-aware stock reporting",
            "is_active": "maps: active",
            "default_discount_percent": "new: markdown exposure",
            "image_url": "unused by analytics (UI)",
            "stock_qty": "new: stock cover / sell-through",
            "low_stock_threshold": "new: replenishment alerts",
            "wholesale_price": "new: channel pricing spread",
            "modifiers_json": "new: modifier menu structure/pricing",
            "unavailable": "new: availability downtime impact",
        },
        "analyses": ["margin by category", "stock cover & low-stock alerts",
                     "wholesale vs retail spread", "menu availability"],
    },
    "customers": {
        "columns": {
            "id": "maps: customer identity",
            "brand_id": "maps: brand scope",
            "name": "maps: name",
            "email": "unused so far",
            "phone": "maps: phone (identity key)",
            "notes": "unused so far",
            "price_tier": "new: tiered-pricing uptake",
            "status": "new: active/inactive customer base",
            "source": "new: acquisition channel value",
            "tags": "new: segment tags (vip/regular) rollups",
            "address": "new: geography",
            "date_of_birth": "new: age bands, birthday campaigns",
            "gender": "new: demographic split",
            "created_at": "new: cohort/retention curves",
            "marketing_consent": "new: campaign reach",
            "opted_out": "new: churn signal",
            "custom_fields": "unused so far",
        },
        "analyses": ["top customers", "acquisition source ROI", "cohort retention",
                     "segment/tag rollups", "consent reach"],
    },
    "payments": {
        "columns": {"id": "key", "brand_id": "scope", "order_id": "join",
                    "amount": "money", "method": "UPI/Card/Cash mix",
                    "status": "paid/pending", "created_at": "timing",
                    "split_label": "split payments", "notes": "free text"},
        "analyses": ["NEW: collections vs receivables reconciliation, split-payment "
                     "behaviour, settlement lag, method-level cash flow"],
        "status": "unused so far",
    },
    "returns": {
        "columns": {"id": "key", "brand_id": "scope", "order_id": "join",
                    "order_item_id": "line join", "variant_id": "variant join",
                    "product_name_snapshot": "label", "quantity": "units",
                    "kind": "refund/replace", "status": "requested/refunded",
                    "reason": "size/quality/…", "refund_amount": "money",
                    "note": "free text", "created_at": "timing", "resolved_at": "lag"},
        "analyses": ["NEW: return rate by product/reason, refund leakage, "
                     "resolution time"],
        "status": "unused so far",
    },
    "shipments": {
        "columns": {"id": "key", "brand_id": "scope", "order_id": "join",
                    "address_id": "geo join", "carrier": "carrier mix",
                    "service": "surface/air", "status": "delivery funnel",
                    "tracking_number": "ops", "fee": "shipping cost",
                    "eta_days": "promise", "shipped_at": "pickup lag",
                    "delivered_at": "actual transit", "note": "free text",
                    "created_at": "timing"},
        "analyses": ["NEW: promised vs actual delivery days, carrier scorecard, "
                     "shipping cost share"],
        "status": "unused so far",
    },
    "expenses": {
        "columns": {"id": "key", "brand_id": "scope", "date": "period",
                    "category": "rent/salaries/marketing/…", "vendor": "payee",
                    "description": "detail", "amount": "money",
                    "payment_method": "outflow mix", "tax_amount": "input tax",
                    "is_recurring": "fixed vs variable", "reference": "doc",
                    "source": "manual/imported", "po_id": "PO join",
                    "created_at": "timing"},
        "analyses": ["NEW: true net profit (gross margin minus opex), fixed vs "
                     "variable cost split, expense category trends"],
        "status": "unused so far",
    },
    "inventory_items": {
        "columns": {"id": "key", "brand_id": "scope", "name": "raw material",
                    "category": "Bakery/Dairy/…", "unit": "measure",
                    "units_per_pack": "pack math", "cost_per_pack": "input cost",
                    "stock_packs": "on hand", "low_stock_packs": "reorder point",
                    "storage": "ambient/chilled", "note": "free text"},
        "analyses": ["NEW: raw-material stock cover, reorder alerts, input "
                     "cost inflation"],
        "status": "unused so far",
    },
    "product_ingredients": {
        "columns": {"id": "key", "brand_id": "scope", "product_id": "menu join",
                    "item_id": "inventory join", "qty_per_sale": "consumption",
                    "note": "free text"},
        "analyses": ["NEW: theoretical ingredient cost per menu item vs actual, "
                     "ingredient depletion forecasting from sales"],
        "status": "unused so far",
    },
    "purchase_orders": {
        "columns": {"id": "key", "brand_id": "scope", "po_number": "doc",
                    "supplier_id": "supplier join", "status": "PO funnel",
                    "payment_status": "payable state", "created_at": "timing",
                    "ordered_at": "placement", "expected_at": "promise date",
                    "received_at": "actual receipt", "note": "free text"},
        "analyses": ["NEW: supplier lead-time reliability, open payables, "
                     "procurement spend trend"],
        "status": "unused so far",
    },
    "purchase_order_items": {
        "columns": {"id": "key", "brand_id": "scope", "po_id": "PO join",
                    "inventory_item_id": "item join", "item_name_snapshot": "label",
                    "packs_ordered": "demand", "packs_received": "fill",
                    "cost_per_pack": "price"},
        "analyses": ["NEW: supplier fill rate (ordered vs received), pack cost "
                     "movement"],
        "status": "unused so far",
    },
    "suppliers": {
        "columns": {"id": "key", "brand_id": "scope", "name": "label",
                    "category": "supply category", "contact_name": "contact",
                    "phone": "contact", "email": "contact", "gstin": "tax id",
                    "lead_time_days": "promised lead time",
                    "payment_terms": "cod/credit", "status": "active/onboard",
                    "note": "free text", "created_at": "onboarding"},
        "analyses": ["NEW: supplier spend concentration, promised vs actual "
                     "lead time, terms mix"],
        "status": "unused so far",
    },
    "crm_reviews": {
        "columns": {"id": "key", "brand_id": "scope", "customer_id": "join",
                    "source": "Google/Zomato/…", "rating": "1-5", "text": "voice",
                    "reviewed_at": "timing", "response_text": "response SLA",
                    "responded_at": "response lag", "sentiment": "pos/neu/neg",
                    "tags": "topic tags", "staff_mentioned": "staff NPS",
                    "internal_notes": "ops", "status": "review funnel",
                    "complaint_*": "complaint tracking fields",
                    "order_ids": "order join", "ordered_items_json": "basket at complaint"},
        "analyses": ["NEW: rating trend & sentiment mix, response SLA, complaint "
                     "severity breakdown, staff praise/criticism, revenue at risk "
                     "from complaints"],
        "status": "unused so far",
    },
    "leads": {
        "columns": {"id": "key", "brand_id": "scope", "contact_name": "label",
                    "phone": "contact", "email": "contact", "source": "acquisition",
                    "requirement": "deal size driver", "site_address": "geo",
                    "stage": "funnel stage", "estimated_value": "pipeline ₹",
                    "owner_staff_id": "rep join", "next_action_at": "follow-up SLA",
                    "quotation_number": "doc", "created_at": "entry date",
                    "converted_customer_id": "conversion join", "converted_at": "win date"},
        "analyses": ["NEW: funnel conversion by stage/source, pipeline value, "
                     "win rate & time-to-close, rep performance"],
        "status": "unused so far",
    },
    "crm_campaigns": {
        "columns": {"id": "key", "brand_id": "scope", "name": "label",
                    "description": "detail", "type": "winback/offer/…",
                    "channel": "whatsapp/…", "offer_id": "offer join",
                    "starts_at": "window", "ends_at": "window", "status": "state",
                    "consent_required": "reach constraint",
                    "messages_sent": "funnel", "delivered": "funnel",
                    "responded": "funnel", "redeemed": "funnel",
                    "revenue_attributed": "ROI", "delivery": "integration state",
                    "created_at": "timing", "updated_at": "timing"},
        "analyses": ["NEW: campaign funnel rates (deliverability→response→redemption), "
                     "attributed revenue ROI by type/channel"],
        "status": "unused so far",
    },
    "offers": {
        "columns": {"id": "key", "brand_id": "scope", "name": "label", "code": "join",
                    "discount_type": "percent/flat", "discount_value": "depth",
                    "scope": "order/category/product", "scope_value": "target",
                    "min_order_amount": "basket floor", "max_discount": "cap",
                    "starts_at": "window", "ends_at": "window", "is_active": "state",
                    "redemption_count": "uptake", "usage_limit": "budget"},
        "analyses": ["NEW: offer redemption rates, discount cost vs attributed "
                     "revenue (joins orders.offer_code_snapshot)"],
        "status": "unused so far",
    },
    "crm_loyalty_entries": {
        "columns": {"id": "key", "brand_id": "scope", "customer_id": "join",
                    "kind": "earn/burn/bonus", "points": "points flow",
                    "reason": "context", "order_id": "order join",
                    "expires_at": "breakage", "created_at": "timing"},
        "analyses": ["NEW: points liability & breakage, redemption-driven repeat "
                     "rate, member spend uplift"],
        "status": "unused so far",
    },
    "crm_loyalty_rules": {
        "columns": {"brand_id": "scope", "earn_mode": "per_amount/per_order",
                    "earn_amount_per_point": "earn rate", "earn_points_per_order": "earn rate",
                    "point_value": "₹ per point", "expiry_days": "breakage window",
                    "redemption_enabled": "state", "tiers_json": "tier thresholds/perks"},
        "analyses": ["NEW: program cost modelling from tier thresholds"],
        "status": "unused so far",
    },
    "crm_memberships": {
        "columns": {"id": "key", "brand_id": "scope", "customer_id": "join",
                    "tier_id": "tier join", "started_at": "enrolment",
                    "expires_at": "renewal", "status": "active/lapsed",
                    "notes": "free text"},
        "analyses": ["NEW: tier penetration, member vs non-member spend, renewal "
                     "pipeline"],
        "status": "unused so far",
    },
    "crm_segments": {
        "columns": {"id": "key", "brand_id": "scope", "name": "label",
                    "description": "definition", "rules_json": "rule criteria",
                    "pinned": "UI", "created_at": "timing", "updated_at": "timing"},
        "analyses": ["NEW: segment sizes & segment revenue when rules are "
                     "evaluated against orders/customers"],
        "status": "unused so far",
    },
    "crm_interactions": {
        "columns": {"id": "key", "brand_id": "scope", "customer_id": "join",
                    "lead_id": "lead join", "type": "call/whatsapp/…",
                    "summary": "log", "detail": "log", "occurred_at": "timing",
                    "staff_id": "rep join", "outcome": "result",
                    "next_follow_up_at": "SLA", "task_id": "task join",
                    "attachment_url": "media"},
        "analyses": ["NEW: contact frequency vs conversion, follow-up compliance, "
                     "touchpoints per deal"],
        "status": "unused so far",
    },
    "appointments": {
        "columns": {"id": "key", "brand_id": "scope", "title": "label",
                    "customerId": "join", "staff_ids": "staff join",
                    "startsAt": "slot", "endsAt": "slot", "location": "room",
                    "serviceId": "service join", "status": "scheduled/completed/no-show",
                    "notes": "free text"},
        "analyses": ["NEW: appointment no-show rate, utilisation per staff/room, "
                     "service demand"],
        "status": "unused so far",
    },
    "services": {
        "columns": {"id": "key", "brand_id": "scope", "name": "label",
                    "description": "detail", "durationMinutes": "capacity",
                    "price": "revenue", "isActive": "state"},
        "analyses": ["NEW: service revenue & capacity planning"],
        "status": "unused so far",
    },
    "service_jobs": {
        "columns": {"id": "key", "brand_id": "scope", "serviceId": "join",
                    "customerId": "join", "staff_ids": "staff join",
                    "status": "job funnel", "scheduledAt": "timing", "notes": "free text"},
        "analyses": ["NEW: job pipeline (requested→scheduled→done)"],
        "status": "unused so far",
    },
    "staff": {
        "columns": {"id": "key", "brand_id": "scope", "name": "label", "role": "role mix",
                    "phone": "contact", "email": "contact", "status": "active",
                    "availability": "state", "created_at": "tenure"},
        "analyses": ["NEW: revenue per staff (via attendance/interactions joins), "
                     "roster coverage"],
        "status": "unused so far",
    },
    "shifts": {
        "columns": {"id": "key", "brand_id": "scope", "staffId": "join",
                    "date": "day", "start": "hours", "end": "hours", "note": "free text"},
        "analyses": ["NEW: scheduled labour hours vs daily revenue"],
        "status": "unused so far",
    },
    "attendance": {
        "columns": {"id": "key", "brand_id": "scope", "staffId": "join", "date": "day",
                    "status": "present/absent/leave", "checkIn": "actual hours",
                    "checkOut": "actual hours", "shiftId": "plan join",
                    "note": "free text", "created_at": "timing"},
        "analyses": ["NEW: planned vs worked hours, lateness, absentee rate"],
        "status": "unused so far",
    },
    "tasks": {
        "columns": {"id": "key", "brand_id": "scope", "title": "label",
                    "description": "detail", "assigneeStaffId": "join",
                    "customerId": "join", "priority": "urgency", "dueAt": "SLA",
                    "status": "open/done"},
        "analyses": ["NEW: task completion & overdue rate per staff"],
        "status": "unused so far",
    },
    "field_visits": {
        "columns": {"id": "key", "brand_id": "scope", "customerId": "join",
                    "staffId": "join", "purpose": "context", "status": "planned/completed",
                    "checkInAt": "timing", "checkOutAt": "duration", "report": "notes"},
        "analyses": ["NEW: visit completion rate, field coverage of top accounts"],
        "status": "unused so far",
    },
    "product_variants": {
        "columns": {"id": "key", "brand_id": "scope", "product_id": "join",
                    "sku": "variant sku", "size": "size demand", "colour": "colour demand",
                    "colour_hex": "UI", "stock_qty": "variant stock",
                    "price": "variant price", "is_active": "state"},
        "analyses": ["NEW: variant sell-through, dead variants, size curve"],
        "status": "unused so far",
    },
    "product_media": {
        "columns": {"id": "key", "brand_id": "scope", "product_id": "join",
                    "url": "asset", "kind": "primary/gallery", "alt": "a11y",
                    "position": "order"},
        "analyses": ["NEW: catalogue completeness (products lacking media)"],
        "status": "unused so far",
    },
    "customer_addresses": {
        "columns": {"id": "key", "brand_id": "scope", "customer_id": "join",
                    "label": "home/work", "line1": "geo", "city": "geo",
                    "state": "geo", "pincode": "geo", "is_default": "primary addr"},
        "analyses": ["NEW: delivery geography concentration, multi-address accounts"],
        "status": "unused so far",
    },
    "brands": {
        "columns": {"id": "key", "code": "short code", "name": "brand label",
                    "order_number_prefix": "prefix"},
        "analyses": ["NEW: brand registry for multi-brand rollups/filters"],
        "status": "unused so far",
    },
    "brand_settings": {
        "columns": {"brand_id": "scope", "currency_code": "currency",
                    "tax_rate_percent": "tax config", "receipt_header": "config",
                    "receipt_footer": "config", "contact_email": "config",
                    "contact_phone": "config", "quotation_builder_enabled": "feature",
                    "brand_website_url": "config", "api_url": "config",
                    "block_oversell": "policy", "working_hours_json": "capacity"},
        "analyses": ["NEW: per-brand tax/currency handling, trading-hours "
                     "utilisation"],
        "status": "unused so far",
    },
}


def catalog() -> dict:
    """Column inventory + what analytics each Supabase dataset powers."""
    tables = {}
    if db.is_connected():
        for name in SOURCE_TABLES:
            try:
                rows = db.read_raw(name)
            except Exception:
                continue
            columns = list(rows[0].keys()) if rows else \
                list(COLUMN_CATALOG.get(name, {}).get("columns", {}))
            entry = COLUMN_CATALOG.get(name, {})
            tables[name] = {
                "table": name,
                "columns": columns,
                "column_notes": entry.get("columns", {}),
                "analyses": entry.get("analyses", []),
                "status": "connected" if name in db.SOURCE_TABLES.values() \
                    or name == "settings" else entry.get("status", "unused so far"),
                "rows": len(rows),
            }
    brands = [{"id": bid, "name": _BRAND_PREFIXES.get(bid, bid)}
              for bid in sorted({r["brand_id"] for r in db.read("orders") if r.get("brand_id")})]
    if not brands and db.is_connected():
        # Nothing loaded yet: the brand registry itself lists the brands.
        brands = [{"id": r["id"], "name": r["name"]}
                  for r in db.read_raw("brands")]
    return {"datasets": tables, "brands": brands,
            "core_tables": list(db.TABLES),
            "counts": {t: len(db.read(t)) for t in ("products", "customers",
                                                    "orders", "order_items")}}


def _iso_day(value) -> str:
    """Normalize '2026-11-12T09:40Z' to the core '%Y-%m-%d %H:%M:%S' stamp.

    A plain date gets midnight, so every consumer that parses created_at
    (risk ages, weekday splits) sees one consistent format."""
    text = str(value)
    stamp = text[:10]
    try:
        day = date.fromisoformat(stamp)
    except ValueError:
        return text
    if len(text) > 11 and text[10] in " T":
        clock = text[11:19].replace("T", "")
        return f"{day} {clock}" if len(clock) == 8 and clock.replace(":", "").isdigit() \
            else f"{day} 00:00:00"
    return f"{day} 00:00:00"


def reload(reconnect: bool = True) -> dict:
    """Drop cached reads and report what this scope actually holds.

    A request that named its tenant only clears the caches: reconnecting would
    reset the *process* scope to the deployment default, so reloading the
    furniture store's dashboard would silently retarget the cafe's next
    unscoped request. With no request tenant the process scope is re-applied,
    which is what undoes the unscoped connection that blended four businesses
    into one dashboard. ``reconnect=False`` keeps an injected client in place
    for tests.
    """
    tenant = db.tenant()
    if tenant:
        db.clear_cache()
        st = db.status()
    else:
        brand = db.app_brand()
        if reconnect:
            st = db.connect(brand=brand)
            if not st["connected"]:
                raise db.StoreError(f"Supabase connection failed: {st['error']}")
        else:
            db.set_brand(brand)
            st = db.status()
    counts = {t: len(db.read(t))
              for t in ("products", "customers", "orders", "order_items")}
    per_brand: dict[str, int] = {}
    for row in db.read("orders"):
        key = row.get("brand_id")
        per_brand[key] = per_brand.get(key, 0) + 1
    labels = sorted({(r.get("name") or "").strip() for r in db.read("customers")
                     if r.get("name")})[:3]
    return {"loaded": True, "source": "supabase", "brand": st["brand"],
            "default_brand": st["default_brand"],
            "products": counts["products"], "customers": counts["customers"],
            "orders": counts["orders"], "order_items": counts["order_items"],
            "sample_customers": labels, "orders_per_brand": per_brand}


def resolve_range(days: int = 30, date_from: str | None = None, date_to: str | None = None) -> dict:
    """ISO day ranges, inclusive. Also builds the equal-length window before them."""
    to = date.fromisoformat(date_to) if date_to else date.today()
    if date_from:
        start = date.fromisoformat(date_from)
    else:
        start = to - timedelta(days=max(days, 1) - 1)
    span = (to - start).days + 1
    prev_to = start - timedelta(days=1)
    prev_start = prev_to - timedelta(days=span - 1)
    return {
        "from": start.isoformat(), "to": to.isoformat(), "days": span,
        "prev_from": prev_start.isoformat(), "prev_to": prev_to.isoformat(),
    }


def _num(frame: pd.DataFrame, *cols: str) -> None:
    for col in cols:
        if col in frame.columns:
            frame[col] = pd.to_numeric(frame[col], errors="coerce").fillna(0.0)


def _frames() -> dict[str, pd.DataFrame]:
    """Load every table once per request, with stable columns even when empty.
    Extra Supabase columns ride along on top of the core schema — but only
    where the core schema does not already hold that name (a fetched row keeps
    its own brand_id column; inventing a duplicate would break the groupby)."""
    frames = {}
    for t in ("orders", "order_items", "products", "customers"):
        rows = db.read(t)
        base = pd.DataFrame(rows, columns=db.columns(t))
        cols = set(db.columns(t))
        extra_names = sorted({k for r in rows for k in r if k not in cols})
        extras = pd.DataFrame([[r.get(k) for k in extra_names] for r in rows],
                              index=base.index, columns=extra_names)
        frames[t] = pd.concat([base, extras], axis=1)
    orders = frames["orders"]
    _num(orders, "subtotal", "discount", "tax", "total", "paid_amount",
         "fees_total", "guests", "amount_paid", "deposit_percent")
    orders["day"] = orders["created_at"].astype(str).str.slice(0, 10)
    items = frames["order_items"]
    _num(items, "qty", "unit_price", "cost_price", "line_total", "line_discount")
    products = frames["products"]
    _num(products, "price", "cost_price", "active", "stock_qty", "low_stock_threshold")
    # A line with no stored cost takes the catalogue cost. order_items only
    # carries cost_price once migration 001 has run, and without this fallback
    # every dashboard reports revenue as profit while the sales brief does not.
    no_cost = items["cost_price"] <= 0
    items.loc[no_cost, "cost_price"] = (
        items.loc[no_cost, "product_id"].map(
            dict(zip(products["id"], products["cost_price"]))).fillna(0.0))
    items["profit"] = items["line_total"] - items["cost_price"] * items["qty"]
    return frames


def _live_in(orders: pd.DataFrame, rng_from: str, rng_to: str) -> pd.DataFrame:
    """Non-cancelled orders created inside the inclusive day range."""
    return orders[(orders["status"] != "cancelled")
                  & orders["day"].between(rng_from, rng_to)]


def _totals(orders: pd.DataFrame, items: pd.DataFrame, rng_from: str, rng_to: str) -> dict:
    live = _live_in(orders, rng_from, rng_to)
    lines = items[items["order_id"].isin(set(live["id"]))]
    cancelled = int(((orders["status"] == "cancelled")
                     & orders["day"].between(rng_from, rng_to)).sum())

    count = int(len(live))
    revenue = round(float(live["total"].sum()), 2)
    profit = round(float(lines["profit"].sum()), 2)
    all_orders = count + cancelled
    return {
        "revenue": revenue,
        "orders": count,
        "units": int(lines["qty"].sum()),
        "aov": round(revenue / count, 2) if count else 0.0,
        "gross_profit": profit,
        "margin_pct": round(profit / revenue * 100, 1) if revenue else 0.0,
        "discounts": round(float(live["discount"].sum()), 2),
        "tax": round(float(live["tax"].sum()), 2),
        "outstanding": round(float((live["total"] - live["paid_amount"]).sum()), 2),
        "avg_lines_per_order": round(len(lines) / count, 2) if count else 0.0,
        "cancelled": cancelled,
        "cancelled_pct": round(cancelled / all_orders * 100, 1) if all_orders else 0.0,
    }


def _pct(now: float, prev: float) -> float | None:
    if not prev:
        return None
    return round((now - prev) / prev * 100, 1)


def snapshot(days: int = 30, date_from: str | None = None, date_to: str | None = None) -> dict:
    rng = resolve_range(days, date_from, date_to)
    frames = _frames()
    orders, items = frames["orders"], frames["order_items"]
    products, customers = frames["products"], frames["customers"]

    cur = _totals(orders, items, rng["from"], rng["to"])
    prev = _totals(orders, items, rng["prev_from"], rng["prev_to"])

    in_range = orders[orders["day"].between(rng["from"], rng["to"])]
    live = _live_in(orders, rng["from"], rng["to"])
    lines = items[items["order_id"].isin(set(live["id"]))]

    daily = [
        {"day": day, "revenue": round(float(g["total"].sum()), 2), "orders": int(len(g))}
        for day, g in live.groupby("day")
    ]
    daily.sort(key=lambda r: r["day"])

    by_product = lines.groupby("name").agg(
        units=("qty", "sum"), revenue=("line_total", "sum"), profit=("profit", "sum"))
    top_products = [
        {"product": name, "units": int(r["units"]),
         "revenue": round(float(r["revenue"]), 2), "profit": round(float(r["profit"]), 2)}
        for name, r in by_product.sort_values("revenue", ascending=False).head(8).iterrows()
    ]
    with_volume = by_product[by_product["units"] >= 3].copy()
    with_volume["margin_pct"] = [
        round(float(r["profit"]) / float(r["revenue"]) * 100, 1) if r["revenue"] > 0 else 0.0
        for _, r in with_volume.iterrows()
    ]
    low_margin_products = [
        {"product": name, "units": int(r["units"]), "revenue": round(float(r["revenue"]), 2),
         "profit": round(float(r["profit"]), 2), "margin_pct": float(r["margin_pct"])}
        for name, r in with_volume.sort_values("margin_pct").head(5).iterrows()
    ]

    categorized = lines.merge(
        products[["id", "category"]].rename(columns={"id": "product_id"}),
        on="product_id", how="left")
    categorized["category"] = categorized["category"].fillna("Other")
    categories = [
        {"category": cat, "units": int(g["qty"].sum()),
         "revenue": round(float(g["line_total"].sum()), 2)}
        for cat, g in categorized.groupby("category")
    ]
    categories.sort(key=lambda r: r["revenue"], reverse=True)

    statuses = [
        {"status": status, "orders": int(len(g)), "value": round(float(g["total"].sum()), 2)}
        for status, g in in_range.groupby("status")
    ]
    statuses.sort(key=lambda r: r["orders"], reverse=True)

    payments = [
        {"payment_method": method, "orders": int(len(g)),
         "collected": round(float(g["paid_amount"].sum()), 2)}
        for method, g in live.groupby("payment_method")
    ]
    payments.sort(key=lambda r: r["collected"], reverse=True)

    people = customers[["id", "name", "phone"]].copy()
    # A record opened at the counter may hold only a number; the AI facts must
    # never carry a blank name for the model to invent something for.
    display = people["name"].fillna("").astype(str).str.strip()
    display = display.where(display != "", people["phone"].fillna("").astype(str))
    people["customer"] = display.where(display != "", "Customer " + people["id"].astype(str))
    named = live.merge(
        people.rename(columns={"id": "customer_id"})[["customer_id", "customer"]],
        on="customer_id", how="inner")
    top_customers = [
        {"customer": g["customer"].iloc[0], "orders": int(len(g)),
         "revenue": round(float(g["total"].sum()), 2)}
        for _, g in named.groupby("customer_id")
    ]
    top_customers.sort(key=lambda r: r["revenue"], reverse=True)
    top_customers = top_customers[:5]

    walkin_rows = live[live["customer_id"].isna()]
    walkins = {"orders": int(len(walkin_rows)),
               "revenue": round(float(walkin_rows["total"].sum()), 2)}

    # --- Supabase-only breakdowns; each degrades to [] without those columns ---
    def _by(frame: pd.DataFrame, col: str, value_col: str = "total") -> list[dict]:
        if col not in frame.columns:
            return []
        rows = [{"key": str(key), "orders": int(len(g)),
                 "revenue": round(float(g[value_col].sum()), 2)}
                for key, g in frame.groupby(col) if str(key) not in ("", "nan", "None")]
        return sorted(rows, key=lambda r: r["revenue"], reverse=True)

    channels = _by(live, "channel")
    brands = _by(live, "brand_id")
    # Payment state: use the demo's payment_status when loaded; otherwise
    # derive it from how much of the total has actually been paid.
    states = live["payment_status"].astype(str) \
        if "payment_status" in live.columns else pd.Series(
            ["paid" if p >= t > 0 else "partial" if p > 0 else "pending"
             for p, t in zip(live["paid_amount"], live["total"])], index=live.index)
    payment_states = [
        {"key": state, "orders": int(len(g)),
         "revenue": round(float(live.loc[g.index, "total"].sum()), 2)}
        for state, g in live.assign(payment_status=states).groupby("payment_status")
        if state not in ("", "nan", "None")]
    payment_states.sort(key=lambda r: r["revenue"], reverse=True)

    covers = None
    if "guests" in live.columns and (live["guests"] > 0).any():
        seated = live[live["guests"] > 0]
        cover_count = float(seated["guests"].sum())
        covers = {"guests": int(cover_count),
                  "orders": int(len(seated)),
                  "revenue": round(float(seated["total"].sum()), 2),
                  "revenue_per_cover": round(float(seated["total"].sum()) / cover_count, 2)
                  if cover_count else 0.0}

    receivables = None
    if "payment_status" in live.columns:
        unpaid = live[(live["payment_status"].isin(["pending", "partial"]))
                      & (live["total"] > 0)]
        deposits = round(float((unpaid["total"] * unpaid["deposit_percent"] / 100.0).sum()), 2) \
            if "deposit_percent" in unpaid.columns else 0.0
        receivables = {"orders": int(len(unpaid)),
                       "amount": round(float((unpaid["total"] - unpaid["paid_amount"]).sum()), 2),
                       "deposits_held": deposits}

    tags = []
    customers_x = frames["customers"]
    # `named` merges whole customer rows in, so its tags column can be
    # shadowed by the numeric customers.id left over from the merge.
    tag_of = customers_x.set_index("id")["tags"] if "tags" in customers_x.columns else None
    if tag_of is not None and not named.empty:
        # Supabase delivers tags as a real JSON array (or a delimited string);
        # str() of a list would leak brackets and quotes into the group keys.
        def _tag_list(value):
            if isinstance(value, (list, tuple)):
                return [str(t) for t in value]
            return str(value or "").split(",")
        values = named["customer_id"].map(tag_of)
        exploded = named.assign(tag=values.map(_tag_list)).explode("tag")
        exploded["tag"] = exploded["tag"].astype(str).str.strip().str.lower()
        for tag, g in exploded[exploded["tag"] != ""].groupby("tag"):
            tags.append({"tag": tag, "customers": int(g["customer_id"].nunique()),
                         "revenue": round(float(g["total"].sum()), 2)})
        tags.sort(key=lambda r: r["revenue"], reverse=True)

    inventory = []
    if "stock_qty" in products.columns and "low_stock_threshold" in products.columns:
        stocked = products[(products["active"] == 1)
                           & (products["low_stock_threshold"] > 0)
                           & products["stock_qty"].notna()]
        for _, p in stocked.iterrows():
            inventory.append({"product": p["name"], "category": p["category"],
                              "stock": int(p["stock_qty"]),
                              "low_stock_at": int(p["low_stock_threshold"]),
                              "below_threshold": bool(p["stock_qty"] <= p["low_stock_threshold"])})
        inventory.sort(key=lambda r: (not r["below_threshold"], r["stock"]))
        inventory = inventory[:8]

    weekday = []
    if not live.empty:
        dow = (pd.to_datetime(live["created_at"]).dt.day_of_week + 1) % 7  # Sun=0
        for d, g in live.assign(dow=dow).groupby("dow"):
            weekday.append({"day": _WEEKDAYS[int(d)],
                            "revenue": round(float(g["total"].sum()), 2),
                            "orders": int(len(g))})
        weekday.sort(key=lambda r: _WEEKDAYS.index(r["day"]))

    by_day = sorted(daily, key=lambda r: r["revenue"])
    return {
        "range": rng,
        "totals": cur,
        "previous": {k: prev[k] for k in ("revenue", "orders", "aov", "margin_pct")},
        "change": {
            "revenue_pct": _pct(cur["revenue"], prev["revenue"]),
            "orders_pct": _pct(cur["orders"], prev["orders"]),
            "aov_pct": _pct(cur["aov"], prev["aov"]),
            "margin_pts": round(cur["margin_pct"] - prev["margin_pct"], 1),
        },
        "daily": daily,
        "best_day": by_day[-1] if by_day else None,
        "worst_day": by_day[0] if by_day else None,
        "top_products": top_products,
        "low_margin_products": low_margin_products,
        "categories": categories,
        "statuses": statuses,
        "payments": payments,
        "top_customers": top_customers,
        "walkins": walkins,
        "weekday": weekday,
        "channels": channels,
        "brands": brands,
        "payment_states": payment_states,
        "covers": covers,
        "receivables": receivables,
        "customer_tags": tags[:6],
        "inventory_watch": inventory,
    }


def today_view() -> dict:
    """Compact numbers for the dashboard header."""
    t = date.today().isoformat()
    frames = _frames()
    orders, items, products = frames["orders"], frames["order_items"], frames["products"]
    day = _totals(orders, items, t, t)
    open_orders = (orders[orders["status"].isin(_OPEN_STATUSES)]
                   .sort_values("created_at", ascending=False)
                   .head(25)[["id", "order_no", "status", "total", "paid_amount", "created_at"]]
                   .to_dict(orient="records"))
    below_cost = (products[(products["active"] == 1)
                           & (products["cost_price"] >= products["price"])]
                  .sort_values("name")[["id", "name", "category", "price", "cost_price"]]
                  .to_dict(orient="records"))
    return {"today": day, "open_orders": open_orders, "below_cost_products": below_cost}
