"""Deterministic projections from this store's own history.

Every figure here is arithmetic on Supabase history — a weekday median with the sparse
weekdays pulled back towards the flat median, and a robust (median/MAD) test for
unusual days. Nothing is fitted, tuned, or guessed, and the AI layer only reads
these numbers back; it never projects anything itself.
"""
from datetime import date, timedelta

import pandas as pd

from backend.route_models import analytics

HISTORY_DAYS = 120     # roughly a season of trading
FORWARD_DAYS = 7       # what the owner is actually shown
ANOMALY_DAYS = 60      # how far back the unusual-day test looks
RECENT_DAYS = 28       # the window a product's trend is measured over

# Below this many samples for a weekday, its own median is ignored; above it the
# weekday median is blended with the flat median using n / (n + _SHRINK_DAYS).
_MIN_WEEKDAY_SAMPLES = 3
_SHRINK_DAYS = 3.0
# 3.5 is the textbook outlier cut and never fires on a small store's daily
# series; 2.5 flags roughly one day in twenty, which is what an owner reads as
# "occasionally unusual".
_Z_THRESHOLD = 2.5
# A day also has to be this far off its weekday expectation in percentage terms,
# so a statistically loud but commercially irrelevant wobble is not reported.
MIN_DEVIATION_PCT = 25.0
_MIN_ANOMALY_TRADING_DAYS = 21


def _daily(history_days: int) -> pd.DataFrame:
    """One row per calendar day ending today, with trading days at zero."""
    frames = analytics._frames()
    end = date.today()
    start = end - timedelta(days=history_days - 1)
    live = analytics._live_in(frames["orders"], start.isoformat(), end.isoformat())
    days = [d.date().isoformat() for d in pd.date_range(start, end, freq="D")]
    revenue = live.groupby("day")["total"].sum()
    counts = live.groupby("day").size()
    daily = pd.DataFrame({
        "day": days,
        "revenue": [float(revenue.get(d, 0.0)) for d in days],
        "orders": [int(counts.get(d, 0)) for d in days],
    })
    # Same weekday index analytics uses, so Sun is 0 everywhere in the app.
    daily["wd"] = (pd.to_datetime(daily["day"]).dt.day_of_week + 1) % 7
    return daily


def _profile(daily: pd.DataFrame) -> dict[int, dict]:
    """Expected revenue, orders and ordinary spread for each weekday."""
    flat_revenue = float(daily["revenue"].median())
    flat_orders = float(daily["orders"].median())
    flat_low, flat_high = (float(v) for v in daily["revenue"].quantile([0.25, 0.75]))
    profile = {wd: {"revenue": flat_revenue, "orders": flat_orders,
                    "low": flat_low, "high": flat_high, "samples": 0}
               for wd in range(7)}
    for wd, group in daily.groupby("wd"):
        n = len(group)
        if n < _MIN_WEEKDAY_SAMPLES:
            continue
        weight = n / (n + _SHRINK_DAYS)
        low, high = (float(v) for v in group["revenue"].quantile([0.25, 0.75]))
        expected = weight * float(group["revenue"].median()) + (1 - weight) * flat_revenue
        profile[int(wd)] = {
            "revenue": expected,
            "orders": weight * float(group["orders"].median()) + (1 - weight) * flat_orders,
            "low": min(low, expected),
            "high": max(high, expected),
            "samples": n,
        }
    return profile


def _confidence(samples: int, trading_days: int) -> str:
    """How much of the week the store has actually traded, not just how many
    rows the window holds — a store three weeks old has 120 dated rows and no
    pattern yet."""
    if trading_days < 7:
        return "insufficient"
    if samples >= 8:
        return "high"
    if samples >= 4:
        return "medium"
    return "low"


def forecast(days: int = FORWARD_DAYS, history: int = HISTORY_DAYS) -> dict:
    """Expected revenue and order count for each day from tomorrow onward."""
    daily = _daily(history)
    profile = _profile(daily)
    first = date.today() + timedelta(days=1)
    rows = []
    for stamp in pd.date_range(first, first + timedelta(days=days - 1), freq="D"):
        wd = (stamp.day_of_week + 1) % 7
        expected = profile[wd]
        rows.append({
            "day": stamp.date().isoformat(),
            "weekday": analytics._WEEKDAYS[wd],
            "revenue": round(expected["revenue"], 2),
            "orders": max(0, round(expected["orders"])),
            "low": round(max(0.0, expected["low"]), 2),
            "high": round(expected["high"], 2),
        })
    weakest = min(profile[wd]["samples"] for wd in range(7))
    traded = int((daily["orders"] > 0).sum())
    return {
        "from": rows[0]["day"] if rows else None,
        "to": rows[-1]["day"] if rows else None,
        "days": rows,
        "totals": {
            "revenue": round(sum(r["revenue"] for r in rows), 2),
            "orders": sum(r["orders"] for r in rows),
            "low": round(sum(r["low"] for r in rows), 2),
            "high": round(sum(r["high"] for r in rows), 2),
        },
        "basis": {
            "method": "weekday medians shrunk to the daily median",
            "history_days": history,
            "trading_days_observed": traded,
            "orders_observed": int(daily["orders"].sum()),
            "weekday_samples": weakest,
            "confidence": _confidence(weakest, traded),
        },
    }


def prep(days: int = FORWARD_DAYS, top: int = 6, history: int = HISTORY_DAYS,
         recent_days: int = RECENT_DAYS) -> list[dict]:
    """What each product is likely to sell over the next `days`, from how fast it
    has sold in the last `recent_days`, with the trend against the stretch
    before that so a falling item is not quietly prepared for anyway."""
    frames = analytics._frames()
    end = date.today()
    start = end - timedelta(days=history - 1)
    split = (end - timedelta(days=recent_days - 1)).isoformat()
    live = analytics._live_in(frames["orders"], start.isoformat(), end.isoformat())
    lines = frames["order_items"][frames["order_items"]["order_id"].isin(set(live["id"]))]
    if lines.empty:
        return []
    days_before_recent = max(history - recent_days, 1)
    grouped = lines.groupby("name").agg(units=("qty", "sum"))
    recent_ids = set(live[live["day"] >= split]["id"])
    grouped["recent_units"] = (
        lines[lines["order_id"].isin(recent_ids)].groupby("name")["qty"].sum()
        .reindex(grouped.index).fillna(0.0))
    rows = []
    recent = grouped.sort_values("recent_units", ascending=False).head(top)
    for name, r in recent.iterrows():
        recent_rate = float(r["recent_units"]) / recent_days
        prior_rate = (float(r["units"]) - float(r["recent_units"])) / days_before_recent
        rows.append({
            "product": name,
            "expected_units": int(round(recent_rate * days)),
            "recent_units": int(round(float(r["recent_units"]))),
            "trend_pct": analytics._pct(recent_rate, prior_rate),
        })
    return rows


def anomalies(days: int = ANOMALY_DAYS, history: int = HISTORY_DAYS) -> dict:
    """Days whose revenue sits outside the ordinary spread for that weekday.

    The scale is a median absolute deviation on residuals, so one bad day cannot
    widen its own fences — but a perfectly flat history collapses MAD to zero,
    and there the plain standard deviation is used instead. A day has to be both
    statistically off and meaningfully off to be reported.
    """
    daily = _daily(history)
    profile = _profile(daily)
    window = daily.tail(days).copy()
    window["expected"] = window["wd"].map(lambda wd: profile[int(wd)]["revenue"])
    residual = window["revenue"] - window["expected"]
    mad = 1.4826 * float((residual - residual.median()).abs().median())
    # MAD is the scale of choice; the standard deviation only stands in when a
    # flat history drives MAD to zero, because a single spike would then go
    # undetected rather than reported.
    spread = mad if mad > 0 else (float(residual.std(ddof=1)) if len(window) > 1 else 0.0)
    traded = int((window["orders"] > 0).sum())
    enough = spread > 0 and traded >= _MIN_ANOMALY_TRADING_DAYS
    found: list[dict] = []
    if enough:
        scores = (residual - residual.median()) / spread
        hits = window.loc[scores.abs() >= _Z_THRESHOLD].copy()
        hits["z"] = scores.loc[hits.index]
        for _, row in hits.iterrows():
            expected = float(row["expected"])
            revenue = float(row["revenue"])
            deviation = analytics._pct(revenue, expected)
            if deviation is not None and abs(deviation) < MIN_DEVIATION_PCT:
                continue
            found.append({
                "day": row["day"],
                "weekday": analytics._WEEKDAYS[int(row["wd"])],
                "revenue": round(revenue, 2),
                "expected": round(expected, 2),
                "deviation_pct": deviation,
                "direction": "high" if row["z"] > 0 else "low",
                "score": round(float(row["z"]), 1),
            })
    found.sort(key=lambda r: abs(r["score"]), reverse=True)
    return {
        "days": found[:6],
        "basis": {
            "window_days": days,
            "method": "median absolute deviation against the weekday expectation",
            "threshold": _Z_THRESHOLD,
            "min_deviation_pct": MIN_DEVIATION_PCT,
            "trading_days": traded,
            "min_trading_days": _MIN_ANOMALY_TRADING_DAYS,
            "sufficient_history": enough,
        },
    }


def brief(days: int = FORWARD_DAYS, history: int = HISTORY_DAYS) -> dict:
    """One payload for the Ahead card: projection, prep list, unusual days."""
    return {
        "days": days,
        "recent_days": RECENT_DAYS,
        "forecast": forecast(days, history),
        "prep": prep(days=days, history=history),
        "anomalies": anomalies(history=history),
    }


def facts(money, days: int = FORWARD_DAYS) -> str:
    """Prompt lines for the Ahead section — prose only, numbers as given."""
    forward = forecast(days=days)
    unusual = anomalies()
    basis = forward["basis"]
    lines = [
        f"Next {days} days projected {money(forward['totals']['revenue'])} revenue on "
        f"{forward['totals']['orders']} orders (ordinary spread "
        f"{money(forward['totals']['low'])} to {money(forward['totals']['high'])}; "
        f"confidence {basis['confidence']}, built on "
        f"{basis['trading_days_observed']} trading days)",
    ]
    busiest = max(forward["days"], key=lambda r: r["revenue"], default=None)
    if busiest:
        lines.append(
            f"Projected busiest day {busiest['weekday']} {busiest['day']} at "
            f"{money(busiest['revenue'])} on {busiest['orders']} orders")
    quiet = min(forward["days"], key=lambda r: r["revenue"], default=None)
    if quiet:
        lines.append(
            f"Projected quietest day {quiet['weekday']} {quiet['day']} at "
            f"{money(quiet['revenue'])} on {quiet['orders']} orders")
    expected_units = ", ".join(
        f"{r['product']} ({r['expected_units']} units"
        + (f", {r['trend_pct']:+g}% on the prior stretch)" if r["trend_pct"] is not None
           else ")")
        for r in prep(days=days))
    lines.append(f"Expected units over the next {days} days: "
                 + (expected_units or "no sales history to project from"))
    if unusual["days"]:
        lines.append("Unusual days in the last "
                     f"{unusual['basis']['window_days']} days: "
                     + ", ".join(
                         f"{r['weekday']} {r['day']} took {money(r['revenue'])} against a "
                         f"usual {money(r['expected'])}"
                         + (f" ({r['deviation_pct']:+.0f}%)"
                            if r["deviation_pct"] is not None else f", {r['direction']}")
                         for r in unusual["days"]))
    else:
        lines.append(f"Unusual days in the last {unusual['basis']['window_days']} days: "
                     "none outside the ordinary spread")
    return "\n".join(lines)
