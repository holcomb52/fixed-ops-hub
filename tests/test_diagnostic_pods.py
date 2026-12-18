"""Diagnostic pod assignments: roster-independent list, many techs per pod."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from datetime import datetime
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

from lib.app_auth import (
    PARTS_MANAGER_PAGES,
    ROLE_ADMIN,
    ROLE_ADVISOR,
    ROLE_PARTS_MANAGER,
    ROLE_TECHNICIAN,
    ROLE_WARRANTY_ADMIN,
    VIN_ONLY_PAGES,
    allowed_pages,
    clamp_nav_page,
)
from lib.diagnostic_pod_store import (
    ASSIGNMENTS_TABLE,
    PODS_TABLE,
    TECHS_TABLE,
    ROLE_COLUMN_MESSAGE,
    DiagnosticPodStore,
    cloud_warning,
    diagnostic_pods_sql,
    is_missing_role_column_error,
    is_missing_table_error,
    load_payroll_advisor_names,
    load_payroll_technician_names,
    redact_cloud_error,
)
from lib.diagnostic_pods_pdf import diagnostic_pods_pdf_filename, generate_diagnostic_pods_pdf
from lib.diagnostic_pods import (
    BULK_LAYOUT_POD,
    BULK_LAYOUT_TECH,
    ROLE_ADVISOR,
    ROLE_TECHNICIAN,
    DiagnosticPodError,
    PodBoard,
    names_from_payroll_roster,
)

ROOT = Path(__file__).resolve().parent.parent


class PodBoardTests(unittest.TestCase):
    def test_add_edit_and_delete_pods_and_techs(self):
        board = PodBoard()
        ada = board.add_tech("  Ada   Lovelace ")
        self.assertEqual(ada.name, "Ada Lovelace")
        pod = board.add_pod(
            " WiTech 1 ",
            serial_number=" wt-100 ",
            notes="  bay 2  ",
            status="spare",
            tech_ids=[ada.id],
        )
        self.assertEqual(pod.name, "WiTech 1")
        self.assertEqual(pod.serial_number, "wt-100")
        self.assertEqual(pod.notes, "bay 2")
        self.assertEqual(pod.status, "spare")
        self.assertEqual([tech.name for tech in board.techs_for_pod(pod.id)], ["Ada Lovelace"])

        board.update_pod(pod.id, name="WiTech One", serial_number="", notes="", status="in_service")
        self.assertEqual(board.pods[pod.id].name, "WiTech One")
        self.assertEqual(board.pods[pod.id].serial_number, "")
        self.assertEqual(board.pods[pod.id].status, "in_service")

        renamed = board.rename_tech(ada.id, "Ada L.")
        self.assertEqual(renamed.name, "Ada L.")
        self.assertEqual([tech.name for tech in board.techs_for_pod(pod.id)], ["Ada L."])

        removed = board.delete_pod(pod.id)
        self.assertEqual(removed.name, "WiTech One")
        self.assertNotIn(pod.id, board.pods)
        self.assertEqual(board.pods_for_tech(ada.id), [])

        board.remove_tech(ada.id)
        self.assertEqual(board.techs, {})

    def test_rejects_blank_duplicate_and_invalid_fields(self):
        board = PodBoard()
        with self.assertRaises(DiagnosticPodError):
            board.add_tech("   ")
        ada = board.add_tech("Ada Lovelace")
        with self.assertRaises(DiagnosticPodError):
            board.add_tech("ada lovelace")
        pod = board.add_pod("WiTech 1", serial_number="WT-1")
        with self.assertRaises(DiagnosticPodError):
            board.add_pod("witech 1")
        with self.assertRaises(DiagnosticPodError):
            board.add_pod("WiTech 2", serial_number="wt-1")
        with self.assertRaises(DiagnosticPodError):
            board.update_pod(pod.id, status="missing")
        with self.assertRaises(DiagnosticPodError):
            board.update_pod(pod.id, notes="x" * 2001)
        with self.assertRaises(DiagnosticPodError):
            board.add_pod("")
        with self.assertRaises(DiagnosticPodError):
            board.set_pod_techs(pod.id, ["not-a-tech"])
        with self.assertRaises(DiagnosticPodError):
            board.delete_pod("missing")
        self.assertEqual(ada.name, "Ada Lovelace")
        self.assertEqual(len(board.pods), 1)

    def test_many_techs_per_pod_and_reassign_and_unassign(self):
        board = PodBoard()
        ada = board.add_tech("Ada Lovelace")
        grace = board.add_tech("Grace Hopper")
        alan = board.add_tech("Alan Turing")
        first = board.add_pod("WiTech 1", tech_ids=[ada.id, grace.id])
        second = board.add_pod("WiTech 2", tech_ids=[ada.id])

        self.assertEqual([tech.name for tech in board.techs_for_pod(first.id)], ["Ada Lovelace", "Grace Hopper"])
        self.assertEqual([pod.name for pod in board.pods_for_tech(ada.id)], ["WiTech 1", "WiTech 2"])
        self.assertEqual(board.unassigned_pods(), [])

        board.set_pod_techs(first.id, [grace.id, alan.id, grace.id])
        self.assertEqual(
            [tech.name for tech in board.techs_for_pod(first.id)],
            ["Alan Turing", "Grace Hopper"],
        )
        self.assertEqual([pod.name for pod in board.pods_for_tech(ada.id)], ["WiTech 2"])

        board.unassign_pod(first.id)
        self.assertEqual(board.techs_for_pod(first.id), [])
        self.assertEqual([pod.name for pod in board.unassigned_pods()], ["WiTech 1"])
        self.assertEqual([pod.name for pod in board.pods_for_tech(grace.id)], [])

        board.set_tech_pods(ada.id, [first.id, second.id])
        self.assertEqual([pod.name for pod in board.pods_for_tech(ada.id)], ["WiTech 1", "WiTech 2"])
        self.assertEqual([tech.name for tech in board.techs_for_pod(second.id)], ["Ada Lovelace"])
        self.assertEqual(board.unassigned_pods(), [])

        board.set_tech_pods(ada.id, [])
        self.assertEqual(board.pods_for_tech(ada.id), [])
        self.assertEqual([pod.name for pod in board.unassigned_pods()], ["WiTech 1", "WiTech 2"])

    def test_removing_a_tech_keeps_the_other_people_on_the_pod(self):
        board = PodBoard()
        ada = board.add_tech("Ada Lovelace")
        grace = board.add_tech("Grace Hopper")
        pod = board.add_pod("WiTech 1", tech_ids=[ada.id, grace.id])
        board.remove_tech(ada.id)
        self.assertEqual([tech.name for tech in board.techs_for_pod(pod.id)], ["Grace Hopper"])
        self.assertNotIn(ada.id, board.techs)

    def test_search_by_pod_serial_and_tech(self):
        board = PodBoard()
        ada = board.add_tech("Ada Lovelace")
        grace = board.add_tech("Grace Hopper")
        first = board.add_pod("WiTech 1", serial_number="WT-100", notes="bay door", tech_ids=[ada.id, grace.id])
        second = board.add_pod("Spare Pod", status="spare")

        self.assertEqual([pod.name for pod in board.search_pods("witech")], ["WiTech 1"])
        self.assertEqual([pod.name for pod in board.search_pods("wt-100")], ["WiTech 1"])
        self.assertEqual([pod.name for pod in board.search_pods("grace")], ["WiTech 1"])
        self.assertEqual([pod.name for pod in board.search_pods("spare")], ["Spare Pod"])
        self.assertEqual([pod.name for pod in board.search_pods("bay")], ["WiTech 1"])
        self.assertEqual(board.search_pods("nobody"), [])

        by_pod, by_tech = board.overview("grace", "all")
        self.assertEqual([row.pod.name for row in by_pod], ["WiTech 1"])
        self.assertEqual(by_pod[0].tech_names, ["Ada Lovelace", "Grace Hopper"])
        self.assertEqual(by_tech, [])

        _pods, techs = board.overview("", "by_tech")
        self.assertEqual([row.tech.name for row in techs], ["Ada Lovelace", "Grace Hopper"])
        ada_row = next(row for row in techs if row.tech.name == "Ada Lovelace")
        self.assertEqual(ada_row.pod_names, ["WiTech 1"])
        grace_only, _unused = board.overview("hopper", "by_tech")
        self.assertEqual(grace_only, [])
        _pods, hopper = board.overview("hopper", "by_tech")
        self.assertEqual([row.tech.name for row in hopper], ["Grace Hopper"])
        self.assertEqual(hopper[0].pod_names, ["WiTech 1"])

        unassigned, _techs = board.overview("", "unassigned")
        self.assertEqual([row.pod.name for row in unassigned], ["Spare Pod"])
        self.assertEqual(unassigned[0].tech_names, [])
        self.assertEqual([pod.id for pod in board.search_pods("")], [second.id, first.id] if second.name < first.name else [first.id, second.id])

    def test_bulk_pod_lines_assign_several_techs_and_skip_bad_lines(self):
        board = PodBoard()
        text = "\n".join(
            [
                "# comment",
                "",
                "Ada Lovelace",
                "WiTech 1 | Ada Lovelace, Grace Hopper",
                "WiTech 2 | WT-2044 | Alan Turing",
                "Spare Pod |",
                "Bad | " + ("x" * 130),
            ]
        )
        result = board.apply_bulk(text, layout=BULK_LAYOUT_POD, replace_assignments=True)
        self.assertIn("Ada Lovelace", result.techs_added)
        self.assertIn("Grace Hopper", result.techs_added)
        self.assertEqual(result.errors[0].startswith("Line "), True)
        names = {
            pod.name: [tech.name for tech in board.techs_for_pod(pod.id)]
            for pod in board.pods_sorted()
        }
        self.assertEqual(names["WiTech 1"], ["Ada Lovelace", "Grace Hopper"])
        self.assertEqual(names["WiTech 2"], ["Alan Turing"])
        self.assertEqual(board.pod_by_name("WiTech 2").serial_number, "WT-2044")
        self.assertEqual(names["Spare Pod"], [])

        again = board.apply_bulk(
            "WiTech 1 | Grace Hopper",
            layout=BULK_LAYOUT_POD,
            replace_assignments=True,
        )
        self.assertEqual(again.errors, [])
        self.assertEqual(
            [tech.name for tech in board.techs_for_pod(board.pod_by_name("WiTech 1").id)],
            ["Grace Hopper"],
        )
        added = board.apply_bulk(
            "WiTech 1 | Ada Lovelace",
            layout=BULK_LAYOUT_POD,
            replace_assignments=False,
        )
        self.assertEqual(added.errors, [])
        self.assertEqual(
            [tech.name for tech in board.techs_for_pod(board.pod_by_name("WiTech 1").id)],
            ["Ada Lovelace", "Grace Hopper"],
        )

    def test_bulk_tech_lines_put_several_people_on_one_pod(self):
        board = PodBoard()
        text = "\n".join(
            [
                "Ada Lovelace | WiTech 1",
                "Grace Hopper | WiTech 1 | WT-9",
                "Alan Turing | WiTech 2",
            ]
        )
        result = board.apply_bulk(text, layout=BULK_LAYOUT_TECH, replace_assignments=True)
        self.assertEqual(result.errors, [])
        first = board.pod_by_name("WiTech 1")
        self.assertEqual(first.serial_number, "WT-9")
        self.assertEqual(
            [tech.name for tech in board.techs_for_pod(first.id)],
            ["Ada Lovelace", "Grace Hopper"],
        )
        replaced = board.apply_bulk(
            "Alan Turing | WiTech 1",
            layout=BULK_LAYOUT_TECH,
            replace_assignments=True,
        )
        self.assertEqual(replaced.errors, [])
        self.assertEqual([tech.name for tech in board.techs_for_pod(first.id)], ["Alan Turing"])
        self.assertEqual(
            [tech.name for tech in board.techs_for_pod(board.pod_by_name("WiTech 2").id)],
            ["Alan Turing"],
        )

    def test_round_trip_and_import_names_without_touching_payroll(self):
        roster_path = ROOT / "data" / "tech_roster.json"
        before = roster_path.read_bytes()
        roster = json.loads(before)
        names = names_from_payroll_roster(roster)
        self.assertIn("Derrick Opp", names)
        board = PodBoard()
        added = board.import_tech_names(names)
        self.assertEqual([tech.name for tech in added], names)
        self.assertEqual(board.import_tech_names(["derrick opp", "New Tech"]), [board.tech_by_name("New Tech")])
        self.assertEqual(roster_path.read_bytes(), before)

        payload = board.to_dict()
        restored = PodBoard.from_dict(payload)
        self.assertEqual(
            [tech.name for tech in restored.techs_sorted()],
            [tech.name for tech in board.techs_sorted()],
        )
        pod = restored.add_pod("Pod A", tech_ids=[restored.tech_by_name("Derrick Opp").id])
        again = PodBoard.from_dict(restored.to_dict())
        self.assertEqual([tech.name for tech in again.techs_for_pod(pod.id)], ["Derrick Opp"])
        self.assertEqual(roster_path.read_bytes(), before)

    def test_names_are_alphabetical_and_advisors_keep_their_own_pods(self):
        board = PodBoard()
        zed = board.add_tech("Zed Adams")
        amy = board.add_tech("amy Baker")
        mia = board.add_tech("Mia Chen", role=ROLE_ADVISOR)
        self.assertEqual(zed.role, ROLE_TECHNICIAN)
        self.assertEqual([person.name for person in board.techs_sorted()], ["amy Baker", "Zed Adams"])
        self.assertEqual([person.name for person in board.advisors_sorted()], ["Mia Chen"])
        self.assertEqual([person.name for person in board.people_sorted()], ["amy Baker", "Mia Chen", "Zed Adams"])

        first = board.add_pod("WiTech 1", tech_ids=[zed.id, mia.id, amy.id])
        self.assertEqual(
            [person.name for person in board.techs_for_pod(first.id)],
            ["amy Baker", "Mia Chen", "Zed Adams"],
        )
        self.assertEqual(
            [person.name for person in board.people_for_pod(first.id, ROLE_TECHNICIAN)],
            ["amy Baker", "Zed Adams"],
        )
        self.assertEqual([person.name for person in board.people_for_pod(first.id, ROLE_ADVISOR)], ["Mia Chen"])

        second = board.add_pod("WiTech 2")
        board.set_tech_pods(mia.id, [first.id, second.id])
        self.assertEqual([pod.name for pod in board.pods_for_tech(mia.id)], ["WiTech 1", "WiTech 2"])
        self.assertEqual(
            [person.name for person in board.people_for_pod(first.id, ROLE_TECHNICIAN)],
            ["amy Baker", "Zed Adams"],
        )

        board.rename_tech(mia.id, "Mia C.")
        with self.assertRaises(DiagnosticPodError):
            board.add_tech("Mia C.", role=ROLE_ADVISOR)
        with self.assertRaises(DiagnosticPodError):
            board.add_tech("amy Baker", role=ROLE_ADVISOR)
        board.remove_tech(mia.id)
        self.assertEqual(board.advisors_sorted(), [])
        self.assertEqual(
            [person.name for person in board.techs_for_pod(first.id)],
            ["amy Baker", "Zed Adams"],
        )
        self.assertEqual(board.techs_for_pod(second.id), [])

        _pods, techs = board.overview("", "by_tech")
        self.assertEqual([row.tech.name for row in techs], ["amy Baker", "Zed Adams"])
        _pods, advisors = board.overview("", "by_advisor")
        self.assertEqual(advisors, [])
        mia = board.add_tech("Mia Chen", role=ROLE_ADVISOR)
        board.set_pod_techs(second.id, [mia.id])
        rows, _people = board.overview("", "all")
        second_row = next(row for row in rows if row.pod.name == "WiTech 2")
        self.assertEqual(second_row.tech_names, [])
        self.assertEqual(second_row.advisor_names, ["Mia Chen"])
        _pods, advisors = board.overview("mia", "by_advisor")
        self.assertEqual([row.tech.name for row in advisors], ["Mia Chen"])
        self.assertEqual(advisors[0].pod_names, ["WiTech 2"])

        restored = PodBoard.from_dict(board.to_dict())
        self.assertEqual(restored.tech_by_name("Mia Chen").role, ROLE_ADVISOR)
        legacy = PodBoard.from_dict(
            {"techs": [{"id": zed.id, "name": "Zed Adams"}], "pods": [], "assignments": []}
        )
        self.assertEqual(legacy.tech_by_name("Zed Adams").role, ROLE_TECHNICIAN)

        added = board.import_people(["Mia Chen", "Nora Diaz"], role=ROLE_ADVISOR)
        self.assertEqual([person.name for person in added], ["Nora Diaz"])
        self.assertEqual(board.tech_by_name("Mia Chen").role, ROLE_ADVISOR)

    def test_role_pdfs_list_that_roles_people_and_pods(self):
        from pypdf import PdfReader

        board = PodBoard()
        zed = board.add_tech("Zed Adams")
        amy = board.add_tech("amy Baker")
        mia = board.add_tech("Mia Chen", role=ROLE_ADVISOR)
        nora = board.add_tech("Nora Diaz", role=ROLE_ADVISOR)
        board.add_pod("WiTech 1", serial_number="WT-100", tech_ids=[zed.id, mia.id])
        board.add_pod("WiTech 2", serial_number="WT-200", tech_ids=[zed.id])
        when = datetime(2026, 12, 18, 20, 41, tzinfo=ZoneInfo("America/New_York"))

        self.assertEqual(
            diagnostic_pods_pdf_filename(ROLE_TECHNICIAN, when),
            "diagnostic_pods_technicians_2026-12-18.pdf",
        )
        self.assertEqual(
            diagnostic_pods_pdf_filename(ROLE_ADVISOR, when),
            "diagnostic_pods_advisors_2026-12-18.pdf",
        )

        techs = generate_diagnostic_pods_pdf(board, ROLE_TECHNICIAN, generated_at=when)
        advisors = generate_diagnostic_pods_pdf(board, ROLE_ADVISOR, generated_at=when)
        self.assertTrue(techs.startswith(b"%PDF"))
        self.assertTrue(advisors.startswith(b"%PDF"))
        tech_text = "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(techs)).pages)
        advisor_text = "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(advisors)).pages)

        self.assertIn("Diagnostic Pods — Technicians", tech_text)
        self.assertIn("December 18, 2026, 8:41 PM ET", tech_text)
        self.assertIn("2 technicians", tech_text)
        self.assertLess(tech_text.index("amy Baker"), tech_text.index("Zed Adams"))
        self.assertIn("WiTech 1", tech_text)
        self.assertIn("WT-100", tech_text)
        self.assertIn("WiTech 2", tech_text)
        self.assertIn("WT-200", tech_text)
        self.assertIn("No pod assigned", tech_text)
        self.assertNotIn("Mia Chen", tech_text)
        self.assertNotIn("Nora Diaz", tech_text)

        self.assertIn("Diagnostic Pods — Service Advisors", advisor_text)
        self.assertIn("December 18, 2026, 8:41 PM ET", advisor_text)
        self.assertIn("2 service advisors", advisor_text)
        self.assertLess(advisor_text.index("Mia Chen"), advisor_text.index("Nora Diaz"))
        self.assertIn("WiTech 1", advisor_text)
        self.assertIn("WT-100", advisor_text)
        self.assertIn("No pod assigned", advisor_text)
        self.assertNotIn("amy Baker", advisor_text)
        self.assertNotIn("Zed Adams", advisor_text)
        self.assertNotIn("WiTech 2", advisor_text)


class StoreTests(unittest.TestCase):
    def test_local_json_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pods.json"
            store = DiagnosticPodStore(path)
            board = PodBoard()
            ada = board.add_tech("Ada Lovelace")
            grace = board.add_tech("Grace Hopper")
            pod = board.add_pod("WiTech 1", serial_number="WT-1", notes="note", tech_ids=[ada.id, grace.id])
            self.assertEqual(store.save(board), "")
            loaded = DiagnosticPodStore(path).load()
            self.assertEqual(loaded.source, "local")
            self.assertEqual(loaded.warning, "")
            self.assertEqual(
                [tech.name for tech in loaded.board.techs_for_pod(pod.id)],
                ["Ada Lovelace", "Grace Hopper"],
            )
            loaded.board.unassign_pod(pod.id)
            store.save(loaded.board)
            self.assertEqual(DiagnosticPodStore(path).load().board.techs_for_pod(pod.id), [])

    def test_supabase_round_trip_reassign_and_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = _FakeClient()
            path = Path(tmp) / "pods.json"
            store = DiagnosticPodStore(path, client=client)
            board = PodBoard()
            ada = board.add_tech("Ada Lovelace")
            grace = board.add_tech("Grace Hopper")
            pod = board.add_pod("WiTech 1", serial_number="WT-1", tech_ids=[ada.id, grace.id])
            other = board.add_pod("WiTech 2", tech_ids=[ada.id])
            self.assertEqual(store.save(board), "")

            remote = DiagnosticPodStore(Path(tmp) / "empty.json", client=client).load()
            self.assertEqual(remote.source, "supabase")
            self.assertEqual(
                [tech.name for tech in remote.board.techs_for_pod(pod.id)],
                ["Ada Lovelace", "Grace Hopper"],
            )
            self.assertEqual([pod.name for pod in remote.board.pods_for_tech(ada.id)], ["WiTech 1", "WiTech 2"])

            remote.board.set_pod_techs(pod.id, [grace.id])
            remote.board.delete_pod(other.id)
            self.assertEqual(store.save(remote.board), "")
            again = DiagnosticPodStore(Path(tmp) / "again.json", client=client).load().board
            self.assertEqual([tech.name for tech in again.techs_for_pod(pod.id)], ["Grace Hopper"])
            self.assertIsNone(again.pod_by_name("WiTech 2"))
            self.assertEqual(again.pods_for_tech(ada.id), [])

            again.remove_tech(again.tech_by_name("Grace Hopper").id)
            store.save(again)
            final = DiagnosticPodStore(Path(tmp) / "final.json", client=client).load().board
            self.assertEqual(final.techs_for_pod(pod.id), [])
            self.assertIsNone(final.tech_by_name("Grace Hopper"))
            self.assertEqual(client.tables[PODS_TABLE][0]["serial_number"], "WT-1")
            self.assertEqual(client.tables[ASSIGNMENTS_TABLE], [])

    def test_missing_table_keeps_the_local_copy_and_explains_the_sql(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pods.json"
            store = DiagnosticPodStore(path, client=_BrokenClient("PGRST205 Could not find the table public.diagnostic_pods"))
            board = PodBoard()
            board.add_pod("WiTech 1")
            warning = store.save(board)
            self.assertIn("diagnostic_pods.sql", warning)
            self.assertIn("SQL Editor", warning)
            loaded = store.load()
            self.assertEqual(loaded.source, "local")
            self.assertEqual([pod.name for pod in loaded.board.pods_sorted()], ["WiTech 1"])
            self.assertIn("diagnostic_pods.sql", loaded.warning)
            self.assertTrue(path.exists())

    def test_permission_and_secret_errors_are_safe_to_show(self):
        token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.signaturevalue"
        self.assertNotIn(token, redact_cloud_error(f"failed {token}"))
        self.assertIn("[redacted]", redact_cloud_error(token))
        warning = cloud_warning(RuntimeError(f"42501 permission denied {token}"))
        self.assertIn("service role", warning)
        self.assertNotIn(token, warning)
        self.assertTrue(is_missing_table_error(RuntimeError("Could not find the table public.diagnostic_pods in the schema cache")))

    def test_payroll_name_loader_reads_names_and_does_not_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tech_roster.json"
            path.write_text(json.dumps({"Team": [{"name": "Ada Lovelace"}, {"name": "  "}]}))
            before = path.read_text()
            names = load_payroll_technician_names(path=path, remote_loader=lambda: None)
            self.assertEqual(names, ["Ada Lovelace"])
            self.assertEqual(path.read_text(), before)
            remote = load_payroll_technician_names(
                path=path,
                remote_loader=lambda: {"Other": [{"name": "Grace Hopper"}]},
            )
            self.assertEqual(remote, ["Grace Hopper"])
            self.assertEqual(path.read_text(), before)
            advisor_path = Path(tmp) / "advisor_roster.json"
            advisor_path.write_text(json.dumps({"Plan": [{"name": "Mia Chen"}, {"name": "  "}]}))
            advisor_before = advisor_path.read_text()
            advisors = load_payroll_advisor_names(path=advisor_path, remote_loader=lambda: None)
            self.assertEqual(advisors, ["Mia Chen"])
            self.assertEqual(advisor_path.read_text(), advisor_before)

    def test_missing_role_column_keeps_technicians_in_supabase_and_advisors_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pods.json"
            client = _NoRoleClient()
            store = DiagnosticPodStore(path, client=client)
            board = PodBoard()
            ada = board.add_tech("Ada Lovelace")
            mia = board.add_tech("Mia Chen", role=ROLE_ADVISOR)
            pod = board.add_pod("WiTech 1", tech_ids=[ada.id, mia.id])
            warning = store.save(board)
            self.assertIn("diagnostic_pod_techs_role.sql", warning)
            self.assertTrue(is_missing_role_column_error(RuntimeError(warning)))
            remote_names = [row["name"] for row in client.tables[TECHS_TABLE]]
            self.assertEqual(remote_names, ["Ada Lovelace"])
            self.assertNotIn("role", client.tables[TECHS_TABLE][0])
            self.assertEqual(
                [row["tech_id"] for row in client.tables[ASSIGNMENTS_TABLE]],
                [ada.id],
            )
            self.assertEqual(client.tables[PODS_TABLE][0]["name"], "WiTech 1")

            loaded = DiagnosticPodStore(path, client=client).load()
            self.assertIn("diagnostic_pod_techs_role.sql", loaded.warning)
            self.assertEqual(loaded.board.tech_by_name("Ada Lovelace").role, ROLE_TECHNICIAN)
            self.assertEqual(loaded.board.tech_by_name("Mia Chen").role, ROLE_ADVISOR)
            self.assertEqual(
                [person.name for person in loaded.board.techs_for_pod(pod.id)],
                ["Ada Lovelace", "Mia Chen"],
            )
            self.assertEqual([row["name"] for row in client.tables[TECHS_TABLE]], ["Ada Lovelace"])


class SqlAndNavigationTests(unittest.TestCase):
    def test_sql_is_idempotent_and_locks_down_anon(self):
        sql = (ROOT / "supabase" / "diagnostic_pods.sql").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        enable = (ROOT / "supabase" / "enable_rls.sql").read_text()
        required = [
            "create table if not exists public.diagnostic_pods",
            "create table if not exists public.diagnostic_pod_techs",
            "create table if not exists public.diagnostic_pod_assignments",
            "references public.diagnostic_pods (id) on delete cascade",
            "references public.diagnostic_pod_techs (id) on delete cascade",
            "primary key (pod_id, tech_id)",
            "diagnostic_pod_assignments_tech_id_idx",
            "diagnostic_pods_name_lower_idx",
            "diagnostic_pods_serial_lower_idx",
            "enable row level security",
            "revoke all on table public.diagnostic_pods from anon, authenticated",
            "revoke all on table public.diagnostic_pod_techs from anon, authenticated",
            "revoke all on table public.diagnostic_pod_assignments from anon, authenticated",
            "grant select, insert, update, delete on table public.diagnostic_pods to service_role",
            "grant select, insert, update, delete on table public.diagnostic_pod_techs to service_role",
            "grant select, insert, update, delete on table public.diagnostic_pod_assignments to service_role",
            "add column if not exists role text not null default 'technician'",
            "diagnostic_pod_techs_role_check",
            "role in ('technician', 'advisor')",
        ]
        for snippet in required:
            self.assertIn(snippet, sql)
            self.assertIn(snippet, schema)
        self.assertNotIn("create policy", sql.lower())
        self.assertNotIn("to anon", sql.lower())
        self.assertNotIn("to authenticated", sql.lower())
        self.assertEqual(diagnostic_pods_sql().strip(), sql.strip())
        migration = (ROOT / "supabase" / "diagnostic_pod_techs_role.sql").read_text()
        self.assertIn("add column if not exists role text not null default 'technician'", migration)
        self.assertIn("diagnostic_pod_techs_role_check", migration)
        self.assertIn("check (role in ('technician', 'advisor'))", migration)
        self.assertNotIn("drop table", sql.lower())
        self.assertNotIn("delete from", sql.lower())
        self.assertNotIn("drop table", migration.lower())
        self.assertNotIn("delete from", migration.lower())
        for table in ("diagnostic_pods", "diagnostic_pod_techs", "diagnostic_pod_assignments"):
            self.assertIn(f"alter table if exists {table} enable row level security", enable)

    def test_only_admin_navigation_includes_the_page(self):
        self.assertIn("Diagnostic Pods", allowed_pages(ROLE_ADMIN))
        self.assertEqual(clamp_nav_page("Diagnostic Pods", ROLE_ADMIN), "Diagnostic Pods")
        for role in (ROLE_PARTS_MANAGER, ROLE_TECHNICIAN, ROLE_ADVISOR, ROLE_WARRANTY_ADMIN):
            self.assertNotIn("Diagnostic Pods", allowed_pages(role))
        self.assertEqual(clamp_nav_page("Diagnostic Pods", ROLE_TECHNICIAN), "VIN Documents")
        self.assertEqual(clamp_nav_page("Diagnostic Pods", ROLE_ADVISOR), "VIN Documents")
        self.assertEqual(clamp_nav_page("Diagnostic Pods", ROLE_WARRANTY_ADMIN), "VIN Documents")
        self.assertEqual(clamp_nav_page("Diagnostic Pods", ROLE_PARTS_MANAGER), "Parts")
        self.assertNotIn("Diagnostic Pods", PARTS_MANAGER_PAGES)
        self.assertEqual(VIN_ONLY_PAGES, ["VIN Documents"])
        app_src = (ROOT / "app.py").read_text()
        self.assertIn('"Diagnostic Pods": diagnostic_pods.render', app_src)
        self.assertIn('"Diagnostic Pods": "📡  Diagnostic Pods"', app_src)
        self.assertIn("if not vin_only:", app_src)
        view_src = (ROOT / "views" / "diagnostic_pods.py").read_text()
        store_src = (ROOT / "lib" / "diagnostic_pod_store.py").read_text()
        self.assertNotIn("save_roster(", view_src)
        self.assertNotIn("load_roster(", view_src)
        self.assertNotIn("save_roster(", store_src)

    def test_widget_keys_are_unique(self):
        src = (ROOT / "views" / "diagnostic_pods.py").read_text()
        static = re.findall(r'key="(dp_[^"]+)"', src)
        self.assertEqual(len(static), len(set(static)), static)
        dynamic = re.findall(r'key=f"(dp_[^"]+)"', src)
        prefixes = []
        for key in dynamic:
            self.assertIn("{", key)
            prefixes.append(key.split("{", 1)[0])
        self.assertEqual(len(prefixes), len(set(prefixes)), prefixes)
        for key in static:
            for prefix in prefixes:
                self.assertFalse(key.startswith(prefix))
        assigned = set(re.findall(r'st\.session_state\["(dp_[^"]+)"\]\s*=', src))
        self.assertTrue(
            assigned
            <= {
                "dp_flash",
                "dp_confirm_delete_pod",
                "dp_confirm_remove_tech",
                "dp_reset_keys",
                "dp_section",
                "dp_overview_view",
            }
        )


class _Result:
    def __init__(self, data):
        self.data = data


class _FakeQuery:
    def __init__(self, tables, name):
        self.tables = tables
        self.name = name
        self.op = ""
        self.payload = None
        self.filters = []
        self.on_conflict = "id"

    def select(self, *_args, **_kwargs):
        self.op = "select"
        return self

    def insert(self, payload):
        self.op = "insert"
        self.payload = payload
        return self

    def upsert(self, payload, on_conflict="id"):
        self.op = "upsert"
        self.payload = payload
        self.on_conflict = on_conflict
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def execute(self):
        rows = self.tables.setdefault(self.name, [])
        if self.op == "select":
            return _Result([dict(row) for row in rows if self._matches(row)])
        incoming = self.payload if isinstance(self.payload, list) else [self.payload]
        if self.op == "insert":
            for row in incoming:
                rows.append(dict(row))
            return _Result(incoming)
        if self.op == "upsert":
            keys = [part.strip() for part in self.on_conflict.split(",") if part.strip()]
            for row in incoming:
                found = next((existing for existing in rows if all(existing.get(key) == row.get(key) for key in keys)), None)
                if found is None:
                    rows.append(dict(row))
                else:
                    found.update(dict(row))
            return _Result(incoming)
        if self.op == "delete":
            kept = []
            for row in rows:
                if not self._matches(row):
                    kept.append(row)
            self.tables[self.name] = kept
            return _Result([])
        raise AssertionError(self.op)

    def _matches(self, row):
        return all(row.get(key) == value for key, value in self.filters)


class _FakeClient:
    def __init__(self):
        self.tables = {PODS_TABLE: [], TECHS_TABLE: [], ASSIGNMENTS_TABLE: []}

    def table(self, name):
        return _FakeQuery(self.tables, name)


class _BrokenQuery:
    def __init__(self, message):
        self.message = message

    def select(self, *_args, **_kwargs):
        return self

    def insert(self, *_args, **_kwargs):
        return self

    def upsert(self, *_args, **_kwargs):
        return self

    def delete(self):
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def execute(self):
        raise RuntimeError(self.message)


class _BrokenClient:
    def __init__(self, message):
        self.message = message

    def table(self, _name):
        return _BrokenQuery(self.message)


class _NoRoleQuery(_FakeQuery):
    def select(self, *args, **kwargs):
        text = " ".join(str(arg) for arg in args)
        if "role" in text.lower():
            raise RuntimeError(
                "Could not find the 'role' column of 'diagnostic_pod_techs' in the schema cache"
            )
        return super().select(*args, **kwargs)

    def upsert(self, payload, on_conflict="id"):
        rows = payload if isinstance(payload, list) else [payload]
        if any(isinstance(row, dict) and "role" in row for row in rows):
            raise RuntimeError(
                "Could not find the 'role' column of 'diagnostic_pod_techs' in the schema cache"
            )
        return super().upsert(payload, on_conflict)


class _NoRoleClient(_FakeClient):
    def table(self, name):
        return _NoRoleQuery(self.tables, name)


def _markdown(app) -> str:
    parts = []
    for group in ("markdown", "caption", "info", "success", "warning", "error", "text"):
        for item in getattr(app, group, []):
            parts.append(str(getattr(item, "value", "") or ""))
    return "\n".join(parts)


def _run_ui(timeout=90):
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(ROOT / "tests" / "diagnostic_pods_ui_harness.py"), default_timeout=timeout)
    app.run(timeout=timeout)
    if len(app.exception):
        detail = getattr(app.exception[0], "value", None) or app.exception[0]
        raise AssertionError(detail)
    return app


class DiagnosticPodsUiTests(unittest.TestCase):
    def setUp(self):
        from tests.diagnostic_pods_ui_state import HARNESS

        self.harness = HARNESS
        self.tmp = tempfile.TemporaryDirectory()
        self.harness.store = DiagnosticPodStore(Path(self.tmp.name) / "pods.json")
        self.harness.payroll_names = []
        self.harness.advisor_names = []

    def tearDown(self):
        self.harness.store = None
        self.harness.payroll_names = []
        self.harness.advisor_names = []
        self.tmp.cleanup()

    def test_page_renders_empty_and_can_add_assign_and_filter(self):
        app = _run_ui()
        text = _markdown(app)
        self.assertIn("Diagnostic Pods", text)
        self.assertIn("No diagnostic pods yet", text)
        keys = [button.key for button in app.button]
        self.assertEqual(len(keys), len(set(keys)))

        app.text_input(key="dp_new_tech_name").set_value("Ada Lovelace")
        app.button(key="dp_add_tech").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        app.text_input(key="dp_new_tech_name").set_value("Grace Hopper")
        app.button(key="dp_add_tech").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)

        app.text_input(key="dp_new_pod_name").set_value("WiTech 1")
        app.text_input(key="dp_new_pod_serial").set_value("WT-100")
        app.multiselect(key="dp_new_pod_techs").set_value(["Ada Lovelace", "Grace Hopper"])
        app.button(key="dp_add_pod").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)

        loaded = self.harness.store.load().board
        pod = loaded.pod_by_name("WiTech 1")
        self.assertIsNotNone(pod)
        self.assertEqual(
            [tech.name for tech in loaded.techs_for_pod(pod.id)],
            ["Ada Lovelace", "Grace Hopper"],
        )
        self.assertIn("Ada Lovelace", _markdown(app))
        self.assertIn("Grace Hopper", _markdown(app))
        self.assertIn("WiTech 1", _markdown(app))

        app.text_input(key="dp_overview_search").set_value("grace").run(timeout=90)
        overview = _markdown(app)
        self.assertIn("WiTech 1", overview)
        app.radio(key="dp_overview_view").set_value("by_tech").run(timeout=90)
        by_tech = _markdown(app)
        self.assertIn("Grace Hopper", by_tech)
        self.assertIn("WiTech 1", by_tech)

    def test_reassign_unassign_bulk_and_roster_import(self):
        board = PodBoard()
        ada = board.add_tech("Ada Lovelace")
        grace = board.add_tech("Grace Hopper")
        pod = board.add_pod("WiTech 1", tech_ids=[ada.id, grace.id])
        board.add_pod("Spare Pod", status="spare")
        self.harness.store.save(board)
        self.harness.payroll_names = ["Derrick Opp", "Ada Lovelace"]

        app = _run_ui()
        self.assertIn("Unassigned", _markdown(app))
        self.assertIn("Spare Pod", _markdown(app))
        app.text_input(key="dp_overview_search").set_value("spare").run(timeout=90)
        filtered = "\n".join(
            str(item.value)
            for item in app.markdown
            if "All pods" in str(item.value) or "Spare Pod" in str(item.value)
        )
        self.assertIn("Spare Pod", filtered)
        self.assertNotIn("WiTech 1", filtered)

        app.selectbox(key="dp_edit_pod").set_value(pod.id).run(timeout=90)
        app.multiselect(key=f"dp_assign_techs_{pod.id}").set_value(["Grace Hopper"]).run(timeout=90)
        app.button(key="dp_save_pod").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        saved = self.harness.store.load().board
        self.assertEqual([tech.name for tech in saved.techs_for_pod(pod.id)], ["Grace Hopper"])

        app.button(key="dp_unassign_pod").click().run(timeout=90)
        self.assertEqual(self.harness.store.load().board.techs_for_pod(pod.id), [])

        app.radio(key="dp_bulk_layout").set_value("tech").run(timeout=90)
        app.text_area(key="dp_bulk_text").set_value("Ada Lovelace | WiTech 1\nGrace Hopper | WiTech 1")
        app.button(key="dp_bulk_apply").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        restored = self.harness.store.load().board
        self.assertEqual(
            [tech.name for tech in restored.techs_for_pod(pod.id)],
            ["Ada Lovelace", "Grace Hopper"],
        )

        app.button(key="dp_import_roster").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        names = [tech.name for tech in self.harness.store.load().board.techs_sorted()]
        self.assertIn("Derrick Opp", names)
        self.assertEqual(names.count("Ada Lovelace"), 1)
        roster = ROOT / "data" / "tech_roster.json"
        self.assertIn("Derrick Opp", roster.read_text())

    def test_add_pod_clears_every_field_and_keeps_the_confirmation(self):
        app = _run_ui()
        app.text_input(key="dp_new_tech_name").set_value("Dale Potts")
        app.button(key="dp_add_tech").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)

        app.text_input(key="dp_new_pod_name").set_value("Dale")
        app.text_input(key="dp_new_pod_serial").set_value("MDP00075")
        app.text_area(key="dp_new_pod_notes").set_value("bay notes")
        app.selectbox(key="dp_new_pod_status").set_value("spare")
        app.multiselect(key="dp_new_pod_techs").set_value(["Dale Potts"])
        app.button(key="dp_add_pod").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)

        self.assertEqual(app.text_input(key="dp_new_pod_name").value, "")
        self.assertEqual(app.text_input(key="dp_new_pod_serial").value, "")
        self.assertEqual(app.text_area(key="dp_new_pod_notes").value, "")
        self.assertEqual(app.selectbox(key="dp_new_pod_status").value, "in_service")
        self.assertEqual(app.multiselect(key="dp_new_pod_techs").value, [])
        for widget in (
            app.text_input(key="dp_new_pod_name"),
            app.text_input(key="dp_new_pod_serial"),
            app.text_area(key="dp_new_pod_notes"),
            app.selectbox(key="dp_new_pod_status"),
            app.multiselect(key="dp_new_pod_techs"),
        ):
            self.assertTrue(widget.proto.set_value, widget.label)

        messages = [item.value for item in app.success]
        self.assertIn("Added Dale.", messages)
        saved = self.harness.store.load().board
        pod = saved.pod_by_name("Dale")
        self.assertIsNotNone(pod)
        self.assertEqual(pod.serial_number, "MDP00075")
        self.assertEqual(pod.notes, "bay notes")
        self.assertEqual(pod.status, "spare")
        self.assertEqual([tech.name for tech in saved.techs_for_pod(pod.id)], ["Dale Potts"])

    def test_invalid_pod_keeps_the_typed_values(self):
        app = _run_ui()
        app.text_input(key="dp_new_tech_name").set_value("Dale Potts")
        app.button(key="dp_add_tech").click().run(timeout=90)

        app.text_input(key="dp_new_pod_name").set_value("   ")
        app.text_input(key="dp_new_pod_serial").set_value("MDP00075")
        app.text_area(key="dp_new_pod_notes").set_value("keep this note")
        app.selectbox(key="dp_new_pod_status").set_value("repair")
        app.multiselect(key="dp_new_pod_techs").set_value(["Dale Potts"])
        app.button(key="dp_add_pod").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.text_input(key="dp_new_pod_name").value, "   ")
        self.assertEqual(app.text_input(key="dp_new_pod_serial").value, "MDP00075")
        self.assertEqual(app.text_area(key="dp_new_pod_notes").value, "keep this note")
        self.assertEqual(app.selectbox(key="dp_new_pod_status").value, "repair")
        self.assertEqual(app.multiselect(key="dp_new_pod_techs").value, ["Dale Potts"])
        self.assertTrue(any("Enter a pod name" in item.value for item in app.error))
        self.assertEqual(self.harness.store.load().board.pods, {})
        for widget in (
            app.text_input(key="dp_new_pod_name"),
            app.text_input(key="dp_new_pod_serial"),
            app.text_area(key="dp_new_pod_notes"),
            app.selectbox(key="dp_new_pod_status"),
            app.multiselect(key="dp_new_pod_techs"),
        ):
            self.assertFalse(widget.proto.set_value, widget.label)

        app.text_input(key="dp_new_pod_name").set_value("Dale")
        app.button(key="dp_add_pod").click().run(timeout=90)
        self.assertEqual(app.text_input(key="dp_new_pod_name").value, "")
        self.assertIn("Added Dale.", [item.value for item in app.success])

        app.text_input(key="dp_new_pod_name").set_value("Dale")
        app.text_input(key="dp_new_pod_serial").set_value("MDP00999")
        app.text_area(key="dp_new_pod_notes").set_value("do not wipe")
        app.selectbox(key="dp_new_pod_status").set_value("retired")
        app.multiselect(key="dp_new_pod_techs").set_value(["Dale Potts"])
        app.button(key="dp_add_pod").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.text_input(key="dp_new_pod_name").value, "Dale")
        self.assertEqual(app.text_input(key="dp_new_pod_serial").value, "MDP00999")
        self.assertEqual(app.text_area(key="dp_new_pod_notes").value, "do not wipe")
        self.assertEqual(app.selectbox(key="dp_new_pod_status").value, "retired")
        self.assertEqual(app.multiselect(key="dp_new_pod_techs").value, ["Dale Potts"])
        self.assertTrue(any("already on the list" in item.value for item in app.error))
        self.assertEqual(len(app.success), 0)
        saved = self.harness.store.load().board
        self.assertEqual(len(saved.pods), 1)
        self.assertEqual(saved.pod_by_name("Dale").serial_number, "MDP00075")

    def test_add_technician_clears_on_success_and_keeps_input_on_error(self):
        app = _run_ui()
        app.text_input(key="dp_new_tech_name").set_value("Dale Potts")
        app.button(key="dp_add_tech").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        name = app.text_input(key="dp_new_tech_name")
        self.assertEqual(name.value, "")
        self.assertTrue(name.proto.set_value)
        self.assertIn("Added Dale Potts (Technician).", [item.value for item in app.success])

        app.text_input(key="dp_new_tech_name").set_value("Dale Potts")
        app.button(key="dp_add_tech").click().run(timeout=90)
        self.assertEqual(app.text_input(key="dp_new_tech_name").value, "Dale Potts")
        self.assertFalse(app.text_input(key="dp_new_tech_name").proto.set_value)
        self.assertTrue(any("already on the list" in item.value for item in app.error))
        self.assertEqual(
            [tech.name for tech in self.harness.store.load().board.techs_sorted()],
            ["Dale Potts"],
        )

        app.text_input(key="dp_new_tech_name").set_value("   ")
        app.button(key="dp_add_tech").click().run(timeout=90)
        self.assertEqual(app.text_input(key="dp_new_tech_name").value, "   ")
        self.assertTrue(any("Enter a technician name" in item.value for item in app.error))

    def test_bulk_entry_clears_on_full_success_and_keeps_text_on_failure(self):
        app = _run_ui()
        pasted = "WiTech 1 | MDP00075 | Dale Potts"
        app.text_area(key="dp_bulk_text").set_value(pasted)
        app.button(key="dp_bulk_apply").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        bulk = app.text_area(key="dp_bulk_text")
        self.assertEqual(bulk.value, "")
        self.assertTrue(bulk.proto.set_value)
        self.assertTrue(any("Added" in item.value for item in app.success))
        saved = self.harness.store.load().board
        pod = saved.pod_by_name("WiTech 1")
        self.assertIsNotNone(pod)
        self.assertEqual(pod.serial_number, "MDP00075")
        self.assertEqual([tech.name for tech in saved.techs_for_pod(pod.id)], ["Dale Potts"])
        self.assertEqual(app.radio(key="dp_bulk_layout").value, "pod")

        empty = app.text_area(key="dp_bulk_text")
        empty.set_value("   ")
        app.button(key="dp_bulk_apply").click().run(timeout=90)
        self.assertEqual(app.text_area(key="dp_bulk_text").value, "   ")
        self.assertTrue(any("Paste at least one" in item.value for item in app.error))

        bad = "x" * 130
        app.text_area(key="dp_bulk_text").set_value(bad)
        app.button(key="dp_bulk_apply").click().run(timeout=90)
        self.assertEqual(app.text_area(key="dp_bulk_text").value, bad)
        self.assertFalse(app.text_area(key="dp_bulk_text").proto.set_value)
        self.assertTrue(any("Nothing was added" in item.value for item in app.error))
        self.assertEqual(len(self.harness.store.load().board.pods), 1)

        mixed = "WiTech 2 | Ada Lovelace\n" + ("y" * 130)
        app.text_area(key="dp_bulk_text").set_value(mixed)
        app.button(key="dp_bulk_apply").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.text_area(key="dp_bulk_text").value, mixed)
        self.assertFalse(app.text_area(key="dp_bulk_text").proto.set_value)
        flash = "\n".join(item.value for item in list(app.success) + list(app.warning))
        self.assertIn("Skipped", flash)
        self.assertIsNotNone(self.harness.store.load().board.pod_by_name("WiTech 2"))

    def test_stat_cards_open_the_matching_tab_or_filter(self):
        board = PodBoard()
        ada = board.add_tech("Ada Lovelace")
        mia = board.add_tech("Mia Chen", role=ROLE_ADVISOR)
        held = board.add_pod("WiTech 1", serial_number="WT-100", tech_ids=[ada.id, mia.id])
        board.add_pod("Spare Pod", serial_number="SP-1", status="spare")
        self.harness.store.save(board)
        app = _run_ui()
        self.assertEqual(len(app.exception), 0)
        labels = [button.label for button in app.download_button]
        self.assertIn("Export Technicians PDF", labels)
        self.assertIn("Export Service Advisors PDF", labels)

        app.button(key="dp_card_techs").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.session_state["dp_section"], "Technicians")

        app.button(key="dp_card_advisors").click().run(timeout=90)
        self.assertEqual(app.session_state["dp_section"], "Service Advisors")

        app.button(key="dp_card_pods").click().run(timeout=90)
        self.assertEqual(app.session_state["dp_section"], "Pods")

        app.button(key="dp_card_assigned").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.session_state["dp_section"], "Overview")
        self.assertEqual(app.session_state["dp_overview_view"], "assigned")
        assigned_text = _markdown(app)
        assigned_table = next(item.value for item in app.markdown if "Assigned pods" in str(item.value))
        self.assertIn("WiTech 1", assigned_table)
        self.assertIn("Ada Lovelace", assigned_table)
        self.assertIn("Mia Chen", assigned_table)
        self.assertNotIn("Spare Pod", assigned_table)
        self.assertIn("Showing pods that have at least one", assigned_text)

        app.button(key="dp_card_unassigned").click().run(timeout=90)
        self.assertEqual(app.session_state["dp_section"], "Overview")
        self.assertEqual(app.session_state["dp_overview_view"], "unassigned")
        unassigned_text = _markdown(app)
        unassigned_table = next(item.value for item in app.markdown if str(item.value).startswith("**Unassigned pods**"))
        self.assertIn("Spare Pod", unassigned_table)
        self.assertNotIn("WiTech 1", unassigned_table)
        self.assertIn("Showing pods with nobody assigned", unassigned_text)

        app.button(key="dp_clear_pod_filter").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.session_state["dp_section"], "Overview")
        self.assertEqual(app.session_state["dp_overview_view"], "all")
        cleared_table = next(item.value for item in app.markdown if str(item.value).startswith("**All pods**"))
        self.assertIn("WiTech 1", cleared_table)
        self.assertIn("Spare Pod", cleared_table)
        self.assertNotIn("Showing pods with nobody assigned", _markdown(app))
        self.assertEqual(held.name, "WiTech 1")

    def test_saving_keeps_the_open_tab(self):
        app = _run_ui()
        app.session_state["dp_section"] = "Technicians"
        app.run(timeout=90)
        self.assertEqual(app.session_state["dp_section"], "Technicians")
        app.text_input(key="dp_new_tech_name").set_value("Dale Potts")
        app.button(key="dp_add_tech").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.session_state["dp_section"], "Technicians")
        self.assertEqual(app.text_input(key="dp_new_tech_name").value, "")

        app.session_state["dp_section"] = "Pods"
        app.run(timeout=90)
        app.text_input(key="dp_new_pod_name").set_value("WiTech 1")
        app.button(key="dp_add_pod").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.session_state["dp_section"], "Pods")
        self.assertEqual(app.text_input(key="dp_new_pod_name").value, "")
        self.assertIn("Added WiTech 1.", [item.value for item in app.success])

        app.text_input(key="dp_new_pod_name").set_value("WiTech 1")
        app.button(key="dp_add_pod").click().run(timeout=90)
        self.assertEqual(app.session_state["dp_section"], "Pods")
        self.assertEqual(app.text_input(key="dp_new_pod_name").value, "WiTech 1")

    def test_service_advisor_form_clears_and_people_stay_alphabetical(self):
        app = _run_ui()
        app.text_input(key="dp_new_tech_name").set_value("Zed Adams")
        app.button(key="dp_add_tech").click().run(timeout=90)
        app.text_input(key="dp_new_tech_name").set_value("amy Baker")
        app.button(key="dp_add_tech").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(list(app.selectbox(key="dp_edit_tech").options), ["amy Baker", "Zed Adams"])
        self.assertEqual(list(app.multiselect(key="dp_new_pod_techs").options), ["amy Baker", "Zed Adams"])

        app.text_input(key="dp_new_advisor_name").set_value("Mia Chen")
        app.button(key="dp_add_advisor").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        advisor_name = app.text_input(key="dp_new_advisor_name")
        self.assertEqual(advisor_name.value, "")
        self.assertTrue(advisor_name.proto.set_value)
        self.assertIn("Added Mia Chen (Service advisor).", [item.value for item in app.success])
        self.assertEqual(list(app.selectbox(key="dp_edit_advisor").options), ["Mia Chen"])
        self.assertEqual(list(app.multiselect(key="dp_new_pod_advisors").options), ["Mia Chen"])

        app.text_input(key="dp_new_advisor_name").set_value("Mia Chen")
        app.button(key="dp_add_advisor").click().run(timeout=90)
        self.assertEqual(app.text_input(key="dp_new_advisor_name").value, "Mia Chen")
        self.assertFalse(app.text_input(key="dp_new_advisor_name").proto.set_value)
        self.assertTrue(any("already on the list" in item.value for item in app.error))

        app.text_input(key="dp_new_advisor_name").set_value("amy Baker")
        app.button(key="dp_add_advisor").click().run(timeout=90)
        self.assertEqual(app.text_input(key="dp_new_advisor_name").value, "amy Baker")
        self.assertTrue(any("technician list" in item.value for item in app.error))

        app.text_input(key="dp_new_pod_name").set_value("WiTech 1")
        app.multiselect(key="dp_new_pod_techs").set_value(["Zed Adams", "amy Baker"])
        app.multiselect(key="dp_new_pod_advisors").set_value(["Mia Chen"])
        app.button(key="dp_add_pod").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.multiselect(key="dp_new_pod_techs").value, [])
        self.assertEqual(app.multiselect(key="dp_new_pod_advisors").value, [])
        self.assertTrue(app.multiselect(key="dp_new_pod_advisors").proto.set_value)
        saved = self.harness.store.load().board
        pod = saved.pod_by_name("WiTech 1")
        self.assertEqual(
            [person.name for person in saved.techs_for_pod(pod.id)],
            ["amy Baker", "Mia Chen", "Zed Adams"],
        )
        overview = _markdown(app)
        self.assertIn("amy Baker, Zed Adams", overview)
        self.assertIn("Mia Chen", overview)

        app.radio(key="dp_overview_view").set_value("by_advisor").run(timeout=90)
        by_advisor = _markdown(app)
        self.assertIn("Mia Chen", by_advisor)
        self.assertIn("WiTech 1", by_advisor)
        self.assertNotIn("amy Baker", by_advisor)

        self.harness.advisor_names = ["Nora Diaz", "Mia Chen"]
        roster = ROOT / "data" / "advisor_roster.json"
        before = roster.read_bytes()
        app.button(key="dp_import_advisors").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(roster.read_bytes(), before)
        names = [person.name for person in self.harness.store.load().board.advisors_sorted()]
        self.assertEqual(names, ["Mia Chen", "Nora Diaz"])


if __name__ == "__main__":
    unittest.main()
