"""Build one PDF from the files checked in a VIN folder.

Excel workbooks become tables of cell values. The PDF keeps sheet names, row
and column order, and either Excel's cached calculated value or, when the file
has no cached value, the formula text. It does not keep charts, images,
shapes, pivot tables, fonts, colors, column widths, merged-cell layout (the
value stays in the top-left cell), print settings, macros, or cells beyond
400 rows, 40 columns, and 500 characters. Sheets wider than 8 columns continue
on later pages, and the first column is repeated on those pages. Hidden sheets
are included and labeled hidden. .xls (Excel 97-2003) is rejected at upload.

JPEG and HEIC images become one PDF page per frame, scaled to fit a letter
page with the aspect ratio kept and phone orientation applied. HEIC is decoded
with pillow-heif. An existing PDF is copied page for page, not redrawn.
"""

from __future__ import annotations

from datetime import date, datetime
from io import BytesIO
from typing import Iterable
from xml.sax.saxutils import escape

from openpyxl import load_workbook
from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter

from lib.vin_documents import PREVIEW_SKIP_BYTES, format_byte_size
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

MAX_EXCEL_ROWS = 400
MAX_EXCEL_COLS = 40
EXCEL_COLS_PER_CHUNK = 8
CELL_CHAR_LIMIT = 500
EXPORT_TOTAL_LIMIT_BYTES = 200 * 1024 * 1024
EXCEL_EXPORT_MAX_BYTES = 30 * 1024 * 1024
MAX_IMAGE_EDGE = 1600
_MAX_IMAGE_PIXELS = 40_000_000
PDF_PREVIEW_PAGE_LIMIT = 10

_CELL_STYLE = ParagraphStyle(
    "VinCell",
    fontName="Helvetica",
    fontSize=7,
    leading=9,
    textColor=colors.HexColor("#0f172a"),
)
_HEADER_STYLE = ParagraphStyle(
    "VinHeader",
    fontName="Helvetica-Bold",
    fontSize=8,
    leading=10,
    textColor=colors.HexColor("#0f172a"),
)


class PdfExportError(ValueError):
    """A checked file could not be added to the export."""


class ExportItem:
    def __init__(
        self,
        filename: str,
        content_type: str,
        data: bytes,
        document_type: str = "",
    ) -> None:
        self.filename = filename
        self.content_type = content_type
        self.data = data
        self.document_type = document_type or ""


def export_too_large_message(total_bytes: int) -> str:
    return (
        f"The selected files are {format_byte_size(total_bytes)} together. "
        f"An export can include up to {format_byte_size(EXPORT_TOTAL_LIMIT_BYTES)}. "
        "Choose a smaller set."
    )


def inline_preview_allowed(content_type: str, filename: str, byte_size: int) -> bool:
    """PDF and Excel files over the preview limit are not rendered on the page."""
    if byte_size <= PREVIEW_SKIP_BYTES:
        return True
    kind = _kind_for(ExportItem(filename or "", content_type or "", b""))
    return kind not in {"pdf", "excel"}


def export_selected_to_pdf(items: Iterable[ExportItem]) -> bytes:
    """Concatenate only the given files, in list order, into one PDF.

    ``items`` may be a list or a one-pass iterator. Each file's bytes are
    released after that file is added. A selection over 200 MB is refused
    before the PDF is returned. Image frames are reduced to fit a letter page.
    """
    writer = PdfWriter()
    count = 0
    total = 0
    for item in items:
        count += 1
        size = len(item.data or b"")
        total += size
        if total > EXPORT_TOTAL_LIMIT_BYTES:
            raise PdfExportError(export_too_large_message(total))
        try:
            if _kind_for(item) == "excel" and size > EXCEL_EXPORT_MAX_BYTES:
                raise PdfExportError(
                    f"{item.filename} is {format_byte_size(size)}. "
                    "Excel files this large are not converted. Download the original file instead."
                )
            if item.document_type:
                _append_pdf(writer, _cover_page(item.document_type, item.filename), item.filename)
            rendered = render_file_to_pdf(item)
            _append_pdf(writer, rendered, item.filename)
        except PdfExportError as exc:
            message = str(exc)
            if item.filename and message.startswith(str(item.filename)):
                raise
            raise PdfExportError(f"{item.filename}: {exc}") from exc
        except Exception as exc:
            raise PdfExportError(
                f"{item.filename}: This file could not be added to the PDF."
            ) from exc
        finally:
            item.data = b""
    if count == 0:
        raise PdfExportError("Select at least one file.")
    if len(writer.pages) == 0:
        raise PdfExportError("The selected files did not produce any PDF pages.")
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def render_file_to_pdf(item: ExportItem) -> bytes:
    kind = _kind_for(item)
    if kind == "pdf":
        return item.data
    if kind == "image":
        return _images_to_pdf(item.data, _section_label(item.filename, item.document_type))
    if kind == "excel":
        return _excel_to_pdf(item.data, item.filename, item.document_type)
    raise PdfExportError("This file type cannot be exported.")


def heic_to_jpeg(data: bytes) -> bytes:
    """First HEIC frame as JPEG so the browser can show a preview."""
    frames = _load_frames(data)
    if not frames:
        raise PdfExportError("This HEIC image could not be read.")
    buffer = BytesIO()
    downscale_image(_rgb_frame(frames[0])).save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def downscale_image(image: Image.Image, max_edge: int = MAX_IMAGE_EDGE) -> Image.Image:
    """Shrink a picture so a large photo does not bloat the PDF or the browser."""
    if max(image.size) <= max_edge:
        return image
    resized = image.copy()
    resized.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    return resized


def image_for_preview(data: bytes) -> bytes:
    """Bytes for an on-page picture. Small JPEGs are returned unchanged."""
    if len(data) <= 1_500_000 and data.startswith(b"\xff\xd8\xff"):
        return data
    frames = _load_frames(data)
    if not frames:
        raise PdfExportError("This image could not be read.")
    buffer = BytesIO()
    downscale_image(_rgb_frame(frames[0])).save(buffer, format="JPEG", quality=80)
    return buffer.getvalue()


def pdf_preview_pages(data: bytes, limit: int = PDF_PREVIEW_PAGE_LIMIT) -> tuple[list[bytes], int]:
    """Render the first PDF pages to PNG bytes.

    Chrome blocks a PDF embedded from a data URL, so the page shows these
    images instead of an iframe. ``limit`` caps how many pages are drawn.
    The second value is the full page count.
    """
    if limit < 1:
        raise PdfExportError("Preview page limit must be at least 1.")
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise PdfExportError(
            "This PDF could not be previewed. Save file downloads the original."
        ) from exc
    try:
        document = pdfium.PdfDocument(data)
    except Exception as exc:
        raise PdfExportError(
            "This PDF could not be previewed. Save file downloads the original."
        ) from exc
    try:
        total = len(document)
        images: list[bytes] = []
        for index in range(min(total, limit)):
            page = document[index]
            try:
                width, height = page.get_size()
                longest = max(width, height, 1)
                scale = min(1.5, 1400 / longest)
                bitmap = page.render(scale=scale)
                try:
                    image = bitmap.to_pil().convert("RGB")
                    buffer = BytesIO()
                    image.save(buffer, format="PNG")
                    images.append(buffer.getvalue())
                finally:
                    bitmap.close()
            finally:
                page.close()
        return images, total
    except PdfExportError:
        raise
    except Exception as exc:
        raise PdfExportError(
            "This PDF could not be previewed. Save file downloads the original."
        ) from exc
    finally:
        document.close()


def _kind_for(item: ExportItem) -> str:
    content_type = (item.content_type or "").lower()
    name = (item.filename or "").lower()
    if content_type == "application/pdf" or name.endswith(".pdf"):
        return "pdf"
    if content_type in {"image/jpeg", "image/png", "image/heic", "image/heif"} or name.endswith(
        (".jpg", ".jpeg", ".png", ".heic", ".heif")
    ):
        return "image"
    if "spreadsheet" in content_type or "excel" in content_type or name.endswith(
        (".xlsx", ".xlsm")
    ):
        return "excel"
    return ""


def _append_pdf(writer: PdfWriter, data: bytes, filename: str) -> None:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            unlocked = reader.decrypt("")
            if reader.is_encrypted and unlocked == 0:
                raise PdfExportError("This PDF is password protected.")
    except PdfExportError:
        raise
    except Exception as exc:
        raise PdfExportError("This PDF could not be read.") from exc
    if not reader.pages:
        raise PdfExportError("This PDF has no pages.")
    for page in reader.pages:
        writer.add_page(page)


def _section_label(filename: str, document_type: str = "") -> str:
    name = filename or "file"
    if document_type:
        return f"{document_type} — {name}"
    return name


def _cover_page(document_type: str, filename: str) -> bytes:
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)
    pdf.setFont("Helvetica-Bold", 16)
    pdf.drawString(54, 720, document_type)
    pdf.setFont("Helvetica", 11)
    pdf.drawString(54, 696, (filename or "file")[:110])
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _images_to_pdf(data: bytes, filename: str) -> bytes:
    try:
        frames = _load_frames(data)
    except PdfExportError:
        raise
    except Image.DecompressionBombError as exc:
        raise PdfExportError("This image is too large to export.") from exc
    except Exception as exc:
        raise PdfExportError("This image could not be read.") from exc
    if not frames:
        raise PdfExportError("This image has no pages.")
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)
    page_w, page_h = letter
    margin = 36
    caption_h = 28
    for frame in frames:
        image = _rgb_frame(frame)
        max_w = page_w - 2 * margin
        max_h = page_h - 2 * margin - caption_h
        scale = min(max_w / float(image.width), max_h / float(image.height))
        draw_w = image.width * scale
        draw_h = image.height * scale
        x = (page_w - draw_w) / 2
        y = margin + caption_h + (max_h - draw_h) / 2
        pdf.drawImage(
            ImageReader(image),
            x,
            y,
            width=draw_w,
            height=draw_h,
            preserveAspectRatio=True,
            mask="auto",
        )
        pdf.setFillColor(colors.HexColor("#334155"))
        pdf.setFont("Helvetica", 8)
        pdf.drawString(margin, 22, (filename or "image")[:180])
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _load_frames(data: bytes) -> list[Image.Image]:
    _ensure_heif()
    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
    try:
        image = Image.open(BytesIO(data))
        image = ImageOps.exif_transpose(image) or image
        frame_count = int(getattr(image, "n_frames", 1) or 1)
        frames: list[Image.Image] = []
        for index in range(frame_count):
            try:
                image.seek(index)
            except EOFError:
                break
            frames.append(downscale_image(_rgb_frame(image.copy())))
        return frames
    except Image.DecompressionBombError as exc:
        raise PdfExportError("This image is too large to export.") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit


def _rgb_frame(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image
    if image.mode == "RGBA":
        background = Image.new("RGB", image.size, "white")
        background.paste(image, mask=image.split()[-1])
        return background
    return image.convert("RGB")


def _ensure_heif() -> None:
    from pillow_heif import register_heif_opener

    register_heif_opener()


def _excel_to_pdf(data: bytes, filename: str, document_type: str = "") -> bytes:
    try:
        workbook = load_workbook(BytesIO(data), data_only=False, read_only=True)
        cached = load_workbook(BytesIO(data), data_only=True, read_only=True)
    except Exception as exc:
        raise PdfExportError("This Excel file could not be read.") from exc
    writer = PdfWriter()
    try:
        cached_sheets = list(cached.worksheets)
        for index, sheet in enumerate(workbook.worksheets):
            values_sheet = cached_sheets[index] if index < len(cached_sheets) else None
            part = _sheet_to_pdf(sheet, values_sheet, filename, document_type)
            _append_pdf(writer, part, filename)
    finally:
        workbook.close()
        cached.close()
    if len(writer.pages) == 0:
        raise PdfExportError("This Excel file has no sheets.")
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _sheet_to_pdf(sheet, values_sheet, filename: str, document_type: str = "") -> bytes:
    grid, row_truncated, col_truncated, total_rows, total_cols = _sheet_grid(sheet, values_sheet)
    hidden = str(getattr(sheet, "sheet_state", "visible") or "visible") != "visible"
    title = sheet.title or "Sheet"
    if hidden:
        title = f"{title} (hidden)"
    pagesize = landscape(letter) if (grid and len(grid[0]) > 4) else letter
    story = [
        Paragraph(_xml(_section_label(f"{filename} — {title}", document_type)), _HEADER_STYLE),
        Spacer(1, 0.12 * inch),
    ]
    if not grid:
        story.append(Paragraph("This sheet has no cell values.", _CELL_STYLE))
    else:
        for chunk in _column_chunks(len(grid[0])):
            if len(grid[0]) > EXCEL_COLS_PER_CHUNK:
                start = chunk[0] + 1
                end = chunk[-1] + 1
                story.append(Paragraph(_xml(f"Columns {start}–{end}"), _CELL_STYLE))
                story.append(Spacer(1, 0.06 * inch))
            table_data = [
                [_paragraph(_format_cell(row[col]) if col < len(row) else "", header=(row_index == 0))
                 for col in chunk]
                for row_index, row in enumerate(grid)
            ]
            table = Table(table_data, repeatRows=1)
            table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#94a3b8")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 3),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                        ("TOPPADDING", (0, 0), (-1, -1), 2),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                    ]
                )
            )
            story.append(table)
            story.append(Spacer(1, 0.15 * inch))
    notes = []
    if row_truncated or col_truncated:
        notes.append(
            "Truncated: the PDF includes the first "
            f"{min(total_rows, MAX_EXCEL_ROWS)} rows and {min(total_cols, MAX_EXCEL_COLS)} columns."
        )
    notes.append(
        "Excel export keeps cell values in order. Charts, images, formatting, "
        "merged-cell layout, and macros are not included."
    )
    for note in notes:
        story.append(Paragraph(_xml(note), _CELL_STYLE))
    return _story_to_pdf(story, pagesize)


def _sheet_grid(sheet, values_sheet) -> tuple[list[list[object]], bool, bool, int, int]:
    formula_rows = []
    for index, row in enumerate(sheet.iter_rows(values_only=True)):
        if index >= MAX_EXCEL_ROWS + 1:
            break
        formula_rows.append(tuple(row))
    cached_rows = []
    if values_sheet is not None:
        for index, row in enumerate(values_sheet.iter_rows(values_only=True)):
            if index >= MAX_EXCEL_ROWS + 1:
                break
            cached_rows.append(tuple(row))
    row_truncated = len(formula_rows) > MAX_EXCEL_ROWS
    formula_rows = formula_rows[:MAX_EXCEL_ROWS]
    cached_rows = cached_rows[:MAX_EXCEL_ROWS]
    total_cols = 0
    for row in formula_rows:
        total_cols = max(total_cols, len(row))
    col_truncated = total_cols > MAX_EXCEL_COLS
    width = min(total_cols, MAX_EXCEL_COLS)
    grid: list[list[object]] = []
    for index, row in enumerate(formula_rows):
        cached = cached_rows[index] if index < len(cached_rows) else ()
        values = []
        for column in range(width):
            formula = row[column] if column < len(row) else None
            cached_value = cached[column] if column < len(cached) else None
            values.append(_prefer_cached(formula, cached_value))
        if any(value not in (None, "") for value in values):
            grid.append(values)
    # total_rows counts source rows we looked at, including the overflow probe.
    source_rows = len(formula_rows) + (1 if row_truncated else 0)
    return grid, row_truncated, col_truncated, source_rows, total_cols


def _prefer_cached(formula: object, cached: object) -> object:
    """Use Excel's stored result when the workbook has one, else the formula."""
    if cached is not None:
        return cached
    return formula


def _column_chunks(column_count: int) -> list[list[int]]:
    if column_count <= EXCEL_COLS_PER_CHUNK:
        return [list(range(column_count))]
    chunks = [list(range(EXCEL_COLS_PER_CHUNK))]
    index = EXCEL_COLS_PER_CHUNK
    while index < column_count:
        chunk = [0]
        chunk.extend(range(index, min(index + EXCEL_COLS_PER_CHUNK - 1, column_count)))
        chunks.append(chunk)
        index += EXCEL_COLS_PER_CHUNK - 1
    return chunks


def _format_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        if value.hour == value.minute == value.second == 0:
            return value.strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        text = f"{value:.4f}".rstrip("0").rstrip(".")
        return text
    if isinstance(value, int):
        return str(value)
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > CELL_CHAR_LIMIT:
        text = text[: CELL_CHAR_LIMIT - 1] + "…"
    return _soft_wrap(text)


def _soft_wrap(text: str) -> str:
    """Break long tokens so a single cell cannot overflow the page."""
    pieces = []
    for word in text.split(" "):
        if len(word) <= 24:
            pieces.append(word)
            continue
        pieces.append(" ".join(word[i : i + 24] for i in range(0, len(word), 24)))
    return " ".join(pieces)


def _paragraph(text: str, header: bool = False) -> Paragraph:
    style = _HEADER_STYLE if header else _CELL_STYLE
    safe = _xml(text) or "&nbsp;"
    return Paragraph(safe, style)


def _xml(text: str) -> str:
    return escape(text or "").replace("\n", "<br/>")


def _story_to_pdf(story: list, pagesize) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=pagesize,
        leftMargin=0.5 * inch,
        rightMargin=0.5 * inch,
        topMargin=0.5 * inch,
        bottomMargin=0.5 * inch,
        title="VIN documents",
    )
    document.build(story)
    return buffer.getvalue()
