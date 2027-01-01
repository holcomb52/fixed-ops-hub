"""Time-based one-time passwords for the main admin login.

Uses RFC 6238 TOTP (SHA-1, 6 digits, 30-second steps) via pyotp.
The secret lives in Streamlit secrets or the environment. This module
never writes a secret to disk or to the database.
"""

from __future__ import annotations

import io
import re
from typing import Optional, Union

import pyotp

ADMIN_TOTP_SECRET_KEY = "ADMIN_TOTP_SECRET"
TOTP_ISSUER = "Fixed Ops Hub"
TOTP_ACCOUNT_NAME = "Admin"
TOTP_DIGITS = 6
TOTP_INTERVAL_SECONDS = 30
TOTP_VALID_WINDOW = 1  # accept the previous and next 30-second step
ADMIN_TOTP_MAX_ATTEMPTS = 5
ADMIN_TOTP_LOCKOUT_SECONDS = 10 * 60  # survives password retries and new sessions

_BASE32_RE = re.compile(r"^[A-Z2-7]+=*$")
_TimeLike = Union[int, float]


def normalize_totp_secret(raw: object) -> str:
    """Strip spaces and punctuation so a pasted setup key still verifies."""
    text = "" if raw is None else str(raw)
    return "".join(ch for ch in text.upper() if ch.isalnum())


def normalize_totp_code(raw: object) -> str:
    """Keep only digits from an authenticator code."""
    text = "" if raw is None else str(raw)
    return "".join(ch for ch in text if ch.isdigit())


def generate_totp_secret() -> str:
    """Return a new base32 TOTP secret. Caller must store it; this does not."""
    return pyotp.random_base32()


def totp_secret_is_usable(secret: object) -> bool:
    """True when the value can drive a standard authenticator app."""
    normalized = normalize_totp_secret(secret)
    if len(normalized) < 16 or not _BASE32_RE.match(normalized):
        return False
    try:
        pyotp.TOTP(normalized, digits=TOTP_DIGITS, interval=TOTP_INTERVAL_SECONDS).now()
    except Exception:
        return False
    return True


def totp_provisioning_uri(
    secret: object,
    *,
    account_name: str = TOTP_ACCOUNT_NAME,
    issuer: str = TOTP_ISSUER,
) -> str:
    normalized = normalize_totp_secret(secret)
    if not totp_secret_is_usable(normalized):
        raise ValueError("TOTP secret is not a usable authenticator key")
    totp = pyotp.TOTP(normalized, digits=TOTP_DIGITS, interval=TOTP_INTERVAL_SECONDS)
    return totp.provisioning_uri(name=account_name, issuer_name=issuer)


def totp_qr_png_bytes(uri: str) -> bytes:
    """PNG QR code for an otpauth URI. Requires the qrcode package."""
    import qrcode

    image = qrcode.make(uri)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def current_totp_code(secret: object, *, for_time: Optional[_TimeLike] = None) -> str:
    normalized = normalize_totp_secret(secret)
    totp = pyotp.TOTP(normalized, digits=TOTP_DIGITS, interval=TOTP_INTERVAL_SECONDS)
    if for_time is None:
        return totp.now()
    return totp.at(int(for_time))


def verify_totp_code(
    secret: object,
    code: object,
    *,
    for_time: Optional[_TimeLike] = None,
    valid_window: int = TOTP_VALID_WINDOW,
) -> bool:
    """Return True when the 6-digit code matches, allowing clock drift."""
    normalized = normalize_totp_secret(secret)
    digits = normalize_totp_code(code)
    if not totp_secret_is_usable(normalized) or len(digits) != TOTP_DIGITS:
        return False
    totp = pyotp.TOTP(normalized, digits=TOTP_DIGITS, interval=TOTP_INTERVAL_SECONDS)
    try:
        if for_time is None:
            return bool(totp.verify(digits, valid_window=valid_window))
        return bool(totp.verify(digits, for_time=int(for_time), valid_window=valid_window))
    except Exception:
        return False


def totp_attempts_exhausted(
    failed_attempts: int,
    *,
    max_attempts: int = ADMIN_TOTP_MAX_ATTEMPTS,
) -> bool:
    return int(failed_attempts) >= int(max_attempts)


def totp_attempts_remaining(
    failed_attempts: int,
    *,
    max_attempts: int = ADMIN_TOTP_MAX_ATTEMPTS,
) -> int:
    remaining = int(max_attempts) - int(failed_attempts)
    return remaining if remaining > 0 else 0


class TotpAttemptGuard:
    """Process-wide admin TOTP failure counter with a cooldown lockout."""

    def __init__(
        self,
        *,
        max_attempts: int = ADMIN_TOTP_MAX_ATTEMPTS,
        lockout_seconds: int = ADMIN_TOTP_LOCKOUT_SECONDS,
    ) -> None:
        self.max_attempts = int(max_attempts)
        self.lockout_seconds = int(lockout_seconds)
        self.failures = 0
        self.locked_until = 0.0

    def _now(self, now: Optional[float] = None) -> float:
        if now is None:
            import time

            return time.time()
        return float(now)

    def _refresh(self, now: Optional[float] = None) -> None:
        current = self._now(now)
        if self.locked_until and current >= self.locked_until:
            self.failures = 0
            self.locked_until = 0.0

    def is_locked(self, now: Optional[float] = None) -> bool:
        self._refresh(now)
        return self.locked_until > self._now(now)

    def lock_remaining_seconds(self, now: Optional[float] = None) -> int:
        if not self.is_locked(now):
            return 0
        remaining = int(self.locked_until - self._now(now))
        return remaining if remaining > 0 else 0

    def attempts_remaining(self, now: Optional[float] = None) -> int:
        self._refresh(now)
        if self.is_locked(now):
            return 0
        return totp_attempts_remaining(self.failures, max_attempts=self.max_attempts)

    def record_failure(self, now: Optional[float] = None) -> None:
        current = self._now(now)
        self._refresh(current)
        if self.is_locked(current):
            return
        self.failures += 1
        if self.failures >= self.max_attempts:
            self.locked_until = current + self.lockout_seconds

    def record_success(self) -> None:
        self.failures = 0
        self.locked_until = 0.0

    def reset(self) -> None:
        self.record_success()


_PROCESS_GUARD = TotpAttemptGuard()


def process_totp_guard() -> TotpAttemptGuard:
    """Return the guard shared by every session in this app process."""
    return _PROCESS_GUARD


def reset_process_totp_guard() -> None:
    """Clear the process lockout. Used by tests."""
    _PROCESS_GUARD.reset()
