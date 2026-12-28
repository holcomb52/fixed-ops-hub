"""VIN file vault.

Technicians, advisors, and warranty admins land here. Admins and the parts
manager can open it too. Search, Upload, and Library are separate tabs.
Search is first, so it is the tab that opens. The Admin tab is only for the
main admin and the warranty admin. The Report tab is only for the main admin.
"""

from __future__ import annotations

from datetime import date, datetime
from html import escape
from io import BytesIO
from zoneinfo import ZoneInfo

import streamlit as st
from openpyxl import load_workbook

from lib.app_auth import ROLE_ADMIN, ROLE_TECHNICIAN, current_role
from lib.page_ui import html_text, page_hero, section_title
from lib.supabase_client import get_supabase
from lib.vin_document_pdf import (
    PDF_PREVIEW_PAGE_LIMIT,
    EXPORT_TOTAL_LIMIT_BYTES,
    ExportItem,
    PdfExportError,
    export_selected_to_pdf,
    export_too_large_message,
    heic_to_jpeg,
    image_for_preview,
    inline_preview_allowed,
    pdf_preview_pages,
)
from lib.vin_document_store import SIGNED_URL_SECONDS, SupabaseVinDocumentStore
from lib.vin_document_report import (
    NOT_RECORDED_LABEL,
    build_technician_upload_report,
    format_report_range,
    month_to_date_range,
    report_table_rows,
    validate_report_date_range,
)
from lib.vin_document_report_pdf import (
    generate_vin_technician_upload_report_pdf,
    vin_technician_upload_report_pdf_filename,
)
from lib.vin_document_technician_store import (
    MISSING_PODS_MESSAGE,
    SupabaseVinDocumentTechnicianStore,
    diagnostic_pods_sql,
    pods_roster_error_message,
)
from lib.vin_documents import (
    ALL_DOCUMENT_TYPES,
    DOCUMENT_TYPES,
    INLINE_DOWNLOAD_BYTES,
    VinDocument,
    VinDocumentError,
    can_add_vin_document_technician,
    can_view_vin_admin_tab,
    can_view_vin_report_tab,
    clean_document_type,
    clean_repair_order_number,
    alphabetical_technician_names,
    clean_technician_name,
    documents_for_export,
    documents_matching_repair_order,
    export_pdf_filename,
    UPLOAD_EXTENSIONS,
    filter_documents_by_type,
    format_byte_size,
    group_documents_for_library,
    load_upload_technician_names,
    normalize_vin,
    repair_order_matches,
    validate_upload_vin,
    vin_document_technician_sql,
    vin_document_type_sql,
    vin_documents_sql,
)


def get_vin_technician_store():
    """Diagnostic Pods technician roster used by VIN Documents."""
    client = get_supabase()
    if client is None:
        return None
    return SupabaseVinDocumentTechnicianStore(client)


def render() -> None:
    st.markdown(
        page_hero(
            "VIN Documents",
            "Search for a VIN or repair order, upload files and pictures, or open the library.",
            tag="File vault",
            tag_style="live",
        ),
        unsafe_allow_html=True,
    )
    st.caption(_vault_caption(current_role()))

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
    _show_flashes()

    # Search is the first tab, so it is the one open after sign-in.
    tab_labels = ["Search", "Upload", "Library"]
    show_report = can_view_vin_report_tab(current_role())
    show_admin = can_view_vin_admin_tab(current_role())
    if show_report:
        tab_labels.append("Report")
    if show_admin:
        tab_labels.append("Admin")
    open_tab = st.session_state.pop("vin_docs_open_tab", None)
    tab_kwargs = {"default": open_tab} if open_tab in tab_labels else {}
    tabs = st.tabs(tab_labels, **tab_kwargs)
    with tabs[0]:
        _render_search(store)
    with tabs[1]:
        _render_upload_panel(store)
    with tabs[2]:
        _render_library(store)
    next_tab = 3
    if show_report:
        with tabs[next_tab]:
            _render_report(store)
        next_tab += 1
    if show_admin:
        with tabs[next_tab]:
            _render_admin(store)


def _show_flashes() -> None:
    """Upload and delete results sit above the tabs so either tab can leave one."""
    flash = st.session_state.pop("vin_upload_flash", None)
    if flash:
        saved = int(flash.get("saved") or 0)
        if saved:
            vin = flash.get("vin") or ""
            st.success(f"Added {saved} file(s) to {vin}." if vin else f"Added {saved} file(s).")
        for message in flash.get("errors") or []:
            st.error(message)
    deleted_name = st.session_state.pop("vin_delete_flash", None)
    if deleted_name:
        st.success(f"Deleted {deleted_name}.")
    added_tech = st.session_state.pop("vin_add_tech_flash", None)
    if added_tech:
        st.success(f"Added {added_tech}.")


def _render_search(store: SupabaseVinDocumentStore) -> None:
    query = st.text_input(
        "VIN or repair order number",
        key="vin_search_text",
        placeholder="Full or partial VIN, or RO number",
        help=(
            "A VIN search ignores spaces and uppercases letters. "
            "A repair order number matches the full number or part of it."
        ),
    )
    if st.button("Open folder", type="primary", key="vin_open_folder_btn"):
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
        st.info("Enter a VIN or repair order number to open its folder.")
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


def _vault_caption(role: str) -> str:
    text = (
        "PDF, Excel (.xlsx), JPEG, PNG, and HEIC, up to 200 MB each. "
        "Anyone signed in can open any file. "
        "A file is removed automatically 24 months after its repair order date. "
    )
    if role == ROLE_ADMIN:
        return text + "Only an admin can delete a file, and that delete is permanent."
    return text + "There is no delete button."


def _open_query(store: SupabaseVinDocumentStore, query: str) -> None:
    try:
        result = store.search_folders(query)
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
    _close_preview()
    st.session_state.pop("vin_delete_confirm", None)
    st.session_state["vin_ro_query"] = result.repair_order_query
    st.session_state["vin_ro_show_all"] = False
    if result.open_vin:
        st.session_state["vin_open_vin"] = result.open_vin
        st.session_state["vin_search_matches"] = []
        st.session_state["vin_ro_filter"] = result.repair_order_filter or ""
        if result.repair_order_filter:
            st.session_state["vin_search_note"] = (
                f"Opened {result.open_vin}, the folder with a repair order "
                f"matching {result.repair_order_filter}."
            )
        elif (
            result.vin_query_valid
            and not result.start_empty_folder
            and result.open_vin != result.normalized_vin_query
        ):
            st.session_state["vin_search_note"] = (
                f"Opened {result.open_vin}, the folder that matches {result.normalized_vin_query}."
            )
    else:
        st.session_state["vin_open_vin"] = ""
        st.session_state["vin_ro_filter"] = ""
        st.session_state["vin_search_matches"] = [
            {
                "vin": hit.vin,
                "repair_order_numbers": list(hit.repair_order_numbers),
                "matched_by_repair_order": hit.matched_by_repair_order,
            }
            for hit in result.hits
        ]
    st.rerun()


def _render_matches(matches: list) -> None:
    st.markdown(
        section_title(
            "Matching folders",
            "More than one VIN matches this VIN or repair order number. "
            "Each line shows the repair order numbers on that folder.",
        ),
        unsafe_allow_html=True,
    )
    for item in matches:
        if isinstance(item, str):
            vin = item
            numbers: list[str] = []
            by_ro = False
        else:
            vin = str(item.get("vin") or "")
            numbers = [str(number) for number in (item.get("repair_order_numbers") or []) if number]
            by_ro = bool(item.get("matched_by_repair_order"))
        if not vin:
            continue
        ros = ", ".join(numbers) or "No repair order number"
        if st.button(f"{vin}  ·  RO {ros}", key=f"vin_match_{vin}", use_container_width=True):
            st.session_state["vin_open_vin"] = vin
            st.session_state["vin_search_matches"] = []
            st.session_state["vin_search_note"] = ""
            st.session_state.pop("vin_export_pdf", None)
            _close_preview()
            st.session_state.pop("vin_delete_confirm", None)
            st.session_state["vin_ro_show_all"] = False
            query = str(st.session_state.get("vin_ro_query") or "")
            if by_ro and query:
                st.session_state["vin_ro_filter"] = query
                st.session_state["vin_search_note"] = (
                    f"Opened {vin}, the folder with a repair order matching {query}."
                )
            else:
                st.session_state["vin_ro_filter"] = ""
            st.rerun()


def _render_folder(store: SupabaseVinDocumentStore, vin: str) -> None:
    if st.button("Back to search", key="vin_back_to_search"):
        st.session_state["vin_open_vin"] = ""
        st.session_state["vin_search_matches"] = []
        st.session_state["vin_ro_filter"] = ""
        st.session_state["vin_ro_show_all"] = False
        st.session_state["vin_ro_query"] = ""
        st.session_state.pop("vin_export_pdf", None)
        _close_preview()
        st.session_state.pop("vin_delete_confirm", None)
        st.rerun()

    try:
        documents = store.list_for_vin(vin)
    except Exception as exc:
        st.error(_storage_message(exc))
        if _needs_setup(exc):
            _show_sql()
        return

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
        scoped = _render_repair_order_scope(documents)
        if scoped:
            type_filter = st.selectbox(
                "Filter by document type",
                options=(ALL_DOCUMENT_TYPES, *DOCUMENT_TYPES),
                key=f"vin_type_filter_{vin}",
            )
            shown = filter_documents_by_type(scoped, type_filter)
            if type_filter != ALL_DOCUMENT_TYPES:
                st.caption(f"{len(shown)} of {len(scoped)} file(s) are {type_filter}.")
            if not shown:
                st.info(f"No {type_filter} files in this folder.")
            else:
                current_type = None
                highlight_query = _highlight_query()
                for document in shown:
                    if document.document_type != current_type:
                        current_type = document.document_type
                        st.markdown(f"**{html_text(current_type)}**")
                    _render_file(
                        store,
                        document,
                        highlight=bool(
                            highlight_query
                            and repair_order_matches(document.repair_order_number, highlight_query)
                        ),
                    )
            _render_export(store, vin, shown)


def _render_repair_order_scope(documents: list[VinDocument]) -> list[VinDocument]:
    """Limit the folder to the repair order search, with a way back to every file."""
    query = str(st.session_state.get("vin_ro_filter") or "")
    if not query:
        return documents
    if st.session_state.get("vin_ro_show_all"):
        st.caption(
            f"Showing every file for this VIN. "
            f"Files whose repair order number matches {query} are marked."
        )
        if st.button("Show only the matching repair order", key="vin_ro_show_matches_btn"):
            st.session_state["vin_ro_show_all"] = False
            st.rerun()
        return documents
    matched = documents_matching_repair_order(documents, query)
    st.info(f"Showing {len(matched)} file(s) whose repair order number matches {query}.")
    # vin_ro_show_all is a flag, not a widget. A button key with that name
    # crashes, because Streamlit will not let session_state set a button.
    if st.button("Show all files for this VIN", key="vin_ro_show_all_btn"):
        st.session_state["vin_ro_show_all"] = True
        st.rerun()
    return matched


def _highlight_query() -> str:
    if not st.session_state.get("vin_ro_show_all"):
        return ""
    return str(st.session_state.get("vin_ro_filter") or "")


def _close_preview(preview_state: str = "vin_loaded") -> None:
    """Drop the one open preview. The next file to open replaces it."""
    st.session_state.pop(preview_state, None)


def _preview_open(document_id: str, preview_state: str = "vin_loaded") -> bool:
    loaded = st.session_state.get(preview_state) or {}
    return loaded.get("id") == document_id and bool(loaded.get("data"))


def _render_file(
    store: SupabaseVinDocumentStore,
    document: VinDocument,
    *,
    highlight: bool = False,
    key_prefix: str = "vin",
    preview_state: str = "vin_loaded",
    confirm_state: str = "vin_delete_confirm",
    selectable: bool = True,
    show_vin: bool = False,
) -> None:
    st.divider()
    if selectable:
        select_col, name_col, date_col, ro_col, action_col = st.columns([1.1, 3.2, 1.5, 1.4, 1.6])
        with select_col:
            st.checkbox("Include", key=f"{key_prefix}_sel_{document.id}")
    else:
        name_col, date_col, ro_col, action_col = st.columns([3.6, 1.5, 1.6, 1.6])
    with name_col:
        st.markdown(
            f"{html_text(document.original_filename)} "
            f'<span class="badge badge-live" style="text-transform:none;letter-spacing:0;font-size:0.72rem;">'
            f"{html_text(document.document_type)}</span>",
            unsafe_allow_html=True,
        )
        st.caption(f"{format_byte_size(document.byte_size)} · uploaded {document.uploaded_at:%m/%d/%Y}")
        if document.technician_name:
            st.caption(f"Technician {document.technician_name}")
        if show_vin:
            st.caption(f"VIN {document.vin}")
        if highlight:
            st.caption("Matches this repair order search.")
    with date_col:
        st.caption("Repair order date")
        st.write(document.repair_order_date.strftime("%m/%d/%Y"))
    with ro_col:
        st.caption("RO number")
        st.write(document.repair_order_number or "—")
    too_large_for_page = document.byte_size > INLINE_DOWNLOAD_BYTES
    with action_col:
        if too_large_for_page:
            st.caption("Use the link below")
        else:
            open_now = _preview_open(document.id, preview_state)
            if st.button(
                "Hide preview" if open_now else "View / download",
                key=f"{key_prefix}_view_{document.id}",
            ):
                if open_now:
                    _close_preview(preview_state)
                    st.rerun()
                try:
                    payload = store.download(document.storage_path)
                except Exception as exc:
                    st.error(_storage_message(exc))
                else:
                    # One slot per tab. Opening this file closes that tab's other preview.
                    st.session_state[preview_state] = {
                        "id": document.id,
                        "data": payload,
                    }
                    st.rerun()
    if too_large_for_page:
        _open_in_new_tab(store, document)
        st.caption(
            f"This file is {format_byte_size(document.byte_size)}. "
            "Use Open in new tab to download it. "
            "Files over 25 MB are not loaded into this page."
        )
    elif _preview_open(document.id, preview_state):
        loaded = st.session_state.get(preview_state) or {}
        _render_preview_panel(
            store,
            document,
            loaded["data"],
            key_prefix=key_prefix,
            preview_state=preview_state,
        )
    _render_delete(
        store,
        document,
        key_prefix=key_prefix,
        preview_state=preview_state,
        confirm_state=confirm_state,
    )


def _render_preview_panel(
    store: SupabaseVinDocumentStore,
    document: VinDocument,
    data: bytes,
    *,
    key_prefix: str = "vin",
    preview_state: str = "vin_loaded",
) -> None:
    """Save, signed link, and preview. Close sits at the top and the bottom."""
    if st.button("Close preview", key=f"{key_prefix}_close_top_{document.id}"):
        _close_preview(preview_state)
        st.rerun()
    st.download_button(
        "Save file",
        data=data,
        file_name=document.original_filename,
        mime=document.content_type or "application/octet-stream",
        key=f"{key_prefix}_save_{document.id}",
    )
    _open_in_new_tab(store, document)
    if inline_preview_allowed(
        document.content_type,
        document.original_filename,
        document.byte_size,
    ):
        _preview(document, data, key_prefix=key_prefix)
    else:
        st.caption(
            "This file is too large to preview here. "
            "Save file downloads the original. Open in new tab opens it from storage."
        )
    if st.button("Close preview", key=f"{key_prefix}_close_bottom_{document.id}"):
        _close_preview(preview_state)
        st.rerun()


def _render_delete(
    store: SupabaseVinDocumentStore,
    document: VinDocument,
    *,
    key_prefix: str = "vin",
    preview_state: str = "vin_loaded",
    confirm_state: str = "vin_delete_confirm",
) -> None:
    """Admin only. The store checks the role again before it removes anything."""
    if current_role() != ROLE_ADMIN:
        return
    if st.session_state.get(confirm_state) == document.id:
        st.warning(f"Delete {document.original_filename}? This cannot be undone.")
        if st.button(
            f"Yes, permanently delete {document.original_filename}",
            key=f"{key_prefix}_del_yes_{document.id}",
        ):
            try:
                store.delete(document, role=current_role())
            except VinDocumentError as exc:
                st.error(str(exc))
                return
            except Exception as exc:
                st.error(_storage_message(exc))
                return
            if _preview_open(document.id, preview_state):
                _close_preview(preview_state)
            st.session_state.pop(confirm_state, None)
            st.session_state["vin_delete_flash"] = document.original_filename
            st.rerun()
        if st.button("Cancel", key=f"{key_prefix}_del_cancel_{document.id}"):
            st.session_state.pop(confirm_state, None)
            st.rerun()
        return
    if st.button("Delete", key=f"{key_prefix}_del_{document.id}"):
        st.session_state[confirm_state] = document.id
        st.rerun()


def _render_export(store: SupabaseVinDocumentStore, vin: str, documents: list[VinDocument]) -> None:
    selected_ids = [
        document.id
        for document in documents
        if st.session_state.get(f"vin_sel_{document.id}")
    ]
    selected = documents_for_export(documents, selected_ids)
    selected_bytes = sum(document.byte_size for document in selected)
    if selected and selected_bytes > EXPORT_TOTAL_LIMIT_BYTES:
        st.warning(export_too_large_message(selected_bytes))
    if st.button("Export to PDF", type="primary", key="vin_export_pdf_btn"):
        if not selected:
            st.error("Select at least one file.")
        else:
            total_bytes = sum(document.byte_size for document in selected)
            if total_bytes > EXPORT_TOTAL_LIMIT_BYTES:
                st.error(export_too_large_message(total_bytes))
            else:
                with st.spinner("Building PDF..."):
                    try:
                        st.session_state["vin_export_pdf"] = export_selected_to_pdf(
                            _export_items(store, selected)
                        )
                        st.session_state["vin_export_vin"] = vin
                        st.session_state["vin_export_name"] = export_pdf_filename(vin, selected)
                    except PdfExportError as exc:
                        st.error(str(exc))
                    except Exception as exc:
                        st.error(_storage_message(exc))
    if st.session_state.get("vin_export_vin") == vin and st.session_state.get("vin_export_pdf"):
        st.download_button(
            "Download PDF",
            data=st.session_state["vin_export_pdf"],
            file_name=st.session_state.get("vin_export_name") or f"{vin}-documents.pdf",
            mime="application/pdf",
            key="vin_export_download",
        )
        st.caption("This file is the last export. Check a different set and click Export to PDF to rebuild it.")


def _export_items(store: SupabaseVinDocumentStore, documents: list[VinDocument]):
    """Download one file at a time so a large export does not hold every file at once."""
    for document in documents:
        yield ExportItem(
            document.original_filename,
            document.content_type,
            store.download(document.storage_path),
            document.document_type,
        )


def _technician_upload_required() -> bool:
    return current_role() == ROLE_TECHNICIAN


def _upload_technician_names() -> list[str] | None:
    """Dropdown names, or None after a clear error when the pods roster cannot be read."""
    try:
        return alphabetical_technician_names(load_upload_technician_names())
    except Exception as exc:
        st.error(pods_roster_error_message(exc))
        if _needs_pods_roster_setup(exc):
            _show_pods_roster_sql()
        return None


def _render_upload_panel(store: SupabaseVinDocumentStore) -> None:
    required = (
        "Every file in this upload uses the same VIN, document type, repair order date, and repair order number. All four are required."
    )
    if _technician_upload_required():
        required = (
            "Every file in this upload uses the same VIN, technician, document type, repair order date, and repair order number. All five are required."
        )
    st.markdown(
        section_title(
            "Add files",
            required
            + " Pictures can be JPEG, PNG, or HEIC. Add several at once, then upload a different repair order separately.",
        ),
        unsafe_allow_html=True,
    )
    if _technician_upload_required() and not store_records_technician_name(store):
        st.warning(
            "Technician names are not stored until supabase/vin_documents_technician_name.sql "
            "is run in the Supabase SQL Editor. Uploads still save."
        )
    _render_upload(store)


def store_records_technician_name(store: object) -> bool:
    checker = getattr(store, "technician_column_ready", None)
    if checker is None:
        return True
    try:
        return bool(checker())
    except Exception:
        return True


def _render_upload(store: SupabaseVinDocumentStore) -> None:
    technician_required = _technician_upload_required()
    technician_names: list[str] = []
    if technician_required:
        loaded_names = _upload_technician_names()
        if loaded_names is None:
            return
        technician_names = loaded_names
    with st.form("vin_upload_form", clear_on_submit=True):
        vin = st.text_input(
            "VIN",
            key="vin_upload_vin",
            placeholder="17-character VIN",
            help="Required. Every file in this upload is saved under this VIN.",
        )
        technician_name = None
        if technician_required:
            technician_name = st.selectbox(
                "Technician",
                options=technician_names,
                index=None,
                placeholder="Choose your name",
                key="vin_upload_technician",
                help=(
                    "Required. Names come from Diagnostic Pods technicians, listed A to Z."
                ),
            )
            if not technician_names:
                st.caption("No Diagnostic Pods technicians are on the roster yet.")
        uploads = st.file_uploader(
            "Files or pictures",
            key="vin_upload_files",
            type=list(UPLOAD_EXTENSIONS),
            accept_multiple_files=True,
            help="PDF, Excel (.xlsx), JPEG, PNG, or HEIC. Up to 200 MB each.",
        )
        document_type = st.selectbox(
            "Document type",
            options=DOCUMENT_TYPES,
            index=None,
            placeholder="Choose document type",
            key="vin_upload_document_type",
            help="Required. Every file in this upload is saved as this type. Choose Pictures for photos.",
        )
        repair_order_date = st.date_input(
            "Repair order date",
            value=None,
            format="MM/DD/YYYY",
            key="vin_upload_ro_date",
            help="Required. The file is kept until 24 months after this date, not the upload date.",
        )
        repair_order_number = st.text_input(
            "Repair order number",
            key="vin_upload_ro_number",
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
    try:
        chosen_type = clean_document_type(document_type)
    except VinDocumentError as exc:
        chosen_type = ""
        problems.append(str(exc))
    chosen_tech = None
    if technician_required:
        try:
            chosen_tech = clean_technician_name(
                technician_name,
                required=True,
                allowed=technician_names,
            )
        except VinDocumentError as exc:
            problems.append(str(exc))
    if problems:
        for message in problems:
            st.error(message)
        return
    saved = 0
    errors: list[str] = []
    saved_vin = normalize_vin(vin)
    for upload in uploads:
        try:
            store.upload(
                vin=saved_vin,
                filename=upload.name,
                data=upload.getvalue(),
                repair_order_date=repair_order_date,
                repair_order_number=cleaned_ro,
                document_type=chosen_type,
                technician_name=chosen_tech,
            )
            saved += 1
        except VinDocumentError as exc:
            message = str(exc)
            if message.startswith(upload.name):
                errors.append(message)
            else:
                errors.append(f"{upload.name}: {message}")
        except Exception as exc:
            errors.append(f"{upload.name}: {_storage_message(exc)}")
    st.session_state["vin_upload_flash"] = {"saved": saved, "errors": errors, "vin": saved_vin}
    st.rerun()


def _render_report(store: SupabaseVinDocumentStore) -> None:
    """Technician upload counts. Main admin only."""
    if not can_view_vin_report_tab(current_role()):
        return
    st.markdown(
        section_title(
            "Technician upload report",
            "Each Diagnostic Pods technician and how many VIN Documents files they "
            "uploaded in the selected dates. Dates use Eastern time.",
        ),
        unsafe_allow_html=True,
    )
    default_start, default_end = month_to_date_range()
    start_col, end_col = st.columns(2)
    with start_col:
        start = st.date_input(
            "Start date",
            value=default_start,
            format="MM/DD/YYYY",
            key="vin_report_start",
            help="Uploads on this Eastern calendar date are included.",
        )
    with end_col:
        end = st.date_input(
            "End date",
            value=default_end,
            format="MM/DD/YYYY",
            key="vin_report_end",
            help="Uploads on this Eastern calendar date are included. Use the same day as the start date for a one-day report.",
        )
    range_error = validate_report_date_range(start, end)
    if range_error:
        st.error(range_error)
        return

    if not store_records_technician_name(store):
        st.warning(
            "Technician names are not stored until supabase/vin_documents_technician_name.sql "
            "is run in the Supabase SQL Editor. Uploads in this period are counted as Not recorded."
        )

    roster_names, roster_error = _report_roster_names()
    if roster_error:
        st.error(roster_error)
        if _needs_pods_roster_setup(Exception(roster_error)):
            _show_pods_roster_sql()

    try:
        documents = store.list_all()
    except Exception as exc:
        st.error(_storage_message(exc))
        if _needs_setup(exc):
            _show_sql()
        return

    report = build_technician_upload_report(documents, roster_names, start, end)
    st.caption(
        f"{format_report_range(report.start, report.end)} · "
        f"{report.total} upload(s) in this period."
    )
    rows = report_table_rows(report)
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch")
    else:
        st.info("No Diagnostic Pods technicians are on the roster yet.")
    if report.has_unrecorded:
        st.warning(
            f"{NOT_RECORDED_LABEL}: {report.unrecorded} upload(s) in this period "
            "have no recorded technician name."
        )
    st.caption(f"Total uploads: {report.total}")

    generated_at = datetime.now(ZoneInfo("America/New_York"))
    st.download_button(
        "Export to PDF",
        data=generate_vin_technician_upload_report_pdf(report, generated_at=generated_at),
        file_name=vin_technician_upload_report_pdf_filename(report.start, report.end),
        mime="application/pdf",
        key="vin_report_export_pdf",
        type="primary",
        help="Technician names A to Z, upload counts, and the total for this date range.",
    )


def _report_roster_names() -> tuple[list[str], str | None]:
    """Diagnostic Pods technicians for the report. A failed read still lets counts run."""
    tech_store = get_vin_technician_store()
    if tech_store is None:
        return [], MISSING_PODS_MESSAGE
    try:
        loader = getattr(tech_store, "list_pod_technician_names", None)
        if loader is None:
            names = tech_store.list_names()
        else:
            names = loader()
        return alphabetical_technician_names(names), None
    except Exception as exc:
        return [], pods_roster_error_message(exc)


def _render_admin(store: SupabaseVinDocumentStore) -> None:
    """Who uploaded which VIN Documents file. Admin and warranty admin only."""
    if not can_view_vin_admin_tab(current_role()):
        return
    _render_add_technician()
    st.markdown(
        section_title(
            "Admin",
            "Who uploaded each file. Technician names come from the upload dropdown. "
            "Files saved before a name was recorded show as Not recorded.",
        ),
        unsafe_allow_html=True,
    )
    if not store_records_technician_name(store):
        st.warning(
            "Technician names are not stored until supabase/vin_documents_technician_name.sql "
            "is run in the Supabase SQL Editor."
        )
    try:
        documents = store.list_all()
    except Exception as exc:
        st.error(_storage_message(exc))
        if _needs_setup(exc):
            _show_sql()
        return
    count = len(documents)
    st.caption(f"{count} file(s) in the vault." if count else "No files in the vault yet.")
    if not documents:
        return
    names = sorted(
        {document.technician_name for document in documents if document.technician_name},
        key=str.casefold,
    )
    filter_options = ["All technicians", *names]
    if any(not document.technician_name for document in documents):
        filter_options.append("Not recorded")
    chosen = st.selectbox(
        "Filter by technician",
        options=filter_options,
        key="vin_admin_tech_filter",
    )
    shown = documents
    if chosen == "Not recorded":
        shown = [document for document in documents if not document.technician_name]
    elif chosen != "All technicians":
        shown = [document for document in documents if document.technician_name == chosen]
    st.caption(f"{len(shown)} of {count} file(s).")
    rows = [
        {
            "Technician": document.technician_name or "Not recorded",
            "File": document.original_filename,
            "VIN": document.vin,
            "RO number": document.repair_order_number or "—",
            "Document type": document.document_type,
            "Uploaded": document.uploaded_at.strftime("%m/%d/%Y"),
        }
        for document in shown
    ]
    st.dataframe(rows, hide_index=True, width="stretch")


def _render_add_technician() -> None:
    """Add a Diagnostic Pods technician. Does not change the payroll roster."""
    if not can_add_vin_document_technician(current_role()):
        return
    st.markdown(
        section_title(
            "Add technician",
            "Adds a technician to the Diagnostic Pods roster and the VIN Documents "
            "upload dropdown. This does not add the technician to payroll.",
        ),
        unsafe_allow_html=True,
    )
    tech_store = get_vin_technician_store()
    extra_names: list[str] = []
    table_ready = True
    if tech_store is None:
        table_ready = False
    else:
        try:
            tech_store.list_pod_technician_names()
            extra_loader = getattr(tech_store, "list_extra_names", None)
            if extra_loader is not None:
                try:
                    extra_names = list(extra_loader())
                except Exception:
                    extra_names = []
            ready = getattr(tech_store, "table_ready", None)
            table_ready = True if ready is None else bool(ready())
        except Exception as exc:
            table_ready = False
            st.error(_technician_list_message(exc))
            if _needs_pods_roster_setup(exc):
                _show_pods_roster_sql()
    if not table_ready:
        st.warning(MISSING_PODS_MESSAGE)
        _show_pods_roster_sql()
    elif extra_names:
        st.caption(
            "Also listing names previously added for VIN Documents: " + ", ".join(extra_names)
        )
    if st.session_state.pop("vin_admin_tech_clear", False):
        st.session_state["vin_admin_new_tech_name"] = ""
    st.text_input(
        "Technician name",
        key="vin_admin_new_tech_name",
        placeholder="First and last name",
        help="Required. Extra spaces are removed. Names already on the list are refused.",
    )
    if st.button("Add technician", type="primary", key="vin_admin_add_tech_btn"):
        typed = str(st.session_state.get("vin_admin_new_tech_name") or "")
        if tech_store is None:
            st.error(MISSING_PODS_MESSAGE)
            return
        try:
            existing = _upload_technician_names()
            if existing is None:
                return
            added = tech_store.add(
                typed,
                role=current_role(),
                existing_names=existing,
            )
        except VinDocumentError as exc:
            st.error(str(exc))
            return
        except Exception as exc:
            st.error(_technician_list_message(exc))
            if _needs_pods_roster_setup(exc):
                _show_pods_roster_sql()
            return
        st.session_state["vin_admin_tech_clear"] = True
        st.session_state["vin_add_tech_flash"] = added
        st.session_state["vin_docs_open_tab"] = "Admin"
        st.rerun()


def _technician_list_message(exc: BaseException) -> str:
    if isinstance(exc, VinDocumentError):
        return str(exc)
    text = str(exc or "").strip()
    if _needs_pods_roster_setup(exc):
        return MISSING_PODS_MESSAGE
    if len(text) > 400:
        text = text[:400] + "…"
    return (
        f"Could not save the technician name. {text}"
        if text
        else "Could not save the technician name."
    )


def _needs_pods_roster_setup(exc: BaseException) -> bool:
    text = str(exc or "").lower()
    return any(
        token in text
        for token in (
            "diagnostic_pod_techs",
            "diagnostic_pods",
            "pgrst205",
            "could not find the table",
            "42p01",
        )
    )


def _show_pods_roster_sql() -> None:
    with st.expander("SQL to set up Diagnostic Pods"):
        sql = diagnostic_pods_sql()
        if sql:
            st.code(sql, language="sql")
        else:
            st.write("supabase/diagnostic_pods.sql is missing from this install.")


def _render_library(store: SupabaseVinDocumentStore) -> None:
    st.markdown(
        section_title(
            "Library",
            "Every file already in the vault, newest first. Filter by document type.",
        ),
        unsafe_allow_html=True,
    )
    try:
        documents = store.list_all()
    except Exception as exc:
        st.error(_storage_message(exc))
        if _needs_setup(exc):
            _show_sql()
        return
    count = len(documents)
    st.caption(f"{count} file(s) in the library." if count else "No files in the library yet.")
    if not documents:
        return
    type_filter = st.selectbox(
        "Filter by document type",
        options=(ALL_DOCUMENT_TYPES, *DOCUMENT_TYPES),
        key="vin_lib_type_filter",
    )
    groups = group_documents_for_library(documents, type_filter)
    shown = sum(len(items) for _name, items in groups)
    if type_filter != ALL_DOCUMENT_TYPES:
        st.caption(f"{shown} of {count} file(s) are {type_filter}.")
    if not groups:
        st.info(f"No {type_filter} files in the library.")
        return
    for name, items in groups:
        st.markdown(f"**{html_text(name)}**")
        for document in items:
            _render_file(
                store,
                document,
                key_prefix="vin_lib",
                preview_state="vin_lib_loaded",
                confirm_state="vin_lib_delete_confirm",
                selectable=False,
                show_vin=True,
            )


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


def _preview(document: VinDocument, data: bytes, *, key_prefix: str = "vin") -> None:
    """Show a preview beside the download button. PDFs are page images, never an iframe."""
    content_type = (document.content_type or "").lower()
    name = (document.original_filename or "").lower()
    if content_type == "application/pdf" or name.endswith(".pdf"):
        _pdf_preview(f"{key_prefix}_{document.id}", data)
        return
    if content_type in {"image/jpeg", "image/jpg", "image/png"} or name.endswith(
        (".jpg", ".jpeg", ".png")
    ):
        st.image(image_for_preview(data))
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


def _pdf_preview(cache_id: str, data: bytes) -> None:
    key = f"vin_pdf_preview_{cache_id}"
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
    with st.expander("SQL to run in Supabase"):
        st.markdown(
            "**Document type and 200 MB bucket limit** (`supabase/vin_documents_document_type.sql`). "
            "Run this before rebooting if it is not already applied."
        )
        type_sql = vin_document_type_sql()
        if type_sql:
            st.code(type_sql, language="sql")
        else:
            st.write("supabase/vin_documents_document_type.sql is missing from this install.")
        st.markdown(
            "**Technician name on uploads** (`supabase/vin_documents_technician_name.sql`). "
            "Uploads still save if this has not been run. Names are stored after it is run."
        )
        technician_sql = vin_document_technician_sql()
        if technician_sql:
            st.code(technician_sql, language="sql")
        else:
            st.write("supabase/vin_documents_technician_name.sql is missing from this install.")
        st.markdown(
            "**Diagnostic Pods technicians** (`supabase/diagnostic_pods.sql`). "
            "The upload dropdown lists Diagnostic Pods technicians. "
            "Adding a technician from the Admin tab saves that person on the same roster."
        )
        pods_sql = diagnostic_pods_sql()
        if pods_sql:
            st.code(pods_sql, language="sql")
        else:
            st.write("supabase/diagnostic_pods.sql is missing from this install.")
        st.markdown("**VIN document vault** (`supabase/vin_documents.sql`)")
        sql = vin_documents_sql()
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
    if "technician_name" in text:
        return (
            "VIN documents need the technician name column. "
            "Open the SQL Editor, run supabase/vin_documents_technician_name.sql, then reboot the app."
        )
    if "document_type" in text:
        return (
            "VIN documents need the document type column. "
            "Open the SQL Editor, run supabase/vin_documents_document_type.sql, then reboot the app."
        )
    if _needs_setup(exc):
        return (
            "VIN documents are not set up in Supabase yet. "
            "Open the SQL Editor, run supabase/vin_documents.sql, then refresh this page."
        )
    if len(text) > 400:
        text = text[:400] + "…"
    return f"Could not reach VIN document storage. {text}" if text else "Could not reach VIN document storage."


