"""Printable audits of who holds each diagnostic pod, one role at a time."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from lib.diagnostic_pods import ROLE_ADVISOR, ROLE_TECHNICIAN, PodBoard

_EASTERN = ZoneInfo("America/New_York")
_HEADER_BG = colors.HexColor("#e2e8f0")
_GRID = colors.HexColor("#cbd5e1")
_INK = colors.HexColor("#0f172a")
_MUTED = colors.HexColor("#334155")

_ROLE_COPY = {
    ROLE_TECHNICIAN: ("Technicians", "technicians", "technician", "technicians"),
    ROLE_ADVISOR: ("Service Advisors", "advisors", "service advisor", "service advisors"),
}


def diagnostic_pods_pdf_filename(role: str, generated_at: datetime | None = None) -> str:
    """Eastern calendar date, so the file name matches the time printed inside."""
    when = _as_eastern(generated_at)
    _title, slug, _one, _many = _ROLE_COPY[role]
    return f"diagnostic_pods_{slug}_{when:%Y-%m-%d}.pdf"


def generate_diagnostic_pods_pdf(
    board: PodBoard,
    role: str,
    generated_at: datetime | None = None,
) -> bytes:
    """Letter-size audit for technicians or service advisors. Times are America/New_York."""
    if role not in _ROLE_COPY:
        raise ValueError(role)
    title_role, _slug, singular, plural = _ROLE_COPY[role]
    when = _as_eastern(generated_at)
    people = board.people_sorted(role)
    count = len(people)
    count_label = f"{count} {singular if count == 1 else plural}"

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.55 * inch,
        title=f"Diagnostic Pods — {title_role}",
    )
    styles = getSampleStyleSheet()
    title = ParagraphStyle(
        "PodAuditTitle",
        parent=styles["Heading1"],
        fontSize=16,
        textColor=_INK,
        spaceAfter=2,
    )
    sub = ParagraphStyle(
        "PodAuditSub",
        parent=styles["Normal"],
        fontSize=10,
        textColor=_MUTED,
        spaceAfter=8,
    )
    cell = ParagraphStyle(
        "PodAuditCell",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
        textColor=_INK,
    )
    story = [
        Paragraph(f"Diagnostic Pods — {escape(title_role)}", title),
        Paragraph(escape(_clock_label(when)), sub),
        Paragraph(escape(count_label), sub),
        Spacer(1, 6),
        _people_table(board, role, cell),
    ]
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


def _people_table(board: PodBoard, role: str, cell: ParagraphStyle) -> Table:
    people = board.people_sorted(role)
    rows = [[Paragraph("<b>Name</b>", cell), Paragraph("<b>Pods</b>", cell)]]
    if not people:
        empty = "No technicians yet." if role == ROLE_TECHNICIAN else "No service advisors yet."
        rows.append([Paragraph(escape(empty), cell), Paragraph("—", cell)])
    for person in people:
        pods = board.pods_for_tech(person.id)
        if pods:
            lines = "<br/>".join(escape(_pod_line(pod)) for pod in pods)
        else:
            lines = "No pod assigned"
        rows.append([Paragraph(escape(person.name), cell), Paragraph(lines, cell)])
    table = Table(rows, colWidths=[2.6 * inch, 4.7 * inch])
    table.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("GRID", (0, 0), (-1, -1), 0.4, _GRID),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("BACKGROUND", (0, 0), (-1, 0), _HEADER_BG),
            ]
        )
    )
    return table


def _pod_line(pod) -> str:
    serial = " ".join(str(pod.serial_number or "").split())
    if serial:
        return f"{pod.name} · {serial}"
    return pod.name
