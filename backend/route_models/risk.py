"""Fulfilment risk for the live queue.

The order records show when an order was raised and last touched, but not
how long each stage took, so there is no measured history to grade against.
These allowances are therefore stated starter assumptions, not figures learned
from this store: an order is graded by how far past the allowance for its
current stage it has run since it was raised.
"""
from datetime import datetime

from backend import db
from backend.route_models import customers

# Minutes from raising an order to reaching each stage. The target is the sum of
# the stages an order has passed through, so a "preparing" order is expected to
# be at most 20 + 30 + 45 minutes old.
TARGET_MINUTES = {"open": 20, "confirmed": 50, "preparing": 95, "ready": 125}
LEVELS = [("critical", 3.0), ("late", 1.75), ("watch", 1.0)]
BASIS = ("starter allowances of 20 minutes to confirm, 30 to accept, 45 to prepare "
         "and 30 to hand over, added up per stage; not measured from your history")


def _stamp(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


def at_risk(now: datetime | None = None) -> dict:
    """The live queue, worst first.

    Every undelivered order is listed so the counter can read its age: an order
    still inside its allowance comes back with `level` None rather than being
    dropped, because "nothing flagged" and "nothing waiting" are different
    statements.
    """
    moment = now or datetime.now()
    rows = []
    for order in db.read("orders"):
        target = TARGET_MINUTES.get(order["status"])
        if target is None:
            continue
        minutes = round((moment - _stamp(order["created_at"])).total_seconds() / 60, 1)
        ratio = round(minutes / target, 1)
        rows.append({
            "id": order["id"],
            "order_no": order["order_no"],
            "status": order["status"],
            "channel": order["channel"],
            "customer_name": customers.label(db.get("customers", order["customer_id"]))
                             if order["customer_id"] else None,
            "total": order["total"],
            "outstanding": round(max(order["total"] - order["paid_amount"], 0), 2),
            "minutes_since_raised": minutes,
            "target_minutes": target,
            "ratio": ratio,
            "level": next((name for name, floor in LEVELS if ratio >= floor), None),
            "created_at": order["created_at"],
            "updated_at": order["updated_at"],
        })
    rows.sort(key=lambda r: r["ratio"], reverse=True)
    flagged = [r for r in rows if r["level"]]
    return {
        "target_minutes": TARGET_MINUTES,
        "basis": BASIS,
        "waiting": len(rows),
        "flagged": len(flagged),
        "counts": {name: sum(1 for r in flagged if r["level"] == name)
                   for name, _ in LEVELS},
        "orders": rows,
    }


def _human(minutes: float) -> str:
    """A queue age the owner can read at a glance, for the prose layer only."""
    value = int(round(minutes))
    if value < 60:
        return f"{value} minutes"
    if value < 60 * 24:
        return f"{round(value / 60, 1)} hours"
    return f"{round(value / (60 * 24), 1)} days"


def _count(n: int, word: str) -> str:
    """Agreement-safe counting, so a one-order queue does not read as plural."""
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def facts(money) -> str:
    """Prompt lines for the Queue section of the AI brief."""
    queue = at_risk()
    graded = [r for r in queue["orders"] if r["level"]]
    if not graded:
        return (f"Queue: {_count(queue['waiting'], 'undelivered order')}, "
                "none past the stage allowance")
    listed = ", ".join(
        f"{r['order_no']} ({r['status']}, {r['level']}, raised "
        f"{_human(r['minutes_since_raised'])} ago against a "
        f"{r['target_minutes']}-minute allowance, "
        f"{money(r['outstanding'])} unpaid)" for r in graded)
    return (f"Queue: {len(graded)} of "
            f"{_count(queue['waiting'], 'undelivered order')} past the stage "
            f"allowance: {listed}\nAllowances used: {BASIS}")
