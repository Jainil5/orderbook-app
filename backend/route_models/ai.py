
from datetime import datetime

from dotenv import load_dotenv

from backend import db
from backend.route_models import analytics, forecasts, risk
from backend.services.model import MODEL, NARRATE_KWARGS, llm
load_dotenv()


class AiUnavailable(Exception):
    """Provider unreachable, model missing, or auth failed — the UI still shows
    the numbers, which never depend on the model."""


# Brevity is load-bearing, not style. This model re-derives and re-checks every
# figure it is told about, and a rule-list long enough sends it past the whole
# output budget — content then comes back empty. The wording of the FACTS lines
# carries the guardrails this prompt used to spell out: they already say
# "projected", "usual" and "allowance", so the answer cannot read them as history.
# Adding rules back can tip it over again.
PREAMBLE = """Read the FACTS about a small retail/food shop and write for its owner
a summary of the period those facts cover.
Four lines, each starting with its heading. Money exactly as given. No advice.
Orders: how many, at what revenue. Profit: gross profit and margin.
Mix: what sold and who paid. Now: the undelivered queue, then the projected week.
One sentence each. If the period holds no orders, say so once and write only Orders and Now.
Under 130 words."""


# Named windows, so the UI asks for "today" or "week" rather than counting days.
DURATIONS = {"today": 1, "week": 7, "month": 30, "quarter": 90}


def _days(duration: str) -> int:
    try:
        return DURATIONS[duration]
    except KeyError:
        raise ValueError(
            f"unknown duration {duration!r}; use one of {', '.join(DURATIONS)}") from None


_SYMBOLS = db.CURRENCY_SYMBOLS


def _facts(snapshot: dict, money) -> str:
    t, p, c = snapshot["totals"], snapshot["previous"], snapshot["change"]
    lines = [
        f"Period: {snapshot['range']['from']} to {snapshot['range']['to']} "
        f"({snapshot['range']['days']} days), compared with "
        f"{snapshot['range']['prev_from']} to {snapshot['range']['prev_to']}",
        f"Revenue {money(t['revenue'])} (previous {money(p['revenue'])}, change {c['revenue_pct']}%)",
        f"Orders {t['orders']} (previous {p['orders']}, change {c['orders_pct']}%)",
        f"Average order value {money(t['aov'])} (previous {money(p['aov'])}, change {c['aov_pct']}%)",
        f"Units sold {t['units']}, lines per order {t['avg_lines_per_order']}",
        f"Gross profit {money(t['gross_profit'])}, margin {t['margin_pct']}% "
        f"(previous margin {p['margin_pct']}%, change {c['margin_pts']} points)",
        f"Discounts given {money(t['discounts'])}, tax collected {money(t['tax'])}, "
        f"outstanding receivables {money(t['outstanding'])}",
        f"Cancelled orders {t['cancelled']} ({t['cancelled_pct']}% of all orders)",
        "Top products by revenue: " + ", ".join(
            f"{r['product']} ({money(r['revenue'])}, {r['units']} units)" for r in snapshot["top_products"]),
        "Lowest-margin products with real volume: " + (", ".join(
            f"{r['product']} ({r['margin_pct']}% margin on {r['units']} units)"
            for r in snapshot["low_margin_products"]) or "none"),
        "Revenue by category: " + ", ".join(
            f"{r['category']} ({money(r['revenue'])})" for r in snapshot["categories"]),
        "Best day: " + (f"{snapshot['best_day']['day']} at {money(snapshot['best_day']['revenue'])}"
                        if snapshot["best_day"] else "no orders in period"),
        "Worst day: " + (f"{snapshot['worst_day']['day']} at {money(snapshot['worst_day']['revenue'])}"
                         if snapshot["worst_day"] else "no orders in period"),
        "Weekday pattern: " + ", ".join(
            f"{r['day']} ({money(r['revenue'])})" for r in snapshot["weekday"]),
        f"Walk-in orders {snapshot['walkins']['orders']} worth {money(snapshot['walkins']['revenue'])}",
        "Top customers: " + (", ".join(
            f"{r['customer']} ({money(r['revenue'])} over {r['orders']} orders)"
            for r in snapshot["top_customers"]) or "none recorded"),
        "Payment mix: " + ", ".join(
            f"{r['payment_method']} ({money(r['collected'])})" for r in snapshot["payments"]),
        "Open pipeline: " + (", ".join(
            f"{r['status']} {r['orders']}" for r in snapshot["statuses"]) or "none"),
    ]
    # Ahead of the observed figures: what the same history projects, and where the
    # live queue has run past its allowance. Still computed, never model-made.
    lines += [forecasts.facts(money), risk.facts(money)]
    return "\n".join(lines)


def _complete(prompt: str) -> str:
    try:
        # Thinking off, and no extra token cap: this call only words figures the
        # server already computed, and a reasoning trace is billed against the
        # same completion budget as the answer. Left on, the owner summary failed
        # at random — the month window answered once in 46s and came back empty
        # ("model returned no text", a 503) at 62s on the identical prompt.
        result = llm.invoke(prompt, **NARRATE_KWARGS)
    except Exception as exc:  # any provider/HTTP/auth failure
        raise AiUnavailable(str(exc)) from exc
    text = (result.content or "").replace("**", "").strip()
    if not text:
        raise AiUnavailable("model returned no text")
    return text


def narrate(snapshot: dict, currency: str = "INR") -> dict:
    symbol = _SYMBOLS.get(currency, currency + " ")
    money = lambda v: f"{symbol}{round(float(v), 2):,}"
    text = _complete(f"{PREAMBLE}\n\nFACTS\n{_facts(snapshot, money)}")
    return {"summary": text, "model": MODEL,
            "generated_at": datetime.now().isoformat(timespec="seconds")}


def generate_insights(duration: str = "today") -> dict:
    """The summary behind the Intelligence button: today's orders, profit and
    queue by default, or a longer window on request. Every figure comes from
    analytics; the model only words them."""
    snapshot = analytics.snapshot(days=_days(duration))
    out = narrate(snapshot, db.get("settings", 1)["currency"])
    return {**out, "duration": duration, "range": snapshot["range"]}
