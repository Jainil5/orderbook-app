# OrderBook

A point-of-sale, order tracker, and sales intelligence app backed by Supabase. Capture orders at the counter, move them through fulfilment, collect full or partial payments, and ask questions of real multi-brand sales data.

The React UI and FastAPI API share one storage adapter. Supabase string IDs and schema names are translated into stable integer IDs and the core app shape inside [backend/db.py](backend/db.py), so routes, analytics, and agents do not each invent their own mapping.

## Features

**Counter and orders**
- POS screen: tap product tiles to build a basket, with live name search, category filters, per-line quantity steppers, order-level discount, channel, payment method, paid-in-full or a partial amount, an optional note, and an inline add-customer form for walk-ins. The confirmation recap links to the order it just created.
- Order lifecycle: `open → confirmed → preparing → ready → delivered`, one "Mark …" button per step beside a progress stepper, plus cancellation.
- Server-side price and tax calculation; client-supplied prices are ignored.
- Payment rows are created with collected money and synchronized when an order payment changes.
- Order list with debounced search, status filters, balances, and fulfilment-risk flags, plus a live summary of what the filtered view is worth (`N orders · ₹X unpaid in this view`).

**Catalogue and customers**
- Product price, cost, margin, SKU, and active state, with SKU uniqueness enforced server-side. Deletion deactivates instead of breaking history.
- Customer search, creation, lifetime revenue, outstanding balances, and order history.
- Phone-only customers are supported and displayed by their normalized phone number.

**Analytics and AI**
- Dashboard and insights with revenue, gross profit, receivables, trends, products, categories, customers, payment mix, brands, channels, and inventory warnings, including a card for anything priced at or below cost.
- Deterministic forecasts and anomaly detection over stored order history.
- AI summaries and conversational analysis over computed facts; the model never queries Supabase or invents business figures.
- A three-stage analyst agent: question plan → pandas BI → narration.
- A review agent stores `ai_reviewer = {"sentiment": …, "product_reviews": {product: the customer's own words}, "product_ids": […]}` on the review row itself. `product_ids` are resolved by matching the customer's wording against the `products` rows **of the brand on the review** (and the order lines when the review is linked to an order), so every review is attributable to a real product id, not just a name. Wording that matches nothing is reported as unmatched with up to two suggested catalogue rows (`suggestions`) — candidates for a person to confirm, never stored as a link.

**Interface**
- Responsive espresso-themed Tailwind v4 design with reduced-motion support.
- Touch-first navigation, a bottom tab bar below the `lg` breakpoint, animated charts and number tickers, and wide tables that scroll inside their own pane instead of wrapping.

## Stack

| Layer | Choice |
|-------|--------|
| Frontend | Vite 7, React 19, React Router 7, Tailwind CSS v4, Motion, Lucide |
| API | FastAPI, uvicorn, Pydantic |
| Storage | Supabase PostgREST through the Python `supabase` client |
| Analytics | pandas + numpy |
| AI | LangChain `ChatNVIDIA`; provider failures return HTTP 503 |
| Tests | pytest with an in-memory fake Supabase client and mocked LLMs |

Python 3.10+ is required. The frontend requires Node 20.19+ or 22.12+ for Vite 7.

## Supabase setup

Create a `.env` file in the project root:

```dotenv
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_SECRET_KEY=your-server-only-key
DEFAULT_BRAND_ID=demo-cubig-furniture
BUSINESS_TIMEZONE=Asia/Kolkata

# Optional: required only for AI narration
NVIDIA_API_KEY=your-provider-key
```

- `SUPABASE_SECRET_KEY` is server-only and must never be prefixed with `VITE_`, exposed to the browser, or committed. `SUPABASE_SERVICE_ROLE_KEY` is accepted as a fallback.
- Startup performs a real read from `brands` and fails loudly if Supabase is unavailable.
- OrderBook is **multi-tenant**: one Supabase project holds all four demo brands, and a request says which store it means with `X-Brand-Id` (`X-Tenant-Id` is an alias, and `?brand=` works on the routes that take it). A request that names no store gets `DEFAULT_BRAND_ID`, which is what this app's own frontend sees — it sends no header, so that variable is the store the POS and dashboard work on. Reading the tables with neither is what blends four businesses into one P&L; `ORDERBOOK_ALL_BRANDS=1` does exactly that for developers comparing brands, and is not a user-facing mode.
- The tenant is resolved by middleware (`backend/tenancy.py`) before any route reads, and it is **not** authentication: anyone who can reach the API can name any store in the project, so keep it behind a token before exposing it beyond this machine.
- `POST /api/analytics/reload` reconnects and clears the read caches. A request that names its store only clears caches — it cannot move the deployment's default, which would retarget every later unscoped call. The scope is also the write context: new products, customers, orders, payments, order items, and reviews are stamped with it, updates and deletes are filtered by it, and a body that names a different brand is a **403**.
- An unknown brand is a **404** rather than the silently empty report it used to be, and a header plus a `?brand=` that disagree is a **409** — half the reads would have been scoped to one store and half to the other.
- `GET /api/settings` reports `brand` and `brand_name` so the sidebar can show the same store the figures came from, and `GET /api/health` adds `brand`, `brands`, `tenant_source`, `tenant_header`.
- Reads are cached per table **and per tenant** for `OB_CACHE_TTL_SECONDS` (default 15), so one store's page can never be served as another's. A write through this API drops the entry it touched for every tenant straight away, but a row changed in the Supabase dashboard, by an import job or by a second worker only becomes visible when the entry expires — set it to `0` to read the store on every call.
- Storage failures are translated into HTTP 503 responses. Health reports only `source: "supabase"`, never the project URL.

### Required one-time schema migration

Run each file in `backend/migrations` once in the Supabase SQL editor:

1. [001_supabase_alignment.sql](backend/migrations/001_supabase_alignment.sql) adds `public.order_items.cost_price` and backfills it from matching products.
2. [002_ai_reviewer.sql](backend/migrations/002_ai_reviewer.sql) adds `public.crm_reviews.ai_reviewer`, the JSONB the review agent writes its verdict to.
3. [003_review_analysis_status.sql](backend/migrations/003_review_analysis_status.sql) adds `public.crm_reviews.status_analysis` / `analysis_error` — the analysis queue on the review row (`pending` → `done`, or `failed` with the reason) — and lets `rating` stay null so an unrated upload is not rejected. Both columns are optional for the backend: until they exist, the same state is read back off `ai_reviewer`.

The available Supabase API keys cannot perform administrative DDL. Until the migrations are applied, reads tolerate the missing columns, historical item costs default to zero, and review write-back reports the failure in `write_error` instead of storing a verdict.

## Run

From the project root:

```bash
# 0. Install dependencies (first run only)
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
(cd app && npm install)

# 1. API on :8502 (not 8000 — other local projects already own it)
.venv/bin/python -m uvicorn backend.main:app --port 8502

# 2. UI on :5174, in a second terminal
cd app && npm run dev
```

Open http://localhost:5174 — `strictPort` is on, so the dev server fails loudly instead of drifting to 5175 and quietly losing its `/api` proxy. Vite proxies `/api` to `http://127.0.0.1:8502`; set `OB_API_TARGET` to point the proxy at a different port. Interactive API documentation is at http://localhost:8502/docs, and [api.md](api.md) is the endpoint-by-endpoint reference with a worked demo for every route. There is no `--reload`: restart the process after editing the backend.

## Architecture

```text
browser (React SPA)
   │  /api, proxied by Vite
   ▼
backend/main.py                 routes, startup, HTTP error translation
   ▼
backend/route_models/           orders, products, customers, analytics, AI
   ▼
backend/db.py                   Supabase reads/writes, ID and schema mapping
   ▼
Supabase PostgREST

backend/agents/
  analyst_agent/                query planning, deterministic BI, narration
  sales_agent/                  period sales facts and the sales brief
  reviews_agent/                review analysis, crm_reviews write-back, and the
                                insights report (root causes, reasons, implicated
                                products by catalogue id and sku, revenue at risk)
  monitoring_agent/             daily operations summary
```

### Storage contract

The adapter maps Supabase columns such as `order_number`, `grand_total`, `order_type`, `product_name_snapshot`, and `quantity` into the core fields `order_no`, `total`, `channel`, `name`, and `qty`. Reads are ordered deterministically before surrogate integer IDs are assigned, and foreign keys use the same mapping in both directions.

Required Supabase fields are populated on writes, including brand IDs, customer names, order payment state, fees, order kind, line discounts, and item cost snapshots. Settings are derived from `brand_settings` and the brand registry; there is no writable core `settings` table.

Order statuses are translated at the storage boundary:

| UI/core | Supabase |
|---------|----------|
| `open` | `draft` |
| `confirmed` | `confirmed` |
| `preparing` | `pending` |
| `delivered` | `completed` |
| `cancelled` | `cancelled` |

The pricing rule rebuilds every line from the stored product, applies the order discount, then applies the active brand's tax rate:

```text
subtotal = Σ(price × quantity)
discount = subtotal × discount_percent
tax = (subtotal − discount) × tax_percent
total = subtotal − discount + tax
```

`paid_amount` is capped at `total`. Each order item snapshots its name, unit price, and cost price so later catalogue edits do not rewrite historical margins.

### AI path

The AI layer receives finished pandas figures, not database access:

```text
analytics.snapshot() ──► ai.py / analyst.py ──► summary or chat
question ──► query_analyzer.py ──► business_intelligence.py ──► narration
```

The analyst counts delivered, fully paid orders by default, while Insights counts non-cancelled orders. The two views intentionally answer different questions and should not be compared without that distinction.

`backend/services/model.py` owns the shared LangChain client. AI endpoints return 503 when the provider or key is unavailable; POS, catalogue, and analytics continue to work.

## Data model

The app writes five core datasets:

| Dataset | Purpose |
|---------|---------|
| `products` | Catalogue, pricing, cost, active state |
| `customers` | Contact identity and customer attributes |
| `orders` | Totals, status, payment state, brand and channel |
| `order_items` | Sold lines with price and cost snapshots |
| `payments` | Collected payment rows linked to orders |

Supabase also contains CRM, inventory, procurement, expense, staffing, appointment, shipment, return, campaign, offer, and loyalty tables. `GET /api/analytics/catalog` lists all 44 source tables, their columns, row counts, and the analyses they can support.

## Endpoints

[api.md](api.md) documents every route with its payload limits and one real demo
response each — hand that file to an agent instead of reading this table.

| Route | Purpose |
|-------|---------|
| `GET /api/health` (also `GET /health`) | Readiness: tenant scope, store, model config, outstanding migrations, row counts, review backlog |
| `GET/POST /api/products`, `PUT/DELETE /api/products/{id}` | Catalogue management |
| `GET /api/customers?q=`, `POST /api/customers`, `GET /api/customers/{id}` | Customer list, creation, and lifetime detail |
| `GET /api/orders`, `POST /api/orders`, `GET/PATCH /api/orders/{id}` | Order capture, tracking, and payment updates |
| `GET /api/orders/risk` | Undelivered-order ageing and starter allowances |
| `GET /api/insights` | Full analytics snapshot |
| `GET /api/dashboard` | Today's operational view |
| `GET /api/forecasts` | Revenue, order, prep, and anomaly projections |
| `GET /api/analytics/catalog` | Supabase table and column inventory |
| `POST /api/analytics/reload` | Reconnect and clear read caches for the requesting store |
| `GET /api/intelligence/facts` | Deterministic snapshot without an LLM |
| `POST /api/intelligence/generate-insights` | AI narration over a selected duration |
| `POST /api/intelligence/agent` | Plan, compute, and narrate a custom question |
| `POST /api/intelligence/sales-brief`, `GET /api/intelligence/sales-facts` | Sales agent: narrated brief, or the same facts without an LLM |
| `GET /api/intelligence/daily-summary` | Monitoring agent: today's operational read |
| `GET /api/ai/suggestions`, `POST /api/ai/chat`, `POST /api/ai/summary` | Conversational AI helpers |
| `GET /api/reviews` | The stored reviews, newest first, each with its `ai_reviewer` verdict, customer, linked orders and queue status. `?q`, `?sentiment`, `?status`, `?customer_id`, `?brand`, `?limit` — no LLM call |
| `POST /api/reviews` | Record a review, analyse it, and store `ai_reviewer` on that row; the row's `status_analysis` moves `pending` → `done` |
| `POST /api/reviews/analyze` | Analyse a review already in `crm_reviews`, write `ai_reviewer`, update `status_analysis`. `review_text` is optional when `review_id` names a stored row — the analysis then reads that row's own text |
| `POST /api/reviews/backfill` | Analyse the stored reviews whose `status_analysis` is not `done` (falls back to "no verdict stored" before migration 003) |
| `POST /api/reviews/insights` | Reviews agent over a period: root causes, reasons, implicated products with their catalogue `product_id`/`sku`, unmatched wording with suggested rows, revenue at risk, and the `analysis` queue counts |

## Tests

```bash
.venv/bin/python -m pytest -q
(cd app && npm run build)
```

The backend suite uses [backend/tests/fake_supabase.py](backend/tests/fake_supabase.py). It exercises the real adapter and API against in-memory Supabase-shaped tables; no test contacts the live project or an AI provider. Coverage includes ID and foreign-key mapping, deterministic reads, default-brand writes, required fields, status and payment mapping, raw review updates, API health/catalog/reload behavior, analytics, forecasts, risk, and agent contracts.

`ORDERBOOK_AUTOCONNECT=0` is a test-only startup override. Normal application startup always verifies Supabase.

## Operational limits

- There is no application authentication or role system. The server-held key can bypass RLS, so the API must remain private and properly deployed.
- Supabase REST writes are not a cross-request transaction. The adapter serializes logical write sequences within one process, but multi-worker deployments still need database-level constraints or RPC transactions for stronger guarantees.
- The UI has no pagination, export, PDF, or refund workflow, although the underlying Supabase schema contains returns and refunds tables.
- Customer editing and deletion are not implemented.
- Frontend money formatting is currently INR-specific.
- Historical margin accuracy depends on applying the schema migration and backfill.
- The review agent needs the `crm_reviews.ai_reviewer` column from migration 002 before a verdict can be stored.
