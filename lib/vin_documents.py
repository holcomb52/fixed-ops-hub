"""VIN folders for scan reports and other repair-order files.

A folder is the normalized VIN. One VIN can hold files from more than one
repair order. Each file stores its own repair order date, and that date — not
the upload time — is the 24-month retention clock.

Search still accepts a partial VIN: letters and numbers, spaces removed,
uppercased, 1 to 32 characters. Saving a file requires the full VIN (exactly
17 letters and digits, with I, O, and Q excluded), a repair order number, a
repair order date, and one of the eight document types. One type applies to
every file in that upload. Each file may be up to 200 MB.
"""

from __future__ import annotations

import calendar
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Iterable, Sequence

from openpyxl import load_workbook

from lib.app_auth import ROLE_ADMIN, ROLE_WARRANTY_ADMIN

RETENTION_MONTHS = 24
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
INLINE_DOWNLOAD_BYTES = 25 * 1024 * 1024
PREVIEW_SKIP_BYTES = 15 * 1024 * 1024
EXCEL_FULL_CHECK_BYTES = 8 * 1024 * 1024
BUCKET_NAME = "vin-documents"
TABLE_NAME = "vin_documents"
SQL_FILE = Path(__file__).resolve().parent.parent / "supabase" / "vin_documents.sql"
TYPE_SQL_FILE = (
    Path(__file__).resolve().parent.parent / "supabase" / "vin_documents_document_type.sql"
)
TECHNICIAN_SQL_FILE = (
    Path(__file__).resolve().parent.parent / "supabase" / "vin_documents_technician_name.sql"
)
TECHNICIAN_LIST_SQL_FILE = (
    Path(__file__).resolve().parent.parent / "supabase" / "vin_document_technicians.sql"
)
TECHNICIAN_NAME_MAX = 120
VIN_ADMIN_TAB_ROLES = frozenset({ROLE_ADMIN, ROLE_WARRANTY_ADMIN})
DOCUMENT_TYPES: tuple[str, ...] = (
    "Scan Report",
    "Before Repair Scan Report",
    "After Repair Scan Report",
    "Vehicle Configuration Report",
    "Before Repair Vehicle Configuration Report",
    "After Repair Vehicle Configuration Report",
    "Pictures",
    "Misc Documents",
)
ALL_DOCUMENT_TYPES = "All types"
_DOCUMENT_TYPE_RANK = {name: index for index, name in enumerate(DOCUMENT_TYPES)}

_VIN_RE = re.compile(r"^[A-Z0-9]{1,32}$")
_UPLOAD_VIN_CHARS_RE = re.compile(r"^[A-Z0-9]{17}$")
_UPLOAD_VIN_FORBIDDEN_RE = re.compile(r"[IOQ]")
FULL_VIN_LENGTH = 17
_HEIF_BRANDS = {
    b"heic",
    b"heix",
    b"hevc",
    b"hevx",
    b"heim",
    b"heis",
    b"heif",
    b"mif1",
    b"msf1",
}


class VinDocumentError(ValueError):
    """A file or VIN the vault will not accept."""


@dataclass(frozen=True)
class VinDocument:
    id: str
    vin: str
    repair_order_date: date
    repair_order_number: str | None
    document_type: str
    original_filename: str
    content_type: str
    storage_path: str
    byte_size: int
    uploaded_at: datetime
    technician_name: str | None = None


@dataclass(frozen=True)
class VinSearchResult:
    normalized_query: str
    matches: list[str]
    open_vin: str | None
    start_empty_folder: bool


@dataclass(frozen=True)
class FolderHit:
    """One VIN on the search pick list, with the repair order numbers to show."""

    vin: str
    repair_order_numbers: tuple[str, ...]
    matched_by_repair_order: bool


@dataclass(frozen=True)
class FolderSearchResult:
    """VIN search and repair order search, already combined."""

    repair_order_query: str
    normalized_vin_query: str
    vin_query_valid: bool
    hits: tuple[FolderHit, ...]
    open_vin: str | None
    repair_order_filter: str | None
    start_empty_folder: bool


def vin_documents_sql() -> str:
    if SQL_FILE.exists():
        return SQL_FILE.read_text().strip()
    return ""


def vin_document_type_sql() -> str:
    if TYPE_SQL_FILE.exists():
        return TYPE_SQL_FILE.read_text().strip()
    return ""


def vin_document_technician_sql() -> str:
    if TECHNICIAN_SQL_FILE.exists():
        return TECHNICIAN_SQL_FILE.read_text().strip()
    return ""


def vin_document_technicians_sql() -> str:
    if TECHNICIAN_LIST_SQL_FILE.exists():
        return TECHNICIAN_LIST_SQL_FILE.read_text().strip()
    return ""


def can_view_vin_admin_tab(role: str) -> bool:
    """Admin tab is for the main admin and the warranty admin only."""
    return role in VIN_ADMIN_TAB_ROLES


def can_view_vin_report_tab(role: str) -> bool:
    """Report tab is only for the main admin login."""
    return role == ROLE_ADMIN


def can_add_vin_document_technician(role: str) -> bool:
    """Only the main admin and the warranty admin can add a VIN Documents technician."""
    return can_view_vin_admin_tab(role)


def assert_can_add_vin_document_technician(role: str) -> None:
    if not can_add_vin_document_technician(role):
        raise VinDocumentError("Only an admin or the warranty admin can add a technician.")


def alphabetical_technician_names(names: Iterable[str]) -> list[str]:
    """Unique technician names, A to Z, ignoring case."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for name in names:
        text = " ".join(str(name or "").split())
        key = text.casefold()
        if not text or key in seen:
            continue
        seen.add(key)
        cleaned.append(text)
    return sorted(cleaned, key=str.casefold)


def load_upload_technician_names() -> list[str]:
    """Technician names for the VIN Documents upload dropdown.

    Reads Diagnostic Pods technicians (``diagnostic_pod_techs`` rows with
    role technician), then adds leftover names from
    ``vin_document_technicians`` so a name already saved there does not
    disappear. Advisors are left out. Payroll is not read or written.
    Raises VinDocumentError when the pods roster cannot be read.
    """
    from lib.vin_document_technician_store import (
        load_diagnostic_pod_technician_names,
        load_extra_vin_technician_names,
    )

    return alphabetical_technician_names(
        [*load_diagnostic_pod_technician_names(), *load_extra_vin_technician_names()]
    )


def prepare_vin_document_technician_name(
    value: str | None,
    existing_names: Iterable[str],
) -> str:
    """Collapse spaces and reject a blank, long, or duplicate technician name.

    Duplicates ignore case and extra spaces. Diagnostic Pods technicians
    and leftover VIN Documents names both count as existing.
    """
    text = " ".join((value or "").split())
    if not text:
        raise VinDocumentError("Enter a technician name.")
    if len(text) > TECHNICIAN_NAME_MAX:
        raise VinDocumentError("Technician name must be 120 characters or fewer.")
    key = text.casefold()
    for name in alphabetical_technician_names(existing_names):
        if name.casefold() == key:
            raise VinDocumentError(f"{name} is already on the technician list.")
    return text


def clean_technician_name(
    value: str | None,
    *,
    required: bool = False,
    allowed: Sequence[str] | None = None,
) -> str | None:
    """Collapse whitespace. A required blank name is rejected.

    When ``allowed`` is given, the name must match one of those technicians.
    """
    text = " ".join((value or "").split())
    if not text:
        if required:
            raise VinDocumentError("Choose your name from the technician list.")
        return None
    if len(text) > TECHNICIAN_NAME_MAX:
        raise VinDocumentError("Technician name must be 120 characters or fewer.")
    if allowed is not None:
        allowed_names = alphabetical_technician_names(allowed)
        match = next((name for name in allowed_names if name.casefold() == text.casefold()), None)
        if match is None:
            raise VinDocumentError("Choose your name from the technician list.")
        return match
    return text


def stored_technician_name(value: object) -> str | None:
    text = " ".join(str(value or "").split())
    return text or None


def is_missing_technician_column_error(exc: BaseException) -> bool:
    text = str(exc or "").lower()
    if "technician_name" not in text:
        return False
    return any(
        token in text
        for token in ("pgrst204", "schema cache", "could not find", "42703", "column")
    )


def normalize_vin(value: str) -> str:
    """Uppercase a VIN and remove spaces."""
    return re.sub(r"\s+", "", value or "").upper()


def validate_vin(vin: str) -> str | None:
    """Return an error message, or None when a search may use this VIN.

    The value must already be normalized. A partial VIN is allowed here.
    Saving a file uses :func:`validate_upload_vin` instead.
    """
    if not vin:
        return "Enter a VIN."
    if not _VIN_RE.fullmatch(vin):
        return "Use letters and numbers only, up to 32 characters."
    return None


def validate_upload_vin(vin: str) -> str | None:
    """Return an error message, or None when a file may be saved under this VIN.

    Spaces are removed and letters are uppercased. The result must be exactly
    17 letters and digits, excluding I, O, and Q. Search does not use this.
    """
    normalized = normalize_vin(vin)
    if len(normalized) != FULL_VIN_LENGTH:
        return "Enter the full 17-character VIN."
    if not _UPLOAD_VIN_CHARS_RE.fullmatch(normalized):
        return "Use letters and numbers only."
    if _UPLOAD_VIN_FORBIDDEN_RE.search(normalized):
        return "A VIN cannot contain the letters I, O, or Q."
    return None


def add_months(value: date, months: int) -> date:
    """Add calendar months, clamping the day to the end of the target month."""
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def retention_deadline(repair_order_date: date) -> date:
    """First day the file may be removed: the repair order date plus 24 months."""
    return add_months(repair_order_date, RETENTION_MONTHS)


def is_eligible_for_removal(repair_order_date: date, as_of: date) -> bool:
    """True once 24 months have passed since the repair order date.

    A file is eligible on its anniversary day. A file uploaded today with an
    old repair order date is eligible. A file uploaded years ago with a recent
    repair order date is kept.
    """
    return as_of >= retention_deadline(repair_order_date)


def order_vin_matches(query: str, vins: Iterable[str]) -> list[str]:
    """Exact VIN first, then other folders that contain the query."""
    normalized = normalize_vin(query)
    unique = sorted({normalize_vin(vin) for vin in vins if normalize_vin(vin)})
    if not normalized:
        return []
    exact = [vin for vin in unique if vin == normalized]
    partial = [vin for vin in unique if normalized in vin and vin != normalized]
    return exact + partial


def resolve_vin_search(query: str, known_vins: Iterable[str]) -> VinSearchResult:
    """Decide which folder a search should open.

    An exact VIN opens that folder. One partial match opens that folder.
    Several partial matches stay on a pick list. No match opens an empty
    folder under the typed VIN so the first file can be uploaded. Nothing is
    stored until an upload succeeds.
    """
    normalized = normalize_vin(query)
    error = validate_vin(normalized)
    if error:
        raise VinDocumentError(error)
    matches = order_vin_matches(normalized, known_vins)
    if normalized in matches or len(matches) == 1:
        open_vin = normalized if normalized in matches else matches[0]
        return VinSearchResult(
            normalized_query=normalized,
            matches=matches,
            open_vin=open_vin,
            start_empty_folder=open_vin not in matches and not matches,
        )
    if len(matches) > 1:
        return VinSearchResult(
            normalized_query=normalized,
            matches=matches,
            open_vin=None,
            start_empty_folder=False,
        )
    return VinSearchResult(
        normalized_query=normalized,
        matches=[],
        open_vin=normalized,
        start_empty_folder=True,
    )


def normalize_repair_order_query(value: str | None) -> str:
    """Collapse whitespace. The typed case is kept so the page can quote it."""
    return " ".join((value or "").split())


def repair_order_matches(number: str | None, query: str | None) -> bool:
    """True when the stored repair order number equals or contains the query.

    Case and repeated spaces are ignored. A blank query matches nothing, so an
    empty search cannot return every file. An exact number is a contains match.
    """
    needle = normalize_repair_order_query(query).casefold()
    if not needle or number is None:
        return False
    haystack = " ".join(str(number).split()).casefold()
    return bool(haystack) and needle in haystack


def documents_matching_repair_order(
    documents: Sequence[VinDocument],
    query: str | None,
) -> list[VinDocument]:
    """Keep folder order and the files whose repair order number matches."""
    return [
        document
        for document in documents
        if repair_order_matches(document.repair_order_number, query)
    ]


def assert_can_delete_vin_document(role: str) -> None:
    """Refuse every role except the admin password login.

    Parts manager, technician, advisor, and warranty admin must fail here
    even if a button called delete.
    """
    if role != ROLE_ADMIN:
        raise VinDocumentError("Only an admin can delete a file.")


def resolve_folder_search(
    query: str,
    known_vins: Iterable[str],
    repair_order_pairs: Sequence[tuple[str, str | None]],
) -> FolderSearchResult:
    """Combine a VIN search with a repair order number search.

    ``repair_order_pairs`` is every ``(vin, repair_order_number)`` the store
    has. One matching VIN opens that folder. More than one stays on a pick
    list that names the repair order numbers. ``repair_order_filter`` is set
    only when the folder was opened because of a repair order number, not
    because the VIN search already pointed at that one folder. A valid VIN
    that matches nothing still opens an empty folder so the first upload has
    somewhere to go.
    """
    if not (query or "").strip():
        raise VinDocumentError("Enter a VIN or repair order number.")

    ro_query = normalize_repair_order_query(query)
    all_numbers: dict[str, list[str]] = {}
    for vin, number in repair_order_pairs:
        key = normalize_vin(vin)
        label = " ".join(str(number or "").split())
        if not key or not label:
            continue
        bucket = all_numbers.setdefault(key, [])
        if label not in bucket:
            bucket.append(label)
    for labels in all_numbers.values():
        labels.sort(key=str.casefold)

    matched_numbers = {
        vin: [label for label in labels if repair_order_matches(label, ro_query)]
        for vin, labels in all_numbers.items()
    }
    matched_numbers = {vin: labels for vin, labels in matched_numbers.items() if labels}

    normalized_vin = normalize_vin(query)
    vin_query_valid = validate_vin(normalized_vin) is None
    vin_result = resolve_vin_search(query, known_vins) if vin_query_valid else None

    vin_matches: list[str] = []
    opened_by_vin = False
    if vin_result is not None and not vin_result.start_empty_folder:
        if vin_result.open_vin:
            # Exact VIN, or a partial that matches one folder: open that VIN.
            opened_by_vin = True
            vin_matches = [vin_result.open_vin]
        else:
            vin_matches = list(vin_result.matches)

    ordered: list[str] = []
    for vin in vin_matches:
        if vin and vin not in ordered:
            ordered.append(vin)
    for vin in sorted(matched_numbers):
        if vin not in ordered:
            ordered.append(vin)

    def hit_for(vin: str) -> FolderHit:
        if vin in matched_numbers:
            numbers = matched_numbers[vin]
            by_ro = True
        else:
            numbers = all_numbers.get(vin, [])
            by_ro = False
        return FolderHit(
            vin=vin,
            repair_order_numbers=tuple(numbers),
            matched_by_repair_order=by_ro,
        )

    if len(ordered) > 1:
        return FolderSearchResult(
            repair_order_query=ro_query,
            normalized_vin_query=normalized_vin,
            vin_query_valid=vin_query_valid,
            hits=tuple(hit_for(vin) for vin in ordered),
            open_vin=None,
            repair_order_filter=None,
            start_empty_folder=False,
        )

    if len(ordered) == 1:
        vin = ordered[0]
        use_filter = vin in matched_numbers and not opened_by_vin
        return FolderSearchResult(
            repair_order_query=ro_query,
            normalized_vin_query=normalized_vin,
            vin_query_valid=vin_query_valid,
            hits=(hit_for(vin),),
            open_vin=vin,
            repair_order_filter=ro_query if use_filter else None,
            start_empty_folder=False,
        )

    if vin_result is not None and vin_result.start_empty_folder:
        return FolderSearchResult(
            repair_order_query=ro_query,
            normalized_vin_query=normalized_vin,
            vin_query_valid=True,
            hits=(),
            open_vin=vin_result.open_vin,
            repair_order_filter=None,
            start_empty_folder=True,
        )

    raise VinDocumentError(
        "No repair order number matches that search. "
        "To search by VIN, use letters and numbers only, up to 32 characters."
    )


def documents_for_export(
    documents: Sequence[VinDocument],
    selected_ids: Iterable[str],
) -> list[VinDocument]:
    """Keep folder order and drop every file whose checkbox is off."""
    chosen = {str(item) for item in selected_ids if item}
    return [document for document in documents if document.id in chosen]


def document_sort_key(document: VinDocument) -> tuple:
    """Group by document type in list order, then by repair order date."""
    return (
        _DOCUMENT_TYPE_RANK.get(document.document_type, len(DOCUMENT_TYPES)),
        document.repair_order_date,
        document.uploaded_at,
        document.original_filename.lower(),
        document.id,
    )


def library_sort_key(document: VinDocument) -> tuple:
    """Newest upload first. Ties break on VIN, then filename, then id."""
    uploaded = document.uploaded_at
    if uploaded.tzinfo is None:
        uploaded = uploaded.replace(tzinfo=timezone.utc)
    else:
        uploaded = uploaded.astimezone(timezone.utc)
    return (
        -uploaded.timestamp(),
        document.vin,
        document.original_filename.lower(),
        document.id,
    )


def group_documents_for_library(
    documents: Sequence[VinDocument],
    document_type: str | None = None,
) -> list[tuple[str, list[VinDocument]]]:
    """Group the library by document type, newest file first.

    The group whose newest file was uploaded most recently comes first.
    Files inside a group are newest first. A type filter keeps that one group.
    """
    shown = filter_documents_by_type(documents, document_type)
    grouped: dict[str, list[VinDocument]] = {}
    for document in shown:
        grouped.setdefault(document.document_type, []).append(document)
    groups: list[tuple[str, list[VinDocument]]] = []
    for name, items in grouped.items():
        ordered = sorted(items, key=library_sort_key)
        groups.append((name, ordered))
    groups.sort(key=lambda item: library_sort_key(item[1][0]))
    return groups


def filter_documents_by_type(
    documents: Sequence[VinDocument],
    document_type: str | None,
) -> list[VinDocument]:
    """Keep folder order. ``All types`` and a blank value leave the list unchanged."""
    if document_type is None or document_type == ALL_DOCUMENT_TYPES or not str(document_type).strip():
        return list(documents)
    chosen = clean_document_type(str(document_type))
    return [document for document in documents if document.document_type == chosen]


def export_pdf_filename(vin: str, documents: Sequence[VinDocument]) -> str:
    """Use the document type in the download name when every file shares one type."""
    types: list[str] = []
    for document in documents:
        if document.document_type not in types:
            types.append(document.document_type)
    if len(types) == 1 and types[0]:
        slug = re.sub(r"[^A-Za-z0-9]+", "-", types[0]).strip("-")
        if slug:
            return f"{vin}-{slug}.pdf"
    return f"{vin}-documents.pdf"


def clean_repair_order_number(value: str | None) -> str:
    """Collapse whitespace. A blank repair order number is rejected."""
    text = " ".join((value or "").split())
    if not text:
        raise VinDocumentError("Repair order number is required.")
    if len(text) > 64:
        raise VinDocumentError("Repair order number must be 64 characters or fewer.")
    return text


def clean_document_type(value: str | None) -> str:
    """Return one of the eight labels. A blank or unknown value is rejected."""
    text = " ".join((value or "").split())
    if not text:
        raise VinDocumentError("Choose a document type.")
    if text not in _DOCUMENT_TYPE_RANK:
        raise VinDocumentError("Choose a document type from the list.")
    return text


def stored_document_type(value: object) -> str:
    """Read a stored label. A blank value is Misc Documents, matching the SQL default."""
    text = " ".join(str(value or "").split())
    if text in _DOCUMENT_TYPE_RANK:
        return text
    return "Misc Documents"


def format_byte_size(size: int) -> str:
    size = max(int(size), 0)
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def file_too_large_message(filename: str, size: int) -> str:
    """Name the file and its size. Rounding must not hide a file that is over the limit."""
    name = Path(filename or "").name or "file"
    shown = format_byte_size(size)
    if size > MAX_UPLOAD_BYTES and shown == format_byte_size(MAX_UPLOAD_BYTES):
        precise = f"{size / (1024 * 1024):.2f} MB"
        if precise == f"{MAX_UPLOAD_BYTES / (1024 * 1024):.2f} MB":
            shown = f"{size:,} bytes"
        else:
            shown = precise
    return f"{name} is {shown}. Each file must be 200 MB or smaller."


def safe_filename(filename: str) -> str:
    base = Path(filename or "").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    return (cleaned or "file")[:120]


def storage_object_path(vin: str, document_id: str, filename: str) -> str:
    return f"{vin}/{document_id}/{safe_filename(filename)}"


def prepare_new_document(
    *,
    vin: str,
    filename: str,
    data: bytes,
    repair_order_date: date | None,
    repair_order_number: str | None = None,
    document_type: str | None = None,
    technician_name: str | None = None,
    uploaded_at: datetime | None = None,
    document_id: str | None = None,
) -> VinDocument:
    """Validate an upload and build the metadata row. Does not store bytes.

    A partial VIN, a blank repair order number, a missing document type, and a
    file over 200 MB are refused here, so both stores fail before they write.
    """
    normalized = normalize_vin(vin)
    error = validate_upload_vin(normalized)
    if error:
        raise VinDocumentError(error)
    if not isinstance(repair_order_date, date):
        raise VinDocumentError("Repair order date is required.")
    ro_number = clean_repair_order_number(repair_order_number)
    chosen_type = clean_document_type(document_type)
    chosen_tech = clean_technician_name(technician_name)
    payload = _payload_bytes(data)
    if not payload:
        raise VinDocumentError("That file is empty.")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise VinDocumentError(file_too_large_message(filename, len(payload)))
    original = Path(filename or "").name.strip() or "file"
    kind = _detect_kind(original, payload)
    content_type = _content_type(original, kind)
    if kind == "xlsx" and len(payload) <= EXCEL_FULL_CHECK_BYTES:
        _assert_excel_readable(payload)
    doc_id = document_id or str(uuid.uuid4())
    stored_at = _as_utc(uploaded_at or datetime.now(timezone.utc))
    return VinDocument(
        id=doc_id,
        vin=normalized,
        repair_order_date=repair_order_date,
        repair_order_number=ro_number,
        document_type=chosen_type,
        original_filename=original,
        content_type=content_type,
        storage_path=storage_object_path(normalized, doc_id, original),
        byte_size=len(payload),
        uploaded_at=stored_at,
        technician_name=chosen_tech,
    )


def document_to_row(document: VinDocument) -> dict:
    return {
        "id": document.id,
        "vin": document.vin,
        "repair_order_date": document.repair_order_date.isoformat(),
        "repair_order_number": document.repair_order_number,
        "document_type": document.document_type,
        "original_filename": document.original_filename,
        "content_type": document.content_type,
        "storage_path": document.storage_path,
        "byte_size": document.byte_size,
        "uploaded_at": document.uploaded_at.astimezone(timezone.utc).isoformat(),
        "technician_name": document.technician_name,
    }


def row_to_document(row: dict) -> VinDocument:
    ro_number = row.get("repair_order_number")
    return VinDocument(
        id=str(row["id"]),
        vin=normalize_vin(str(row.get("vin") or "")),
        repair_order_date=parse_stored_date(row.get("repair_order_date")),
        repair_order_number=str(ro_number).strip() if ro_number else None,
        document_type=stored_document_type(row.get("document_type")),
        original_filename=str(row.get("original_filename") or ""),
        content_type=str(row.get("content_type") or ""),
        storage_path=str(row.get("storage_path") or ""),
        byte_size=int(row.get("byte_size") or 0),
        uploaded_at=_parse_datetime(row.get("uploaded_at")),
        technician_name=stored_technician_name(row.get("technician_name")),
    )


class MemoryVinDocumentStore:
    """In-memory vault used by tests. Same rules as the Supabase store."""

    def __init__(self) -> None:
        self._documents: list[VinDocument] = []
        self._blobs: dict[str, bytes] = {}

    def upload(
        self,
        *,
        vin: str,
        filename: str,
        data: bytes,
        repair_order_date: date | None,
        repair_order_number: str | None = None,
        document_type: str | None = None,
        technician_name: str | None = None,
        uploaded_at: datetime | None = None,
    ) -> VinDocument:
        """Save one file, or refuse it before anything is stored."""
        document = prepare_new_document(
            vin=vin,
            filename=filename,
            data=data,
            repair_order_date=repair_order_date,
            repair_order_number=repair_order_number,
            document_type=document_type,
            technician_name=technician_name,
            uploaded_at=uploaded_at,
        )
        self._documents.append(document)
        self._blobs[document.storage_path] = bytes(data)
        return document

    def list_vins(self) -> list[str]:
        return sorted({document.vin for document in self._documents})

    def list_all(self) -> list[VinDocument]:
        """Every file in the vault, newest upload first."""
        return sorted(self._documents, key=library_sort_key)

    def list_for_vin(self, vin: str) -> list[VinDocument]:
        key = normalize_vin(vin)
        return sorted(
            (document for document in self._documents if document.vin == key),
            key=document_sort_key,
        )

    def list_vin_repair_orders(self) -> list[tuple[str, str | None]]:
        """Every stored ``(vin, repair_order_number)`` pair, including a blank number."""
        return [(document.vin, document.repair_order_number) for document in self._documents]

    def search_folders(self, query: str) -> FolderSearchResult:
        """Find folders by VIN or by repair order number."""
        pairs = self.list_vin_repair_orders()
        vins = sorted({vin for vin, _number in pairs if vin})
        return resolve_folder_search(query, vins, pairs)

    def delete(self, document: VinDocument, *, role: str) -> None:
        """Remove one file. The role is checked before any byte is dropped."""
        assert_can_delete_vin_document(role)
        match = next((item for item in self._documents if item.id == document.id), None)
        if match is None:
            raise VinDocumentError("That file is no longer stored.")
        self._blobs.pop(match.storage_path, None)
        self._documents = [item for item in self._documents if item.id != document.id]

    def download(self, storage_path: str) -> bytes:
        try:
            return self._blobs[storage_path]
        except KeyError as exc:
            raise VinDocumentError("That file is no longer stored.") from exc

    def purge_expired(self, as_of: date) -> list[str]:
        removed: list[str] = []
        kept: list[VinDocument] = []
        for document in self._documents:
            if is_eligible_for_removal(document.repair_order_date, as_of):
                removed.append(document.id)
                self._blobs.pop(document.storage_path, None)
            else:
                kept.append(document)
        self._documents = kept
        return removed


def _payload_bytes(data: bytes | bytearray | memoryview | None) -> bytes:
    """Use the caller's bytes object instead of copying a large upload again."""
    if isinstance(data, bytes):
        return data
    if data is None:
        return b""
    return bytes(data)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_stored_date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "")[:10]
    return date.fromisoformat(text)


def _parse_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        return _as_utc(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    text = str(value or "").replace("Z", "+00:00")
    return _as_utc(datetime.fromisoformat(text))


def _content_type(filename: str, kind: str) -> str:
    if kind == "pdf":
        return "application/pdf"
    if kind == "jpeg":
        return "image/jpeg"
    if kind == "png":
        return "image/png"
    if kind == "heic":
        return "image/heic"
    suffix = Path(filename).suffix.lower()
    if suffix == ".xlsm":
        return "application/vnd.ms-excel.sheet.macroEnabled.12"
    return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# Extensions the upload form offers. PNG is included so phone screenshots
# and shop photos do not have to be converted first.
_EXTENSION_KIND = {
    ".pdf": "pdf",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".png": "png",
    ".heic": "heic",
    ".heif": "heic",
}
UPLOAD_EXTENSIONS: tuple[str, ...] = tuple(suffix[1:] for suffix in _EXTENSION_KIND)


def _detect_kind(filename: str, data: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix == ".xls":
        raise VinDocumentError(
            "Save this spreadsheet as .xlsx and upload that file. "
            "Excel 97-2003 .xls files are not stored."
        )
    expected = _EXTENSION_KIND.get(suffix)
    if expected is None:
        raise VinDocumentError("Upload a PDF, Excel workbook (.xlsx), JPEG, PNG, or HEIC file.")
    if expected == "pdf" and not data.startswith(b"%PDF"):
        raise VinDocumentError(f"{filename} is not a PDF.")
    if expected == "jpeg" and not data.startswith(b"\xff\xd8\xff"):
        raise VinDocumentError(f"{filename} is not a JPEG.")
    if expected == "png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise VinDocumentError(f"{filename} is not a PNG.")
    if expected == "heic" and not _is_heif(data):
        raise VinDocumentError(f"{filename} is not a HEIC image.")
    if expected == "xlsx" and not data.startswith(b"PK"):
        raise VinDocumentError(f"{filename} is not an Excel workbook.")
    return expected


def _is_heif(data: bytes) -> bool:
    if len(data) < 12 or data[4:8] != b"ftyp":
        return False
    return data[8:12] in _HEIF_BRANDS


def _assert_excel_readable(data: bytes) -> None:
    try:
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=False)
        try:
            _ = workbook.sheetnames
        finally:
            workbook.close()
    except VinDocumentError:
        raise
    except Exception as exc:
        raise VinDocumentError(
            "That Excel file could not be read. Save it as .xlsx and try again."
        ) from exc
