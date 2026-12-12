from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DBSession
from app.models.mcp_token import MCPToken
from app.schemas.mcp_token import MCPTokenCreate, MCPTokenCreated, MCPTokenOut

router = APIRouter(prefix="/mcp-tokens", tags=["mcp-tokens"])

MAX_ACTIVE_TOKENS_PER_USER = 10


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@router.get("", response_model=list[MCPTokenOut])
async def list_mcp_tokens(db: DBSession, user: CurrentUser) -> list[MCPTokenOut]:
    rows = (
        (
            await db.execute(
                select(MCPToken)
                .where(MCPToken.user_id == user.id, MCPToken.revoked_at.is_(None))
                .order_by(MCPToken.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [MCPTokenOut.model_validate(r) for r in rows]


async def _get_owned_active_token(
    db: DBSession, token_id: int, user_id: int
) -> MCPToken:
    row = (
        await db.execute(
            select(MCPToken).where(
                MCPToken.id == token_id,
                MCPToken.user_id == user_id,
                MCPToken.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="MCP Token not found")
    return row


def _issue_token(user_id: int, name: str) -> tuple[str, MCPToken]:
    token = "slf_" + secrets.token_urlsafe(32)
    row = MCPToken(
        user_id=user_id,
        name=name,
        token_hash=hash_token(token),
        token_prefix=token[:12],
    )
    return token, row


@router.post("", response_model=MCPTokenCreated, status_code=status.HTTP_201_CREATED)
async def create_mcp_token(
    payload: MCPTokenCreate, db: DBSession, user: CurrentUser
) -> MCPTokenCreated:
    active = (
        await db.execute(
            select(func.count(MCPToken.id)).where(
                MCPToken.user_id == user.id, MCPToken.revoked_at.is_(None)
            )
        )
    ).scalar_one()
    if active >= MAX_ACTIVE_TOKENS_PER_USER:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"每个用户最多保留 {MAX_ACTIVE_TOKENS_PER_USER} 个未吊销的 "
                "MCP Token，请先吊销不用的 Token"
            ),
        )
    token, row = _issue_token(user.id, payload.name.strip())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    out = MCPTokenOut.model_validate(row)
    return MCPTokenCreated(**out.model_dump(), token=token)


@router.delete(
    "/{token_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    response_model=None,
)
async def revoke_mcp_token(token_id: int, db: DBSession, user: CurrentUser):
    row = await _get_owned_active_token(db, token_id, user.id)
    row.revoked_at = datetime.now(timezone.utc)
    await db.commit()


@router.post("/{token_id}/reset", response_model=MCPTokenCreated)
async def reset_mcp_token(
    token_id: int, db: DBSession, user: CurrentUser
) -> MCPTokenCreated:
    """Revoke the old token and issue a new one with the same name.

    The old token stops working immediately; the new plaintext is
    returned exactly once, same as creation.
    """
    old = await _get_owned_active_token(db, token_id, user.id)
    old.revoked_at = datetime.now(timezone.utc)
    token, row = _issue_token(user.id, old.name)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    out = MCPTokenOut.model_validate(row)
    return MCPTokenCreated(**out.model_dump(), token=token)
