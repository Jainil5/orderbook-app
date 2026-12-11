"""The reviews agent.

Two jobs, one agent and one model:

* ``analyze_review`` reads ONE review, returns the per-product verdict and stores
  it on the crm_reviews row.
* ``review_insights`` reads MANY reviews and reports what keeps going wrong —
  root causes, reasons, most complained-about products and the revenue attached
  to them. The numbers come from insights.py (deterministic, over Supabase); the
  model only explains them.

Both are team-facing: this agent briefs operations and never writes a customer
reply.
"""
from __future__ import annotations

import json
import re
from typing import Any

try:
    from ...services.model import llm, MODEL, NARRATE_KWARGS
    from .insights import (ANALYSIS_STATES, analysis_status_of, build_review_insights,
                           _catalogue, _match_product, _suggest)
except ImportError:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services"))
    from model import llm, MODEL, NARRATE_KWARGS
    from backend.agents.reviews_agent.insights import (
        ANALYSIS_STATES, analysis_status_of, build_review_insights,
        _catalogue, _match_product, _suggest)

from backend import db


SYSTEM_PROMPT = """\
You are an internal review-analysis agent for a food, beverage, and retail team.
Read ONE customer review and report the reviewer's verdict per product.
Do not write a reply to the customer.

Rules:
- List every distinct product or menu item the reviewer mentions or clearly implies.
- For each product, keep the reviewer's own words as a short phrase. Do not reduce
  them to Positive/Negative and do not polish their meaning.
- A criticism belongs to the product it names, so "cold coffee: bit more chocolate"
  carries the complaint instead of a separate summary field.
- "sentiment" is positive, negative, or neutral for the review as a whole.
- If no product is named, product_reviews is {}.
- Do not invent products, facts, or sentiment.
- Return ONLY valid JSON with exactly this shape:

{
  "sentiment": "<positive|negative|neutral>",
  "product_reviews": {"<product_name>": "<the reviewer's own words>"}
}
"""


def _pick(source: dict, *keys, want=None):
    """First of ``keys`` holding a usable value — the model drifts between the
    field names it was asked for and the ones it was trained on."""
    for key in keys:
        value = source.get(key)
        if value is not None and (want is None or isinstance(value, want)):
            return value
    return None


_META = {"sentiment", "overall", "overall_review", "complain", "complaint"}


def _normalize(analysis: dict[str, Any]) -> dict[str, Any]:
    lower = {str(key).lower(): value for key, value in analysis.items()}
    sentiment = _pick(lower, "sentiment", "overall_review", "overall") or "neutral"
    products = _pick(lower, "product_reviews", "product_review", "products", want=dict)
    if products is None:
        # Some models answer with the products sitting at the top level. Keep the
        # reviewer's own product names untouched: only the meta fields are dropped.
        products = {key: value for key, value in analysis.items()
                    if str(key).lower() not in _META}
    return {
        "sentiment": str(sentiment).strip().lower() or "neutral",
        "product_reviews": {
            str(name).strip(): str(note).strip()
            for name, note in products.items()
            if str(name).strip()
        },
    }


def _extract_json(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError(f"No JSON object found in model response:\n{text[:400]}")
    return json.loads(match.group())


# crm_reviews.sentiment defaults to 'neutral' in Postgres, so an untouched row
# already reads neutral. Treating that value as unset lets the verdict fill in
# while a sentiment the team curated to positive or negative survives.
_UNSET_SENTIMENTS = {"", "neutral"}


def _mirror_sentiment(review_id: str, sentiment: str) -> bool:
    """Copy the verdict's sentiment onto the row's own sentiment column.

    The insights report and the daily monitor both select on that column, so a
    review stored without it stays invisible to them.
    """
    try:
        row = next((r for r in db.read_raw("crm_reviews")
                    if r.get("id") == review_id), None)
        if row is None:
            return False
        current = str(row.get("sentiment") or "").strip().lower()
        if current not in _UNSET_SENTIMENTS or current == sentiment:
            return False
        return db.update_raw("crm_reviews", review_id, {"sentiment": sentiment}) is not None
    except db.StoreError:
        # A column the project has not migrated yet must not lose the rest of
        # the analysis; the verdict write reports its own failure separately.
        return False


def set_analysis_status(review_id: str, status: str, error: str | None = None) -> bool:
    """Move a review along the analysis queue: pending -> done, or -> failed.

    Its own write, like the sentiment mirror, for the same reason: a schema without
    the column must not throw away a verdict the model already produced. A row
    marked done without a stored verdict would be skipped by every later sweep, so
    "done" is only ever written once the verdict is on the row.
    """
    if status not in ANALYSIS_STATES:
        raise ValueError(f"unknown analysis status {status!r}")
    note = None if status == "done" else (str(error).strip()[:300] or None if error else None)
    try:
        row = next((r for r in db.read_raw("crm_reviews")
                    if str(r.get("id")) == str(review_id)), None)
        if row is None:
            return False
        if str(row.get("status_analysis") or "").strip().lower() == status \
                and (row.get("analysis_error") or None) == note:
            return False          # already in this state; do not churn the row
        updated = db.update_raw(
            "crm_reviews", review_id,
            {"status_analysis": status, "analysis_error": note})
        return updated is not None
    except db.StoreError:
        return False


def _row_brand(review_id: str) -> str | None:
    """Brand of the review being written, so the catalogue stays brand-scoped.

    Two brands can sell the same words, and one product_id never spans them, so an
    unscoped match would be a guess. A review with no row yet takes the brand the
    row would have been inserted under — the same scope the write path uses.
    """
    row = next((r for r in db.read_raw("crm_reviews")
                if str(r.get("id")) == str(review_id)), None)
    if row and row.get("brand_id"):
        return str(row["brand_id"])
    return db.write_brand()


def _product_ids(product_reviews: dict[str, Any], brand_id: str | None = None) -> list[str]:
    """Catalogue ids behind the products the reviewer mentioned.

    The model writes the customer's own wording ("bombay grilled sandwich"), so the
    ids come from matching that wording against the products table — the model is
    never trusted to know an id. Wording that matches nothing is simply left out.
    """
    ids = []
    index = _catalogue(brand_id)
    for mention in product_reviews or {}:
        hit = _match_product(mention, index)
        if hit and hit["product_id"] not in ids:
            ids.append(hit["product_id"])
    return ids


def _product_suggestions(product_reviews: dict[str, Any], brand_id: str | None = None) -> list[dict]:
    """Near-miss wording and the catalogue rows it probably means.

    Wording that resolved is skipped; wording with nothing in common is skipped too,
    because "peri peri fries" and a service complaint are not the same kind of miss.
    These candidates are a response field, not part of the stored verdict: a guess is
    still a guess after saving, while a person confirming it turns it into data.
    """
    index = _catalogue(brand_id)
    out = []
    for mention in product_reviews or {}:
        if _match_product(mention, index):
            continue
        hits = _suggest(mention, index)
        if hits:
            out.append({"mentioned_as": str(mention).strip().lower(),
                        "suggestions": hits})
    return out


def save_ai_reviewer(review_id: str, analysis: dict[str, Any]) -> bool:
    """Write the verdict to crm_reviews.ai_reviewer (see migrations/002).

    The sentiment mirror is a separate write: on a project where the ai_reviewer
    column is still missing, PostgREST rejects the whole payload, and bundling
    the two would throw away a sentiment the rest of the pipeline depends on.
    """
    normalized = _normalize(analysis)
    given = analysis.get("product_ids")
    normalized["product_ids"] = ([str(i) for i in given if str(i).strip()]
                                 if isinstance(given, list)
                                 else _product_ids(normalized["product_reviews"],
                                                  _row_brand(review_id)))
    _mirror_sentiment(review_id, normalized["sentiment"])
    updated = db.update_raw("crm_reviews", review_id, {"ai_reviewer": normalized})
    return updated is not None


def _text_of(response) -> str:
    """Plain text out of a model response, which may come back as content parts."""
    text = response.content
    if isinstance(text, list):
        text = "".join(part.get("text", "") if isinstance(part, dict) else str(part)
                       for part in text)
    return str(text).strip()


def analyze_review(
    review_text: str,
    review_id: str | None = None,
    customer_id: str | None = None,
    order_id: str | None = None,
    write_back: bool = True,
) -> dict[str, Any]:
    if not isinstance(review_text, str) or not review_text.strip():
        raise ValueError("review_text must be a non-empty string.")

    response = llm.invoke([
        ("system", SYSTEM_PROMPT),
        ("human", json.dumps({
            "review_text": review_text.strip(),
            "review_id": review_id,
            "customer_id": customer_id,
            "order_id": order_id,
        }, ensure_ascii=False)),
    ], **NARRATE_KWARGS)
    raw = _text_of(response)
    if not raw:
        raise ValueError("Review agent returned an empty response.")

    payload = _normalize(_extract_json(raw))
    # Ids are resolved here, not by the model: it answers in the customer's words
    # and only the products table knows what a product costs and who sells it.
    brand = _row_brand(review_id)
    payload["product_ids"] = _product_ids(payload["product_reviews"], brand)
    payload["product_suggestions"] = _product_suggestions(
        payload["product_reviews"], brand)
    written, write_error = False, None
    if write_back and review_id:
        try:
            written = save_ai_reviewer(review_id, payload)
        except db.StoreError as exc:
            # A schema that has not been migrated yet must not discard the verdict
            # the model already produced.
            write_error = str(exc)

    # Then the row says what happened, so a sweep can find the ones that still need
    # work without re-reading every verdict in the table.
    status = None
    if review_id:
        if write_back:
            status = "done" if written else "failed"
            set_analysis_status(review_id, status,
                                write_error or (None if written else
                                                "the verdict was not written to crm_reviews"))
        else:
            status = analysis_status_of(next(
                (r for r in db.read_raw("crm_reviews")
                 if str(r.get("id")) == str(review_id)), None))

    return {**payload, "review_id": review_id, "customer_id": customer_id,
            "order_id": order_id, "written_back": written,
            "analysis_status": status, "write_error": write_error}


# ---------------------------------------------------------------------------
# Insights across many reviews: root causes, reasons, most complaints
# ---------------------------------------------------------------------------

INSIGHTS_PROMPT = """\
You are an internal quality analyst for a food/retail team.
You receive REVIEW INSIGHTS JSON: negative reviews linked to their actual orders,
with root_causes (each one already classified from review tags and the customer's
own words, plus verbatim evidence quotes), the stored per-product reasons,
complaint tags and subjects, implicated products and revenue at risk.
Implicated products are catalogue rows — each has a real product_id and sku, and
"mentioned_as" holds the looser words the customer used for it.

Write the team an insights report:
1. Root causes — lead with the root_causes list, ranked by how many reviews repeat
   it, and say which products, stages or themes the pattern sits in (kitchen timing,
   quality drift, delivery handling, staff, packaging …).
2. Reasons — quote the reason phrases and the evidence quotes from the JSON; do not
   invent new ones. Use the evidence quotes where a review has no reason phrase.
   Never mention this choice or the state of the data in the report.
3. Impact — revenue at risk and how concentrated the problem is.
4. Fixes — concrete operational checks, tied to the implicated products or themes.
   Name the product with its sku so the team can find the row. Address the team,
   never the customer.
5. Only if unmatched_products is non-empty, add one closing line calling that wording
   "not matched to a product". Where an entry has suggestions, name the closest sku as
   a possible link ("possibly DR-TEE-01?") — never state it as the product. Never add
   a section for an empty list, and never print a JSON field name in the report.
6. If caveats include a line starting "Analysis queue", end with one short sentence
   about the reviews still awaiting analysis. No other caveat is a section of its own.

Rules:
- Use ONLY facts present in the JSON; never invent orders, products or counts.
- Write money in the JSON's "currency" (₹ for INR) — never default to $.
- A pattern needs two or more occurrences — call a single review one-off.
- Under 220 words. Plain markdown headings and short bullets.
"""


def _clip(value: Any, limit: int) -> str:
    """Shorten a digest string so no field can grow the prompt without bound."""
    return str(value if value is not None else "")[:limit]


# Measured boundary: 6.6k characters answered, 6.8k answered with nothing.
DIGEST_BUDGET = 6200


def _fit(digest: dict, budget: int = DIGEST_BUDGET) -> dict:
    """Guarantee the digest stays answerable-sized however odd the data is.

    Per-field caps handle a normal payload; this handles the pathological one — a
    brand with hundreds of long reviews. Content is shed in the order a report can
    least use it (example quotes, then product candidates, then reasons) while the
    counts in summary always survive. Two root causes and two products are the floor:
    a digest with no headline is not worth sending at all.
    """
    def size() -> int:
        return len(json.dumps(digest, ensure_ascii=False))

    for key in ("examples", "unmatched_products", "reasons", "complaint_subjects"):
        while size() > budget and digest.get(key):
            digest[key] = digest[key][:-1]
    for key in ("root_causes", "products_implicated"):
        while size() > budget and len(digest.get(key, [])) > 2:
            digest[key] = digest[key][:-1]
    return digest


def _slim_insights(payload: dict) -> dict:
    """The insight totals without the per-review dump.

    Reasoning models burn their completion budget re-reading a long input, and a
    bulky prompt is how empty answers happen: measured on the live project, a 6.6k
    character digest answered in 74s and a 6.8k one came back empty, which the API
    then reports as a 503. So every list here has a length cap and every string a
    width cap, and test_insights_digest_stays_small_enough_to_answer pushes each of
    them to its limit to prove the worst case still fits. The full payload still
    ships to API clients; only the narration sees this digest.
    """
    slim = {key: value for key, value in payload.items()
            if key not in ("attributed_reviews", "unattributed_reviews",
                           "data_quality_notes", "analysis")}
    # The queue counts reach the model as one caveat sentence, not as a block of
    # numbers it would be tempted to re-count.
    # Two quotes carry a cause; the third and fourth only add tokens. order_nos and
    # tags stay because rule 1 asks which stages the pattern sits in.
    slim["root_causes"] = [
        {"cause": _clip(row.get("cause"), 60), "reviews": row.get("reviews", 0),
         "revenue": row.get("revenue", 0),
         "order_nos": [_clip(no, 20) for no in list(row.get("order_nos", []))[:2]],
         "products": [_clip(name, 32) for name in list(row.get("products", []))[:2]],
         "tags": [_clip(tag, 24) for tag in list(row.get("tags", []))[:2]],
         "evidence": [{"quote": _clip(hit.get("quote"), 80)}
                      for hit in list(row.get("evidence", []))[:2]]}
        for row in payload["root_causes"][:4]
    ]
    # A product is named by its sku; the looser wording customers used is a detail
    # for the API client rather than a fact the report needs.
    slim["products_implicated"] = [
        {"product_id": _clip(row.get("product_id"), 40),
         "product": _clip(row.get("product"), 48), "sku": _clip(row.get("sku"), 30),
         "reviews": row.get("reviews", 0), "revenue": row.get("revenue", 0),
         "causes": [_clip(cause, 40) for cause in list(row.get("causes", []))[:3]]}
        for row in payload["products_implicated"][:5]
    ]
    slim["reasons"] = [
        {"product": _clip(row.get("product"), 48), "sku": _clip(row.get("sku"), 30),
         "reviews": row.get("reviews", 0),
         "reasons": [_clip(reason, 60) for reason in list(row.get("reasons", []))[:2]]}
        for row in payload["reasons"][:4]
    ]
    # One candidate is enough for a "possibly DR-TEE-01?" line; matched_on is a
    # detail for the API client reading the full payload.
    slim["unmatched_products"] = [
        {"mentioned_as": _clip(row["mentioned_as"], 60), "reviews": row["reviews"],
         "suggestions": [{"product_id": _clip(hit["product_id"], 40),
                          "product": _clip(hit["product"], 48),
                          "sku": _clip(hit["sku"], 30)}
                         for hit in list(row.get("suggestions", []))[:1]]}
        for row in payload["unmatched_products"][:3]
    ]
    notes = [_clip(note, 220) for note in payload["data_quality_notes"]
             if "Reasons come from" in str(note) or "matched no product" in str(note)
             or str(note).startswith("Analysis queue")]
    slim["caveats"] = notes[:3]
    # A review in the digest is one quote and its causes — the products, ids and
    # subject behind it are already listed in their own sections.
    slim["examples"] = [
        {"review_id": _clip(row["review_id"], 40),
         "order_nos": [_clip(no, 20) for no in list(row["order_nos"])[:2]],
         # Two reasons per review is the most any paragraph can quote.
         "reasons": {name[:32]: _clip(phrase, 60)
                     for name, phrase in list(row["reasons"].items())[:2]},
         "causes": [_clip(cause, 32) for cause in list(row["causes"])[:3]],
         "text": _clip(row["text"], 110)}
        for row in payload["attributed_reviews"][:3]
    ]
    return _fit(slim)


def review_insights(brand_id: str | None = None, days: int = 90,
                   date_from: str | None = None, date_to: str | None = None,
                   run_llm: bool = True) -> dict:
    """Root causes across a period. run_llm=False returns the pure facts — the
    daily monitor and the tests use that path, and so does any caller that wants
    the numbers without paying for a model."""
    payload = build_review_insights(brand_id=brand_id, days=days,
                                    date_from=date_from, date_to=date_to)

    answer = None
    if run_llm:
        response = llm.invoke([
            ("system", INSIGHTS_PROMPT),
            ("human", "REVIEW INSIGHTS\n" + json.dumps(_slim_insights(payload),
                                                        ensure_ascii=False)),
        ], **NARRATE_KWARGS)
        answer = _text_of(response)
        if not answer:
            raise ValueError("Reviews agent returned an empty insights response.")

    return {"period": payload["period"], "bi_json": payload,
            "answer": answer, "model": MODEL if run_llm else None}


if __name__ == "__main__":
    import pprint
    import sys
    text = " ".join(sys.argv[1:]) or "The pizza was amazing but the pasta was cold."
    pprint.pprint(analyze_review(text, review_id="demo-1"))
    result = review_insights(days=120)
    pprint.pprint(result["bi_json"]["summary"])
    print(result["answer"])
