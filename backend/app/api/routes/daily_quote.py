from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import CurrentUser, DBSession
from app.models.daily_quote import DailyQuote

router = APIRouter(prefix="/daily-quote", tags=["daily-quote"])


class DailyQuoteOut(BaseModel):
    content: Optional[str] = None
    quote_date: Optional[date] = None
    fetched_at: Optional[datetime] = None


@router.get("", response_model=DailyQuoteOut)
async def get_latest_daily_quote(
    db: DBSession, user: CurrentUser
) -> DailyQuoteOut:
    """Return the most recent daily quote for the top marquee."""
    row = (
        await db.execute(
            select(DailyQuote).order_by(DailyQuote.quote_date.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return DailyQuoteOut()
    return DailyQuoteOut(
        content=row.content,
        quote_date=row.quote_date,
        fetched_at=row.fetched_at,
    )
