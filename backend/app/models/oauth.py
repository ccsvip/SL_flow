from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models._mixins import TimestampMixin


class OAuthClient(Base, TimestampMixin):
    """A dynamically registered OAuth client (RFC 7591).

    Public clients (token_endpoint_auth_method=none, the MCP norm)
    have no secret and rely on PKCE; confidential clients store only
    the SHA-256 hash of their client_secret.
    """

    __tablename__ = "oauth_clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    client_secret_hash: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    client_name: Mapped[str] = mapped_column(String(128), nullable=False)
    # JSON-encoded list of exact redirect URIs.
    redirect_uris: Mapped[str] = mapped_column(Text, nullable=False)

    @property
    def redirect_uri_list(self) -> list[str]:
        try:
            value = json.loads(self.redirect_uris)
        except (TypeError, ValueError):
            return []
        return value if isinstance(value, list) else []


class OAuthCode(Base):
    """A single-use authorization code (10 minute lifetime).

    Only the SHA-256 hash of the code is stored. The PKCE challenge
    is kept verbatim (it is not a secret) and checked against the
    code_verifier at token time.
    """

    __tablename__ = "oauth_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    client_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    redirect_uri: Mapped[str] = mapped_column(Text, nullable=False)
    code_challenge: Mapped[str] = mapped_column(String(128), nullable=False)
    scope: Mapped[str] = mapped_column(String(64), default="mcp", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    user = relationship("User", foreign_keys=[user_id], lazy="joined")


class OAuthRefreshToken(Base):
    """A rotating refresh token bound to one issued access token.

    Only the SHA-256 hash is stored. On refresh, the old refresh
    token and its access token (an mcp_tokens row) are both revoked
    and a fresh pair is issued.
    """

    __tablename__ = "oauth_refresh_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    client_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    access_token_id: Mapped[int] = mapped_column(
        ForeignKey("mcp_tokens.id", ondelete="CASCADE"), nullable=False, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    user = relationship("User", foreign_keys=[user_id], lazy="joined")
