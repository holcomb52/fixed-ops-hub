"""Password gate with role-based access. The app stays locked until a password is set and entered."""

from __future__ import annotations

import os
from typing import List, Optional, Tuple

import streamlit as st

from lib.admin_2fa_remember import (
    ADMIN_2FA_COOKIE,
    build_remember_cookie,
    clear_cookie_javascript,
    client_ip_from_headers,
    cookie_javascript,
    remember_decision,
)
from lib.admin_totp import (
    ADMIN_TOTP_SECRET_KEY,
    generate_totp_secret,
    normalize_totp_secret,
    process_totp_guard,
    totp_provisioning_uri,
    totp_qr_png_bytes,
    totp_secret_is_usable,
    verify_totp_code,
)

TOTP_STATUS_ABSENT = "absent"
TOTP_STATUS_READY = "ready"
TOTP_STATUS_INVALID = "invalid"
TOTP_STATUS_UNREADABLE = "unreadable"

ROLE_ADMIN = "admin"
ROLE_PARTS_MANAGER = "parts_manager"
ROLE_TECHNICIAN = "technician"
ROLE_ADVISOR = "advisor"
ROLE_WARRANTY_ADMIN = "warranty_admin"

# Full navigation order for the admin password.
ALL_PAGES = [
    "Home",
    "VIN Documents",
    "Diagnostic Pods",
    "Payroll",
    "Flag Sheet",
    "Warranty",
    "Warranty Audit",
    "Warranty Admin Bonus",
    "Service Contract Bonus",
    "CSI Bonus",
    "Advisor Training",
    "EOM Report",
    "Labor Rate",
    "Parts",
    "Reports",
]

# Parts manager keeps Parts and Reports, and can also open the VIN file vault.
PARTS_MANAGER_PAGES = ["Parts", "Reports", "VIN Documents"]

# Technicians, advisors, and warranty admins only get the VIN file vault.
# Payroll and warranty stay off this list. One list, so the three roles cannot drift.
VIN_ONLY_PAGES = ["VIN Documents"]
TECHNICIAN_PAGES = VIN_ONLY_PAGES
ADVISOR_PAGES = VIN_ONLY_PAGES
WARRANTY_ADMIN_PAGES = VIN_ONLY_PAGES
_VIN_ONLY_ROLES = {ROLE_TECHNICIAN, ROLE_ADVISOR, ROLE_WARRANTY_ADMIN}

_ADMIN_2FA_SESSION_KEYS = (
    "fixed_ops_admin_2fa_pending",
    "fixed_ops_admin_2fa_failures",
    "fixed_ops_admin_2fa_setup_secret",
    "fixed_ops_admin_2fa_setup_dismissed",
    "fixed_ops_admin_2fa_setup_confirmed",
    "fixed_ops_admin_2fa_error",
    "fixed_ops_admin_2fa_reason",
    "fixed_ops_admin_2fa_write_cookie",
    "fixed_ops_admin_2fa_clear_cookie",
)


def _secret(key: str, default: str = "") -> str:
    env = (os.getenv(key) or "").strip()
    if env:
        return env
    try:
        return str(st.secrets.get(key, default) or default).strip()
    except Exception:
        return default


def _admin_password() -> str:
    return _secret("APP_PASSWORD")


def _parts_manager_password() -> str:
    return _secret("PARTS_MANAGER_PASSWORD")


def _parts_manager_label() -> str:
    return _secret("PARTS_MANAGER_LABEL", "Parts Manager") or "Parts Manager"


def _technician_password() -> str:
    return _secret("TECHNICIAN_PASSWORD")


def _technician_label() -> str:
    return _secret("TECHNICIAN_LABEL", "Technician") or "Technician"


def _advisor_password() -> str:
    return _secret("ADVISOR_PASSWORD")


def _advisor_label() -> str:
    return _secret("ADVISOR_LABEL", "Advisor") or "Advisor"


def _warranty_admin_password() -> str:
    return _secret("WARRANTY_ADMIN_PASSWORD")


def _warranty_admin_label() -> str:
    return _secret("WARRANTY_ADMIN_LABEL", "Warranty Admin") or "Warranty Admin"


def _admin_totp_env_value() -> Optional[str]:
    if ADMIN_TOTP_SECRET_KEY not in os.environ:
        return None
    return str(os.environ.get(ADMIN_TOTP_SECRET_KEY) or "").strip()


def admin_totp_status() -> str:
    """Classify ADMIN_TOTP_SECRET as absent, ready, invalid, or unreadable.

    Password-only admin login is allowed only when the secret is genuinely
    absent or blank. A present but unusable secret, or a secrets read error,
    blocks admin sign-in.
    """
    env_value = _admin_totp_env_value()
    if env_value:
        return TOTP_STATUS_READY if totp_secret_is_usable(env_value) else TOTP_STATUS_INVALID
    try:
        raw = st.secrets.get(ADMIN_TOTP_SECRET_KEY, "")
    except Exception as exc:
        missing = type(exc).__name__ == "StreamlitSecretNotFoundError"
        if missing:
            return TOTP_STATUS_ABSENT
        return TOTP_STATUS_UNREADABLE
    text = str(raw or "").strip()
    if not text:
        return TOTP_STATUS_ABSENT
    return TOTP_STATUS_READY if totp_secret_is_usable(text) else TOTP_STATUS_INVALID


def _admin_totp_secret() -> str:
    status = admin_totp_status()
    if status != TOTP_STATUS_READY:
        return ""
    env_value = _admin_totp_env_value()
    if env_value:
        return normalize_totp_secret(env_value)
    try:
        return normalize_totp_secret(st.secrets.get(ADMIN_TOTP_SECRET_KEY, ""))
    except Exception:
        return ""


def admin_totp_enabled() -> bool:
    """True when a usable ADMIN_TOTP_SECRET is configured."""
    return admin_totp_status() == TOTP_STATUS_READY


def admin_totp_secret_invalid() -> bool:
    """True when the secret is present but cannot be used by an authenticator."""
    return admin_totp_status() == TOTP_STATUS_INVALID


def admin_totp_blocks_admin_login() -> bool:
    """True when 2FA was configured or expected, but the secret cannot be used."""
    return admin_totp_status() in {TOTP_STATUS_INVALID, TOTP_STATUS_UNREADABLE}


def admin_totp_block_message() -> str:
    status = admin_totp_status()
    if status == TOTP_STATUS_UNREADABLE:
        return (
            "Admin sign-in is blocked because ADMIN_TOTP_SECRET could not be read "
            "from secrets. Fix Streamlit secrets and reboot. Other roles can still sign in."
        )
    return (
        "Admin sign-in is blocked because ADMIN_TOTP_SECRET is set but is not a valid "
        "authenticator key. Fix the secret in Streamlit secrets, or remove "
        "ADMIN_TOTP_SECRET to use the admin password only, then reboot. "
        "Other roles can still sign in."
    )


def admin_login_requires_totp(role: str, *, totp_secret: str = "") -> bool:
    """Only the main admin password is gated by TOTP, and only when a secret is set."""
    return role == ROLE_ADMIN and totp_secret_is_usable(totp_secret)


def _lockout_message(remaining_seconds: int) -> str:
    minutes = max(1, (int(remaining_seconds) + 59) // 60)
    return (
        "Too many incorrect authenticator codes. Admin 2FA is locked for about "
        f"{minutes} minute{'s' if minutes != 1 else ''}. Wait, then sign in again."
    )


def auth_enabled() -> bool:
    """True when any role password is set.

    Advisor and warranty admin passwords are optional. A missing secret is
    an empty string, and an empty string does not turn the gate off or on.
    """
    return bool(
        _admin_password()
        or _parts_manager_password()
        or _technician_password()
        or _advisor_password()
        or _warranty_admin_password()
    )


def needs_password_warning(*, database_configured: bool, auth_on: Optional[bool] = None) -> bool:
    """True when cloud data is wired up but anyone with the URL is an admin."""
    if auth_on is None:
        auth_on = auth_enabled()
    return bool(database_configured) and not bool(auth_on)


def current_role() -> str:
    return str(st.session_state.get("fixed_ops_role") or ROLE_ADMIN)


def current_user_label() -> str:
    role = current_role()
    if role == ROLE_PARTS_MANAGER:
        return str(st.session_state.get("fixed_ops_user_label") or _parts_manager_label())
    if role == ROLE_TECHNICIAN:
        return str(st.session_state.get("fixed_ops_user_label") or _technician_label())
    if role == ROLE_ADVISOR:
        return str(st.session_state.get("fixed_ops_user_label") or _advisor_label())
    if role == ROLE_WARRANTY_ADMIN:
        return str(st.session_state.get("fixed_ops_user_label") or _warranty_admin_label())
    return str(st.session_state.get("fixed_ops_user_label") or "Admin")


def is_parts_manager() -> bool:
    return current_role() == ROLE_PARTS_MANAGER


def is_technician() -> bool:
    return current_role() == ROLE_TECHNICIAN


def is_vin_only_role(role: Optional[str] = None) -> bool:
    """Technician, advisor, and warranty admin open VIN Documents and nothing else."""
    role = role or current_role()
    return role in _VIN_ONLY_ROLES


def allowed_pages(role: Optional[str] = None) -> List[str]:
    role = role or current_role()
    if role == ROLE_PARTS_MANAGER:
        return list(PARTS_MANAGER_PAGES)
    if role in _VIN_ONLY_ROLES:
        return list(VIN_ONLY_PAGES)
    return list(ALL_PAGES)


def default_page_for_role(role: Optional[str] = None) -> str:
    pages = allowed_pages(role)
    return pages[0] if pages else "Home"


def resolve_login(
    entered: str,
    *,
    admin_password: str = "",
    parts_manager_password: str = "",
    parts_manager_label: str = "Parts Manager",
    technician_password: str = "",
    technician_label: str = "Technician",
    advisor_password: str = "",
    advisor_label: str = "Advisor",
    warranty_admin_password: str = "",
    warranty_admin_label: str = "Warranty Admin",
) -> Optional[Tuple[str, str]]:
    """Return (role, display_label) when the password matches.

    When two roles share a password, the earlier role wins: admin, then
    parts manager, then technician, then advisor, then warranty admin.
    Give each role its own password. A blank password never matches, so a
    missing secret cannot sign anyone in and cannot break the other roles.
    """
    entered = (entered or "").strip()
    if not entered:
        return None
    if admin_password and entered == admin_password:
        return ROLE_ADMIN, "Admin"
    if parts_manager_password and entered == parts_manager_password:
        return ROLE_PARTS_MANAGER, parts_manager_label or "Parts Manager"
    if technician_password and entered == technician_password:
        return ROLE_TECHNICIAN, technician_label or "Technician"
    if advisor_password and entered == advisor_password:
        return ROLE_ADVISOR, advisor_label or "Advisor"
    if warranty_admin_password and entered == warranty_admin_password:
        return ROLE_WARRANTY_ADMIN, warranty_admin_label or "Warranty Admin"
    return None


def _match_password(entered: str) -> Optional[Tuple[str, str]]:
    return resolve_login(
        entered,
        admin_password=_admin_password(),
        parts_manager_password=_parts_manager_password(),
        parts_manager_label=_parts_manager_label(),
        technician_password=_technician_password(),
        technician_label=_technician_label(),
        advisor_password=_advisor_password(),
        advisor_label=_advisor_label(),
        warranty_admin_password=_warranty_admin_password(),
        warranty_admin_label=_warranty_admin_label(),
    )


def _clear_admin_2fa_state() -> None:
    for key in _ADMIN_2FA_SESSION_KEYS:
        st.session_state.pop(key, None)


def _grant_session(role: str, label: str) -> None:
    st.session_state.fixed_ops_authenticated = True
    st.session_state.fixed_ops_role = role
    st.session_state.fixed_ops_user_label = label
    st.session_state.nav_page = default_page_for_role(role)
    st.session_state.pop("fixed_ops_admin_2fa_pending", None)
    st.session_state.pop("fixed_ops_admin_2fa_failures", None)


def _request_headers():
    try:
        return st.context.headers
    except Exception:
        return {}


def _request_cookie() -> str:
    try:
        cookies = st.context.cookies
        return str(cookies.get(ADMIN_2FA_COOKIE, "") or "")
    except Exception:
        return ""


def _client_ip() -> str:
    return client_ip_from_headers(_request_headers())


def _emit_cookie_script(script: str) -> None:
    try:
        st.html(script, unsafe_allow_javascript=True)
    except Exception:
        pass


def _queue_remember_cookie() -> None:
    ip = _client_ip()
    secret = _admin_totp_secret()
    if not ip or not secret:
        return
    st.session_state.fixed_ops_admin_2fa_write_cookie = build_remember_cookie(
        totp_secret=secret,
        client_ip=ip,
    )


def render_admin_2fa_cookie_updates() -> None:
    """Write or clear the remember-cookie after login, skip, or sign-out."""
    pending_write = st.session_state.pop("fixed_ops_admin_2fa_write_cookie", None)
    if pending_write:
        _emit_cookie_script(cookie_javascript(str(pending_write)))
    if st.session_state.pop("fixed_ops_admin_2fa_clear_cookie", None):
        _emit_cookie_script(clear_cookie_javascript())


def sign_out() -> None:
    for key in (
        "fixed_ops_authenticated",
        "fixed_ops_role",
        "fixed_ops_user_label",
        "nav_page",
        "pending_nav",
        "fixed_ops_login_password",
        "fixed_ops_admin_totp_code",
        *_ADMIN_2FA_SESSION_KEYS,
    ):
        st.session_state.pop(key, None)
    st.session_state.fixed_ops_admin_2fa_clear_cookie = True


def session_may_proceed(*, password_configured: bool, authenticated: bool) -> bool:
    """The app does not open when no password is configured, or before sign-in."""
    return bool(password_configured and authenticated)


def _render_admin_totp_step() -> bool:
    """Second step after the admin password. Returns True only after a valid code."""
    status = admin_totp_status()
    secret = _admin_totp_secret()
    if status != TOTP_STATUS_READY or not totp_secret_is_usable(secret):
        st.session_state.pop("fixed_ops_admin_2fa_pending", None)
        st.markdown("## Fixed Ops Hub")
        if status == TOTP_STATUS_ABSENT:
            st.error(
                "Admin 2FA is no longer configured. Sign in with the admin password again."
            )
        else:
            st.error(admin_totp_block_message())
        if st.button("Back to password", use_container_width=True):
            sign_out()
            st.rerun()
        return False

    guard = process_totp_guard()
    st.markdown("## Fixed Ops Hub")
    st.caption("Admin password accepted. Enter the 6-digit code from your authenticator app.")
    reason = str(st.session_state.get("fixed_ops_admin_2fa_reason") or "")
    if reason:
        st.info(reason)

    last_error = st.session_state.pop("fixed_ops_admin_2fa_error", None)
    if last_error:
        st.error(str(last_error))

    if guard.is_locked():
        st.error(_lockout_message(guard.lock_remaining_seconds()))
        if st.button("Back to password", use_container_width=True):
            sign_out()
            st.rerun()
        return False

    entered = st.text_input(
        "Authenticator code",
        max_chars=8,
        key="fixed_ops_admin_totp_code",
        help="Google Authenticator, Microsoft Authenticator, or any TOTP app.",
    )
    remaining = guard.attempts_remaining()
    st.caption(f"{remaining} attempt{'s' if remaining != 1 else ''} left before a lockout.")

    col_verify, col_back = st.columns(2)
    with col_verify:
        verify_clicked = st.button("Verify code", type="primary", use_container_width=True)
    with col_back:
        back_clicked = st.button("Back to password", use_container_width=True)

    if back_clicked:
        sign_out()
        st.rerun()
        return False

    if verify_clicked:
        if verify_totp_code(secret, entered):
            guard.record_success()
            _queue_remember_cookie()
            _grant_session(ROLE_ADMIN, "Admin")
            st.rerun()
            return False
        guard.record_failure()
        if not guard.is_locked():
            left = guard.attempts_remaining()
            st.session_state.fixed_ops_admin_2fa_error = (
                "Incorrect authenticator code. Check the 6-digit number in your app "
                f"and try again. {left} attempt{'s' if left != 1 else ''} left."
            )
        st.rerun()
    return False


def require_login() -> bool:
    """Gate the app. Returns True when the session may proceed."""
    if not auth_enabled():
        st.markdown("## Fixed Ops Hub")
        st.error("This app is locked.")
        st.markdown(
            "Add a password, then reboot.\n\n"
            "1. Open **Manage app** → **Settings** → **Secrets**\n"
            "2. Add this on its own line, with a password you choose: "
            '`APP_PASSWORD = "your-password"`\n'
            "3. Save, then **Reboot app**\n"
            "4. Sign in with that password"
        )
        return False

    if session_may_proceed(
        password_configured=True,
        authenticated=bool(st.session_state.get("fixed_ops_authenticated")),
    ):
        render_admin_2fa_cookie_updates()
        return True

    if st.session_state.get("fixed_ops_admin_2fa_pending"):
        return _render_admin_totp_step()

    render_admin_2fa_cookie_updates()
    st.markdown("## Fixed Ops Hub")
    st.caption("Sign in with your assigned password.")
    totp_status = admin_totp_status()
    if totp_status in {TOTP_STATUS_INVALID, TOTP_STATUS_UNREADABLE}:
        st.error(admin_totp_block_message())
    entered = st.text_input("Password", type="password", key="fixed_ops_login_password")
    if st.button("Sign in", type="primary", use_container_width=True):
        matched = _match_password(entered)
        if matched:
            role, label = matched
            if role == ROLE_ADMIN and admin_totp_blocks_admin_login():
                return False
            if role == ROLE_ADMIN and admin_totp_enabled():
                guard = process_totp_guard()
                if guard.is_locked():
                    st.error(_lockout_message(guard.lock_remaining_seconds()))
                    return False
                skip_code, reason = remember_decision(
                    cookie_value=_request_cookie(),
                    totp_secret=_admin_totp_secret(),
                    client_ip=_client_ip(),
                )
                if skip_code:
                    _grant_session(role, label)
                    st.rerun()
                st.session_state.fixed_ops_admin_2fa_pending = True
                st.session_state.fixed_ops_admin_2fa_reason = reason
                st.session_state.pop("fixed_ops_authenticated", None)
                st.rerun()
            _grant_session(role, label)
            st.rerun()
        st.error("Incorrect password.")
    return False


def admin_2fa_setup_needed() -> bool:
    """Show the one-time setup screen after the admin password, while 2FA is off."""
    if not st.session_state.get("fixed_ops_authenticated"):
        return False
    if current_role() != ROLE_ADMIN:
        return False
    if admin_totp_status() != TOTP_STATUS_ABSENT:
        return False
    return not bool(st.session_state.get("fixed_ops_admin_2fa_setup_dismissed"))


def admin_2fa_notice_needed() -> bool:
    """Admin-only reminder after the setup screen is dismissed, while 2FA is still off."""
    if not st.session_state.get("fixed_ops_authenticated"):
        return False
    if current_role() != ROLE_ADMIN:
        return False
    return admin_totp_status() == TOTP_STATUS_ABSENT


def _setup_secret_for_session() -> str:
    existing = normalize_totp_secret(st.session_state.get("fixed_ops_admin_2fa_setup_secret"))
    if totp_secret_is_usable(existing):
        return existing
    secret = generate_totp_secret()
    st.session_state.fixed_ops_admin_2fa_setup_secret = secret
    return secret


def render_admin_2fa_setup() -> None:
    """QR / setup key for Bruce. Shown only after the admin password, and only while 2FA is off."""
    secret = _setup_secret_for_session()
    uri = totp_provisioning_uri(secret)

    st.markdown("## Set up admin two-factor authentication")
    st.warning(
        "Admin two-factor authentication is not turned on yet. "
        "The admin password still works. Other roles are unchanged."
    )
    st.markdown(
        "This screen is only for the main admin login. Scan the QR code with "
        "**Google Authenticator** or **Microsoft Authenticator**, then paste the "
        "setup key into Streamlit secrets. The app does not save this key for you. "
        "Copy the key from this screen before you continue — a new key is generated "
        "each time setup opens."
    )

    try:
        st.image(totp_qr_png_bytes(uri), caption="Scan this QR code with your authenticator app")
    except Exception:
        st.info("QR code could not be drawn. Enter the setup key by hand instead.")

    st.markdown("**Setup key**")
    st.code(secret, language="text")
    st.markdown("**Add this line to Streamlit secrets** (Manage app → Settings → Secrets), then reboot:")
    st.code(f'{ADMIN_TOTP_SECRET_KEY} = "{secret}"', language="toml")
    st.caption(
        "You can also run `python3 scripts/generate_admin_totp.py` on a computer "
        "that has this project, if you would rather not use this screen."
    )

    confirm = st.text_input(
        "Optional: enter the current 6-digit code to confirm the app is set up",
        max_chars=8,
        key="fixed_ops_admin_2fa_setup_confirm_code",
    )
    if st.button("Check this code", use_container_width=True):
        if verify_totp_code(secret, confirm):
            st.session_state.fixed_ops_admin_2fa_setup_confirmed = True
            st.success(
                "That code matches. Paste the setup key into Streamlit secrets and reboot. "
                "The next admin sign-in will ask for a code."
            )
        else:
            st.session_state.fixed_ops_admin_2fa_setup_confirmed = False
            st.error("That code does not match this setup key. Wait for a new code and try again.")
    elif st.session_state.get("fixed_ops_admin_2fa_setup_confirmed"):
        st.success(
            "Authenticator confirmed. Paste the setup key into Streamlit secrets and reboot."
        )

    if st.button("Continue to the app", type="primary", use_container_width=True):
        st.session_state.fixed_ops_admin_2fa_setup_dismissed = True
        st.rerun()


def render_admin_2fa_sidebar_notice() -> None:
    """Visible admin-only reminder that 2FA is not on yet."""
    if not admin_2fa_notice_needed():
        return
    st.warning("Admin 2FA is not turned on yet.")
    if st.button("Set up admin 2FA", use_container_width=True, key="fixed_ops_admin_2fa_setup_reopen"):
        st.session_state.fixed_ops_admin_2fa_setup_dismissed = False
        st.rerun()


def clamp_nav_page(page: str, role: Optional[str] = None) -> str:
    """Send a page the role cannot open back to that role's default page."""
    allowed = allowed_pages(role)
    if page in allowed:
        return page
    return default_page_for_role(role)
