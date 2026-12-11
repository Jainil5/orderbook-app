"""Deterministic daily-monitoring facts over the Supabase store.

Reuses sales_agent.sales_intelligence for frames and totals so there is one
place that decides how orders/items/margins are computed. The LLM in agent.py
only narrates the dict produced here.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

import pandas as pd

try:  # imported as part of the backend package
    from ...sales_agent.sales_intelligence import (json_safe, load_frames,
                                                   _live, _moved, compute_totals)
except ImportError:  # loose script / tests with this folder on sys.path
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from backend.agents.sales_agent.sales_intelligence import (
        json_safe, load_frames, _live, _moved, compute_totals)

from backend import db


def _day_str(value) -> str:
    return str(value or "")[:10]


def yesterday() -> str:
    return (date.today() - timedelta(days=1)).isoformat()


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

def sales_day(frames: dict, day_from: str, day_to: str) -> list[dict]:
    """Per-day totals across the brief window (inclusive)."""
    orders, items = frames["orders"], frames["order_items"]
    days = []
    start = date.fromisoformat(day_from)
    end = date.fromisoformat(day_to)
    cursor = start
    while cursor <= end:
        key = cursor.isoformat()
        row = compute_totals(orders, items, key, key)
        row["day"] = key
        days.append(row)
        cursor += timedelta(days=1)
    return days


def _qty(items: pd.DataFrame) -> pd.Series:
    """Quantity per line, defaulting to 1 when the stored qty is missing or
    zero — a sale with an unusable quantity still sold one unit."""
    qty = pd.to_numeric(items["qty"], errors="coerce")
    return qty.where(qty > 0, 1)


def product_moves(frames: dict, day: str) -> dict:
    """Most/least sold yesterday plus each line's trailing-7-day average."""
    orders, items = frames["orders"], frames["order_items"]
    day_orders = _live(orders, day, day)
    lines = items[items["order_id"].isin(set(day_orders["id"]))]

    prev_start = (date.fromisoformat(day) - timedelta(days=7)).isoformat()
    prev_end = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    prev_orders = _live(orders, prev_start, prev_end)
    prev_lines = items[items["order_id"].isin(set(prev_orders["id"]))]
    prev_daily = Counter(dict(zip(prev_lines["name"], _qty(prev_lines)))) \
        if not prev_lines.empty else Counter()
    prev_days = max(len(set(prev_orders["day"])), 1)

    def shape(counter: Counter) -> list[dict]:
        revenue = lines.groupby("name")["line_total"].sum() if not lines.empty else {}
        profit = lines.groupby("name")["profit"].sum() if not lines.empty else {}
        return [{"product": name, "units": int(units),
                 "revenue": round(float(revenue.get(name, 0.0)), 2),
                 "profit": round(float(profit.get(name, 0.0)), 2)}
                for name, units in counter.most_common()]

    ranked = shape(Counter(dict(zip(lines["name"], _qty(lines))))
                   if not lines.empty else Counter())
    avg = [{"product": name,
            "avg_units_per_day": round(count / prev_days, 2)}
           for name, count in prev_daily.most_common(15)]
    active_names = {r["product"] for r in ranked}
    least_sold = [row for row in avg if row["product"] not in active_names][:8]
    return {"most_sold": ranked[:8], "least_sold": least_sold,
            "distinct_products_sold": len(ranked)}


def customer_activity(frames: dict, day: str) -> dict:
    """Yesterday's spenders, their all-time favourites, repeat vs new split."""
    orders, items, customers = frames["orders"], frames["order_items"], frames["customers"]
    day_orders = _live(orders, day, day)
    named = day_orders[day_orders["customer_id"].notna()]
    if named.empty:
        walkins = day_orders[day_orders["customer_id"].isna()]
        return {"top_spenders": [], "favourites": [],
                "repeat_customers": 0, "new_customers": 0,
                "walkins": int(len(walkins))}

    names = customers.drop_duplicates("id").set_index("id")["name"].to_dict()
    spend = named.groupby("customer_id")["total"].agg(["sum", "count"])
    top = [{"customer": str(names.get(cid, f"Customer {cid}")),
            "revenue": round(float(row["sum"]), 2),
            "orders": int(row["count"])}
           for cid, row in spend.sort_values("sum", ascending=False).head(5).iterrows()]

    # Favourite = most-bought item of each top spender across ALL history.
    favourites = []
    for row in top:
        cid = next((key for key, value in names.items()
                    if str(value) == row["customer"]), None)
        if cid is None:
            continue
        their_items = items[items["order_id"].isin(
            set(orders[orders["customer_id"] == cid]["id"]))]
        if their_items.empty:
            continue
        favourite, units = Counter(
            dict(zip(their_items["name"], _qty(their_items)))).most_common(1)[0]
        favourites.append({"customer": row["customer"],
                           "favourite": str(favourite),
                           "times_ordered": int(units)})

    first_days = orders.groupby("customer_id")["day"].min().to_dict()
    repeat = sum(1 for cid in named["customer_id"].unique()
                 if str(first_days.get(cid, day)) < day)
    new = int(named["customer_id"].nunique()) - repeat
    walkins = int(len(day_orders[day_orders["customer_id"].isna()]))
    return {"top_spenders": top, "favourites": favourites,
            "repeat_customers": repeat, "new_customers": new, "walkins": walkins}


def complaints(day: str) -> dict:
    """Negative reviews and open complaints raised yesterday (crm tables)."""
    out = {"negative_reviews": 0, "reviews": [], "open_complaints": 0,
           "complaints": [], "unread_reviews": 0}
    try:
        rows = db.read_raw("crm_reviews")
    except db.StoreError:
        rows = []
    for row in rows:
        when = _day_str(row.get("reviewed_at") or row.get("created_at"))
        sentiment = str(row.get("sentiment") or "").strip().lower()
        rating = row.get("rating")
        negative = sentiment == "negative" or (
            rating is not None and float(rating) <= 2)
        if when == day and negative:
            out["negative_reviews"] += 1
            out["reviews"].append({
                "review_id": str(row.get("id")),
                "rating": rating,
                "source": str(row.get("source") or ""),
                "text": str(row.get("text") or "")[:240],
                "tags": row.get("tags") if isinstance(row.get("tags"), list) else [],
                "status": str(row.get("status") or ""),
            })
        if not negative and str(row.get("status") or "").lower() in ("", "new"):
            out["unread_reviews"] += 1
    out["reviews"] = sorted(out["reviews"],
                            key=lambda r: float(r["rating"] or 0))[:8]

    try:
        complaints_rows = db.read_raw("crm_complaints")
    except db.StoreError:
        complaints_rows = []
    for row in complaints_rows:
        status = str(row.get("status") or "").lower()
        if status in ("resolved", "closed"):
            continue
        raised = _day_str(row.get("raised_at") or row.get("created_at"))
        out["open_complaints"] += 1
        if raised == day:
            out["complaints"].append({
                "complaint_id": str(row.get("id")),
                "subject": str(row.get("subject") or ""),
                "review_id": str(row.get("review_id") or ""),
                "severity": str(row.get("severity") or ""),
                "status": status,
            })
    out["complaints"] = out["complaints"][:8]
    return out


def pipeline(frames: dict) -> dict:
    """Live queue needing action right now: undelivered + unpaid."""
    orders = frames["orders"]
    live = orders[orders["status"] != "cancelled"]
    open_statuses = live[live["status"].isin(["open", "confirmed", "preparing", "ready"])]
    due = (live["total"] - live["paid_amount"]).round(2)
    owed_rows = live[due > 0.01]
    return {
        "open_orders": int(len(open_statuses)),
        "open_value": round(float(open_statuses["total"].sum()), 2),
        "unpaid_orders": int(len(owed_rows)),
        "unpaid_amount": round(float(due[due > 0.01].sum()), 2),
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def build_daily_facts(day: str | None = None, brand_id: str | None = None) -> dict:
    """Everything the morning brief needs, computed without any LLM call.

    `day` defaults to yesterday; pass a specific ISO date to re-brief a day.
    """
    day = day or yesterday()
    prev_day = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    frames = load_frames(brand_id=brand_id)

    window_from = (date.fromisoformat(day) - timedelta(days=6)).isoformat()
    today_row = compute_totals(frames["orders"], frames["order_items"], day, day)
    prev_row = compute_totals(frames["orders"], frames["order_items"], prev_day, prev_day)

    def delta(now, before):
        return round((now - before) / before * 100, 1) if before else None

    keys = ("revenue", "orders", "gross_profit", "aov")
    change = {key: delta(today_row[key], prev_row[key]) for key in keys}

    facts = {
        "schema_version": "1.0",
        "brand_id": brand_id,
        "currency": db.currency(brand_id),
        "currency_symbol": db.currency_symbol(brand_id),
        "day": day,
        "previous_day": prev_day,
        "sales": {
            "yesterday": today_row,
            "day_before": prev_row,
            "change_pct": change,
            "change_text": {key: _moved(value) for key, value in change.items()},
            "week": sales_day(frames, window_from, day),
        },
        "products": product_moves(frames, day),
        "customers": customer_activity(frames, day),
        "complaints": complaints(day),
        "pipeline": pipeline(frames),
        "data_quality_notes": [
            "Cancelled orders are excluded everywhere; walk-ins have no customer id.",
            "Complaint counts read crm_reviews/crm_complaints; missing tables degrade to zero.",
            "Least-sold lists products selling in the previous week but not yesterday.",
        ],
    }
    return json_safe(facts)
