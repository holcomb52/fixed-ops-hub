"""Remember a successful admin 2FA check for one Eastern calendar day and IP.

Streamlit session state does not survive a refresh, a new tab, or an app
reboot. This module builds and checks a signed browser cookie instead.
The cookie stores the America/New_York date and an HMAC of the client IP.
The signing key is derived from ADMIN_TOTP_SECRET, so rotating that secret
invalidates every remembered check. Nothing is written to a database.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Mapping, Optional, Tuple
from zoneinfo import ZoneInfo

from lib.admin_totp import normalize_totp_secret

ADMIN_2FA_COOKIE = "fixed_ops_admin_2fa"
ADMIN_2FA_TZ = ZoneInfo("America/New_York")
REASON_NEW_DAY = "New day"
REASON_NETWORK = "Your network changed"
_COOKIE_VERSION = "v1"
_KEY_CONTEXT = b"fixed-ops-hub-admin-2fa-remember-v1"


def eastern_calendar_date(now: Optional[datetime] = None) -> str:
    """Return YYYY-MM-DD in America/New_York, including DST."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(ADMIN_2FA_TZ).date().isoformat()


def _header_value(headers: Optional[Mapping[str, str]], name: str) -> str:
    if not headers:
        return ""
    getter = getattr(headers, "get_all", None)
    if callable(getter):
        values = getter(name) or []
        if values:
            return str(values[0] or "").strip()
    try:
        return str(headers.get(name, "") or "").strip()
    except Exception:
        return ""


def client_ip_from_headers(headers: Optional[Mapping[str, str]]) -> str:
    """Return the first X-Forwarded-For hop, else X-Real-Ip, else empty."""
    forwarded = _header_value(headers, "X-Forwarded-For")
    if forwarded:
        first = forwarded.split(",")[0].strip().strip('"')
        if first:
            return first
    real_ip = _header_value(headers, "X-Real-Ip").strip().strip('"')
    return real_ip


def remember_signing_key(totp_secret: object) -> bytes:
    secret = normalize_totp_secret(totp_secret).encode("ascii")
    return hmac.new(_KEY_CONTEXT, secret, hashlib.sha256).digest()


def hash_client_ip(ip: str, totp_secret: object) -> str:
    key = remember_signing_key(totp_secret)
    return hmac.new(key, ip.encode("utf-8"), hashlib.sha256).hexdigest()


def build_remember_cookie(
    *,
    totp_secret: object,
    client_ip: str,
    now: Optional[datetime] = None,
) -> str:
    if not client_ip:
        raise ValueError("client IP is required to remember admin 2FA")
    date = eastern_calendar_date(now)
    ip_digest = hash_client_ip(client_ip, totp_secret)
    payload = f"{_COOKIE_VERSION}|{date}|{ip_digest}"
    mac = hmac.new(remember_signing_key(totp_secret), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}|{mac}"


def _parse_cookie(raw: object) -> Optional[Tuple[str, str, str, str]]:
    text = "" if raw is None else str(raw).strip()
    parts = text.split("|")
    if len(parts) != 4:
        return None
    version, date, ip_digest, mac = parts
    if version != _COOKIE_VERSION:
        return None
    if len(date) != 10 or len(ip_digest) != 64 or len(mac) != 64:
        return None
    return version, date, ip_digest, mac


def cookie_is_authentic(raw: object, totp_secret: object) -> bool:
    parsed = _parse_cookie(raw)
    if parsed is None:
        return False
    version, date, ip_digest, mac = parsed
    payload = f"{version}|{date}|{ip_digest}"
    expected = hmac.new(
        remember_signing_key(totp_secret),
        payload.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(mac, expected)


def remember_decision(
    *,
    cookie_value: object,
    totp_secret: object,
    client_ip: str,
    now: Optional[datetime] = None,
) -> Tuple[bool, str]:
    """Return (skip_code, reprompt_reason).

    skip_code is True only when the cookie is authentic, the Eastern date is
    today, and the IP hash matches. A missing IP never skips the code.
    """
    if not client_ip:
        return False, ""
    if not cookie_is_authentic(cookie_value, totp_secret):
        return False, ""
    parsed = _parse_cookie(cookie_value)
    if parsed is None:
        return False, ""
    _version, date, ip_digest, _mac = parsed
    if date != eastern_calendar_date(now):
        return False, REASON_NEW_DAY
    if not hmac.compare_digest(ip_digest, hash_client_ip(client_ip, totp_secret)):
        return False, REASON_NETWORK
    return True, ""


def cookie_javascript(value: str, *, max_age_seconds: int = 172800) -> str:
    """JavaScript that writes a Secure (HTTPS-only) SameSite cookie.

    Streamlit cannot set HttpOnly cookies from app code. The value is
    HMAC-signed, so a stolen cookie still cannot be forged.
    """
    safe = "".join(ch for ch in value if ch.isalnum() or ch in "-_|")
    return (
        "<script>"
        "(function(){"
        "var secure = location.protocol === 'https:' ? '; Secure' : '';"
        f"document.cookie = '{ADMIN_2FA_COOKIE}={safe}; Path=/; Max-Age={int(max_age_seconds)}; SameSite=Strict' + secure;"
        "})();"
        "</script>"
    )


def clear_cookie_javascript() -> str:
    return (
        "<script>"
        "(function(){"
        "var secure = location.protocol === 'https:' ? '; Secure' : '';"
        f"document.cookie = '{ADMIN_2FA_COOKIE}=; Path=/; Max-Age=0; SameSite=Strict' + secure;"
        "})();"
        "</script>"
    )
