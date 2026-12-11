from contextlib import asynccontextmanager
import os

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from backend import db
from backend import health as health_probe
from backend import tenancy
from backend.route_models import (agent, ai, analyst, analytics, customers,
                              forecasts, intelligence, orders, products, risk,
                              settings)
from backend.agents.reviews_agent.agent_service import (InsightsRequest, ReviewIn,
                                                         ReviewInput, analyze as review_analyze,
                                                         backfill as review_backfill,
                                                         create as review_create,
                                                         insights as review_insights,
                                                         listing as review_listing)




@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.getenv("ORDERBOOK_AUTOCONNECT", "1") == "1":
        # The process brand is only the default tenant: a request that sends
        # X-Brand-Id is re-scoped by the middleware before it reads anything.
        # Without a default, an unscoped request would blend every brand in the
        # project into one profit and loss.
        state = db.connect(brand=db.app_brand())
        if not state["connected"]:
            raise RuntimeError(f"Supabase connection failed: {state['error']}")
    yield


app = FastAPI(title="OrderBook", lifespan=lifespan)
app.add_middleware(tenancy.TenantMiddleware)

# Route groups, in the order an agent reading /openapi.json should consider them.
TAGS = ("system", "orders", "products", "customers", "insights", "analytics",
        "ai", "intelligence", "reviews")


@app.exception_handler(db.StoreError)
async def store_error_handler(request: Request, exc: db.StoreError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(db.CrossTenantWrite)
async def cross_tenant_handler(request: Request, exc: db.CrossTenantWrite):
    """The store is fine; the caller asked to write into someone else's books."""
    return JSONResponse(status_code=403, content={"detail": str(exc)})


def _asked_brand(brand: str | None) -> str | None:
    """Validate a ?brand= the middleware has already scoped the request to.

    The route still needs the value to pass down into the analytics helpers, and
    a direct call that bypasses the middleware (a test, a script) still has to
    reject a brand that is not a store in this project rather than report it as
    an empty day.

    A ?brand= that disagrees with the header is refused rather than honoured:
    reads are already scoped to the header's tenant, so filtering them again by
    the query value would answer with nobody's data and look like a quiet day.
    """
    if brand and db.resolve_brand(brand) is None:
        raise HTTPException(404, f"unknown brand {brand!r}: not a store this deployment serves")
    tenant = db.tenant()
    if brand and tenant and str(brand) != str(tenant):
        raise HTTPException(409, f"conflicting tenant: {db.TENANT_HEADER} names "
                                 f"{tenant}, ?{db.BRAND_QUERY_PARAM} names {brand}")
    return tenant or brand


@app.get("/")
def root() -> dict:
    """Where to start: the probe tells you what is ready, api.md documents the rest."""
    return {"service": "OrderBook", "health": "/api/health",
            "endpoints": "/openapi.json", "docs": "/docs",
            "guide": "api.md", "tags": list(TAGS),
            "tenant_header": db.TENANT_HEADER, "brand": db.active_brand()}


@app.get("/api/health", tags=["system"])
@app.get("/health", tags=["system"])
def health() -> dict:
    """Readiness in one call: the store, the model config, the migrations still
    waiting to be pasted, and the review queue an agent would be working."""
    return health_probe.probe()


@app.get("/api/settings", tags=["insights"])
def get_settings() -> dict:
    return settings.payload()


@app.get("/api/analytics/catalog", tags=["analytics"])
def analytics_catalog() -> dict:
    """Column inventory of the Supabase tables plus which analytics each feeds."""
    return analytics.catalog()


@app.post("/api/analytics/reload", tags=["analytics"])
def analytics_reload() -> dict:
    """Reconnect and clear Supabase caches. Re-applies this store's scope."""
    return analytics.reload()


@app.get("/api/insights", tags=["insights"])
def get_insights(days: int = 30, date_from: str | None = None,
                 date_to: str | None = None) -> dict:
    try:
        return analytics.snapshot(days, date_from, date_to)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.get("/api/forecasts", tags=["insights"])
def get_forecasts(days: int = Query(7, ge=1, le=90),
                  history: int = Query(120, ge=14, le=3650)) -> dict:
    return forecasts.brief(days, history)


@app.get("/api/dashboard", tags=["insights"])
def get_dashboard() -> dict:
    return analytics.today_view()


@app.get("/api/products", tags=["products"])
def list_products() -> list[dict]:
    return products.listing()


@app.post("/api/products", tags=["products"])
def create_product(body: products.ProductIn) -> dict:
    return products.create(body)


@app.put("/api/products/{pid}", tags=["products"])
def update_product(pid: int, body: products.ProductIn) -> dict:
    return products.update(pid, body)


@app.delete("/api/products/{pid}", tags=["products"])
def deactivate_product(pid: int) -> dict:
    return products.deactivate(pid)


@app.get("/api/customers", tags=["customers"])
def list_customers(q: str | None = None) -> list[dict]:
    return customers.listing(q)


@app.post("/api/customers", tags=["customers"])
def create_customer(body: customers.CustomerIn) -> dict:
    return customers.create(body)


@app.get("/api/customers/{customer_id}", tags=["customers"])
def get_customer(customer_id: int) -> dict:
    return customers.detail(customer_id)


@app.get("/api/orders", tags=["orders"])
def list_orders(status: str | None = None, q: str | None = None,
                limit: int = Query(100, le=500)) -> list[dict]:
    return orders.listing(status, q, limit)


@app.post("/api/orders", tags=["orders"])
def create_order(body: orders.OrderIn) -> dict:
    return orders.create(body)


@app.get("/api/orders/risk", tags=["orders"])
def get_order_risk() -> dict:
    """Declared before the detail route: FastAPI matches in order, and "risk"
    would otherwise be parsed as an order_id and answered with a 422."""
    return risk.at_risk()


@app.get("/api/orders/{order_id}", tags=["orders"])
def get_order(order_id: int) -> dict:
    return orders.detail(order_id)


@app.patch("/api/orders/{order_id}", tags=["orders"])
def patch_order(order_id: int, body: orders.OrderPatch) -> dict:
    return orders.update(order_id, body)


def _insights(duration: str) -> dict:
    """One implementation behind both summary routes: an unknown duration is the
    caller's mistake (422), an unreachable model is ours (503)."""
    try:
        return ai.generate_insights(duration)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except ai.AiUnavailable as exc:
        raise HTTPException(503, f"AI unavailable ({ai.MODEL}): {exc}")


@app.get("/api/ai/suggestions", tags=["ai"])
def suggestions() -> dict:
    return {"suggestions": analyst.SUGGESTIONS, "model": ai.MODEL}


@app.post("/api/ai/chat", response_model=analyst.ChatResponse, tags=["ai"])
def chat(req: analyst.ChatRequest) -> dict:
    try:
        return analyst.chat(req)
    except ai.AiUnavailable as exc:
        raise HTTPException(503, f"AI unavailable ({ai.MODEL}): {exc}")


@app.post("/api/ai/summary", tags=["ai"])
def summarize(duration: str = "month") -> dict:
    return _insights(duration)


@app.post("/api/intelligence/generate-insights", tags=["intelligence"])
def generate_insights(duration: str = "today") -> dict:
    return _insights(duration)


@app.post("/api/intelligence/agent", tags=["intelligence"])
def ask_agent(req: agent.AgentQuestion) -> dict:
    return agent.ask(req)


@app.get("/api/intelligence/facts", tags=["intelligence"])
def get_facts(days: int = Query(30, ge=1, le=3650)) -> dict:
    """Raw deterministic analytics — the query result with no LLM narration."""
    return agent.facts(days)


# ---------------------------------------------------------------------------
# Reviews agent
# ---------------------------------------------------------------------------

@app.get("/api/reviews", tags=["reviews"])
def list_reviews(q: str | None = None, sentiment: str | None = None,
                 status: str | None = None, customer_id: int | None = None,
                 brand: str | None = None,
                 limit: int = Query(50, ge=1, le=500)) -> dict:
    """The reviews in crm_reviews, newest first, each with the verdict already
    stored on it. No model call: rows nobody analysed yet come back as pending.
    customer_id is the app's own id for a customer, not the Supabase one."""
    return review_listing(q=q, sentiment=sentiment, status=status,
                          customer_id=customer_id, brand=_asked_brand(brand),
                          limit=limit)


@app.post("/api/reviews", tags=["reviews"])
def create_review(body: ReviewIn) -> dict:
    """Record a new review in crm_reviews, analyse it, and store the verdict as
    ai_reviewer on that same row. The row's status_analysis moves pending ->
    done, or -> failed with the reason in analysis_error."""
    return review_create(body)


@app.post("/api/reviews/analyze", tags=["reviews"])
def analyze_review_route(body: ReviewInput) -> dict:
    """Analyse a review that is already in crm_reviews: write ai_reviewer and
    update its status_analysis. Send review_text to analyse fresh wording, or just
    a review_id to re-run the stored row's own text."""
    return review_analyze(body)


@app.post("/api/reviews/backfill", tags=["reviews"])
def backfill_reviews(limit: int = Query(20, ge=1, le=200)) -> dict:
    """Analyse the stored reviews whose status_analysis is not done — pending and
    failed rows both, one model call each. Before migration 003 the queue is read
    off ai_reviewer instead."""
    return review_backfill(limit)


@app.post("/api/reviews/insights", tags=["reviews"])
def review_insights_route(body: InsightsRequest, brand: str | None = None) -> dict:
    """What keeps going wrong across a period: root causes, the customers' own
    reasons, most complained-about products, and revenue at risk. narrate=false
    returns the computed facts without calling the model."""
    return review_insights(body, _asked_brand(brand))


# ---------------------------------------------------------------------------
# Sales analyst / daily monitoring agents
# ---------------------------------------------------------------------------

@app.post("/api/intelligence/sales-brief", tags=["intelligence"])
def sales_brief(req: intelligence.SalesBriefRequest,
                brand: str | None = None) -> dict:
    """AI Sales Analyst: deterministic margin/channel/receivables brief plus an
    LLM briefing of the computed figures."""
    return intelligence.sales_brief(req, _asked_brand(brand))


@app.get("/api/intelligence/sales-facts", tags=["intelligence"])
def sales_facts(days: int = Query(30, ge=1, le=365),
                date_from: str | None = None, date_to: str | None = None,
                brand: str | None = None) -> dict:
    """The sales brief with no LLM call — instant, free, model-independent."""
    return intelligence.sales_facts(days, _asked_brand(brand), date_from, date_to)


@app.get("/api/intelligence/daily-summary", tags=["intelligence"])
def daily_summary(day: str | None = None, narrate: bool = True,
                  brand: str | None = None) -> dict:
    """Morning brief for a day (default: yesterday) — sales vs the day before,
    most/least sold, customer favourites, complaints, live pipeline. narrate=
    false returns the raw facts without contacting the model."""
    return intelligence.monitoring(day, _asked_brand(brand), narrate)
