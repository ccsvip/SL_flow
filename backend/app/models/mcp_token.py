from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models._mixins import TimestampMixin


class MCPToken(Base, TimestampMixin):
    """A personal access token for the MCP (agent) endpoint.

    Only the SHA-256 hash of the token is stored; the plaintext
    (``slf_`` + random) is shown to the user exactly once at creation
    time. ``token_prefix`` keeps the first characters so the settings
    page can identify a token without revealing it. Revoking sets
    ``revoked_at`` instead of deleting the row, so the history of
    issued tokens stays auditable.
    """

    __tablename__ = "mcp_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    token_hash: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Hard expiry, set for OAuth-issued access tokens (personal tokens
    # created in Settings leave this NULL = no expiry, revoke manually).
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user = relationship("User", foreign_keys=[user_id], lazy="joined")
