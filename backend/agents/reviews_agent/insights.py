"""Deterministic review insights: what is going wrong, how often, what it costs.

This is the reviews agent reading many reviews instead of one — same agent, same
model, wider window. Nothing here calls a model: attribution, counts and revenue
come straight out of Supabase so the numbers stay reproducible, and
``agent.review_insights`` turns that JSON into a team report.

crm_reviews is read raw (string ids, JSONB columns). Its ``order_ids`` hold
SOURCE order ids ("o-BC-1057"), resolved backwards through ``db.source_id``
rather than ``db.map_id`` — map_id mints a fresh surrogate for an id that no
longer exists, which would invent a link to a phantom order. A review with no
usable order reference still counts as a complaint but lands in "unattributed",
and revenue at risk only claims orders that were actually found.

Complaint wording is split across two tables: crm_reviews has no subject column,
it points at the complaint through ``complaint_id``, so the subject has to be
read from crm_complaints.

Root causes are classified here rather than by a model. ``tags`` are curated and
the review text plus the complaint subject are the customer's own words, so a
keyword pass produces "delivery handling", "billing and payment" … with the
verbatim sentence that earned it. That works on the rows that exist today; the
``ai_reviewer`` verdict, once stored, adds the per-product wording on top.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, timedelta
from typing import Any

try:  # imported as part of the backend package
    from ... import db
except ImportError:  # loose script / tests with this folder on sys.path
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from backend import db


def _json_default(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    return str(value)


def json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=_json_default, ensure_ascii=False))


def _surrogate_map(table: str) -> dict:
    """Source id -> surrogate int, built from the table's own mapped rows.

    Only ids that are actually present are returned, so a deleted or never
    loaded reference stays unattributed instead of fabricating a mapping.
    """
    mapping = {}
    for row in db.read(table):
        source = db.source_id(table, row["id"])
        if source is not None:
            mapping[str(source)] = row["id"]
    return mapping


def _as_list(value) -> list:
    """order_ids arrives as a real JSONB list or a python-repr string."""
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            return [str(v) for v in json.loads(value.replace("'", '"'))]
        except ValueError:
            return []
    return []


def _as_records(value) -> list[dict]:
    """ordered_items is a JSONB list of line dicts, same tolerance as _as_list."""
    if isinstance(value, str):
        try:
            value = json.loads(value.replace("'", '"'))
        except ValueError:
            return []
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, dict)]


# (cause, curated tags that mean it, wording that means it). Ordered: the first
# matches win, so the specific causes sit above the broad ones, and the labels
# cover retail and apparel reviews as well as cafe ones — the demo brands include
# all three.
_CAUSE_RULES = (
    ("damage on arrival", ("damage", "broken", "defective"),
     ("chipped", "cracked", "broken", "damaged", "dented", "torn", "scratched",
      "missing part", "missing parts")),
    ("sizing and fit", ("sizing", "fit"),
     ("too big", "too small", "even in", "doesn't fit", "does not fit", "fit was")),
    ("order cancellations", ("cancelled", "cancellations", "repeat"),
     ("cancelled", "cancellation", "cancel", "no show", "never came")),
    ("food temperature", ("cold", "temperature"),
     ("cold", "lukewarm", "not hot", "went cold", "cold and")),
    ("food quality", ("quality", "taste", "hygiene"),
     ("stale", "soggy", "dry", "bad taste", "tasteless", "undercooked",
      "overcooked", "hair", "spoilt", "spoil")),
    ("order accuracy", ("order-quality", "wrong-order", "exchange"),
     ("wrong order", "wrong item", "wrong size", "missing", "forgot",
      "incorrect", "not what i ordered")),
    ("refunds and after-sales", ("refunds", "support", "response", "after-sales"),
     ("refund", "after-sales", "chase", "chased", "no response", "never replied",
      "four calls", "nine days", "hear back", "heard back", "follow up",
      "replacement", "statement", "complaint")),
    ("quoting and lead times", ("quoting", "quotes", "lead-time"),
     ("quote", "quoted", "estimate", "moved twice", "before we even signed",
      "lead time")),
    ("billing and payment", ("billing", "payment", "tax"),
     ("bill", "invoice", "charged", "card machine", "upi", "part payment",
      "payment", "overcharg")),
    ("delivery handling", ("delivery", "courier", "pickup", "wrong-address",
                           "late-delivery"),
     ("delivery", "delivered", "driver", "rider", "gate", "street", "address",
      "courier", "parcel", "mailer", "landed", "took too long")),
    ("delays and timelines", ("delay", "timelines", "late", "slow"),
     ("two days late", "arrived late", "late by", "delay", "waiting", "cut-off",
      "promised", "weeks", "days for", "three hours")),
    ("packaging", ("packaging", "spillage"),
     ("packaging", "packed", "spilled", "leaked", "packet", "carton", "mailer")),
    ("staff and service", ("staff", "service"),
     ("staff", "server", "waiter", "rude", "attendant", "service was")),
)


def _sentences(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"(?<=[.!?\n])\s+", text.strip()) if p.strip()]


def _classify(tags: list[str], text: str, subject: str) -> list[dict]:
    """Root cause labels, each with the verbatim sentence that justified it.

    A tag is trusted on its own; wording in the review or the complaint subject
    catches causes nobody tagged. Quotes are substrings of the real review text,
    so the report can show a customer's words without a model inventing them.
    Four causes per review is the limit — past that the review is a bad day, not
    a pattern, and the report stops being useful.
    """
    blob = f"{text} {subject}".lower()
    hits = []
    for cause, keywords, words in _CAUSE_RULES:
        tag = next((k for k in keywords if k in tags), "")
        word = next((w for w in words if w in blob), "")
        if not tag and not word:
            continue
        quote = next((s for s in _sentences(text) if word and word in s.lower()), "")
        hits.append({"cause": cause, "tag": tag,
                     "quote": (quote or text).strip()[:160]})
    return hits[:4]


def _review_day(row: dict) -> str:
    return str(row.get("reviewed_at") or row.get("created_at") or "")[:10]


def _complaint_subjects() -> dict[str, str]:
    """complaint id -> subject, read from crm_complaints.

    A missing or unreadable complaints table just means no subjects.
    """
    try:
        rows = db.read_raw("crm_complaints")
    except db.StoreError:
        return {}
    return {str(row["id"]): str(row.get("subject") or "").strip()
            for row in rows if row.get("id")}


def _verdict(row: dict) -> dict:
    """The stored ai_reviewer object, whether Postgres hands back JSONB or text."""
    verdict = row.get("ai_reviewer")
    if isinstance(verdict, str):
        try:
            verdict = json.loads(verdict)
        except ValueError:
            return {}
    return verdict if isinstance(verdict, dict) else {}


def _currency(brand_id: str | None) -> str:
    """Currency the money figures are in, so the report says rupees and not dollars."""
    return db.currency(brand_id)


# Words a reviewer uses about a product rather than as part of its name. Left in,
# they would make "order of the day" or "with extra cheese" look like a catalogue hit.
_FILLER_WORDS = frozenset({
    "the", "and", "with", "for", "from", "into", "over", "order", "item", "items",
    "product", "products", "food", "drink", "drinks", "staff", "service", "delivery",
    "today", "day", "very", "really", "just", "also", "were", "was", "not",
})


def _norm_name(value) -> str:
    """Catalogue-name key: lowercase, modifiers in brackets and punctuation gone.

    "Vanilla Latte (Extra syrup)" and "vanilla latte!!" have to meet on the same
    key, because one comes from the order line and the other from a customer.
    """
    text = re.sub(r"\(.*?\)", " ", str(value or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _words(value: str) -> list[str]:
    """Meaningful lower-case words of a product phrase, for near-match scoring."""
    return [word for word in _norm_name(value).split()
            if len(word) >= 3 and word not in _FILLER_WORDS]


def _catalogue(brand_id: str | None = None) -> dict[str, dict]:
    """normalised name -> the real product row, so a detected name becomes an id.

    Indexed per brand (two brands can sell the same words) and keyed by the full
    name plus its first two words, since customers shorten menu names: "Bombay
    Grilled Sandwich" also answers to "bombay grilled".
    """
    index: dict[str, dict] = {}
    for row in db.read("products"):
        if brand_id and str(row.get("brand_id")) != str(brand_id):
            continue
        source = db.source_id("products", row["id"])
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        info = {"product_id": str(source) if source is not None else str(row["id"]),
                "name": name, "sku": str(row.get("sku") or "").strip()}
        key = _norm_name(name)
        words = key.split()
        for variant in (key, " ".join(words[:2]) if len(words) > 1 else ""):
            if variant:
                index.setdefault(variant, info)
    return index


def _match_product(mention: str, index: dict[str, dict]) -> dict | None:
    """Resolve customer wording to a catalogue product, or return None.

    Exact key first, then the most specific containment hit — the longest indexed
    name inside the phrase (or the phrase inside it). Guessing silently is worse
    than reporting an unmatched name, so nothing here matches on a single letter
    or a one-word fragment shorter than four characters.
    """
    key = _norm_name(mention)
    if not key:
        return None
    if key in index:
        return index[key]
    candidates = [k for k in index
                  if (k in key or key in k) and len(k) >= 4 and len(k.split()) > 1]
    if not candidates:
        candidates = [k for k in index if k in key or key in k]
    if not candidates:
        return None
    return index[max(candidates, key=len)]


def _suggest(mention: str, index: dict[str, dict], limit: int = 2) -> list[dict]:
    """Catalogue rows the reviewer probably meant — candidates, never a verdict.

    Spelling drift is routine: "boxy tee" for "Oversized Box Tee", "cold coffee"
    for "Cold Brew". A person can tell those apart instantly; the report cannot, so
    it offers the nearest rows ranked by shared words (a whole shared word counts
    double, a shared three-letter stem counts once) and leaves the linking human.
    A mention with no word in common with the catalogue gets nothing — that is not
    a product we sell, and no near-miss should pretend otherwise.
    """
    words = _words(mention)
    if not words:
        return []
    scored = []
    for info in {row["product_id"]: row for row in index.values()}.values():
        have = _words(info["name"])
        score, shared = 0, []
        for word in words:
            if word in have:
                score += 2
                shared.append(word)
            elif any(word[:3] == other[:3] and word != other for other in have):
                score += 1
                shared.append(word[:3])
        if score >= 2:
            scored.append((score, info, shared))
    scored.sort(key=lambda row: (-row[0], row[1]["name"]))
    return [{"product_id": info["product_id"], "product": info["name"],
             "sku": info["sku"], "matched_on": sorted(set(shared))[:3]}
            for _, info, shared in scored[:limit]]


def _resolve(mentions, index: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """Wording -> catalogue products, keeping the words the customer used.

    Each resolved product remembers its "mentioned_as" phrasing so the report can
    show both the real product id and what the reviewer actually wrote. Wording
    that resolves to nothing comes back with its nearest catalogue rows attached.
    """
    resolved, unmatched, seen = [], [], set()
    for mention in mentions:
        wording = str(mention or "").strip()
        if not wording:
            continue
        hit = _match_product(wording, index)
        if hit is None:
            key = wording.lower()
            if key not in seen:
                seen.add(key)
                unmatched.append({"mentioned_as": key, "suggestions": _suggest(wording, index)})
            continue
        if hit["product_id"] in seen:
            continue
        seen.add(hit["product_id"])
        resolved.append({**hit, "mentioned_as": wording})
    return resolved, unmatched


ANALYSIS_STATES = ("pending", "done", "failed")


def analysis_status_of(row: dict | None) -> str:
    """Queue state of a review row: the migrated column first, the verdict second.

    crm_reviews.status_analysis comes from migrations/003. A project that has not
    run it yet still gets the right answer, because a row either holds an
    ai_reviewer verdict or it does not — the column only makes that cheap to query
    instead of re-reading JSONB.
    """
    if row is None:
        return "pending"
    status = str(row.get("status_analysis") or "").strip().lower()
    if status in ANALYSIS_STATES:
        return status
    return "done" if row.get("ai_reviewer") else "pending"


def analysis_queue(brand_id: str | None = None) -> dict:
    """How far through the review queue this brand is, over the whole table.

    Not the report window: the analysis still owed is not limited to this month's
    complaints, and this is the number that tells the team whether a backfill run
    is worth starting.
    """
    rows = [row for row in db.read_raw("crm_reviews")
            if not brand_id or str(row.get("brand_id")) == str(brand_id)]
    counts = Counter(analysis_status_of(row) for row in rows)
    return {"total": len(rows), **{state: counts.get(state, 0) for state in ANALYSIS_STATES}}


def fetch_negative_reviews(brand_id: str | None = None, days: int = 90,
                           date_from: str | None = None,
                           date_to: str | None = None) -> list[dict]:
    end = date.fromisoformat(date_to) if date_to else date.today()
    start = date.fromisoformat(date_from) if date_from else end - timedelta(days=days - 1)
    rows = db.read_raw("crm_reviews")
    out = []
    for row in rows:
        if brand_id and str(row.get("brand_id")) != str(brand_id):
            continue
        day = _review_day(row)
        if day and not (start.isoformat() <= day <= end.isoformat()):
            continue
        sentiment = str(row.get("sentiment") or "").strip().lower()
        rating = row.get("rating")
        low_rating = rating is not None and float(rating) <= 2
        if sentiment == "negative" or low_rating:
            out.append(row)
    return out


def _reasons(reviews: list[dict], index_for) -> tuple[list[dict], int, int]:
    """Product -> the customers' own words, read back out of the stored verdicts.

    This is the closest thing the data holds to a reason: when "Cake: was stale"
    repeats across reviews, that is a kitchen problem rather than a bad day. The
    verdict keys are the model's wording, so they are resolved through the
    catalogue here — a reason therefore carries the product_id it belongs to, and
    it is the review's own brand that decides which row those words mean.

    Returns the ranked reasons, the reviews that name a product in their verdict,
    and the reviews that carry a verdict at all. A delivery-only complaint is
    analysed and stored with no product wording, so the second number is smaller
    than the first and the two must not be reported as one.
    """
    phrases: dict[str, Counter] = {}
    meta: dict[str, dict] = {}
    with_reasons = 0
    with_verdicts = 0
    for review in reviews:
        verdict = _verdict(review)
        if verdict:
            with_verdicts += 1
        products = verdict.get("product_reviews")
        if not isinstance(products, dict) or not products:
            continue
        with_reasons += 1
        index = index_for(review.get("brand_id"))
        for mention, words in products.items():
            hit = _match_product(mention, index)
            name = hit["name"] if hit else str(mention).strip().lower()
            text = str(words).strip()
            if not name or not text:
                continue
            phrases.setdefault(name, Counter())[text] += 1
            meta.setdefault(name, hit or {"product_id": "", "sku": ""})

    ranked = sorted(phrases.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))
    return [{"product": name, "product_id": meta[name]["product_id"],
             "sku": meta[name]["sku"], "reviews": sum(counts.values()),
             "reasons": [reason for reason, _ in counts.most_common(3)]}
            for name, counts in ranked[:8]], with_reasons, with_verdicts


def build_review_insights(brand_id: str | None = None, days: int = 90,
                          date_from: str | None = None,
                          date_to: str | None = None) -> dict:
    """Negative reviews joined to their orders, products, complaints and money."""
    reviews = fetch_negative_reviews(brand_id, days, date_from, date_to)
    queue = analysis_queue(brand_id)
    # The complaints this report is about, still waiting on a verdict.
    window_open = sum(1 for row in reviews if analysis_status_of(row) != "done")

    orders = {o["id"]: o for o in db.read("orders")}
    order_surrogates = _surrogate_map("orders")
    subjects_by_id = _complaint_subjects()
    # A review resolves products against its own brand's catalogue. The same two
    # words can be two different rows for two brands, and one product_id never
    # spans them, so the brand stored on the review is what gives the match meaning.
    indexes: dict[str, dict] = {}
    by_ids: dict[str, dict] = {}

    def brand_key(review_brand) -> str:
        return str(review_brand or brand_id or "")

    def index_for(review_brand) -> dict[str, dict]:
        key = brand_key(review_brand)
        if key not in indexes:
            index = _catalogue(key or None)
            indexes[key] = index
            by_ids[key] = {info["product_id"]: info for info in index.values()}
        return indexes[key]

    def ids_for(review_brand) -> dict[str, dict]:
        index_for(review_brand)
        return by_ids[brand_key(review_brand)]

    items_by_order: dict[Any, list[dict]] = {}
    for line in db.read("order_items"):
        items_by_order.setdefault(line["order_id"], []).append(line)

    attributed, unattributed = [], []
    cause_agg: dict[str, dict] = {}
    credits = 0
    for review in reviews:
        source_ids = _as_list(review.get("order_ids"))
        linked = [orders[order_surrogates[sid]] for sid in source_ids
                  if sid in order_surrogates]
        text = str(review.get("text") or "")
        complaint_id = str(review.get("complaint_id") or "")
        verdict = _verdict(review)
        subject = subjects_by_id.get(complaint_id, "")
        tags = _as_list(review.get("tags"))
        # ordered_items is the line snapshot stored on the review itself, so a
        # review whose order reference went missing still names what it was about.
        snapshot = {str(line.get("product_name") or "").strip()
                    for line in _as_records(review.get("ordered_items"))}
        order_items = {str(line["name"])
                       for o in linked for line in items_by_order.get(o["id"], [])}
        # Order lines are authoritative — they carry the real product id. The
        # snapshot and the verdict wording are matched against the catalogue.
        products, unmatched_seen = {}, []
        review_brand = review.get("brand_id")
        for order in linked:
            for line in items_by_order.get(order["id"], []):
                pid = db.source_id("products", line["product_id"])
                pid = str(pid) if pid is not None else str(line["product_id"])
                if pid not in products:
                    known = ids_for(review_brand).get(pid, {})
                    products[pid] = {"product_id": pid, "name": str(line["name"]),
                                     "sku": known.get("sku", ""),
                                     "mentioned_as": str(line["name"]),
                                     "from": "order line"}
        resolved, unmatched = _resolve(
            sorted(order_items | snapshot) + list(verdict.get("product_reviews") or {}),
            index_for(review_brand))
        for hit in resolved:
            products.setdefault(hit["product_id"], {**hit, "from": "catalogue match"})
        unmatched_seen.extend(unmatched)
        hits = _classify(tags, text, subject)
        # A credit note arrives as a negative total. Counting it would subtract
        # from revenue at risk, so at-risk money only ever goes up.
        credits += sum(1 for o in linked if float(o.get("total") or 0) < 0)
        entry = {
            "review_id": str(review.get("id")),
            "day": _review_day(review),
            "rating": review.get("rating"),
            "source": str(review.get("source") or ""),
            "text": text[:280],
            "tags": tags,
            "complaint_id": complaint_id,
            "complaint_subject": subject,
            "reasons": verdict.get("product_reviews") or {},
            "causes": [hit["cause"] for hit in hits],
            "order_nos": [str(o.get("order_no") or o["id"]) for o in linked],
            "products": sorted(products.values(), key=lambda p: p["name"]),
            "product_ids": sorted(products),
            "unmatched_products": unmatched_seen,
            "items": sorted({p["name"] for p in products.values()}
                            | {m["mentioned_as"] for m in unmatched_seen}),
            "order_value": round(sum(max(float(o.get("total") or 0), 0.0)
                                     for o in linked), 2),
        }
        for hit in hits:
            row = cause_agg.setdefault(hit["cause"], {
                "reviews": 0, "value": 0.0, "order_nos": set(), "products": set(),
                "tags": Counter(), "evidence": []})
            row["reviews"] += 1
            row["value"] += entry["order_value"]
            row["order_nos"].update(entry["order_nos"])
            row["products"].update(p["name"] for p in entry["products"])
            if hit["tag"]:
                row["tags"][hit["tag"]] += 1
            if len(row["evidence"]) < 3:
                row["evidence"].append({"review_id": entry["review_id"],
                                        "quote": hit["quote"]})
        (attributed if linked else unattributed).append(entry)

    at_risk_revenue = round(sum(row["order_value"] for row in attributed), 2)
    complainants = {str(r.get("customer_id")) for r in reviews if r.get("customer_id")}

    tag_counts = Counter(tag for r in reviews for tag in _as_list(r.get("tags")))
    entries = attributed + unattributed
    subjects = Counter(e["complaint_subject"] for e in entries if e["complaint_subject"])
    per_product: dict[str, dict] = {}
    unclaimed: Counter = Counter()
    claimed_hint: dict[str, list] = {}
    for entry in entries:
        for product in entry["products"]:
            row = per_product.setdefault(product["product_id"], {
                "product_id": product["product_id"], "product": product["name"],
                "sku": product["sku"], "reviews": 0, "revenue": 0.0,
                "causes": Counter(), "mentioned_as": []})
            row["reviews"] += 1
            row["revenue"] += entry["order_value"]
            for cause in entry["causes"]:
                row["causes"][cause] += 1
            wording = product.get("mentioned_as") or ""
            if wording and wording.lower() != product["name"].lower() \
                    and wording not in row["mentioned_as"]:
                row["mentioned_as"].append(wording)
        for miss in entry["unmatched_products"]:
            unclaimed[miss["mentioned_as"]] += 1
            claimed_hint.setdefault(miss["mentioned_as"], miss["suggestions"])
    reasons, with_reasons, with_verdicts = _reasons(reviews, index_for)
    root_causes = [
        {"cause": cause, "reviews": row["reviews"], "revenue": round(row["value"], 2),
         "order_nos": sorted(row["order_nos"])[:6], "products": sorted(row["products"])[:6],
         "tags": [tag for tag, _ in row["tags"].most_common(3)], "evidence": row["evidence"]}
        for cause, row in sorted(cause_agg.items(),
                                 key=lambda kv: (-kv[1]["reviews"], kv[0]))
    ]

    end = date.fromisoformat(date_to) if date_to else date.today()
    start = date.fromisoformat(date_from) if date_from else end - timedelta(days=days - 1)
    return json_safe({
        "schema_version": "2.5",
        "brand_id": brand_id,
        "currency": _currency(brand_id),
        "period": {"start_date": start.isoformat(), "end_date": end.isoformat()},
        # Whole-table queue state, keyed by nothing but the review row itself:
        # pending -> the agent has not stored a verdict, failed -> it tried and the
        # write was rejected. Backfill picks up everything that is not done.
        "analysis": {**queue, "open_in_window": window_open},
        "summary": {
            "negative_reviews": len(reviews),
            "attributed_to_orders": len(attributed),
            "unattributed": len(unattributed),
            "distinct_complainants": len(complainants),
            "revenue_at_risk": at_risk_revenue,
            "reviews_with_ai_reasons": with_reasons,
            "reviews_with_verdicts": with_verdicts,
            "root_causes": len(root_causes),
            "reviews_with_causes": sum(1 for e in entries if e["causes"]),
            "unmatched_product_mentions": len(unclaimed),
            "unmatched_needing_review": sum(
                1 for name in unclaimed if not claimed_hint.get(name)),
        },
        "most_complained": [
            {"tag": tag, "reviews": count} for tag, count in tag_counts.most_common(8)
        ],
        "complaint_subjects": [
            {"subject": subject, "reviews": count}
            for subject, count in subjects.most_common(8)
        ],
        "products_implicated": [
            {"product_id": row["product_id"], "product": row["product"],
             "sku": row["sku"], "reviews": row["reviews"],
             "revenue": round(row["revenue"], 2),
             "causes": [cause for cause, _ in row["causes"].most_common(3)],
             "mentioned_as": row["mentioned_as"][:3]}
            for row in sorted(per_product.values(),
                              key=lambda r: (-r["reviews"], -r["revenue"], r["product"]))
        ][:8],
        "unmatched_products": [{"mentioned_as": name, "reviews": count,
                                "suggestions": claimed_hint.get(name, [])}
                               for name, count in unclaimed.most_common(8)],
        "root_causes": root_causes[:6],
        "reasons": reasons,
        "attributed_reviews": attributed[:20],
        "unattributed_reviews": unattributed[:10],
        "data_quality_notes": [
            "Attribution requires crm_reviews.order_ids to reference existing orders.",
            "Revenue at risk is the value of complained-about orders, not lost future sales.",
            "Reviews flagged by sentiment=negative OR rating<=2 within the period.",
            *( [f"{credits} linked order(s) are credit notes with a negative total; "
                "they are excluded from revenue at risk rather than reducing it."]
               if credits else [] ),
            f"Subjects come from crm_complaints via complaint_id: "
            f"{len(subjects)} of {len(entries)} negative reviews are linked to a complaint.",
            "Root causes are classified from review tags plus the customer's own "
            "wording. A review can carry more than one cause, so root_causes revenue "
            "does not add up to revenue_at_risk.",
            *( [f"Analysis queue: {queue['pending']} pending and {queue['failed']} "
                f"failed of {queue['total']} reviews, {window_open} in this window; "
                "the backfill sweep analyses them."]
               if queue["pending"] or queue["failed"] else [] ),
            "Products are catalogue rows: order lines give the product_id directly, "
            "review wording is matched against the products table for the brand the "
            "review belongs to. Unmatched wording carries up to two suggested "
            "catalogue rows, which are candidates for a human to confirm, never a "
            "link the agent made. "
            + (f"{len(unclaimed)} mention(s) matched no product: "
               f"{', '.join(n for n, _ in unclaimed.most_common(5))}." if unclaimed
               else "Every detected product resolved to a catalogue id."),
            # The closing clause only belongs to a queue that still has work in it;
            # once every row is analysed, saying the report "leans on root causes"
            # would be stale advice rather than a data-quality note.
            f"Reasons come from crm_reviews.ai_reviewer: {with_verdicts} of "
            f"{len(reviews)} negative reviews carry a stored verdict and "
            f"{with_reasons} of those name a product."
            + (" A delivery-only complaint is analysed without product wording."
               if with_verdicts > with_reasons else "")
            + (" The report leans on root_causes evidence for the rows still "
               "unanalysed." if with_verdicts < len(reviews) else ""),
        ],
    })
