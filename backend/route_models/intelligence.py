"""HTTP adapters for the sales analyst and daily monitoring agents. Same error
contract as route_models/agent.py: a bad request is 422, store/LLM unavailability
is 503, and stage timings always ride along. Review insights live with the
reviews agent instead, at POST /api/reviews/insights.
"""

import time
from datetime import date

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator

from backend import db
from backend.agents.sales_agent.sales_agent import ask_sales_analyst
from backend.agents.monitoring_agent.agent import daily_summary


class _DateQuery(BaseModel):
    """Shared validators: ISO dates only; days bounded like the other routes."""

    @field_validator("date_from", "date_to", mode="before", check_fields=False)
    @classmethod
    def iso_date(cls, v):
        if v in (None, ""):
            return None
        try:
            return date.fromisoformat(str(v)).isoformat()
        except ValueError:
            raise ValueError(f"invalid ISO date {v!r}") from None


class SalesBriefRequest(_DateQuery):
    days: int = Field(30, ge=1, le=365)
    date_from: str | None = None
    date_to: str | None = None
    top_n: int = Field(8, ge=1, le=25)
    narrate: bool = True


def _brand(brand: str | None) -> str:
    return brand or db.active_brand() or db.default_brand()


def _run(facts_only: bool, fn, *args, **kwargs) -> dict:
    """One failure translation for both: StoreError → 503, provider/auth/
    model faults → 503, client-side value mistakes (bad dates, empty output) →
    422. `facts_only` marks the no-LLM routes, where any ValueError is the
    caller's fault."""
    started = time.perf_counter()
    try:
        result = fn(*args, **kwargs)
    except db.StoreError as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        if facts_only or "ISO date" in str(exc):
            raise HTTPException(422, str(exc)) from exc
        raise HTTPException(503, f"AI unavailable: {exc}") from exc
    except Exception as exc:  # provider unreachable, auth rejected, model down
        raise HTTPException(503, f"AI unavailable: {exc}")
    result["timings"] = {"total_ms": round((time.perf_counter() - started) * 1000)}
    return result


def sales_brief(req: SalesBriefRequest, brand: str | None = None) -> dict:
    return _run(False, ask_sales_analyst, days=req.days, brand_id=_brand(brand),
                date_from=req.date_from, date_to=req.date_to,
                top_n=req.top_n, run_llm=req.narrate)


def sales_facts(days: int = 30, brand: str | None = None,
                date_from: str | None = None, date_to: str | None = None) -> dict:
    """Deterministic brief only — no LLM anywhere, instant and free."""
    from backend.agents.sales_agent.sales_intelligence import build_brief
    return _run(True, build_brief, days=days, brand_id=_brand(brand),
                date_from=date_from, date_to=date_to)


def monitoring(day: str | None = None, brand: str | None = None,
               narrate: bool = True) -> dict:
    if day:
        try:
            day = date.fromisoformat(day).isoformat()
        except ValueError:
            raise HTTPException(422, f"invalid ISO date {day!r}")
    return _run(not narrate, daily_summary, day=day, brand_id=_brand(brand),
                run_llm=narrate)
