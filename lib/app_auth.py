"""Password gate with role-based access. The app stays locked until a password is set and entered."""

from __future__ import annotations

import os
from typing import List, Optional, Tuple

import streamlit as st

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


def sign_out() -> None:
    for key in (
        "fixed_ops_authenticated",
        "fixed_ops_role",
        "fixed_ops_user_label",
        "nav_page",
        "pending_nav",
    ):
        st.session_state.pop(key, None)


def session_may_proceed(*, password_configured: bool, authenticated: bool) -> bool:
    """The app does not open when no password is configured, or before sign-in."""
    return bool(password_configured and authenticated)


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
        return True

    st.markdown("## Fixed Ops Hub")
    st.caption("Sign in with your assigned password.")
    entered = st.text_input("Password", type="password", key="fixed_ops_login_password")
    if st.button("Sign in", type="primary", use_container_width=True):
        matched = _match_password(entered)
        if matched:
            role, label = matched
            st.session_state.fixed_ops_authenticated = True
            st.session_state.fixed_ops_role = role
            st.session_state.fixed_ops_user_label = label
            st.session_state.nav_page = default_page_for_role(role)
            st.rerun()
        st.error("Incorrect password.")
    return False


def clamp_nav_page(page: str, role: Optional[str] = None) -> str:
    """Send a page the role cannot open back to that role's default page."""
    allowed = allowed_pages(role)
    if page in allowed:
        return page
    return default_page_for_role(role)
