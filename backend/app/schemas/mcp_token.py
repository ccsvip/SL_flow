from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class MCPTokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class MCPTokenOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    token_prefix: str
    last_used_at: Optional[datetime] = None
    created_at: datetime
    revoked_at: Optional[datetime] = None


class MCPTokenCreated(MCPTokenOut):
    # Plaintext token, returned exactly once at creation time.
    token: str
