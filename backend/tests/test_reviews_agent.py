"""Review agent: the ai_reviewer payload it stores, and the two routes that feed
it. The LLM is always swapped out, so no test sends a prompt anywhere."""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.main import app
from backend.agents.reviews_agent import agent
from backend.agents.reviews_agent.agent import analysis_status_of

def _verdict_of(row: dict) -> dict:
    """Stored verdict minus product_ids, which is the one field the agent adds
    itself (resolved against the products table) rather than the model's answer."""
    return {key: value for key, value in row["ai_reviewer"].items()
            if key != "product_ids"}


VERDICT = {
    "sentiment": "negative",
    "product_reviews": {
        "sandwich": "Not too good",
        "cold coffee": "bit more chocolate can be dark",
        "pizza": "Great pizza",
    },
}


class FakeLLM:
    def __init__(self, content, error=None):
        self.content = content
        self.error = error
        self.calls = []
        self.kwargs = []

    def invoke(self, messages, **options):
        self.calls.append(messages)
        self.kwargs.append(options)
        if self.error:
            raise self.error
        return SimpleNamespace(content=self.content)


@pytest.fixture
def client(store):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def as_cafe():
    """Act as the store the review seeds belong to.

    A review's own brand is what decides which catalogue row the customer's
    wording means, so a test that matches wording has to be inside that brand:
    the deployment default is a different store now.
    """
    db.set_brand("demo-brewery-cafe")


def _model(monkeypatch, verdict=None):
    llm = FakeLLM(json.dumps(verdict or VERDICT))
    monkeypatch.setattr(agent, "llm", llm)
    return llm


def test_analyze_saves_the_verdict_beside_the_review(monkeypatch, store):
    llm = _model(monkeypatch)

    result = agent.analyze_review(
        "Sandwich not too good, cold coffee needs more chocolate, pizza great.",
        review_id="review1")

    assert result["sentiment"] == VERDICT["sentiment"]
    assert result["product_reviews"] == VERDICT["product_reviews"]
    assert result["written_back"] is True
    assert result["write_error"] is None
    stored = db.read_raw("crm_reviews")[0]
    assert _verdict_of(stored) == VERDICT
    assert "complain" not in stored["ai_reviewer"]
    assert len(llm.calls) == 1
    # Nemotron thinks inside its completion budget: 30k characters of reasoning left
    # no room for the answer, and an empty message is a 503 the team cannot use.
    assert llm.kwargs == [{"thinking_mode": False}]


def test_bare_model_output_is_normalized(monkeypatch, store):
    _model(monkeypatch, verdict={
        "Latte": "a bit cold, more chocolate please",
        "overall": "negative",
        "complaint": "Latte arrived cold.",
    })

    result = agent.analyze_review("The latte was cold.", write_back=False)

    assert result["sentiment"] == "negative"
    assert result["product_reviews"] == {"Latte": "a bit cold, more chocolate please"}


def test_blank_review_is_rejected_before_the_model(monkeypatch, store):
    llm = _model(monkeypatch)

    with pytest.raises(ValueError, match="non-empty"):
        agent.analyze_review("   ")
    assert llm.calls == []


def test_unparseable_model_output_is_rejected(monkeypatch, store):
    monkeypatch.setattr(agent, "llm", FakeLLM("not json"))

    with pytest.raises(ValueError, match="No JSON object"):
        agent.analyze_review("A review", write_back=False)


def test_missing_review_id_is_not_reported_as_written(monkeypatch, store):
    _model(monkeypatch)

    result = agent.analyze_review("It was okay.")

    assert result["written_back"] is False


def test_unmigrated_schema_keeps_the_verdict_and_reports_the_write(monkeypatch, store):
    _model(monkeypatch)

    def refuse(*_a, **_k):
        raise db.StoreError('column "ai_reviewer" does not exist')

    monkeypatch.setattr(db, "update_raw", refuse)
    result = agent.analyze_review("Pizza was great.", review_id="review1")

    assert result["sentiment"] == "negative"
    assert result["written_back"] is False
    assert "ai_reviewer" in result["write_error"]


def test_create_stores_review_and_verdict_in_one_row(client, monkeypatch):
    # Acts as the cafe: the seeded review rows, the "bc-" id initials and the
    # brand stamp below all belong to that store, not to the deployment default.
    monkeypatch.setattr(db, "DEFAULT_BRAND_ID", "demo-brewery-cafe")
    _model(monkeypatch)

    res = client.post("/api/reviews", json={
        "text": "Sandwich not too good, pizza great.", "person": "Riya",
        "rating": 3, "source": "Zomato"})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["review_id"].startswith("bc-rev-")
    assert body["person"] == "Riya"
    assert body["ai_reviewer"]["sentiment"] == VERDICT["sentiment"]
    assert body["ai_reviewer"]["product_reviews"] == VERDICT["product_reviews"]
    assert isinstance(body["ai_reviewer"]["product_ids"], list)
    assert body["written_back"] is True
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == body["review_id"])
    assert row["source"] == "Zomato" and row["rating"] == 3
    assert row["brand_id"] == "demo-brewery-cafe"
    assert row["reviewed_at"].endswith("+00:00")
    assert _verdict_of(row) == VERDICT


def test_create_matches_an_existing_customer_by_phone(client, monkeypatch):
    _model(monkeypatch)
    before = len(db.read_raw("customers"))

    res = client.post("/api/reviews", json={"text": "Coffee was lovely.",
                                            "person": "9000000002"})

    assert res.status_code == 200, res.text
    assert res.json()["customer_id"] == "c2"
    assert res.json()["person"] == "Beta"
    assert len(db.read_raw("customers")) == before


def test_create_rejects_an_unknown_customer_id_without_writing(client, monkeypatch):
    _model(monkeypatch)
    before = len(db.read_raw("crm_reviews"))

    res = client.post("/api/reviews", json={"text": "Late again.", "customer_id": 999})

    assert res.status_code == 422
    assert len(db.read_raw("crm_reviews")) == before


def test_backfill_skips_reviews_that_already_have_a_verdict(client, monkeypatch):
    _model(monkeypatch)

    first = client.post("/api/reviews/backfill", params={"limit": 5}).json()
    second = client.post("/api/reviews/backfill", params={"limit": 5}).json()

    assert first["pending"] == 1 and first["analysed"] == 1
    assert second["pending"] == 0 and second["analysed"] == 0
    assert _verdict_of(db.read_raw("crm_reviews")[0]) == VERDICT


def test_backfill_continues_past_a_failing_review(client, monkeypatch):
    for i, text in enumerate(("Cold soup.", "Great bread.", "Rude staff.")):
        db.insert("crm_reviews", id=f"ob-{i}", text=text, status="new")

    class MixedLLM:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages, **_options):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("provider down")
            return SimpleNamespace(content=json.dumps(VERDICT))

    monkeypatch.setattr(agent, "llm", MixedLLM())

    body = client.post("/api/reviews/backfill", params={"limit": 3}).json()

    assert body["pending"] == 4          # three here plus the seeded review1
    assert body["analysed"] == 2
    assert len(body["failed"]) == 1
    assert "provider down" in body["failed"][0]["error"]
    assert body["remaining"] == 2


# ---------------------------------------------------------------------------
# Order link + sentiment mirror: what the insights report joins on
# ---------------------------------------------------------------------------

def _app_order_id(source_id: str) -> int:
    """The integer id the app lists a Supabase order under."""
    return next(o["id"] for o in db.read("orders")
                if db.source_id("orders", o["id"]) == source_id)


def test_create_links_the_review_to_its_order(client, monkeypatch):
    _model(monkeypatch)

    res = client.post("/api/reviews", json={
        "text": "Sandwich arrived cold.", "person": "Riya", "order_id": _app_order_id("o1")})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["order_id"] == "o1"
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == body["review_id"])
    assert row["order_ids"] == ["o1"]


def test_create_accepts_the_receipt_number_instead_of_an_id(client, monkeypatch):
    """order_no is the reference an outside system actually has, and it is the
    one that cannot drift when a reconnect renumbers the surrogate ids."""
    _model(monkeypatch)

    res = client.post("/api/reviews", json={
        "text": "Sandwich arrived cold.", "person": "Riya", "order_no": "bc-1060"})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["order_id"] == "o1" and body["order_no"] == "BC-1060"
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == body["review_id"])
    assert row["order_ids"] == ["o1"]


def test_create_records_catalogue_product_ids_in_the_snapshot(client, monkeypatch):
    """The line snapshot stored with the review carries the real product ids, so a
    review is attributable to a product without anyone matching on spelling."""
    _model(monkeypatch)

    res = client.post("/api/reviews", json={
        "text": "Sandwich arrived cold.", "person": "Riya", "order_no": "BC-1060"})

    body = res.json()
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == body["review_id"])
    assert [line["product_id"] for line in row["ordered_items"]] == ["p1"]
    assert row["ordered_items"][0]["product_name"] == "Product 1"
    assert all(line["product_name"] and line["quantity"]
               for line in row["ordered_items"])
    # The verdict wording ("sandwich", "pizza") names no seeded product, so nothing
    # is guessed at an id for it.
    assert row["ai_reviewer"]["product_ids"] == []


def test_verdict_product_wording_resolves_to_catalogue_ids(store, as_cafe, monkeypatch):
    """Customer wording is matched against the products table by the agent, never
    by the model, which does not know what an id is."""
    _model(monkeypatch)
    added = db.insert("products", name="Bombay Grilled Sandwich", sku="BC-S1",
                      price=260.0, category="Food")
    expected = str(db.source_id("products", added["id"]))

    out = agent.analyze_review("The sandwich was not too good", review_id="review1")

    assert out["product_ids"] == [expected]


def test_product_ids_come_from_the_reviews_own_brand(store, monkeypatch):
    """Two brands can sell the same words, so the brand on the review row is what
    decides which product the customer's wording means — never the whole catalogue.
    """
    ids = {}
    for brand in ("demo-brewery-cafe", "demo-drip"):
        row = db.insert("products", name="Cold Coffee", brand_id=brand,
                        sku=f"CC-{brand[-2:]}", price=150.0, category="Drinks")
        ids[brand] = str(db.source_id("products", row["id"]))
    assert ids["demo-brewery-cafe"] != ids["demo-drip"]
    _model(monkeypatch, {"sentiment": "negative",
                         "product_reviews": {"cold coffee": "too watery"}})

    # The seeded review belongs to the Brewery Cafe.
    brewery = agent.analyze_review("Cold coffee was watery.", review_id="review1",
                                   write_back=False)
    assert brewery["product_ids"] == [ids["demo-brewery-cafe"]]

    # Same words, same model answer, different brand -> a different product row.
    db.update_raw("crm_reviews", "review1", {"brand_id": "demo-drip"})
    drip = agent.analyze_review("Cold coffee was watery.", review_id="review1",
                                write_back=False)
    assert drip["product_ids"] == [ids["demo-drip"]]


def test_analyze_offers_candidates_instead_of_dropping_a_near_miss(client, as_cafe,
                                                                   monkeypatch):
    """A misspelt product name is a decision for a person, not a dead end: the
    response suggests the catalogue row and nothing unconfirmed is ever stored."""
    verdict = {"sentiment": "negative",
               "product_reviews": {"boxee tee": "shoulder seam was crooked"}}
    _model(monkeypatch, verdict)
    added = db.insert("products", name="Oversized Box Tee", sku="BC-T1",
                      price=900.0, category="Apparel")
    expected = str(db.source_id("products", added["id"]))

    res = client.post("/api/reviews/analyze", json={
        "review_text": "The boxee tee had a crooked seam.", "review_id": "review1"})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["product_ids"] == []          # no id was invented for the miss
    assert body["product_suggestions"][0]["mentioned_as"] == "boxee tee"
    assert body["product_suggestions"][0]["suggestions"][0]["product_id"] == expected
    assert body["product_suggestions"][0]["suggestions"][0]["sku"] == "BC-T1"
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == "review1")
    assert _verdict_of(row) == verdict
    assert "product_suggestions" not in row["ai_reviewer"]


def test_analyze_reruns_a_stored_review_from_its_id(client, monkeypatch):
    """The queue's normal retry: someone sees a pending row and asks for it to be
    analysed. They hold an id, not the paragraph, so the text comes off the row."""
    llm = _model(monkeypatch)

    res = client.post("/api/reviews/analyze", json={"review_id": "review1"})

    assert res.status_code == 200, res.text
    assert res.json()["analysis_status"] == "done"
    assert "Great coffee" in str(llm.calls)     # the stored wording was the prompt
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == "review1")
    assert _verdict_of(row) == VERDICT
    assert row["status_analysis"] == "done"


def test_analyze_without_text_names_a_real_review(client, monkeypatch):
    _model(monkeypatch)

    res = client.post("/api/reviews/analyze", json={})
    assert res.status_code == 422
    assert "review_text" in str(res.json())     # the message says what to send

    res = client.post("/api/reviews/analyze", json={"review_id": "nope"})
    assert res.status_code == 404
    assert "nope" in res.json()["detail"]


def test_analyze_says_when_a_row_holds_no_text(client, monkeypatch):
    """A row can exist with only a rating or an order link. Reading its blank text
    and sending that to the model would store a verdict invented from nothing."""
    _model(monkeypatch)
    db.update_raw("crm_reviews", "review1", {"text": "   "})

    res = client.post("/api/reviews/analyze", json={"review_id": "review1"})

    assert res.status_code == 422
    assert "no stored text" in res.json()["detail"]


def test_create_rejects_an_unknown_order_number_without_writing(client, monkeypatch):
    _model(monkeypatch)
    before = len(db.read_raw("crm_reviews"))

    res = client.post("/api/reviews", json={"text": "Late.", "order_no": "BC-9999"})

    assert res.status_code == 422
    assert "unknown order_no" in res.json()["detail"]
    assert len(db.read_raw("crm_reviews")) == before


def test_create_without_an_order_stays_unlinked(client, monkeypatch):
    _model(monkeypatch)

    res = client.post("/api/reviews", json={"text": "Nice vibe.", "person": "Riya"})

    assert res.status_code == 200, res.text
    row = next(r for r in db.read_raw("crm_reviews")
               if r["id"] == res.json()["review_id"])
    assert row["order_ids"] == []


def test_create_rejects_an_unknown_order_without_writing(client, monkeypatch):
    _model(monkeypatch)
    before = len(db.read_raw("crm_reviews"))

    res = client.post("/api/reviews", json={"text": "Late.", "order_id": 999})

    assert res.status_code == 422
    assert "unknown order_id" in res.json()["detail"]
    assert len(db.read_raw("crm_reviews")) == before


def test_verdict_sentiment_is_mirrored_onto_the_row(client, monkeypatch):
    _model(monkeypatch)

    res = client.post("/api/reviews", json={"text": "Sandwich was cold.",
                                            "person": "Nikhil"})

    row = next(r for r in db.read_raw("crm_reviews")
               if r["id"] == res.json()["review_id"])
    assert row["sentiment"] == "negative"
    assert row["ai_reviewer"]["sentiment"] == "negative"


def test_a_hand_set_sentiment_is_not_overwritten(monkeypatch, store):
    """A curated verdict survives a re-analysis of the same review."""
    _model(monkeypatch)
    db.update_raw("crm_reviews", "review1", {"sentiment": "positive"})

    agent.analyze_review("The coffee was terrible.", review_id="review1")

    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == "review1")
    assert row["sentiment"] == "positive"


def test_the_neutral_insert_default_is_replaced_by_the_verdict(monkeypatch, store):
    """crm_reviews.sentiment defaults to 'neutral' in Postgres, so an analysed
    row always reads neutral unless the verdict is allowed to replace it."""
    _model(monkeypatch)
    db.insert("crm_reviews", id="ob-def", text="The coffee was terrible.",
              sentiment="neutral", status="new")

    agent.analyze_review("The coffee was terrible.", review_id="ob-def")

    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == "ob-def")
    assert row["sentiment"] == "negative"


def test_sentiment_survives_a_missing_ai_reviewer_column(monkeypatch, store):
    """An unmigrated project rejects the ai_reviewer write; that must not take
    the sentiment column down with it, or the row keeps a misleading default."""
    _model(monkeypatch)
    db.insert("crm_reviews", id="ob-nocol", text="Cold soup.",
              sentiment="neutral", status="new")
    real_update = db.update_raw

    def refuse_ai_column(table, row_id, patch):
        if "ai_reviewer" in patch:
            raise db.StoreError("Could not find the 'ai_reviewer' column")
        return real_update(table, row_id, patch)

    monkeypatch.setattr(db, "update_raw", refuse_ai_column)

    result = agent.analyze_review("Cold soup.", review_id="ob-nocol")

    assert result["written_back"] is False
    assert "ai_reviewer" in result["write_error"]
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == "ob-nocol")
    assert row["sentiment"] == "negative"


# ---------------------------------------------------------------------------
# The analysis queue: pending -> done, keyed by nothing but the review row
# ---------------------------------------------------------------------------


def test_a_new_review_walks_the_queue_to_done(client, monkeypatch):
    _model(monkeypatch)

    res = client.post("/api/reviews", json={"text": "Pizza was cold.", "person": "Riya"})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["written_back"] is True
    assert body["analysis_status"] == "done"
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == body["review_id"])
    assert row["status_analysis"] == "done"
    assert row["analysis_error"] is None


def test_a_rejected_verdict_write_marks_the_row_failed(monkeypatch, store):
    """failed carries the reason, so an unmigrated table shows up as work still to
    do instead of a silent hole in the insights report."""
    _model(monkeypatch)
    real_update = db.update_raw

    def refuse_ai_column(table, row_id, patch):
        if "ai_reviewer" in patch:
            raise db.StoreError("Could not find the 'ai_reviewer' column")
        return real_update(table, row_id, patch)

    monkeypatch.setattr(db, "update_raw", refuse_ai_column)
    result = agent.analyze_review("Cold soup.", review_id="review1")

    assert result["written_back"] is False
    assert result["analysis_status"] == "failed"
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == "review1")
    assert row["status_analysis"] == "failed"
    assert "ai_reviewer" in row["analysis_error"]


def test_an_unreachable_model_leaves_the_row_queued(client, monkeypatch):
    """An outage is not a verdict: the row stays pending so a later sweep retries it."""
    monkeypatch.setattr(agent, "llm", FakeLLM(None, error=RuntimeError("provider down")))

    res = client.post("/api/reviews/analyze",
                      json={"review_text": "Cold soup.", "review_id": "review1"})

    assert res.status_code == 503
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == "review1")
    assert "status_analysis" not in row
    assert analysis_status_of(row) == "pending"


def test_the_queue_survives_a_table_without_the_column(client, monkeypatch):
    """Migration 003 is optional. Without it the state is derived from the verdict,
    and a status write the store rejects must not lose the review or its analysis."""
    _model(monkeypatch)
    real_update = db.update_raw

    def refuse_status(table, row_id, patch):
        if "status_analysis" in patch:
            raise db.StoreError('column "status_analysis" does not exist')
        return real_update(table, row_id, patch)

    monkeypatch.setattr(db, "update_raw", refuse_status)

    res = client.post("/api/reviews", json={"text": "Pizza was cold."})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["written_back"] is True
    assert body["analysis_status"] == "done"
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == body["review_id"])
    assert "status_analysis" not in row
    assert analysis_status_of(row) == "done"


def test_backfill_follows_the_status_column(client, monkeypatch):
    _model(monkeypatch)
    # done is skipped even with no verdict on the row (the team curated it), and a
    # failed row is retried because a rejected write is not an answer.
    db.insert("crm_reviews", id="ob-done", text="Cold soup.", status="new",
              status_analysis="done")
    db.insert("crm_reviews", id="ob-fail", text="Rude staff.", status="new",
              status_analysis="failed", analysis_error="column ai_reviewer does not exist")

    body = client.post("/api/reviews/backfill", params={"limit": 5}).json()

    # Sweeping in id order: ob-done is skipped, ob-fail and review1 are analysed.
    assert [row["review_id"] for row in body["results"]] == ["ob-fail", "review1"]
    assert body["pending"] == 2
    assert all(row["analysis_status"] == "done" for row in body["results"])
    rows = {row["id"]: row for row in db.read_raw("crm_reviews")}
    assert rows["review1"]["status_analysis"] == "done"
    assert rows["review1"]["analysis_error"] is None
    assert "ai_reviewer" in rows["review1"]
    assert rows["ob-done"].get("ai_reviewer") is None   # still untouched


def test_analyze_backfills_a_missing_order_link(client, monkeypatch):
    _model(monkeypatch)

    res = client.post("/api/reviews/analyze", json={
        "review_text": "Sandwich was cold.", "review_id": "review1",
        "order_id": "o2"})

    assert res.status_code == 200, res.text
    assert res.json()["order_link"]["linked"] is True
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == "review1")
    assert row["order_ids"] == ["o2"]
    # The link is worth having because it carries the line snapshot with it —
    # o2's only line is Product 2, so the review now names a product_id.
    assert [line["product_id"] for line in row["ordered_items"]] == ["p2"]


def test_analyze_reports_an_unresolvable_order_but_keeps_the_verdict(
        client, monkeypatch):
    _model(monkeypatch)

    res = client.post("/api/reviews/analyze", json={
        "review_text": "Sandwich was cold.", "review_id": "review1",
        "order_id": "o-does-not-exist"})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["order_link"]["linked"] is False
    assert body["written_back"] is True
    row = next(r for r in db.read_raw("crm_reviews") if r["id"] == "review1")
    assert _verdict_of(row) == VERDICT


# ---------------------------------------------------------------------------
# The review list: what the UI shows beside the analyzer
# ---------------------------------------------------------------------------


def _app_customer_id(source_id: str) -> int:
    """The integer id the app lists a Supabase customer under."""
    return next(c["id"] for c in db.read("customers")
                if db.source_id("customers", c["id"]) == source_id)


def test_list_shows_stored_reviews_and_the_queue(client, monkeypatch):
    """The page lists reviews before any model has touched them, so a pending row
    has to be visible — hiding it would hide the work still owed."""
    llm = _model(monkeypatch)

    body = client.get("/api/reviews").json()

    assert llm.calls == []
    assert body["stats"]["total"] == 1 and body["stats"]["pending"] == 1
    review = body["reviews"][0]
    assert review["id"] == "review1"
    assert review["customer"]["display"] == "Beta"      # c2, resolved from the id
    assert review["rating"] == 5
    assert review["sentiment"] is None
    assert review["analysis_status"] == "pending"


def test_list_reads_back_a_stored_verdict(client, monkeypatch):
    _model(monkeypatch)
    agent.analyze_review("Sandwich not too good.", review_id="review1")

    review = client.get("/api/reviews").json()["reviews"][0]

    assert review["sentiment"] == "negative"
    assert review["sentiment_from"] == "ai"
    assert review["analysis_status"] == "done"
    assert {p["mentioned_as"] for p in review["products"]} == {"sandwich",
                                                              "cold coffee", "pizza"}
    # None of the seeded products are a sandwich, so nothing is guessed at a name.
    assert all(p["product"] is None for p in review["products"])


def test_list_sorts_newest_first_and_skips_wording_less_rows(client):
    db.insert("crm_reviews", id="ob-old", text="Coffee was fine.",
              reviewed_at="2026-01-04T09:00:00+00:00")
    db.insert("crm_reviews", id="ob-new", text="Coffee was great.",
              reviewed_at="2026-06-11T09:00:00+00:00")
    db.insert("crm_reviews", id="ob-blank", text="   ", rating=3)

    body = client.get("/api/reviews").json()

    assert [review["id"] for review in body["reviews"]][:2] == ["ob-new", "ob-old"]
    assert "ob-blank" not in [review["id"] for review in body["reviews"]]
    assert body["stats"]["total"] == 3                    # review1 + the two dated


def test_list_filters_by_sentiment_status_customer_and_text(client, monkeypatch):
    _model(monkeypatch)
    agent.analyze_review("Sandwich not too good.", review_id="review1")
    db.insert("crm_reviews", id="ob-riya", text="Rude service at the counter.",
              customer_id="c1", sentiment="negative", status="new",
              reviewed_at="2026-06-01T09:00:00+00:00")

    negative = client.get("/api/reviews", params={"sentiment": "negative"}).json()
    assert {row["id"] for row in negative["reviews"]} == {"review1", "ob-riya"}
    # Counts describe the whole scope, not the filter applied, so the chips
    # still show what the other ones would reveal.
    assert negative["stats"]["total"] == 2 and negative["stats"]["shown"] == 2

    queued = client.get("/api/reviews", params={"status": "pending"}).json()
    assert [row["id"] for row in queued["reviews"]] == ["ob-riya"]

    mine = client.get("/api/reviews",
                      params={"customer_id": _app_customer_id("c2")}).json()
    assert [row["id"] for row in mine["reviews"]] == ["review1"]

    text = client.get("/api/reviews", params={"q": "counter"}).json()
    assert [row["id"] for row in text["reviews"]] == ["ob-riya"]


def test_list_rejects_filters_it_cannot_apply(client):
    assert client.get("/api/reviews", params={"sentiment": "awful"}).status_code == 422
    assert client.get("/api/reviews", params={"status": "archived"}).status_code == 422
    res = client.get("/api/reviews", params={"customer_id": 999})
    assert res.status_code == 404
    assert "999" in res.json()["detail"]


def test_list_shown_counts_the_rows_it_actually_returns(client):
    """`shown` is the page's proof of what is on screen. Counting the filtered
    set instead of the page would let a list capped at two rows claim five, and
    the reviews panel would hide the rows it had dropped."""
    for day in range(1, 5):
        db.insert("crm_reviews", id=f"ob-{day}", text=f"Coffee {day} was fine.",
                  reviewed_at=f"2026-06-0{day}T09:00:00+00:00")

    body = client.get("/api/reviews", params={"limit": 2}).json()

    assert len(body["reviews"]) == 2
    assert body["stats"]["shown"] == 2 and body["stats"]["total"] == 5
