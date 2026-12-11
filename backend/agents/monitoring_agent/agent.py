"""Daily monitoring agent entry point: deterministic facts from daily_monitor,
narrated by the LLM into a morning brief. Numbers never come from the model.
"""

from __future__ import annotations

import json
from datetime import datetime

try:  # imported as part of the backend package
    from ...services.model import llm, MODEL, NARRATE_KWARGS
    from .daily_monitor import build_daily_facts
except ImportError:  # loose script / tests with this folder on sys.path
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from model import llm, MODEL, NARRATE_KWARGS
    from backend.agents.monitoring_agent.daily_monitor import build_daily_facts


SYSTEM_PROMPT = """\
You are the daily monitoring agent for a small food/retail business.
You receive DAILY FACTS JSON describing one business day: sales vs the day
before, most and least sold products, customer activity and favourites,
complaints from that day, and the live order/payment pipeline.

Write the team a morning brief with exactly these sections:
Yesterday (headline numbers and the day-over-day move),
Sold (most sold, least sold, notable misses),
Customers (who spent, their favourites, repeat vs new),
Complaints (negative reviews and complaints raised that day; say "none" if empty),
Watch (pipeline: open orders and unpaid money needing action).

Rules:
- Use ONLY numbers from DAILY FACTS. Never invent or recalculate.
- Money: write the facts' "currency_symbol" in front of every amount. Never use
  $ unless "currency" is USD.
- State the day-over-day move with "change_text"; do not divide the totals.
- Under 180 words. Short bullets, no greetings.
"""


def _content(response) -> str:
    text = response.content
    if isinstance(text, list):
        text = "".join(part.get("text", "") if isinstance(part, dict) else str(part)
                       for part in text)
    return str(text).strip()


def daily_summary(day: str | None = None, brand_id: str | None = None,
                  run_llm: bool = True) -> dict:
    """{day, daily_facts, summary, model, generated_at}. run_llm=False returns
    the raw facts only — still a valid monitoring payload without a provider."""
    facts = build_daily_facts(day=day, brand_id=brand_id)

    summary = None
    if run_llm:
        response = llm.invoke([
            ("system", SYSTEM_PROMPT),
            ("human", "DAILY FACTS\n" + json.dumps(facts, ensure_ascii=False)),
        ], **NARRATE_KWARGS)
        summary = _content(response)
        if not summary:
            raise ValueError("Daily monitoring agent returned an empty summary.")

    return {"day": facts["day"], "daily_facts": facts, "summary": summary,
            "model": MODEL if run_llm else None,
            "generated_at": datetime.now().isoformat(timespec="seconds")}


if __name__ == "__main__":
    import pprint
    result = daily_summary()
    pprint.pprint(result["daily_facts"]["sales"]["yesterday"])
    print(result["summary"])
