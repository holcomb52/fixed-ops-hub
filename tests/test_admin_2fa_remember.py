"""Remembered admin 2FA checks: Eastern day, IP, and signed cookie."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from lib.admin_2fa_remember import (
    REASON_NETWORK,
    REASON_NEW_DAY,
    build_remember_cookie,
    client_ip_from_headers,
    cookie_is_authentic,
    eastern_calendar_date,
    remember_decision,
)

SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
OTHER_SECRET = "MFRGGZDFMZTWQ2LKNFXG65DIMVZGK3TU"
IP = "203.0.113.10"
OTHER_IP = "198.51.100.20"


class Admin2faRememberTests(unittest.TestCase):
    def test_eastern_midnight_boundary_in_standard_time(self):
        # 2026-01-02 04:59 UTC is still 2026-01-01 23:59 in America/New_York (EST).
        before = datetime(2026, 1, 2, 4, 59, tzinfo=timezone.utc)
        after = datetime(2026, 1, 2, 5, 0, tzinfo=timezone.utc)
        self.assertEqual(eastern_calendar_date(before), "2026-01-01")
        self.assertEqual(eastern_calendar_date(after), "2026-01-02")

    def test_eastern_midnight_boundary_during_daylight_time(self):
        # 2026-07-02 03:59 UTC is still 2026-07-01 23:59 in America/New_York (EDT).
        before = datetime(2026, 7, 2, 3, 59, tzinfo=timezone.utc)
        after = datetime(2026, 7, 2, 4, 0, tzinfo=timezone.utc)
        self.assertEqual(eastern_calendar_date(before), "2026-07-01")
        self.assertEqual(eastern_calendar_date(after), "2026-07-02")

    def test_dst_spring_forward_keeps_the_eastern_calendar_day(self):
        # 2026-03-08: clocks jump from 2:00 to 3:00 Eastern.
        before = datetime(2026, 3, 8, 6, 59, tzinfo=timezone.utc)  # 1:59 EST
        after = datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc)  # 3:00 EDT
        self.assertEqual(eastern_calendar_date(before), "2026-03-08")
        self.assertEqual(eastern_calendar_date(after), "2026-03-08")

    def test_dst_fall_back_keeps_the_eastern_calendar_day(self):
        # 2026-11-01: 1:30 occurs twice. Both instants are still that Eastern date.
        first = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)  # 1:30 EDT
        second = datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)  # 1:30 EST
        self.assertEqual(eastern_calendar_date(first), "2026-11-01")
        self.assertEqual(eastern_calendar_date(second), "2026-11-01")
        next_day = datetime(2026, 11, 2, 5, 0, tzinfo=timezone.utc)  # midnight EST
        self.assertEqual(eastern_calendar_date(next_day), "2026-11-02")

    def test_same_ip_on_a_new_day_asks_again(self):
        yesterday = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
        today = datetime(2026, 1, 2, 18, 0, tzinfo=timezone.utc)
        cookie = build_remember_cookie(totp_secret=SECRET, client_ip=IP, now=yesterday)
        skip, reason = remember_decision(
            cookie_value=cookie,
            totp_secret=SECRET,
            client_ip=IP,
            now=today,
        )
        self.assertFalse(skip)
        self.assertEqual(reason, REASON_NEW_DAY)

    def test_ip_change_mid_day_asks_again(self):
        now = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
        cookie = build_remember_cookie(totp_secret=SECRET, client_ip=IP, now=now)
        skip, reason = remember_decision(
            cookie_value=cookie,
            totp_secret=SECRET,
            client_ip=OTHER_IP,
            now=now,
        )
        self.assertFalse(skip)
        self.assertEqual(reason, REASON_NETWORK)

    def test_same_day_and_ip_skips_the_code(self):
        now = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
        cookie = build_remember_cookie(totp_secret=SECRET, client_ip=IP, now=now)
        skip, reason = remember_decision(
            cookie_value=cookie,
            totp_secret=SECRET,
            client_ip=IP,
            now=now,
        )
        self.assertTrue(skip)
        self.assertEqual(reason, "")

    def test_x_forwarded_for_uses_the_first_hop(self):
        headers = {
            "X-Forwarded-For": "203.0.113.10, 10.0.0.1, 10.0.0.2",
            "X-Real-Ip": "198.51.100.20",
        }
        self.assertEqual(client_ip_from_headers(headers), "203.0.113.10")

    def test_x_real_ip_is_used_when_forwarded_for_is_missing(self):
        self.assertEqual(client_ip_from_headers({"X-Real-Ip": "198.51.100.20"}), "198.51.100.20")

    def test_missing_ip_headers_fail_closed(self):
        self.assertEqual(client_ip_from_headers({}), "")
        now = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
        cookie = build_remember_cookie(totp_secret=SECRET, client_ip=IP, now=now)
        skip, reason = remember_decision(
            cookie_value=cookie,
            totp_secret=SECRET,
            client_ip="",
            now=now,
        )
        self.assertFalse(skip)
        self.assertEqual(reason, "")

    def test_tampered_cookie_is_rejected(self):
        now = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
        cookie = build_remember_cookie(totp_secret=SECRET, client_ip=IP, now=now)
        tampered = cookie[:-1] + ("0" if cookie[-1] != "0" else "1")
        self.assertFalse(cookie_is_authentic(tampered, SECRET))
        skip, reason = remember_decision(
            cookie_value=tampered,
            totp_secret=SECRET,
            client_ip=IP,
            now=now,
        )
        self.assertFalse(skip)
        self.assertEqual(reason, "")

    def test_secret_rotation_invalidates_the_cookie(self):
        now = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
        cookie = build_remember_cookie(totp_secret=SECRET, client_ip=IP, now=now)
        self.assertTrue(cookie_is_authentic(cookie, SECRET))
        self.assertFalse(cookie_is_authentic(cookie, OTHER_SECRET))
        skip, _reason = remember_decision(
            cookie_value=cookie,
            totp_secret=OTHER_SECRET,
            client_ip=IP,
            now=now,
        )
        self.assertFalse(skip)


if __name__ == "__main__":
    unittest.main()
