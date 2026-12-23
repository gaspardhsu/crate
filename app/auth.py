"""Optional password access lock for NAS / shared deployments.

Enabled ONLY when the `APP_ACCESS_PASSWORD` environment variable is non-empty.
When unset (the default for local dev and standalone desktop apps), all requests
pass through without authentication.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from typing import Optional

from fastapi import Request, Response

AUTH_COOKIE_NAME = "vinyl_archive_session"
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60  # 30 days (friendly for iOS PWA)
MAX_FAILED_ATTEMPTS = 10
LOCKOUT_WINDOW_SECONDS = 300.0

# In-memory brute-force tracker: {client_ip: [failure_timestamps]}
_FAILED_ATTEMPTS: dict[str, list[float]] = {}


def get_configured_password() -> str:
    """Return configured access password from environment (empty string if disabled)."""
    return (os.getenv("APP_ACCESS_PASSWORD") or "").strip()


def is_auth_enabled() -> bool:
    """Return True only when APP_ACCESS_PASSWORD is set and non-empty."""
    return bool(get_configured_password())


def _get_signing_key(password: str) -> bytes:
    custom_secret = (os.getenv("APP_AUTH_SECRET") or "").strip()
    seed = f"vinyl-archive-auth:{custom_secret or password}".encode("utf-8")
    return hashlib.sha256(seed).digest()


def create_session_token(*, password: Optional[str] = None, now: Optional[float] = None) -> str:
    """Create an HMAC-SHA256 signed stateless session token."""
    pwd = get_configured_password() if password is None else password.strip()
    ts = int((time.time() if now is None else now) + SESSION_TTL_SECONDS)
    payload = str(ts).encode("ascii")
    sig = hmac.new(_get_signing_key(pwd), payload, hashlib.sha256).hexdigest()
    return f"{ts}.{sig}"


def verify_session_token(
    token: Optional[str],
    *,
    password: Optional[str] = None,
    now: Optional[float] = None,
) -> bool:
    """Verify HMAC signature and expiry of a session cookie token."""
    if not token or "." not in token:
        return False
    pwd = get_configured_password() if password is None else password.strip()
    if not pwd:
        return True
    try:
        exp_str, provided_sig = token.split(".", 1)
        exp_ts = int(exp_str)
    except ValueError:
        return False

    current_ts = time.time() if now is None else now
    if exp_ts < current_ts:
        return False

    expected_sig = hmac.new(
        _get_signing_key(pwd), exp_str.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(provided_sig, expected_sig)


def verify_password(candidate: str) -> bool:
    """Constant-time password verification against APP_ACCESS_PASSWORD."""
    configured = get_configured_password()
    if not configured:
        return True
    return hmac.compare_digest((candidate or "").strip(), configured)


def get_client_ip(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else "unknown"


def is_rate_limited(client_ip: str, *, now: Optional[float] = None) -> bool:
    current = time.time() if now is None else now
    cutoff = current - LOCKOUT_WINDOW_SECONDS
    recent = [ts for ts in _FAILED_ATTEMPTS.get(client_ip, []) if ts >= cutoff]
    if recent:
        _FAILED_ATTEMPTS[client_ip] = recent
    else:
        _FAILED_ATTEMPTS.pop(client_ip, None)
    return len(recent) >= MAX_FAILED_ATTEMPTS


def record_failed_attempt(client_ip: str, *, now: Optional[float] = None) -> None:
    current = time.time() if now is None else now
    cutoff = current - LOCKOUT_WINDOW_SECONDS
    recent = [ts for ts in _FAILED_ATTEMPTS.get(client_ip, []) if ts >= cutoff]
    recent.append(current)
    _FAILED_ATTEMPTS[client_ip] = recent


def clear_failed_attempts(client_ip: str) -> None:
    _FAILED_ATTEMPTS.pop(client_ip, None)


def is_request_https(request: Request) -> bool:
    fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if fwd_proto:
        return fwd_proto == "https"
    return request.url.scheme.lower() == "https"


def is_request_authenticated(request: Request) -> bool:
    """Return True if auth is disabled or request carries a valid session cookie."""
    if not is_auth_enabled():
        return True
    token = request.cookies.get(AUTH_COOKIE_NAME)
    return verify_session_token(token)


def set_auth_cookie(response: Response, request: Request) -> None:
    token = create_session_token()
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_request_https(request),
        path="/",
    )


def clear_auth_cookie(response: Response) -> None:
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")


def is_public_path(path: str) -> bool:
    """Paths accessible without authentication so the login UI and PWA assets can load."""
    clean_path = (path or "/").rstrip("/") or "/"
    if clean_path in {
        "/",
        "/manifest.webmanifest",
        "/apple-touch-icon.png",
        "/favicon.ico",
        "/api/health",
        "/api/auth/status",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/gdrive/callback",
    }:
        return True
    if clean_path.startswith("/static/"):
        return True
    return False
