"""Route adapter for the review-analysis agent.

GET  /api/reviews          — the stored reviews, newest first, with each verdict
POST /api/reviews          — record a new review, analyse it, store the verdict
POST /api/reviews/analyze  — analyse a review already in crm_reviews
POST /api/reviews/backfill — sweep the rows that have no verdict yet
POST /api/reviews/insights — root causes, reasons and cost across a period

The verdict is saved as ``crm_reviews.ai_reviewer`` beside the review itself, in
the shape migrations/002_ai_reviewer.sql describes:
``{"sentiment": "...", "product_reviews": {"<product>": "<customer's words>"}}``.

Every review is queued against itself, keyed only by ``review_id``. A row is
uploaded as ``pending``, the agent writes the verdict and moves it to ``done``, and
a verdict the store rejected becomes ``failed`` with the reason in
``analysis_error`` (migrations/003_review_analysis_status.sql). The column is a
convenience, not a requirement: until a project has run that migration the same
state is read back off ``ai_reviewer``.

A review may say which order it is about. That link is stored in the row's
``order_ids`` as the Supabase source id ("o-BC-1057") — the value the insights
report joins on to work out revenue at risk. A review recorded with no
order link stays unattributed there, so the link is optional but worth sending.
The order can be named either by the app's ``order_id`` or by its ``order_no``
("BC-1061"); prefer order_no when calling from outside the app, because db.py
draws surrogate ids from a counter shared across tables, so an id depends on
which table the process read first while order_no does not move.

The agent lives in agent.py; this module owns request validation, the customer
and order lookups a review row needs, and HTTP error translation.
"""

from __future__ import annotations

import re
import time
import uuid
from collections import Counter
from datetime import date, datetime, timezone

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from backend import db
from backend.agents.reviews_agent.agent import (ANALYSIS_STATES, analysis_status_of,
                                                analyze_review, review_insights)
from backend.agents.reviews_agent.insights import (_as_list, _catalogue,
                                                   _match_product, _review_day,
                                                   _verdict)

_SENTIMENTS = ("positive", "neutral", "negative")


class ReviewInput(BaseModel):
    """One review to analyse.

    ``review_text`` may be left out when ``review_id`` names a stored review — the
    queue's normal path, where the row was uploaded first and someone later asks
    for it to be (re)analysed. Send one of the two.
    """

    review_text: str | None = Field(None, min_length=1, max_length=5000)
    review_id: str | None = None
    customer_id: str | None = None
    order_id: str | None = None

    @field_validator("review_text")
    @classmethod
    def text_not_blank(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("review_text must not be blank")
        return v.strip() if v else None

    @model_validator(mode="after")
    def text_or_stored_review(self) -> "ReviewInput":
        if not self.review_text and not self.review_id:
            raise ValueError("send review_text, or a review_id already in crm_reviews")
        return self


class ReviewIn(BaseModel):
    """A review arriving from outside: text plus whoever wrote it, optionally
    about one specific order."""

    text: str = Field(min_length=1, max_length=5000)
    person: str | None = Field(None, max_length=120)
    customer_id: int | None = None
    order_id: int | None = None
    order_no: str | None = Field(None, max_length=40)
    rating: int | None = Field(None, ge=1, le=5)
    source: str | None = Field(None, max_length=60)

    @field_validator("text")
    @classmethod
    def text_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("text must not be blank")
        return v.strip()

    @field_validator("person", "source", "order_no")
    @classmethod
    def strip_or_none(cls, v: str | None) -> str | None:
        return v.strip() if v and v.strip() else None


def _run(text: str, review_id: str | None = None, customer_id: str | None = None,
         order_id: str | None = None) -> dict:
    """One agent call, with failures translated into HTTP statuses.

    ValueError (bad input, unparseable model output) is the caller's 422; an
    unreachable provider or a rejected write is a 503. Stage timings ride along.
    """
    started = time.perf_counter()
    try:
        result = analyze_review(text, review_id=review_id, customer_id=customer_id,
                                order_id=order_id)
    except db.StoreError as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception as exc:  # provider unreachable, auth rejected, model down
        raise HTTPException(503, f"Review AI unavailable: {exc}")
    result["timings"] = {"total_ms": round((time.perf_counter() - started) * 1000)}
    return result


def _stored_text(review_id: str) -> str:
    """The text already on a crm_reviews row, for an analysis that names no body.

    The caller holds an id, not the paragraph: re-running a pending or failed row
    should not require them to paste the review back in.
    """
    row = next((r for r in db.read_raw("crm_reviews")
                if str(r.get("id")) == str(review_id)), None)
    if row is None:
        raise HTTPException(404, f"review {review_id} not found")
    text = str(row.get("text") or "").strip()
    if not text:
        raise HTTPException(422,
                            f"review {review_id} has no stored text to analyse; "
                            "send review_text")
    return text


def analyze(req: ReviewInput) -> dict:
    text = req.review_text or _stored_text(req.review_id)
    result = _run(text, req.review_id, req.customer_id, req.order_id)
    if req.review_id and req.order_id:
        result["order_link"] = _link_order(req.review_id, req.order_id)
    return result


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def _is_phone(person: str) -> bool:
    return len(_digits(person)) >= 10 and not any(c.isalpha() for c in person)


def _customer_source_id(person: str | None, customer_id: int | None) -> str | None:
    """The Supabase customer id the review row must carry.

    A phone is matched as a phone and a name as a name, because the app keys a
    customer by number. An unknown person becomes a customer row rather than a
    free-text string the next read cannot join back to anything.
    """
    if customer_id is not None:
        if db.get("customers", customer_id) is None:
            raise ValueError(f"unknown customer_id {customer_id}")
        return db.source_id("customers", customer_id)
    if not person:
        return None
    phone = _is_phone(person)
    digits = _digits(person)
    wanted = person.strip().lower()
    for row in db.read("customers"):
        if phone and _digits(row.get("phone") or "") == digits:
            return db.source_id("customers", row["id"])
        if not phone and (row.get("name") or "").strip().lower() == wanted:
            return db.source_id("customers", row["id"])
    created = db.insert("customers", **({"phone": digits} if phone else {"name": person}))
    return db.source_id("customers", created["id"])


def _stored_review(review_id: str) -> dict | None:
    return next((r for r in db.read_raw("crm_reviews") if r.get("id") == review_id), None)


def _order_source_id(order_id: int | None, order_no: str | None = None) -> str | None:
    """The Supabase order id the review row must carry, or None.

    order_no wins when both are sent: it is the number printed on the receipt,
    so it cannot point at the wrong order after a reconnect reshuffles the
    surrogate ids.
    """
    if order_no:
        wanted = order_no.strip().upper()
        row = next((o for o in db.read("orders")
                    if str(o.get("order_no") or "").strip().upper() == wanted), None)
        if row is None:
            raise ValueError(f"unknown order_no {order_no!r}")
        return db.source_id("orders", row["id"])
    if order_id is None:
        return None
    if db.get("orders", order_id) is None:
        raise ValueError(f"unknown order_id {order_id}")
    return db.source_id("orders", order_id)


def _as_source_order_id(ref) -> str | None:
    """Accept either the app's integer id or a raw Supabase id string.

    /analyze takes free-form strings, and a caller that passes "12" means the
    twelfth order the app listed, not an order whose id literally reads "12".
    An unresolvable reference returns None rather than storing a dangling link.
    """
    if ref is None:
        return None
    text = str(ref).strip()
    if not text:
        return None
    if text.isdigit():
        if db.get("orders", int(text)) is not None:
            return db.source_id("orders", int(text))
    known = {str(source) for source in
             (db.source_id("orders", row["id"]) for row in db.read("orders"))
             if source is not None}
    return text if text in known else None


def _order_snapshot(source_order: str | None) -> list[dict]:
    """Line snapshot for the review row, carrying the real product ids.

    crm_reviews.ordered_items has only ever held product_name, which leaves every
    later product attribution guessing from spelling. The order lines know the
    product_id, so a review recorded against an order stores it up front.
    """
    if not source_order:
        return []
    order = next((o for o in db.read("orders")
                  if str(db.source_id("orders", o["id"]) or "") == str(source_order)),
                 None)
    if order is None:
        return []
    snapshot = []
    for line in db.read("order_items"):
        if line["order_id"] != order["id"]:
            continue
        pid = db.source_id("products", line["product_id"])
        snapshot.append({"product_id": str(pid) if pid is not None else str(line["product_id"]),
                         "product_name": str(line["name"]),
                         "quantity": line.get("qty") or 1,
                         "unit_price": line.get("unit_price"),
                         "line_total": line.get("line_total")})
    return snapshot


def _link_order(review_id: str, ref) -> dict:
    """Add an order reference to a stored review that does not carry it yet."""
    source = _as_source_order_id(ref)
    if source is None:
        return {"linked": False, "reason": f"order {ref!r} is not in this brand's orders"}
    try:
        row = _stored_review(review_id)
        if row is None:
            return {"linked": False, "reason": f"unknown review_id {review_id}"}
        current = row.get("order_ids")
        current = current if isinstance(current, list) else []
        if source in [str(value) for value in current]:
            return {"linked": True, "order_ids": current, "already_linked": True}
        patch = {"order_ids": [*current, source]}
        # Backfill the line snapshot too, so an older row gains its product ids.
        existing = row.get("ordered_items")
        if not (isinstance(existing, list) and existing):
            snapshot = _order_snapshot(source)
            if snapshot:
                patch["ordered_items"] = snapshot
        updated = db.update_raw("crm_reviews", review_id, patch)
        ids = (updated or {}).get("order_ids") or [*current, source]
        return {"linked": True, "order_ids": ids}
    except db.StoreError as exc:
        # The verdict is already stored; a failed link must not throw it away.
        return {"linked": False, "reason": str(exc)}


def _review_id() -> str:
    """An id in the shape the table already uses: "bc-rev-1", so a new review
    sorts beside the ones imported by hand."""
    name = (db.get("settings", 1) or {}).get("business_name") or ""
    initials = "".join(word[0] for word in name.split() if word)[:4].lower() or "ob"
    return f"{initials}-rev-{uuid.uuid4().hex[:8]}"


def create(req: ReviewIn) -> dict:
    """Insert the review, analyse it, and store the verdict on the same row."""
    started = time.perf_counter()
    try:
        source_customer = _customer_source_id(req.person, req.customer_id)
        source_order = _order_source_id(req.order_id, req.order_no)
    except db.StoreError as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))

    try:
        row = db.insert(
            "crm_reviews",
            id=_review_id(),
            text=req.text,
            customer_id=source_customer,
            order_ids=[source_order] if source_order else [],
            ordered_items=_order_snapshot(source_order),
            rating=req.rating,
            source=req.source or "OrderBook",
            status="new",
            reviewed_at=datetime.now(timezone.utc).isoformat(),
        )
    except db.StoreError as exc:
        raise HTTPException(503, f"Could not record the review: {exc}")
    review_id = row["id"]

    result = _run(req.text, review_id, source_customer, source_order)
    matched = next((c for c in db.read("customers")
                    if db.source_id("customers", c["id"]) == source_customer), None) \
        if source_customer else None

    return {
        "review_id": review_id,
        "person": (matched or {}).get("name"),
        "customer_id": source_customer,
        "order_id": source_order,
        "order_no": (next((o for o in db.read("orders")
                           if db.source_id("orders", o["id"]) == source_order), {})
                     or {}).get("order_no") if source_order else None,
        "ai_reviewer": {"sentiment": result["sentiment"],
                        "product_reviews": result["product_reviews"],
                        "product_ids": result.get("product_ids") or [],
                        # Candidates for wording that matched no product row; a
                        # human confirms these, so they are never stored.
                        "suggestions": result.get("product_suggestions") or []},
        "written_back": result["written_back"],
        "write_error": result["write_error"],
        # pending -> done, or failed with the reason the verdict could not be stored.
        # The insert above deliberately leaves status_analysis out: the column's own
        # DEFAULT 'pending' covers it once migration 003 has run, and sending it
        # before then would reject the review instead of just the status.
        "analysis_status": result["analysis_status"],
        "review": _stored_review(review_id) or row,
        "timings": {"total_ms": round((time.perf_counter() - started) * 1000),
                    "agent_ms": result["timings"]["total_ms"]},
    }


def _customer_labels() -> dict[str, dict]:
    """Supabase customer id -> who the app says wrote the review.

    crm_reviews carries the source id, while db.read hands back surrogate ints
    that only mean something inside this process. Resolving backwards through
    ``db.source_id`` over the rows actually present is what keeps a deleted or
    never-loaded account from inventing a customer to display.
    """
    out = {}
    for row in db.read("customers"):
        source = db.source_id("customers", row["id"])
        if source is None:
            continue
        name = str(row.get("name") or "").strip()
        phone = str(row.get("phone") or "").strip()
        out[str(source)] = {"id": str(source), "name": name or None,
                            "phone": phone or None, "display": name or phone or None}
    return out


def _order_labels() -> dict[str, dict]:
    """Supabase order id -> the number printed on the receipt, plus its value."""
    out = {}
    for row in db.read("orders"):
        source = db.source_id("orders", row["id"])
        if source is None:
            continue
        out[str(source)] = {"id": str(source),
                            "order_no": str(row.get("order_no") or "").strip() or None,
                            "total": row.get("total")}
    return out


def listing(q: str | None = None, sentiment: str | None = None,
            status: str | None = None, customer_id: int | None = None,
            brand: str | None = None, limit: int = 50) -> dict:
    """The reviews already stored, newest first, each with the verdict on it.

    No model is called: a verdict an earlier run saved is read back off
    ``ai_reviewer``, and a review nobody analysed yet still belongs in the list —
    it shows up as pending so the queue is visible instead of hidden. Counts come
    back with the rows so the filter chips can show what clicking them reveals.
    """
    if sentiment and sentiment not in _SENTIMENTS:
        raise HTTPException(422, f"unknown sentiment {sentiment!r}; "
                                 "use positive, neutral or negative")
    if status and status not in ANALYSIS_STATES:
        raise HTTPException(422, f"unknown status {status!r}; use "
                                 "pending, done or failed")
    try:
        wanted_customer = (_customer_source_id(None, customer_id) if customer_id is not None
                           else None)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc

    customers = _customer_labels()
    orders = _order_labels()
    indexes: dict[str, dict] = {}
    needle = (q or "").strip().lower()

    def index_for(review_brand) -> dict:
        key = str(review_brand or brand or "")
        if key not in indexes:
            indexes[key] = _catalogue(key or None)
        return indexes[key]

    base = []
    for row in db.read_raw("crm_reviews"):
        text = str(row.get("text") or "").strip()
        if not text:
            # A row with no wording is not a review anyone can read, and the
            # analysis queue could never have answered it.
            continue
        if brand and str(row.get("brand_id")) != str(brand):
            continue
        source_customer = str(row.get("customer_id") or "")
        if wanted_customer and source_customer != str(wanted_customer):
            continue
        who = (customers.get(source_customer) or {}).get("display") or ""
        if needle and needle not in text.lower() and needle not in who.lower():
            continue
        base.append((row, text))

    stats = Counter(total=len(base), positive=0, negative=0, neutral=0, unrated=0,
                    with_verdict=0)
    for state in ANALYSIS_STATES:
        stats[state] = 0
    for row, _row_text in base:
        verdict = _verdict(row)
        stats[analysis_status_of(row)] += 1
        if verdict:
            stats["with_verdict"] += 1
        # The verdict is the agent's answer; the column is either what a human
        # curated or the Postgres default, so an analysed row reads as analysed.
        label = str(verdict.get("sentiment") or row.get("sentiment") or "").strip().lower()
        if label in stats:
            stats[label] += 1
        rating = row.get("rating")
        if rating is None or rating == "":
            stats["unrated"] += 1

    items = []
    for row, text in base:
        verdict = _verdict(row)
        source_customer = str(row.get("customer_id") or "")
        label = str(verdict.get("sentiment") or row.get("sentiment") or "").strip().lower()
        if sentiment and label != sentiment:
            continue
        state = analysis_status_of(row)
        if status and state != status:
            continue
        index = index_for(row.get("brand_id"))
        mentioned = verdict.get("product_reviews")
        mentioned = mentioned if isinstance(mentioned, dict) else {}
        products = []
        for mention, words in mentioned.items():
            hit = _match_product(str(mention), index)
            products.append({"mentioned_as": str(mention).strip(),
                             "words": str(words).strip(),
                             "product": hit["name"] if hit else None,
                             "sku": hit["sku"] if hit else None,
                             "product_id": hit["product_id"] if hit else None})
        given = verdict.get("product_ids")
        items.append({
            "id": str(row.get("id")),
            "text": text,
            "day": _review_day(row),
            "reviewed_at": row.get("reviewed_at") or row.get("created_at"),
            "rating": row.get("rating"),
            "source": str(row.get("source") or "").strip() or None,
            "status": str(row.get("status") or "").strip() or None,
            "brand_id": row.get("brand_id"),
            "sentiment": label or None,
            "sentiment_from": ("ai" if verdict.get("sentiment")
                               else "curated" if row.get("sentiment") else None),
            "tags": _as_list(row.get("tags")),
            "customer": customers.get(source_customer)
            or ({"id": source_customer, "display": source_customer}
                if source_customer else None),
            "orders": [orders.get(source) or {"id": source, "order_no": source}
                       for source in _as_list(row.get("order_ids"))],
            "products": products,
            "product_ids": [str(pid) for pid in given] if isinstance(given, list) else [],
            "analysis_status": state,
            "analysis_error": row.get("analysis_error"),
        })

    # Newest first; the id breaks ties, because seeded rows often share a day.
    items.sort(key=lambda item: (item["day"] or "", item["id"]), reverse=True)
    # `shown` must describe the rows actually returned: a caller that asked for 60
    # of 400 reviews cannot be told 400 are on the page.
    page = items[:limit]
    return {
        "reviews": page,
        "stats": {
            "total": stats["total"], "shown": len(page),
            "positive": stats["positive"], "neutral": stats["neutral"],
            "negative": stats["negative"], "unrated": stats["unrated"],
            "with_verdict": stats["with_verdict"],
            **{state: stats[state] for state in ANALYSIS_STATES},
        },
        "filters": {"q": needle or None, "sentiment": sentiment,
                    "status": status, "customer_id": customer_id, "brand": brand},
    }


def backfill(limit: int = 20) -> dict:
    """Analyse the reviews the queue says are not done, one LLM call per row.

    Rows are taken in id order and the sweep reports every failure instead of
    aborting, so one bad review cannot strand the rest of the queue. A ``failed``
    row is retried on purpose — the store rejecting a verdict once is not a verdict.
    """
    started = time.perf_counter()
    queue = [r for r in db.read_raw("crm_reviews")
             if (r.get("text") or "").strip() and analysis_status_of(r) != "done"]
    done, failed = [], []
    for row in queue[:limit]:
        try:
            result = _run(row["text"], row["id"], row.get("customer_id"))
        except HTTPException as exc:
            # Nothing was stored, so the row keeps the state it had: a later sweep
            # picks it up again rather than treating an outage as an answer.
            failed.append({"review_id": row["id"], "error": str(exc.detail)})
            continue
        done.append({"review_id": row["id"], "sentiment": result["sentiment"],
                     "products": len(result["product_reviews"]),
                     "written_back": result["written_back"],
                     "analysis_status": result["analysis_status"]})
    return {"pending": len(queue), "analysed": len(done), "failed": failed,
            "results": done, "remaining": len(queue) - len(done),
            "timings": {"total_ms": round((time.perf_counter() - started) * 1000)}}


class InsightsRequest(BaseModel):
    """Window for the insights report: a rolling ``days`` count, or an explicit
    ISO date range that overrides it."""

    days: int = Field(90, ge=1, le=365)
    date_from: str | None = None
    date_to: str | None = None
    narrate: bool = True

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def iso_date(cls, v):
        if v in (None, ""):
            return None
        try:
            return date.fromisoformat(str(v)).isoformat()
        except ValueError:
            raise ValueError(f"invalid ISO date {v!r}") from None


def insights(req: InsightsRequest, brand: str | None = None) -> dict:
    """What keeps going wrong, with the reasons and the money attached to it.

    ``narrate=false`` skips the model and returns the computed facts only —
    instant, free, and the same numbers the report is built from.
    """
    started = time.perf_counter()
    try:
        result = review_insights(brand_id=brand or db.active_brand() or db.default_brand(),
                                 days=req.days, date_from=req.date_from,
                                 date_to=req.date_to, run_llm=req.narrate)
    except db.StoreError as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        # "ISO date" is a caller mistake; an empty model answer is ours.
        if "ISO date" in str(exc):
            raise HTTPException(422, str(exc)) from exc
        raise HTTPException(503, f"Review AI unavailable: {exc}") from exc
    except Exception as exc:  # provider unreachable, auth rejected, model down
        raise HTTPException(503, f"Review AI unavailable: {exc}")
    result["timings"] = {"total_ms": round((time.perf_counter() - started) * 1000)}
    return result
