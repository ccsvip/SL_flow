"""daily quotes table (top marquee text + Supabase keepalive)

Revision ID: 0014_daily_quotes
Revises: 0013_oauth
Create Date: 2026-12-14
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014_daily_quotes"
down_revision: Union[str, None] = "0013_oauth"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "daily_quotes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("quote_date", sa.Date, nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("quote_date", name="uq_daily_quotes_quote_date"),
    )
    op.create_index(
        "ix_daily_quotes_quote_date", "daily_quotes", ["quote_date"]
    )


def downgrade() -> None:
    op.drop_index("ix_daily_quotes_quote_date", table_name="daily_quotes")
    op.drop_table("daily_quotes")
