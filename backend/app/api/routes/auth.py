from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from typing import Annotated

from fastapi import Depends

from app.api.deps import CurrentUser, DBSession
from app.core.audit import record_audit
from app.core.security import create_access_token, hash_password, verify_password
from app.models.audit_log import AuditAction, AuditTargetType
from app.models.user import User
from app.schemas.user import LoginRequest, PasswordChange, Token, UserMe, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])

# --- Login brute-force guard -------------------------------------------------
# In-memory lockout keyed by (username, client IP). The backend runs as a
# single Uvicorn worker (see entrypoint.sh), so process-local state is
# sufficient; if the deployment ever scales to multiple workers/replicas,
# move this to Redis. Successful logins clear the counter.
_failed_logins: dict[tuple[str, str], tuple[int, float]] = {}


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _lockout_remaining(key: tuple[str, str]) -> float:
    entry = _failed_logins.get(key)
    if not entry:
        return 0.0
    _, locked_until = entry
    return max(0.0, locked_until - time.monotonic())


def _register_failure(key: tuple[str, str]) -> None:
    from app.core.config import settings

    count, _ = _failed_logins.get(key, (0, 0.0))
    count += 1
    locked_until = 0.0
    if count >= settings.LOGIN_MAX_FAILED_ATTEMPTS:
        locked_until = time.monotonic() + settings.LOGIN_LOCKOUT_MINUTES * 60
    _failed_logins[key] = (count, locked_until)


def _clear_failures(key: tuple[str, str]) -> None:
    _failed_logins.pop(key, None)


async def _login_flow(
    db: DBSession,
    request: Request,
    username: str,
    password: str,
) -> Token:
    key = (username.strip().lower(), _client_ip(request))
    remaining = _lockout_remaining(key)
    if remaining > 0:
        await record_audit(
            db,
            actor=None,
            action=AuditAction.login_failed,
            target_type=AuditTargetType.auth,
            target_label=f"username={username} (locked out)",
            request=request,
            status_code=429,
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many failed login attempts. Try again in {int(remaining // 60) + 1} minute(s).",
        )
    user = (
        await db.execute(select(User).where(User.username == username))
    ).scalar_one_or_none()
    if not user or not verify_password(password, user.hashed_password):
        _register_failure(key)
        await record_audit(
            db,
            actor=user,  # may be None
            action=AuditAction.login_failed,
            target_type=AuditTargetType.auth,
            target_label=f"username={username}",
            request=request,
            status_code=401,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
        )
    if not user.is_active:
        await record_audit(
            db,
            actor=user,
            action=AuditAction.login_failed,
            target_type=AuditTargetType.auth,
            target_label=f"username={username} (disabled)",
            request=request,
            status_code=403,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account disabled")
    _clear_failures(key)
    token = create_access_token(user.id, extra={"role": user.role.value})
    await record_audit(
        db,
        actor=user,
        action=AuditAction.login,
        target_type=AuditTargetType.auth,
        target_id=user.id,
        target_label=user.username,
        request=request,
        status_code=200,
    )
    return Token(access_token=token, user=UserOut.model_validate(user))


@router.post("/login", response_model=Token)
async def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: DBSession,
    request: Request,
) -> Token:
    """OAuth2-form login (used by Swagger). Body fields: username, password."""
    return await _login_flow(db, request, form_data.username, form_data.password)


@router.post("/login-json", response_model=Token)
async def login_json(payload: LoginRequest, db: DBSession, request: Request) -> Token:
    return await _login_flow(db, request, payload.username, payload.password)


@router.get("/me", response_model=UserMe)
async def me(user: CurrentUser) -> UserMe:
    return UserMe.model_validate(user)


@router.post(
    "/change-password",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    response_model=None,
)
async def change_password(
    payload: PasswordChange, user: CurrentUser, db: DBSession, request: Request
):
    if not verify_password(payload.current_password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if payload.current_password == payload.new_password:
        raise HTTPException(status_code=400, detail="New password must differ from the current one")
    user.hashed_password = hash_password(payload.new_password)
    await db.commit()
    await record_audit(
        db,
        actor=user,
        action=AuditAction.password_change,
        target_type=AuditTargetType.user,
        target_id=user.id,
        target_label=user.username,
        request=request,
        status_code=204,
    )
