"""TOTP helpers for the Fixed Ops Hub admin login."""

from __future__ import annotations

import unittest

from lib.admin_totp import (
    ADMIN_TOTP_MAX_ATTEMPTS,
    current_totp_code,
    generate_totp_secret,
    normalize_totp_code,
    normalize_totp_secret,
    totp_attempts_exhausted,
    totp_attempts_remaining,
    totp_provisioning_uri,
    totp_qr_png_bytes,
    totp_secret_is_usable,
    verify_totp_code,
)

# RFC 6238 Appendix B SHA-1 seed, encoded as base32 for authenticator apps.
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


class AdminTotpTests(unittest.TestCase):
    def test_rfc_6238_sha1_six_digit_vector(self):
        self.assertEqual(current_totp_code(RFC_SECRET, for_time=59), "287082")
        self.assertTrue(verify_totp_code(RFC_SECRET, "287082", for_time=59))

    def test_accepts_spaces_in_secret_and_code(self):
        self.assertEqual(normalize_totp_secret("gezd gnbv gy3t qojq gezd gnbv gy3t qojq"), RFC_SECRET)
        self.assertEqual(normalize_totp_code("287 082"), "287082")
        self.assertTrue(verify_totp_code("GEZD GNBV GY3T QOJQ GEZD GNBV GY3T QOJQ", "287 082", for_time=59))

    def test_wrong_code_is_rejected(self):
        self.assertFalse(verify_totp_code(RFC_SECRET, "000000", for_time=59))
        self.assertFalse(verify_totp_code(RFC_SECRET, "28708", for_time=59))
        self.assertFalse(verify_totp_code(RFC_SECRET, "", for_time=59))
        self.assertFalse(verify_totp_code("", "287082", for_time=59))

    def test_clock_drift_of_one_step_is_accepted(self):
        now = 1_111_111_110
        previous = current_totp_code(RFC_SECRET, for_time=now - 30)
        upcoming = current_totp_code(RFC_SECRET, for_time=now + 30)
        too_old = current_totp_code(RFC_SECRET, for_time=now - 90)
        too_new = current_totp_code(RFC_SECRET, for_time=now + 90)
        self.assertTrue(verify_totp_code(RFC_SECRET, previous, for_time=now, valid_window=1))
        self.assertTrue(verify_totp_code(RFC_SECRET, upcoming, for_time=now, valid_window=1))
        self.assertFalse(verify_totp_code(RFC_SECRET, too_old, for_time=now, valid_window=1))
        self.assertFalse(verify_totp_code(RFC_SECRET, too_new, for_time=now, valid_window=1))

    def test_generated_secret_round_trip(self):
        secret = generate_totp_secret()
        self.assertTrue(totp_secret_is_usable(secret))
        code = current_totp_code(secret, for_time=1_700_000_000)
        self.assertTrue(verify_totp_code(secret, code, for_time=1_700_000_000))
        uri = totp_provisioning_uri(secret)
        self.assertTrue(uri.startswith("otpauth://totp/"))
        self.assertIn("Fixed", uri)
        png = totp_qr_png_bytes(uri)
        self.assertTrue(png.startswith(b"\x89PNG"))

    def test_unusable_secrets_are_rejected(self):
        self.assertFalse(totp_secret_is_usable(""))
        self.assertFalse(totp_secret_is_usable("short"))
        self.assertFalse(totp_secret_is_usable("not-base32-!!!!"))
        self.assertFalse(totp_secret_is_usable("0189"))  # 0, 1, 8, 9 are not base32

    def test_attempt_limit_helpers(self):
        self.assertEqual(totp_attempts_remaining(0), ADMIN_TOTP_MAX_ATTEMPTS)
        self.assertEqual(totp_attempts_remaining(4), 1)
        self.assertEqual(totp_attempts_remaining(5), 0)
        self.assertFalse(totp_attempts_exhausted(4))
        self.assertTrue(totp_attempts_exhausted(5))


if __name__ == "__main__":
    unittest.main()
