"""Projections are arithmetic on stored history, so these tests build dated
Supabase rows and check the arithmetic back."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.main import app
from backend.route_models import ai, analytics, forecasts


def _sell(day: date, name: str = "Espresso", qty: int = 1, price: float = 100.0) -> None:
    """One delivered order on a past day, as a single priced line."""
    total = round(qty * price, 2)
    product = db.insert("products", name=name, price=price,
                        cost_price=round(price / 2, 2))
    order = db.insert(
        "orders", order_no=f"OB-{day:%y%m%d}-001", status="delivered", channel="counter",
        subtotal=total, discount=0.0, tax=0.0, total=total, paid_amount=total,
        payment_method="upi", created_at=f"{day} 10:00:00", updated_at=f"{day} 10:20:00")
    db.insert("order_items", order_id=order["id"], product_id=product["id"], name=name,
              qty=qty, unit_price=price, cost_price=round(price / 2, 2), line_total=total)


def test_forecast_follows_the_weekday_pattern(raw_store):
    today = date.today()
    for back in range(1, 60):
        day = today - timedelta(days=back)
        # Mondays trade hard; every other weekday crawls.
        _sell(day, qty=10 if day.weekday() == 0 else 1)
    future = forecasts.forecast(days=7, history=60)
    mondays = [r for r in future["days"] if r["weekday"] == "Mon"]
    others = [r for r in future["days"] if r["weekday"] != "Mon"]
    assert mondays and others
    assert mondays[0]["revenue"] > max(r["revenue"] for r in others)
    assert future["totals"]["revenue"] == round(sum(r["revenue"] for r in future["days"]), 2)


def test_forecast_band_brackets_the_expectation(raw_store):
    today = date.today()
    for back in range(1, 60):
        _sell(today - timedelta(days=back), qty=back % 4 + 1)
    for row in forecasts.forecast(days=7, history=60)["days"]:
        assert row["low"] <= row["revenue"] <= row["high"]


def test_forecast_on_an_empty_store_projects_nothing(empty_store):
    future = forecasts.forecast()
    assert future["totals"]["revenue"] == 0.0
    assert future["totals"]["orders"] == 0
    assert future["basis"]["confidence"] == "insufficient"
    assert all(r["revenue"] == 0.0 for r in future["days"])


def test_flat_history_still_reports_a_spike(raw_store):
    """MAD is zero when every day is identical, which is exactly when a single
    outlier must still be caught."""
    today = date.today()
    spike = today - timedelta(days=20)
    for back in range(1, 60):
        day = today - timedelta(days=back)
        _sell(day, qty=18 if day == spike else 5)
    found = {r["day"]: r for r in forecasts.anomalies(days=59, history=60)["days"]}
    assert spike.isoformat() in found
    assert found[spike.isoformat()]["direction"] == "high"


def test_anomaly_says_so_without_history(raw_store):
    today = date.today()
    for back in range(1, 6):
        _sell(today - timedelta(days=back), qty=5)
    unusual = forecasts.anomalies(history=60)
    assert unusual["days"] == []
    assert unusual["basis"]["sufficient_history"] is False


def test_prep_projects_from_the_recent_window(raw_store):
    today = date.today()
    for back in range(1, 29):
        _sell(today - timedelta(days=back), name="Cold Brew", qty=2)
    for back in range(29, 60):
        _sell(today - timedelta(days=back), name="Cold Brew", qty=1)
    rows = forecasts.prep(days=7, history=60, top=3)
    assert rows[0]["product"] == "Cold Brew"
    assert abs(rows[0]["expected_units"] - rows[0]["recent_units"] * 7 / 28) <= 1
    assert rows[0]["trend_pct"] > 0


def test_prep_is_empty_without_sales(empty_store):
    assert forecasts.prep() == []


def test_forecasts_endpoint_payload(raw_store):
    _sell(date.today() - timedelta(days=3), qty=4)
    with TestClient(app) as client:
        res = client.get("/api/forecasts")
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {"days", "recent_days", "forecast", "prep", "anomalies"}
    assert body["forecast"]["basis"]["confidence"] == "insufficient"


def test_prompt_facts_carry_the_projection(raw_store):
    """The AI layer may only narrate, so the projection has to be in the FACTS
    block it is handed."""
    _sell(date.today() - timedelta(days=2), qty=3)
    text = ai._facts(analytics.snapshot(days=60), lambda v: f"Rs {round(float(v))}")
    assert "Next 7 days projected" in text
    assert "Expected units over the next 7 days" in text
