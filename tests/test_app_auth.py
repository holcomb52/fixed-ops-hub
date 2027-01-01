"""Role-based login helpers for Fixed Ops Hub."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from lib.admin_totp import generate_totp_secret
from lib.app_auth import (
    PARTS_MANAGER_PAGES,
    ROLE_ADMIN,
    ROLE_ADVISOR,
    ROLE_PARTS_MANAGER,
    ROLE_TECHNICIAN,
    ROLE_WARRANTY_ADMIN,
    TECHNICIAN_PAGES,
    TOTP_STATUS_ABSENT,
    TOTP_STATUS_INVALID,
    TOTP_STATUS_READY,
    TOTP_STATUS_UNREADABLE,
    admin_login_requires_totp,
    admin_totp_blocks_admin_login,
    admin_totp_enabled,
    admin_totp_secret_invalid,
    admin_totp_status,
    allowed_pages,
    auth_enabled,
    clamp_nav_page,
    current_user_label,
    default_page_for_role,
    is_vin_only_role,
    needs_password_warning,
    resolve_login,
    session_may_proceed,
    sign_out,
    _match_password,
    _secret,
)


class AppAuthTests(unittest.TestCase):
    def test_admin_password_wins_full_access(self):
        role, label = resolve_login(
            "boss",
            admin_password="boss",
            parts_manager_password="parts",
        )
        self.assertEqual(role, ROLE_ADMIN)
        self.assertEqual(label, "Admin")

    def test_parts_manager_password(self):
        role, label = resolve_login(
            "parts-secret",
            admin_password="boss",
            parts_manager_password="parts-secret",
            parts_manager_label="Parts Manager",
        )
        self.assertEqual(role, ROLE_PARTS_MANAGER)
        self.assertEqual(label, "Parts Manager")

    def test_wrong_password(self):
        self.assertIsNone(
            resolve_login(
                "nope",
                admin_password="boss",
                parts_manager_password="parts",
            )
        )

    def test_parts_manager_pages_are_limited(self):
        self.assertEqual(allowed_pages(ROLE_PARTS_MANAGER), PARTS_MANAGER_PAGES)
        self.assertEqual(default_page_for_role(ROLE_PARTS_MANAGER), "Parts")
        self.assertIn("Payroll", allowed_pages(ROLE_ADMIN))
        self.assertIn("Warranty Audit", allowed_pages(ROLE_ADMIN))
        self.assertIn("VIN Documents", allowed_pages(ROLE_ADMIN))
        self.assertIn("VIN Documents", allowed_pages(ROLE_PARTS_MANAGER))
        self.assertNotIn("Payroll", allowed_pages(ROLE_PARTS_MANAGER))
        self.assertNotIn("Warranty Audit", allowed_pages(ROLE_PARTS_MANAGER))
        self.assertEqual(clamp_nav_page("Payroll", ROLE_ADMIN), "Payroll")
        self.assertEqual(clamp_nav_page("Warranty Audit", ROLE_PARTS_MANAGER), "Parts")

    def test_technician_can_only_reach_the_vin_page(self):
        role, label = resolve_login(
            "tech-secret",
            admin_password="boss",
            parts_manager_password="parts",
            technician_password="tech-secret",
            technician_label="Technician",
        )
        self.assertEqual(role, ROLE_TECHNICIAN)
        self.assertEqual(label, "Technician")
        self.assertEqual(allowed_pages(ROLE_TECHNICIAN), TECHNICIAN_PAGES)
        self.assertEqual(TECHNICIAN_PAGES, ["VIN Documents"])
        self.assertEqual(default_page_for_role(ROLE_TECHNICIAN), "VIN Documents")
        self.assertEqual(clamp_nav_page("VIN Documents", ROLE_TECHNICIAN), "VIN Documents")
        for blocked in ("Home", "Payroll", "Warranty Audit", "Parts", "Reports", "Diagnostic Pods"):
            self.assertEqual(clamp_nav_page(blocked, ROLE_TECHNICIAN), "VIN Documents")
            self.assertNotIn(blocked, allowed_pages(ROLE_TECHNICIAN))

    def test_non_technician_still_sees_existing_pages(self):
        admin_pages = allowed_pages(ROLE_ADMIN)
        for name in (
            "Home",
            "Payroll",
            "Flag Sheet",
            "Warranty",
            "Warranty Audit",
            "Parts",
            "Reports",
            "VIN Documents",
            "Diagnostic Pods",
        ):
            self.assertIn(name, admin_pages)
        self.assertEqual(clamp_nav_page("Warranty Audit", ROLE_ADMIN), "Warranty Audit")
        parts_pages = allowed_pages(ROLE_PARTS_MANAGER)
        self.assertEqual(parts_pages[0], "Parts")
        self.assertIn("Reports", parts_pages)
        self.assertIn("VIN Documents", parts_pages)
        self.assertNotIn("Payroll", parts_pages)
        self.assertNotIn("Diagnostic Pods", parts_pages)

    def test_shared_password_keeps_the_higher_role(self):
        role, _label = resolve_login(
            "same",
            admin_password="same",
            parts_manager_password="same",
            technician_password="same",
        )
        self.assertEqual(role, ROLE_ADMIN)
        role, _label = resolve_login(
            "same",
            admin_password="boss",
            parts_manager_password="same",
            technician_password="same",
        )
        self.assertEqual(role, ROLE_PARTS_MANAGER)

    def test_vin_page_is_wired_through_allowed_navigation(self):
        app_src = (Path(__file__).resolve().parent.parent / "app.py").read_text()
        self.assertIn('"VIN Documents"', app_src)
        self.assertIn("vin_documents", app_src)
        self.assertIn("allowed_pages()", app_src)
        self.assertIn("clamp_nav_page", app_src)

    def test_advisor_and_warranty_admin_only_reach_vin_documents(self):
        role, label = resolve_login(
            "advisor-secret",
            admin_password="boss",
            parts_manager_password="parts",
            technician_password="tech",
            advisor_password="advisor-secret",
            advisor_label="Advisor",
        )
        self.assertEqual(role, ROLE_ADVISOR)
        self.assertEqual(label, "Advisor")
        role, label = resolve_login(
            "warranty-secret",
            admin_password="boss",
            warranty_admin_password="warranty-secret",
            warranty_admin_label="Warranty Admin",
        )
        self.assertEqual(role, ROLE_WARRANTY_ADMIN)
        self.assertEqual(label, "Warranty Admin")
        self.assertIsNone(
            resolve_login(
                "advisor-secret",
                admin_password="boss",
                advisor_password="",
                warranty_admin_password="",
            )
        )
        self.assertIsNone(resolve_login("   ", advisor_password="advisor-secret"))
        for role in (ROLE_TECHNICIAN, ROLE_ADVISOR, ROLE_WARRANTY_ADMIN):
            self.assertTrue(is_vin_only_role(role))
            self.assertEqual(allowed_pages(role), ["VIN Documents"])
            self.assertEqual(default_page_for_role(role), "VIN Documents")
            self.assertEqual(clamp_nav_page("VIN Documents", role), "VIN Documents")
            for blocked in (
                "Home",
                "Payroll",
                "Warranty",
                "Warranty Audit",
                "Parts",
                "Reports",
                "Diagnostic Pods",
            ):
                self.assertEqual(clamp_nav_page(blocked, role), "VIN Documents")
                self.assertNotIn(blocked, allowed_pages(role))
        self.assertFalse(is_vin_only_role(ROLE_ADMIN))
        self.assertFalse(is_vin_only_role(ROLE_PARTS_MANAGER))
        self.assertIn("Home", allowed_pages(ROLE_ADMIN))
        self.assertIn("Diagnostic Pods", allowed_pages(ROLE_ADMIN))
        self.assertEqual(clamp_nav_page("Diagnostic Pods", ROLE_ADMIN), "Diagnostic Pods")
        self.assertEqual(clamp_nav_page("Diagnostic Pods", ROLE_PARTS_MANAGER), "Parts")
        self.assertEqual(default_page_for_role(ROLE_PARTS_MANAGER), "Parts")

    def test_shared_password_prefers_technician_over_the_new_roles(self):
        role, _label = resolve_login(
            "same",
            technician_password="same",
            advisor_password="same",
            warranty_admin_password="same",
        )
        self.assertEqual(role, ROLE_TECHNICIAN)
        role, _label = resolve_login(
            "same",
            advisor_password="same",
            warranty_admin_password="same",
        )
        self.assertEqual(role, ROLE_ADVISOR)

    def test_vin_only_roles_skip_the_page_menu(self):
        app_src = (Path(__file__).resolve().parent.parent / "app.py").read_text()
        auth_src = (Path(__file__).resolve().parent.parent / "lib" / "app_auth.py").read_text()
        self.assertIn("vin_only = is_vin_only_role()", app_src)
        self.assertIn("Signed in as", app_src)
        menu_at = app_src.index("if not vin_only:")
        nav_at = app_src.index("sidebar-nav-list")
        sign_out_at = app_src.index('st.button("Sign out"')
        self.assertLess(menu_at, nav_at)
        self.assertLess(nav_at, sign_out_at)
        self.assertIn("nav_page = default_page_for_role(role)", auth_src)

    def test_missing_role_secrets_do_not_break_login(self):
        secrets = {"APP_PASSWORD": "boss", "TECHNICIAN_PASSWORD": "tech-secret"}

        class _Secrets(dict):
            def get(self, key, default=""):
                return dict.get(self, key, default)

        with patch.dict(os.environ, {}, clear=True):
            with patch("lib.app_auth.st") as fake_st:
                fake_st.secrets = _Secrets(secrets)
                fake_st.session_state = {
                    "fixed_ops_role": ROLE_ADVISOR,
                    "fixed_ops_user_label": "Advisor",
                }
                self.assertEqual(_secret("ADVISOR_PASSWORD"), "")
                self.assertEqual(_secret("WARRANTY_ADMIN_PASSWORD"), "")
                self.assertTrue(auth_enabled())
                self.assertEqual(_match_password("boss"), (ROLE_ADMIN, "Admin"))
                self.assertEqual(_match_password("tech-secret")[0], ROLE_TECHNICIAN)
                self.assertIsNone(_match_password("advisor-secret"))
                self.assertEqual(current_user_label(), "Advisor")

                fake_st.secrets = _Secrets({"ADVISOR_PASSWORD": "advisor-secret"})
                fake_st.session_state = {
                    "fixed_ops_role": ROLE_WARRANTY_ADMIN,
                    "fixed_ops_user_label": "Warranty Admin",
                }
                self.assertTrue(auth_enabled())
                self.assertEqual(
                    _match_password("advisor-secret"),
                    (ROLE_ADVISOR, "Advisor"),
                )
                self.assertEqual(current_user_label(), "Warranty Admin")

                class _BrokenSecrets:
                    def get(self, key, default=""):
                        raise Exception("no secrets file")

                fake_st.secrets = _BrokenSecrets()
                self.assertEqual(_secret("WARRANTY_ADMIN_PASSWORD"), "")
                self.assertEqual(_secret("ADVISOR_PASSWORD"), "")

    def test_env_secret_wins_over_empty_streamlit_secrets(self):
        with patch.dict(os.environ, {"APP_PASSWORD": "env-boss"}, clear=False):
            self.assertEqual(_secret("APP_PASSWORD"), "env-boss")

    def test_app_stays_locked_until_a_password_is_set_and_entered(self):
        self.assertFalse(session_may_proceed(password_configured=False, authenticated=False))
        self.assertFalse(session_may_proceed(password_configured=False, authenticated=True))
        self.assertFalse(session_may_proceed(password_configured=True, authenticated=False))
        self.assertTrue(session_may_proceed(password_configured=True, authenticated=True))

    def test_password_warning_when_database_is_public(self):
        self.assertTrue(needs_password_warning(database_configured=True, auth_on=False))
        self.assertFalse(needs_password_warning(database_configured=True, auth_on=True))
        self.assertFalse(needs_password_warning(database_configured=False, auth_on=False))

    def test_admin_totp_gates_only_the_main_admin_when_secret_is_set(self):
        secret = generate_totp_secret()
        self.assertTrue(admin_login_requires_totp(ROLE_ADMIN, totp_secret=secret))
        self.assertFalse(admin_login_requires_totp(ROLE_ADMIN, totp_secret=""))
        self.assertFalse(admin_login_requires_totp(ROLE_PARTS_MANAGER, totp_secret=secret))
        self.assertFalse(admin_login_requires_totp(ROLE_TECHNICIAN, totp_secret=secret))
        self.assertFalse(admin_login_requires_totp(ROLE_ADVISOR, totp_secret=secret))
        self.assertFalse(admin_login_requires_totp(ROLE_WARRANTY_ADMIN, totp_secret=secret))

    def test_missing_admin_totp_secret_does_not_enable_2fa(self):
        class _Secrets(dict):
            def get(self, key, default=""):
                return dict.get(self, key, default)

        with patch.dict(os.environ, {}, clear=True):
            with patch("lib.app_auth.st") as fake_st:
                fake_st.secrets = _Secrets({"APP_PASSWORD": "boss"})
                self.assertFalse(admin_totp_enabled())
                self.assertFalse(admin_totp_secret_invalid())
                fake_st.secrets = _Secrets(
                    {"APP_PASSWORD": "boss", "ADMIN_TOTP_SECRET": generate_totp_secret()}
                )
                self.assertTrue(admin_totp_enabled())
                self.assertEqual(admin_totp_status(), TOTP_STATUS_READY)
                fake_st.secrets = _Secrets(
                    {"APP_PASSWORD": "boss", "ADMIN_TOTP_SECRET": "not-a-valid-key"}
                )
                self.assertFalse(admin_totp_enabled())
                self.assertTrue(admin_totp_secret_invalid())
                self.assertEqual(admin_totp_status(), TOTP_STATUS_INVALID)
                self.assertTrue(admin_totp_blocks_admin_login())

                class _BrokenSecrets:
                    def get(self, key, default=""):
                        raise RuntimeError("secrets unavailable")

                fake_st.secrets = _BrokenSecrets()
                self.assertEqual(admin_totp_status(), TOTP_STATUS_UNREADABLE)
                self.assertTrue(admin_totp_blocks_admin_login())
                self.assertFalse(admin_totp_enabled())

                class _MissingSecrets:
                    def get(self, key, default=""):
                        raise type("StreamlitSecretNotFoundError", (Exception,), {})()

                fake_st.secrets = _MissingSecrets()
                self.assertEqual(admin_totp_status(), TOTP_STATUS_ABSENT)
                self.assertFalse(admin_totp_blocks_admin_login())

    def test_sign_out_clears_admin_2fa_session_keys(self):
        auth_src = (Path(__file__).resolve().parent.parent / "lib" / "app_auth.py").read_text()
        app_src = (Path(__file__).resolve().parent.parent / "app.py").read_text()
        self.assertIn("fixed_ops_admin_2fa_pending", auth_src)
        self.assertIn("Authenticator code", auth_src)
        self.assertIn("fixed_ops_admin_2fa_clear_cookie", auth_src)
        self.assertIn("remember_decision", auth_src)
        self.assertIn("admin_2fa_setup_needed()", app_src)
        self.assertIn("render_admin_2fa_setup()", app_src)
        self.assertIn("ADMIN_TOTP_SECRET", (Path(__file__).resolve().parent.parent / "lib" / "admin_totp.py").read_text())

        class _State(dict):
            def pop(self, key, default=None):
                return dict.pop(self, key, default)

        state = _State(
            {
                "fixed_ops_authenticated": True,
                "fixed_ops_role": ROLE_ADMIN,
                "fixed_ops_user_label": "Admin",
                "fixed_ops_admin_2fa_pending": True,
                "fixed_ops_admin_2fa_failures": 2,
                "fixed_ops_admin_2fa_setup_secret": "ABC",
                "nav_page": "Home",
            }
        )
        with patch("lib.app_auth.st") as fake_st:
            fake_st.session_state = state
            sign_out()
        self.assertNotIn("fixed_ops_authenticated", state)
        self.assertNotIn("fixed_ops_admin_2fa_pending", state)
        self.assertNotIn("fixed_ops_admin_2fa_failures", state)
        self.assertNotIn("fixed_ops_admin_2fa_setup_secret", state)
        self.assertNotIn("nav_page", state)


if __name__ == "__main__":
    unittest.main()
