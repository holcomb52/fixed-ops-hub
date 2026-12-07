"""VIN file vault. Technicians land here. Admins and the parts manager can open it too."""

from __future__ import annotations

from datetime import date
from html import escape
from io import BytesIO

import streamlit as st
from openpyxl import load_workbook

from lib.page_ui import page_hero, section_title
from lib.supabase_client import get_supabase
from lib.vin_document_pdf import (
    PDF_PREVIEW_PAGE_LIMIT,
    ExportItem,
    PdfExportError,
    export_selected_to_pdf,
    heic_to_jpeg,
    pdf_preview_pages,
)
from lib.vin_document_store import SIGNED_URL_SECONDS, SupabaseVinDocumentStore
from lib.vin_documents import (
    VinDocument,
    VinDocumentError,
    clean_repair_order_number,
    documents_for_export,
    resolve_vin_search,
    validate_upload_vin,
    vin_documents_sql,
)


def render() -> None:
    st.markdown(
        page_hero(
            "VIN Documents",
            "Save scan reports and other files in a folder named for the VIN.",
            tag="File vault",
            tag_style="live",
        ),
        unsafe_allow_html=True,
    )
    st.caption(
        "PDF, Excel (.xlsx), JPEG, and HEIC. "
        "Anyone signed in can open any file. "
        "A file is removed automatically 24 months after its repair order date. "
        "There is no delete button."
    )

    client = get_supabase()
    if client is None:
        st.warning(
            "VIN documents need Supabase. Add the project URL and the service role key "
            "in the app secrets, run the SQL below, then reboot the app."
        )
        _show_sql()
        return

    store = SupabaseVinDocumentStore(client)
    _run_retention(store)

    query = st.text_input(
        "VIN",
        key="vin_search_text",
        placeholder="Full or partial VIN",
        help="Spaces are removed and letters are uppercased. A partial VIN opens matching folders.",
    )
    if st.button("Open folder", type="primary"):
        _open_query(store, query)

    note = st.session_state.get("vin_search_note") or ""
    if note:
        st.caption(note)

    open_vin = str(st.session_state.get("vin_open_vin") or "")
    matches = list(st.session_state.get("vin_search_matches") or [])
    if not open_vin and matches:
        _render_matches(matches)
        return
    if not open_vin:
        st.info("Enter a VIN to open its folder.")
        return

    _render_folder(store, open_vin)


def _run_retention(store: SupabaseVinDocumentStore) -> None:
    """Once per signed-in session, delete files whose repair order date is 24 months old."""
    if st.session_state.get("vin_documents_retention_checked"):
        removed = int(st.session_state.get("vin_documents_removed_count") or 0)
        if removed:
            st.caption(
                f"Removed {removed} file(s) because 24 months had passed since the repair order date."
            )
        return
    try:
        removed_ids = store.purge_expired(date.today())
    except Exception as exc:
        st.warning(_storage_message(exc))
        if _needs_setup(exc):
            _show_sql()
        return
    st.session_state["vin_documents_retention_checked"] = True
    st.session_state["vin_documents_removed_count"] = len(removed_ids)
    if removed_ids:
        st.caption(
            f"Removed {len(removed_ids)} file(s) because 24 months had passed since the repair order date."
        )


def _open_query(store: SupabaseVinDocumentStore, query: str) -> None:
    try:
        result = resolve_vin_search(query, store.list_vins())
    except VinDocumentError as exc:
        st.error(str(exc))
        return
    except Exception as exc:
        st.error(_storage_message(exc))
        if _needs_setup(exc):
            _show_sql()
        return
    st.session_state["vin_search_note"] = ""
    st.session_state.pop("vin_export_pdf", None)
    if result.open_vin:
        st.session_state["vin_open_vin"] = result.open_vin
        st.session_state["vin_search_matches"] = []
        if result.open_vin != result.normalized_query:
            st.session_state["vin_search_note"] = (
                f"Opened {result.open_vin}, the folder that matches {result.normalized_query}."
            )
    else:
        st.session_state["vin_open_vin"] = ""
        st.session_state["vin_search_matches"] = result.matches
    st.rerun()


def _render_matches(matches: list[str]) -> None:
    st.markdown(
        section_title("Matching VINs", "Pick a folder. The search matched more than one VIN."),
        unsafe_allow_html=True,
    )
    for vin in matches:
        if st.button(vin, key=f"vin_match_{vin}", use_container_width=True):
            st.session_state["vin_open_vin"] = vin
            st.session_state["vin_search_matches"] = []
            st.session_state["vin_search_note"] = ""
            st.session_state.pop("vin_export_pdf", None)
            st.rerun()


def _render_folder(store: SupabaseVinDocumentStore, vin: str) -> None:
    if st.button("Back to search"):
        st.session_state["vin_open_vin"] = ""
        st.session_state["vin_search_matches"] = []
        st.session_state.pop("vin_export_pdf", None)
        st.rerun()

    try:
        documents = store.list_for_vin(vin)
    except Exception as exc:
        st.error(_storage_message(exc))
        if _needs_setup(exc):
            _show_sql()
        return

    flash = st.session_state.pop("vin_upload_flash", None)
    if flash:
        if flash.get("saved"):
            st.success(f"Added {flash['saved']} file(s) to {vin}.")
        for message in flash.get("errors") or []:
            st.error(message)

    st.subheader(vin)
    count = len(documents)
    st.caption(f"{count} file(s) in this folder." if count else "No files for this VIN yet.")

    if documents:
        st.markdown(
            section_title(
                "Files",
                "Check the files to include, then export one PDF of only those files.",
            ),
            unsafe_allow_html=True,
        )
        for document in documents:
            _render_file(store, document)
        _render_export(store, vin, documents)

    st.markdown(
        section_title(
            "Add files",
            "Every file in this upload uses the same repair order date and repair order number. Both are required. Upload a different repair order separately.",
        ),
        unsafe_allow_html=True,
    )
    _render_upload(store, vin)


def _render_file(store: SupabaseVinDocumentStore, document: VinDocument) -> None:
    st.divider()
    select_col, name_col, date_col, ro_col, action_col = st.columns([1.1, 3.2, 1.5, 1.4, 1.6])
    with select_col:
        st.checkbox("Include", key=f"vin_sel_{document.id}")
    with name_col:
        st.write(document.original_filename)
        st.caption(f"{_size_label(document.byte_size)} · uploaded {document.uploaded_at:%m/%d/%Y}")
    with date_col:
        st.caption("Repair order date")
        st.write(document.repair_order_date.strftime("%m/%d/%Y"))
    with ro_col:
        st.caption("RO number")
        st.write(document.repair_order_number or "—")
    with action_col:
        if st.button("View / download", key=f"vin_view_{document.id}"):
            try:
                payload = store.download(document.storage_path)
            except Exception as exc:
                st.error(_storage_message(exc))
            else:
                st.session_state["vin_loaded"] = {
                    "id": document.id,
                    "data": payload,
                }
    loaded = st.session_state.get("vin_loaded") or {}
    if loaded.get("id") == document.id and loaded.get("data"):
        st.download_button(
            "Save file",
            data=loaded["data"],
            file_name=document.original_filename,
            mime=document.content_type or "application/octet-stream",
            key=f"vin_save_{document.id}",
        )
        _open_in_new_tab(store, document)
        _preview(document, loaded["data"])


def _render_export(store: SupabaseVinDocumentStore, vin: str, documents: list[VinDocument]) -> None:
    selected_ids = [
        document.id
        for document in documents
        if st.session_state.get(f"vin_sel_{document.id}")
    ]
    selected = documents_for_export(documents, selected_ids)
    if st.button("Export to PDF", type="primary"):
        if not selected:
            st.error("Select at least one file.")
        else:
            with st.spinner("Building PDF..."):
                try:
                    items = [
                        ExportItem(
                            document.original_filename,
                            document.content_type,
                            store.download(document.storage_path),
                        )
                        for document in selected
                    ]
                    st.session_state["vin_export_pdf"] = export_selected_to_pdf(items)
                    st.session_state["vin_export_vin"] = vin
                except PdfExportError as exc:
                    st.error(str(exc))
                except Exception as exc:
                    st.error(_storage_message(exc))
    if st.session_state.get("vin_export_vin") == vin and st.session_state.get("vin_export_pdf"):
        st.download_button(
            "Download PDF",
            data=st.session_state["vin_export_pdf"],
            file_name=f"{vin}-documents.pdf",
            mime="application/pdf",
            key="vin_export_download",
        )
        st.caption("This file is the last export. Check a different set and click Export to PDF to rebuild it.")


def _render_upload(store: SupabaseVinDocumentStore, vin: str) -> None:
    with st.form(f"vin_upload_{vin}", clear_on_submit=True):
        uploads = st.file_uploader(
            "Files",
            type=["pdf", "xlsx", "xlsm", "jpg", "jpeg", "heic", "heif"],
            accept_multiple_files=True,
            help="PDF, Excel (.xlsx), JPEG, or HEIC. Up to 50 MB each.",
        )
        repair_order_date = st.date_input(
            "Repair order date",
            value=None,
            format="MM/DD/YYYY",
            help="Required. The file is kept until 24 months after this date, not the upload date.",
        )
        repair_order_number = st.text_input(
            "Repair order number",
            help="Required. Files are not saved without it.",
        )
        submitted = st.form_submit_button("Add files", type="primary")
    if not submitted:
        return
    problems: list[str] = []
    if not uploads:
        problems.append("Choose at least one file.")
    if repair_order_date is None:
        problems.append("Repair order date is required.")
    vin_error = validate_upload_vin(vin)
    if vin_error:
        problems.append(vin_error)
    try:
        cleaned_ro = clean_repair_order_number(repair_order_number)
    except VinDocumentError as exc:
        cleaned_ro = ""
        problems.append(str(exc))
    if problems:
        for message in problems:
            st.error(message)
        return
    saved = 0
    errors: list[str] = []
    for upload in uploads:
        try:
            store.upload(
                vin=vin,
                filename=upload.name,
                data=upload.getvalue(),
                repair_order_date=repair_order_date,
                repair_order_number=cleaned_ro,
            )
            saved += 1
        except VinDocumentError as exc:
            errors.append(f"{upload.name}: {exc}")
        except Exception as exc:
            errors.append(f"{upload.name}: {_storage_message(exc)}")
    st.session_state["vin_upload_flash"] = {"saved": saved, "errors": errors}
    st.rerun()


def _open_in_new_tab(store: SupabaseVinDocumentStore, document: VinDocument) -> None:
    """Link to the original file. A new tab is a normal navigation, not an embedded PDF."""
    signer = getattr(store, "signed_download_url", None)
    if signer is None:
        return
    try:
        url = signer(document.storage_path)
    except Exception:
        return
    if not url:
        return
    safe_url = escape(str(url), quote=True)
    st.markdown(
        f'<a href="{safe_url}" target="_blank" rel="noopener noreferrer">Open in new tab</a>',
        unsafe_allow_html=True,
    )
    minutes = max(SIGNED_URL_SECONDS // 60, 1)
    st.caption(f"This link expires in {minutes} minutes.")


def _preview(document: VinDocument, data: bytes) -> None:
    """Show a preview beside the download button. PDFs are page images, never an iframe."""
    content_type = (document.content_type or "").lower()
    name = (document.original_filename or "").lower()
    if content_type == "application/pdf" or name.endswith(".pdf"):
        _pdf_preview(document.id, data)
        return
    if content_type in {"image/jpeg", "image/jpg", "image/png"} or name.endswith(
        (".jpg", ".jpeg", ".png")
    ):
        st.image(data)
        return
    if content_type in {"image/heic", "image/heif"} or name.endswith((".heic", ".heif")):
        try:
            st.image(heic_to_jpeg(data))
        except Exception:
            st.caption(
                "This HEIC file cannot be previewed here. Save file downloads the original. "
                "Export to PDF still converts it when the file is checked."
            )
            return
        st.caption("Preview is a JPEG conversion. Save file downloads the original HEIC.")
        return
    if "spreadsheet" in content_type or "excel" in content_type or name.endswith(
        (".xlsx", ".xlsm")
    ):
        _excel_preview(data)


def _pdf_preview(document_id: str, data: bytes) -> None:
    key = f"vin_pdf_preview_{document_id}"
    cached = st.session_state.get(key)
    if not isinstance(cached, dict) or cached.get("size") != len(data):
        try:
            images, total = pdf_preview_pages(data, PDF_PREVIEW_PAGE_LIMIT)
        except PdfExportError as exc:
            cached = {"images": [], "note": str(exc), "size": len(data)}
        else:
            note = ""
            if not images:
                note = "This PDF has no pages to preview. Save file downloads the original."
            elif total > len(images):
                note = (
                    f"Showing the first {len(images)} of {total} pages. "
                    "Save file downloads the full PDF."
                )
            cached = {"images": images, "note": note, "size": len(data)}
        st.session_state[key] = cached
    for index, image in enumerate(cached["images"], start=1):
        st.image(image, caption=f"Page {index}")
    if cached["note"]:
        st.caption(cached["note"])


def _excel_preview(data: bytes) -> None:
    try:
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=False)
    except Exception:
        st.caption("This workbook could not be previewed. Save file downloads the original.")
        return
    try:
        for sheet in workbook.worksheets:
            st.markdown(f"**{sheet.title}**")
            rows = []
            for index, row in enumerate(sheet.iter_rows(values_only=True)):
                if index >= 20:
                    st.caption("Showing the first 20 rows.")
                    break
                rows.append(["" if cell is None else str(cell) for cell in row[:12]])
            if rows:
                st.table(rows)
            else:
                st.caption("Empty sheet.")
    finally:
        workbook.close()


def _show_sql() -> None:
    sql = vin_documents_sql()
    with st.expander("SQL to run in Supabase"):
        if sql:
            st.code(sql, language="sql")
        else:
            st.write("supabase/vin_documents.sql is missing from this install.")


def _needs_setup(exc: BaseException) -> bool:
    text = str(exc)
    return any(
        token in text
        for token in (
            "PGRST205",
            "Could not find the table",
            "vin_documents",
            "Bucket not found",
            "bucket not found",
            "vin-documents",
        )
    )


def _storage_message(exc: BaseException) -> str:
    text = str(exc or "").strip()
    if _needs_setup(exc):
        return (
            "VIN documents are not set up in Supabase yet. "
            "Open the SQL Editor, run supabase/vin_documents.sql, then refresh this page."
        )
    if len(text) > 400:
        text = text[:400] + "…"
    return f"Could not reach VIN document storage. {text}" if text else "Could not reach VIN document storage."


def _size_label(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"
