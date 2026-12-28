"""Technician upload counts for the VIN Documents Report tab.

The roster is Diagnostic Pods technicians. Uploads are filtered by the
America/New_York calendar date of ``uploaded_at``, not the UTC date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

from lib.vin_documents import VinDocument, alphabetical_technician_names, stored_technician_name

EASTERN = ZoneInfo("America/New_York")
NOT_RECORDED_LABEL = "Not recorded"
INVALID_RANGE_MESSAGE = "Start date must be on or before the end date."
MISSING_DATES_MESSAGE = "Choose a start date and an end date."


@dataclass(frozen=True)
class TechnicianUploadCount:
    name: str
    uploads: int


@dataclass(frozen=True)
class TechnicianUploadReport:
    start: date
    end: date
    rows: tuple[TechnicianUploadCount, ...]
    unrecorded: int
    total: int

    @property
    def has_unrecorded(self) -> bool:
        return self.unrecorded > 0


def eastern_today(now: datetime | None = None) -> date:
    """Today's calendar date in America/New_York."""
    return _as_eastern(now).date()


def month_to_date_range(today: date | None = None) -> tuple[date, date]:
    """First of the current Eastern month through today."""
    current = today or eastern_today()
    return date(current.year, current.month, 1), current


def uploaded_eastern_date(uploaded_at: datetime) -> date:
    """Calendar date of an upload in America/New_York."""
    return _as_eastern(uploaded_at).date()


def validate_report_date_range(start: date | None, end: date | None) -> str | None:
    """Return an error message, or None when the range can be used."""
    if not isinstance(start, date) or not isinstance(end, date):
        return MISSING_DATES_MESSAGE
    if start > end:
        return INVALID_RANGE_MESSAGE
    return None


def documents_in_eastern_range(
    documents: Sequence[VinDocument],
    start: date,
    end: date,
) -> list[VinDocument]:
    """Keep files whose Eastern upload date falls on start through end, inclusive."""
    return [
        document
        for document in documents
        if start <= uploaded_eastern_date(document.uploaded_at) <= end
    ]


def build_technician_upload_report(
    documents: Sequence[VinDocument],
    roster_names: Iterable[str],
    start: date,
    end: date,
) -> TechnicianUploadReport:
    """Count uploads per technician for the Eastern date range.

    Roster technicians appear even with zero uploads. Any other recorded
    technician name in the range is added so those files are not dropped.
    Blank names are counted separately as unrecorded. Names sort A to Z.
    """
    error = validate_report_date_range(start, end)
    if error:
        raise ValueError(error)

    in_range = documents_in_eastern_range(documents, start, end)
    display_names: dict[str, str] = {}
    counts: dict[str, int] = {}
    for name in alphabetical_technician_names(roster_names):
        key = name.casefold()
        display_names[key] = name
        counts[key] = 0

    unrecorded = 0
    for document in in_range:
        recorded = stored_technician_name(document.technician_name)
        if not recorded:
            unrecorded += 1
            continue
        key = recorded.casefold()
        if key not in display_names:
            display_names[key] = recorded
            counts[key] = 0
        counts[key] += 1

    rows = tuple(
        TechnicianUploadCount(name=display_names[key], uploads=counts[key])
        for key in sorted(display_names, key=lambda item: display_names[item].casefold())
    )
    total = sum(row.uploads for row in rows) + unrecorded
    return TechnicianUploadReport(
        start=start,
        end=end,
        rows=rows,
        unrecorded=unrecorded,
        total=total,
    )


def report_table_rows(report: TechnicianUploadReport) -> list[dict[str, object]]:
    """On-screen and PDF rows: A–Z technicians, then Not recorded when needed."""
    rows: list[dict[str, object]] = [
        {"Technician": row.name, "Uploads": row.uploads} for row in report.rows
    ]
    if report.has_unrecorded:
        rows.append({"Technician": NOT_RECORDED_LABEL, "Uploads": report.unrecorded})
    return rows


def format_report_date(value: date) -> str:
    return value.strftime("%m/%d/%Y")


def format_report_range(start: date, end: date) -> str:
    if start == end:
        return format_report_date(start)
    return f"{format_report_date(start)} – {format_report_date(end)}"


def _as_eastern(when: datetime | None) -> datetime:
    if when is None:
        return datetime.now(EASTERN)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(EASTERN)
