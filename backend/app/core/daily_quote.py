"""Daily quote fetch + storage.

Every day at 08:00 Asia/Shanghai the scheduler fetches one line of text
from the external quote API and upserts it into `daily_quotes` keyed by
the Shanghai calendar date. The frontend marquee reads the latest row
through GET /api/daily-quote. The daily write doubles as a keepalive
for the free-tier Supabase database so it is not paused for inactivity.
"""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from app.core.db import AsyncSessionLocal
from app.models.daily_quote import DailyQuote

logger = logging.getLogger("slflow.daily_quote")

QUOTE_API_URL = "https://api.zxki.cn/api/tgrj"
SHANGHAI = ZoneInfo("Asia/Shanghai")


async def fetch_and_store_daily_quote() -> bool:
    """Fetch today's quote and upsert it. Returns True on success.

    Failures are logged and swallowed: the marquee simply keeps showing
    the previous day's quote.
    """
    today = datetime.now(SHANGHAI).date()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(QUOTE_API_URL)
            resp.raise_for_status()
            content = resp.text.strip()
    except Exception:
        logger.exception("[daily-quote] fetch failed")
        return False
    if not content:
        logger.warning("[daily-quote] empty response, skipping")
        return False

    try:
        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(
                    select(DailyQuote).where(DailyQuote.quote_date == today)
                )
            ).scalar_one_or_none()
            now = datetime.now(SHANGHAI)
            if row is None:
                db.add(
                    DailyQuote(
                        content=content, quote_date=today, fetched_at=now
                    )
                )
            else:
                row.content = content
                row.fetched_at = now
            await db.commit()
    except Exception:
        logger.exception("[daily-quote] store failed")
        return False
    logger.info("[daily-quote] stored quote for %s", today)
    return True


async def ensure_today_quote() -> None:
    """Startup catch-up: fetch now if today has no quote yet."""
    today = datetime.now(SHANGHAI).date()
    try:
        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(
                    select(DailyQuote.id).where(
                        DailyQuote.quote_date == today
                    )
                )
            ).scalar_one_or_none()
    except Exception:
        logger.exception("[daily-quote] startup check failed")
        return
    if row is None:
        await fetch_and_store_daily_quote()
