"""The AI Sales Analyst: narrates the deterministic sales brief from
sales_intelligence.build_brief. Same contract as the BI analyst — the model
only words the supplied figures; every number comes from pandas.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

try:  # imported as part of the backend package
    from ...services.model import llm, MODEL, NARRATE_KWARGS
    from .sales_intelligence import build_brief, _slim
except ImportError:  # loose script / tests with this folder on sys.path
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from model import llm, MODEL, NARRATE_KWARGS
    from backend.agents.sales_agent.sales_intelligence import build_brief, _slim


SYSTEM_PROMPT = """\
You are the AI Sales Analyst for a small multi-brand retail/food business.
You receive SALES BRIEF JSON: calculated revenue, margin, channel performance,
product profitability, discount effectiveness and receivables for one period.

Write the owner a sales briefing:
1. Headline — period performance vs the previous period (revenue, profit, orders).
2. Where the money is — best channels and products by profit, not just revenue.
3. Leaks — margin traps, discount ineffectiveness, overdue receivables.
4. Actions — confirm, refine or reprioritise the RULE-BASED recommendations
   included in the brief; base every action on figures present in the JSON.

Rules:
- Use ONLY numbers from the SALES BRIEF. Never invent, estimate or recalculate.
- Money: write the brief's "currency_symbol" in front of every amount. Never use
  $ unless "currency" is USD.
- State growth with the "change_text" phrasing; do not divide the two totals.
- Keep it under 220 words. Plain markdown headings
  and short bullets. No greetings, no caveats about being an AI.
"""


def _content(response) -> str:
    text = response.content
    if isinstance(text, list):
        text = "".join(part.get("text", "") if isinstance(part, dict) else str(part)
                       for part in text)
    return str(text).strip()


def ask_sales_analyst(days: int = 30, brand_id: str | None = None,
                      date_from: str | None = None,
                      date_to: str | None = None,
                      top_n: int = 8,
                      run_llm: bool = True) -> dict:
    """Sales brief + LLM briefing. Returns {period, bi_json, answer, model}.

    run_llm=False gives the deterministic brief only — used by the daily
    monitoring agent and for tests, so no caller must reach the provider
    just to see the numbers.
    """
    brief = build_brief(days=days, brand_id=brand_id,
                        date_from=date_from, date_to=date_to, top_n=top_n)

    answer = None
    if run_llm:
        response = llm.invoke([
            ("system", SYSTEM_PROMPT),
            ("human", "SALES BRIEF\n"
             + json.dumps(_slim(brief), ensure_ascii=False)),
        ], **NARRATE_KWARGS)
        answer = _content(response)
        if not answer:
            raise ValueError("AI Sales Analyst returned an empty answer.")

    return {"period": brief["period"], "bi_json": brief,
            "answer": answer, "model": MODEL if run_llm else None}


if __name__ == "__main__":
    import pprint
    import os
    brand = os.getenv("DEFAULT_BRAND_ID") or "demo-cubig-furniture"
    result = ask_sales_analyst(days=30, brand_id=brand)
    print("--- Brief JSON ---")
    pprint.pprint(result["bi_json"])
    print("--- Narrated briefing ---")
    print(result["answer"])
