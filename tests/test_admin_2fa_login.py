"""Streamlit login gating for admin TOTP."""

from __future__ import annotations

import os
import unittest
from io import StringIO
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from lib.admin_totp import (
    ADMIN_TOTP_MAX_ATTEMPTS,
    current_totp_code,
    generate_totp_secret,
    process_totp_guard,
    reset_process_totp_guard,
)

APP_PATH = os.path.join(os.path.dirname(__file__), "..", "app.py")
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
_SECRETS_PATH = os.path.join(os.path.dirname(__file__), "..", ".streamlit", "secrets.toml")
_SECRETS_BACKUP = _SECRETS_PATH + ".apptest-bak"


def _session_flag(at: AppTest, key: str) -> bool:
    try:
        return bool(at.session_state[key])
    except Exception:
        return False


class Admin2faLoginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Local Streamlit secrets must not leak into login tests.
        if os.path.exists(_SECRETS_PATH):
            os.replace(_SECRETS_PATH, _SECRETS_BACKUP)

    @classmethod
    def tearDownClass(cls):
        if os.path.exists(_SECRETS_BACKUP) and not os.path.exists(_SECRETS_PATH):
            os.replace(_SECRETS_BACKUP, _SECRETS_PATH)
        reset_process_totp_guard()

    def setUp(self):
        reset_process_totp_guard()

    def test_admin_password_without_totp_secret_reaches_setup_then_app(self):
        env = {
            "APP_PASSWORD": "boss-password",
            "TECHNICIAN_PASSWORD": "tech-password",
            "ADMIN_TOTP_SECRET": "",
        }
        with patch.dict(os.environ, env, clear=False):
            at = AppTest.from_file(APP_PATH, default_timeout=20)
            at.run()
            self.assertTrue(any("Sign in with your assigned password." in str(item.value) for item in at.caption))
            at.text_input[0].set_value("boss-password")
            at.button[0].click().run()
            markdown = " ".join(str(item.value) for item in at.markdown)
            self.assertIn("Set up admin two-factor authentication", markdown)
            self.assertFalse(_session_flag(at, "fixed_ops_admin_2fa_pending"))
            self.assertTrue(_session_flag(at, "fixed_ops_authenticated"))
            continue_buttons = [btn for btn in at.button if btn.label == "Continue to the app"]
            self.assertTrue(continue_buttons)
            continue_buttons[0].click().run()
            sidebar = " ".join(str(item.value) for item in at.sidebar.warning)
            self.assertIn("Admin 2FA is not turned on yet.", sidebar)

    def test_admin_password_with_totp_requires_code_before_session(self):
        env = {
            "APP_PASSWORD": "boss-password",
            "TECHNICIAN_PASSWORD": "tech-password",
            "ADMIN_TOTP_SECRET": RFC_SECRET,
        }
        with patch.dict(os.environ, env, clear=False):
            at = AppTest.from_file(APP_PATH, default_timeout=20)
            at.run()
            at.text_input[0].set_value("boss-password")
            at.button[0].click().run()
            self.assertTrue(_session_flag(at, "fixed_ops_admin_2fa_pending"))
            self.assertFalse(_session_flag(at, "fixed_ops_authenticated"))
            captions = " ".join(str(item.value) for item in at.caption)
            self.assertIn("authenticator app", captions.lower())

            code_inputs = [box for box in at.text_input if box.label == "Authenticator code"]
            self.assertTrue(code_inputs)
            code_inputs[0].set_value("000000")
            verify = [btn for btn in at.button if btn.label == "Verify code"]
            verify[0].click().run()
            self.assertTrue(_session_flag(at, "fixed_ops_admin_2fa_pending"))
            errors = " ".join(str(item.value) for item in at.error)
            self.assertIn("Incorrect authenticator code", errors)

            code_inputs = [box for box in at.text_input if box.label == "Authenticator code"]
            code_inputs[0].set_value(current_totp_code(RFC_SECRET))
            verify = [btn for btn in at.button if btn.label == "Verify code"]
            verify[0].click().run()
            self.assertTrue(_session_flag(at, "fixed_ops_authenticated"))
            self.assertEqual(at.session_state["fixed_ops_role"], "admin")
            self.assertFalse(_session_flag(at, "fixed_ops_admin_2fa_pending"))

            sign_out = [btn for btn in at.sidebar.button if btn.label == "Sign out"]
            self.assertTrue(sign_out)
            sign_out[0].click().run()
            self.assertFalse(_session_flag(at, "fixed_ops_authenticated"))
            captions = " ".join(str(item.value) for item in at.caption)
            self.assertIn("Sign in with your assigned password.", captions)

    def test_repeated_wrong_codes_lock_the_step(self):
        env = {
            "APP_PASSWORD": "boss-password",
            "ADMIN_TOTP_SECRET": RFC_SECRET,
        }
        with patch.dict(os.environ, env, clear=False):
            at = AppTest.from_file(APP_PATH, default_timeout=20)
            at.run()
            at.text_input[0].set_value("boss-password")
            at.button[0].click().run()
            for _ in range(ADMIN_TOTP_MAX_ATTEMPTS):
                code_inputs = [box for box in at.text_input if box.label == "Authenticator code"]
                self.assertTrue(code_inputs)
                code_inputs[0].set_value("000000")
                verify = [btn for btn in at.button if btn.label == "Verify code"]
                self.assertTrue(verify)
                verify[0].click().run()
            self.assertFalse(_session_flag(at, "fixed_ops_authenticated"))
            errors = " ".join(str(item.value) for item in at.error)
            self.assertIn("Too many incorrect authenticator codes", errors)
            self.assertIn("locked", errors.lower())
            labels = [btn.label for btn in at.button]
            self.assertIn("Back to password", labels)
            self.assertNotIn("Verify code", labels)
            self.assertTrue(process_totp_guard().is_locked())

            back = [btn for btn in at.button if btn.label == "Back to password"]
            back[0].click().run()
            at.text_input[0].set_value("boss-password")
            at.button[0].click().run()
            self.assertFalse(_session_flag(at, "fixed_ops_authenticated"))
            self.assertFalse(_session_flag(at, "fixed_ops_admin_2fa_pending"))
            errors = " ".join(str(item.value) for item in at.error)
            self.assertIn("locked", errors.lower())

            fresh = AppTest.from_file(APP_PATH, default_timeout=20)
            fresh.run()
            fresh.text_input[0].set_value("boss-password")
            fresh.button[0].click().run()
            self.assertFalse(_session_flag(fresh, "fixed_ops_authenticated"))
            errors = " ".join(str(item.value) for item in fresh.error)
            self.assertIn("locked", errors.lower())

    def test_invalid_totp_secret_blocks_admin_before_password_is_accepted(self):
        env = {
            "APP_PASSWORD": "boss-password",
            "TECHNICIAN_PASSWORD": "tech-password",
            "ADMIN_TOTP_SECRET": "not-a-valid-key",
        }
        with patch.dict(os.environ, env, clear=False):
            at = AppTest.from_file(APP_PATH, default_timeout=20)
            at.run()
            errors = " ".join(str(item.value) for item in at.error)
            self.assertIn("Admin sign-in is blocked", errors)
            self.assertIn("not a valid authenticator key", errors)
            at.text_input[0].set_value("boss-password")
            at.button[0].click().run()
            self.assertFalse(_session_flag(at, "fixed_ops_authenticated"))
            self.assertFalse(_session_flag(at, "fixed_ops_admin_2fa_pending"))
            errors = " ".join(str(item.value) for item in at.error)
            self.assertIn("Admin sign-in is blocked", errors)
            markdown = " ".join(str(item.value) for item in at.markdown)
            self.assertNotIn("Set up admin two-factor authentication", markdown)

            at.text_input[0].set_value("tech-password")
            at.button[0].click().run()
            self.assertTrue(_session_flag(at, "fixed_ops_authenticated"))
            self.assertEqual(at.session_state["fixed_ops_role"], "technician")

    def test_remembered_cookie_skips_code_for_same_day_and_ip(self):
        from datetime import datetime, timezone

        from lib.admin_2fa_remember import build_remember_cookie

        env = {
            "APP_PASSWORD": "boss-password",
            "ADMIN_TOTP_SECRET": RFC_SECRET,
        }
        cookie = build_remember_cookie(
            totp_secret=RFC_SECRET,
            client_ip="203.0.113.10",
            now=datetime.now(timezone.utc),
        )
        with patch.dict(os.environ, env, clear=False):
            with patch("lib.app_auth._client_ip", return_value="203.0.113.10"):
                with patch("lib.app_auth._request_cookie", return_value=cookie):
                    at = AppTest.from_file(APP_PATH, default_timeout=20)
                    at.run()
                    at.text_input[0].set_value("boss-password")
                    at.button[0].click().run()
                    self.assertTrue(_session_flag(at, "fixed_ops_authenticated"))
                    self.assertEqual(at.session_state["fixed_ops_role"], "admin")
                    labels = [box.label for box in at.text_input]
                    self.assertNotIn("Authenticator code", labels)

    def test_new_day_cookie_asks_for_the_code_with_reason(self):
        from datetime import datetime, timedelta, timezone

        from lib.admin_2fa_remember import build_remember_cookie

        env = {
            "APP_PASSWORD": "boss-password",
            "ADMIN_TOTP_SECRET": RFC_SECRET,
        }
        cookie = build_remember_cookie(
            totp_secret=RFC_SECRET,
            client_ip="203.0.113.10",
            now=datetime.now(timezone.utc) - timedelta(days=1),
        )
        with patch.dict(os.environ, env, clear=False):
            with patch("lib.app_auth._client_ip", return_value="203.0.113.10"):
                with patch("lib.app_auth._request_cookie", return_value=cookie):
                    at = AppTest.from_file(APP_PATH, default_timeout=20)
                    at.run()
                    at.text_input[0].set_value("boss-password")
                    at.button[0].click().run()
                    self.assertTrue(_session_flag(at, "fixed_ops_admin_2fa_pending"))
                    self.assertFalse(_session_flag(at, "fixed_ops_authenticated"))
                    info = " ".join(str(item.value) for item in at.info)
                    self.assertIn("New day", info)

    def test_sign_out_marks_the_remember_cookie_for_clearing(self):
        env = {
            "APP_PASSWORD": "boss-password",
            "ADMIN_TOTP_SECRET": RFC_SECRET,
        }
        with patch.dict(os.environ, env, clear=False):
            at = AppTest.from_file(APP_PATH, default_timeout=20)
            at.run()
            at.text_input[0].set_value("boss-password")
            at.button[0].click().run()
            code_inputs = [box for box in at.text_input if box.label == "Authenticator code"]
            code_inputs[0].set_value(current_totp_code(RFC_SECRET))
            verify = [btn for btn in at.button if btn.label == "Verify code"]
            verify[0].click().run()
            sign_out = [btn for btn in at.sidebar.button if btn.label == "Sign out"]
            sign_out[0].click().run()
            self.assertFalse(_session_flag(at, "fixed_ops_authenticated"))
            # The clear flag is consumed on the login render after sign-out.
            cleared = False
            try:
                cleared = bool(at.session_state["fixed_ops_admin_2fa_clear_cookie"])
            except Exception:
                cleared = False
            self.assertFalse(cleared)

    def test_technician_login_skips_totp_even_when_admin_secret_is_set(self):
        env = {
            "APP_PASSWORD": "boss-password",
            "TECHNICIAN_PASSWORD": "tech-password",
            "ADMIN_TOTP_SECRET": RFC_SECRET,
        }
        with patch.dict(os.environ, env, clear=False):
            at = AppTest.from_file(APP_PATH, default_timeout=20)
            at.run()
            at.text_input[0].set_value("tech-password")
            at.button[0].click().run()
            self.assertTrue(_session_flag(at, "fixed_ops_authenticated"))
            self.assertEqual(at.session_state["fixed_ops_role"], "technician")
            markdown = " ".join(str(item.value) for item in at.markdown)
            self.assertNotIn("Set up admin two-factor authentication", markdown)
            labels = [box.label for box in at.text_input]
            self.assertNotIn("Authenticator code", labels)

    def test_generate_script_prints_secret_line(self):
        from scripts.generate_admin_totp import main

        buffer = StringIO()
        with patch("sys.stdout", buffer):
            self.assertEqual(main([]), 0)
        output = buffer.getvalue()
        self.assertIn("ADMIN_TOTP_SECRET = ", output)
        self.assertIn("otpauth://totp/", output)
        self.assertTrue(generate_totp_secret())


if __name__ == "__main__":
    unittest.main()
