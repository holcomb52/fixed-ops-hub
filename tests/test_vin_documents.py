"""VIN folder, upload metadata, search, selected PDF export, and 24-month retention."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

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
from lib.app_auth import (
    ROLE_ADMIN,
    ROLE_ADVISOR,
    ROLE_PARTS_MANAGER,
    ROLE_TECHNICIAN,
    ROLE_WARRANTY_ADMIN,
)
from lib.vin_document_technician_store import (
    MISSING_PODS_MESSAGE,
    MISSING_TABLE_MESSAGE,
    MemoryVinDocumentTechnicianStore,
    SupabaseVinDocumentTechnicianStore,
    load_diagnostic_pod_technician_names,
    load_extra_vin_technician_names,
    technician_names_from_pod_rows,
)
from lib.vin_document_report import (
    INVALID_RANGE_MESSAGE,
    NOT_RECORDED_LABEL,
    build_technician_upload_report,
    month_to_date_range,
    uploaded_eastern_date,
    validate_report_date_range,
)
from lib.vin_document_report_pdf import (
    REPORT_TITLE,
    generate_vin_technician_upload_report_pdf,
    vin_technician_upload_report_pdf_filename,
)
from lib.vin_documents import (
    DOCUMENT_TYPES,
    MAX_UPLOAD_BYTES,
    PREVIEW_SKIP_BYTES,
    UPLOAD_EXTENSIONS,
    MemoryVinDocumentStore,
    VinDocumentError,
    add_months,
    alphabetical_technician_names,
    can_add_vin_document_technician,
    can_view_vin_admin_tab,
    can_view_vin_report_tab,
    clean_technician_name,
    document_to_row,
    documents_for_export,
    documents_matching_repair_order,
    export_pdf_filename,
    file_too_large_message,
    filter_documents_by_type,
    group_documents_for_library,
    is_eligible_for_removal,
    load_upload_technician_names,
    prepare_new_document,
    prepare_vin_document_technician_name,
    repair_order_matches,
    resolve_folder_search,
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


def _png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (32, 24), (20, 160, 40)).save(buffer, format="PNG")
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
        self.assertIsNone(row["technician_name"])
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
        self.assertIsNone(row["technician_name"])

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
        self.assertIn("There is no delete button.", view)
        self.assertIn("Only an admin can delete a file, and that delete is permanent.", view)
        self.assertIn("Yes, permanently delete {document.original_filename}", view)
        self.assertIn("role=current_role()", view)
        self.assertNotIn('role="admin"', view)
        self.assertNotIn("role=ROLE_ADMIN", view)
        self.assertIn("Hide preview", view)
        self.assertIn("Close preview", view)
        self.assertIn("VIN or repair order number", view)
        self.assertIn("Full or partial VIN, or RO number", view)
        self.assertIn("Enter a VIN or repair order number to open its folder.", view)
        self.assertIn("Show all files for this VIN", view)
        self.assertIn("search_folders", view)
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
        index_sql = (ROOT / "supabase" / "vin_documents_repair_order_index.sql").read_text()
        self.assertIn("vin_documents_repair_order_number_idx", index_sql)
        self.assertIn("repair_order_number", index_sql)
        self.assertNotIn("vin_documents_repair_order_number_idx", standalone)
        self.assertNotIn(index_sql.strip(), schema)
        technician_sql = (ROOT / "supabase" / "vin_documents_technician_name.sql").read_text()
        self.assertIn("add column if not exists technician_name text", technician_sql)
        self.assertIn("vin_documents_technician_name_length", technician_sql)
        self.assertIn("add column if not exists technician_name text", schema)
        self.assertIn("vin_documents_technician_name_idx", schema)
        self.assertNotIn("technician_name", standalone)
        self.assertIn("Choose your name", view)
        self.assertIn("can_view_vin_admin_tab", view)
        self.assertIn("can_view_vin_report_tab", view)
        self.assertIn('tab_labels.append("Admin")', view)
        self.assertIn('tab_labels.append("Report")', view)
        extra_sql = (ROOT / "supabase" / "vin_document_technicians.sql").read_text()
        enable = (ROOT / "supabase" / "enable_rls.sql").read_text()
        self.assertIn("create table if not exists public.vin_document_technicians", extra_sql)
        self.assertIn("vin_document_technicians_name_lower_idx", extra_sql)
        self.assertIn("grant select, insert on table public.vin_document_technicians to service_role", extra_sql)
        self.assertIn("create table if not exists public.vin_document_technicians", schema)
        self.assertIn("vin_document_technicians", enable)
        self.assertIn("Add technician", view)
        self.assertIn("This does not add the technician to payroll.", view)
        self.assertIn("Diagnostic Pods technicians", view)
        self.assertIn("diagnostic_pod_techs", (ROOT / "lib" / "vin_document_technician_store.py").read_text())
        self.assertNotIn("load_payroll_technician_names", view)
        self.assertNotIn("load_payroll_technician_names", (ROOT / "lib" / "vin_documents.py").read_text())
        self.assertNotIn("save_roster", view)
        self.assertNotIn("lib.tech_roster", view)
        self.assertNotIn("from lib.tech_roster", view)


class _UiStore(MemoryVinDocumentStore):
    """Memory vault plus the signed link the folder page asks for."""

    def __init__(self) -> None:
        super().__init__()
        self.downloads = 0
        self._technician_column_ready = True

    def technician_column_ready(self) -> bool:
        return self._technician_column_ready

    def download(self, storage_path: str) -> bytes:
        self.downloads += 1
        return super().download(storage_path)

    def signed_download_url(self, storage_path: str, expires_in: int = 300) -> str:
        return "https://example.test/object?token=abc"


def _ui_text(at) -> str:
    parts: list[str] = []
    for group_name in ("markdown", "caption", "info", "success", "warning", "error", "text"):
        for element in getattr(at, group_name):
            parts.append(str(getattr(element, "value", "") or ""))
    for element in at.button:
        parts.append(element.label or "")
    for element in getattr(at, "dataframe", []):
        value = getattr(element, "value", None)
        if value is not None:
            parts.append(str(value))
    return "\n".join(parts)


def _pdf_text(data: bytes) -> str:
    return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(data)).pages)


def _run_vin_ui(timeout: int = 90):
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(ROOT / "tests" / "vin_ui_harness.py"), default_timeout=timeout)
    app.run(timeout=timeout)
    if len(app.exception):
        detail = getattr(app.exception[0], "value", None) or app.exception[0]
        raise AssertionError(detail)
    return app


class FolderSearchTests(unittest.TestCase):
    def _store(self) -> MemoryVinDocumentStore:
        store = MemoryVinDocumentStore()
        uploads = [
            (VIN_A, "a.pdf", "580317", "Scan Report", date(2026, 3, 2)),
            (VIN_A, "b.jpg", "580999", "Pictures", date(2026, 3, 3)),
            (VIN_A, "c.pdf", "999001", "Misc Documents", date(2026, 3, 4)),
            (VIN_A, "d.pdf", "RO-9", "Misc Documents", date(2026, 3, 5)),
            (VIN_A, "e.pdf", "SHARED-9", "Misc Documents", date(2026, 3, 6)),
            (VIN_B, "f.pdf", "580318", "Scan Report", date(2026, 3, 7)),
            (VIN_B, "g.pdf", "SHARED-9", "Misc Documents", date(2026, 3, 8)),
        ]
        for vin, name, ro, kind, day in uploads:
            data = _jpeg() if name.endswith(".jpg") else _pdf(name)
            store.upload(
                vin=vin,
                filename=name,
                data=data,
                repair_order_date=day,
                repair_order_number=ro,
                document_type=kind,
            )
        return store

    def test_exact_and_partial_repair_order_matches(self):
        self.assertTrue(repair_order_matches("580317", "580317"))
        self.assertTrue(repair_order_matches("580317", "  580317  "))
        self.assertTrue(repair_order_matches("580317", "580"))
        self.assertTrue(repair_order_matches("RO-9", "ro-9"))
        self.assertTrue(repair_order_matches("RO 9", "ro  9"))
        self.assertFalse(repair_order_matches("RO-9", "RO9"))
        self.assertFalse(repair_order_matches("580317", "999001"))
        self.assertFalse(repair_order_matches(None, "580317"))
        self.assertFalse(repair_order_matches("580317", "   "))
        self.assertFalse(repair_order_matches("580317", None))

    def test_store_search_opens_one_vin_and_lists_many(self):
        store = self._store()
        exact = store.search_folders("580317")
        self.assertEqual(exact.open_vin, VIN_A)
        self.assertEqual(exact.repair_order_filter, "580317")
        self.assertFalse(exact.start_empty_folder)
        matched = documents_matching_repair_order(store.list_for_vin(VIN_A), exact.repair_order_filter)
        self.assertEqual([item.repair_order_number for item in matched], ["580317"])

        partial_one = store.search_folders("580999")
        self.assertEqual(partial_one.open_vin, VIN_A)
        self.assertEqual(partial_one.repair_order_filter, "580999")

        hyphen = store.search_folders("  ro-9 ")
        self.assertEqual(hyphen.open_vin, VIN_A)
        self.assertEqual(hyphen.repair_order_filter, "ro-9")
        self.assertTrue(hyphen.hits[0].matched_by_repair_order)

        both = store.search_folders("580")
        self.assertIsNone(both.open_vin)
        self.assertIsNone(both.repair_order_filter)
        self.assertEqual([hit.vin for hit in both.hits], [VIN_A, VIN_B])
        by_vin = {hit.vin: hit for hit in both.hits}
        self.assertEqual(by_vin[VIN_A].repair_order_numbers, ("580317", "580999"))
        self.assertEqual(by_vin[VIN_B].repair_order_numbers, ("580318",))
        self.assertTrue(all(hit.matched_by_repair_order for hit in both.hits))

        shared = store.search_folders("shared-9")
        self.assertIsNone(shared.open_vin)
        self.assertEqual([hit.vin for hit in shared.hits], [VIN_A, VIN_B])
        self.assertTrue(all(hit.repair_order_numbers == ("SHARED-9",) for hit in shared.hits))

        same_vin = documents_matching_repair_order(store.list_for_vin(VIN_A), "580")
        self.assertEqual([item.repair_order_number for item in same_vin], ["580317", "580999"])

    def test_vin_search_still_opens_without_hiding_other_files(self):
        store = self._store()
        exact = store.search_folders(VIN_A.lower())
        self.assertEqual(exact.open_vin, VIN_A)
        self.assertIsNone(exact.repair_order_filter)
        self.assertFalse(exact.start_empty_folder)

        partial = store.search_folders("lc123")
        self.assertEqual(partial.open_vin, VIN_A)
        self.assertIsNone(partial.repair_order_filter)

        many = store.search_folders("123456")
        self.assertIsNone(many.open_vin)
        self.assertEqual([hit.vin for hit in many.hits], [VIN_A, VIN_B])
        self.assertFalse(any(hit.matched_by_repair_order for hit in many.hits))
        self.assertIn("580317", many.hits[0].repair_order_numbers)
        self.assertIn("SHARED-9", many.hits[0].repair_order_numbers)
        self.assertIn("580318", many.hits[1].repair_order_numbers)

        fresh = store.search_folders("JH4KA8270MC000000")
        self.assertEqual(fresh.open_vin, "JH4KA8270MC000000")
        self.assertTrue(fresh.start_empty_folder)
        self.assertIsNone(fresh.repair_order_filter)

        # "RO9" is a legal VIN search and is not the stored number "RO-9".
        untouched = store.search_folders("RO9")
        self.assertEqual(untouched.open_vin, "RO9")
        self.assertTrue(untouched.start_empty_folder)
        self.assertIsNone(untouched.repair_order_filter)

        with self.assertRaises(VinDocumentError) as blank:
            store.search_folders("   ")
        self.assertEqual(str(blank.exception), "Enter a VIN or repair order number.")
        with self.assertRaises(VinDocumentError) as bad:
            store.search_folders("1C4-RJ")
        self.assertIn("No repair order number matches", str(bad.exception))

    def test_unique_vin_match_is_not_filtered_when_an_ro_also_contains_it(self):
        result = resolve_folder_search(
            "LC123",
            [VIN_A],
            [(VIN_A, "LC123EXTRA"), (VIN_A, "580317")],
        )
        self.assertEqual(result.open_vin, VIN_A)
        self.assertIsNone(result.repair_order_filter)

    def test_ro_on_a_second_vin_is_listed_with_an_exact_vin(self):
        result = resolve_folder_search(
            VIN_A,
            [VIN_A, VIN_B],
            [(VIN_A, "580317"), (VIN_B, VIN_A)],
        )
        self.assertIsNone(result.open_vin)
        self.assertEqual([hit.vin for hit in result.hits], [VIN_A, VIN_B])
        self.assertFalse(result.hits[0].matched_by_repair_order)
        self.assertTrue(result.hits[1].matched_by_repair_order)
        self.assertEqual(result.hits[1].repair_order_numbers, (VIN_A,))

    def test_supabase_search_reads_vin_and_repair_order_number(self):
        store = self._store()
        rows = [
            {"vin": vin, "repair_order_number": number}
            for vin, number in store.list_vin_repair_orders()
        ]
        rows.append({"vin": "3FAHP0HA6AR123999", "repair_order_number": None})
        client = _IndexClient(rows)
        remote = SupabaseVinDocumentStore(client)
        local = store.search_folders("SHARED-9")
        found = remote.search_folders("SHARED-9")
        self.assertEqual(client.table_name, "vin_documents")
        self.assertEqual(client.columns, "vin,repair_order_number")
        self.assertEqual([hit.vin for hit in found.hits], [hit.vin for hit in local.hits])
        self.assertIsNone(found.open_vin)
        blank = remote.search_folders("3FAHP0HA6AR123999")
        self.assertEqual(blank.open_vin, "3FAHP0HA6AR123999")
        self.assertIsNone(blank.repair_order_filter)


class VinDeleteTests(unittest.TestCase):
    def test_only_admin_can_delete_and_both_copies_are_removed(self):
        store = MemoryVinDocumentStore()
        kept = store.upload(
            vin=VIN_A,
            filename="kept.pdf",
            data=_pdf("KEPT"),
            repair_order_date=date(2026, 3, 2),
            repair_order_number="580317",
            document_type="Scan Report",
        )
        victim_bytes = _pdf("GONE")
        victim = store.upload(
            vin=VIN_A,
            filename="gone.pdf",
            data=victim_bytes,
            repair_order_date=date(2026, 3, 3),
            repair_order_number="580318",
            document_type="Pictures",
        )
        other = store.upload(
            vin=VIN_B,
            filename="other.pdf",
            data=_pdf("OTHER"),
            repair_order_date=date(2026, 3, 4),
            repair_order_number="580319",
            document_type="Scan Report",
        )
        for role in (
            ROLE_PARTS_MANAGER,
            ROLE_TECHNICIAN,
            ROLE_ADVISOR,
            ROLE_WARRANTY_ADMIN,
            "",
            "Admin",
            None,
        ):
            with self.subTest(role=role):
                with self.assertRaises(VinDocumentError) as caught:
                    store.delete(victim, role=role)
                self.assertEqual(str(caught.exception), "Only an admin can delete a file.")
        self.assertEqual(store.download(victim.storage_path), victim_bytes)
        self.assertEqual(
            {item.id for item in store.list_for_vin(VIN_A)},
            {kept.id, victim.id},
        )
        store.delete(victim, role=ROLE_ADMIN)
        self.assertEqual([item.id for item in store.list_for_vin(VIN_A)], [kept.id])
        self.assertEqual([item.id for item in store.list_for_vin(VIN_B)], [other.id])
        with self.assertRaises(VinDocumentError):
            store.download(victim.storage_path)
        with self.assertRaises(VinDocumentError) as missing:
            store.delete(victim, role=ROLE_ADMIN)
        self.assertEqual(str(missing.exception), "That file is no longer stored.")

    def test_supabase_delete_removes_storage_then_the_row_and_refuses_other_roles(self):
        document = prepare_new_document(
            vin=VIN_A,
            filename="gone.pdf",
            data=_pdf("GONE"),
            repair_order_date=date(2026, 4, 2),
            repair_order_number="580317",
            document_type="Scan Report",
        )
        client = _DeleteClient()
        store = SupabaseVinDocumentStore(client)
        for role in (ROLE_PARTS_MANAGER, ROLE_TECHNICIAN, ROLE_ADVISOR, ROLE_WARRANTY_ADMIN):
            with self.subTest(role=role):
                with self.assertRaises(VinDocumentError) as caught:
                    store.delete(document, role=role)
                self.assertEqual(str(caught.exception), "Only an admin can delete a file.")
        self.assertEqual(client.events, [])
        self.assertEqual(client.removed, [])
        self.assertEqual(client.deleted_ids, [])

        store.delete(document, role=ROLE_ADMIN)
        self.assertEqual(client.events, ["remove", "delete"])
        self.assertEqual(client.bucket, "vin-documents")
        self.assertEqual(client.table_name, "vin_documents")
        self.assertEqual(client.removed, [document.storage_path])
        self.assertEqual(client.deleted_ids, [document.id])
        self.assertEqual(client.eq_column, "id")

        failing = _DeleteClient(fail_remove=True)
        with self.assertRaises(RuntimeError):
            SupabaseVinDocumentStore(failing).delete(document, role=ROLE_ADMIN)
        self.assertEqual(failing.events, [])
        self.assertEqual(failing.deleted_ids, [])


class VinFolderUiTests(unittest.TestCase):
    def setUp(self):
        import views.vin_documents as view

        from tests.vin_ui_state import HARNESS

        self.view = view
        self._get_supabase = view.get_supabase
        self._store_cls = view.SupabaseVinDocumentStore
        self.harness = HARNESS
        self.store = _UiStore()
        self.alpha = self.store.upload(
            vin=VIN_A,
            filename="alpha-scan.pdf",
            data=_pdf("ALPHA"),
            repair_order_date=date(2026, 3, 2),
            repair_order_number="580317",
            document_type="Scan Report",
        )
        self.beta = self.store.upload(
            vin=VIN_A,
            filename="beta-photo.jpg",
            data=_jpeg(),
            repair_order_date=date(2026, 3, 3),
            repair_order_number="999001",
            document_type="Pictures",
        )
        HARNESS.store = self.store
        HARNESS.role = ROLE_ADMIN
        HARNESS.vin = VIN_A
        HARNESS.open_folder = True
        HARNESS.ro_filter = ""
        HARNESS.reset_technician_store()

    def tearDown(self):
        self.view.get_supabase = self._get_supabase
        self.view.SupabaseVinDocumentStore = self._store_cls
        self.harness.store = None
        self.harness.open_folder = False
        self.harness.ro_filter = ""
        self.harness.reset_technician_store()

    def test_search_box_accepts_a_vin_or_repair_order_number(self):
        self.harness.open_folder = False
        app = _run_vin_ui()
        box = app.text_input(key="vin_search_text")
        self.assertEqual(box.label, "VIN or repair order number")
        self.assertEqual(box.placeholder, "Full or partial VIN, or RO number")
        self.assertIn("Enter a VIN or repair order number to open its folder.", _ui_text(app))
        self.assertIn("Open folder", [button.label for button in app.button])

    def test_preview_toggles_and_only_one_file_is_open(self):
        self.harness.role = ROLE_TECHNICIAN
        app = _run_vin_ui()
        labels = [button.label for button in app.button]
        self.assertNotIn("Delete", labels)
        self.assertNotIn("Hide preview", labels)
        self.assertEqual(labels.count("View / download"), 4)
        self.assertIn("There is no delete button.", _ui_text(app))
        self.assertNotIn("Only an admin can delete", _ui_text(app))
        self.assertEqual(len(app.checkbox), 2)

        app.checkbox(key=f"vin_sel_{self.alpha.id}").check().run(timeout=90)
        self.assertTrue(app.checkbox(key=f"vin_sel_{self.alpha.id}").value)

        self.assertEqual(self.store.downloads, 0)
        app.button(key=f"vin_view_{self.alpha.id}").click().run(timeout=90)
        self.assertEqual(self.store.downloads, 1)
        self.assertEqual(app.button(key=f"vin_view_{self.alpha.id}").label, "Hide preview")
        self.assertEqual(app.button(key=f"vin_view_{self.beta.id}").label, "View / download")
        self.assertEqual([button.label for button in app.button].count("Close preview"), 2)
        app.button(key=f"vin_close_top_{self.alpha.id}")
        app.button(key=f"vin_close_bottom_{self.alpha.id}")
        self.assertEqual(len(app.download_button), 1)
        self.assertEqual(app.download_button[0].label, "Save file")
        self.assertGreaterEqual(len(app.image), 1)
        self.assertIn("Open in new tab", _ui_text(app))
        self.assertIn("This link expires in 5 minutes.", _ui_text(app))
        self.assertTrue(app.checkbox(key=f"vin_sel_{self.alpha.id}").value)
        self.assertNotIn("Delete", [button.label for button in app.button])

        app.button(key=f"vin_close_bottom_{self.alpha.id}").click().run(timeout=90)
        self.assertEqual(self.store.downloads, 1)
        self.assertEqual(len(app.download_button), 0)
        self.assertEqual([button.label for button in app.button].count("Close preview"), 0)
        self.assertEqual(app.button(key=f"vin_view_{self.alpha.id}").label, "View / download")
        self.assertTrue(app.checkbox(key=f"vin_sel_{self.alpha.id}").value)

        app.button(key=f"vin_view_{self.alpha.id}").click().run(timeout=90)
        self.assertEqual(self.store.downloads, 2)
        self.assertEqual(app.button(key=f"vin_view_{self.alpha.id}").label, "Hide preview")
        app.button(key=f"vin_view_{self.alpha.id}").click().run(timeout=90)
        self.assertEqual(self.store.downloads, 2)
        self.assertEqual(len(app.download_button), 0)

        app.button(key=f"vin_view_{self.alpha.id}").click().run(timeout=90)
        app.button(key=f"vin_view_{self.beta.id}").click().run(timeout=90)
        self.assertEqual(self.store.downloads, 4)
        self.assertEqual(len(app.download_button), 1)
        self.assertEqual(app.button(key=f"vin_view_{self.beta.id}").label, "Hide preview")
        self.assertEqual(app.button(key=f"vin_view_{self.alpha.id}").label, "View / download")
        self.assertEqual([button.label for button in app.button].count("Close preview"), 2)
        self.assertTrue(app.checkbox(key=f"vin_sel_{self.alpha.id}").value)

    def test_repair_order_filter_can_show_the_rest_of_the_vin(self):
        self.harness.role = ROLE_PARTS_MANAGER
        self.harness.ro_filter = "580317"
        app = _run_vin_ui()
        text = _ui_text(app)
        keys = [button.key for button in app.button]
        self.assertIn("alpha-scan.pdf", text)
        self.assertIn(f"vin_view_{self.alpha.id}", keys)
        self.assertNotIn(f"vin_view_{self.beta.id}", keys)
        self.assertIn(f"vin_lib_view_{self.beta.id}", keys)
        self.assertIn("Showing 1 file(s) whose repair order number matches 580317.", text)
        self.assertIn("There is no delete button.", text)
        self.assertNotIn("Delete", [button.label for button in app.button])

        app.button(key="vin_ro_show_all_btn").click().run(timeout=90)
        text = _ui_text(app)
        keys = [button.key for button in app.button]
        self.assertIn("alpha-scan.pdf", text)
        self.assertIn("beta-photo.jpg", text)
        self.assertIn(f"vin_view_{self.beta.id}", keys)
        self.assertEqual(text.count("Matches this repair order search."), 1)
        self.assertIn("Show only the matching repair order", [button.label for button in app.button])

        app.button(key="vin_ro_show_matches_btn").click().run(timeout=90)
        text = _ui_text(app)
        keys = [button.key for button in app.button]
        self.assertIn("alpha-scan.pdf", text)
        self.assertIn(f"vin_view_{self.alpha.id}", keys)
        self.assertNotIn(f"vin_view_{self.beta.id}", keys)
        self.assertIn(f"vin_lib_view_{self.beta.id}", keys)

    def test_ro_search_can_show_all_files_and_return_to_the_match(self):
        """Search must set the flag and then draw the buttons without a key clash."""
        self.harness.open_folder = False
        self.harness.ro_filter = ""
        app = _run_vin_ui()
        app.text_input(key="vin_search_text").set_value("580317")
        next(button for button in app.button if button.label == "Open folder").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        text = _ui_text(app)
        keys = [button.key for button in app.button]
        self.assertIn("Showing 1 file(s) whose repair order number matches 580317.", text)
        self.assertIn("alpha-scan.pdf", text)
        self.assertIn(f"vin_view_{self.alpha.id}", keys)
        self.assertNotIn(f"vin_view_{self.beta.id}", keys)

        app.button(key="vin_ro_show_all_btn").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        text = _ui_text(app)
        keys = [button.key for button in app.button]
        self.assertIn("alpha-scan.pdf", text)
        self.assertIn("beta-photo.jpg", text)
        self.assertIn(f"vin_view_{self.beta.id}", keys)
        self.assertIn("Showing every file for this VIN.", text)

        app.button(key="vin_ro_show_matches_btn").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        text = _ui_text(app)
        keys = [button.key for button in app.button]
        self.assertIn("Showing 1 file(s) whose repair order number matches 580317.", text)
        self.assertIn("alpha-scan.pdf", text)
        self.assertIn(f"vin_view_{self.alpha.id}", keys)
        self.assertNotIn(f"vin_view_{self.beta.id}", keys)

    def test_admin_delete_asks_before_removing_the_file(self):
        self.harness.role = ROLE_ADMIN
        app = _run_vin_ui()
        self.assertIn("Only an admin can delete a file, and that delete is permanent.", _ui_text(app))
        self.assertNotIn("There is no delete button.", _ui_text(app))
        self.assertEqual([button.label for button in app.button].count("Delete"), 4)

        app.button(key=f"vin_del_{self.alpha.id}").click().run(timeout=90)
        confirm = app.button(key=f"vin_del_yes_{self.alpha.id}")
        self.assertEqual(confirm.label, "Yes, permanently delete alpha-scan.pdf")
        self.assertIn("This cannot be undone.", _ui_text(app))
        self.assertEqual([item.id for item in self.store.list_for_vin(VIN_A)], [self.alpha.id, self.beta.id])

        confirm.click().run(timeout=90)
        self.assertIn("Deleted alpha-scan.pdf.", _ui_text(app))
        self.assertEqual([item.id for item in self.store.list_for_vin(VIN_A)], [self.beta.id])
        with self.assertRaises(VinDocumentError):
            self.store.download(self.alpha.storage_path)
        self.assertEqual([button.label for button in app.button].count("Delete"), 2)
        self.assertNotIn("Yes, permanently delete alpha-scan.pdf", _ui_text(app))

    def test_tabs_library_and_shop_roles_cannot_delete(self):
        self.harness.role = ROLE_ADVISOR
        app = _run_vin_ui()
        self.assertEqual([tab.label for tab in app.tabs], ["Search", "Upload", "Library"])
        self.assertNotIn("Admin", [tab.label for tab in app.tabs])
        self.assertNotIn("Technician", [box.label for box in app.selectbox])
        self.assertNotIn("Delete", [button.label for button in app.button])
        self.assertIn("There is no delete button.", _ui_text(app))
        self.assertIn("Signed in as", (Path(__file__).resolve().parent.parent / "app.py").read_text())
        keys = [button.key for button in app.button if button.key]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertIn(f"vin_view_{self.alpha.id}", keys)
        self.assertIn(f"vin_lib_view_{self.alpha.id}", keys)
        self.assertIn(f"vin_lib_view_{self.beta.id}", keys)
        uploader = app.file_uploader[0]
        self.assertTrue(uploader.accept_multiple_files)
        allowed = {ext.lstrip(".") for ext in uploader.allowed_type}
        for ext in ("jpg", "jpeg", "png", "heic", "heif", "pdf"):
            self.assertIn(ext, allowed)
        labels = [box.label for box in app.text_input]
        self.assertIn("VIN", labels)
        self.assertIn("VIN or repair order number", labels)
        self.assertIn("Repair order number", labels)
        self.assertEqual(app.selectbox(key="vin_lib_type_filter").label, "Filter by document type")
        self.assertIn("VIN " + VIN_A, _ui_text(app))

    def test_upload_tab_saves_several_pictures_for_one_repair_order(self):
        self.harness.role = ROLE_WARRANTY_ADMIN
        self.harness.open_folder = False
        app = _run_vin_ui()
        self.assertNotIn("Delete", [button.label for button in app.button])
        app.file_uploader[0].set_value(
            [
                ("left.png", _png(), "image/png"),
                ("right.jpg", _jpeg(), "image/jpeg"),
            ]
        )
        app.text_input(key="vin_upload_vin").set_value(VIN_B)
        app.selectbox(key="vin_upload_document_type").set_value("Pictures")
        app.date_input(key="vin_upload_ro_date").set_value(date(2026, 4, 2))
        app.text_input(key="vin_upload_ro_number").set_value("580500")
        submit = next(button for button in app.form_submit_button if button.label == "Add files")
        submit.click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        saved = self.store.list_for_vin(VIN_B)
        self.assertEqual(
            sorted(item.original_filename for item in saved),
            ["left.png", "right.jpg"],
        )
        self.assertTrue(
            all(
                item.repair_order_number == "580500" and item.document_type == "Pictures"
                for item in saved
            )
        )
        self.assertIn(f"Added 2 file(s) to {VIN_B}.", _ui_text(app))
        self.assertIn("left.png", _ui_text(app))
        self.assertEqual([tab.label for tab in app.tabs], ["Search", "Upload", "Library", "Admin"])
        self.assertNotIn("Report", [tab.label for tab in app.tabs])
        self.assertTrue(all(item.technician_name is None for item in saved))


class TechnicianUploadTests(unittest.TestCase):
    def test_roster_names_are_unique_and_sorted_a_to_z(self):
        names = alphabetical_technician_names(
            ["Olan Halcomb", " carson linker ", "Derrick Opp", "Carson Linker", "", None]
        )
        self.assertEqual(names, ["carson linker", "Derrick Opp", "Olan Halcomb"])
        self.assertEqual(
            alphabetical_technician_names(["Zoe", "amy", "Bob"]),
            ["amy", "Bob", "Zoe"],
        )

    def test_admin_tab_is_only_for_admin_and_warranty_admin(self):
        self.assertTrue(can_view_vin_admin_tab(ROLE_ADMIN))
        self.assertTrue(can_view_vin_admin_tab(ROLE_WARRANTY_ADMIN))
        for role in (ROLE_TECHNICIAN, ROLE_ADVISOR, ROLE_PARTS_MANAGER, "", "Admin"):
            with self.subTest(role=role):
                self.assertFalse(can_view_vin_admin_tab(role))

    def test_report_tab_is_only_for_the_main_admin(self):
        self.assertTrue(can_view_vin_report_tab(ROLE_ADMIN))
        for role in (
            ROLE_WARRANTY_ADMIN,
            ROLE_TECHNICIAN,
            ROLE_ADVISOR,
            ROLE_PARTS_MANAGER,
            "",
            "Admin",
        ):
            with self.subTest(role=role):
                self.assertFalse(can_view_vin_report_tab(role))

    def test_technician_name_is_stored_and_unknown_names_are_refused(self):
        self.assertEqual(
            clean_technician_name("  Derrick   Opp  ", required=True, allowed=["Derrick Opp"]),
            "Derrick Opp",
        )
        with self.assertRaises(VinDocumentError) as missing:
            clean_technician_name("", required=True, allowed=["Derrick Opp"])
        self.assertEqual(str(missing.exception), "Choose your name from the technician list.")
        with self.assertRaises(VinDocumentError) as unknown:
            clean_technician_name("Not A Tech", required=True, allowed=["Derrick Opp"])
        self.assertEqual(str(unknown.exception), "Choose your name from the technician list.")
        self.assertIsNone(clean_technician_name(None))

        store = MemoryVinDocumentStore()
        saved = store.upload(
            vin=VIN_A,
            filename="scan.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 3, 2),
            repair_order_number="580317",
            document_type="Scan Report",
            technician_name="Derrick Opp",
        )
        self.assertEqual(saved.technician_name, "Derrick Opp")
        self.assertEqual(document_to_row(saved)["technician_name"], "Derrick Opp")
        loaded = row_to_document(document_to_row(saved))
        self.assertEqual(loaded.technician_name, "Derrick Opp")
        legacy = row_to_document(
            {
                "id": "old-row",
                "vin": VIN_A,
                "repair_order_date": "2026-03-02",
                "repair_order_number": "580317",
                "original_filename": "old.pdf",
                "content_type": "application/pdf",
                "storage_path": f"{VIN_A}/old-row/old.pdf",
                "byte_size": 4,
                "uploaded_at": "2026-03-02T00:00:00+00:00",
            }
        )
        self.assertIsNone(legacy.technician_name)

        client = _UploadClient()
        remote = SupabaseVinDocumentStore(client).upload(
            vin=VIN_A,
            filename="scan.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 4, 2),
            repair_order_number="RO-9",
            document_type="Scan Report",
            technician_name="Olan Halcomb",
        )
        self.assertEqual(remote.technician_name, "Olan Halcomb")
        self.assertEqual(client.sink["row"]["technician_name"], "Olan Halcomb")

    def test_upload_still_saves_when_technician_column_is_missing(self):
        client = _MissingTechnicianColumnClient()
        document = SupabaseVinDocumentStore(client).upload(
            vin=VIN_A,
            filename="scan.pdf",
            data=_pdf("SCAN"),
            repair_order_date=date(2026, 4, 2),
            repair_order_number="RO-9",
            document_type="Scan Report",
            technician_name="Derrick Opp",
        )
        self.assertEqual(document.original_filename, "scan.pdf")
        self.assertEqual(client.sink["path"], document.storage_path)
        self.assertNotIn("technician_name", client.sink["row"])
        listed = SupabaseVinDocumentStore(client)
        rows = listed.list_all()
        self.assertFalse(listed.technician_column_ready())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].original_filename, "scan.pdf")
        self.assertIsNone(rows[0].technician_name)


class TechnicianUploadUiTests(unittest.TestCase):
    def setUp(self):
        import views.vin_documents as view

        from tests.vin_ui_state import HARNESS

        self.view = view
        self._get_supabase = view.get_supabase
        self._store_cls = view.SupabaseVinDocumentStore
        self._load_names = view.load_upload_technician_names
        self.harness = HARNESS
        self.store = _UiStore()
        self.saved = self.store.upload(
            vin=VIN_A,
            filename="alpha-scan.pdf",
            data=_pdf("ALPHA"),
            repair_order_date=date(2026, 3, 2),
            repair_order_number="580317",
            document_type="Scan Report",
            technician_name="Olan Halcomb",
        )
        HARNESS.store = self.store
        HARNESS.role = ROLE_TECHNICIAN
        HARNESS.vin = VIN_A
        HARNESS.open_folder = False
        HARNESS.ro_filter = ""
        HARNESS.technician_names = ["Olan Halcomb", "Carson Linker", "Derrick Opp"]
        HARNESS.extra_technician_names = []
        HARNESS.reset_technician_store()

    def tearDown(self):
        self.view.get_supabase = self._get_supabase
        self.view.SupabaseVinDocumentStore = self._store_cls
        self.view.load_upload_technician_names = self._load_names
        self.harness.store = None
        self.harness.open_folder = False
        self.harness.ro_filter = ""
        self.harness.technician_names = ["Carson Linker", "Derrick Opp", "Olan Halcomb"]
        self.harness.extra_technician_names = []
        self.harness.reset_technician_store()

    def test_technician_dropdown_is_alphabetical_and_required(self):
        app = _run_vin_ui()
        self.assertEqual([tab.label for tab in app.tabs], ["Search", "Upload", "Library"])
        dropdown = app.selectbox(key="vin_upload_technician")
        self.assertEqual(dropdown.label, "Technician")
        self.assertEqual(list(dropdown.options), ["Carson Linker", "Derrick Opp", "Olan Halcomb"])
        self.assertIsNone(dropdown.value)

        app.file_uploader[0].set_value([("scan.pdf", _pdf("SCAN"), "application/pdf")])
        app.text_input(key="vin_upload_vin").set_value(VIN_B)
        app.selectbox(key="vin_upload_document_type").set_value("Scan Report")
        app.date_input(key="vin_upload_ro_date").set_value(date(2026, 4, 2))
        app.text_input(key="vin_upload_ro_number").set_value("580500")
        submit = next(button for button in app.form_submit_button if button.label == "Add files")
        submit.click().run(timeout=90)
        self.assertEqual(self.store.list_for_vin(VIN_B), [])
        self.assertIn("Choose your name from the technician list.", _ui_text(app))

        app.selectbox(key="vin_upload_technician").set_value("Derrick Opp")
        app.file_uploader[0].set_value([("scan.pdf", _pdf("SCAN"), "application/pdf")])
        app.text_input(key="vin_upload_vin").set_value(VIN_B)
        app.selectbox(key="vin_upload_document_type").set_value("Scan Report")
        app.date_input(key="vin_upload_ro_date").set_value(date(2026, 4, 2))
        app.text_input(key="vin_upload_ro_number").set_value("580500")
        next(button for button in app.form_submit_button if button.label == "Add files").click().run(
            timeout=90
        )
        saved = self.store.list_for_vin(VIN_B)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].technician_name, "Derrick Opp")
        self.assertIn(f"Added 1 file(s) to {VIN_B}.", _ui_text(app))

    def test_admin_tab_lists_uploads_for_admin_and_warranty_admin(self):
        expected_tabs = {
            ROLE_ADMIN: ["Search", "Upload", "Library", "Report", "Admin"],
            ROLE_WARRANTY_ADMIN: ["Search", "Upload", "Library", "Admin"],
        }
        for role in (ROLE_ADMIN, ROLE_WARRANTY_ADMIN):
            with self.subTest(role=role):
                self.harness.role = role
                app = _run_vin_ui()
                self.assertEqual(
                    [tab.label for tab in app.tabs],
                    expected_tabs[role],
                )
                self.assertNotIn("Technician", [box.label for box in app.selectbox])
                text = _ui_text(app)
                self.assertIn("Who uploaded each file.", text)
                self.assertIn("Olan Halcomb", text)
                self.assertIn("alpha-scan.pdf", text)
                self.assertEqual(
                    app.selectbox(key="vin_admin_tech_filter").label,
                    "Filter by technician",
                )
                if role == ROLE_WARRANTY_ADMIN:
                    self.assertNotIn("Delete", [button.label for button in app.button])

    def test_admin_tab_stays_hidden_for_shop_roles(self):
        for role in (ROLE_TECHNICIAN, ROLE_ADVISOR, ROLE_PARTS_MANAGER):
            with self.subTest(role=role):
                self.harness.role = role
                app = _run_vin_ui()
                self.assertEqual([tab.label for tab in app.tabs], ["Search", "Upload", "Library"])
                self.assertNotIn("Who uploaded each file.", _ui_text(app))
                self.assertNotIn("Filter by technician", [box.label for box in app.selectbox])
                self.assertNotIn("Add technician", [button.label for button in app.button])
                self.assertNotIn("Technician name", [box.label for box in app.text_input])


class AddVinTechnicianTests(unittest.TestCase):
    def test_blank_duplicate_and_role_rules(self):
        existing = ["Derrick Opp", "Carson Linker"]
        self.assertEqual(
            prepare_vin_document_technician_name("  Alex   Rivera  ", existing),
            "Alex Rivera",
        )
        with self.assertRaises(VinDocumentError) as blank:
            prepare_vin_document_technician_name("   ", existing)
        self.assertEqual(str(blank.exception), "Enter a technician name.")
        with self.assertRaises(VinDocumentError) as duplicate:
            prepare_vin_document_technician_name("  derrick   opp ", existing)
        self.assertEqual(str(duplicate.exception), "Derrick Opp is already on the technician list.")
        with self.assertRaises(VinDocumentError) as too_long:
            prepare_vin_document_technician_name("A" * 121, existing)
        self.assertEqual(str(too_long.exception), "Technician name must be 120 characters or fewer.")
        self.assertTrue(can_add_vin_document_technician(ROLE_ADMIN))
        self.assertTrue(can_add_vin_document_technician(ROLE_WARRANTY_ADMIN))
        for role in (ROLE_TECHNICIAN, ROLE_ADVISOR, ROLE_PARTS_MANAGER, "", "Admin"):
            with self.subTest(role=role):
                self.assertFalse(can_add_vin_document_technician(role))

        store = MemoryVinDocumentTechnicianStore(existing)
        added = store.add("Alex Rivera", role=ROLE_ADMIN, existing_names=existing)
        self.assertEqual(added, "Alex Rivera")
        self.assertEqual(store.list_pod_technician_names(), ["Alex Rivera", "Carson Linker", "Derrick Opp"])
        with self.assertRaises(VinDocumentError) as again:
            store.add("alex  rivera", role=ROLE_WARRANTY_ADMIN, existing_names=existing)
        self.assertEqual(str(again.exception), "Alex Rivera is already on the technician list.")
        for role in (ROLE_TECHNICIAN, ROLE_ADVISOR, ROLE_PARTS_MANAGER):
            with self.subTest(role=role):
                with self.assertRaises(VinDocumentError) as refused:
                    store.add("Jamie Cole", role=role, existing_names=existing)
                self.assertEqual(
                    str(refused.exception),
                    "Only an admin or the warranty admin can add a technician.",
                )
        self.assertEqual(
            store.list_pod_technician_names(),
            ["Alex Rivera", "Carson Linker", "Derrick Opp"],
        )

    def test_dropdown_uses_pods_technicians_and_keeps_leftover_vin_names(self):
        roster_path = ROOT / "data" / "tech_roster.json"
        before = roster_path.read_text()
        extras = MemoryVinDocumentTechnicianStore(
            ["Olan Halcomb", "Carson Linker", "Derrick Opp"],
            extra_names=["Zoe Hart", "amy brooks"],
            advisor_names=["Joey Maldonado"],
        )
        with patch(
            "lib.vin_document_technician_store.load_diagnostic_pod_technician_names",
            return_value=extras.list_pod_technician_names(),
        ), patch(
            "lib.vin_document_technician_store.load_extra_vin_technician_names",
            return_value=extras.list_extra_names(),
        ), patch(
            "lib.diagnostic_pod_store.load_payroll_technician_names",
            return_value=["Kenneth Peterson", "Derrick Opp"],
        ) as payroll:
            names = load_upload_technician_names()
        payroll.assert_not_called()
        self.assertEqual(
            names,
            ["amy brooks", "Carson Linker", "Derrick Opp", "Olan Halcomb", "Zoe Hart"],
        )
        self.assertNotIn("Joey Maldonado", names)
        self.assertNotIn("Kenneth Peterson", names)
        extras.add("Bea Nguyen", role=ROLE_WARRANTY_ADMIN, existing_names=names)
        self.assertEqual(
            extras.list_names(),
            [
                "amy brooks",
                "Bea Nguyen",
                "Carson Linker",
                "Derrick Opp",
                "Olan Halcomb",
                "Zoe Hart",
            ],
        )
        self.assertEqual(roster_path.read_text(), before)

    def test_pod_rows_leave_advisors_out_and_sort_a_to_z(self):
        names = technician_names_from_pod_rows(
            [
                {"name": "Olan Halcomb", "role": "technician"},
                {"name": "Joey Maldonado", "role": "advisor"},
                {"name": "Derrick Opp", "role": "technician"},
                {"name": "Carson Linker", "role": ""},
            ]
        )
        self.assertEqual(names, ["Carson Linker", "Derrick Opp", "Olan Halcomb"])

    def test_missing_pods_table_fails_safely_and_refuses_the_add(self):
        missing = MemoryVinDocumentTechnicianStore(ready=False)
        with self.assertRaises(VinDocumentError) as unread:
            missing.list_names()
        self.assertEqual(str(unread.exception), MISSING_PODS_MESSAGE)
        self.assertFalse(missing.table_ready())
        with self.assertRaises(VinDocumentError) as caught:
            missing.add("Alex Rivera", role=ROLE_ADMIN, existing_names=["Derrick Opp"])
        self.assertEqual(str(caught.exception), MISSING_TABLE_MESSAGE)
        self.assertEqual(load_extra_vin_technician_names(missing), [])

        client = _MissingPodTechsTableClient()
        remote = SupabaseVinDocumentTechnicianStore(client)
        with self.assertRaises(VinDocumentError) as remote_missing:
            remote.list_names()
        self.assertEqual(str(remote_missing.exception), MISSING_PODS_MESSAGE)
        self.assertFalse(remote.table_ready())
        with self.assertRaises(VinDocumentError) as remote_add:
            remote.add("Alex Rivera", role=ROLE_ADMIN, existing_names=["Derrick Opp"])
        self.assertEqual(str(remote_add.exception), MISSING_PODS_MESSAGE)
        self.assertEqual(client.inserted, [])
        with self.assertRaises(VinDocumentError) as loaded:
            load_diagnostic_pod_technician_names(client)
        self.assertEqual(str(loaded.exception), MISSING_PODS_MESSAGE)

        ready = _PodTechnicianTableClient(
            [
                {"name": "Derrick Opp", "role": "technician"},
                {"name": "Joey Maldonado", "role": "advisor"},
                {"name": "Carson Linker", "role": "technician"},
            ],
            extra_rows=[{"name": "Zoe Hart"}],
        )
        store = SupabaseVinDocumentTechnicianStore(ready)
        self.assertEqual(store.list_names(), ["Carson Linker", "Derrick Opp", "Zoe Hart"])
        self.assertEqual(
            load_diagnostic_pod_technician_names(ready),
            ["Carson Linker", "Derrick Opp"],
        )
        saved = store.add("Alex Rivera", role=ROLE_ADMIN, existing_names=["Zoe Hart"])
        self.assertEqual(saved, "Alex Rivera")
        self.assertEqual(ready.inserted, [{"name": "Alex Rivera", "role": "technician"}])
        self.assertEqual(ready.extra_inserted, [])
        with self.assertRaises(VinDocumentError) as duplicate:
            store.add("  derrick   opp ", role=ROLE_ADMIN)
        self.assertEqual(str(duplicate.exception), "Derrick Opp is already on the technician list.")
        with self.assertRaises(VinDocumentError) as advisor:
            store.add("Joey Maldonado", role=ROLE_ADMIN)
        self.assertEqual(
            str(advisor.exception),
            "Joey Maldonado is already on the Diagnostic Pods list.",
        )
        with self.assertRaises(VinDocumentError) as denied:
            store.add("Jamie Cole", role=ROLE_TECHNICIAN, existing_names=["Zoe Hart"])
        self.assertEqual(
            str(denied.exception),
            "Only an admin or the warranty admin can add a technician.",
        )
        self.assertEqual(ready.inserted, [{"name": "Alex Rivera", "role": "technician"}])


class AddVinTechnicianUiTests(unittest.TestCase):
    def setUp(self):
        import views.vin_documents as view

        from tests.vin_ui_state import HARNESS

        self.view = view
        self._get_supabase = view.get_supabase
        self._store_cls = view.SupabaseVinDocumentStore
        self._tech_store = view.get_vin_technician_store
        self._load_names = view.load_upload_technician_names
        self.harness = HARNESS
        self.store = _UiStore()
        self.store.upload(
            vin=VIN_A,
            filename="alpha-scan.pdf",
            data=_pdf("ALPHA"),
            repair_order_date=date(2026, 3, 2),
            repair_order_number="580317",
            document_type="Scan Report",
            technician_name="Olan Halcomb",
        )
        HARNESS.store = self.store
        HARNESS.role = ROLE_ADMIN
        HARNESS.vin = VIN_A
        HARNESS.open_folder = False
        HARNESS.ro_filter = ""
        HARNESS.technician_names = ["Olan Halcomb", "Carson Linker", "Derrick Opp"]
        HARNESS.extra_technician_names = []
        HARNESS.reset_technician_store()

    def tearDown(self):
        self.view.get_supabase = self._get_supabase
        self.view.SupabaseVinDocumentStore = self._store_cls
        self.view.get_vin_technician_store = self._tech_store
        self.view.load_upload_technician_names = self._load_names
        self.harness.store = None
        self.harness.open_folder = False
        self.harness.ro_filter = ""
        self.harness.technician_names = ["Carson Linker", "Derrick Opp", "Olan Halcomb"]
        self.harness.extra_technician_names = []
        self.harness.reset_technician_store()
        self.harness.role = "admin"

    def test_admin_and_warranty_admin_can_add_a_technician(self):
        expected_tabs = {
            ROLE_ADMIN: ["Search", "Upload", "Library", "Report", "Admin"],
            ROLE_WARRANTY_ADMIN: ["Search", "Upload", "Library", "Admin"],
        }
        for role in (ROLE_ADMIN, ROLE_WARRANTY_ADMIN):
            with self.subTest(role=role):
                self.harness.role = role
                self.harness.reset_technician_store()
                app = _run_vin_ui()
                self.assertEqual(
                    [tab.label for tab in app.tabs],
                    expected_tabs[role],
                )
                self.assertIn("Add technician", [button.label for button in app.button])
                self.assertEqual(app.text_input(key="vin_admin_new_tech_name").label, "Technician name")
                self.assertIn("This does not add the technician to payroll.", _ui_text(app))
                self.assertIn("Diagnostic Pods roster", _ui_text(app))

    def test_successful_add_clears_the_form_and_sorts_the_dropdown(self):
        app = _run_vin_ui()
        app.text_input(key="vin_admin_new_tech_name").set_value("  Bea   Nguyen  ")
        app.button(key="vin_admin_add_tech_btn").click().run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        self.assertIn("Added Bea Nguyen.", _ui_text(app))
        self.assertEqual(app.text_input(key="vin_admin_new_tech_name").value, "")
        self.assertIn("Add technician", [button.label for button in app.button])
        self.assertIn("Bea Nguyen", self.harness.extra_technician_store.list_pod_technician_names())
        self.assertEqual(
            self.harness.extra_technician_store.list_pod_technician_names(),
            ["Bea Nguyen", "Carson Linker", "Derrick Opp", "Olan Halcomb"],
        )

        self.harness.role = ROLE_TECHNICIAN
        tech_app = _run_vin_ui()
        dropdown = tech_app.selectbox(key="vin_upload_technician")
        self.assertEqual(
            list(dropdown.options),
            ["Bea Nguyen", "Carson Linker", "Derrick Opp", "Olan Halcomb"],
        )
        self.assertNotIn("Add technician", [button.label for button in tech_app.button])

    def test_leftover_vin_names_stay_on_the_dropdown_and_advisors_do_not(self):
        self.harness.extra_technician_names = ["Zoe Hart"]
        self.harness.reset_technician_store()
        self.harness.role = ROLE_TECHNICIAN
        app = _run_vin_ui()
        self.assertEqual(
            list(app.selectbox(key="vin_upload_technician").options),
            ["Carson Linker", "Derrick Opp", "Olan Halcomb", "Zoe Hart"],
        )
        self.assertNotIn("Joey Maldonado", list(app.selectbox(key="vin_upload_technician").options))

        self.harness.role = ROLE_ADMIN
        admin_app = _run_vin_ui()
        admin_app.text_input(key="vin_admin_new_tech_name").set_value("zoe  hart")
        admin_app.button(key="vin_admin_add_tech_btn").click().run(timeout=90)
        self.assertIn("Zoe Hart is already on the technician list.", _ui_text(admin_app))

    def test_failed_add_keeps_the_typed_name(self):
        app = _run_vin_ui()
        app.text_input(key="vin_admin_new_tech_name").set_value("   ")
        app.button(key="vin_admin_add_tech_btn").click().run(timeout=90)
        self.assertIn("Enter a technician name.", _ui_text(app))
        self.assertEqual(app.text_input(key="vin_admin_new_tech_name").value, "   ")
        self.assertEqual(
            self.harness.extra_technician_store.list_pod_technician_names(),
            ["Carson Linker", "Derrick Opp", "Olan Halcomb"],
        )

        app.text_input(key="vin_admin_new_tech_name").set_value("  derrick   opp ")
        app.button(key="vin_admin_add_tech_btn").click().run(timeout=90)
        self.assertIn("Derrick Opp is already on the technician list.", _ui_text(app))
        self.assertEqual(app.text_input(key="vin_admin_new_tech_name").value, "  derrick   opp ")
        self.assertEqual(
            self.harness.extra_technician_store.list_pod_technician_names(),
            ["Carson Linker", "Derrick Opp", "Olan Halcomb"],
        )

    def test_missing_pods_table_shows_a_clear_message_and_keeps_the_typed_name(self):
        self.harness.reset_technician_store(ready=False)
        app = _run_vin_ui()
        self.assertIn(MISSING_PODS_MESSAGE, _ui_text(app))
        app.text_input(key="vin_admin_new_tech_name").set_value("Alex Rivera")
        app.button(key="vin_admin_add_tech_btn").click().run(timeout=90)
        self.assertIn(MISSING_PODS_MESSAGE, _ui_text(app))
        self.assertEqual(app.text_input(key="vin_admin_new_tech_name").value, "Alex Rivera")
        with self.assertRaises(VinDocumentError):
            self.harness.extra_technician_store.list_pod_technician_names()

        self.harness.role = ROLE_TECHNICIAN
        tech_app = _run_vin_ui()
        self.assertEqual(len(tech_app.exception), 0)
        self.assertIn(MISSING_PODS_MESSAGE, _ui_text(tech_app))
        self.assertNotIn("vin_upload_technician", [box.key for box in tech_app.selectbox])


class PictureAndLibraryTests(unittest.TestCase):
    def test_png_and_several_pictures_share_one_repair_order(self):
        self.assertEqual(
            UPLOAD_EXTENSIONS,
            ("pdf", "xlsx", "xlsm", "jpg", "jpeg", "png", "heic", "heif"),
        )
        store = MemoryVinDocumentStore()
        saved = []
        for name, data in (
            ("left.jpg", _jpeg()),
            ("dent.png", _png()),
            ("wheel.heic", _heic()),
        ):
            saved.append(
                store.upload(
                    vin=VIN_A,
                    filename=name,
                    data=data,
                    repair_order_date=date(2026, 4, 2),
                    repair_order_number="580317",
                    document_type="Pictures",
                )
            )
        self.assertEqual(saved[1].content_type, "image/png")
        folder = store.list_for_vin(VIN_A)
        self.assertEqual(len(folder), 3)
        self.assertTrue(
            all(
                item.vin == VIN_A
                and item.repair_order_number == "580317"
                and item.document_type == "Pictures"
                for item in folder
            )
        )
        with self.assertRaises(VinDocumentError) as caught:
            prepare_new_document(
                vin=VIN_A,
                filename="dent.png",
                data=b"not-a-png",
                repair_order_date=date(2026, 4, 2),
                repair_order_number="580317",
                document_type="Pictures",
            )
        self.assertIn("is not a PNG", str(caught.exception))
        exported = export_selected_to_pdf(
            [ExportItem("dent.png", "image/png", _png(), "Pictures")]
        )
        self.assertIn("dent.png", _text(exported))
        self.assertIn("Pictures", _text(exported))
        self.assertGreaterEqual(_pages(exported), 2)

    def test_library_is_newest_first_and_grouped_by_type(self):
        store = MemoryVinDocumentStore()
        older = store.upload(
            vin=VIN_A,
            filename="old.jpg",
            data=_jpeg(),
            repair_order_date=date(2026, 1, 2),
            repair_order_number="1",
            document_type="Pictures",
            uploaded_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        )
        newer = store.upload(
            vin=VIN_A,
            filename="new.pdf",
            data=_pdf("NEW"),
            repair_order_date=date(2026, 6, 2),
            repair_order_number="2",
            document_type="Scan Report",
            uploaded_at=datetime(2026, 6, 2, tzinfo=timezone.utc),
        )
        mid = store.upload(
            vin=VIN_A,
            filename="mid.png",
            data=_png(),
            repair_order_date=date(2026, 3, 2),
            repair_order_number="3",
            document_type="Pictures",
            uploaded_at=datetime(2026, 3, 2, tzinfo=timezone.utc),
        )
        other = store.upload(
            vin=VIN_B,
            filename="note.pdf",
            data=_pdf("NOTE"),
            repair_order_date=date(2026, 5, 2),
            repair_order_number="4",
            document_type="Misc Documents",
            uploaded_at=datetime(2026, 5, 2, tzinfo=timezone.utc),
        )
        listing = store.list_all()
        self.assertEqual([item.id for item in listing], [newer.id, other.id, mid.id, older.id])
        groups = group_documents_for_library(listing)
        self.assertEqual(
            [name for name, _items in groups],
            ["Scan Report", "Misc Documents", "Pictures"],
        )
        pictures = dict(groups)["Pictures"]
        self.assertEqual([item.id for item in pictures], [mid.id, older.id])
        only = group_documents_for_library(listing, "Pictures")
        self.assertEqual([name for name, _items in only], ["Pictures"])
        self.assertEqual([item.vin for item in dict(groups)["Misc Documents"]], [VIN_B])

        rows = [document_to_row(older), document_to_row(newer)]
        client = _IndexClient(rows)
        remote = SupabaseVinDocumentStore(client).list_all()
        self.assertEqual(client.table_name, "vin_documents")
        self.assertIn("uploaded_at", client.columns)
        self.assertEqual([item.id for item in remote], [newer.id, older.id])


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


class _IndexClient:
    def __init__(self, rows):
        self.rows = list(rows)
        self.columns = None
        self.table_name = None
        self.start = 0
        self.end = len(self.rows)

    def table(self, name):
        self.table_name = name
        return self

    def select(self, columns):
        self.columns = columns
        return self

    def range(self, start, end):
        self.start = start
        self.end = end
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows[self.start : self.end + 1])


class _MissingTechnicianColumnClient(_UploadClient):
    def insert(self, row):
        if "technician_name" in row:
            raise RuntimeError(
                "Could not find the 'technician_name' column of 'vin_documents' in the schema cache"
            )
        return super().insert(row)

    def table(self, name):
        self.sink["table"] = name
        return self

    def select(self, columns):
        self.sink["columns"] = columns
        if "technician_name" in columns:
            raise RuntimeError(
                "Could not find the 'technician_name' column of 'vin_documents' in the schema cache"
            )
        return self

    def range(self, start, end):
        return self

    def execute(self):
        if self.fail_insert:
            raise RuntimeError("insert failed")
        if self.sink.get("columns"):
            row = dict(self.sink.get("row") or {})
            row.setdefault("id", "missing-col")
            row.setdefault("vin", VIN_A)
            row.setdefault("repair_order_date", "2026-04-02")
            row.setdefault("repair_order_number", "RO-9")
            row.setdefault("document_type", "Scan Report")
            row.setdefault("original_filename", "scan.pdf")
            row.setdefault("content_type", "application/pdf")
            row.setdefault("storage_path", f"{VIN_A}/missing-col/scan.pdf")
            row.setdefault("byte_size", 4)
            row.setdefault("uploaded_at", "2026-04-02T00:00:00+00:00")
            return SimpleNamespace(data=[row] if row.get("original_filename") else [])
        if "row" in self.sink:
            return SimpleNamespace(data=[self.sink.get("row")])
        return SimpleNamespace(data=[])


class _DeleteClient:
    def __init__(self, fail_remove=False):
        self.fail_remove = fail_remove
        self.removed = []
        self.deleted_ids = []
        self.events = []
        self.bucket = None
        self.table_name = None
        self.eq_column = None
        self.eq_value = None
        self.storage = self

    def from_(self, name):
        self.bucket = name
        return self

    def remove(self, paths):
        if self.fail_remove:
            raise RuntimeError("storage down")
        self.removed.extend(paths)
        self.events.append("remove")

    def table(self, name):
        self.table_name = name
        return self

    def delete(self):
        return self

    def eq(self, column, value):
        self.eq_column = column
        self.eq_value = value
        return self

    def execute(self):
        self.deleted_ids.append(self.eq_value)
        self.events.append("delete")
        return SimpleNamespace(data=[])


class _PodTechnicianTableClient:
    def __init__(self, rows, extra_rows=None):
        self.rows = [dict(row) for row in rows]
        self.extra_rows = [dict(row) for row in extra_rows or []]
        self.inserted = []
        self.extra_inserted = []
        self.table_name = None
        self._pending_insert = None

    def table(self, name):
        self.table_name = name
        self._pending_insert = None
        return self

    def select(self, _columns):
        self._pending_insert = None
        return self

    def insert(self, row):
        self._pending_insert = dict(row)
        return self

    def execute(self):
        if self._pending_insert is not None:
            row = dict(self._pending_insert)
            self._pending_insert = None
            if self.table_name == "vin_document_technicians":
                self.extra_inserted.append(row)
                self.extra_rows.append(row)
            else:
                self.inserted.append(row)
                self.rows.append(row)
            return SimpleNamespace(data=[row])
        if self.table_name == "vin_document_technicians":
            return SimpleNamespace(data=list(self.extra_rows))
        return SimpleNamespace(data=list(self.rows))


def _upload_report_file(store, *, filename, technician_name, uploaded_at, vin=VIN_A):
    return store.upload(
        vin=vin,
        filename=filename,
        data=_pdf(filename),
        repair_order_date=date(2026, 3, 2),
        repair_order_number="580317",
        document_type="Scan Report",
        technician_name=technician_name,
        uploaded_at=uploaded_at,
    )


class TechnicianUploadReportTests(unittest.TestCase):
    def test_month_to_date_defaults_to_the_eastern_month(self):
        self.assertEqual(
            month_to_date_range(date(2026, 12, 28)),
            (date(2026, 12, 1), date(2026, 12, 28)),
        )
        self.assertIsNone(validate_report_date_range(date(2026, 12, 1), date(2026, 12, 1)))
        self.assertEqual(
            validate_report_date_range(date(2026, 12, 8), date(2026, 12, 1)),
            INVALID_RANGE_MESSAGE,
        )
        self.assertEqual(validate_report_date_range(None, date(2026, 12, 1)), "Choose a start date and an end date.")

    def test_eastern_midnight_boundaries_use_new_york_dates(self):
        # 11:59 PM EST on March 1 is still March 1 in New York, even though UTC is March 2.
        late_est = datetime(2026, 3, 2, 4, 59, tzinfo=timezone.utc)
        midnight_est = datetime(2026, 3, 2, 5, 0, tzinfo=timezone.utc)
        self.assertEqual(uploaded_eastern_date(late_est), date(2026, 3, 1))
        self.assertEqual(uploaded_eastern_date(midnight_est), date(2026, 3, 2))
        # 11:59 PM EDT on July 1 is still July 1 in New York.
        late_edt = datetime(2026, 7, 2, 3, 59, tzinfo=timezone.utc)
        midnight_edt = datetime(2026, 7, 2, 4, 0, tzinfo=timezone.utc)
        self.assertEqual(uploaded_eastern_date(late_edt), date(2026, 7, 1))
        self.assertEqual(uploaded_eastern_date(midnight_edt), date(2026, 7, 2))

        store = MemoryVinDocumentStore()
        _upload_report_file(
            store,
            filename="late-est.pdf",
            technician_name="Derrick Opp",
            uploaded_at=late_est,
        )
        _upload_report_file(
            store,
            filename="midnight-est.pdf",
            technician_name="Derrick Opp",
            uploaded_at=midnight_est,
        )
        march_first = build_technician_upload_report(
            store.list_all(),
            ["Derrick Opp"],
            date(2026, 3, 1),
            date(2026, 3, 1),
        )
        march_second = build_technician_upload_report(
            store.list_all(),
            ["Derrick Opp"],
            date(2026, 3, 2),
            date(2026, 3, 2),
        )
        self.assertEqual(march_first.rows[0].uploads, 1)
        self.assertEqual(march_first.total, 1)
        self.assertEqual(march_second.rows[0].uploads, 1)
        self.assertEqual(march_second.total, 1)

    def test_counts_sort_a_to_z_and_keep_zero_upload_roster_names(self):
        store = MemoryVinDocumentStore()
        _upload_report_file(
            store,
            filename="olan-1.pdf",
            technician_name="Olan Halcomb",
            uploaded_at=datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc),
        )
        _upload_report_file(
            store,
            filename="olan-2.pdf",
            technician_name="olan  halcomb",
            uploaded_at=datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc),
        )
        _upload_report_file(
            store,
            filename="guest.pdf",
            technician_name="Zoe Hart",
            uploaded_at=datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc),
        )
        _upload_report_file(
            store,
            filename="blank.pdf",
            technician_name=None,
            uploaded_at=datetime(2026, 12, 12, 16, 0, tzinfo=timezone.utc),
        )
        _upload_report_file(
            store,
            filename="outside.pdf",
            technician_name="Carson Linker",
            uploaded_at=datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc),
        )
        report = build_technician_upload_report(
            store.list_all(),
            ["Olan Halcomb", "Carson Linker", "Derrick Opp"],
            date(2026, 12, 1),
            date(2026, 12, 28),
        )
        self.assertEqual(
            [(row.name, row.uploads) for row in report.rows],
            [
                ("Carson Linker", 0),
                ("Derrick Opp", 0),
                ("Olan Halcomb", 2),
                ("Zoe Hart", 1),
            ],
        )
        self.assertEqual(report.unrecorded, 1)
        self.assertEqual(report.total, 4)
        self.assertTrue(report.has_unrecorded)

    def test_invalid_range_is_refused_before_a_report_is_built(self):
        with self.assertRaises(ValueError) as caught:
            build_technician_upload_report([], ["Derrick Opp"], date(2026, 12, 8), date(2026, 12, 1))
        self.assertEqual(str(caught.exception), INVALID_RANGE_MESSAGE)

    def test_pdf_lists_the_range_names_counts_and_total(self):
        store = MemoryVinDocumentStore()
        _upload_report_file(
            store,
            filename="derrick.pdf",
            technician_name="Derrick Opp",
            uploaded_at=datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc),
        )
        _upload_report_file(
            store,
            filename="unknown.pdf",
            technician_name="",
            uploaded_at=datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc),
        )
        report = build_technician_upload_report(
            store.list_all(),
            ["Olan Halcomb", "Derrick Opp", "Carson Linker"],
            date(2026, 12, 1),
            date(2026, 12, 28),
        )
        when = datetime(2026, 12, 28, 9, 5, tzinfo=ZoneInfo("America/New_York"))
        pdf = generate_vin_technician_upload_report_pdf(report, generated_at=when)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), 200)
        self.assertEqual(
            vin_technician_upload_report_pdf_filename(report.start, report.end),
            "vin-documents-technician-upload-report-2026-12-01-to-2026-12-28.pdf",
        )
        text = _pdf_text(pdf)
        self.assertIn(REPORT_TITLE, text)
        self.assertIn("12/01/2026", text)
        self.assertIn("12/28/2026", text)
        self.assertIn("December 28, 2026, 9:05 AM ET", text)
        self.assertLess(text.index("Carson Linker"), text.index("Derrick Opp"))
        self.assertLess(text.index("Derrick Opp"), text.index("Olan Halcomb"))
        self.assertIn(NOT_RECORDED_LABEL, text)
        self.assertIn("Total uploads: 2", text)
        self.assertIn("Carson Linker", text)
        self.assertIn("Olan Halcomb", text)


class TechnicianUploadReportUiTests(unittest.TestCase):
    def setUp(self):
        import views.vin_documents as view

        from tests.vin_ui_state import HARNESS

        self.view = view
        self._get_supabase = view.get_supabase
        self._store_cls = view.SupabaseVinDocumentStore
        self._tech_store = view.get_vin_technician_store
        self._load_names = view.load_upload_technician_names
        self.harness = HARNESS
        self.store = _UiStore()
        _upload_report_file(
            self.store,
            filename="olan.pdf",
            technician_name="Olan Halcomb",
            uploaded_at=datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc),
        )
        _upload_report_file(
            self.store,
            filename="guest.pdf",
            technician_name="Zoe Hart",
            uploaded_at=datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc),
        )
        _upload_report_file(
            self.store,
            filename="blank.pdf",
            technician_name=None,
            uploaded_at=datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc),
        )
        _upload_report_file(
            self.store,
            filename="late-nov.pdf",
            technician_name="Carson Linker",
            uploaded_at=datetime(2026, 12, 1, 4, 30, tzinfo=timezone.utc),
        )
        HARNESS.store = self.store
        HARNESS.role = ROLE_ADMIN
        HARNESS.vin = VIN_A
        HARNESS.open_folder = False
        HARNESS.ro_filter = ""
        HARNESS.technician_names = ["Olan Halcomb", "Carson Linker", "Derrick Opp"]
        HARNESS.extra_technician_names = []
        HARNESS.reset_technician_store()

    def tearDown(self):
        self.view.get_supabase = self._get_supabase
        self.view.SupabaseVinDocumentStore = self._store_cls
        self.view.get_vin_technician_store = self._tech_store
        self.view.load_upload_technician_names = self._load_names
        self.harness.store = None
        self.harness.open_folder = False
        self.harness.ro_filter = ""
        self.harness.technician_names = ["Carson Linker", "Derrick Opp", "Olan Halcomb"]
        self.harness.extra_technician_names = []
        self.harness.reset_technician_store()
        self.harness.role = "admin"

    def _set_range(self, app, start, end):
        app.date_input(key="vin_report_start").set_value(start)
        app.date_input(key="vin_report_end").set_value(end)
        app.run(timeout=90)
        self.assertEqual(len(app.exception), 0)
        return app

    def test_report_tab_is_visible_only_for_the_main_admin(self):
        app = _run_vin_ui()
        self.assertEqual(
            [tab.label for tab in app.tabs],
            ["Search", "Upload", "Library", "Report", "Admin"],
        )
        text = _ui_text(app)
        self.assertIn("Technician upload report", text)
        self.assertIn("Export to PDF", [button.label for button in app.download_button])
        start_default, end_default = month_to_date_range()
        self.assertEqual(app.date_input(key="vin_report_start").value, start_default)
        self.assertEqual(app.date_input(key="vin_report_end").value, end_default)

        for role in (ROLE_WARRANTY_ADMIN, ROLE_TECHNICIAN, ROLE_ADVISOR, ROLE_PARTS_MANAGER):
            with self.subTest(role=role):
                self.harness.role = role
                other = _run_vin_ui()
                labels = [tab.label for tab in other.tabs]
                self.assertNotIn("Report", labels)
                self.assertNotIn("Technician upload report", _ui_text(other))
                self.assertNotIn("vin_report_export_pdf", [button.key for button in other.download_button])
                if role == ROLE_WARRANTY_ADMIN:
                    self.assertEqual(labels, ["Search", "Upload", "Library", "Admin"])
                else:
                    self.assertEqual(labels, ["Search", "Upload", "Library"])

    def test_report_filters_by_eastern_dates_and_lists_counts(self):
        app = _run_vin_ui()
        app = self._set_range(app, date(2026, 12, 1), date(2026, 12, 28))
        report_rows = app.dataframe[0].value
        self.assertEqual(
            list(report_rows["Technician"]),
            ["Carson Linker", "Derrick Opp", "Olan Halcomb", "Zoe Hart", NOT_RECORDED_LABEL],
        )
        self.assertEqual(list(report_rows["Uploads"]), [0, 0, 1, 1, 1])
        self.assertIn("Total uploads: 3", _ui_text(app))

        # 04:30 UTC on Dec 1 is still Nov 30 in Eastern time, so a December range leaves it out.
        november = self._set_range(_run_vin_ui(), date(2026, 11, 30), date(2026, 11, 30))
        november_rows = november.dataframe[0].value
        self.assertEqual(
            list(november_rows["Technician"]),
            ["Carson Linker", "Derrick Opp", "Olan Halcomb"],
        )
        self.assertEqual(list(november_rows["Uploads"]), [1, 0, 0])
        self.assertIn("Total uploads: 1", _ui_text(november))
        self.assertNotIn(NOT_RECORDED_LABEL, list(november_rows["Technician"]))

        download = app.download_button(key="vin_report_export_pdf")
        self.assertEqual(download.label, "Export to PDF")

    def test_invalid_range_shows_a_message_and_skips_the_pdf(self):
        app = _run_vin_ui()
        app = self._set_range(app, date(2026, 12, 20), date(2026, 12, 1))
        self.assertIn(INVALID_RANGE_MESSAGE, _ui_text(app))
        self.assertNotIn("Total uploads:", _ui_text(app))
        self.assertNotIn(
            "vin_report_export_pdf",
            [button.key for button in app.download_button],
        )

    def test_missing_roster_and_technician_column_are_handled(self):
        self.harness.reset_technician_store(ready=False)
        missing_roster = _run_vin_ui()
        missing_roster = self._set_range(missing_roster, date(2026, 12, 1), date(2026, 12, 28))
        self.assertIn(MISSING_PODS_MESSAGE, _ui_text(missing_roster))
        roster_rows = missing_roster.dataframe[0].value
        self.assertEqual(list(roster_rows["Technician"]), ["Olan Halcomb", "Zoe Hart", NOT_RECORDED_LABEL])
        self.assertIn("Total uploads: 3", _ui_text(missing_roster))

        self.harness.reset_technician_store()
        self.store._technician_column_ready = False
        missing_column = _run_vin_ui()
        missing_column = self._set_range(missing_column, date(2026, 12, 1), date(2026, 12, 28))
        self.assertIn("vin_documents_technician_name.sql", _ui_text(missing_column))
        self.assertIn("counted as Not recorded", _ui_text(missing_column))


class _MissingPodTechsTableClient:
    def __init__(self):
        self.inserted = []

    def table(self, _name):
        return self

    def select(self, _columns):
        return self

    def insert(self, row):
        self.pending = dict(row)
        return self

    def execute(self):
        raise RuntimeError(
            "Could not find the table 'public.diagnostic_pod_techs' in the schema cache"
        )


if __name__ == "__main__":
    unittest.main()
