from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, DateTime, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class DailyQuote(Base):
    """One quote per day, fetched from the external daily-quote API.

    The daily write also keeps the (free-tier) Supabase database active,
    so the project is not paused for inactivity.
    """

    __tablename__ = "daily_quotes"

    id: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    quote_date: Mapped[date] = mapped_column(
        Date, nullable=False, unique=True, index=True
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
