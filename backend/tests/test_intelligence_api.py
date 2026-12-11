"""Intelligence exposes the summary button, the question router and the raw
facts query while the model-backed helpers that are not the button live under /api/ai.
Nothing here reaches a provider: the shared client is patched in every test that
would send a prompt."""
from datetime import date
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.main import app
from backend.route_models import ai, analyst

client = TestClient(app)

SUMMARY = ("Orders: 3 placed.\nProfit: ₹150.\n"
           "Mix: Espresso leads.\nNow: queue clear.")


def _paths(tag: str) -> set:
    return {r.path for r in app.routes if tag in getattr(r, "tags", [])}


def test_intelligence_tag_holds_the_agent_endpoints():
    assert _paths("intelligence") == {"/api/intelligence/generate-insights",
                                      "/api/intelligence/agent",
                                      "/api/intelligence/facts",
                                      "/api/intelligence/sales-brief",
                                      "/api/intelligence/sales-facts",
                                      "/api/intelligence/daily-summary"}


def test_review_insights_belong_to_the_reviews_agent():
    """Reading many reviews for root causes is the reviews agent's job, so it
    lives with the other review routes rather than under /api/intelligence."""
    assert "/api/reviews/insights" in _paths("reviews")
    assert not [p for p in _paths("intelligence") if "review" in p]


def test_facts_returns_the_computed_snapshot(empty_store):
    """The raw analytics query, with no model call anywhere."""
    res = client.get("/api/intelligence/facts", params={"days": 3650})
    assert res.status_code == 200
    body = res.json()
    assert body["totals"]["orders"] == 0
    assert "timings" in body and "range" in body


def test_facts_bad_window_422(raw_store):
    res = client.get("/api/intelligence/facts", params={"days": 0})
    assert res.status_code == 422


def test_sales_facts_declare_the_currency_and_the_move(raw_store):
    """An agent narrating this payload cannot guess dollars or re-divide the
    totals: both answers already sit in the JSON."""
    from backend.agents.sales_agent.sales_intelligence import _moved
    body = client.get("/api/intelligence/sales-facts", params={"days": 120}).json()
    assert (body["currency"], body["currency_symbol"]) == ("INR", "₹")
    assert set(body["change_text"]) == set(body["change"])
    assert all(body["change_text"][key] == _moved(value)
               for key, value in body["change"].items())


def test_generate_insights_narrates_today(raw_store):
    with patch.object(ai, "llm") as Mock:
        Mock.invoke.return_value.content = SUMMARY
        res = client.post("/api/intelligence/generate-insights")
    assert res.status_code == 200
    body = res.json()
    assert body["duration"] == "today"
    assert body["range"]["from"] == body["range"]["to"] == date.today().isoformat()
    assert body["summary"] == SUMMARY
    assert body["model"] == ai.MODEL
    # One call, and the window it was told about is today alone.
    assert Mock.invoke.call_count == 1
    today = date.today().isoformat()
    assert f"Period: {today} to {today} (1 days)" in Mock.invoke.call_args[0][0]


def test_generate_insights_unknown_duration_422(raw_store):
    with patch.object(ai, "llm") as Mock:
        res = client.post("/api/intelligence/generate-insights",
                          params={"duration": "fortnight"})
    assert res.status_code == 422
    assert "fortnight" in res.json()["detail"]
    Mock.invoke.assert_not_called()


def test_generate_insights_ai_down_503(raw_store):
    with patch.object(ai, "llm") as Mock:
        Mock.invoke.side_effect = RuntimeError("connection refused")
        res = client.post("/api/intelligence/generate-insights")
    assert res.status_code == 503
    assert "AI unavailable" in res.json()["detail"]


def test_owner_summary_narration_does_not_pay_for_thinking(raw_store):
    """The live flake this locks: one month window answered in 46s and the next
    identical request returned "model returned no text" after 62s. A reasoning
    trace is billed against the same completion budget as the answer, so a call
    that only words already-computed figures must not think."""
    for path in ("/api/intelligence/generate-insights", "/api/ai/summary"):
        with patch.object(ai, "llm") as Mock:
            Mock.invoke.return_value.content = SUMMARY
            res = client.post(path)
        assert res.status_code == 200, res.text
        assert Mock.invoke.call_args.kwargs == {"thinking_mode": False}


def test_ai_summary_uses_the_longer_window(raw_store):
    with patch.object(ai, "llm") as Mock:
        Mock.invoke.return_value.content = SUMMARY
        res = client.post("/api/ai/summary", params={"duration": "week"})
    assert res.status_code == 200
    body = res.json()
    assert body["duration"] == "week"
    assert body["range"]["days"] == 7


def test_suggestions(raw_store):
    res = client.get("/api/ai/suggestions")
    assert res.status_code == 200
    body = res.json()
    assert body["suggestions"] == analyst.SUGGESTIONS
    assert body["model"] == ai.MODEL


def test_chat_happy_path(raw_store):
    with patch.object(analyst, "llm") as Mock:
        Mock.invoke.return_value.content = "Doing well — revenue is steady."
        res = client.post("/api/ai/chat", json={"message": "How are sales?"})
    assert res.status_code == 200
    body = res.json()
    assert body["answer"] == "Doing well — revenue is steady."
    assert "charts" not in body


def test_chat_empty_message_422(raw_store):
    res = client.post("/api/ai/chat", json={"message": "  "})
    assert res.status_code == 422


def test_chat_ai_down_503(raw_store):
    with patch.object(analyst, "llm") as Mock:
        Mock.invoke.side_effect = RuntimeError("down")
        res = client.post("/api/ai/chat", json={"message": "How are sales?"})
    assert res.status_code == 503
    assert "AI unavailable" in res.json()["detail"]
