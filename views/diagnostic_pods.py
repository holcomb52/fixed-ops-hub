"""Diagnostic pod tracker.

Admins open this from the sidebar. Technicians, advisors, warranty admins, and
the parts manager do not: their page lists are unchanged.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

import streamlit as st

from lib.diagnostic_pod_store import (
    DEFAULT_PATH,
    DiagnosticPodStore,
    diagnostic_pods_sql,
    load_payroll_technician_names,
)
from lib.diagnostic_pods import (
    BULK_LAYOUT_POD,
    BULK_LAYOUT_TECH,
    POD_STATUSES,
    BulkApplyResult,
    DiagnosticPodError,
    PodBoard,
    status_label,
)
from lib.page_ui import page_hero, section_title, stat_card


def render(
    store: Optional[DiagnosticPodStore] = None,
    payroll_names: Optional[Sequence[str]] = None,
) -> None:
    # Drop widget values from the previous save before any widget is created.
    # Clearing a widget key after that widget exists raises
    # StreamlitValueAssignmentNotAllowedError.
    _apply_resets()
    active = store if store is not None else DiagnosticPodStore(path=DEFAULT_PATH, client=_supabase_client())
    loaded = active.load()
    board = loaded.board

    st.markdown(
        page_hero(
            "Diagnostic Pods",
            "See who has each pod, and move pods between technicians.",
            tag="Shop tools",
            tag_style="live",
        ),
        unsafe_allow_html=True,
    )
    _show_flash()
    if loaded.warning:
        st.warning(loaded.warning)
    elif loaded.source == "supabase":
        st.caption("Saved in Supabase.")
    else:
        st.caption("Saved on this computer. Add Supabase to keep this list after a restart.")
    if loaded.source != "supabase":
        _show_sql(expanded=bool(loaded.warning))

    assigned = len(board.pods) - len(board.unassigned_pods())
    cards = [
        ("Pods", str(len(board.pods)), "cyan", "📡"),
        ("Technicians", str(len(board.techs)), "violet", "👤"),
        ("Assigned", str(assigned), "green", "●"),
        ("Unassigned", str(len(board.unassigned_pods())), "amber", "○"),
    ]
    columns = st.columns(4)
    for column, (label, value, accent, icon) in zip(columns, cards):
        with column:
            st.markdown(stat_card(label, value, accent, icon), unsafe_allow_html=True)

    overview_tab, tech_tab, pod_tab, bulk_tab = st.tabs(
        ["Overview", "Technicians", "Pods", "Bulk entry"]
    )
    with overview_tab:
        _render_overview(board)
    with tech_tab:
        _render_techs(active, board, payroll_names)
    with pod_tab:
        _render_pods(active, board)
    with bulk_tab:
        _render_bulk(active, board)


def _supabase_client():
    from lib.supabase_client import get_supabase

    return get_supabase()


def _show_sql(expanded: bool) -> None:
    with st.expander("SQL to run in Supabase", expanded=expanded):
        sql = diagnostic_pods_sql()
        if sql:
            st.code(sql, language="sql")
        else:
            st.write("supabase/diagnostic_pods.sql is missing from this install.")


def _show_flash() -> None:
    flash = st.session_state.pop("dp_flash", None)
    if not flash:
        return
    message = str(flash.get("message") or "")
    kind = flash.get("kind") or "success"
    if kind == "warning":
        st.warning(message)
    elif kind == "error":
        st.error(message)
    else:
        st.success(message)


def _commit(store: DiagnosticPodStore, board: PodBoard, message: str) -> None:
    warning = store.save(board)
    if warning:
        st.session_state["dp_flash"] = {"kind": "warning", "message": f"{message} {warning}"}
    else:
        st.session_state["dp_flash"] = {"kind": "success", "message": message}


def _queue_reset(*keys: str) -> None:
    pending = [str(item) for item in st.session_state.get("dp_reset_keys") or []]
    for key in keys:
        if key not in pending:
            pending.append(key)
    st.session_state["dp_reset_keys"] = pending


def _apply_resets() -> None:
    pending = list(st.session_state.pop("dp_reset_keys", []) or [])
    for key in pending:
        if key.endswith("*"):
            prefix = key[:-1]
            for existing in list(st.session_state.keys()):
                if str(existing).startswith(prefix):
                    st.session_state.pop(existing, None)
            continue
        st.session_state.pop(key, None)


def _if_new(key: str, **params):
    """Initial widget values. Omit them once the key is already in session state."""
    if key in st.session_state:
        return {}
    return params


def _ids_for_names(board: PodBoard, names: Sequence[str]) -> List[str]:
    ids: List[str] = []
    for name in names:
        tech = board.tech_by_name(name)
        if tech is None:
            raise DiagnosticPodError(f"{name} is no longer on the technician list.")
        ids.append(tech.id)
    return ids


def _pod_ids_for_names(board: PodBoard, names: Sequence[str]) -> List[str]:
    ids: List[str] = []
    for name in names:
        pod = board.pod_by_name(name)
        if pod is None:
            raise DiagnosticPodError(f"{name} is no longer on the pod list.")
        ids.append(pod.id)
    return ids


def _cell(value: object) -> str:
    text = " ".join(str(value or "").split())
    return (text or "—").replace("|", "/")


def _markdown_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    head = "| " + " | ".join(headers) + " |"
    rule = "| " + " | ".join("---" for _ in headers) + " |"
    body = ["| " + " | ".join(_cell(cell) for cell in row) + " |" for row in rows]
    return "\n".join([head, rule, *body])


def _render_overview(board: PodBoard) -> None:
    st.markdown(
        section_title(
            "Who has each pod",
            "Search by pod, serial, or technician. One pod can be assigned to several people.",
        ),
        unsafe_allow_html=True,
    )
    query = st.text_input(
        "Search pods or technicians",
        key="dp_overview_search",
        placeholder="Pod name, serial, or technician",
    )
    mode = st.radio(
        "Show",
        options=["all", "by_tech", "unassigned"],
        format_func=lambda value: {"all": "All pods", "by_tech": "By technician", "unassigned": "Unassigned"}[value],
        horizontal=True,
        key="dp_overview_view",
    )
    if board.is_empty():
        st.info("No diagnostic pods yet. Add technicians, then assign pods, or paste a list under Bulk entry.")
        return

    pod_rows, tech_rows = board.overview(query, mode)
    if mode == "by_tech":
        if not tech_rows and not query.strip():
            st.info("No technicians yet. Add them on the Technicians tab.")
        elif not tech_rows:
            st.info("No technician matches that search.")
        else:
            table = _markdown_table(
                ["Technician", "Pods"],
                [[row.tech.name, ", ".join(row.pod_names) if row.pod_names else "No pod"] for row in tech_rows],
            )
            st.markdown("**By technician**\n\n" + table)
        unassigned = [pod for pod in board.search_pods(query) if not board.techs_for_pod(pod.id)]
        if unassigned:
            extra = _markdown_table(
                ["Unassigned pod", "Status", "Serial"],
                [[pod.name, status_label(pod.status), pod.serial_number or "—"] for pod in unassigned],
            )
            st.markdown("**Pods with nobody assigned**\n\n" + extra)
        return

    if not pod_rows:
        st.info("Nothing matches that search." if query.strip() else "No pods in this view.")
        return
    table = _markdown_table(
        ["Pod", "Status", "Serial", "Technicians"],
        [
            [
                row.pod.name,
                status_label(row.pod.status),
                row.pod.serial_number or "—",
                ", ".join(row.tech_names) if row.tech_names else "Unassigned",
            ]
            for row in pod_rows
        ],
    )
    label = "Unassigned pods" if mode == "unassigned" else "All pods"
    st.markdown(f"**{label}**\n\n" + table)
    noted = [row.pod for row in pod_rows if row.pod.notes]
    for pod in noted:
        st.caption(f"{pod.name}: {pod.notes}")


def _render_techs(
    store: DiagnosticPodStore,
    board: PodBoard,
    payroll_names: Optional[Sequence[str]],
) -> None:
    st.markdown(
        section_title(
            "Technicians",
            "These names are only for pod assignments. Payroll teams and pay plans stay as they are.",
        ),
        unsafe_allow_html=True,
    )
    new_name = st.text_input("Technician name", key="dp_new_tech_name")
    add_col, import_col = st.columns(2)
    with add_col:
        if st.button("Add technician", type="primary", key="dp_add_tech", use_container_width=True):
            try:
                tech = board.add_tech(new_name)
                _commit(store, board, f"Added {tech.name}.")
                _queue_reset("dp_new_tech_name")
                st.rerun()
            except DiagnosticPodError as exc:
                st.error(str(exc))
    with import_col:
        if st.button("Add names from payroll roster", key="dp_import_roster", use_container_width=True):
            _import_roster(store, board, payroll_names)

    if not board.techs:
        st.info("No technicians yet.")
        return

    techs = board.techs_sorted()
    labels = {tech.id: tech.name for tech in techs}
    if st.session_state.get("dp_edit_tech") not in labels:
        st.session_state.pop("dp_edit_tech", None)
    tech_id = st.selectbox(
        "Technician",
        list(labels),
        format_func=lambda item: labels[item],
        key="dp_edit_tech",
    )
    tech = board.techs[tech_id]
    pods = board.pods_for_tech(tech.id)
    st.caption("Pods: " + (", ".join(pod.name for pod in pods) if pods else "none"))

    name_key = f"dp_rename_tech_{tech.id}"
    pods_key = f"dp_tech_pods_{tech.id}"
    pod_names = [pod.name for pod in board.pods_sorted()]
    current_pods = [pod.name for pod in pods if pod.name in pod_names]
    renamed = st.text_input("Name", key=name_key, **_if_new(name_key, value=tech.name))
    chosen_pods = st.multiselect(
        "Pods assigned to this technician",
        pod_names,
        key=pods_key,
        **_if_new(pods_key, default=current_pods),
    )
    if st.button("Save technician", type="primary", key="dp_save_tech"):
        try:
            board.rename_tech(tech.id, renamed)
            board.set_tech_pods(tech.id, _pod_ids_for_names(board, chosen_pods))
            saved = board.techs[tech.id].name
            _commit(store, board, f"Saved {saved}.")
            _queue_reset(name_key, pods_key, "dp_assign_techs_*")
            st.rerun()
        except DiagnosticPodError as exc:
            st.error(str(exc))

    if st.button("Remove technician", key="dp_ask_remove_tech"):
        st.session_state["dp_confirm_remove_tech"] = tech.id
        st.rerun()
    if st.session_state.get("dp_confirm_remove_tech") == tech.id:
        st.warning(f"Remove {tech.name}? They will be taken off every pod.")
        yes_col, no_col = st.columns(2)
        with yes_col:
            if st.button("Confirm remove", key="dp_confirm_remove_tech_btn"):
                removed = board.remove_tech(tech.id)
                _commit(store, board, f"Removed {removed.name}.")
                st.session_state.pop("dp_confirm_remove_tech", None)
                _queue_reset(
                    "dp_edit_tech",
                    "dp_rename_tech_*",
                    "dp_tech_pods_*",
                    "dp_assign_techs_*",
                    "dp_new_pod_techs",
                )
                st.rerun()
        with no_col:
            if st.button("Cancel", key="dp_cancel_remove_tech"):
                st.session_state.pop("dp_confirm_remove_tech", None)
                st.rerun()


def _import_roster(
    store: DiagnosticPodStore,
    board: PodBoard,
    payroll_names: Optional[Sequence[str]],
) -> None:
    try:
        if payroll_names is not None:
            names = list(payroll_names)
        else:
            names = load_payroll_technician_names()
    except Exception:
        st.error("Could not read the payroll roster. Type the names on this page instead.")
        return
    if not names:
        st.info("The payroll roster has no technician names to add.")
        return
    added = board.import_tech_names(names)
    if not added:
        st.info("Everyone on the payroll roster is already on this list.")
        return
    _commit(store, board, f"Added {len(added)} technician(s) from the payroll roster.")
    st.rerun()


def _render_pods(store: DiagnosticPodStore, board: PodBoard) -> None:
    st.markdown(
        section_title(
            "Add a pod",
            "Leave technicians empty to keep it unassigned. You can assign several people to one pod.",
        ),
        unsafe_allow_html=True,
    )
    left, right = st.columns(2)
    with left:
        name = st.text_input("Pod name", key="dp_new_pod_name")
        serial = st.text_input("Serial / device ID (optional)", key="dp_new_pod_serial")
    with right:
        status = st.selectbox(
            "Status",
            POD_STATUSES,
            format_func=status_label,
            key="dp_new_pod_status",
        )
        tech_names = [tech.name for tech in board.techs_sorted()]
        chosen = st.multiselect("Assign technicians", tech_names, key="dp_new_pod_techs")
    notes = st.text_area("Notes (optional)", key="dp_new_pod_notes", height=80)
    if st.button("Add pod", type="primary", key="dp_add_pod"):
        try:
            pod = board.add_pod(
                name,
                serial_number=serial,
                notes=notes,
                status=status,
                tech_ids=_ids_for_names(board, chosen),
            )
            _commit(store, board, f"Added {pod.name}.")
            _queue_reset(
                "dp_new_pod_name",
                "dp_new_pod_serial",
                "dp_new_pod_notes",
                "dp_new_pod_techs",
                "dp_tech_pods_*",
            )
            st.rerun()
        except DiagnosticPodError as exc:
            st.error(str(exc))

    st.markdown(
        section_title(
            "Edit, reassign, or delete",
            "Change the people selected below, then save. Clear the list and save to mark the pod unassigned.",
        ),
        unsafe_allow_html=True,
    )
    if not board.pods:
        st.info("No pods yet.")
        return

    pods = board.pods_sorted()
    labels = {pod.id: pod.name for pod in pods}
    if st.session_state.get("dp_edit_pod") not in labels:
        st.session_state.pop("dp_edit_pod", None)
    pod_id = st.selectbox(
        "Pod",
        list(labels),
        format_func=lambda item: labels[item],
        key="dp_edit_pod",
    )
    pod = board.pods[pod_id]
    name_key = f"dp_edit_name_{pod.id}"
    serial_key = f"dp_edit_serial_{pod.id}"
    notes_key = f"dp_edit_notes_{pod.id}"
    status_key = f"dp_edit_status_{pod.id}"
    assign_key = f"dp_assign_techs_{pod.id}"
    current_techs = [tech.name for tech in board.techs_for_pod(pod.id) if tech.name in tech_names]
    status_index = POD_STATUSES.index(pod.status) if pod.status in POD_STATUSES else 0

    edit_left, edit_right = st.columns(2)
    with edit_left:
        edited_name = st.text_input("Name", key=name_key, **_if_new(name_key, value=pod.name))
        edited_serial = st.text_input(
            "Serial / device ID",
            key=serial_key,
            **_if_new(serial_key, value=pod.serial_number),
        )
    with edit_right:
        edited_status = st.selectbox(
            "Status",
            POD_STATUSES,
            format_func=status_label,
            key=status_key,
            **_if_new(status_key, index=status_index),
        )
        edited_techs = st.multiselect(
            "Technicians on this pod",
            tech_names,
            key=assign_key,
            **_if_new(assign_key, default=current_techs),
        )
    edited_notes = st.text_area("Notes", key=notes_key, height=80, **_if_new(notes_key, value=pod.notes))

    save_col, clear_col, delete_col = st.columns(3)
    with save_col:
        if st.button("Save pod", type="primary", key="dp_save_pod", use_container_width=True):
            try:
                board.update_pod(
                    pod.id,
                    name=edited_name,
                    serial_number=edited_serial,
                    notes=edited_notes,
                    status=edited_status,
                )
                board.set_pod_techs(pod.id, _ids_for_names(board, edited_techs))
                saved_name = board.pods[pod.id].name
                people = board.techs_for_pod(pod.id)
                if people:
                    detail = "Assigned to " + ", ".join(tech.name for tech in people) + "."
                else:
                    detail = "Marked unassigned."
                _commit(store, board, f"Saved {saved_name}. {detail}")
                _queue_reset(name_key, serial_key, notes_key, status_key, assign_key, "dp_tech_pods_*")
                st.rerun()
            except DiagnosticPodError as exc:
                st.error(str(exc))
    with clear_col:
        if st.button("Mark unassigned", key="dp_unassign_pod", use_container_width=True):
            try:
                board.unassign_pod(pod.id)
                _commit(store, board, f"{pod.name} is unassigned.")
                _queue_reset(assign_key, "dp_tech_pods_*")
                st.rerun()
            except DiagnosticPodError as exc:
                st.error(str(exc))
    with delete_col:
        if st.button("Delete pod", key="dp_ask_delete_pod", use_container_width=True):
            st.session_state["dp_confirm_delete_pod"] = pod.id
            st.rerun()

    if st.session_state.get("dp_confirm_delete_pod") == pod.id:
        st.warning(f"Delete {pod.name}? This takes it off every technician.")
        yes_col, no_col = st.columns(2)
        with yes_col:
            if st.button("Confirm delete", key="dp_confirm_delete_pod_btn"):
                removed = board.delete_pod(pod.id)
                _commit(store, board, f"Deleted {removed.name}.")
                st.session_state.pop("dp_confirm_delete_pod", None)
                _queue_reset(
                    "dp_edit_pod",
                    "dp_edit_name_*",
                    "dp_edit_serial_*",
                    "dp_edit_notes_*",
                    "dp_edit_status_*",
                    "dp_assign_techs_*",
                    "dp_tech_pods_*",
                )
                st.rerun()
        with no_col:
            if st.button("Cancel", key="dp_cancel_delete_pod"):
                st.session_state.pop("dp_confirm_delete_pod", None)
                st.rerun()


def _render_bulk(store: DiagnosticPodStore, board: PodBoard) -> None:
    st.markdown(
        section_title(
            "Paste a list",
            "Use this when you already have the names and the pods written down.",
        ),
        unsafe_allow_html=True,
    )
    layout = st.radio(
        "List format",
        options=[BULK_LAYOUT_POD, BULK_LAYOUT_TECH],
        format_func=lambda value: (
            "One pod per line" if value == BULK_LAYOUT_POD else "One technician per line"
        ),
        horizontal=True,
        key="dp_bulk_layout",
    )
    if layout == BULK_LAYOUT_POD:
        st.caption("Pod name | Tech One, Tech Two")
        st.caption("Pod name | serial | Tech One, Tech Two")
        st.caption("A line with no | adds a technician. Lines starting with # are skipped.")
        placeholder = "WiTech 1 | Dale Potts, Gregory Phillips\nWiTech 2 | WT-2044 | Gary Freeze"
    else:
        st.caption("Technician name | Pod name")
        st.caption("Technician name | Pod name | serial")
        st.caption("A line with no | adds a technician. Repeat the pod to put several people on it.")
        placeholder = "Dale Potts | WiTech 1\nGregory Phillips | WiTech 1\nGary Freeze | WiTech 2"
    replace = st.checkbox(
        "Replace assignments for pods named in this list",
        key="dp_bulk_replace",
        help="Pods you do not mention stay as they are. Turn this off to add people without removing the current ones.",
        **_if_new("dp_bulk_replace", value=True),
    )
    text = st.text_area("List", key="dp_bulk_text", height=220, placeholder=placeholder)
    if st.button("Apply list", type="primary", key="dp_bulk_apply"):
        if not str(text or "").strip():
            st.error("Paste at least one pod or technician.")
            return
        result = board.apply_bulk(text, layout=layout, replace_assignments=bool(replace))
        _finish_bulk(store, board, result)


def _finish_bulk(store: DiagnosticPodStore, board: PodBoard, result: BulkApplyResult) -> None:
    changed = bool(result.pods_added or result.techs_added or result.pods_touched)
    message = _bulk_message(result)
    if not changed:
        st.error(message or "Nothing was added.")
        return
    _commit(store, board, message)
    resets = [
        "dp_edit_name_*",
        "dp_edit_serial_*",
        "dp_edit_notes_*",
        "dp_edit_status_*",
        "dp_assign_techs_*",
        "dp_tech_pods_*",
        "dp_rename_tech_*",
    ]
    if not result.errors:
        resets.append("dp_bulk_text")
    _queue_reset(*resets)
    st.rerun()


def _bulk_message(result: BulkApplyResult) -> str:
    parts = []
    if result.pods_added:
        parts.append(f"Added {len(result.pods_added)} pod(s)")
    if result.techs_added:
        parts.append(f"added {len(result.techs_added)} technician(s)")
    if result.pods_touched:
        parts.append(f"updated {len(result.pods_touched)} pod assignment(s)")
    message = ", ".join(parts).capitalize() if parts else "Nothing was added."
    if message and not message.endswith("."):
        message += "."
    if result.errors:
        preview = "; ".join(result.errors[:6])
        extra = f" {len(result.errors) - 6} more." if len(result.errors) > 6 else ""
        message = f"{message} Skipped: {preview}.{extra}".strip()
    return message
