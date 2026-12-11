# OrderBook API

Base `http://127.0.0.1:8502` — started with:

```bash
.venv/bin/python -m uvicorn backend.main:app --port 8502
```

No auth, JSON both ways. Swagger UI at `/docs`, machine-readable schema at
`/openapi.json`. `backend/main.py` is the route layer; the logic lives in
`backend/route_models/` (deterministic) and `backend/agents/` (LLM).

**Conventions**

- Call `GET /api/health` first. It answers whether the store is reachable, whether
  the model is configured, and which migrations are still outstanding.
- Money is a plain number in the store currency. Every intelligence payload also
  carries `currency` (`INR`) and `currency_symbol` (`₹`), and `/api/health → currency`
  answers the same. Dates are `YYYY-MM-DD` or `YYYY-MM-DD HH:MM:SS` local, unless the
  field is a Supabase timestamp (`…T…+00:00`).
- Period over period change comes twice: `change` holds the percentage numbers,
  `change_text` holds them phrased ("up 415.1%", "no comparable previous period").
  Use `change_text` in prose instead of dividing two totals yourself.
- Two id spaces. `id`/`customer_id`/`product_id` on core objects are per-process
  ints; Supabase text ids (`"p16"`, `"o-BC-1057"`, `"bc-rev-1b"`,
  `"demo-brewery-cafe"`) appear in `brand_id`, in `ai_reviewer` payloads and in the
  reviews report. `POST /api/reviews` takes an int `customer_id`;
  `POST /api/reviews/analyze` takes a Supabase string one.
- Errors are `{"detail": "…"}`: `404` unknown id or unknown brand, `409` duplicate —
  or a header and a `?brand=` that name different stores, `422` your input,
  `403` a write that names another tenant's row, `503` Supabase or the model down.
- LLM routes take 3–50 s and cost a model call. Every one of them has a free,
  instant deterministic twin — use the twin unless you need prose.
- Demos below are real responses from the live store, trimmed where shown as `…`.
  They are the cafe's figures — `demo-brewery-cafe` was the default store when they were
  captured, and `-H 'X-Brand-Id: demo-brewery-cafe'` reproduces them now that the
  default is `demo-cubig-furniture`.
  The write routes (`POST /api/orders`, `PATCH /api/orders/{order_id}`,
  `POST/PUT/DELETE /api/products`, `POST /api/customers`, `POST /api/reviews`) were
  deliberately not run against your data: their demos show the request to send and the
  object they return.

**Tenancy**

One Supabase project holds every store (`demo-brewery-cafe`, `demo-chocofit`,
`demo-cubig-furniture`, `demo-drip`), so a request says which one it means:

```bash
curl -H 'X-Brand-Id: demo-cubig-furniture' http://127.0.0.1:8502/api/health
```

- `X-Brand-Id` names the store for the whole request. `X-Tenant-Id` is accepted as an
  alias, and `?brand=` works on any route that already takes it. The header wins;
  `X-Brand-Id: A` with `?brand=B` is a `409` rather than an empty answer.
- Send no header and you get the deployment's default store (`DEFAULT_BRAND_ID`,
  `demo-cubig-furniture` here — what this app's frontend sees, since it names none).
  `GET /api/health → brand` and `→ tenant_source` (`"header"` or `"process"`) tell you
  which one answered.
- A brand the project does not hold is a `404`, never a quiet day. The names this
  deployment serves are in `GET /api/health → brands`.
- The scope covers reads and writes: rows you create are stamped with your store,
  and another store's rows are not in your lists, your analytics or your ids.
  `POST /api/analytics/reload` clears your cache without moving the default.
- The header is a selector, not a credential. Anyone who can reach this API can name
  any store in the project, so put a token in front of it before exposing it beyond
  the machine it runs on.

---

## Contents

| Group | Endpoints |
| --- | --- |
| [System](#system) | `GET /` · `GET /api/health` |
| [Orders](#orders) | `GET /api/orders` · `POST /api/orders` · `GET /api/orders/risk` · `GET /api/orders/{order_id}` · `PATCH /api/orders/{order_id}` |
| [Products](#products) | `GET /api/products` · `POST` · `PUT /api/products/{pid}` · `DELETE` |
| [Customers](#customers) | `GET /api/customers` · `POST` · `GET /api/customers/{customer_id}` |
| [Insights](#insights) | `GET /api/dashboard` · `GET /api/insights` · `GET /api/forecasts` · `GET /api/settings` |
| [Analytics](#analytics) | `GET /api/analytics/catalog` · `POST /api/analytics/reload` |
| [AI](#ai) | `GET /api/ai/suggestions` · `POST /api/ai/chat` · `POST /api/ai/summary` |
| [Intelligence](#intelligence) | `POST /api/intelligence/generate-insights` · `POST /api/intelligence/agent` · `GET /api/intelligence/facts` · `POST /api/intelligence/sales-brief` · `GET /api/intelligence/sales-facts` · `GET /api/intelligence/daily-summary` |
| [Reviews](#reviews) | `GET /api/reviews` · `POST /api/reviews` · `POST /api/reviews/analyze` · `POST /api/reviews/backfill` · `POST /api/reviews/insights` |

---

## System

### `GET /`

Pointer to the entry points. No payload.

```bash
curl http://localhost:8502/
```

```json
{"service": "OrderBook", "health": "/api/health", "endpoints": "/openapi.json",
 "docs": "/docs", "guide": "api.md", "tags": ["system", "orders", "products", "customers", "insights", "analytics", "ai", "intelligence", "reviews"],
 "tenant_header": "x-brand-id", "brand": "demo-cubig-furniture"}
```

### `GET /api/health` — also `GET /health`

Readiness for an agent in one call: the store, the model config, the schema, and the
review queue. No payload. `ok` is false only when the store or a read failed.

```bash
curl http://localhost:8502/api/health
```

```json
{
  "ok": true, "source": "supabase", "error": null, "time": "2026-12-07T09:04:11+00:00",
  "brand": "demo-cubig-furniture", "default_brand": "demo-cubig-furniture",
  "tenant_header": "x-brand-id", "tenant_source": "process",
  "brands": ["demo-brewery-cafe", "demo-chocofit", "demo-cubig-furniture", "demo-drip"],
  "business_name": "Cubig Furniture", "currency": "INR",
  "products": 8, "counts": {"products": 8, "customers": 10, "orders": 20, "order_items": 34},
  "ai": {"agent": "AI Sales Analyst", "model": "nvidia/nemotron-3.5-lightning-30b-a3b", "configured": true},
  "migrations": {"001_supabase_alignment.sql": true, "002_ai_reviewer.sql": true,
                 "003_review_analysis_status.sql": true, "applied": 3, "outstanding": []},
  "reviews_total": 8, "reviews_analysed": 8, "reviews_pending": 0,
  "checks_ms": 2
}
```

`migrations.outstanding` names the SQL in `backend/migrations` that still has to be
pasted into Supabase. `001` adds `order_items.cost_price`; until it runs, profit is
computed from the current catalogue cost rather than the cost at the time of sale.

Name another store and the same call describes that store instead — `counts`,
`business_name` and `currency` are all the tenant's, and the default never moves:

```bash
curl -H 'X-Brand-Id: demo-brewery-cafe' http://localhost:8502/api/health
```

```json
{"brand": "demo-brewery-cafe", "default_brand": "demo-cubig-furniture",
 "tenant_source": "header", "business_name": "Brewery Cafe",
 "counts": {"products": 18, "customers": 15, "orders": 21, "order_items": 59}}
```

---

## Orders

### `GET /api/orders`

List, newest first. `?status=open|confirmed|preparing|ready|delivered|cancelled`
`?q=` order number, customer name or phone digits · `?limit=100` (max 500).

```bash
curl 'http://localhost:8502/api/orders?status=preparing&limit=1'
```

```json
[{"id": 34, "order_no": "BC-1061", "customer_id": 33, "customer_name": "JAINIL PATEL",
  "channel": "dine_in", "status": "preparing", "subtotal": 540.0, "discount": 0.0,
  "tax": 27.0, "total": 567.0, "paid_amount": 0.0, "outstanding": 567.0, "units": 2,
  "payment_method": "cash", "payment_status": "pending", "note": null,
  "created_at": "2026-12-01 10:35:13", "service_date": "2026-12-01", "guests": null,
  "brand_id": "demo-brewery-cafe", "offer_code_snapshot": null, "…": "16 more fields"}]
```

### `POST /api/orders`

Body: `items[] {product_id: int, qty: 1-999}` (required, ≥1 line), plus optional
`customer_id` · `customer_phone` · `customer_name` (a phone with no match creates the
customer) · `channel` `counter|online|phone` (default `counter`) ·
`payment_method` `cash|card|upi|credit` · `paid_amount` · `discount_percent` 0-100 ·
`note`. Prices, tax, order number and status are computed server-side.

```bash
curl -X POST http://localhost:8502/api/orders -H 'Content-Type: application/json' \
  -d '{"items":[{"product_id":14,"qty":2}],"customer_phone":"9000022222",
       "channel":"counter","payment_method":"upi"}'
```

Returns the order detail object below, with `items` and `outstanding`.

### `GET /api/orders/risk`

Unfinished orders running past their stage allowance. Must be requested before
`/api/orders/{order_id}` matches it — it is declared first for that reason. No payload.

```bash
curl http://localhost:8502/api/orders/risk
```

```json
{"waiting": 7, "flagged": 7, "counts": {"critical": 7, "late": 0, "watch": 0},
 "target_minutes": {"open": 20, "confirmed": 30, "preparing": 45, "ready": 30},
 "basis": "starter allowances of 20 minutes to confirm, 30 to accept, 45 to prepare and 30 to hand over, added up per stage; not measured from your history",
 "orders": [{"id": 40, "order_no": "BC-1046", "status": "confirmed", "channel": "delivery",
             "customer_name": "Rohan Kapoor", "total": 1270.5, "outstanding": 1270.5,
             "minutes_since_raised": 68634.0, "target_minutes": 50, "ratio": 1372.7,
             "level": "critical", "created_at": "2026-10-19 09:05:00"}]}
```

### `GET /api/orders/{order_id}`

One order with its lines. No payload; `404` if the id is unknown.

```bash
curl http://localhost:8502/api/orders/34
```

```json
{"id": 34, "order_no": "BC-1061", "status": "preparing", "total": 567.0, "…": "as listed above",
 "items": [{"id": 55, "product_id": 7, "name": "Mango Smoothie", "qty": 2,
            "unit_price": 270.0, "cost_price": 0.0, "line_total": 540.0}],
 "outstanding": 567.0}
```

A line's `cost_price` is `0.0` until migration `001` adds the column. Analytics and every
AI route fall back to the catalogue cost; the raw row does not.

### `PATCH /api/orders/{order_id}`

Body: any of `status` · `paid_amount` · `payment_method` · `note`. Payment state is
re-derived from `paid_amount` against the total. Returns the order detail object.

```bash
curl -X PATCH http://localhost:8502/api/orders/34 -H 'Content-Type: application/json' \
  -d '{"status":"ready","paid_amount":567}'
```

---

## Products

### `GET /api/products`

Active first, then by name. No payload.

```bash
curl http://localhost:8502/api/products
```

```json
[{"id": 14, "name": "Avocado Toast", "sku": "BV-FD-001", "category": "Food",
  "price": 320.0, "cost_price": 95.0, "active": 1, "unit": "plate",
  "stock_qty": 22, "low_stock_threshold": 8, "description": "Sourdough, lime, chili flakes",
  "image_url": "/demo/products/BR-1/BV-FD-001.jpg", "brand_id": "demo-brewery-cafe",
  "modifiers_json": [{"id": "toppings", "name": "Toppings", "type": "multi",
                      "options": [{"id": "egg", "name": "Poached egg", "price": 60}]}]}]
```

### `POST /api/products`

Body: `name` (≤80) · `price` ≥0 (required) · `cost_price` ≥0 (default 0) · `sku`
(unique per brand, `422` if taken) · `category` (default `General`) · `active` (default
`true`). Returns the created product object.

```bash
curl -X POST http://localhost:8502/api/products -H 'Content-Type: application/json' \
  -d '{"name":"Cold Brew","price":260,"cost_price":70,"sku":"BV-BV-009","category":"Beverages"}'
```

### `PUT /api/products/{pid}`

Same body as `POST`, full replace (not a patch). Returns the updated product.

```bash
curl -X PUT http://localhost:8502/api/products/14 -H 'Content-Type: application/json' \
  -d '{"name":"Avocado Toast","price":340,"cost_price":95,"sku":"BV-FD-001","category":"Food"}'
```

### `DELETE /api/products/{pid}`

Deactivates rather than deletes, so past orders stay readable. No body.

```bash
curl -X DELETE http://localhost:8502/api/products/14
```

```json
{"id": 14, "active": false}
```

---

## Customers

### `GET /api/customers`

With lifetime `orders`, `revenue` and `last_order_at`. `?q=` matches name, phone
digits or email.

```bash
curl 'http://localhost:8502/api/customers?q=90000'
```

```json
[{"id": 26, "display": "Rohan Kapoor", "name": "Rohan Kapoor", "phone": "+91 90000 22222",
  "email": "rohan@example.com", "orders": 2, "revenue": 7088.5,
  "last_order_at": "2026-11-27 11:20:00", "tags": ["corporate"], "price_tier": "retail",
  "status": "active", "source": "Referral", "address": "4th floor, Times Square, Adajan, Surat 395009",
  "custom_fields": {"GST number": "24AAFCR8821K1Z9"}, "brand_id": "demo-brewery-cafe"}]
```

### `POST /api/customers`

Body: `phone` (required; 7-15 digits after stripping, `409` if already stored) ·
`name` (≤80) · `email`. The phone is the identity — `name` is optional.

```bash
curl -X POST http://localhost:8502/api/customers -H 'Content-Type: application/json' \
  -d '{"phone":"+91 98250 11111","name":"Kavya Nair"}'
```

### `GET /api/customers/{customer_id}`

Profile, last 50 orders and spend stats.

```bash
curl http://localhost:8502/api/customers/26
```

```json
{"id": 26, "display": "Rohan Kapoor", "name": "Rohan Kapoor", "phone": "+91 90000 22222",
 "orders": [{"id": 52, "order_no": "BC-1058", "status": "open", "total": 5818.0,
             "paid_amount": 0.0, "created_at": "2026-11-27 11:20:00"}, "…"],
 "stats": {"orders": 2, "revenue": 7088.5, "outstanding": 7088.5}}
```

---

## Insights

### `GET /api/dashboard`

Today's operational view. No payload.

```bash
curl http://localhost:8502/api/dashboard
```

```json
{"today": {"revenue": 0.0, "orders": 0, "units": 0, "aov": 0.0, "gross_profit": 0.0,
           "margin_pct": 0.0, "discounts": 0.0, "tax": 0.0, "outstanding": 0.0,
           "avg_lines_per_order": 0.0, "cancelled": 0, "cancelled_pct": 0.0},
 "open_orders": [{"id": 34, "order_no": "BC-1061", "status": "preparing",
                  "total": 567.0, "paid_amount": 0.0, "created_at": "2026-12-01 10:35:13"}],
 "below_cost_products": []}
```

### `GET /api/insights`

The full analytics snapshot — every figure the AI routes are allowed to narrate.
`?days=30` or an explicit `?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD` (`422` on a bad
date). Keys: `range` `totals` `previous` `change` `daily` `weekday` `best_day`
`worst_day` `top_products` `categories` `top_customers` `channels` `payment_states`
`payments` `receivables` `inventory_watch` `low_margin_products` `covers` `walkins`
`statuses` `brands` `customer_tags`.

```bash
curl 'http://localhost:8502/api/insights?days=30'
```

```json
{"range": {"from": "2026-11-07", "to": "2026-12-06", "days": 30,
            "prev_from": "2026-10-08", "prev_to": "2026-11-06"},
 "totals": {"revenue": 19082.65, "orders": 11, "units": 66, "aov": 1734.79,
            "gross_profit": 11690.0, "margin_pct": 61.3, "discounts": 692.0,
            "tax": 789.65, "outstanding": 11130.65, "avg_lines_per_order": 2.91,
            "cancelled": 2, "cancelled_pct": 15.4},
 "top_products": [{"name": "Avocado Toast", "units": 10, "revenue": 3200.0, "…": "…"}],
 "…": "the other keys listed above"}
```

### `GET /api/forecasts`

Deterministic projections from order history — no model. `?days=7` (1-90) ·
`?history=120` (14-3650).

```bash
curl 'http://localhost:8502/api/forecasts?days=7'
```

```json
{"days": 7, "recent_days": 28,
 "forecast": {"from": "2026-12-07", "to": "2026-12-13",
   "days": [{"day": "2026-12-07", "weekday": "Mon", "revenue": 0.0, "orders": 0, "low": 0.0, "high": 0.0}],
   "totals": {"revenue": 0.0, "orders": 0, "low": 0.0, "high": 0.0},
   "basis": {"method": "weekday medians shrunk to the daily median", "history_days": 120,
             "trading_days_observed": 15, "orders_observed": 17, "confidence": "high"}},
 "prep": [{"product": "Granola Bowl", "expected_units": 2, "recent_units": 8, "trend_pct": null}],
 "anomalies": {"days": [], "…": "…"}}
```

Sparse weeks legitimately forecast `0.0` — read `forecast.basis.confidence` before
quoting a number.

### `GET /api/settings`

Store identity plus the vocabularies every other route validates against.

```bash
curl http://localhost:8502/api/settings
```

```json
{"id": 1, "business_name": "Brewery Cafe", "currency": "INR", "tax_percent": 5.0,
 "brand": "demo-brewery-cafe", "statuses": ["open", "confirmed", "preparing", "ready", "delivered", "cancelled"],
 "channels": ["counter", "online", "phone"], "payment_methods": ["cash", "card", "upi", "credit"],
 "categories": ["Beverages", "Coffee", "Desserts", "Food", "Sides & Dips"]}
```

---

## Analytics

### `GET /api/analytics/catalog`

Which Supabase tables and columns exist and what each feeds. Use it to check whether a
field you want is actually stored. No payload.

```bash
curl http://localhost:8502/api/analytics/catalog
```

```json
{"core_tables": ["orders", "order_items", "products", "customers"],
 "counts": {"orders": 21, "products": 18, "…": "…"}, "brands": ["demo-brewery-cafe"],
 "datasets": {"crm_reviews": {
   "columns": ["id", "brand_id", "customer_id", "source", "rating", "text", "reviewed_at",
               "sentiment", "tags", "staff_mentioned", "internal_notes", "status",
               "complaint_id", "order_ids", "ordered_items", "ai_reviewer",
               "status_analysis", "analysis_error"],
   "column_notes": {"text": "voice", "ai_reviewer": "…", "status_analysis": "…"},
   "rows": 10, "status": "unused so far"}}}
```

### `POST /api/analytics/reload`

Reconnect, drop every cache, re-apply this store's scope. Use it after you change data
outside the API. No body. An `X-Brand-Id` request only clears caches — it cannot move
the deployment's default store, which would retarget every later unscoped call.

```bash
curl -X POST http://localhost:8502/api/analytics/reload
```

```json
{"loaded": true, "source": "supabase", "brand": "demo-brewery-cafe",
 "default_brand": "demo-brewery-cafe", "products": 18, "customers": 15, "orders": 21,
 "order_items": 59, "sample_customers": ["9000000002", "Aarav Sharma", "Ananya Mehta"],
 "orders_per_brand": {"demo-brewery-cafe": 21}}
```

`orders_per_brand` holding one key is the point: the scope is what filters the rows, so
a reload that blended stores would show four.

---

## AI

### `GET /api/ai/suggestions`

The starter questions the Intelligence page shows. No payload.

```bash
curl http://localhost:8502/api/ai/suggestions
```

```json
{"suggestions": ["How did sales perform this month compared to last?",
                 "Which products earn the most revenue?", "Are any orders running late?"],
 "model": "nvidia/nemotron-3.5-lightning-30b-a3b"}
```

### `POST /api/ai/chat`

Conversational question over the computed snapshot. Body: `message` (required) ·
`history[] {role: user|assistant, content}` (last 10 turns are used) · `days=30`
(1-3650).

```bash
curl -X POST http://localhost:8502/api/ai/chat -H 'Content-Type: application/json' \
  -d '{"message":"How was revenue this week?","days":30}'
```

```json
{"answer": "Revenue this week was ₹19,082.65, up 415.1% from last period. That’s a big jump, driven by a handful of strong days—Friday at ₹6,687.4 and Thursday at ₹6,326.25 stood out, while Monday and Tuesday were much quieter.",
 "model": "nvidia/nemotron-3.5-lightning-30b-a3b", "generated_at": "2026-12-06T01:01:08"}
```

### `POST /api/ai/summary`

The four-heading period summary. `?duration=today|week|month|quarter` (default `month`);
an unknown value is `422`.

```bash
curl -X POST 'http://localhost:8502/api/ai/summary?duration=week'
```

```json
{"summary": "Orders: 1 order at ₹567.0 revenue.\nProfit: gross profit ₹380.0, margin 67.0%.\nMix: Mango Smoothie sold to JAINIL PATEL via cash payment.\nNow: 7 undelivered orders in queue, projected week revenue ₹0.0 on 0 orders.",
 "model": "nvidia/nemotron-3.5-lightning-30b-a3b", "generated_at": "2026-12-06T01:01:15",
 "duration": "week", "range": {"from": "2026-11-30", "to": "2026-12-06", "days": 7,
                                "prev_from": "2026-11-23", "prev_to": "2026-11-29"}}
```

`POST /api/intelligence/generate-insights` is the same implementation with
`duration=today` as the default.

---

## Intelligence

### `POST /api/intelligence/generate-insights`

The "Generate today's summary" button. `?duration=today|week|month|quarter` (default
`today`).

```bash
curl -X POST 'http://localhost:8502/api/intelligence/generate-insights?duration=today'
```

```json
{"duration": "today", "range": {"from": "2026-12-06", "to": "2026-12-06", "days": 1,
                                 "prev_from": "2026-12-05", "prev_to": "2026-12-05"},
 "summary": "Orders: 0 orders, ₹0.0 revenue, no margin.\nMix: no sales recorded; payment mix empty.\nNow: 7 undelivered orders queue, oldest BC-1046 critical at 47.7 days, total ₹11,744.75 unpaid."}
```

### `POST /api/intelligence/agent`

Three-stage pipeline: the model plans the question → pandas computes it → the model
narrates. Body: `question` (≤600, non-blank) · `timezone` (IANA name, `422` if unknown)
· `top_n=10` (1-50).

```bash
curl -X POST http://localhost:8502/api/intelligence/agent \
  -H 'Content-Type: application/json' -d '{"question":"Which products earn the most margin?"}'
```

```json
{"answer": "**Product Margin Analysis (Last 30 Days: 2026-11-07 to 2026-12-06)**\n\n| Rank | Product | Category | Margin % | Revenue | Gross Profit | Units Sold |\n| 1 | Vanilla Latte (Extra shot, Extra syrup) | Coffee | 80.33% | … ",
 "query_plan": {"schema_version": "1.0", "question": "Which products earn the most margin?",
   "intent": "profitability_analysis", "domains": ["products"], "metrics": ["product_margin"],
   "period": {"type": "last_30_days", "start_date": "2026-11-07", "end_date": "2026-12-06",
              "source_text": "last 30 days (default)", "timezone": "Asia/Kolkata"},
   "comparison": {"type": "none"}, "granularity": "product",
   "requires_full_context": false, "clarification_required": false, "confidence": 0.95,
   "reason": "Question asks for product margin analysis with no specified time range…"},
 "bi_json": {"status": "ok", "currency": "INR", "currency_symbol": "₹",
   "totals": {"net_sales": 19082.65, "…": "…"}},
 "timings": {"total_ms": 50566}}
```

If `query_plan.clarification_required` is true, `answer` is the question to ask back and
`bi_json.status` is `clarification_required` — no data was fetched. Slowest route
(30-60 s): it makes two model calls.

### `GET /api/intelligence/facts`

The pandas result the agent narrates, with no model anywhere. `?days=30` (1-3650). Same
keys as `/api/insights`.

```bash
curl 'http://localhost:8502/api/intelligence/facts?days=30'
```

### `POST /api/intelligence/sales-brief`

AI Sales Analyst: margin, channel mix, discount effectiveness and receivables. Body:
`days=30` (1-365) · `date_from` · `date_to` · `top_n=8` (1-25) · `narrate=true` (false
returns `bi_json` without prose). `?brand=` picks the store for this call — the same
thing `X-Brand-Id` does; a name this project does not hold is a `404`.

```bash
curl -X POST http://localhost:8502/api/intelligence/sales-brief \
  -H 'Content-Type: application/json' -d '{"days":30,"top_n":3}'
```

```json
{"period": {"start_date": "2026-11-07", "end_date": "2026-12-06", "days": 30,
            "comparison": {"start_date": "2026-10-08", "end_date": "2026-11-06"}},
 "bi_json": {"schema_version": "1.0", "brand_id": "demo-brewery-cafe",
   "currency": "INR", "currency_symbol": "₹",
   "totals": {"revenue": 19082.65, "orders": 11, "gross_profit": 11690.0, "margin_pct": 61.3},
   "channels": [{"channel": "dine_in", "orders": 5, "revenue": 7796.25, "margin_pct": 75.8, "covers": 13}],
   "product_profitability": {"most_profitable": [{"product": "Avocado Toast", "profit": 2250.0, "margin_pct": 70.3}],
                             "margin_traps": [], "hidden_gems": []},
   "discount_effectiveness": {"discounted_orders": 4, "discounts_given": 692.0},
   "receivables": {"orders": 8, "amount": 13304.15, "oldest_days": 48},
   "recommendations": ["Collect 13,304 across 8 unpaid orders (oldest 48 days). Start with the aging 31+ bucket."],
   "data_quality_notes": ["Cancelled orders are excluded from revenue, margin and channel metrics."]},
 "answer": "# Sales Briefing: 7 Nov – 6 Dec 2026\n\n## Headline\nRevenue grew … ",
 "model": "nvidia/nemotron-3.5-lightning-30b-a3b", "timings": {"total_ms": 4241}}
```

### `GET /api/intelligence/sales-facts`

The brief's `bi_json` on its own: instant, free, no model. `?days=30` · `?date_from` ·
`?date_to` · `?brand=`.

```bash
curl 'http://localhost:8502/api/intelligence/sales-facts?days=30'
```

```json
{"schema_version": "1.0", "brand_id": "demo-brewery-cafe",
 "currency": "INR", "currency_symbol": "₹",
 "period": {"start_date": "2026-11-07", "end_date": "2026-12-06", "days": 30,
            "comparison": {"start_date": "2026-10-08", "end_date": "2026-11-06"}},
 "totals": {"revenue": 19082.65, "orders": 11, "units": 66, "aov": 1734.79,
            "gross_profit": 11690.0, "margin_pct": 61.3, "discounts": 692.0, "avg_discount_depth_pct": 4.2},
 "change": {"revenue": 415.1, "orders": 266.7, "gross_profit": 330.6, "aov": 40.5},
 "change_text": {"revenue": "up 415.1%", "orders": "up 266.7%", "gross_profit": "up 330.6%",
                 "aov": "up 40.5%"},
 "channels": [{"channel": "dine_in", "orders": 5, "revenue": 7796.25, "margin_pct": 75.8,
               "covers": 13, "revenue_per_cover": 556.1}],
 "product_profitability": {"most_profitable": [{"product": "Avocado Toast", "units": 10,
                                                "profit": 2250.0, "margin_pct": 70.3}]},
 "receivables": {"orders": 8, "amount": 13304.15, "oldest_days": 48,
                 "aging_buckets": {"0-7": 1, "8-30": 6, "31+": 1}},
 "recommendations": ["online earns the best margin (83.2%) while delivery lags at 69.2% — review pricing or fees on delivery."],
 "data_quality_notes": ["Cancelled orders are excluded from revenue, margin and channel metrics."],
 "timings": {"total_ms": 17}}
```

### `GET /api/intelligence/daily-summary`

Morning brief for one day (default: yesterday) — sales vs the day before, most and least
sold, customer favourites, complaints, live pipeline. `?day=YYYY-MM-DD` ·
`?narrate=true|false` · `?brand=`.

```bash
curl 'http://localhost:8502/api/intelligence/daily-summary?narrate=false'
```

```json
{"day": "2026-12-05", "summary": null, "model": null,
 "generated_at": "2026-12-06T00:59:10", "timings": {"total_ms": 10},
 "daily_facts": {"schema_version": "1.0", "brand_id": "demo-brewery-cafe",
   "currency": "INR", "currency_symbol": "₹",
   "day": "2026-12-05", "previous_day": "2026-12-04",
   "sales": {"yesterday": {"revenue": 0.0, "orders": 0, "gross_profit": 0.0, "margin_pct": 0.0},
             "day_before": {"revenue": 0.0, "orders": 0},
             "change_pct": {"revenue": null, "orders": null},
             "change_text": {"revenue": "no comparable previous period",
                             "orders": "no comparable previous period"},
             "week": [{"day": "2026-12-01", "revenue": 567.0, "orders": 1,
                       "gross_profit": 380.0, "margin_pct": 67.0}]},
   "products": {"most_sold": [], "least_sold": [{"product": "Mango Smoothie", "avg_units_per_day": 1.0}]},
   "customers": {"top_spenders": [], "repeat_customers": 0, "new_customers": 0, "walkins": 0},
   "complaints": {"negative_reviews": 0, "open_complaints": 4, "unread_reviews": 2},
   "pipeline": {"open_orders": 7, "open_value": 12496.0, "unpaid_orders": 8, "unpaid_amount": 13304.15},
   "data_quality_notes": ["Cancelled orders are excluded everywhere; walk-ins have no customer id."]}}
```

`sales.week` holds all seven days; each day object carries the same metric keys as
`yesterday`. With `narrate=false` (shown here) `summary` and `model` are null and
nothing is billed.

---

## Reviews

The verdict the agent stores is `crm_reviews.ai_reviewer`:

```json
{"sentiment": "negative",
 "product_reviews": {"sandwich": "Not too good", "cold coffee": "bit more chocolate can be dark"},
 "product_ids": ["p16"]}
```

`product_reviews` values are the customer's own words, never a label. `product_ids` are
Supabase ids resolved from the wording against that brand's catalogue. The row also
carries `status_analysis` (`pending|done|failed`) and `analysis_error`.

### `GET /api/reviews`

Stored reviews, newest first, verdict included. No model call.
`?q=` text or reviewer name · `?sentiment=positive|neutral|negative` ·
`?status=pending|done|failed` (analysis state) · `?customer_id=` **app int** ·
`?brand=` · `?limit=50` (1-500).

```bash
curl 'http://localhost:8502/api/reviews?sentiment=negative&limit=1'
```

```json
{"reviews": [{"id": "bc-rev-1b", "text": "Delivery arrived cold and at the wrong gate for the second time this month",
  "day": "2026-11-27", "reviewed_at": "2026-11-27T15:05:00+00:00", "rating": 1,
  "source": "Zomato", "status": "escalated", "brand_id": "demo-brewery-cafe",
  "sentiment": "negative", "sentiment_from": "ai", "tags": ["delivery", "cold"],
  "customer": {"id": "c4", "name": "Aarav Sharma", "phone": "+91 98274 89892", "display": "Aarav Sharma"},
  "orders": [{"id": "o-BC-1057", "order_no": "BC-1057", "total": 869.4}],
  "products": [{"mentioned_as": "Bombay Grilled Sandwich", "words": "…", "product": "…", "sku": "…", "product_id": "p16"}],
  "product_ids": ["p15", "p16", "p19"], "analysis_status": "done", "analysis_error": null}],
 "stats": {"total": 10, "shown": 1, "positive": 5, "neutral": 0, "negative": 5,
           "unrated": 0, "with_verdict": 10, "pending": 0, "done": 10, "failed": 0},
 "filters": {"q": null, "sentiment": "negative", "status": null, "customer_id": null, "brand": null}}
```

`sentiment_from` tells you whether the label came from the agent (`ai`) or a human
column (`curated`).

### `POST /api/reviews`

Record a review, analyse it, store the verdict on the same row. Body: `text` (required,
≤5000) · `person` (name **or** phone; matched to a customer, otherwise a customer row is
created) · `customer_id` (app int, `422` if unknown) · `order_id` (app int) ·
`order_no` (receipt number) · `rating` 1-5 · `source` (default `OrderBook`).

```bash
curl -X POST http://localhost:8502/api/reviews -H 'Content-Type: application/json' \
  -d '{"text":"Cold coffee, bit more chocolate could be dark. Pizza was great.",
       "person":"9827489892","rating":2,"source":"Zomato","order_no":"BC-1057"}'
```

```json
{"review_id": "bc-rev-3f9a1c22", "person": "Aarav Sharma", "customer_id": "c4",
 "order_id": "o-BC-1057", "order_no": "BC-1057",
 "ai_reviewer": {"sentiment": "negative",
                 "product_reviews": {"cold coffee": "bit more chocolate could be dark",
                                     "pizza": "great"},
                 "product_ids": ["p16"], "suggestions": []},
 "written_back": true, "write_error": null, "analysis_status": "done",
 "review": {"id": "bc-rev-3f9a1c22", "brand_id": "demo-brewery-cafe", "source": "Zomato",
            "rating": 2, "status": "new", "ordered_items": ["Bombay Grilled Sandwich"],
            "reviewed_at": "2026-12-05T19:31:02+00:00", "ai_reviewer": {"…": "…"}},
 "timings": {"total_ms": 19214, "agent_ms": 18099}}
```

`suggestions` are catalogue candidates for wording that matched no product — for a
human to confirm, never stored as a link. If `written_back` is false, the verdict still
came back and `write_error` says why; `analysis_status` becomes `failed`.

### `POST /api/reviews/analyze`

Re-analyse a row that already exists. Body: `review_id` (Supabase string id — send it
alone to re-run the stored text) · `review_text` (fresh wording, ≤5000) ·
`customer_id` (Supabase **string** id) · `order_id`.

```bash
curl -X POST http://localhost:8502/api/reviews/analyze \
  -H 'Content-Type: application/json' -d '{"review_id":"bc-rev-1"}'
```

```json
{"sentiment": "positive",
 "product_reviews": {"oat flat white": "The oat flat white here is the only one I will drink now, and Asha remembers how I take it"},
 "product_ids": ["p…"], "review_id": "bc-rev-1", "customer_id": null, "order_id": null,
 "written_back": true, "write_error": null, "analysis_status": "done",
 "timings": {"total_ms": 18099}}
```

Blank text is rejected before the model runs (`422`); an unreachable provider is `503`.

### `POST /api/reviews/backfill`

Sweep the reviews that are not `done` — pending and failed rows, one model call each.
`?limit=20` (1-200). A failing row is reported and the sweep continues.

```bash
curl -X POST 'http://localhost:8502/api/reviews/backfill?limit=5'
```

```json
{"pending": 10, "analysed": 5, "failed": [],
 "results": [{"review_id": "bc-rev-6", "sentiment": "negative", "products": 0,
              "written_back": true, "analysis_status": "done"}],
 "remaining": 5, "timings": {"total_ms": 91204}}
```

### `POST /api/reviews/insights`

What keeps going wrong across a period, with the money attached. Body: `days=90` (1-365)
· `date_from` · `date_to` · `narrate=true` (false returns the facts without prose).
Optional `?brand=`.

```bash
curl -X POST 'http://localhost:8502/api/reviews/insights?brand=demo-brewery-cafe' \
  -H 'Content-Type: application/json' -d '{"days":90}'
```

```json
{"period": {"start_date": "2026-09-08", "end_date": "2026-12-06"},
 "bi_json": {"schema_version": "2.5", "brand_id": "demo-brewery-cafe", "currency": "INR",
  "analysis": {"total": 10, "pending": 0, "done": 10, "failed": 0, "open_in_window": 0},
  "summary": {"negative_reviews": 5, "attributed_to_orders": 4, "unattributed": 1,
              "distinct_complainants": 4, "revenue_at_risk": 6229.65, "root_causes": 6},
  "root_causes": [{"cause": "delivery handling", "reviews": 3, "revenue": 3268.65,
    "order_nos": ["BC-1043", "BC-1054", "BC-1055", "BC-1057"], "tags": ["delivery"],
    "products": ["Bombay Grilled Sandwich", "Cheesy Garlic Bread"],
    "evidence": [{"review_id": "bc-rev-1b", "quote": "Delivery arrived cold and at the wrong gate for the second time this month"}]}],
  "products_implicated": [{"product_id": "p16", "product": "Bombay Grilled Sandwich", "sku": "BV-FD-003", "reviews": 3, "revenue": 3268.65}],
  "unmatched_products": [{"mentioned_as": "peri peri fries", "reviews": 1,
                          "suggestions": [{"product_id": "p18", "product": "French Fries"}]}]},
 "answer": "# Quality Insights: Sep–Dec 2026\n\n## Root Causes (ranked)\n- **Delivery handling** (3 reviews, ₹3,268.65) … ",
 "model": "nvidia/nemotron-3.5-lightning-30b-a3b", "timings": {"total_ms": 4713}}
```

`bi_json` also carries `reasons` (per-product wording from `ai_reviewer`),
`most_complained` (tag counts), `complaint_subjects`, `attributed_reviews` and
`unattributed_reviews` (each review with its orders, products, causes and
`order_value`), and `data_quality_notes`. Root-cause revenues overlap, so they do not
add up to `revenue_at_risk`.

---

## Calling this as an agent

1. `GET /api/health` — confirm `ok`, read `brand`, `brands`,
   `migrations.outstanding`, `currency`, `reviews_pending`.
2. Prefer the deterministic routes (`/api/insights`, `/api/forecasts`,
   `/api/intelligence/facts`, `/api/intelligence/sales-facts`,
   `/api/intelligence/daily-summary?narrate=false`, `/api/reviews`) and only reach for a
   narrated route when prose is the deliverable.
3. Quote `bi_json` / `daily_facts` figures, not the prose: the model restates them and
   can miscompute a percentage. Phrase period-over-period change with `change_text`,
   and print amounts with `currency_symbol` — the store is `INR`, not USD.
4. After a write that happened outside the API, `POST /api/analytics/reload`.
5. Send `X-Brand-Id` on every call once you know which store you are working for. It is
   optional — an unscoped request gets the default — but it means the numbers you read
   are the ones you meant to read. The stores available are in `GET /api/health → brands`.

Tests: `.venv/bin/python -m pytest backend/tests -q`. None of them touch the live store
or the model (`backend/tests/fake_supabase.py`).
