"""Tests for the sales analyst, review insights and daily monitoring agents.

The LLM is always faked — these assert the deterministic figures and that the
narration prompt carries those exact figures to the model.
"""
from datetime import date, timedelta
from types import SimpleNamespace
import json

import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.main import app
from backend.route_models import intelligence
from backend.agents.sales_agent import sales_agent
from backend.agents.reviews_agent import agent as reviews_agent
from backend.agents.monitoring_agent import agent as monitor_agent

from .fake_supabase import FakeSupabase


BRAND = "demo-brewery-cafe"
TODAY = date.today()


def _day(offset_days: int) -> str:
    return (TODAY + timedelta(days=offset_days)).isoformat() + "T09:00:00"


def _seed():
    """Supabase-shaped rows spanning yesterday/day-before/last month, four
    brands, with a negative review linked to yesterday's order."""
    products = [
        {"id": "p1", "brand_id": BRAND, "name": "Coffee", "sku": "S1",
         "category": "Drinks", "price": 100.0, "cost_price": 40.0,
         "is_active": True},
        {"id": "p2", "brand_id": BRAND, "name": "Cake", "sku": "S2",
         "category": "Food", "price": 250.0, "cost_price": 150.0,
         "is_active": True},
    ]
    customers = [
        {"id": "c1", "brand_id": BRAND, "name": "Ana", "phone": "911",
         "email": None, "tags": ["vip"], "created_at": _day(-60)},
        {"id": "c2", "brand_id": BRAND, "name": "Bo", "phone": "922",
         "email": None, "tags": [], "created_at": _day(-60)},
    ]
    orders = [
        # Yesterday: paid dine-in by Ana (2 Coffee + 1 Cake).
        {"id": "o1", "brand_id": BRAND, "order_number": "BC-1",
         "customer_id": "c1", "order_type": "dine_in", "status": "completed",
         "subtotal": 450.0, "discount_total": 0.0, "tax_total": 0.0,
         "grand_total": 450.0, "amount_paid": 450.0, "payment_method": "upi",
         "payment_status": "paid", "notes": None, "created_at": _day(-1),
         "service_date": None, "guests": 2, "offer_code_snapshot": None},
        # Day before yesterday: full price, walk-in.
        {"id": "o2", "brand_id": BRAND, "order_number": "BC-2",
         "customer_id": None, "order_type": "takeaway", "status": "completed",
         "subtotal": 100.0, "discount_total": 0.0, "tax_total": 0.0,
         "grand_total": 100.0, "amount_paid": 100.0, "payment_method": "cash",
         "payment_status": "paid", "notes": None, "created_at": _day(-2),
         "service_date": None, "guests": None, "offer_code_snapshot": None},
        # Last month: discounted delivery, only partially paid.
        {"id": "o3", "brand_id": BRAND, "order_number": "BC-3",
         "customer_id": "c2", "order_type": "delivery", "status": "completed",
         "subtotal": 500.0, "discount_total": 100.0, "tax_total": 0.0,
         "grand_total": 400.0, "amount_paid": 100.0, "payment_method": "card",
         "payment_status": "partial", "notes": None, "created_at": _day(-40),
         "service_date": None, "guests": None, "offer_code_snapshot": "WELCOME"},
        # Cancelled today: must never count anywhere.
        {"id": "o4", "brand_id": BRAND, "order_number": "BC-4",
         "customer_id": "c1", "order_type": "online", "status": "cancelled",
         "subtotal": 999.0, "discount_total": 0.0, "tax_total": 0.0,
         "grand_total": 999.0, "amount_paid": 0.0, "payment_method": "upi",
         "payment_status": "pending", "notes": None, "created_at": _day(0),
         "service_date": None, "guests": None, "offer_code_snapshot": None},
    ]
    order_items = [
        # oi1 ships without a snapshot cost -> exercises the catalogue fallback.
        {"id": "oi1", "brand_id": BRAND, "order_id": "o1", "product_id": "p1",
         "product_name_snapshot": "Coffee", "quantity": 2, "unit_price": 100.0,
         "line_total": 200.0},
        {"id": "oi2", "brand_id": BRAND, "order_id": "o1", "product_id": "p2",
         "product_name_snapshot": "Cake", "quantity": 1, "unit_price": 250.0,
         "cost_price": 150.0, "line_total": 250.0},
        {"id": "oi3", "brand_id": BRAND, "order_id": "o2", "product_id": "p1",
         "product_name_snapshot": "Coffee", "quantity": 1, "unit_price": 100.0,
         "cost_price": 40.0, "line_total": 100.0},
        {"id": "oi4", "brand_id": BRAND, "order_id": "o3", "product_id": "p2",
         "product_name_snapshot": "Cake", "quantity": 2, "unit_price": 250.0,
         "cost_price": 150.0, "line_total": 400.0},
    ]
    reviews = [{
        "id": "r1", "brand_id": BRAND, "text": "Cake was stale and delivery late.",
        "rating": 1, "customer_id": "c2", "source": "Google",
        "status": "new", "sentiment": "negative",
        "tags": ["delivery", "quality"], "reviewed_at": _day(-40),
        "order_ids": ["o3"], "complaint_id": "cmp1",
        "ai_reviewer": {"sentiment": "negative",
                        "product_reviews": {"Cake": "was stale",
                                           "delivery": "late by 40 min"}},
    }]
    # crm_reviews has no subject column; the wording lives on the complaint row,
    # reached through complaint_id, which is what the insights report joins to.
    complaints = [{
        "id": "cmp1", "brand_id": BRAND, "review_id": "r1", "customer_id": "c2",
        "subject": "Stale cake served at the wrong table", "severity": "high",
        "status": "open", "raised_at": _day(-40), "resolved_at": None,
    }]
    return {
        "brands": [{"id": BRAND, "name": "Brewery Cafe"}],
        "brand_settings": [{"brand_id": BRAND, "receipt_header": "Brewery Cafe",
                            "currency_code": "INR", "tax_rate_percent": 5.0}],
        "products": products,
        "customers": customers,
        "orders": orders,
        "order_items": order_items,
        "crm_reviews": reviews,
        "crm_complaints": complaints,
    }


@pytest.fixture
def sstore():
    client = FakeSupabase(_seed())
    state = db.connect(client=client)
    assert state["connected"], state["error"]
    yield db
    db.reset()


class FakeLLM:
    def __init__(self, content="Narration.", error=None):
        self.content = content
        self.error = error
        self.prompts = []
        self.options = []

    def invoke(self, messages, **options):
        self.prompts.append(messages)
        self.options.append(options)
        if self.error:
            raise self.error
        return SimpleNamespace(content=self.content)


# ---------------------------------------------------------------------------
# Sales analyst
# ---------------------------------------------------------------------------

def test_sales_brief_totals_and_brand_scope(sstore):
    from backend.agents.sales_agent.sales_intelligence import build_brief
    # 3-day window: yesterday (o1) + day-before (o2); o3 is last month.
    brief = build_brief(days=3, brand_id=BRAND)
    t = brief["totals"]
    assert t["orders"] == 2
    assert t["revenue"] == 550.0
    # oi1 has no snapshot cost -> catalogue fallback 40/unit; cake cost 150.
    assert t["gross_profit"] == 550.0 - (80.0 + 150.0 + 40.0)
    assert t["margin_pct"] == round(t["gross_profit"] / 550.0 * 100, 1)


def test_sales_brief_is_what_tells_the_model_the_money_is_rupees(sstore):
    """Bare numbers in a prompt are the bug: the narration answered an INR store
    in dollars, and re-divided two totals to report the wrong growth."""
    from backend.agents.sales_agent.sales_intelligence import _moved, build_brief
    brief = build_brief(days=120, brand_id=BRAND)
    assert (brief["currency"], brief["currency_symbol"]) == ("INR", "₹")
    assert brief["change_text"]["revenue"] == _moved(brief["change"]["revenue"])
    assert _moved(415.1) == "up 415.1%"
    assert _moved(-12.5) == "down 12.5%"
    assert _moved(0) == "flat"
    assert _moved(None) == "no comparable previous period"


def test_sales_brief_receivables_and_channels(sstore):
    from backend.agents.sales_agent.sales_intelligence import build_brief
    brief = build_brief(days=120, brand_id=BRAND)
    assert brief["receivables"]["orders"] == 1
    assert brief["receivables"]["amount"] == 300.0
    channels = {c["channel"]: c for c in brief["channels"]}
    assert channels["dine_in"]["revenue"] >= channels["takeaway"]["revenue"]
    # Margins must never claim 100% while costs exist.
    assert all(c["margin_pct"] < 100.0 for c in brief["channels"])
    assert brief["recommendations"]  # rule-based actions always present


def test_sales_analyst_narration_gets_the_figures(sstore, monkeypatch):
    fake = FakeLLM("Week looks profitable.")
    monkeypatch.setattr(sales_agent, "llm", fake)
    out = sales_agent.ask_sales_analyst(days=3, brand_id=BRAND)
    assert out["answer"] == "Week looks profitable."
    assert out["bi_json"]["totals"]["revenue"] == 550.0
    assert "550" in str(fake.prompts)
    # Narration never pays for reasoning: the thinking trace fills the completion
    # budget and the answer comes back empty, which the route reports as a 503.
    assert fake.options == [{"thinking_mode": False}]


def test_narration_prompts_are_told_how_to_write_money():
    """Without this line a model defaults to "$", which is what the sales brief
    and the daily brief did: an Indian cafe answering in dollars."""
    from backend.agents.analyst_agent import analyst_agent as analyst_module
    assert "currency_symbol" in sales_agent.SYSTEM_PROMPT
    assert "currency_symbol" in monitor_agent.SYSTEM_PROMPT
    assert "currency_symbol" in analyst_module.ANALYST_SYSTEM_PROMPT


def test_sales_analyst_without_llm(sstore, monkeypatch):
    monkeypatch.setattr(sales_agent, "llm", FakeLLM(error=RuntimeError("down")))
    out = sales_agent.ask_sales_analyst(days=3, brand_id=BRAND, run_llm=False)
    assert out["answer"] is None
    assert out["bi_json"]["totals"]["orders"] == 2


# ---------------------------------------------------------------------------
# Review insights — the reviews agent reading many reviews
# ---------------------------------------------------------------------------

def test_insights_link_reviews_to_orders(sstore):
    from backend.agents.reviews_agent.insights import build_review_insights
    payload = build_review_insights(brand_id=BRAND, days=120)
    s = payload["summary"]
    assert s["negative_reviews"] == 1
    assert s["attributed_to_orders"] == 1
    assert s["revenue_at_risk"] == 400.0  # o3 grand_total
    row = payload["attributed_reviews"][0]
    assert row["order_nos"] == ["BC-3"]
    assert "Cake" in row["items"]
    assert row["complaint_id"] == "cmp1"
    # The subject arrives through the complaint link, not from the review row.
    assert row["complaint_subject"] == "Stale cake served at the wrong table"
    assert payload["complaint_subjects"] == [
        {"subject": "Stale cake served at the wrong table", "reviews": 1}]
    tags = {t["tag"] for t in payload["most_complained"]}
    assert {"delivery", "quality"} <= tags


def test_insights_read_reasons_from_the_stored_verdict(sstore):
    """ai_reviewer.product_reviews holds the customer's own words per product, so
    the report quotes them rather than inventing a reason."""
    from backend.agents.reviews_agent.insights import build_review_insights
    payload = build_review_insights(brand_id=BRAND, days=120)
    cake = next(r for r in payload["reasons"] if r["product"] == "Cake")
    assert cake["product_id"] == "p2"          # the model's wording became an id
    assert cake["sku"] == "S2"
    assert cake["reasons"] == ["was stale"]
    assert cake["reviews"] == 1
    # "delivery" is not a product, so it gets no id rather than an invented one.
    loose = next(r for r in payload["reasons"] if r["product"] == "delivery")
    assert loose["product_id"] == ""
    assert payload["summary"]["reviews_with_ai_reasons"] == 1
    assert payload["summary"]["reviews_with_verdicts"] == 1


def test_insights_separate_a_stored_verdict_from_product_wording(sstore):
    """A delivery-only complaint is analysed and stored with no product named. The
    report must not read that as "this review was never analysed" — the live queue
    said "0 of 4 carry a stored verdict" while a verdict was sitting on the row."""
    from backend.agents.reviews_agent.insights import build_review_insights
    sstore.update_raw("crm_reviews", "r1", {
        "ai_reviewer": {"sentiment": "negative", "product_reviews": {},
                        "product_ids": []}})
    payload = build_review_insights(brand_id=BRAND, days=120)

    assert payload["analysis"]["done"] == 1          # the queue sees the verdict
    assert payload["summary"]["reviews_with_verdicts"] == 1
    assert payload["summary"]["reviews_with_ai_reasons"] == 0
    assert payload["reasons"] == []
    note = [n for n in payload["data_quality_notes"] if n.startswith("Reasons come from")]
    assert len(note) == 1
    assert "1 of 1 negative reviews carry a stored verdict" in note[0]
    assert "0 of those name a product" in note[0]
    # Nothing is unanalysed, so the note must not still tell the reader the report
    # is leaning on root causes until a backfill runs.
    assert "leans on root_causes" not in note[0]

    sstore.update_raw("crm_reviews", "r1", {"ai_reviewer": None,
                                            "status_analysis": "pending"})
    note = [n for n in build_review_insights(brand_id=BRAND, days=120)
            ["data_quality_notes"] if n.startswith("Reasons come from")]
    assert "0 of 1 negative reviews carry a stored verdict" in note[0]
    assert "leans on root_causes evidence for the rows still unanalysed" in note[0]
    assert "delivery-only" not in note[0]


def test_insights_reports_the_brand_currency(sstore):
    """Revenue at risk is rupees, and the narration has to be told so — the raw
    number alone is what makes a model print a dollar sign."""
    from backend.agents.reviews_agent.insights import build_review_insights
    assert build_review_insights(brand_id=BRAND, days=120)["currency"] == "INR"


def test_insights_classify_root_causes_from_tags_and_words(sstore):
    """Root causes come from the data that already exists — curated tags plus the
    customer's own wording — so the report works before any review is analysed."""
    from backend.agents.reviews_agent.insights import build_review_insights
    payload = build_review_insights(brand_id=BRAND, days=120)
    causes = {c["cause"]: c for c in payload["root_causes"]}
    assert set(causes) == {"delivery handling", "food quality"}
    quality = causes["food quality"]
    assert quality["reviews"] == 1
    assert quality["revenue"] == 400.0
    assert quality["tags"] == ["quality"]
    assert "Cake" in quality["products"]
    # The evidence is a verbatim slice of the review, never a paraphrase.
    assert quality["evidence"][0]["quote"] == "Cake was stale and delivery late."
    assert quality["evidence"][0]["review_id"] == "r1"
    assert payload["summary"]["reviews_with_causes"] == 1


def test_insights_name_products_without_an_order_link(sstore):
    """ordered_items is the snapshot on the review row, so a review that lost its
    order reference still says what it was about — it just claims no revenue."""
    from backend.agents.reviews_agent.insights import build_review_insights
    sstore.update_raw("crm_reviews", "r1", {
        "order_ids": [],
        "ordered_items": [{"product_name": "Cold Coffee", "quantity": 1},
                          {"product_name": "Cake", "quantity": 2}],
    })
    payload = build_review_insights(brand_id=BRAND, days=120)
    assert payload["summary"]["unattributed"] == 1
    assert payload["summary"]["revenue_at_risk"] == 0.0
    implicated = {p["product"]: p for p in payload["products_implicated"]}
    # "Cold Coffee" is not on the menu; the catalogue row it belongs to is Coffee.
    assert set(implicated) == {"Coffee", "Cake"}
    assert implicated["Coffee"]["product_id"] == "p1"
    assert implicated["Coffee"]["mentioned_as"] == ["Cold Coffee"]
    # Both snapshot names resolved; the only unclaimed wording is the verdict key
    # "delivery", which is a service and gets no product rather than a wrong one.
    assert [u["mentioned_as"] for u in payload["unmatched_products"]] == ["delivery"]
    quality = next(c for c in payload["root_causes"] if c["cause"] == "food quality")
    assert quality["revenue"] == 0.0
    assert quality["products"] == ["Cake", "Coffee"]


def test_insights_keep_unmatched_wording_out_of_products(sstore):
    """A product nobody sells must not be attributed to a row that exists."""
    from backend.agents.reviews_agent.insights import build_review_insights
    sstore.update_raw("crm_reviews", "r1", {
        "ordered_items": [{"product_name": "Dragon Fruit Cooler", "quantity": 1}],
    })
    payload = build_review_insights(brand_id=BRAND, days=120)
    # Cake still arrives through the linked order line, with its real id.
    assert [(p["product"], p["product_id"]) for p in payload["products_implicated"]] \
        == [("Cake", "p2")]
    assert [u["mentioned_as"] for u in payload["unmatched_products"]] == [
        "dragon fruit cooler", "delivery"]
    assert payload["summary"]["unmatched_product_mentions"] == 2
    # Neither phrase resembles a product we sell, so neither gets a candidate —
    # suggestions only exist where the words actually point somewhere.
    assert all(u["suggestions"] == [] for u in payload["unmatched_products"])
    assert payload["summary"]["unmatched_needing_review"] == 2
    assert any("matched no product" in note for note in payload["data_quality_notes"])


def test_insights_resolve_products_per_review_brand(sstore):
    """The brand on the review row decides which catalogue the words mean, so a
    product name another brand sells is never attributed to a row it isn't."""
    from backend.agents.reviews_agent.insights import build_review_insights
    sstore.update_raw("crm_reviews", "r1", {
        "ordered_items": [{"product_name": "Coffee", "quantity": 1}],
    })
    # Coffee moves out of the cafe's catalogue and into Drip's.
    sstore.update_raw("products", "p1", {"brand_id": "demo-drip"})

    cafe = build_review_insights(brand_id=BRAND, days=120)
    assert "p1" not in [p["product_id"] for p in cafe["products_implicated"]]
    assert "coffee" in [u["mentioned_as"] for u in cafe["unmatched_products"]]

    # Same words, same row, reported under the brand that does sell it.
    sstore.update_raw("crm_reviews", "r1", {"brand_id": "demo-drip", "order_ids": []})
    drip = build_review_insights(brand_id="demo-drip", days=120)
    assert [(p["product"], p["product_id"], p["sku"])
            for p in drip["products_implicated"]] == [("Coffee", "p1", "S1")]
    # Cake is the cafe's row, not Drip's, so the same wording is unclaimed here —
    # scoping works in both directions rather than across the whole catalogue.
    assert [u["mentioned_as"] for u in drip["unmatched_products"]] == [
        "cake", "delivery"]


def test_suggestions_rank_catalogue_rows_without_claiming_a_link():
    """A near-miss name gets the rows a person would recognise, ranked — and stops
    short of becoming a product_id the agent cannot prove."""
    from backend.agents.reviews_agent.insights import _suggest
    index = {
        "oversized box tee": {"product_id": "dr-p1", "name": "Oversized Box Tee",
                              "sku": "DR-TEE-01"},
        "boxy hoodie": {"product_id": "dr-p4", "name": "Boxy Hoodie",
                        "sku": "DR-HOD-01"},
        "ribbed beanie": {"product_id": "dr-p12", "name": "Ribbed Beanie",
                          "sku": "DR-ACC-01"},
    }

    hits = _suggest("boxy tee", index)

    # "tee" is a whole shared word, "boxy" only stems to "box" -> the tee wins.
    assert [h["product_id"] for h in hits] == ["dr-p1", "dr-p4"]
    assert hits[0]["sku"] == "DR-TEE-01"
    assert hits[0]["matched_on"] == ["box", "tee"]
    # Words with nothing in common are not our product, and no near-miss pretends
    # otherwise. A service noun is not a product mention either.
    assert _suggest("peri peri fries", index) == []
    assert _suggest("delivery", index) == []


def test_insights_suggest_candidates_for_near_miss_wording(sstore):
    """The report must say "we sell a Box Tee, did you mean that?" instead of
    silently dropping the review's product or inventing the link itself."""
    from backend.agents.reviews_agent.insights import build_review_insights
    sstore.update_raw("products", "p1", {"name": "Oversized Box Tee"})
    sstore.update_raw("crm_reviews", "r1", {
        "ordered_items": [{"product_name": "Boxee Tee", "quantity": 1}],
    })

    payload = build_review_insights(brand_id=BRAND, days=120)

    coffee = next(u for u in payload["unmatched_products"]
                  if u["mentioned_as"] == "boxee tee")
    assert coffee["suggestions"] == [{"product_id": "p1",
                                     "product": "Oversized Box Tee",
                                     "sku": "S1", "matched_on": ["box", "tee"]}]
    # A suggestion is not an attribution: the row is still unclaimed.
    assert "p1" not in [p["product_id"] for p in payload["products_implicated"]]
    # "delivery" is a service word, so it still needs a human decision.
    assert payload["summary"]["unmatched_needing_review"] == 1


def test_insights_classify_retail_wording():
    """The demo data is not only a cafe — furniture and apparel reviews are tagged
    damage, sizing, after-sales — so that wording has to land on real causes."""
    from backend.agents.reviews_agent.insights import _classify
    hits = _classify(["delay", "damage", "after-sales"],
                     "Third week waiting on a replacement panel for a top that "
                     "arrived chipped. The desk itself is fine.", "")
    causes = {h["cause"]: h for h in hits}
    assert {"damage on arrival", "delays and timelines",
            "refunds and after-sales"} <= set(causes)
    # Each cause cites the sentence that earned it, not one shared quote.
    assert causes["damage on arrival"]["quote"].endswith("arrived chipped.")
    assert causes["delays and timelines"]["tag"] == "delay"
    # A compliment about the showroom is not a staff complaint.
    polite = _classify(["timelines", "quoting"],
                       "Showroom is helpful but the quoted timeline moved twice", "")
    assert {h["cause"] for h in polite} == {"quoting and lead times",
                                           "delays and timelines"}


def test_insights_keep_credit_notes_out_of_revenue(sstore):
    """A refunded order arrives with a negative grand_total. Linking it to a
    review must not subtract from the money the complaint puts at risk."""
    sstore.update_raw("orders", "o3", {"grand_total": -400.0})
    from backend.agents.reviews_agent.insights import build_review_insights
    payload = build_review_insights(brand_id=BRAND, days=120)
    assert payload["summary"]["attributed_to_orders"] == 1
    assert payload["summary"]["revenue_at_risk"] == 0.0
    assert any("credit note" in n for n in payload["data_quality_notes"])


def test_insights_without_complaint_rows_still_report(sstore):
    """A review whose complaint was never raised loses its subject, not the report."""
    from backend.agents.reviews_agent.insights import build_review_insights
    sstore.delete_raw("crm_complaints", id="cmp1")
    payload = build_review_insights(brand_id=BRAND, days=120)
    assert payload["summary"]["attributed_to_orders"] == 1
    assert payload["complaint_subjects"] == []
    assert payload["attributed_reviews"][0]["complaint_subject"] == ""


def test_insights_ignore_a_missing_order_link(sstore):
    # A review whose order reference no longer exists stays unattributed.
    sstore.update_raw("crm_reviews", "r1", {"order_ids": ["gone"]})
    from backend.agents.reviews_agent.insights import build_review_insights
    payload = build_review_insights(brand_id=BRAND, days=120)
    assert payload["summary"]["attributed_to_orders"] == 0
    assert payload["summary"]["unattributed"] == 1
    assert payload["summary"]["revenue_at_risk"] == 0.0


def test_insights_narration(sstore, monkeypatch):
    fake = FakeLLM("Delivery handling is the pattern.")
    monkeypatch.setattr(reviews_agent, "llm", fake)
    out = reviews_agent.review_insights(brand_id=BRAND, days=120)
    assert out["answer"].startswith("Delivery")
    assert "400" in str(fake.prompts)
    # The live failure this locks: the model thought for 30k characters, ran out of
    # completion tokens, and returned an empty message — a 503 with no report.
    assert fake.options == [{"thinking_mode": False}]


def test_insights_facts_only_skips_the_model(sstore, monkeypatch):
    fake = FakeLLM(error=RuntimeError("never called"))
    monkeypatch.setattr(reviews_agent, "llm", fake)
    out = reviews_agent.review_insights(brand_id=BRAND, days=120, run_llm=False)
    assert out["answer"] is None and out["model"] is None
    assert out["bi_json"]["summary"]["revenue_at_risk"] == 400.0


# ---------------------------------------------------------------------------
# Daily monitoring
# ---------------------------------------------------------------------------

def test_daily_facts_yesterday(sstore):
    from backend.agents.monitoring_agent.daily_monitor import build_daily_facts
    facts = build_daily_facts(day=_day(-1)[:10], brand_id=BRAND)
    y = facts["sales"]["yesterday"]
    assert y["orders"] == 1 and y["revenue"] == 450.0
    assert facts["sales"]["day_before"]["revenue"] == 100.0
    assert facts["sales"]["change_pct"]["revenue"] == 350.0
    assert facts["currency_symbol"] == "₹"
    assert facts["sales"]["change_text"]["revenue"] == "up 350.0%"
    sold = {r["product"]: r["units"] for r in facts["products"]["most_sold"]}
    assert sold == {"Coffee": 2, "Cake": 1}
    cust = facts["customers"]
    assert cust["top_spenders"][0]["customer"] == "Ana"
    assert cust["favourites"][0]["favourite"] == "Coffee"
    assert cust["walkins"] == 0


def test_daily_facts_pipeline_and_complaints(sstore):
    from backend.agents.monitoring_agent.daily_monitor import build_daily_facts
    facts = build_daily_facts(day=_day(-1)[:10], brand_id=BRAND)
    p = facts["pipeline"]
    assert p["unpaid_orders"] == 1 and p["unpaid_amount"] == 300.0
    # Nothing was raised or reviewed on the brief day itself; the seeds sit on -40.
    assert facts["complaints"]["negative_reviews"] == 0
    assert facts["complaints"]["complaints"] == []
    assert facts["complaints"]["open_complaints"] == 1


def test_daily_summary_narration(sstore, monkeypatch):
    fake = FakeLLM("Yesterday: one order, strong start.")
    monkeypatch.setattr(monitor_agent, "llm", fake)
    out = monitor_agent.daily_summary(day=_day(-1)[:10], brand_id=BRAND)
    assert out["summary"].startswith("Yesterday")
    assert out["daily_facts"]["sales"]["yesterday"]["revenue"] == 450.0
    assert "450" in str(fake.prompts)
    assert fake.options == [{"thinking_mode": False}]


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------

@pytest.fixture
def client(sstore):
    with TestClient(app) as c:
        yield c


def test_route_sales_facts_no_llm(client, monkeypatch):
    monkeypatch.setattr(sales_agent, "llm", FakeLLM(error=RuntimeError("never called")))
    res = client.get("/api/intelligence/sales-facts", params={"days": 3, "brand": BRAND})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["totals"]["revenue"] == 550.0
    assert isinstance(body["timings"]["total_ms"], int)


def test_route_sales_brief(client, monkeypatch):
    monkeypatch.setattr(sales_agent, "llm", FakeLLM("Brief ready."))
    res = client.post("/api/intelligence/sales-brief", json={"days": 3})
    assert res.status_code == 200, res.text
    assert res.json()["answer"] == "Brief ready."


def test_route_daily_summary_facts_only(client, monkeypatch):
    monkeypatch.setattr(monitor_agent, "llm", FakeLLM(error=RuntimeError("never called")))
    res = client.get("/api/intelligence/daily-summary",
                     params={"day": _day(-1)[:10], "narrate": "false", "brand": BRAND})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["summary"] is None
    assert body["daily_facts"]["sales"]["yesterday"]["orders"] == 1


def test_route_daily_summary_bad_day_422(client):
    res = client.get("/api/intelligence/daily-summary", params={"day": "yesterday"})
    assert res.status_code == 422


def test_route_llm_down_503(client, monkeypatch):
    monkeypatch.setattr(monitor_agent, "llm", FakeLLM(error=RuntimeError("connection refused")))
    res = client.get("/api/intelligence/daily-summary",
                     params={"day": _day(-1)[:10], "brand": BRAND})
    assert res.status_code == 503
    assert "AI unavailable" in res.json()["detail"]


def test_route_review_insights(client, monkeypatch):
    monkeypatch.setattr(reviews_agent, "llm", FakeLLM("Late deliveries hurt."))
    res = client.post("/api/reviews/insights", params={"brand": BRAND},
                      json={"days": 120, "narrate": True})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["bi_json"]["summary"]["revenue_at_risk"] == 400.0
    assert body["answer"] == "Late deliveries hurt."


def test_route_review_insights_facts_only(client, monkeypatch):
    monkeypatch.setattr(reviews_agent, "llm", FakeLLM(error=RuntimeError("never called")))
    res = client.post("/api/reviews/insights", json={"days": 120, "narrate": False})
    assert res.status_code == 200, res.text
    assert res.json()["answer"] is None


def test_insights_digest_stays_small_enough_to_answer(sstore):
    """The narration gets a digest, not the payload: this reasoning model spends its
    whole completion budget re-reading bulky JSON and answers with nothing, and an
    empty answer surfaces as a 503 rather than a warning.

    Measured on the live project: a 6.6k-character digest answered in 74s, a 6.8k
    one came back empty. The ceiling below is the same data padded to every cap the
    report can reach, so the guard does not depend on how little is seeded today.
    """
    from backend.agents.reviews_agent.agent import DIGEST_BUDGET, _slim_insights
    from backend.agents.reviews_agent.insights import build_review_insights
    payload = build_review_insights(brand_id=BRAND, days=120)
    digest = _slim_insights(payload)
    size = len(json.dumps(digest, ensure_ascii=False))

    assert size < len(json.dumps(payload, ensure_ascii=False))
    assert size < DIGEST_BUDGET, f"narration digest grew to {size} chars"
    assert "attributed_reviews" not in digest and "data_quality_notes" not in digest
    assert "analysis" not in digest          # counts reach the model as a sentence
    # Candidates still reach the model, trimmed to the fields a sentence needs.
    for row in digest["unmatched_products"]:
        assert all({"product_id", "product", "sku"} == set(hit)
                   for hit in row["suggestions"])

    padded = json.loads(json.dumps(payload))
    padded["root_causes"] = [
        {"cause": f"cause {i}", "reviews": 40, "revenue": 99999.99,
         "products": [f"product {j}" for j in range(6)],
         "evidence": [{"review_id": "r" * 40, "order_no": "BC-1000",
                       "quote": "customer words " * 40} for _ in range(6)]}
        for i in range(12)
    ]
    padded["products_implicated"] = [
        {"product_id": "p" * 40, "product": "long product name " * 4,
         "sku": "BV-SKU-0000", "reviews": 40, "revenue": 99999.99,
         "causes": [f"cause {j}" for j in range(6)],
         "mentioned_as": ["loose customer wording " * 4] * 4}
        for i in range(12)
    ]
    padded["unmatched_products"] = [
        {"mentioned_as": "loose wording " * 6, "reviews": 9,
         "suggestions": [{"product_id": "p" * 40, "product": "long name " * 6,
                          "sku": "BV-SKU-0000", "matched_on": ["word " * 20] * 5}
                         for _ in range(6)]}
        for _ in range(12)
    ]
    padded["attributed_reviews"] = [
        {"review_id": "r" * 40, "order_nos": ["BC-100" + str(j) for j in range(10)],
         "items": ["menu item " * 10] * 20, "product_ids": ["p" * 40] * 20,
         "reasons": {f"product {j}": "the customer's own words " * 30
                     for j in range(6)},
         "causes": [f"cause {j}" for j in range(10)],
         "complaint_subject": "stale food served late " * 10,
         "text": "the whole review text " * 40}
        for _ in range(20)
    ]
    padded["data_quality_notes"] = ["Reasons come from " + "n" * 900,
                                    "5 mention(s) matched no product: " + "m" * 900,
                                    "Analysis queue: " + "a" * 900,
                                    "an unrelated note the digest never carries " * 20]
    worst = _slim_insights(padded)

    # Nothing in the digest is unbounded: lists have caps, strings have widths, and
    # whatever is left over the budget is shed by _fit rather than sent anyway.
    assert len(json.dumps(worst, ensure_ascii=False)) <= DIGEST_BUDGET
    assert len(worst["root_causes"]) <= 4 and len(worst["examples"]) <= 3
    assert all(len(row["cause"]) <= 60 for row in worst["root_causes"])
    assert all(len(note) <= 220 for note in worst["caveats"])
    assert all("mentioned_as" not in row for row in worst["products_implicated"])
    assert worst["summary"]["negative_reviews"]          # the counts always survive


def test_digest_budget_sheds_the_least_useful_sections_first():
    """The order of last resort: quotes and candidates go before the causes and the
    numbers, because a report without root causes is not a report."""
    from backend.agents.reviews_agent.agent import _fit
    digest = {
        "summary": {"negative_reviews": 9, "revenue_at_risk": 6229.65},
        "root_causes": [{"cause": "c", "evidence": [{"quote": "q" * 60}]}] * 4,
        "products_implicated": [{"product": "p" * 60}] * 5,
        "reasons": [{"reasons": ["r" * 60]}] * 4,
        "unmatched_products": [{"mentioned_as": "u" * 60}] * 3,
        "complaint_subjects": [{"subject": "s" * 60}] * 5,
        "examples": [{"text": "e" * 120}] * 3,
    }
    # Shedding is by priority, so asking for a little less than one example row
    # costs an example and not a root cause.
    size = len(json.dumps(digest, ensure_ascii=False))
    fitted = _fit(json.loads(json.dumps(digest)), budget=size - 100)

    assert len(json.dumps(fitted, ensure_ascii=False)) <= size - 100
    assert len(fitted["examples"]) < len(digest["examples"])
    assert fitted["root_causes"] == digest["root_causes"]
    assert fitted["summary"] == digest["summary"]

    # Two causes and two products are the floor: a report without a headline is
    # useless, so _fit stops there instead of returning an empty digest.
    floor = _fit(json.loads(json.dumps(digest)), budget=1)
    assert len(floor["root_causes"]) == 2 and len(floor["products_implicated"]) == 2
    assert floor["summary"] == digest["summary"]


def test_insights_report_the_analysis_queue(sstore):
    """The queue state lives on the review row, so the report can name what is left.

    With migration 003 applied this is one column read; without it the same answer
    comes from whether a verdict is stored, which is why the seeded row (ai_reviewer,
    no status column) already counts as done.
    """
    from backend.agents.reviews_agent.agent import _slim_insights
    from backend.agents.reviews_agent.insights import build_review_insights

    assert build_review_insights(brand_id=BRAND, days=120)["analysis"] == {
        "total": 1, "pending": 0, "done": 1, "failed": 0, "open_in_window": 0}

    sstore.update_raw("crm_reviews", "r1", {
        "status_analysis": "failed",
        "analysis_error": "column crm_reviews.ai_reviewer does not exist",
    })
    payload = build_review_insights(brand_id=BRAND, days=120)

    # The column wins over the stored verdict: the team said the write was rejected.
    assert payload["analysis"] == {"total": 1, "pending": 0, "done": 0, "failed": 1,
                                   "open_in_window": 1}
    note = [n for n in payload["data_quality_notes"] if n.startswith("Analysis queue")]
    assert len(note) == 1 and "1 failed" in note[0]
    digest = _slim_insights(payload)
    # The model is told the counts in a sentence; it is not handed the block to redo.
    assert "analysis" not in digest
    assert any(str(c).startswith("Analysis queue") for c in digest["caveats"])

    sstore.update_raw("crm_reviews", "r1", {"status_analysis": "pending"})
    assert build_review_insights(brand_id=BRAND, days=120)["analysis"]["pending"] == 1


def test_route_review_insights_returns_product_candidates(client, sstore):
    """API contract: unmatched wording arrives with the catalogue rows a person can
    confirm, so a client can offer "link this review to DR-TEE-01?"."""
    sstore.update_raw("products", "p1", {"name": "Oversized Box Tee"})
    sstore.update_raw("crm_reviews", "r1", {
        "ordered_items": [{"product_name": "Boxee Tee", "quantity": 1}],
    })

    res = client.post("/api/reviews/insights", params={"brand": BRAND},
                      json={"days": 120, "narrate": False})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["bi_json"]["schema_version"] == "2.5"
    assert {"product_id", "product", "sku", "reviews", "revenue", "causes",
            "mentioned_as"} <= set(body["bi_json"]["products_implicated"][0])
    miss = next(u for u in body["bi_json"]["unmatched_products"]
                if u["mentioned_as"] == "boxee tee")
    assert miss["suggestions"][0]["sku"] == "S1"
    assert body["bi_json"]["summary"]["unmatched_needing_review"] == 1
    # The queue rides along, so a client can show "2 reviews awaiting analysis".
    assert body["bi_json"]["analysis"]["done"] == 1


def test_route_review_insights_bad_date_422(client):
    res = client.post("/api/reviews/insights",
                      json={"date_from": "last tuesday"})
    assert res.status_code == 422
    # Pydantic rejects it during request validation, so the message arrives in
    # FastAPI's error list rather than as a plain detail string.
    assert "invalid ISO date" in str(res.json())
