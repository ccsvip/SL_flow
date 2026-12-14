"""OAuth 2.1 authorization server for the MCP endpoint.

Lets MCP clients (Claude.ai, Claude Code, Cursor, ...) discover the
authorization server from the MCP endpoint's 401 challenge, register
dynamically (RFC 7591), and run an authorization-code + PKCE flow
against a browser login page. Issued access tokens are ordinary
mcp_tokens rows (named "OAuth: <client>"), so they show up in the
settings page and can be revoked there like personal tokens; the
personal-token flow keeps working unchanged alongside OAuth.

Security posture:
- redirect URIs must match a registered value exactly; registration
  only accepts https URIs (http allowed for localhost loopback).
- PKCE S256 is mandatory; codes are single-use, 10 minute lifetime.
- Codes, refresh tokens and client secrets are stored only as
  SHA-256 hashes and compared with hmac.compare_digest.
- Refresh tokens rotate on every use; the previous access token is
  revoked at the same time.
- The authorize login form shares the main login lockout budget
  (app/core/login_guard.py).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DBSession
from app.core.audit import record_audit
from app.core.login_guard import (
    clear_failures,
    lockout_remaining,
    login_key,
    register_failure,
)
from app.core.origin import request_origin
from app.core.security import verify_password
from app.models.audit_log import AuditAction, AuditTargetType
from app.models.mcp_token import MCPToken
from app.models.oauth import OAuthClient, OAuthCode, OAuthRefreshToken
from app.models.user import User

logger = logging.getLogger("slflow.oauth")

router = APIRouter(tags=["oauth"])

SCOPE = "mcp"
SUPPORTED_SCOPES = ["mcp", "offline_access"]
CODE_TTL = timedelta(minutes=10)
REFRESH_TTL = timedelta(days=30)
ACCESS_TOKEN_TTL_SECONDS = 60 * 60  # 1 hour; clients refresh with the 30-day refresh token
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _valid_redirect_uri(uri: Any) -> bool:
    if not isinstance(uri, str) or not uri or len(uri) > 2048:
        return False
    try:
        parsed = urlparse(uri)
    except ValueError:
        return False
    if parsed.fragment or not parsed.hostname:
        return False
    if parsed.scheme == "https":
        return True
    if parsed.scheme == "http" and parsed.hostname in _LOOPBACK_HOSTS:
        return True
    return False


def _pkce_matches(code_verifier: str, code_challenge: str) -> bool:
    digest = hashlib.sha256(code_verifier.encode()).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return hmac.compare_digest(computed, code_challenge)


def _oauth_error(
    error: str, description: str, status_code: int = 400
) -> JSONResponse:
    return JSONResponse(
        {"error": error, "error_description": description},
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


async def _get_client(db: AsyncSession, client_id: Optional[str]) -> Optional[OAuthClient]:
    if not client_id:
        return None
    return (
        await db.execute(
            select(OAuthClient).where(OAuthClient.client_id == client_id)
        )
    ).scalar_one_or_none()


def _redirect_with_params(redirect_uri: str, params: dict[str, str]) -> RedirectResponse:
    separator = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(
        url=f"{redirect_uri}{separator}{urlencode(params)}", status_code=302
    )


def _error_redirect(
    redirect_uri: str, error: str, description: str, state: Optional[str]
) -> RedirectResponse:
    params = {"error": error, "error_description": description}
    if state:
        params["state"] = state
    return _redirect_with_params(redirect_uri, params)


_PAGE_CSS = """
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",
"Microsoft YaHei",sans-serif;background:#f5f6f8;margin:0;padding:24px;
display:flex;justify-content:center}
.card{background:#fff;border-radius:12px;box-shadow:0 4px 24px rgba(0,0,0,.08);
max-width:420px;width:100%;padding:32px;margin-top:6vh}
h1{font-size:20px;margin:0 0 8px;color:#1f2329}
.sub{color:#646a73;font-size:14px;line-height:1.6;margin:0 0 20px}
label{display:block;font-size:14px;color:#1f2329;margin:14px 0 6px}
input[type=text],input[type=password]{width:100%;box-sizing:border-box;
padding:10px 12px;border:1px solid #d9dce1;border-radius:8px;font-size:15px}
.err{background:#fff1f0;border:1px solid #ffccc7;color:#cf1322;
border-radius:8px;padding:10px 12px;font-size:14px;margin-bottom:8px}
.actions{display:flex;gap:12px;margin-top:24px}
button{flex:1;padding:11px;border-radius:8px;font-size:15px;cursor:pointer;
border:1px solid #d9dce1;background:#fff;color:#1f2329}
button.primary{background:#1677ff;border-color:#1677ff;color:#fff}
.client{font-weight:600;color:#1677ff}
"""

_SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
    # form-action must allow https: generally: it also governs the
    # redirect chain after submit, and the authorization response
    # redirects to the client's registered https callback, which varies
    # per client, and desktop clients use an http loopback callback
    # (127.0.0.1/localhost), which https: alone still blocks. Naming
    # only this origin blocked that redirect in the browser even
    # though the server answered 302. The script/connect
    # allowances are for Cloudflare's analytics beacon, which Cloudflare
    # injects into HTML responses on this domain.
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; "
        "script-src https://static.cloudflareinsights.com; "
        "connect-src https://cloudflareinsights.com; "
        "form-action https: http://127.0.0.1:* http://localhost:*; base-uri 'none'"
    ),
}


def _html_page(body: str, status_code: int = 200) -> HTMLResponse:
    page = (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>SL Flow 授权</title>"
        f"<style>{_PAGE_CSS}</style></head><body>{body}</body></html>"
    )
    return HTMLResponse(page, status_code=status_code, headers=_SECURITY_HEADERS)


def _error_page(message: str, status_code: int = 400) -> HTMLResponse:
    body = (
        "<div class=\"card\"><h1>授权请求无效</h1>"
        f"<p class=\"sub\">{html.escape(message)}</p></div>"
    )
    return _html_page(body, status_code=status_code)


def _authorize_page(
    *,
    client_name: str,
    params: dict[str, str],
    error: Optional[str] = None,
    status_code: int = 200,
) -> HTMLResponse:
    hidden = "".join(
        f'<input type="hidden" name="{html.escape(k, quote=True)}" '
        f'value="{html.escape(v, quote=True)}">'
        for k, v in params.items()
        if v
    )
    error_block = (
        f'<div class="err">{html.escape(error)}</div>' if error else ""
    )
    body = f"""
<div class="card">
  <h1>授权访问 SL Flow</h1>
  <p class="sub"><span class="client">{html.escape(client_name)}</span>
  请求以你的账号身份调用 SL Flow 的 MCP 工具（项目、需求、任务、缺陷、
  备忘录等）。登录并确认后，该应用将获得访问令牌；你可随时在
  SL Flow 设置页吊销。</p>
  {error_block}
  <form method="post" action="/oauth/authorize">
    {hidden}
    <label for="username">用户名</label>
    <input type="text" id="username" name="username" autocomplete="username" required>
    <label for="password">密码</label>
    <input type="password" id="password" name="password" autocomplete="current-password" required>
    <div class="actions">
      <button type="submit" name="action" value="deny" formnovalidate>拒绝</button>
      <button type="submit" name="action" value="approve" class="primary">登录并授权</button>
    </div>
  </form>
</div>"""
    return _html_page(body, status_code=status_code)


# --------------------------------------------------------------------------
# Discovery metadata
# --------------------------------------------------------------------------

@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/api/mcp")
async def protected_resource_metadata(request: Request) -> JSONResponse:
    origin = request_origin(request)
    return JSONResponse(
        {
            "resource": f"{origin}/api/mcp",
            "authorization_servers": [origin],
            "bearer_methods_supported": ["header"],
            "scopes_supported": SUPPORTED_SCOPES,
        }
    )


@router.get("/.well-known/oauth-authorization-server")
async def authorization_server_metadata(request: Request) -> JSONResponse:
    origin = request_origin(request)
    return JSONResponse(
        {
            "issuer": origin,
            "authorization_endpoint": f"{origin}/oauth/authorize",
            "token_endpoint": f"{origin}/oauth/token",
            "registration_endpoint": f"{origin}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
            "scopes_supported": SUPPORTED_SCOPES,
        }
    )


# --------------------------------------------------------------------------
# Dynamic client registration (RFC 7591)
# --------------------------------------------------------------------------

@router.post("/oauth/register")
async def register_client(request: Request, db: DBSession) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return _oauth_error("invalid_client_metadata", "请求体必须是 JSON")
    if not isinstance(body, dict):
        return _oauth_error("invalid_client_metadata", "请求体必须是 JSON 对象")

    redirect_uris = body.get("redirect_uris")
    if (
        not isinstance(redirect_uris, list)
        or not redirect_uris
        or len(redirect_uris) > 10
        or not all(_valid_redirect_uri(uri) for uri in redirect_uris)
    ):
        return _oauth_error(
            "invalid_client_metadata",
            "redirect_uris 必须是非空数组，且每条为 https 地址"
            "（http 仅允许 localhost/127.0.0.1），不得带 fragment",
        )

    auth_method = body.get("token_endpoint_auth_method") or "none"
    if auth_method not in ("none", "client_secret_post"):
        return _oauth_error(
            "invalid_client_metadata",
            "token_endpoint_auth_method 仅支持 none 或 client_secret_post",
        )

    grant_types = body.get("grant_types")
    if grant_types is not None and (
        not isinstance(grant_types, list)
        or "authorization_code" not in grant_types
    ):
        return _oauth_error(
            "invalid_client_metadata", "grant_types 必须包含 authorization_code"
        )
    response_types = body.get("response_types")
    if response_types is not None and (
        not isinstance(response_types, list) or "code" not in response_types
    ):
        return _oauth_error(
            "invalid_client_metadata", "response_types 必须包含 code"
        )

    client_name = str(body.get("client_name") or "MCP Client")[:128]
    client_id = "slfc_" + secrets.token_urlsafe(24)
    client_secret: Optional[str] = None
    client_secret_hash: Optional[str] = None
    if auth_method == "client_secret_post":
        client_secret = secrets.token_urlsafe(32)
        client_secret_hash = _sha256_hex(client_secret)

    db.add(
        OAuthClient(
            client_id=client_id,
            client_secret_hash=client_secret_hash,
            client_name=client_name,
            redirect_uris=json.dumps(redirect_uris),
        )
    )
    await db.commit()

    payload: dict[str, Any] = {
        "client_id": client_id,
        "client_name": client_name,
        "redirect_uris": redirect_uris,
        "token_endpoint_auth_method": auth_method,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }
    if client_secret is not None:
        payload["client_secret"] = client_secret
    return JSONResponse(payload, status_code=201, headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------
# Authorization endpoint
# --------------------------------------------------------------------------

async def _validate_authorize_params(
    db: AsyncSession, params: dict[str, str]
) -> tuple[Optional[OAuthClient], Optional[Response]]:
    """Validate authorize parameters.

    Returns (client, None) on success or (None, error_response).
    Untrusted redirect URIs get a plain 400 page (never a redirect);
    other errors redirect back to the registered redirect_uri.
    """
    client = await _get_client(db, params.get("client_id"))
    if client is None:
        return None, _error_page("client_id 无效或未注册。")
    redirect_uri = params.get("redirect_uri") or ""
    if redirect_uri not in client.redirect_uri_list:
        return None, _error_page("redirect_uri 与注册值不匹配。")

    state = params.get("state")
    if params.get("response_type") != "code":
        return None, _error_redirect(
            redirect_uri,
            "unsupported_response_type",
            "response_type 仅支持 code",
            state,
        )
    if not params.get("code_challenge"):
        return None, _error_redirect(
            redirect_uri, "invalid_request", "缺少 code_challenge（PKCE 必填）", state
        )
    # A missing method means "plain" per RFC 7636; only S256 is accepted.
    if (params.get("code_challenge_method") or "plain") != "S256":
        return None, _error_redirect(
            redirect_uri,
            "invalid_request",
            "code_challenge_method 仅支持 S256",
            state,
        )
    scope = params.get("scope")
    # Accept "mcp" and/or "offline_access" (some clients, e.g. Amazon
    # Quick, request offline_access to get a refresh token). Unknown
    # scopes are rejected only when none of the supported ones appear.
    if scope and not (set(scope.split()) & set(SUPPORTED_SCOPES)):
        return None, _error_redirect(
            redirect_uri,
            "invalid_scope",
            f"scope 仅支持 {' '.join(SUPPORTED_SCOPES)}",
            state,
        )
    return client, None


def _authorize_params(source: Any) -> dict[str, str]:
    keys = (
        "response_type",
        "client_id",
        "redirect_uri",
        "code_challenge",
        "code_challenge_method",
        "state",
        "scope",
    )
    return {key: str(source.get(key) or "") for key in keys}


@router.get("/oauth/authorize")
async def authorize_get(request: Request, db: DBSession) -> Response:
    params = _authorize_params(request.query_params)
    client, error = await _validate_authorize_params(db, params)
    if error is not None:
        return error
    assert client is not None
    return _authorize_page(client_name=client.client_name, params=params)


@router.post("/oauth/authorize")
async def authorize_post(request: Request, db: DBSession) -> Response:
    form = await request.form()
    params = _authorize_params(form)
    client, error = await _validate_authorize_params(db, params)
    if error is not None:
        return error
    assert client is not None
    redirect_uri = params["redirect_uri"]
    state = params.get("state") or None

    if form.get("action") != "approve":
        return _error_redirect(
            redirect_uri, "access_denied", "用户拒绝了授权", state
        )

    username = str(form.get("username") or "")
    password = str(form.get("password") or "")
    key = login_key(username, request)
    remaining = lockout_remaining(key)
    if remaining > 0:
        await record_audit(
            db,
            actor=None,
            action=AuditAction.login_failed,
            target_type=AuditTargetType.auth,
            target_label=f"username={username} (locked out, oauth:{client.client_name})",
            request=request,
            status_code=429,
        )
        return _authorize_page(
            client_name=client.client_name,
            params=params,
            error=f"登录失败次数过多，请约 {int(remaining // 60) + 1} 分钟后再试。",
            status_code=429,
        )

    user = (
        await db.execute(select(User).where(User.username == username))
    ).scalar_one_or_none()
    if not user or not verify_password(password, user.hashed_password):
        register_failure(key)
        await record_audit(
            db,
            actor=user,
            action=AuditAction.login_failed,
            target_type=AuditTargetType.auth,
            target_label=f"username={username} (oauth:{client.client_name})",
            request=request,
            status_code=401,
        )
        return _authorize_page(
            client_name=client.client_name,
            params=params,
            error="用户名或密码不正确。",
            status_code=401,
        )
    if not user.is_active:
        await record_audit(
            db,
            actor=user,
            action=AuditAction.login_failed,
            target_type=AuditTargetType.auth,
            target_label=f"username={username} (disabled, oauth:{client.client_name})",
            request=request,
            status_code=403,
        )
        return _authorize_page(
            client_name=client.client_name,
            params=params,
            error="账号已被禁用，请联系管理员。",
            status_code=403,
        )

    clear_failures(key)
    code = secrets.token_urlsafe(32)
    now = _now()
    db.add(
        OAuthCode(
            code_hash=_sha256_hex(code),
            client_id=client.client_id,
            user_id=user.id,
            redirect_uri=redirect_uri,
            code_challenge=params["code_challenge"],
            scope=SCOPE,
            expires_at=now + CODE_TTL,
            created_at=now,
        )
    )
    await db.commit()
    await record_audit(
        db,
        actor=user,
        action=AuditAction.login,
        target_type=AuditTargetType.auth,
        target_id=user.id,
        target_label=f"{user.username} via OAuth ({client.client_name})",
        request=request,
        status_code=200,
    )
    redirect_params = {"code": code}
    if state:
        redirect_params["state"] = state
    return _redirect_with_params(redirect_uri, redirect_params)


# --------------------------------------------------------------------------
# Token endpoint
# --------------------------------------------------------------------------

async def _issue_token_pair(
    db: AsyncSession, *, client: OAuthClient, user_id: int
) -> dict[str, Any]:
    access_token = "slf_" + secrets.token_urlsafe(32)
    access_row = MCPToken(
        user_id=user_id,
        name=f"OAuth: {client.client_name}"[:64],
        token_hash=_sha256_hex(access_token),
        token_prefix=access_token[:12],
        expires_at=_now() + timedelta(seconds=ACCESS_TOKEN_TTL_SECONDS),
    )
    db.add(access_row)
    await db.flush()  # assign access_row.id for the refresh binding

    refresh_token = "slfr_" + secrets.token_urlsafe(32)
    now = _now()
    db.add(
        OAuthRefreshToken(
            token_hash=_sha256_hex(refresh_token),
            client_id=client.client_id,
            user_id=user_id,
            access_token_id=access_row.id,
            expires_at=now + REFRESH_TTL,
            created_at=now,
        )
    )
    await db.commit()
    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": ACCESS_TOKEN_TTL_SECONDS,
        "refresh_token": refresh_token,
        "scope": SCOPE,
    }


def _client_credentials(request: Request, form: Any) -> tuple[Optional[str], Optional[str]]:
    """client_id/secret from form body, or HTTP Basic if presented."""
    client_id = form.get("client_id")
    client_secret = form.get("client_secret")
    if not client_id:
        header = request.headers.get("authorization") or ""
        scheme, _, encoded = header.partition(" ")
        if scheme.lower() == "basic" and encoded:
            try:
                decoded = base64.b64decode(encoded).decode()
                client_id, _, client_secret = decoded.partition(":")
            except Exception:
                pass
    return (
        str(client_id) if client_id else None,
        str(client_secret) if client_secret else None,
    )


async def _authenticate_client(
    db: AsyncSession, request: Request, form: Any
) -> tuple[Optional[OAuthClient], Optional[JSONResponse]]:
    client_id, client_secret = _client_credentials(request, form)
    client = await _get_client(db, client_id)
    if client is None:
        return None, _oauth_error("invalid_client", "client_id 无效", 401)
    if client.client_secret_hash is not None:
        if not client_secret or not hmac.compare_digest(
            _sha256_hex(client_secret), client.client_secret_hash
        ):
            return None, _oauth_error("invalid_client", "client_secret 不正确", 401)
    return client, None


@router.post("/oauth/token")
async def token_endpoint(request: Request, db: DBSession) -> JSONResponse:
    form = await request.form()
    grant_type = str(form.get("grant_type") or "")

    client, error = await _authenticate_client(db, request, form)
    if error is not None:
        return error
    assert client is not None

    if grant_type == "authorization_code":
        code = str(form.get("code") or "")
        if not code:
            return _oauth_error("invalid_request", "缺少 code")
        row = (
            await db.execute(
                select(OAuthCode).where(OAuthCode.code_hash == _sha256_hex(code))
            )
        ).scalar_one_or_none()
        if (
            row is None
            or row.used_at is not None
            or _aware(row.expires_at) < _now()
            or row.client_id != client.client_id
        ):
            return _oauth_error(
                "invalid_grant", "授权码无效、已使用或已过期"
            )
        if str(form.get("redirect_uri") or "") != row.redirect_uri:
            return _oauth_error(
                "invalid_grant", "redirect_uri 与授权时不一致"
            )
        code_verifier = str(form.get("code_verifier") or "")
        if not code_verifier or not _pkce_matches(code_verifier, row.code_challenge):
            return _oauth_error("invalid_grant", "PKCE code_verifier 校验失败")

        row.used_at = _now()
        await db.commit()
        payload = await _issue_token_pair(db, client=client, user_id=row.user_id)
        return JSONResponse(
            payload, headers={"Cache-Control": "no-store", "Pragma": "no-cache"}
        )

    if grant_type == "refresh_token":
        refresh_token = str(form.get("refresh_token") or "")
        if not refresh_token:
            return _oauth_error("invalid_request", "缺少 refresh_token")
        row = (
            await db.execute(
                select(OAuthRefreshToken).where(
                    OAuthRefreshToken.token_hash == _sha256_hex(refresh_token)
                )
            )
        ).scalar_one_or_none()
        if (
            row is None
            or row.revoked_at is not None
            or _aware(row.expires_at) < _now()
            or row.client_id != client.client_id
        ):
            return _oauth_error(
                "invalid_grant", "refresh_token 无效、已吊销或已过期"
            )

        # Rotate: revoke the old refresh token and its access token.
        now = _now()
        row.revoked_at = now
        access_row = await db.get(MCPToken, row.access_token_id)
        if access_row is not None and access_row.revoked_at is None:
            access_row.revoked_at = now
        await db.commit()
        payload = await _issue_token_pair(db, client=client, user_id=row.user_id)
        return JSONResponse(
            payload, headers={"Cache-Control": "no-store", "Pragma": "no-cache"}
        )

    return _oauth_error(
        "unsupported_grant_type",
        "grant_type 仅支持 authorization_code 或 refresh_token",
    )
