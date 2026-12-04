"""VIN folder, upload metadata, search, selected PDF export, and 24-month retention."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from openpyxl import Workbook
from PIL import Image
from pypdf import PdfReader
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from lib.vin_document_pdf import ExportItem, export_selected_to_pdf, heic_to_jpeg
from lib.vin_document_store import SupabaseVinDocumentStore
from lib.vin_documents import (
    MemoryVinDocumentStore,
    VinDocumentError,
    add_months,
    document_to_row,
    documents_for_export,
    is_eligible_for_removal,
    prepare_new_document,
    resolve_vin_search,
)

ROOT = Path(__file__).resolve().parent.parent
VIN_A = "1C4RJFBG1LC123456"
VIN_B = "2T1BURHE0JC123456"


def _pdf(text: str, second: str = "") -> bytes:
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)
    pdf.drawString(72, 720, text)
    if second:
        pdf.showPage()
        pdf.drawString(72, 720, second)
    pdf.save()
    return buffer.getvalue()


def _jpeg(name_color=(180, 20, 20)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (40, 30), name_color).save(buffer, format="JPEG")
    return buffer.getvalue()


def _heic() -> bytes:
    from pillow_heif import register_heif_opener

    register_heif_opener()
    buffer = BytesIO()
    Image.new("RGB", (40, 30), (10, 30, 120)).save(buffer, format="HEIF")
    return buffer.getvalue()


def _xlsx(rows: list[tuple], formula: str | None = None) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Scan"
    for row in rows:
        sheet.append(list(row))
    if formula:
        sheet["C2"] = formula
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _text(pdf_bytes: bytes) -> str:
    reader = PdfReader(BytesIO(pdf_bytes))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _pages(pdf_bytes: bytes) -> int:
    return len(PdfReader(BytesIO(pdf_bytes)).pages)


class VinFolderTests(unittest.TestCase):
    def test_folder_is_keyed_by_normalized_vin(self):
        store = MemoryVinDocumentStore()
        store.upload(
            vin="1c4 rjfbg1lc123456",
            filename="alignment.pdf",
            data=_pdf("ALIGN-A"),
            repair_order_date=date(2026, 3, 2),
            repair_order_number="580317",
        )
        store.upload(
            vin=VIN_A,
            filename="brake.jpg",
            data=_jpeg(),
            repair_order_date=date(2026, 4, 9),
        )
        store.upload(
            vin=VIN_B.lower(),
            filename="other.pdf",
            data=_pdf("OTHER-B"),
            repair_order_date=date(2026, 1, 5),
        )
        folder = store.list_for_vin(" 1C4RJFBG1LC123456 ")
        self.assertEqual([item.vin for item in folder], [VIN_A, VIN_A])
        self.assertEqual(
            [item.original_filename for item in folder],
            ["alignment.pdf", "brake.jpg"],
        )
        self.assertTrue(all(item.storage_path.startswith(VIN_A + "/") for item in folder))
        self.assertEqual(
            [item.original_filename for item in store.list_for_vin(VIN_B)],
            ["other.pdf"],
        )

    def test_upload_metadata_includes_repair_order_date(self):
        uploaded_at = datetime(2026, 12, 1, 15, 4, tzinfo=timezone.utc)
        document = prepare_new_document(
            vin=" ab c123 ",
            filename="scan report.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 3, 2),
            repair_order_number="  580317  ",
            uploaded_at=uploaded_at,
        )
        row = document_to_row(document)
        self.assertEqual(row["vin"], "ABC123")
        self.assertEqual(row["repair_order_date"], "2026-03-02")
        self.assertEqual(row["repair_order_number"], "580317")
        self.assertEqual(row["original_filename"], "scan report.pdf")
        self.assertEqual(row["content_type"], "application/pdf")
        self.assertEqual(row["uploaded_at"], "2026-12-01T15:04:00+00:00")
        self.assertEqual(row["byte_size"], document.byte_size)
        self.assertTrue(row["storage_path"].startswith("ABC123/"))
        self.assertNotIn("user_id", row)
        self.assertNotIn("uploaded_by", row)
        with self.assertRaises(VinDocumentError):
            prepare_new_document(
                vin=VIN_A,
                filename="scan.pdf",
                data=_pdf("SCAN"),
                repair_order_date=None,
            )

    def test_search_matches_full_and_partial_vins(self):
        known = [VIN_A, VIN_B, "3FAHP0HA6AR123999"]
        exact = resolve_vin_search(VIN_A.lower(), known)
        self.assertEqual(exact.open_vin, VIN_A)
        self.assertFalse(exact.start_empty_folder)
        partial = resolve_vin_search("123", known)
        self.assertIsNone(partial.open_vin)
        self.assertEqual(partial.matches, [VIN_A, VIN_B, "3FAHP0HA6AR123999"])
        only = resolve_vin_search("2t1bur", known)
        self.assertEqual(only.open_vin, VIN_B)
        self.assertEqual(only.matches, [VIN_B])
        fresh = resolve_vin_search("JH4KA8270MC000000", known)
        self.assertEqual(fresh.open_vin, "JH4KA8270MC000000")
        self.assertTrue(fresh.start_empty_folder)
        self.assertEqual(fresh.matches, [])
        with self.assertRaises(VinDocumentError):
            resolve_vin_search("1C4-RJ", known)

    def test_rejected_file_types(self):
        with self.assertRaises(VinDocumentError):
            prepare_new_document(
                vin=VIN_A,
                filename="notes.xls",
                data=b"not-excel",
                repair_order_date=date(2026, 1, 1),
            )
        with self.assertRaises(VinDocumentError):
            prepare_new_document(
                vin=VIN_A,
                filename="scan.pdf",
                data=b"hello",
                repair_order_date=date(2026, 1, 1),
            )


class PdfExportTests(unittest.TestCase):
    def test_export_includes_only_checked_files(self):
        store = MemoryVinDocumentStore()
        keep_pdf = store.upload(
            vin=VIN_A,
            filename="keep.pdf",
            data=_pdf("KEEP-ALPHA", "PAGE-TWO-KEEP"),
            repair_order_date=date(2026, 1, 2),
        )
        drop_pdf = store.upload(
            vin=VIN_A,
            filename="drop.pdf",
            data=_pdf("DROP-BETA"),
            repair_order_date=date(2026, 2, 2),
        )
        excel = store.upload(
            vin=VIN_A,
            filename="scan.xlsx",
            data=_xlsx([("Check", "Result"), ("Brake", "PASS-9941")], formula="=A1+3"),
            repair_order_date=date(2026, 3, 2),
        )
        photo = store.upload(
            vin=VIN_A,
            filename="brake-photo.jpg",
            data=_jpeg(),
            repair_order_date=date(2026, 3, 3),
        )
        folder = store.list_for_vin(VIN_A)
        selected = documents_for_export(folder, {keep_pdf.id, excel.id})
        self.assertEqual([item.id for item in selected], [keep_pdf.id, excel.id])
        self.assertNotIn(drop_pdf.id, [item.id for item in selected])
        self.assertNotIn(photo.id, [item.id for item in selected])
        exported = export_selected_to_pdf(
            [
                ExportItem(item.original_filename, item.content_type, store.download(item.storage_path))
                for item in selected
            ]
        )
        text = _text(exported)
        self.assertIn("KEEP-ALPHA", text)
        self.assertIn("PAGE-TWO-KEEP", text)
        self.assertIn("PASS-9941", text)
        self.assertIn("Brake", text)
        self.assertIn("=A1+3", text)
        self.assertNotIn("DROP-BETA", text)
        self.assertNotIn("brake-photo.jpg", text)
        self.assertGreaterEqual(_pages(exported), 3)

    def test_jpeg_and_heic_become_pdf_pages(self):
        jpeg_pdf = export_selected_to_pdf(
            [ExportItem("brake-photo.jpg", "image/jpeg", _jpeg())]
        )
        self.assertEqual(_pages(jpeg_pdf), 1)
        self.assertIn("brake-photo.jpg", _text(jpeg_pdf))
        heic = _heic()
        preview = heic_to_jpeg(heic)
        self.assertTrue(preview.startswith(b"\xff\xd8\xff"))
        heic_pdf = export_selected_to_pdf(
            [ExportItem("wheel.heic", "image/heic", heic)]
        )
        self.assertEqual(_pages(heic_pdf), 1)
        self.assertIn("wheel.heic", _text(heic_pdf))
        combined = export_selected_to_pdf(
            [
                ExportItem("brake-photo.jpg", "image/jpeg", _jpeg()),
                ExportItem("wheel.heic", "image/heic", heic),
            ]
        )
        self.assertEqual(_pages(combined), 2)


class RetentionTests(unittest.TestCase):
    def test_younger_than_24_months_is_kept_and_older_is_removed(self):
        as_of = date(2026, 6, 15)
        young_ro = date(2024, 7, 1)
        old_ro = date(2024, 5, 1)
        self.assertFalse(is_eligible_for_removal(young_ro, as_of))
        self.assertTrue(is_eligible_for_removal(old_ro, as_of))
        self.assertEqual(add_months(date(2024, 2, 29), 24), date(2026, 2, 28))
        self.assertFalse(is_eligible_for_removal(date(2024, 6, 15), date(2026, 6, 14)))
        self.assertTrue(is_eligible_for_removal(date(2024, 6, 15), date(2026, 6, 15)))

        store = MemoryVinDocumentStore()
        young_bytes = _pdf("YOUNG")
        old_bytes = _pdf("OLD")
        young = store.upload(
            vin=VIN_A,
            filename="young.pdf",
            data=young_bytes,
            repair_order_date=young_ro,
            uploaded_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )
        old = store.upload(
            vin=VIN_A,
            filename="old.pdf",
            data=old_bytes,
            repair_order_date=old_ro,
            uploaded_at=datetime(2026, 6, 14, tzinfo=timezone.utc),
        )
        removed = store.purge_expired(as_of)
        self.assertEqual(removed, [old.id])
        remaining = store.list_for_vin(VIN_A)
        self.assertEqual([item.id for item in remaining], [young.id])
        self.assertEqual(store.download(young.storage_path), young_bytes)
        with self.assertRaises(VinDocumentError):
            store.download(old.storage_path)

    def test_supabase_purge_uses_repair_order_date_not_upload_date(self):
        client = _PurgeClient(
            [
                {
                    "id": "old-ro",
                    "storage_path": f"{VIN_A}/old-ro/old.pdf",
                    "repair_order_date": "2024-05-01",
                    "uploaded_at": "2026-06-14T00:00:00+00:00",
                },
                {
                    "id": "young-ro",
                    "storage_path": f"{VIN_A}/young-ro/young.pdf",
                    "repair_order_date": "2024-07-01",
                    "uploaded_at": "2020-01-01T00:00:00+00:00",
                },
            ]
        )
        removed = SupabaseVinDocumentStore(client).purge_expired(date(2026, 6, 15))
        self.assertEqual(removed, ["old-ro"])
        self.assertEqual(client.removed, [f"{VIN_A}/old-ro/old.pdf"])
        self.assertEqual(client.deleted, ["old-ro"])
        self.assertEqual(client.events, ["remove", "delete"])
        self.assertEqual(client.bucket, "vin-documents")

        failing = _PurgeClient(
            [
                {
                    "id": "old-ro",
                    "storage_path": f"{VIN_A}/old-ro/old.pdf",
                    "repair_order_date": "2020-01-01",
                }
            ],
            fail_remove=True,
        )
        with self.assertRaises(RuntimeError):
            SupabaseVinDocumentStore(failing).purge_expired(date(2026, 6, 15))
        self.assertEqual(failing.deleted, [])

    def test_supabase_upload_stores_metadata_under_the_vin(self):
        client = _UploadClient()
        document = SupabaseVinDocumentStore(client).upload(
            vin="1c4 rjfbg1lc123456",
            filename="scan report.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 4, 2),
            repair_order_number="RO-9",
        )
        self.assertEqual(client.sink["bucket"], "vin-documents")
        self.assertEqual(client.sink["table"], "vin_documents")
        row = client.sink["row"]
        self.assertEqual(row["vin"], VIN_A)
        self.assertEqual(row["repair_order_date"], "2026-04-02")
        self.assertEqual(row["repair_order_number"], "RO-9")
        self.assertEqual(row["original_filename"], "scan report.pdf")
        self.assertEqual(row["content_type"], "application/pdf")
        self.assertTrue(row["storage_path"].startswith(f"{VIN_A}/{document.id}/"))
        self.assertEqual(client.sink["path"], document.storage_path)
        self.assertEqual(client.sink["options"]["content-type"], "application/pdf")
        self.assertNotIn("uploaded_by", row)

        failing = _UploadClient(fail_insert=True)
        with self.assertRaises(RuntimeError):
            SupabaseVinDocumentStore(failing).upload(
                vin=VIN_A,
                filename="scan.pdf",
                data=_pdf("SCAN"),
                repair_order_date=date(2026, 4, 2),
            )
        self.assertTrue(failing.sink["removed"])
        self.assertTrue(failing.sink["removed"][0].startswith(VIN_A + "/"))


class SqlSetupTests(unittest.TestCase):
    def test_sql_creates_the_vault_and_does_not_schedule_deletion(self):
        standalone = (ROOT / "supabase" / "vin_documents.sql").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        rls = (ROOT / "supabase" / "enable_rls.sql").read_text()
        self.assertIn(standalone.strip(), schema)
        self.assertIn("create table if not exists vin_documents", standalone)
        self.assertIn("repair_order_date date not null", standalone)
        self.assertIn("'vin-documents'", standalone)
        self.assertIn("false", standalone)
        self.assertIn(
            "(repair_order_date + interval '24 months')::date <= as_of",
            standalone,
        )
        self.assertNotIn("uploaded_at + interval", standalone)
        self.assertIn("vin_documents", rls)
        for line in standalone.splitlines():
            if "cron.schedule" in line:
                self.assertTrue(line.strip().startswith("--"), line)
        view = (ROOT / "views" / "vin_documents.py").read_text()
        self.assertNotIn("Delete", view)
        self.assertIn("Export to PDF", view)
        self.assertIn("documents_for_export", view)


class _PurgeClient:
    def __init__(self, rows, fail_remove=False):
        self.rows = rows
        self.fail_remove = fail_remove
        self.removed = []
        self.deleted = []
        self.events = []
        self.bucket = None
        self.storage = self

    def table(self, name):
        return _PurgeQuery(self)

    def from_(self, name):
        self.bucket = name
        return self

    def remove(self, paths):
        if self.fail_remove:
            raise RuntimeError("storage down")
        self.removed.extend(paths)
        self.events.append("remove")


class _PurgeQuery:
    def __init__(self, client):
        self.client = client
        self.op = "select"
        self.ids = []
        self.start = 0
        self.end = 999

    def select(self, *_args, **_kwargs):
        self.op = "select"
        return self

    def range(self, start, end):
        self.start = start
        self.end = end
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def delete(self):
        self.op = "delete"
        return self

    def in_(self, _column, values):
        self.ids = list(values)
        return self

    def execute(self):
        if self.op == "delete":
            self.client.deleted.extend(self.ids)
            self.client.events.append("delete")
            return SimpleNamespace(data=[])
        return SimpleNamespace(data=self.client.rows[self.start : self.end + 1])


class _UploadClient:
    def __init__(self, fail_insert=False):
        self.fail_insert = fail_insert
        self.sink = {}
        self.storage = self

    def from_(self, name):
        self.sink["bucket"] = name
        return self

    def upload(self, path, file, file_options=None):
        self.sink["path"] = path
        self.sink["file"] = file
        self.sink["options"] = file_options

    def remove(self, paths):
        self.sink["removed"] = list(paths)

    def table(self, name):
        self.sink["table"] = name
        return self

    def insert(self, row):
        self.sink["row"] = row
        return self

    def execute(self):
        if self.fail_insert:
            raise RuntimeError("insert failed")
        return SimpleNamespace(data=[self.sink.get("row")])


if __name__ == "__main__":
    unittest.main()
