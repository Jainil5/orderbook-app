"""Deterministic sales-intelligence calculations over the Supabase store.

Every figure in the brief is computed here with pandas; the LLM in
sales_agent.py only narrates this JSON and never produces numbers.

Scope note: like analytics.snapshot, metrics exclude cancelled orders ("live"
rows) so refunds/voids do not inflate revenue or margin figures.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import pandas as pd

try:  # imported as part of the backend package
    from .... import db
except ImportError:  # loose script / tests with this folder on sys.path
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from backend import db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _json_default(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    return str(value)


def json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=_json_default, ensure_ascii=False))


def _num(frame: pd.DataFrame, *cols: str) -> None:
    for col in cols:
        if col in frame.columns:
            frame[col] = pd.to_numeric(frame[col], errors="coerce").fillna(0.0)


def resolve_range(days: int = 30,
                  date_from: str | None = None,
                  date_to: str | None = None) -> dict:
    """Inclusive day window plus the equally-sized previous period."""
    if date_from or date_to:
        end = date.fromisoformat(date_to) if date_to else date.today()
        start = (date.fromisoformat(date_from) if date_from
                 else end - timedelta(days=days - 1))
    else:
        end = date.today()
        start = end - timedelta(days=days - 1)
    span = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span - 1)
    return {
        "from": start.isoformat(), "to": end.isoformat(), "days": span,
        "prev_from": prev_start.isoformat(), "prev_to": prev_end.isoformat(),
    }


def _line_cost(items: pd.DataFrame) -> pd.Series:
    """Per-line cost using the order line's own cost_price, falling back to
    the products catalogue cost, then to 0. Snapshot costs are often blank or
    zero in Supabase, which would otherwise fake a 100% margin."""
    if items.empty:
        return pd.Series(dtype=float)
    unit_cost = pd.to_numeric(items.get("cost_price"), errors="coerce").fillna(0.0)
    qty = pd.to_numeric(items.get("qty"), errors="coerce").fillna(0.0)
    if "product_id" in items.columns:
        try:
            catalogue = {p["id"]: float(p.get("cost_price") or 0)
                         for p in db.read("products")}
        except (TypeError, ValueError):
            catalogue = {}
        fallback = items["product_id"].map(catalogue).fillna(0.0)
        unit_cost = unit_cost.where(unit_cost > 0, fallback)
    return (unit_cost * qty).astype(float)


def load_frames(brand_id: str | None = None) -> dict[str, pd.DataFrame]:
    """Orders/items/products/customers as DataFrames, scoped to one brand.

    Extra Supabase columns (payment_status, guests, deposit_percent …) ride
    along on top of the core schema, same approach as analytics._frames.
    Returns DataFrames; run json_safe() on composed outputs, never on frames.
    """
    frames: dict[str, pd.DataFrame] = {}
    for table in ("orders", "order_items", "products", "customers"):
        rows = db.read(table)
        base = pd.DataFrame(rows, columns=db.columns(table))
        cols = set(db.columns(table))
        extra_names = sorted({k for r in rows for k in r if k not in cols})
        extras = pd.DataFrame([[r.get(k) for k in extra_names] for r in rows],
                              index=base.index, columns=extra_names)
        frame = pd.concat([base, extras], axis=1)
        if brand_id and "brand_id" in frame.columns:
            frame = frame[frame["brand_id"].astype(str) == str(brand_id)]
        frames[table] = frame

    orders = frames["orders"]
    _num(orders, "subtotal", "discount", "tax", "total", "paid_amount",
         "fees_total", "guests", "deposit_percent")
    orders["day"] = orders["created_at"].astype(str).str.slice(0, 10)
    items = frames["order_items"]
    _num(items, "qty", "unit_price", "cost_price", "line_total", "line_discount")
    items["profit"] = items["line_total"] - _line_cost(items)
    _num(frames["products"], "price", "cost_price")
    return frames


def _live(orders: pd.DataFrame, rng_from: str, rng_to: str) -> pd.DataFrame:
    return orders[(orders["status"] != "cancelled")
                  & orders["day"].between(rng_from, rng_to)]


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

def compute_totals(orders: pd.DataFrame, items: pd.DataFrame,
                   rng_from: str, rng_to: str) -> dict:
    live = _live(orders, rng_from, rng_to)
    lines = items[items["order_id"].isin(set(live["id"]))]
    revenue = round(float(live["total"].sum()), 2)
    profit = round(float(lines["profit"].sum()), 2)
    count = int(len(live))
    return {
        "revenue": revenue,
        "orders": count,
        "units": int(lines["qty"].sum()),
        "aov": round(revenue / count, 2) if count else 0.0,
        "gross_profit": profit,
        "margin_pct": round(profit / revenue * 100, 1) if revenue else 0.0,
        "discounts": round(float(live["discount"].sum()), 2),
        "avg_discount_depth_pct": round(
            float(live["discount"].sum())
            / float((live["subtotal"] + live["discount"]).sum()) * 100, 1)
        if float((live["subtotal"] + live["discount"]).sum()) else 0.0,
    }


def channel_performance(orders: pd.DataFrame, items: pd.DataFrame,
                        rng_from: str, rng_to: str) -> list[dict]:
    live = _live(orders, rng_from, rng_to)
    if live.empty or "channel" not in live.columns:
        return []
    out = []
    for channel, group in live.groupby("channel"):
        key = str(channel)
        if key in ("", "nan", "None"):
            continue
        lines = items[items["order_id"].isin(set(group["id"]))]
        revenue = round(float(group["total"].sum()), 2)
        cost = round(float(_line_cost(lines).sum()), 2)
        profit = round(revenue - cost, 2)
        row = {
            "channel": key,
            "orders": int(len(group)),
            "revenue": revenue,
            "aov": round(revenue / len(group), 2),
            "gross_profit": profit,
            "margin_pct": round(profit / revenue * 100, 1) if revenue else 0.0,
            "discounts": round(float(group["discount"].sum()), 2),
        }
        seated = group[pd.to_numeric(group["guests"], errors="coerce") > 0] \
            if "guests" in group.columns else group.iloc[0:0]
        if len(seated):
            covers = float(pd.to_numeric(seated["guests"], errors="coerce").sum())
            row["covers"] = int(covers)
            row["revenue_per_cover"] = round(
                float(pd.to_numeric(seated["total"], errors="coerce").sum()) / covers, 2) \
                if covers else 0.0
        out.append(row)
    return sorted(out, key=lambda r: r["revenue"], reverse=True)


def product_profitability(items: pd.DataFrame, top_n: int = 8) -> dict:
    if items.empty:
        return {"most_profitable": [], "margin_traps": [], "hidden_gems": []}
    by_product = items.groupby("name").agg(
        units=("qty", "sum"), revenue=("line_total", "sum"),
        profit=("profit", "sum")).copy()
    by_product["margin_pct"] = [
        round(float(r["profit"]) / float(r["revenue"]) * 100, 1) if r["revenue"] > 0 else 0.0
        for _, r in by_product.iterrows()
    ]

    def rows(frame: pd.DataFrame, limit: int) -> list[dict]:
        return [{"product": name, "units": int(r["units"]),
                 "revenue": round(float(r["revenue"]), 2),
                 "profit": round(float(r["profit"]), 2),
                 "margin_pct": float(r["margin_pct"])}
                for name, r in frame.head(limit).iterrows()]

    most = rows(by_product.sort_values("profit", ascending=False), top_n)
    with_volume = by_product[by_product["units"] >= 3]
    traps = rows(with_volume[with_volume["margin_pct"] < 30]
                 .sort_values("margin_pct"), 5)
    median_margin = float(by_product["margin_pct"].median()) if len(by_product) else 0.0
    gems = rows(by_product[(by_product["margin_pct"] > median_margin + 10)
                           & (by_product["units"] <= max(1, int(by_product["units"].median())))]
                .sort_values("margin_pct", ascending=False), 5)
    return {"most_profitable": most, "margin_traps": traps, "hidden_gems": gems}


def discount_effectiveness(orders: pd.DataFrame, items: pd.DataFrame,
                           rng_from: str, rng_to: str,
                           prev_from: str, prev_to: str) -> dict:
    live = _live(orders, rng_from, rng_to)
    discounted = live[live["discount"] > 0]
    full = live[live["discount"] <= 0]
    promo_col = "offer_code_snapshot" if "offer_code_snapshot" in live.columns else None
    codes = []
    if promo_col:
        promoted = live[live[promo_col].notna()
                        & (live[promo_col].astype(str).str.strip() != "")]
        for code, group in promoted.groupby(promo_col):
            codes.append({
                "code": str(code),
                "orders": int(len(group)),
                "revenue": round(float(group["total"].sum()), 2),
                "discount_given": round(float(group["discount"].sum()), 2),
            })
        codes.sort(key=lambda r: r["revenue"], reverse=True)

    prev_revenue = round(float(_live(orders, prev_from, prev_to)["total"].sum()), 2)
    cur_revenue = round(float(live["total"].sum()), 2)
    given = round(float(discounted["discount"].sum()), 2)
    return {
        "discounted_orders": int(len(discounted)),
        "discount_share_pct": round(len(discounted) / len(live) * 100, 1) if len(live) else 0.0,
        "discounts_given": given,
        "avg_order_value_discounted": round(
            float(discounted["total"].sum()) / len(discounted), 2) if len(discounted) else 0.0,
        "avg_order_value_full": round(
            float(full["total"].sum()) / len(full), 2) if len(full) else 0.0,
        "revenue_change_vs_prev_pct": round(
            (cur_revenue - prev_revenue) / prev_revenue * 100, 1) if prev_revenue else None,
        "promo_codes": codes[:8],
    }


def receivables(orders: pd.DataFrame) -> dict:
    """Outstanding money across ALL open periods, not just the report range:
    anything unpaid on a non-cancelled order is collectable today."""
    live = orders[orders["status"] != "cancelled"]
    due = (live["total"] - live["paid_amount"]).round(2)
    owed = live[due > 0.01].copy()
    owed["due"] = due[owed.index]
    if owed.empty:
        return {"orders": 0, "amount": 0.0, "oldest_days": 0, "list": []}
    today = date.today()

    def _age(value) -> int:
        try:
            return (today - date.fromisoformat(str(value)[:10])).days
        except ValueError:
            return 0

    owed["age_days"] = [_age(d) for d in owed["day"]]
    ages = owed["age_days"].tolist()
    buckets = {"0-7": 0, "8-30": 0, "31+": 0}
    for age in ages:
        buckets["0-7" if age <= 7 else "8-30" if age <= 30 else "31+"] += 1
    list_rows = [
        {"order_no": str(r.get("order_no") or r["id"]),
         "customer": str(r.get("customer_name_snapshot") or ""),
         "channel": str(r.get("channel") or ""),
         "outstanding": round(float(r["due"]), 2),
         "age_days": int(r["age_days"]),
         "payment_status": str(r.get("payment_status") or "")}
        for _, r in owed.sort_values("due", ascending=False).head(10).iterrows()
    ]
    return {
        "orders": int(len(owed)),
        "amount": round(float(owed["due"].sum()), 2),
        "oldest_days": int(max(ages)) if ages else 0,
        "aging_buckets": buckets,
        "list": list_rows,
    }


def _moved(pct: float | None) -> str:
    """One change figure phrased as words.

    The narration is told not to recalculate, but a model comparing two totals
    will still do the division and sometimes report the wrong percentage. The
    wording it wants is cheap to compute here, so it only has to copy it.
    """
    if pct is None:
        return "no comparable previous period"
    if pct == 0:
        return "flat"
    return f"{'up' if pct > 0 else 'down'} {abs(pct)}%"


def _slim(brief: dict) -> dict:
    """The brief without per-row lists — same totals, a fraction of the tokens.

    Reasoning models spend their completion budget re-deriving long inputs; a
    bulky prompt is how empty answers happen. The full payload still ships to
    API clients; only the narration sees this digest.
    """
    slim = {key: value for key, value in brief.items() if key != "receivables"}
    owed = dict(brief["receivables"])
    owed["top_debtors"] = [
        {"order_no": row["order_no"], "outstanding": row["outstanding"],
         "age_days": row["age_days"]} for row in owed.pop("list", [])[:5]]
    slim["receivables"] = owed
    return slim


def recommendations(brief: dict) -> list[str]:
    """Rule-based actions derived from the computed sections — deterministic,
    so they survive even when the narration LLM is unavailable."""
    recs: list[str] = []
    totals = brief["totals"]
    channels = brief["channels"]
    profitability = brief["product_profitability"]
    discounts = brief["discount_effectiveness"]
    owed = brief["receivables"]

    if channels:
        best = max(channels, key=lambda c: c["margin_pct"])
        worst = min(channels, key=lambda c: c["margin_pct"])
        if best["channel"] != worst["channel"] and best["margin_pct"] - worst["margin_pct"] > 5:
            recs.append(
                f"{best['channel']} earns the best margin ({best['margin_pct']}%) while "
                f"{worst['channel']} lags at {worst['margin_pct']}% — review pricing or "
                f"fees on {worst['channel']}.")
    if profitability["margin_traps"]:
        names = ", ".join(r["product"] for r in profitability["margin_traps"][:3])
        recs.append(f"Margin traps selling in volume: {names}. Raise price or renegotiate cost.")
    if profitability["hidden_gems"]:
        names = ", ".join(r["product"] for r in profitability["hidden_gems"][:3])
        recs.append(f"High-margin, low-volume items worth promoting: {names}.")
    if totals["discounts"] > 0 and totals["revenue"] > 0 and \
            totals["discounts"] / (totals["discounts"] + totals["revenue"]) > 0.08:
        recs.append(
            f"Discounts reached {totals['discounts']:,.0f} this period "
            f"(depth {totals['avg_discount_depth_pct']}%) — cap or target them.")
    if discounts["avg_order_value_discounted"] and discounts["avg_order_value_full"] and \
            discounts["avg_order_value_discounted"] <= discounts["avg_order_value_full"]:
        recs.append("Discounted orders do not outspend full-price ones — the promos are "
                    "giving away margin, not buying volume.")
    if owed["amount"] > 0:
        recs.append(f"Collect {owed['amount']:,.0f} across {owed['orders']} unpaid orders "
                    f"(oldest {owed['oldest_days']} days). Start with the aging 31+ bucket.")
    if not recs:
        recs.append("No structural issues detected this period — margins, discounts and "
                    "receivables all look healthy.")
    return recs


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def build_brief(days: int = 30, brand_id: str | None = None,
                date_from: str | None = None, date_to: str | None = None,
                top_n: int = 8) -> dict:
    """All deterministic sales-analyst sections for one brand and range."""
    rng = resolve_range(days, date_from, date_to)
    frames = load_frames(brand_id=brand_id)
    orders, items = frames["orders"], frames["order_items"]

    current = compute_totals(orders, items, rng["from"], rng["to"])
    previous = compute_totals(orders, items, rng["prev_from"], rng["prev_to"])

    def delta(now: float, prev: float) -> float | None:
        return round((now - prev) / prev * 100, 1) if prev else None

    change = {key: delta(current[key], previous[key])
              for key in ("revenue", "orders", "gross_profit", "aov")}

    brief = {
        "schema_version": "1.0",
        "brand_id": brand_id,
        "currency": db.currency(brand_id),
        "currency_symbol": db.currency_symbol(brand_id),
        "period": {"start_date": rng["from"], "end_date": rng["to"],
                   "days": rng["days"],
                   "comparison": {"start_date": rng["prev_from"],
                                  "end_date": rng["prev_to"]}},
        "totals": current,
        "previous_totals": previous,
        "change": change,
        "change_text": {key: _moved(value) for key, value in change.items()},
        "channels": channel_performance(orders, items, rng["from"], rng["to"]),
        "product_profitability": product_profitability(items, top_n=top_n),
        "discount_effectiveness": discount_effectiveness(
            orders, items, rng["from"], rng["to"], rng["prev_from"], rng["prev_to"]),
        "receivables": receivables(orders),
        "data_quality_notes": [
            "Cancelled orders are excluded from revenue, margin and channel metrics.",
            "Product profit uses the cost_price stored on each order line, "
            "falling back to the products catalogue cost when the snapshot is blank.",
            "Receivables cover all unpaid non-cancelled orders, not only the report period.",
        ],
    }
    brief = json_safe(brief)
    brief["recommendations"] = recommendations(brief)
    return brief
