"""Shared test fixtures.

The app's only data source is Supabase (backend/db.py). Tests never touch a
real project: they inject an in-memory FakeSupabase client through db.connect,
so the full read/write pipeline runs against plain dicts. `store` mirrors the
real Supabase schema (string ids, grand_total, order_type …) for API/analytics
tests, while `raw_store` provides the same schema without seeded business rows.
"""
import pytest

from backend import db
from backend.route_models import analytics

from .fake_supabase import FakeSupabase

BRAND = "test-brand"

# Minimal column sets matching the live Supabase tables.
_SB_COLUMNS = {
    "brands": {"id", "name"},
    "brand_settings": {"brand_id", "receipt_header", "currency_code",
                       "tax_rate_percent"},
    "products": {"id", "brand_id", "name", "sku", "category", "price",
                 "cost_price", "is_active", "unavailable", "stock_qty",
                 "low_stock_threshold", "unit"},
    "customers": {"id", "brand_id", "name", "phone", "email", "tags",
                  "created_at"},
    "orders": {"id", "brand_id", "order_number", "customer_id", "order_type",
               "status", "subtotal", "discount_total", "tax_total",
               "grand_total", "amount_paid", "payment_method",
               "payment_status", "notes", "created_at", "service_date",
               "guests", "offer_code_snapshot"},
    "order_items": {"id", "brand_id", "order_id", "product_id",
                    "product_name_snapshot", "quantity", "unit_price",
                    "cost_price", "line_total"},
    "payments": {"id", "brand_id", "order_id", "amount", "method",
                 "status", "created_at"},
    "crm_reviews": {"id", "brand_id", "text", "rating", "customer_id",
                    "source", "status", "ai_reviewer"},
    "offers": {"id", "brand_id", "code", "name", "is_active"},
}


def _seed_sb():
    """A small, realistic Supabase-shaped dataset across four brands."""
    brands = [
        {"id": "demo-brewery-cafe", "name": "Brewery Cafe"},
        {"id": "demo-cubig-furniture", "name": "Cubig Furniture"},
        {"id": "demo-chocofit", "name": "ChocoFit"},
        {"id": "demo-drip", "name": "DRIP"},
    ]
    brand_settings = [
        {"brand_id": b["id"], "receipt_header": b["name"],
         "currency_code": "INR", "tax_rate_percent": 5.0}
        for b in brands
    ]
    products = []
    for i in range(1, 7):
        bid = brands[(i - 1) % len(brands)]["id"]
        products.append({
            "id": f"p{i}", "brand_id": bid, "name": f"Product {i}",
            "sku": f"SKU-{i}", "category": "General",
            "price": 100.0 * i, "cost_price": 40.0 * i,
            "is_active": True, "unavailable": None,
            "stock_qty": 50 - i, "low_stock_threshold": 5, "unit": "pcs",
        })
    customers = [
        {"id": "c1", "brand_id": BRAND, "name": "Alpha", "phone": "9000000001",
         "email": None, "tags": ["vip"], "created_at": "2026-01-01T00:00:00"},
        {"id": "c2", "brand_id": BRAND, "name": "Beta", "phone": "9000000002",
         "email": None, "tags": [], "created_at": "2026-01-01T00:00:00"},
    ]
    orders = [
        # One live order per channel plus a cancelled one, all today.
        {"id": "o1", "brand_id": "demo-brewery-cafe", "order_number": "BC-1060",
         "customer_id": "c1", "order_type": "dine_in", "status": "completed",
         "subtotal": 200.0, "discount_total": 0.0, "tax_total": 10.0,
         "grand_total": 210.0, "amount_paid": 210.0, "payment_method": "upi",
         "payment_status": "paid", "notes": None,
         "created_at": "2026-11-30T09:00:00", "service_date": None,
         "guests": 2, "offer_code_snapshot": None},
        {"id": "o2", "brand_id": "demo-cubig-furniture", "order_number": "BC-1061",
         "customer_id": "c2", "order_type": "takeaway", "status": "pending",
         "subtotal": 100.0, "discount_total": 0.0, "tax_total": 5.0,
         "grand_total": 105.0, "amount_paid": 0.0, "payment_method": "cash",
         "payment_status": "pending", "notes": None,
         "created_at": "2026-11-30T09:30:00", "service_date": None,
         "guests": None, "offer_code_snapshot": None},
        {"id": "o4", "brand_id": "demo-chocofit", "order_number": "BC-1063",
         "customer_id": "c1", "order_type": "delivery", "status": "completed",
         "subtotal": 300.0, "discount_total": 30.0, "tax_total": 13.5,
         "grand_total": 283.5, "amount_paid": 100.0, "payment_method": "card",
         "payment_status": "partial", "notes": None,
         "created_at": "2026-11-30T09:45:00", "service_date": None,
         "guests": None, "offer_code_snapshot": "WELCOME10"},
        {"id": "o3", "brand_id": "demo-drip", "order_number": "BC-1062",
         "customer_id": None, "order_type": "online", "status": "cancelled",
         "subtotal": 150.0, "discount_total": 0.0, "tax_total": 0.0,
         "grand_total": 150.0, "amount_paid": 0.0, "payment_method": "cash",
         "payment_status": "pending", "notes": None,
         "created_at": "2026-11-30T10:00:00", "service_date": None,
         "guests": None, "offer_code_snapshot": None},
    ]
    order_items = [
        {"id": "oi1", "brand_id": "demo-brewery-cafe", "order_id": "o1",
         "product_id": "p1", "product_name_snapshot": "Product 1",
         "quantity": 2, "unit_price": 100.0, "cost_price": 40.0,
         "line_total": 200.0},
        {"id": "oi2", "brand_id": "demo-cubig-furniture", "order_id": "o2",
         "product_id": "p2", "product_name_snapshot": "Product 2",
         "quantity": 1, "unit_price": 200.0, "cost_price": 80.0,
         "line_total": 200.0},
    ]
    payments = [{
        "id": "pay1", "brand_id": "demo-brewery-cafe", "order_id": "o1",
        "amount": 210.0, "method": "upi", "status": "paid",
        "created_at": "2026-11-30T09:01:00Z",
    }]
    reviews = [{
        "id": "review1", "brand_id": "demo-brewery-cafe",
        "text": "Great coffee and quick service.", "rating": 5,
        "customer_id": "c2", "source": "Google Business Profile",
        "status": "new", "ai_reviewer": None,
    }]
    offers = [{
        "id": "offer1", "brand_id": "demo-chocofit", "code": "WELCOME10",
        "name": "Welcome offer", "is_active": True,
    }]
    return {
        "brands": brands,
        "brand_settings": brand_settings,
        "products": products,
        "customers": customers,
        "orders": orders,
        "order_items": order_items,
        "payments": payments,
        "crm_reviews": reviews,
        "offers": offers,
    }


# Empty Supabase-shaped schemas for write-path tests. They include brand_settings
# so pricing can derive the default tax rate without any seeded business rows.
_NEUTRAL_COLUMNS = {
    "brands": {"id", "name"},
    "brand_settings": {"brand_id", "receipt_header", "currency_code",
                       "tax_rate_percent"},
    "products": {"id", "brand_id", "name", "sku", "category", "price",
                 "cost_price", "is_active", "unavailable", "created_at"},
    "customers": {"id", "brand_id", "name", "phone", "email", "created_at"},
    "orders": {"id", "brand_id", "order_number", "customer_id", "order_type",
               "status", "subtotal", "discount_total", "tax_total",
               "grand_total", "amount_paid", "payment_method",
               "payment_status", "notes", "created_at", "service_date",
               "updated_at"},
    "order_items": {"id", "brand_id", "order_id", "product_id",
                    "product_name_snapshot", "quantity", "unit_price",
                    "cost_price", "line_total"},
}


def _install(client):
    state = db.connect(client=client)
    assert state["connected"], state["error"]
    return client


@pytest.fixture(autouse=True)
def _isolated_store(monkeypatch):
    """Every test is isolated and app startup never contacts the live project."""
    monkeypatch.setenv("ORDERBOOK_AUTOCONNECT", "0")
    db.reset()
    yield
    db.reset()


@pytest.fixture
def store():
    """Supabase-schema store: string ids, mapped columns, seeded rows."""
    client = FakeSupabase(_seed_sb())
    client.columns = {t: set(cols) for t, cols in _SB_COLUMNS.items()}
    _install(client)
    yield db
    db.reset()


@pytest.fixture
def empty_store():
    """Connected but empty Supabase-schema store (no rows, schemas present)."""
    client = FakeSupabase({"brands": [{"id": BRAND, "name": "Test Brand"}]})
    client.columns = {t: set(cols) for t, cols in _SB_COLUMNS.items()}
    _install(client)
    yield db
    db.reset()


@pytest.fixture
def snapshot():
    """A computed analytics snapshot over a fresh seeded store."""
    client = FakeSupabase(_seed_sb())
    client.columns = {t: set(cols) for t, cols in _SB_COLUMNS.items()}
    _install(client)
    try:
        yield analytics.snapshot(days=3650)
    finally:
        db.reset()


@pytest.fixture
def raw_store():
    """Empty Supabase-shaped store for API and write-path tests."""
    client = FakeSupabase({"brand_settings": [
        {"brand_id": BRAND, "receipt_header": "Test Store",
         "currency_code": "INR", "tax_rate_percent": 5.0}]})
    client.columns = {t: set(cols) for t, cols in _NEUTRAL_COLUMNS.items()}
    _install(client)
    yield db
    db.reset()
