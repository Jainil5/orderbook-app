"""The queue grader compares an order's age with the allowance for the stage it
is sitting in, so these tests place orders at exact ages."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.main import app
from backend.route_models import risk

MONEY = lambda value: f"Rs {round(float(value))}"  # noqa: E731


def _raise(status: str, minutes_ago: float, total: float = 100.0,
           paid: float | None = None) -> dict:
    moment = datetime.now() - timedelta(minutes=minutes_ago)
    stamp = moment.strftime("%Y-%m-%d %H:%M:%S")
    return db.insert(
        "orders", order_no=f"OB-{moment:%y%m%d-%H%M%S}", status=status, channel="counter",
        subtotal=total, discount=0.0, tax=0.0, total=total,
        paid_amount=total if paid is None else paid, payment_method="cash",
        created_at=stamp, updated_at=stamp)


def test_order_inside_its_allowance_is_listed_but_not_flagged(raw_store):
    """The queue screen needs the age of everything waiting, not only the
    overdue rows, so an on-time order stays in the payload."""
    _raise("open", 5)
    payload = risk.at_risk()
    assert payload["waiting"] == 1
    assert payload["flagged"] == 0
    assert payload["orders"][0]["level"] is None


def test_level_rises_with_how_far_past_the_allowance(raw_store):
    _raise("open", 30)     # 1.5x the 20-minute allowance
    _raise("open", 40)     # 2.0x
    _raise("open", 300)    # 15x
    payload = risk.at_risk()
    assert [r["level"] for r in payload["orders"]] == ["critical", "late", "watch"]
    assert payload["counts"] == {"critical": 1, "late": 1, "watch": 1}
    assert payload["waiting"] == 3


def test_allowance_grows_with_the_stage(raw_store):
    """The same age is ordinary for a preparing order and overdue for a new one."""
    _raise("preparing", 100)
    _raise("open", 100)
    rows = {r["status"]: r for r in risk.at_risk()["orders"]}
    assert rows["open"]["level"] == "critical"
    assert rows["preparing"]["level"] == "watch"


def test_finished_orders_are_not_graded(raw_store):
    _raise("delivered", 600)
    _raise("cancelled", 600)
    payload = risk.at_risk()
    assert payload["waiting"] == 0
    assert payload["orders"] == []


def test_customer_and_balance_come_through(raw_store):
    customer = db.insert("customers", name="Neha", phone="9820114455", email=None)
    order = _raise("preparing", 400, total=500.0, paid=100.0)
    db.update("orders", order["id"], customer_id=customer["id"])
    row = risk.at_risk()["orders"][0]
    assert row["customer_name"] == "Neha"
    assert row["outstanding"] == 400.0
    assert row["level"] == "critical"


def test_walk_in_orders_have_no_customer_name(raw_store):
    _raise("open", 400)
    assert risk.at_risk()["orders"][0]["customer_name"] is None


def test_risk_endpoint_is_not_read_as_an_order_id(raw_store):
    """The route has to be declared before /api/orders/{order_id}."""
    with TestClient(app) as client:
        res = client.get("/api/orders/risk")
    assert res.status_code == 200
    assert "basis" in res.json()


def test_prompt_facts_quote_the_queue_in_readable_ages(raw_store):
    _raise("preparing", 500)
    text = risk.facts(MONEY)
    assert "Queue:" in text
    assert "8.3 hours ago against a 95-minute allowance" in text


def test_prompt_facts_say_the_queue_is_clear(raw_store):
    _raise("open", 5)
    assert risk.facts(MONEY) == "Queue: 1 undelivered order, none past the stage allowance"
