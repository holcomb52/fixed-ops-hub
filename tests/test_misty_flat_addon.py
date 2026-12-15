"""Misty Carver's optional $500.00 payroll add-on."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from lib.earnings_report import _receptionist_lines, summarize_earnings
from lib.receptionist_payroll_calc import (
    MISTY_FLAT_ADDON_AMOUNT,
    ReceptionistPayrollRow,
    calculate_receptionist_payroll,
    flat_addon_checkbox_label,
)
from lib.receptionist_payroll_export_data import build_receptionist_payroll_snapshot
from lib.receptionist_payroll_pdf_export import generate_receptionist_payroll_pdf
from lib.receptionist_payroll_storage import (
    apply_receptionist_snapshot_to_session,
    load_receptionist_payroll_run,
    save_receptionist_payroll_run,
)
from lib.receptionist_roster import (
    default_roster,
    ensure_misty_flat_addon,
    flatten_roster,
    roster_from_saved_data,
)
from views.receptionist_payroll_helpers import (
    all_receptionists_synced,
    rec_key,
    refresh_receptionist_value_store,
)

ROOT = Path(__file__).resolve().parent.parent
PAY_PERIOD = "12/01/26-12/14/26"


class _Session(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value

    def __delattr__(self, name):
        del self[name]


class _FakeStreamlit:
    def __init__(self):
        self.session_state = _Session()


def _misty(**overrides) -> ReceptionistPayrollRow:
    fields = dict(
        name="Misty Carver",
        last_name="CARVER",
        taker_codes=["22CARVERM"],
        appointment_rate=2.0,
        appointments_set=10,
        tires_sold=3,
        spiff=7.0,
        flat_addon_amount=MISTY_FLAT_ADDON_AMOUNT,
        flat_addon_qualified=False,
    )
    fields.update(overrides)
    return ReceptionistPayrollRow(**fields)


def _base_pay() -> float:
    return 10 * 2.0 + 3 * 5.0 + 7.0


def _pdf_text(payload: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(payload))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception:
        return payload.decode("latin-1", errors="ignore")


class MistyFlatAddonTests(unittest.TestCase):
    def test_checkbox_label_is_five_hundred_dollars(self):
        self.assertEqual(flat_addon_checkbox_label(500), "$500.00 bonus")
        self.assertEqual(MISTY_FLAT_ADDON_AMOUNT, 500.0)

    def test_unchecked_leaves_the_total_unchanged(self):
        result = calculate_receptionist_payroll(_misty(flat_addon_qualified=False))
        self.assertEqual(result.flat_addon_pay, 0.0)
        self.assertEqual(result.appointment_pay, 20.0)
        self.assertEqual(result.tire_pay, 15.0)
        self.assertEqual(result.spiff_pay, 7.0)
        self.assertEqual(result.total_pay, _base_pay())

    def test_checked_adds_exactly_500(self):
        result = calculate_receptionist_payroll(_misty(flat_addon_qualified=True))
        self.assertEqual(result.flat_addon_pay, 500.0)
        self.assertEqual(result.appointment_pay, 20.0)
        self.assertEqual(result.tire_pay, 15.0)
        self.assertEqual(result.spiff_pay, 7.0)
        self.assertEqual(result.total_pay, _base_pay() + 500.0)

    def test_other_people_are_unaffected_even_if_flagged(self):
        jennifer = ReceptionistPayrollRow(
            name="Jennifer Cleary",
            appointment_rate=2.0,
            appointments_set=10,
            tires_sold=3,
            spiff=7.0,
            flat_addon_qualified=True,
        )
        result = calculate_receptionist_payroll(jennifer)
        self.assertEqual(jennifer.flat_addon_amount, 0.0)
        self.assertEqual(result.flat_addon_pay, 0.0)
        self.assertEqual(result.total_pay, _base_pay())

    def test_only_misty_is_configured_on_the_default_roster(self):
        rows = flatten_roster(default_roster())
        configured = [row.name for row in rows if float(row.flat_addon_amount or 0) > 0]
        self.assertEqual(configured, ["Misty Carver"])
        misty = next(row for row in rows if row.name == "Misty Carver")
        self.assertEqual(misty.flat_addon_amount, 500.0)
        self.assertFalse(misty.flat_addon_qualified)

    def test_saved_roster_file_configures_only_misty(self):
        data = json.loads((ROOT / "data" / "receptionist_roster.json").read_text())
        configured = [
            item["name"]
            for item in data["receptionist"]
            if float(item.get("flat_addon_amount") or 0) > 0
        ]
        self.assertEqual(configured, ["Misty Carver"])
        self.assertEqual(
            next(item for item in data["receptionist"] if item["name"] == "Misty Carver")[
                "flat_addon_amount"
            ],
            500.0,
        )

    def test_cloud_roster_missing_the_field_still_configures_misty_by_name(self):
        roster = roster_from_saved_data(
            {
                "receptionist": [
                    {
                        "name": "misty carver",
                        "last_name": "CARVER",
                        "taker_codes": ["22CARVERM"],
                        "appointment_rate": 2,
                    },
                    {"name": "Jennifer Cleary", "last_name": "CLEARY", "appointment_rate": 2},
                ]
            }
        )
        by_name = {row.name: row for row in flatten_roster(roster)}
        self.assertEqual(by_name["misty carver"].flat_addon_amount, 500.0)
        self.assertEqual(by_name["Jennifer Cleary"].flat_addon_amount, 0.0)

    def test_backfill_sets_misty_amount_without_touching_others(self):
        roster = {
            "receptionist": [
                ReceptionistPayrollRow("Misty Carver", flat_addon_amount=0),
                ReceptionistPayrollRow("Jennifer Cleary", flat_addon_amount=0, flat_addon_qualified=True),
            ]
        }
        self.assertTrue(ensure_misty_flat_addon(roster))
        self.assertEqual(roster["receptionist"][0].flat_addon_amount, 500.0)
        self.assertEqual(roster["receptionist"][1].flat_addon_amount, 0.0)
        self.assertFalse(ensure_misty_flat_addon(roster))

    def test_addon_is_in_snapshot_totals_pdf_and_earnings(self):
        misty = _misty(flat_addon_qualified=True)
        jennifer = ReceptionistPayrollRow(
            name="Jennifer Cleary",
            appointment_rate=2.0,
            appointments_set=10,
            tires_sold=3,
            spiff=7.0,
            flat_addon_qualified=True,
        )
        employees = [misty, jennifer]
        results = [calculate_receptionist_payroll(row) for row in employees]
        snapshot = build_receptionist_payroll_snapshot(employees, results, PAY_PERIOD)

        self.assertEqual(results[0].total_pay, _base_pay() + 500.0)
        self.assertEqual(results[1].total_pay, _base_pay())
        self.assertEqual(snapshot["employees"][0]["flat_addon_pay"], 500.0)
        self.assertEqual(snapshot["employees"][0]["flat_addon_label"], "$500.00 bonus")
        self.assertEqual(snapshot["employees"][0]["total_pay"], _base_pay() + 500.0)
        self.assertEqual(snapshot["employees"][1]["flat_addon_pay"], 0.0)
        self.assertEqual(snapshot["employees"][1]["total_pay"], _base_pay())
        self.assertEqual(snapshot["grand_total"], _base_pay() * 2 + 500.0)

        pdf = generate_receptionist_payroll_pdf(snapshot)
        self.assertTrue(pdf.startswith(b"%PDF"))
        text = _pdf_text(pdf)
        self.assertIn("$500.00 bonus", text)
        self.assertIn(f"${_base_pay() + 500.0:,.2f}", text)
        self.assertIn(f"${snapshot['grand_total']:,.2f}", text)

        lines = _receptionist_lines(
            {
                "employees": [
                    {"name": row["name"], "total_pay": row["total_pay"]}
                    for row in snapshot["employees"]
                ]
            },
            PAY_PERIOD,
            date(2026, 12, 1),
            date(2026, 12, 14),
        )
        totals = {item.name: item.total_pay for item in summarize_earnings(lines)}
        self.assertEqual(totals["Misty Carver"], _base_pay() + 500.0)
        self.assertEqual(totals["Jennifer Cleary"], _base_pay())

    def test_widget_key_is_unique_per_person(self):
        misty_key = rec_key("Misty Carver", "flat_addon")
        self.assertEqual(misty_key, "rec_misty_carver_flat_addon")
        self.assertNotEqual(misty_key, rec_key("Jennifer Cleary", "flat_addon"))
        neighbor_keys = [
            rec_key("Misty Carver", field)
            for field in (
                "appointments_set",
                "tires_sold",
                "warranty_bonus",
                "stretch_bonus",
                "flat_addon",
                "spiff",
                "notes",
                "csi_tier",
            )
        ]
        self.assertEqual(len(neighbor_keys), len(set(neighbor_keys)))
        view = (ROOT / "views" / "payroll_receptionists.py").read_text()
        self.assertEqual(view.count('key=rec_key(row.name, "flat_addon")'), 1)
        self.assertNotIn('key="flat_addon"', view)

    def test_checked_state_survives_session_rerun_and_saved_pay_period(self):
        fake = _FakeStreamlit()
        roster = default_roster()
        for row in flatten_roster(roster):
            if row.name in {"Misty Carver", "Jennifer Cleary"}:
                row.appointment_rate = 2.0
                row.appointments_set = 10
                row.tires_sold = 3
                row.spiff = 7.0
        patches = (
            patch("views.receptionist_payroll_helpers.st", fake),
            patch("lib.receptionist_payroll_storage.st", fake),
            patch("views.payroll_helpers.st", fake),
            patch("lib.receptionist_payroll_storage.get_supabase", return_value=None),
        )
        with tempfile.TemporaryDirectory() as tmp:
            archive_patch = patch(
                "lib.receptionist_payroll_storage.ARCHIVE_DIR",
                Path(tmp),
            )
            with archive_patch, patches[0], patches[1], patches[2], patches[3]:
                fake.session_state.receptionist_roster = roster
                fake.session_state[rec_key("Misty Carver", "flat_addon")] = True
                fake.session_state[rec_key("Jennifer Cleary", "flat_addon")] = True
                fake.session_state[rec_key("Misty Carver", "appointments_set")] = 10
                fake.session_state[rec_key("Jennifer Cleary", "appointments_set")] = 10
                refresh_receptionist_value_store()
                del fake.session_state[rec_key("Misty Carver", "flat_addon")]
                del fake.session_state[rec_key("Jennifer Cleary", "flat_addon")]

                synced = {row.name: row for row in all_receptionists_synced()}
                misty_live = calculate_receptionist_payroll(synced["Misty Carver"])
                jennifer_live = calculate_receptionist_payroll(synced["Jennifer Cleary"])
                self.assertTrue(synced["Misty Carver"].flat_addon_qualified)
                self.assertEqual(misty_live.flat_addon_pay, 500.0)
                self.assertEqual(misty_live.total_pay, _base_pay() + 500.0)
                self.assertTrue(synced["Jennifer Cleary"].flat_addon_qualified)
                self.assertEqual(jennifer_live.flat_addon_pay, 0.0)
                self.assertEqual(jennifer_live.total_pay, _base_pay())

                synced["Jennifer Cleary"].flat_addon_qualified = False
                fake.session_state["receptionist_value_store"]["Jennifer Cleary"]["flat_addon"] = False

                run_id, sync_error = save_receptionist_payroll_run(
                    [synced["Misty Carver"], synced["Jennifer Cleary"]],
                    PAY_PERIOD,
                    cloud_sync=True,
                )
                self.assertEqual(sync_error, "")
                saved = load_receptionist_payroll_run(run_id)
                self.assertIsNotNone(saved)
                saved_employees = {row["name"]: row for row in saved["snapshot"]["employees"]}
                self.assertTrue(saved_employees["Misty Carver"]["flat_addon"])
                self.assertFalse(saved_employees["Jennifer Cleary"]["flat_addon"])
                self.assertEqual(saved_employees["Misty Carver"]["total_pay"], _base_pay() + 500.0)
                self.assertEqual(saved_employees["Jennifer Cleary"]["total_pay"], _base_pay())
                self.assertEqual(saved["grand_total"], _base_pay() * 2 + 500.0)
                self.assertIn("$500.00 bonus", _pdf_text(
                    generate_receptionist_payroll_pdf(saved["snapshot"]["export"])
                ))

                apply_receptionist_snapshot_to_session(saved["snapshot"], run_id, status="completed")
                restored = {row.name: row for row in all_receptionists_synced()}
                self.assertTrue(restored["Misty Carver"].flat_addon_qualified)
                self.assertFalse(restored["Jennifer Cleary"].flat_addon_qualified)
                self.assertEqual(
                    calculate_receptionist_payroll(restored["Misty Carver"]).total_pay,
                    _base_pay() + 500.0,
                )
                self.assertEqual(
                    calculate_receptionist_payroll(restored["Jennifer Cleary"]).total_pay,
                    _base_pay(),
                )
                self.assertTrue(fake.session_state[rec_key("Misty Carver", "flat_addon")])
                self.assertFalse(fake.session_state[rec_key("Jennifer Cleary", "flat_addon")])


if __name__ == "__main__":
    unittest.main()
