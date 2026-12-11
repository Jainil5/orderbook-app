from unittest.mock import patch

import pytest

from backend.route_models import ai, analyst


def test_suggestions_nonempty():
    assert len(analyst.SUGGESTIONS) >= 4
    assert all(isinstance(s, str) and s for s in analyst.SUGGESTIONS)


def test_answer_happy_path(snapshot):
    with patch.object(analyst, "llm") as Mock:
        Mock.invoke.return_value.content = "Revenue is steady this month."
        result = analyst.answer("How are sales?", [])
    assert result["answer"] == "Revenue is steady this month."
    assert "charts" not in result
    assert result["model"] == ai.MODEL
    assert result["generated_at"]
    # The chat answer words facts pandas already computed, so it must not pay for
    # a thinking trace: the trace is billed against the same completion budget as
    # the reply, and a sibling call failed at random with an empty answer because
    # of it (200 in 46s, then 503 "model returned no text" at 62s).
    assert Mock.invoke.call_args.kwargs == {"thinking_mode": False}


def test_answer_strips_markdown_bold(snapshot):
    with patch.object(analyst, "llm") as Mock:
        Mock.invoke.return_value.content = "**Revenue** is up."
        result = analyst.answer("How are sales?", [])
    assert result["answer"] == "Revenue is up."


def test_answer_empty_reply_raises(snapshot):
    with patch.object(analyst, "llm") as Mock:
        Mock.invoke.return_value.content = "   "
        with pytest.raises(ai.AiUnavailable):
            analyst.answer("How are sales?", [])


def test_answer_llm_failure_raises(snapshot):
    with patch.object(analyst, "llm") as Mock:
        Mock.invoke.side_effect = RuntimeError("connection refused")
        with pytest.raises(ai.AiUnavailable):
            analyst.answer("How are sales?", [])


def test_answer_history_capped(snapshot):
    history = [{"role": "user", "content": f"q{i}"} for i in range(20)]
    with patch.object(analyst, "llm") as Mock:
        Mock.invoke.return_value.content = "ok"
        analyst.answer("latest?", history)
        prompt = Mock.invoke.call_args[0][0]
    assert "q0" not in prompt and "q19" in prompt


def test_prompt_grounds_in_facts(snapshot):
    with patch.object(analyst, "llm") as Mock:
        Mock.invoke.return_value.content = "ok"
        analyst.answer("How are sales?", [])
        prompt = Mock.invoke.call_args[0][0]
    assert "FACTS" in prompt
    assert "Never invent" in prompt