import pytest
from fastapi.testclient import TestClient

from backend import db


def test_settings_row_is_derived(store):
    """There is no settings table in Supabase; the single core row is built
    from brand_settings, so it must always be present and typed."""
    settings = db.get("settings", 1)
    assert settings is not None
    assert settings["currency"] == "INR"
    assert isinstance(settings["tax_percent"], float)


def test_currency_comes_from_the_brand_not_the_guess(store):
    """Every narrated payload needs the code and the symbol: shown bare numbers,
    a model writes dollars for a cafe that charges rupees."""
    assert db.currency() == "INR"
    assert db.currency("demo-brewery-cafe") == "INR"
    assert db.currency_symbol() == "₹"
    assert db.currency_symbol("no-such-brand") == "₹"  # first row is the fallback


def test_currency_without_settings_stays_usable(empty_store):
    """A store with no brand_settings row still has to answer, because /health
    and the briefs call this before anything is configured."""
    assert db.currency() == "INR"
    assert db.currency_symbol() == "₹"


def test_insert_get_update_roundtrip(raw_store):
    row = raw_store.insert("products", name="Latte", price=180.0, cost_price=48.0)
    assert row["id"] == 1
    assert row["active"] == 1
    assert row["created_at"]

    fetched = raw_store.get("products", 1)
    assert fetched["name"] == "Latte"
    assert fetched["price"] == 180.0

    raw_store.update("products", 1, price=190.0, active=0)
    again = raw_store.get("products", 1)
    assert again["price"] == 190.0
    assert again["active"] == 0
    assert raw_store.get("products", 999) is None


def test_ids_increment_and_nullable_cells(raw_store):
    raw_store.insert("customers", name="Asha", phone=None, email=None)
    second = raw_store.insert("customers", name="Ravi", phone="9820114455")
    assert second["id"] == 2
    assert raw_store.get("customers", 1)["phone"] is None
    assert raw_store.get("customers", 2)["phone"] == "9820114455"


def test_order_api_roundtrip(raw_store):
    from backend.main import app

    with TestClient(app) as client:
        product = client.post("/api/products",
                              json={"name": "Espresso", "price": 90, "cost_price": 22}).json()
        customer = client.post("/api/customers",
                               json={"name": "Ananya Rao", "phone": "9820114455"}).json()
        res = client.post("/api/orders", json={
            "items": [{"product_id": product["id"], "qty": 2}],
            "customer_id": customer["id"],
            "discount_percent": 10,
            "payment_method": "upi",
        })
        assert res.status_code == 200
        order = res.json()
        # 2 x 90 = 180, 10% off = 162, 5% tax = 8.10 -> 170.10
        assert order["subtotal"] == 180.0
        assert order["total"] == 170.1
        assert order["paid_amount"] == 170.1
        assert order["customer_name"] == "Ananya Rao"
        assert order["items"][0]["qty"] == 2
        assert order["order_no"].startswith("OB-")

        patched = client.patch(f"/api/orders/{order['id']}",
                               json={"status": "delivered"}).json()
        assert patched["status"] == "delivered"

        listed = client.get("/api/orders", params={"q": "ananya"}).json()
        assert [o["id"] for o in listed] == [order["id"]]

        detail = client.get(f"/api/customers/{customer['id']}").json()
        assert detail["stats"]["orders"] == 1
        assert detail["stats"]["revenue"] == 170.1

        snapshot = client.get("/api/insights", params={"days": 30}).json()
        assert snapshot["totals"]["orders"] == 1
        assert snapshot["totals"]["revenue"] == 170.1
        assert snapshot["top_products"][0]["product"] == "Espresso"


def test_order_payment_updates_sync_payment_rows(raw_store):
    from backend.main import app

    with TestClient(app) as client:
        product = client.post("/api/products",
                              json={"name": "Espresso", "price": 90}).json()
        order = client.post("/api/orders", json={
            "items": [{"product_id": product["id"], "qty": 1}],
        }).json()
        source_order_id = raw_store.source_id("orders", order["id"])
        total = order["total"]
        payments = [row for row in raw_store.read_raw("payments")
                    if row["order_id"] == source_order_id]
        assert len(payments) == 1
        assert payments[0]["amount"] == total
        assert raw_store._sb().table("order_items").select("*").eq(
            "order_id", source_order_id).execute().data[0]["cost_price"] == 0.0

        partial = client.patch(f"/api/orders/{order['id']}", json={
            "paid_amount": 40,
            "payment_method": "card",
        })
        assert partial.status_code == 200
        assert partial.json()["outstanding"] == total - 40.0
        payments = [row for row in raw_store.read_raw("payments")
                    if row["order_id"] == source_order_id]
        assert len(payments) == 1
        assert payments[0]["amount"] == 40.0
        assert payments[0]["method"] == "card"

        cleared = client.patch(f"/api/orders/{order['id']}", json={"paid_amount": 0})
        assert cleared.status_code == 200
        assert not [row for row in raw_store.read_raw("payments")
                    if row["order_id"] == source_order_id]
        assert client.patch(f"/api/orders/{order['id']}", json={
            "payment_method": "crypto",
        }).status_code == 422


def test_phone_is_the_customer_key(raw_store):
    from backend.main import app

    with TestClient(app) as client:
        product = client.post("/api/products",
                              json={"name": "Cold Brew", "price": 120, "cost_price": 40}).json()

        # A name alone no longer opens a record — the number is the identity.
        assert client.post("/api/customers", json={"name": "No Number"}).status_code == 422

        # Submitting an unseen number creates the customer as part of the sale.
        seen = client.post("/api/orders", json={
            "items": [{"product_id": product["id"], "qty": 1}],
            "customer_phone": "98765 43210",
        }).json()
        assert seen["customer_name"] == "9876543210"
        rows = client.get("/api/customers", params={"q": "98765"}).json()
        assert [c["id"] for c in rows] == [seen["customer_id"]]
        assert rows[0]["name"] == "9876543210" and rows[0]["display"] == "9876543210"

        # The same number dialled differently must not open a second record.
        again = client.post("/api/orders", json={
            "items": [{"product_id": product["id"], "qty": 1}],
            "customer_phone": "98765-43210",
        }).json()
        assert again["customer_id"] == seen["customer_id"]

        assert client.post("/api/customers", json={"phone": "9876543210"}).status_code == 409

        # Given a name, it wins over the number as the label.
        named = client.post("/api/orders", json={
            "items": [{"product_id": product["id"], "qty": 1}],
            "customer_phone": "9000011112", "customer_name": "Ramesh",
        }).json()
        assert named["customer_name"] == "Ramesh"

        # The no-number escape still sells, and stays a walk-in.
        walkin = client.post("/api/orders", json={
            "items": [{"product_id": product["id"], "qty": 1}],
        }).json()
        assert walkin["customer_id"] is None and walkin["customer_name"] is None

        # Nothing blank may reach the model, or it fills the gap itself.
        snapshot = client.get("/api/insights", params={"days": 30}).json()
        assert all(row["customer"] for row in snapshot["top_customers"])


def test_app_brand_names_one_store_unless_asked_for_all(monkeypatch):
    """The process has to pick a scope, and the choice belongs in one place.

    OrderBook serves one store, so a new process reads that store and nothing in
    the running app changes it. ORDERBOOK_ALL_BRANDS=1 is a developer comparing
    brands side by side, not an option offered to whoever is holding the till.
    """
    monkeypatch.delenv("ORDERBOOK_ALL_BRANDS", raising=False)
    assert db.app_brand() == db.DEFAULT_BRAND_ID

    monkeypatch.setenv("ORDERBOOK_ALL_BRANDS", "1")
    assert db.app_brand() is None


def test_a_brand_scope_shows_only_that_store(store):
    """All four demo brands share these tables, so unscoped reads blend them.

    That is how a Brewery Cafe dashboard came to rank a Mesh Office Chair first
    and report ₹9.21 lakh: furniture, chocolate and coffee in one P&L.
    """
    from backend.main import app

    db.set_brand("demo-brewery-cafe")
    with TestClient(app) as client:
        profile = client.get("/api/settings").json()
        assert profile["brand"] == "demo-brewery-cafe"
        assert profile["brand_name"] == "Brewery Cafe"
        assert "brands" not in profile   # one store is served, so none is offered

        names = {p["name"] for p in client.get("/api/products").json()}
        assert names == {"Product 1", "Product 5"}

        scoped = client.get("/api/insights", params={"days": 3650}).json()
        assert {o["brand_id"] for o in db.read("orders")} == {"demo-brewery-cafe"}
        # Only o1 is the cafe's, and it is the one completed order in the seed.
        assert scoped["totals"]["revenue"] == pytest.approx(210.0)
        assert [p["product"] for p in scoped["top_products"]] == ["Product 1"]

        db.set_brand(None)   # internal only: no endpoint can do this any more
        every = client.get("/api/insights", params={"days": 3650}).json()
        assert every["totals"]["revenue"] > scoped["totals"]["revenue"]


def test_a_row_written_outside_this_process_reaches_the_next_read(raw_store, monkeypatch):
    """Reads are cached, but not forever.

    A review imported in the Supabase dashboard, a nightly job or a second
    uvicorn worker never comes through this module, so nothing invalidates the
    entry it touched. With no expiry each process served the snapshot taken at
    startup for its whole life: the reviews page kept reporting a queue the
    database had already drained, and rows someone else added stayed invisible.
    """
    fake = raw_store._STATE["client"]
    assert raw_store.read_raw("crm_reviews") == []

    fake.tables.setdefault("crm_reviews", []).append(
        {"id": "imported1", "brand_id": None, "text": "Cold soup."})

    monkeypatch.setattr(db, "CACHE_TTL_SECONDS", 3600.0)
    assert raw_store.read_raw("crm_reviews") == []          # the cached page

    monkeypatch.setattr(db, "CACHE_TTL_SECONDS", 0.0)
    assert [r["id"] for r in raw_store.read_raw("crm_reviews")] == ["imported1"]

    # The core tables share the same clock, or analytics would age at a
    # different rate from the rows it joins against.
    monkeypatch.setattr(db, "CACHE_TTL_SECONDS", 3600.0)
    assert raw_store.read("products") == []
    fake.tables.setdefault("products", []).append(
        {"id": "p9", "brand_id": None, "name": "Imported", "sku": "X-9",
         "price": 10.0, "cost_price": 4.0, "is_active": True, "unavailable": None,
         "created_at": "2026-06-01T09:00:00"})
    assert raw_store.read("products") == []               # still the cached page
    monkeypatch.setattr(db, "CACHE_TTL_SECONDS", 0.0)
    assert [r["name"] for r in raw_store.read("products")] == ["Imported"]
