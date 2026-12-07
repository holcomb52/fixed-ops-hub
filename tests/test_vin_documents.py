"""VIN folder, upload metadata, search, selected PDF export, and 24-month retention."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openpyxl import Workbook
from PIL import Image
from pypdf import PdfReader
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from lib.vin_document_pdf import (
    EXPORT_TOTAL_LIMIT_BYTES,
    PDF_PREVIEW_PAGE_LIMIT,
    ExportItem,
    PdfExportError,
    downscale_image,
    export_selected_to_pdf,
    export_too_large_message,
    heic_to_jpeg,
    inline_preview_allowed,
    pdf_preview_pages,
)
from lib.vin_document_store import (
    SIGNED_URL_SECONDS,
    UPLOAD_TIMEOUT_SECONDS,
    SupabaseVinDocumentStore,
)
from lib.vin_documents import (
    DOCUMENT_TYPES,
    MAX_UPLOAD_BYTES,
    PREVIEW_SKIP_BYTES,
    MemoryVinDocumentStore,
    VinDocumentError,
    add_months,
    document_to_row,
    documents_for_export,
    export_pdf_filename,
    file_too_large_message,
    filter_documents_by_type,
    is_eligible_for_removal,
    prepare_new_document,
    resolve_vin_search,
    row_to_document,
)

ROOT = Path(__file__).resolve().parent.parent
VIN_A = "1C4RJFBG1LC123456"
VIN_B = "2T1BURHE0JC123456"
_DOCUMENT_TYPE_SQL = """
alter table public.vin_documents add column if not exists document_type text not null default 'Misc Documents';
do $$ begin if not exists (select 1 from pg_constraint where conname = 'vin_documents_document_type_check') then alter table public.vin_documents add constraint vin_documents_document_type_check check (document_type in ('Scan Report','Before Repair Scan Report','After Repair Scan Report','Vehicle Configuration Report','Before Repair Vehicle Configuration Report','After Repair Vehicle Configuration Report','Pictures','Misc Documents')); end if; end $$;
update storage.buckets set file_size_limit = 209715200 where id = 'vin-documents';
"""


def _multipage_pdf(pages: int) -> bytes:
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)
    for index in range(pages):
        pdf.drawString(72, 720, f"PAGE-{index + 1}")
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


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
            document_type="Scan Report", repair_order_number="580317",
        )
        store.upload(
            vin=VIN_A,
            filename="brake.jpg",
            data=_jpeg(),
            repair_order_date=date(2026, 4, 9),
            document_type="Scan Report", repair_order_number="580318",
        )
        store.upload(
            vin=VIN_B.lower(),
            filename="other.pdf",
            data=_pdf("OTHER-B"),
            repair_order_date=date(2026, 1, 5),
            document_type="Scan Report", repair_order_number="580319",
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
            vin=" 1c4 rjfbg1lc123456 ",
            filename="scan report.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 3, 2),
            document_type="Scan Report", repair_order_number="  580317  ",
            uploaded_at=uploaded_at,
        )
        row = document_to_row(document)
        self.assertEqual(row["vin"], VIN_A)
        self.assertEqual(row["repair_order_date"], "2026-03-02")
        self.assertEqual(row["repair_order_number"], "580317")
        self.assertEqual(row["document_type"], "Scan Report")
        self.assertEqual(row["original_filename"], "scan report.pdf")
        self.assertEqual(row["content_type"], "application/pdf")
        self.assertEqual(row["uploaded_at"], "2026-12-01T15:04:00+00:00")
        self.assertEqual(row["byte_size"], document.byte_size)
        self.assertTrue(row["storage_path"].startswith(VIN_A + "/"))
        self.assertNotIn("user_id", row)
        self.assertNotIn("uploaded_by", row)
        with self.assertRaises(VinDocumentError) as missing_date:
            prepare_new_document(
                vin=VIN_A,
                filename="scan.pdf",
                data=_pdf("SCAN"),
                repair_order_date=None,
                document_type="Scan Report", repair_order_number="580317",
            )
        self.assertEqual(str(missing_date.exception), "Repair order date is required.")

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
        partial_one = resolve_vin_search("lc123", known)
        self.assertEqual(partial_one.open_vin, VIN_A)
        self.assertEqual(partial_one.matches, [VIN_A])
        # Search still accepts a VIN that upload would reject.
        forbidden = resolve_vin_search("1c4rjfbg1lc12345i", known)
        self.assertEqual(forbidden.open_vin, "1C4RJFBG1LC12345I")
        self.assertTrue(forbidden.start_empty_folder)
        with self.assertRaises(VinDocumentError):
            resolve_vin_search("1C4-RJ", known)

    def test_rejected_file_types(self):
        with self.assertRaises(VinDocumentError):
            prepare_new_document(
                vin=VIN_A,
                filename="notes.xls",
                data=b"not-excel",
                repair_order_date=date(2026, 1, 1),
                document_type="Scan Report", repair_order_number="580317",
            )
        with self.assertRaises(VinDocumentError):
            prepare_new_document(
                vin=VIN_A,
                filename="scan.pdf",
                data=b"hello",
                repair_order_date=date(2026, 1, 1),
                document_type="Scan Report", repair_order_number="580317",
            )

    def test_upload_requires_full_vin_and_repair_order_number(self):
        store = MemoryVinDocumentStore()
        kept = store.upload(
            vin=VIN_A,
            filename="kept.pdf",
            data=_pdf("KEPT"),
            repair_order_date=date(2026, 3, 2),
            document_type="Scan Report", repair_order_number="580317",
        )
        rejected = [
            ("1C4RJFBG1LC12345", "580317", "Enter the full 17-character VIN."),
            ("1C4RJFBG1LC1234567", "580317", "Enter the full 17-character VIN."),
            ("   ", "580317", "Enter the full 17-character VIN."),
            ("1C4RJFBG1LC12345I", "580317", "A VIN cannot contain the letters I, O, or Q."),
            ("1c4rjfbg1lc12345o", "580317", "A VIN cannot contain the letters I, O, or Q."),
            ("1C4RJFBG1LC12345Q", "580317", "A VIN cannot contain the letters I, O, or Q."),
            ("1C4RJFBG1LC1234-6", "580317", "Use letters and numbers only."),
            (VIN_A, "", "Repair order number is required."),
            (VIN_A, "   ", "Repair order number is required."),
            (VIN_A, None, "Repair order number is required."),
            (VIN_A, "R" * 65, "Repair order number must be 64 characters or fewer."),
        ]
        for vin, ro, message in rejected:
            with self.subTest(vin=vin, ro=ro):
                with self.assertRaises(VinDocumentError) as caught:
                    store.upload(
                        vin=vin,
                        filename="scan.pdf",
                        data=_pdf("SCAN"),
                        repair_order_date=date(2026, 3, 2),
                        document_type="Scan Report", repair_order_number=ro,
                    )
                self.assertEqual(str(caught.exception), message)
        self.assertEqual([item.id for item in store.list_for_vin(VIN_A)], [kept.id])

        omitted = MemoryVinDocumentStore()
        with self.assertRaises(VinDocumentError) as missing_ro:
            omitted.upload(
                vin=" 1c4 rjfbg1lc123456 ",
                filename="scan.pdf",
                data=_pdf("SCAN"),
                repair_order_date=date(2026, 3, 2),
            )
        self.assertEqual(str(missing_ro.exception), "Repair order number is required.")
        self.assertEqual(omitted.list_vins(), [])

        client = _UploadClient()
        remote = SupabaseVinDocumentStore(client)
        with self.assertRaises(VinDocumentError) as partial:
            remote.upload(
                vin="1C4 RJ",
                filename="scan.pdf",
                data=_pdf("SCAN"),
                repair_order_date=date(2026, 4, 2),
                document_type="Scan Report", repair_order_number="RO-9",
            )
        self.assertEqual(str(partial.exception), "Enter the full 17-character VIN.")
        with self.assertRaises(VinDocumentError) as blank_ro:
            remote.upload(
                vin=VIN_A,
                filename="scan.pdf",
                data=_pdf("SCAN"),
                repair_order_date=date(2026, 4, 2),
                document_type="Scan Report", repair_order_number=" \n ",
            )
        self.assertEqual(str(blank_ro.exception), "Repair order number is required.")
        self.assertNotIn("path", client.sink)
        self.assertNotIn("row", client.sink)
        self.assertNotIn("file", client.sink)

        saved = prepare_new_document(
            vin=" 1c4rjfbg1lc123456 ",
            filename="scan.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 4, 2),
            document_type="Scan Report", repair_order_number=" RO 9 ",
        )
        self.assertEqual(saved.vin, VIN_A)
        self.assertEqual(len(saved.vin), 17)
        self.assertEqual(saved.repair_order_number, "RO 9")

        legacy = row_to_document(
            {
                "id": "old-row",
                "vin": VIN_A,
                "repair_order_date": "2026-03-02",
                "repair_order_number": None,
                "original_filename": "old.pdf",
                "content_type": "application/pdf",
                "storage_path": f"{VIN_A}/old-row/old.pdf",
                "byte_size": 4,
                "uploaded_at": "2026-03-02T00:00:00+00:00",
            }
        )
        self.assertIsNone(legacy.repair_order_number)
        self.assertEqual(legacy.document_type, "Misc Documents")
        self.assertEqual(legacy.vin, VIN_A)


class PdfExportTests(unittest.TestCase):
    def test_export_includes_only_checked_files(self):
        store = MemoryVinDocumentStore()
        keep_pdf = store.upload(
            vin=VIN_A,
            filename="keep.pdf",
            data=_pdf("KEEP-ALPHA", "PAGE-TWO-KEEP"),
            repair_order_date=date(2026, 1, 2),
            document_type="Scan Report", repair_order_number="580317",
        )
        drop_pdf = store.upload(
            vin=VIN_A,
            filename="drop.pdf",
            data=_pdf("DROP-BETA"),
            repair_order_date=date(2026, 2, 2),
            document_type="Scan Report", repair_order_number="580318",
        )
        excel = store.upload(
            vin=VIN_A,
            filename="scan.xlsx",
            data=_xlsx([("Check", "Result"), ("Brake", "PASS-9941")], formula="=A1+3"),
            repair_order_date=date(2026, 3, 2),
            document_type="Scan Report", repair_order_number="580319",
        )
        photo = store.upload(
            vin=VIN_A,
            filename="brake-photo.jpg",
            data=_jpeg(),
            repair_order_date=date(2026, 3, 3),
            document_type="Scan Report", repair_order_number="580320",
        )
        folder = store.list_for_vin(VIN_A)
        selected = documents_for_export(folder, {keep_pdf.id, excel.id})
        self.assertEqual([item.id for item in selected], [keep_pdf.id, excel.id])
        self.assertNotIn(drop_pdf.id, [item.id for item in selected])
        self.assertNotIn(photo.id, [item.id for item in selected])
        exported = export_selected_to_pdf(
            [
                ExportItem(
                    item.original_filename,
                    item.content_type,
                    store.download(item.storage_path),
                    item.document_type,
                )
                for item in selected
            ]
        )
        text = _text(exported)
        self.assertIn("Scan Report", text)
        self.assertIn("keep.pdf", text)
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

    def test_pdf_preview_is_page_images_capped_at_ten(self):
        images, total = pdf_preview_pages(_pdf("PAGE-ONE", "PAGE-TWO"))
        self.assertEqual(total, 2)
        self.assertEqual(len(images), 2)
        self.assertTrue(all(item.startswith(b"\x89PNG\r\n\x1a\n") for item in images))
        many, count = pdf_preview_pages(_multipage_pdf(PDF_PREVIEW_PAGE_LIMIT + 2))
        self.assertEqual(count, PDF_PREVIEW_PAGE_LIMIT + 2)
        self.assertEqual(len(many), PDF_PREVIEW_PAGE_LIMIT)
        self.assertEqual(PDF_PREVIEW_PAGE_LIMIT, 10)
        with self.assertRaises(PdfExportError):
            pdf_preview_pages(b"not-a-pdf")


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
            document_type="Scan Report", repair_order_number="580317",
            uploaded_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )
        old = store.upload(
            vin=VIN_A,
            filename="old.pdf",
            data=old_bytes,
            repair_order_date=old_ro,
            document_type="Scan Report", repair_order_number="580318",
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
            document_type="Scan Report", repair_order_number="RO-9",
        )
        self.assertEqual(client.sink["bucket"], "vin-documents")
        self.assertEqual(client.sink["table"], "vin_documents")
        row = client.sink["row"]
        self.assertEqual(row["vin"], VIN_A)
        self.assertEqual(row["repair_order_date"], "2026-04-02")
        self.assertEqual(row["repair_order_number"], "RO-9")
        self.assertEqual(row["document_type"], "Scan Report")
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
                document_type="Scan Report", repair_order_number="RO-9",
            )
        self.assertTrue(failing.sink["removed"])
        self.assertTrue(failing.sink["removed"][0].startswith(VIN_A + "/"))

    def test_signed_download_url_is_absolute_and_short_lived(self):
        path = f"{VIN_A}/doc/scan.pdf"
        client = _SignedClient({"signedURL": "https://example.test/object?token=abc&x=1"})
        url = SupabaseVinDocumentStore(client).signed_download_url(path)
        self.assertEqual(url, "https://example.test/object?token=abc&x=1")
        self.assertEqual(client.bucket, "vin-documents")
        self.assertEqual(client.path, path)
        self.assertEqual(client.expires_in, SIGNED_URL_SECONDS)
        self.assertEqual(SIGNED_URL_SECONDS, 300)
        camel = _SignedClient({"signedUrl": "https://example.test/other"})
        self.assertEqual(
            SupabaseVinDocumentStore(camel).signed_download_url(path),
            "https://example.test/other",
        )
        self.assertIsNone(
            SupabaseVinDocumentStore(
                _SignedClient({"signedURL": "/object/sign/file"})
            ).signed_download_url(path)
        )
        self.assertIsNone(
            SupabaseVinDocumentStore(_SignedClient({})).signed_download_url(path)
        )


class DocumentTypeTests(unittest.TestCase):
    def _upload(self, store, **overrides):
        fields = dict(
            vin=VIN_A,
            filename="scan.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 3, 2),
            repair_order_number="580317",
            document_type="Scan Report",
        )
        fields.update(overrides)
        return store.upload(**fields)

    def test_every_label_is_stored_and_unknown_values_are_refused(self):
        store = MemoryVinDocumentStore()
        for label in DOCUMENT_TYPES:
            with self.subTest(label=label):
                saved = self._upload(store, filename=f"{label}.pdf", document_type=label)
                self.assertEqual(saved.document_type, label)
                self.assertEqual(document_to_row(saved)["document_type"], label)
        self.assertEqual(
            [item.document_type for item in store.list_for_vin(VIN_A)],
            list(DOCUMENT_TYPES),
        )
        refused = [
            (None, "Choose a document type."),
            ("", "Choose a document type."),
            ("   ", "Choose a document type."),
            ("Invoice", "Choose a document type from the list."),
            ("scan report", "Choose a document type from the list."),
        ]
        for value, message in refused:
            with self.subTest(value=value):
                before = len(store.list_for_vin(VIN_A))
                with self.assertRaises(VinDocumentError) as caught:
                    self._upload(store, document_type=value)
                self.assertEqual(str(caught.exception), message)
                self.assertEqual(len(store.list_for_vin(VIN_A)), before)

        client = _UploadClient()
        with self.assertRaises(VinDocumentError) as remote:
            SupabaseVinDocumentStore(client).upload(
                vin=VIN_A,
                filename="scan.pdf",
                data=_pdf("SCAN"),
                repair_order_date=date(2026, 4, 2),
                repair_order_number="RO-9",
                document_type="Not a type",
            )
        self.assertEqual(str(remote.exception), "Choose a document type from the list.")
        self.assertNotIn("path", client.sink)
        self.assertNotIn("row", client.sink)

    def test_folder_groups_by_type_ahead_of_repair_order_date(self):
        store = MemoryVinDocumentStore()
        pictures = self._upload(
            store,
            filename="wheel.jpg",
            data=_jpeg(),
            repair_order_date=date(2026, 1, 1),
            document_type="Pictures",
        )
        misc = self._upload(
            store,
            filename="note.pdf",
            repair_order_date=date(2026, 1, 2),
            document_type="Misc Documents",
        )
        scan = self._upload(
            store,
            filename="after.pdf",
            repair_order_date=date(2026, 8, 1),
            document_type="After Repair Scan Report",
        )
        before = self._upload(
            store,
            filename="before.pdf",
            repair_order_date=date(2026, 7, 1),
            document_type="Before Repair Scan Report",
        )
        folder = store.list_for_vin(VIN_A)
        self.assertEqual(
            [item.id for item in folder],
            [before.id, scan.id, pictures.id, misc.id],
        )
        only = filter_documents_by_type(folder, "Pictures")
        self.assertEqual([item.id for item in only], [pictures.id])
        self.assertEqual(filter_documents_by_type(folder, "All types"), folder)
        self.assertEqual(export_pdf_filename(VIN_A, only), f"{VIN_A}-Pictures.pdf")
        self.assertEqual(export_pdf_filename(VIN_A, folder), f"{VIN_A}-documents.pdf")

    def test_combined_pdf_names_the_document_type(self):
        exported = export_selected_to_pdf(
            [
                ExportItem("after.pdf", "application/pdf", _pdf("AFTER-SCAN"), "After Repair Scan Report"),
                ExportItem("wheel.jpg", "image/jpeg", _jpeg(), "Pictures"),
            ]
        )
        text = _text(exported)
        self.assertIn("After Repair Scan Report", text)
        self.assertIn("after.pdf", text)
        self.assertIn("AFTER-SCAN", text)
        self.assertIn("Pictures", text)
        self.assertIn("wheel.jpg", text)
        self.assertEqual(_pages(exported), 4)


class UploadSizeTests(unittest.TestCase):
    def test_over_limit_message_names_the_file_and_size(self):
        message = file_too_large_message("alignment.pdf", MAX_UPLOAD_BYTES + 1)
        self.assertIn("alignment.pdf", message)
        self.assertIn("209,715,201 bytes", message)
        self.assertIn("200 MB", message)
        large = file_too_large_message("photo.jpg", 250 * 1024 * 1024)
        self.assertIn("photo.jpg", large)
        self.assertIn("250.0 MB", large)
        self.assertEqual(MAX_UPLOAD_BYTES, 200 * 1024 * 1024)

    def test_prepare_rejects_a_file_over_the_limit_and_keeps_the_limit(self):
        payload = _pdf("TOO-BIG")
        with patch("lib.vin_documents.MAX_UPLOAD_BYTES", len(payload) - 1):
            with self.assertRaises(VinDocumentError) as caught:
                prepare_new_document(
                    vin=VIN_A,
                    filename="huge-scan.pdf",
                    data=payload,
                    repair_order_date=date(2026, 3, 2),
                    repair_order_number="580317",
                    document_type="Scan Report",
                )
        self.assertIn("huge-scan.pdf", str(caught.exception))
        self.assertIn("200 MB", str(caught.exception))
        kept = prepare_new_document(
            vin=VIN_A,
            filename="ok.pdf",
            data=payload,
            repair_order_date=date(2026, 3, 2),
            repair_order_number="580317",
            document_type="Pictures",
        )
        self.assertEqual(kept.byte_size, len(payload))
        self.assertEqual(kept.document_type, "Pictures")

    def test_large_excel_skips_a_full_parse(self):
        blob = b"PK\x03\x04" + b"not-a-real-workbook"
        with self.assertRaises(VinDocumentError):
            prepare_new_document(
                vin=VIN_A,
                filename="broken.xlsx",
                data=blob,
                repair_order_date=date(2026, 3, 2),
                repair_order_number="580317",
                document_type="Misc Documents",
            )
        with patch("lib.vin_documents.EXCEL_FULL_CHECK_BYTES", 4):
            saved = prepare_new_document(
                vin=VIN_A,
                filename="broken.xlsx",
                data=blob,
                repair_order_date=date(2026, 3, 2),
                repair_order_number="580317",
                document_type="Misc Documents",
            )
        self.assertEqual(saved.original_filename, "broken.xlsx")
        self.assertEqual(saved.document_type, "Misc Documents")

    def test_export_refuses_more_than_200_mb_and_downscales_images(self):
        wide = Image.new("RGB", (2000, 10), (1, 2, 3))
        resized = downscale_image(wide)
        self.assertEqual(resized.size, (1600, 8))
        self.assertTrue(
            inline_preview_allowed("application/pdf", "scan.pdf", PREVIEW_SKIP_BYTES)
        )
        self.assertFalse(
            inline_preview_allowed("application/pdf", "scan.pdf", PREVIEW_SKIP_BYTES + 1)
        )
        self.assertFalse(
            inline_preview_allowed(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "scan.xlsx",
                PREVIEW_SKIP_BYTES + 1,
            )
        )
        self.assertTrue(
            inline_preview_allowed("image/jpeg", "wheel.jpg", PREVIEW_SKIP_BYTES + 1)
        )
        self.assertIn("200.0 MB", export_too_large_message(EXPORT_TOTAL_LIMIT_BYTES + 5 * 1024 * 1024))
        self.assertIn("Choose a smaller set", export_too_large_message(EXPORT_TOTAL_LIMIT_BYTES + 1))
        with patch("lib.vin_document_pdf.EXPORT_TOTAL_LIMIT_BYTES", 10):
            with self.assertRaises(PdfExportError) as caught:
                export_selected_to_pdf(
                    [ExportItem("a.pdf", "application/pdf", _pdf("A"), "Scan Report")]
                )
        self.assertIn("Choose a smaller set", str(caught.exception))
        with patch("lib.vin_document_pdf.EXCEL_EXPORT_MAX_BYTES", 10):
            with self.assertRaises(PdfExportError) as excel_error:
                export_selected_to_pdf(
                    [
                        ExportItem(
                            "scan.xlsx",
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            _xlsx([("A", "B")]),
                            "Scan Report",
                        )
                    ]
                )
        self.assertIn("scan.xlsx", str(excel_error.exception))
        self.assertIn("Download the original", str(excel_error.exception))

    def test_storage_upload_uses_a_longer_timeout(self):
        keyword = _TimeoutKeywordClient()
        SupabaseVinDocumentStore(keyword).upload(
            vin=VIN_A,
            filename="scan.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 4, 2),
            repair_order_number="RO-9",
            document_type="Scan Report",
        )
        self.assertEqual(keyword.sink["timeout"], UPLOAD_TIMEOUT_SECONDS)
        self.assertEqual(UPLOAD_TIMEOUT_SECONDS, 300)

        http = _TimeoutHttpClient()
        SupabaseVinDocumentStore(http).upload(
            vin=VIN_A,
            filename="scan.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 4, 2),
            repair_order_number="RO-9",
            document_type="Pictures",
        )
        self.assertEqual(http.seen_timeout, UPLOAD_TIMEOUT_SECONDS)
        self.assertEqual(http._client.timeout, 20)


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
        self.assertNotIn("(optional)", view)
        self.assertIn('st.text_input(\n            "Repair order number",', view)
        self.assertIn("validate_upload_vin", view)
        self.assertIn("clean_repair_order_number", view)
        self.assertIn("Repair order date is required.", view)
        self.assertNotIn("<iframe", view)
        self.assertNotIn("data:application/pdf", view)
        self.assertNotIn("base64", view)
        self.assertIn("pdf_preview_pages", view)
        self.assertIn("Open in new tab", view)
        self.assertIn('mime=document.content_type or "application/octet-stream"', view)
        self.assertIn("file_name=document.original_filename", view)
        self.assertIn('placeholder="Choose document type"', view)
        self.assertIn("index=None", view)
        self.assertIn("Filter by document type", view)
        self.assertIn("Up to 200 MB each.", view)
        self.assertIn("Files over 25 MB are not loaded into this page.", view)
        self.assertIn('class="badge badge-live"', view)
        type_sql = (ROOT / "supabase" / "vin_documents_document_type.sql").read_text().strip()
        self.assertEqual(type_sql, _DOCUMENT_TYPE_SQL.strip())
        self.assertIn(type_sql, schema)
        self.assertNotIn("document_type", standalone)
        self.assertIn("vin_documents_document_type_check", type_sql)
        self.assertIn("209715200", type_sql)
        for label in DOCUMENT_TYPES:
            self.assertIn(f"'{label}'", type_sql)
        config = (ROOT / ".streamlit" / "config.toml").read_text()
        self.assertIn("maxUploadSize = 200", config)
        self.assertIn('primaryColor = "#00d4ff"', config)
        self.assertIn("gatherUsageStats = false", config)


class _SignedClient:
    def __init__(self, result):
        self.result = result
        self.storage = self
        self.bucket = None
        self.path = None
        self.expires_in = None

    def from_(self, name):
        self.bucket = name
        return self

    def create_signed_url(self, path, expires_in):
        self.path = path
        self.expires_in = expires_in
        return self.result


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


class _TimeoutKeywordClient(_UploadClient):
    def upload(self, path, file, file_options=None, timeout=None):
        self.sink["timeout"] = timeout
        self.sink["path"] = path
        self.sink["file"] = file
        self.sink["options"] = file_options


class _TimeoutHttpClient(_UploadClient):
    def __init__(self):
        super().__init__()
        self._client = SimpleNamespace(timeout=20)
        self.seen_timeout = None

    def upload(self, path, file, file_options=None):
        self.seen_timeout = self._client.timeout
        super().upload(path, file, file_options)


if __name__ == "__main__":
    unittest.main()
