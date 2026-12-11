"""Supabase adapter and API guarantees using only the in-memory fake client."""
import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.agents.analyst_agent.business_intelligence import fetch_business_data
from backend.main import app
from backend.route_models import analytics


def _raw(table):
    """Return every stored row, bypassing core mapping and brand scope."""
    return db._sb().table(table).select("*").execute().data


def _an_order_of_the_default():
    """An order number belonging to the store an unscoped request gets.

    Written as a lookup rather than a literal because the deployment default is
    configuration: a test that names some other brand's order would fail the
    moment the default moves.
    """
    return next(row["order_number"] for row in _raw("orders")
                if row["brand_id"] == db.DEFAULT_BRAND_ID)


def test_connect_verifies_a_real_read_and_reports_safe_errors(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)

    state = db.connect()

    assert state["connected"] is False
    assert "SUPABASE_URL" in state["error"]
    assert "SUPABASE_SECRET_KEY" in state["error"]
    assert "https://" not in state["error"]


def test_connect_redacts_credentials_from_errors():
    class BrokenClient:
        def table(self, _name):
            raise RuntimeError("failed for https://private.supabase.co using secret-key")

    state = db.connect(url="https://private.supabase.co", key="secret-key",
                       client=BrokenClient())

    assert state["connected"] is False
    assert "private.supabase.co" not in state["error"]
    assert "secret-key" not in state["error"]
    assert "[redacted]" in state["error"]


def test_mapped_totals_match_the_raw_rows(store):
    raw = _raw("orders")
    live = [row for row in raw if row["status"] not in ("cancelled", "refunded")]
    snapshot = analytics.snapshot(days=3650)

    assert snapshot["totals"]["revenue"] == round(
        sum(float(row["grand_total"]) for row in live), 2)
    assert snapshot["totals"]["orders"] == len(live)
    assert snapshot["totals"]["cancelled"] == len(raw) - len(live)


def test_settings_derive_from_the_default_or_active_brand(store):
    """Nothing scoped: the deployment default answers. Something scoped: that
    store answers, default or not."""
    names = {b["id"]: b["name"] for b in _raw("brands")}
    settings = db.get("settings", 1)
    assert settings["business_name"] == names[db.DEFAULT_BRAND_ID]
    assert settings["currency"] == "INR"
    assert settings["tax_percent"] == 5.0

    other = next(b for b in names if b != db.DEFAULT_BRAND_ID)
    db.set_brand(other)
    assert db.get("settings", 1)["business_name"] == names[other]
    assert len(db.read_raw("brands")) == 4


def test_string_ids_join_as_stable_ints_across_reconnects(store):
    orders = db.read("orders")
    items = db.read("order_items")
    products = db.read("products")
    customers = db.read("customers")

    assert all(isinstance(order["id"], int) for order in orders)
    assert all(item["order_id"] in {order["id"] for order in orders} for item in items)
    assert all(item["product_id"] in {product["id"] for product in products}
               for item in items)
    customer_ids = {customer["id"] for customer in customers}
    assert {order["customer_id"] for order in orders if order["customer_id"]} <= customer_ids

    client = db._sb()
    before = {order["order_no"]: order["id"] for order in orders}
    db.connect(client=client)
    after = {order["order_no"]: order["id"] for order in db.read("orders")}
    assert after == before


def test_order_fields_use_supabase_values(store):
    row = next(order for order in db.read("orders") if order["order_no"] == "BC-1060")
    source = next(order for order in _raw("orders") if order["id"] == "o1")

    assert row["total"] == float(source["grand_total"])
    assert row["channel"] == source["order_type"] == "dine_in"
    assert row["created_at"].startswith(source["created_at"][:10])
    assert " " in row["created_at"]


def test_extra_columns_reach_analytics(store):
    snapshot = analytics.snapshot(days=3650)

    assert {"dine_in", "takeaway", "delivery"} <= {
        row["key"] for row in snapshot["channels"]}
    assert {row["key"] for row in snapshot["brands"]} == {
        row["brand_id"] for row in _raw("orders") if row["status"] != "cancelled"}
    assert snapshot["covers"]["guests"] > 0
    assert snapshot["receivables"]["amount"] >= 0
    assert snapshot["inventory_watch"]
    assert all("below_threshold" in row for row in snapshot["inventory_watch"])
    assert snapshot["customer_tags"]
    assert {row["key"] for row in snapshot["payment_states"]} <= {
        "paid", "partial", "pending", "refunded"}


def test_reload_comes_back_to_the_apps_store_and_cannot_widen_it(store):
    expected = sum(1 for row in _raw("orders")
                   if row["brand_id"] == db.DEFAULT_BRAND_ID)

    # A connection left unscoped is what blended four businesses into one
    # dashboard, so reloading has to undo that rather than repeat it.
    db.set_brand(None)
    assert len(db.read("orders")) == len(_raw("orders"))

    result = analytics.reload(reconnect=False)

    assert result["source"] == "supabase"
    assert result["brand"] == db.DEFAULT_BRAND_ID
    assert result["orders"] == expected
    assert {order["brand_id"] for order in db.read("orders")} == {
        db.DEFAULT_BRAND_ID}
    assert result["orders_per_brand"] == {db.DEFAULT_BRAND_ID: expected}


def test_another_store_answers_with_its_own_numbers_not_an_empty_day(store):
    """A request may name any store this project holds, and must get that
    store's real figures. Reporting someone else's empty day as the answer is
    the failure mode this whole scoping exists to prevent."""
    db.set_brand("demo-brewery-cafe")

    with TestClient(app) as client:
        mine = client.get("/api/intelligence/sales-facts", params={"days": 365})
        assert mine.status_code == 200, mine.text

        asked = client.get("/api/intelligence/sales-facts",
                           params={"days": 365, "brand": "demo-cubig-furniture"})
        assert asked.status_code == 200, asked.text
        assert asked.json() != mine.json()

        # A named tenant has to behave exactly like a deployment whose process
        # default is that tenant — the header cannot produce a thinner report.
        db.set_brand("demo-cubig-furniture")
        native = client.get("/api/intelligence/sales-facts", params={"days": 365})
        assert native.status_code == 200, native.text
        asked_body, native_body = asked.json(), native.json()
        asked_body.pop("timings")
        native_body.pop("timings")
        assert asked_body == native_body

        # Unknown brands still fail loudly instead of answering "no sales".
        unknown = client.get("/api/intelligence/sales-facts",
                             params={"brand": "no-such-store"})
        assert unknown.status_code == 404
        assert "no-such-store" in unknown.json()["detail"]

        reviews = client.get("/api/reviews", params={"brand": "not-a-brand"})
        assert reviews.status_code == 404


def test_catalog_describes_every_source_table(store):
    catalog = analytics.catalog()

    assert set(analytics.SOURCE_TABLES) <= set(catalog["datasets"])
    for name in ("orders", "products", "customers", "order_items", "payments",
                 "crm_reviews", "offers"):
        assert catalog["datasets"][name]["columns"], name
    assert len(catalog["brands"]) == 4
    assert catalog["counts"]["orders"] == len(_raw("orders"))


def test_default_brand_writes_use_supabase_ids_and_required_fields(store, monkeypatch):
    monkeypatch.setattr(db, "DEFAULT_BRAND_ID", "demo-cubig-furniture")
    product = db.insert("products", name="Chair", sku="CHAIR-1", price=500,
                        cost_price=200, active=1)
    customer = db.insert("customers", name=None, phone="9999999999", email=None)
    order = db.insert(
        "orders", order_no="CF-1", customer_id=customer["id"], channel="counter",
        status="preparing", subtotal=500, discount=0, tax=90, total=590,
        paid_amount=590, payment_method="upi", note=None,
    )
    item = db.insert("order_items", order_id=order["id"], product_id=product["id"],
                     name="Chair", qty=1, unit_price=500, cost_price=200,
                     line_total=500)
    payment = db.insert("payments", order_id=order["id"], amount=590, method="upi")

    raw_product = next(row for row in _raw("products")
                       if row["id"] == db.source_id("products", product["id"]))
    raw_customer = next(row for row in _raw("customers")
                        if row["id"] == db.source_id("customers", customer["id"]))
    raw_order = next(row for row in _raw("orders")
                     if row["id"] == db.source_id("orders", order["id"]))
    raw_item = next(row for row in _raw("order_items")
                    if row["id"] == db.source_id("order_items", item["id"]))
    raw_payment = next(row for row in _raw("payments")
                       if row["id"] == db.source_id("payments", payment["id"]))

    assert all(isinstance(row["id"], str) for row in
               (raw_product, raw_customer, raw_order, raw_item, raw_payment))
    assert all(row["brand_id"] == "demo-cubig-furniture" for row in
               (raw_product, raw_customer, raw_order, raw_item, raw_payment))
    assert raw_product["is_active"] is True
    assert raw_product["unavailable"] is False
    assert raw_customer["name"] == "9999999999"
    assert raw_customer["status"] == "active"
    assert raw_order["customer_id"] == raw_customer["id"]
    assert raw_order["status"] == "pending"
    assert raw_order["payment_status"] == "paid"
    assert raw_order["fees_total"] == 0
    assert raw_order["order_kind"] == "sale"
    assert raw_item["order_id"] == raw_order["id"]
    assert raw_item["product_id"] == raw_product["id"]
    assert raw_item["cost_price"] == 200
    assert raw_payment["order_id"] == raw_order["id"]
    assert raw_payment["status"] == "paid"


def test_status_and_payment_updates_map_back_to_supabase(store):
    order = db.read("orders")[0]
    db.update("orders", order["id"], status="delivered", paid_amount=100)
    raw = next(row for row in _raw("orders")
               if row["id"] == db.source_id("orders", order["id"]))

    assert raw["status"] == "completed"
    assert raw["payment_status"] == "partial"
    assert db.get("orders", order["id"])["status"] == "delivered"


def test_raw_payment_and_review_reads_and_updates(store):
    payments = db.read_raw("payments")
    assert payments[0]["method"] == "upi"
    assert payments[0]["order_id"] == "o1"

    verdict = {"sentiment": "positive", "product_reviews": {"coffee": "the best flat white"}}
    updated = db.update_raw("crm_reviews", "review1", {"ai_reviewer": verdict})

    assert updated["ai_reviewer"] == verdict
    assert db.read_raw("crm_reviews")[0]["ai_reviewer"] == verdict


def test_analyst_loads_real_payments_and_offer_snapshots(store):
    brewery = fetch_business_data("demo-brewery-cafe")
    assert len(brewery["payments"]) == 1
    assert brewery["payments"].iloc[0]["payment_method"] == "upi"
    assert brewery["payments"].iloc[0]["order_id"] == db.map_id("orders", "o1")

    chocofit = fetch_business_data("demo-chocofit")
    assert chocofit["orders"]["coupon_code"].tolist() == ["WELCOME10"]
    assert chocofit["offers"]["code"].tolist() == ["WELCOME10"]


def test_api_uses_supabase_health_catalog_and_reload(store, monkeypatch):
    reload_impl = analytics.reload
    monkeypatch.setattr(analytics, "reload", lambda: reload_impl(reconnect=False))

    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert health["ok"] is True
        assert health["source"] == "supabase"
        assert "supabase.co" not in str(health)
        assert health["counts"]["orders"] == len(db.read("orders"))
        assert health["reviews_total"] == 1 and health["reviews_analysed"] == 0
        assert health["ai"]["model"]

        probed = client.get("/health").json()
        assert probed["ok"] is True

        reloaded = client.post("/api/analytics/reload")
        assert reloaded.status_code == 200
        assert reloaded.json()["source"] == "supabase"
        assert reloaded.json()["brand"] == db.DEFAULT_BRAND_ID
        assert client.post("/api/analytics/load-demo").status_code == 404

        insights = client.get("/api/insights", params={"days": 3650}).json()
        assert insights["brands"] and insights["channels"]

        wanted = _an_order_of_the_default()
        listed = client.get("/api/orders", params={"q": wanted}).json()
        assert [order["order_no"] for order in listed] == [wanted]

        catalog = client.get("/api/analytics/catalog").json()
        assert "payments" in catalog["datasets"]
        assert catalog["counts"]["orders"] == sum(
            1 for row in _raw("orders") if row["brand_id"] == "demo-brewery-cafe")


def test_health_names_the_migration_the_schema_still_owes(store):
    assert "status_analysis" not in db.read_raw("crm_reviews")[0]
    with TestClient(app) as client:
        migrations = client.get("/api/health").json()["migrations"]
    assert migrations["003_review_analysis_status.sql"] is False
    assert migrations["outstanding"] == ["003_review_analysis_status.sql"]


def test_storage_failures_are_translated_to_503(store, monkeypatch):
    client = db._sb()
    original_table = client.table

    class BrokenQuery:
        def select(self, *_args):
            return self

        def order(self, *_args, **_kwargs):
            return self

        def execute(self):
            raise RuntimeError("database offline")

    def table(name):
        return BrokenQuery() if name == "orders" else original_table(name)

    monkeypatch.setattr(client, "table", table)
    with TestClient(app) as api:
        response = api.get("/api/orders")
    assert response.status_code == 503
    assert "Supabase read failed for orders" in response.json()["detail"]


def test_disconnected_store_refuses_reads_and_returns_503():
    db.reset()
    with pytest.raises(db.StoreError):
        db.read("orders")

    with TestClient(app) as client:
        response = client.get("/api/orders")
    assert response.status_code == 503
