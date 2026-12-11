"""The store profile the UI needs to render its forms: the settings row, the
allowed values for order fields, the categories actually in use, and the brand
scope those values are read under."""
from backend import db
from backend.route_models import analytics, orders, products


def payload() -> dict:
    """The store profile, including the brand this process reads as.

    The brand belongs here because every other number is scoped to it, so the
    sidebar can name the same store the figures came from. It is reported, not
    offered: OrderBook serves one store and nothing switches it.
    """
    active = str(db.active_brand() or db.default_brand())
    row = next((b for b in db.read_raw("brands") if str(b["id"]) == active), None)
    return {**db.get("settings", 1),
            "brand": active,
            "brand_name": (row or {}).get("name") or active,
            "statuses": analytics.STATUSES,
            "channels": orders.CHANNELS,
            "payment_methods": orders.PAYMENTS,
            "categories": products.categories()}
