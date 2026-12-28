"""Printable VIN Documents technician upload report."""

from __future__ import annotations

from datetime import date, datetime
from io import BytesIO
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from lib.vin_document_report import (
    TechnicianUploadReport,
    format_report_range,
    report_table_rows,
)

_EASTERN = ZoneInfo("America/New_York")
_HEADER_BG = colors.HexColor("#e2e8f0")
_GRID = colors.HexColor("#cbd5e1")
_INK = colors.HexColor("#0f172a")
_MUTED = colors.HexColor("#334155")
REPORT_TITLE = "VIN Documents Technician Upload Report"


def vin_technician_upload_report_pdf_filename(start: date, end: date) -> str:
    """File name includes the selected Eastern date range."""
    return (
        "vin-documents-technician-upload-report-"
        f"{start:%Y-%m-%d}-to-{end:%Y-%m-%d}.pdf"
    )


def generate_vin_technician_upload_report_pdf(
    report: TechnicianUploadReport,
    generated_at: datetime | None = None,
) -> bytes:
    """Letter-size technician upload counts. Times are America/New_York."""
    when = _as_eastern(generated_at)
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.55 * inch,
        title=REPORT_TITLE,
    )
    styles = getSampleStyleSheet()
    title = ParagraphStyle(
        "VinReportTitle",
        parent=styles["Heading1"],
        fontSize=16,
        textColor=_INK,
        spaceAfter=2,
    )
    sub = ParagraphStyle(
        "VinReportSub",
        parent=styles["Normal"],
        fontSize=10,
        textColor=_MUTED,
        spaceAfter=8,
    )
    cell = ParagraphStyle(
        "VinReportCell",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
        textColor=_INK,
    )
    range_label = format_report_range(report.start, report.end)
    story = [
        Paragraph(escape(REPORT_TITLE), title),
        Paragraph(escape(f"Date range: {range_label}"), sub),
        Paragraph(escape(f"Generated {_clock_label(when)}"), sub),
        Spacer(1, 6),
        _counts_table(report, cell),
        Spacer(1, 10),
        Paragraph(escape(f"Total uploads: {report.total}"), sub),
    ]
    if report.has_unrecorded:
        story.append(
            Paragraph(
                escape(
                    f"{report.unrecorded} upload(s) in this period have no recorded technician name."
                ),
                sub,
            )
        )
    doc.build(story)
    return buffer.getvalue()


def _as_eastern(when: datetime | None) -> datetime:
    if when is None:
        return datetime.now(_EASTERN)
    if when.tzinfo is None:
        when = when.replace(tzinfo=ZoneInfo("UTC"))
    return when.astimezone(_EASTERN)


def _clock_label(when: datetime) -> str:
    hour = when.strftime("%I").lstrip("0") or "12"
    return f"{when.strftime('%B')} {when.day}, {when.year}, {hour}:{when.strftime('%M %p')} ET"


def _counts_table(report: TechnicianUploadReport, cell: ParagraphStyle) -> Table:
    rows = [[Paragraph("<b>Technician</b>", cell), Paragraph("<b>Uploads</b>", cell)]]
    table_rows = report_table_rows(report)
    if not table_rows:
        rows.append([Paragraph("No technicians to show.", cell), Paragraph("0", cell)])
    for item in table_rows:
        name = str(item["Technician"])
        count = str(item["Uploads"])
        rows.append([Paragraph(escape(name), cell), Paragraph(escape(count), cell)])
    rows.append(
        [
            Paragraph("<b>Total uploads</b>", cell),
            Paragraph(f"<b>{report.total}</b>", cell),
        ]
    )
    table = Table(rows, colWidths=[5.2 * inch, 2.1 * inch])
    last = len(rows) - 1
    style_commands = [
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.4, _GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("BACKGROUND", (0, 0), (-1, 0), _HEADER_BG),
        ("BACKGROUND", (0, last), (-1, last), _HEADER_BG),
        ("ALIGN", (1, 1), (1, -1), "RIGHT"),
    ]
    if report.has_unrecorded:
        unrecorded_index = last - 1
        style_commands.append(("BACKGROUND", (0, unrecorded_index), (-1, unrecorded_index), colors.HexColor("#f8fafc")))
    table.setStyle(TableStyle(style_commands))
    return table
