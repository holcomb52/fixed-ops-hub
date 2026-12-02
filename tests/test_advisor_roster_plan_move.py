"""Moving Shane Bueschel to New Advisors must survive the old guarantee snap-back."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import lib.advisor_roster as roster_mod
from lib.advisor_payroll_calc import (
    PLAN_NEW_ADVISORS,
    PLAN_NEW_ADVISORS_GUARANTEE,
    PLAN_SEASONED,
)
from lib.advisor_roster import (
    GUARANTEE_ROSTER_ADVISORS,
    change_advisor_plan,
    ensure_guarantee_roster_advisors,
    load_roster,
    roster_from_saved_data,
    save_roster,
    serialize_roster,
)


def _saved_roster() -> dict:
    return {
        PLAN_SEASONED: [
            {
                "name": "Tom LeBlanc",
                "plan_type": PLAN_SEASONED,
                "advisor_id": "049",
                "weekly_guarantee": 1000.0,
                "guarantee_expires": "",
            },
            {
                "name": "Richard Maldonado",
                "plan_type": PLAN_SEASONED,
                "advisor_id": "3490",
                "weekly_guarantee": 1000.0,
                "guarantee_expires": "",
            },
        ],
        PLAN_NEW_ADVISORS: [
            {
                "name": "Matthew Garrigan",
                "plan_type": PLAN_NEW_ADVISORS,
                "advisor_id": "3809",
                "weekly_guarantee": 1000.0,
                "guarantee_expires": "",
            },
            {
                "name": "Shane Smith",
                "plan_type": PLAN_NEW_ADVISORS,
                "advisor_id": "1111",
                "weekly_guarantee": 1000.0,
                "guarantee_expires": "",
            },
        ],
        PLAN_NEW_ADVISORS_GUARANTEE: [
            {
                "name": "Shane Bueschel",
                "plan_type": PLAN_NEW_ADVISORS_GUARANTEE,
                "advisor_id": "3859",
                "weekly_guarantee": 1000.0,
                "guarantee_expires": "",
            },
            {
                "name": "Alex Rivera",
                "plan_type": PLAN_NEW_ADVISORS_GUARANTEE,
                "advisor_id": "9999",
                "weekly_guarantee": 1000.0,
                "guarantee_expires": "2026-12-31",
            },
        ],
    }


def _fingerprint(roster) -> list:
    rows = []
    for plan, people in roster.items():
        for row in people:
            rows.append((plan, row.name, row.plan_type, row.advisor_id, row.guarantee_expires))
    return sorted(rows)


def _find(roster, name: str):
    for plan, people in roster.items():
        for index, row in enumerate(people):
            if row.name == name:
                return plan, index, row
    raise AssertionError(f"{name} not on roster")


class _SessionState(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value

    def __delattr__(self, name):
        try:
            del self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class AdvisorPlanMoveTests(unittest.TestCase):
    def test_shane_is_not_locked_to_the_guarantee_plan(self):
        self.assertNotIn("Shane Bueschel", GUARANTEE_ROSTER_ADVISORS)

    def test_change_to_new_advisors_survives_ensure(self):
        roster = roster_from_saved_data(_saved_roster())
        before = _fingerprint(roster)
        self.assertFalse(ensure_guarantee_roster_advisors(roster))
        self.assertEqual(_fingerprint(roster), before)
        self.assertEqual(_find(roster, "Shane Bueschel")[0], PLAN_NEW_ADVISORS_GUARANTEE)

        plan, index, _row = _find(roster, "Shane Bueschel")
        ok, message = change_advisor_plan(roster, plan, index, PLAN_NEW_ADVISORS)
        self.assertTrue(ok)
        self.assertIn("New Advisors", message)

        others_before = [item for item in _fingerprint(roster) if item[1] != "Shane Bueschel"]
        self.assertFalse(ensure_guarantee_roster_advisors(roster))

        plan, _index, row = _find(roster, "Shane Bueschel")
        self.assertEqual(plan, PLAN_NEW_ADVISORS)
        self.assertEqual(row.plan_type, PLAN_NEW_ADVISORS)
        self.assertEqual(row.name, "Shane Bueschel")
        self.assertEqual(row.advisor_id, "3859")
        self.assertEqual(
            [item for item in _fingerprint(roster) if item[1] != "Shane Bueschel"],
            others_before,
        )
        smith_plan, _index, smith = _find(roster, "Shane Smith")
        self.assertEqual(smith_plan, PLAN_NEW_ADVISORS)
        self.assertEqual(smith.name, "Shane Smith")
        self.assertEqual(smith.advisor_id, "1111")
        alex_plan, _index, alex = _find(roster, "Alex Rivera")
        self.assertEqual(alex_plan, PLAN_NEW_ADVISORS_GUARANTEE)
        self.assertEqual(alex.guarantee_expires, "2026-12-31")
        self.assertEqual(_find(roster, "Tom LeBlanc")[0], PLAN_SEASONED)
        self.assertEqual(_find(roster, "Matthew Garrigan")[0], PLAN_NEW_ADVISORS)

    def test_blank_advisor_id_is_filled_without_changing_plan_or_name(self):
        data = _saved_roster()
        data[PLAN_NEW_ADVISORS].append(
            {
                "name": "Shane Bueschel",
                "plan_type": PLAN_NEW_ADVISORS,
                "advisor_id": "",
            }
        )
        data[PLAN_NEW_ADVISORS_GUARANTEE] = [
            row
            for row in data[PLAN_NEW_ADVISORS_GUARANTEE]
            if row["name"] != "Shane Bueschel"
        ]
        data[PLAN_SEASONED][0]["advisor_id"] = ""
        roster = roster_from_saved_data(data)

        self.assertTrue(ensure_guarantee_roster_advisors(roster))

        plan, _index, row = _find(roster, "Shane Bueschel")
        self.assertEqual(plan, PLAN_NEW_ADVISORS)
        self.assertEqual(row.plan_type, PLAN_NEW_ADVISORS)
        self.assertEqual(row.name, "Shane Bueschel")
        self.assertEqual(row.advisor_id, "3859")
        tom_plan, _index, tom = _find(roster, "Tom LeBlanc")
        self.assertEqual(tom_plan, PLAN_SEASONED)
        self.assertEqual(tom.advisor_id, "")
        self.assertEqual(_find(roster, "Alex Rivera")[0], PLAN_NEW_ADVISORS_GUARANTEE)
        _smith_plan, _smith_index, smith = _find(roster, "Shane Smith")
        self.assertEqual(_smith_plan, PLAN_NEW_ADVISORS)
        self.assertEqual(smith.name, "Shane Smith")

    def test_load_roster_keeps_new_advisors_plan(self):
        roster = roster_from_saved_data(_saved_roster())
        plan, index, _row = _find(roster, "Shane Bueschel")
        change_advisor_plan(roster, plan, index, PLAN_NEW_ADVISORS)
        payload = serialize_roster(roster)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "advisor_roster.json"
            with patch.object(roster_mod, "ROSTER_PATH", path), patch(
                "lib.roster_supabase_sync.load_roster_data", return_value=payload
            ), patch(
                "lib.roster_supabase_sync.save_roster_data",
                side_effect=AssertionError("load must not snap Shane back and save"),
            ):
                loaded = load_roster()

            self.assertFalse(path.exists())

        plan, _index, row = _find(loaded, "Shane Bueschel")
        self.assertEqual(plan, PLAN_NEW_ADVISORS)
        self.assertEqual(row.advisor_id, "3859")
        self.assertEqual(row.name, "Shane Bueschel")
        self.assertEqual(_find(loaded, "Alex Rivera")[0], PLAN_NEW_ADVISORS_GUARANTEE)
        self.assertEqual(_find(loaded, "Shane Smith")[2].name, "Shane Smith")
        self.assertEqual(_find(loaded, "Tom LeBlanc")[0], PLAN_SEASONED)

    def test_save_roundtrip_disk_and_supabase_keeps_plan(self):
        roster = roster_from_saved_data(_saved_roster())
        plan, index, _row = _find(roster, "Shane Bueschel")
        change_advisor_plan(roster, plan, index, PLAN_NEW_ADVISORS)
        stored = {}

        def save_remote(key, data, session_error_key=""):
            stored["key"] = key
            stored["data"] = copy.deepcopy(data)
            stored["saves"] = stored.get("saves", 0) + 1
            return True, ""

        def load_remote(key):
            return stored.get("data")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "advisor_roster.json"
            with patch.object(roster_mod, "ROSTER_PATH", path), patch(
                "lib.roster_supabase_sync.save_roster_data", side_effect=save_remote
            ), patch("lib.roster_supabase_sync.load_roster_data", side_effect=load_remote):
                save_roster(roster)
                on_disk = json.loads(path.read_text())
                from_remote = load_roster()
                stored["data"] = None
                from_disk = load_roster()

        self.assertEqual(stored["key"], "advisors")
        self.assertEqual(stored["saves"], 1)
        for saved in (on_disk, serialize_roster(from_remote), serialize_roster(from_disk)):
            names = {row["name"]: row for row in saved[PLAN_NEW_ADVISORS]}
            self.assertEqual(names["Shane Bueschel"]["plan_type"], PLAN_NEW_ADVISORS)
            self.assertEqual(names["Shane Bueschel"]["advisor_id"], "3859")
            self.assertNotIn(
                "Shane Bueschel",
                {row["name"] for row in saved[PLAN_NEW_ADVISORS_GUARANTEE]},
            )
            guarantee = {row["name"]: row for row in saved[PLAN_NEW_ADVISORS_GUARANTEE]}
            self.assertEqual(guarantee["Alex Rivera"]["guarantee_expires"], "2026-12-31")
            self.assertEqual(names["Shane Smith"]["name"], "Shane Smith")

    def test_load_fills_blank_id_without_moving_off_new_advisors(self):
        data = _saved_roster()
        data[PLAN_NEW_ADVISORS].append(
            {"name": "Shane Bueschel", "plan_type": PLAN_NEW_ADVISORS, "advisor_id": ""}
        )
        data[PLAN_NEW_ADVISORS_GUARANTEE] = [
            row for row in data[PLAN_NEW_ADVISORS_GUARANTEE] if row["name"] != "Shane Bueschel"
        ]
        saved_payloads = []

        def save_remote(key, data, session_error_key=""):
            saved_payloads.append(copy.deepcopy(data))
            return True, ""

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "advisor_roster.json"
            with patch.object(roster_mod, "ROSTER_PATH", path), patch(
                "lib.roster_supabase_sync.load_roster_data", return_value=data
            ), patch("lib.roster_supabase_sync.save_roster_data", side_effect=save_remote):
                loaded = load_roster()
                on_disk = json.loads(path.read_text())

        plan, _index, row = _find(loaded, "Shane Bueschel")
        self.assertEqual(plan, PLAN_NEW_ADVISORS)
        self.assertEqual(row.advisor_id, "3859")
        self.assertEqual(len(saved_payloads), 1)
        for payload in (saved_payloads[0], on_disk):
            match = [item for item in payload[PLAN_NEW_ADVISORS] if item["name"] == "Shane Bueschel"]
            self.assertEqual(len(match), 1)
            self.assertEqual(match[0]["advisor_id"], "3859")
            self.assertEqual(match[0]["plan_type"], PLAN_NEW_ADVISORS)
            self.assertNotIn(
                "Shane Bueschel",
                {item["name"] for item in payload[PLAN_NEW_ADVISORS_GUARANTEE]},
            )

    def test_session_init_does_not_snap_back(self):
        from views.advisor_payroll_helpers import init_advisor_payroll_session

        roster = roster_from_saved_data(_saved_roster())
        plan, index, _row = _find(roster, "Shane Bueschel")
        change_advisor_plan(roster, plan, index, PLAN_NEW_ADVISORS)
        session = _SessionState(advisor_roster=roster)
        st = SimpleNamespace(session_state=session)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "advisor_roster.json"
            with patch.object(roster_mod, "ROSTER_PATH", path), patch(
                "lib.roster_supabase_sync.save_roster_data",
                side_effect=AssertionError("session init must not save a snap-back"),
            ), patch("views.advisor_payroll_helpers.st", st):
                init_advisor_payroll_session()
            self.assertFalse(path.exists())

        plan, _index, row = _find(session.advisor_roster, "Shane Bueschel")
        self.assertEqual(plan, PLAN_NEW_ADVISORS)
        self.assertEqual(row.name, "Shane Bueschel")
        self.assertEqual(row.advisor_id, "3859")
        self.assertEqual(_find(session.advisor_roster, "Alex Rivera")[0], PLAN_NEW_ADVISORS_GUARANTEE)
        self.assertEqual(_find(session.advisor_roster, "Shane Smith")[2].name, "Shane Smith")

    def test_session_init_cold_load_keeps_new_advisors_plan(self):
        from views.advisor_payroll_helpers import init_advisor_payroll_session

        roster = roster_from_saved_data(_saved_roster())
        plan, index, _row = _find(roster, "Shane Bueschel")
        change_advisor_plan(roster, plan, index, PLAN_NEW_ADVISORS)
        payload = serialize_roster(roster)
        session = _SessionState()
        st = SimpleNamespace(session_state=session)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "advisor_roster.json"
            with patch.object(roster_mod, "ROSTER_PATH", path), patch(
                "lib.roster_supabase_sync.load_roster_data", return_value=payload
            ), patch(
                "lib.roster_supabase_sync.save_roster_data",
                side_effect=AssertionError("cold session init must not snap Shane back"),
            ), patch("views.advisor_payroll_helpers.st", st):
                init_advisor_payroll_session()

        plan, _index, row = _find(session.advisor_roster, "Shane Bueschel")
        self.assertEqual(plan, PLAN_NEW_ADVISORS)
        self.assertEqual(row.advisor_id, "3859")
        self.assertEqual(_find(session.advisor_roster, "Richard Maldonado")[0], PLAN_SEASONED)


if __name__ == "__main__":
    unittest.main()
