"""Role-based login helpers for Fixed Ops Hub."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from lib.app_auth import (
    PARTS_MANAGER_PAGES,
    ROLE_ADMIN,
    ROLE_PARTS_MANAGER,
    ROLE_TECHNICIAN,
    TECHNICIAN_PAGES,
    allowed_pages,
    clamp_nav_page,
    default_page_for_role,
    needs_password_warning,
    resolve_login,
    session_may_proceed,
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
        for blocked in ("Home", "Payroll", "Warranty Audit", "Parts", "Reports"):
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
        ):
            self.assertIn(name, admin_pages)
        self.assertEqual(clamp_nav_page("Warranty Audit", ROLE_ADMIN), "Warranty Audit")
        parts_pages = allowed_pages(ROLE_PARTS_MANAGER)
        self.assertEqual(parts_pages[0], "Parts")
        self.assertIn("Reports", parts_pages)
        self.assertIn("VIN Documents", parts_pages)
        self.assertNotIn("Payroll", parts_pages)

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


if __name__ == "__main__":
    unittest.main()
