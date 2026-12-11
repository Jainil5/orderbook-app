
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator

from backend import db
from backend.route_models import analytics
from backend.agents.analyst_agent.analyst_agent import ask_business_analyst


class AgentQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=600)
    timezone: str | None = None
    top_n: int = Field(10, ge=1, le=50)

    @field_validator("question")
    @classmethod
    def question_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("question must not be blank")
        return v.strip()

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown timezone {v!r}") from None
        return v


def ask(req: AgentQuestion) -> dict:
    """Run the pipeline and translate its failures into HTTP statuses.

    A bad question, an unresolvable period and a plan the classifier mangles all
    arrive as ValueError, so they report as 422 rather than a server fault.
    Stage timings ride along so a viewer can see where the time went.
    """
    started = time.perf_counter()
    try:
        result = ask_business_analyst(
            question=req.question,
            brand_id=db.active_brand() or db.default_brand(),
            timezone=req.timezone,
            top_n=req.top_n,
        )
    except db.StoreError as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception as exc:  # provider unreachable, auth rejected, model down
        raise HTTPException(503, f"AI unavailable: {exc}")
    result["timings"] = {"total_ms": round((time.perf_counter() - started) * 1000)}
    return result


def facts(days: int = 30) -> dict:
    """The deterministic analytics query on its own — no LLM anywhere.

    This is the same pandas snapshot the chat and summary prompts are built
    from, returned raw so a workbench can show the actual computed result of a
    query instantly and for free.
    """
    started = time.perf_counter()
    snapshot = analytics.snapshot(days=days)
    snapshot["timings"] = {"total_ms": round((time.perf_counter() - started) * 1000)}
    return snapshot
