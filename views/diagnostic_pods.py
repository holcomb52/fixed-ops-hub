"""Diagnostic pod tracker.

Admins open this from the sidebar. Technicians, advisors, warranty admins, and
the parts manager do not: their page lists are unchanged.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional, Sequence
from zoneinfo import ZoneInfo

import streamlit as st

from lib.diagnostic_pod_store import (
    DEFAULT_PATH,
    DiagnosticPodStore,
    diagnostic_pods_sql,
    load_payroll_advisor_names,
    load_payroll_technician_names,
)
from lib.diagnostic_pods import (
    BULK_LAYOUT_POD,
    BULK_LAYOUT_TECH,
    POD_STATUSES,
    ROLE_ADVISOR,
    ROLE_TECHNICIAN,
    BulkApplyResult,
    DiagnosticPodError,
    PodBoard,
    person_label,
    role_label,
    status_label,
)
from lib.diagnostic_pods_pdf import diagnostic_pods_pdf_filename, generate_diagnostic_pods_pdf
from lib.page_ui import html_text, page_hero, section_title, stat_card


def render(
    store: Optional[DiagnosticPodStore] = None,
    payroll_names: Optional[Sequence[str]] = None,
    advisor_names: Optional[Sequence[str]] = None,
) -> None:
    # Apply queued resets before any widget is created. Assigning a widget key
    # after that widget exists raises StreamlitValueAssignmentNotAllowedError.
    _apply_resets()
    active = store if store is not None else DiagnosticPodStore(path=DEFAULT_PATH, client=_supabase_client())
    loaded = active.load()
    board = loaded.board

    st.markdown(
        page_hero(
            "Diagnostic Pods",
            "See who has each pod, and move pods between technicians and service advisors.",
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

    _render_stat_cards(board)

    # Track the open tab. Without this, every rerun (including leaving a
    # field or saving) snaps the page back to Overview.
    overview_tab, tech_tab, advisor_tab, pod_tab, bulk_tab = st.tabs(
        ["Overview", "Technicians", "Service Advisors", "Pods", "Bulk entry"],
        key="dp_section",
        on_change="rerun",
    )
    with overview_tab:
        _render_overview(board)
    with tech_tab:
        _render_people(active, board, role=ROLE_TECHNICIAN, payroll_names=payroll_names)
    with advisor_tab:
        _render_people(active, board, role=ROLE_ADVISOR, payroll_names=advisor_names)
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


# Add forms. These are assigned back to their defaults, not deleted.
# Deleting the key forgets the server copy only: the browser keeps the typed
# text because Streamlit does not send set_value. Assigning the default before
# the widget renders does send set_value, so the field clears on screen.
# A failed submit never queues these keys, so the typed values stay put.
_FORM_CLEAR_DEFAULTS = {
    "dp_new_tech_name": "",
    "dp_new_advisor_name": "",
    "dp_new_pod_name": "",
    "dp_new_pod_serial": "",
    "dp_new_pod_notes": "",
    "dp_new_pod_status": POD_STATUSES[0],
    "dp_new_pod_techs": (),
    "dp_new_pod_advisors": (),
    "dp_bulk_text": "",
}


def _form_clear_value(key: str):
    value = _FORM_CLEAR_DEFAULTS[key]
    if isinstance(value, tuple):
        return list(value)
    return value


def _apply_resets() -> None:
    pending = list(st.session_state.pop("dp_reset_keys", []) or [])
    for key in pending:
        if key.endswith("*"):
            prefix = key[:-1]
            for existing in list(st.session_state.keys()):
                if str(existing).startswith(prefix):
                    st.session_state.pop(existing, None)
            continue
        if key in _FORM_CLEAR_DEFAULTS:
            st.session_state[key] = _form_clear_value(key)
            continue
        # Edit widgets are dropped so the next render can seed them from the
        # saved record. They are not the empty add-form fields above.
        st.session_state.pop(key, None)


def _if_new(key: str, **params):
    """Initial widget values. Omit them once the key is already in session state."""
    if key in st.session_state:
        return {}
    return params


def _ids_for_names(board: PodBoard, names: Sequence[str], role: str) -> List[str]:
    ids: List[str] = []
    label = role_label(role).lower()
    for name in names:
        person = board.tech_by_name(name)
        if person is None or person.role != role:
            raise DiagnosticPodError(f"{name} is no longer on the {label} list.")
        ids.append(person.id)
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


_OVERVIEW_LABELS = {
    "all": "All pods",
    "assigned": "Assigned",
    "by_tech": "By technician",
    "by_advisor": "By service advisor",
    "unassigned": "Unassigned",
}

_STAT_CARDS = (
    ("Pods", "cyan", "📡", "dp_card_pods", "Pods", None),
    ("Technicians", "violet", "👤", "dp_card_techs", "Technicians", None),
    ("Service advisors", "orange", "🗂️", "dp_card_advisors", "Service Advisors", None),
    ("Assigned", "green", "●", "dp_card_assigned", "Overview", "assigned"),
    ("Unassigned", "amber", "○", "dp_card_unassigned", "Overview", "unassigned"),
)


def _select_card(section: str, overview: Optional[str] = None) -> None:
    """Switch tabs from a card click. Runs before widgets are created."""
    st.session_state["dp_section"] = section
    if overview is not None:
        st.session_state["dp_overview_view"] = overview


def _card_is_active(section: str, overview: Optional[str]) -> bool:
    open_section = st.session_state.get("dp_section") or "Overview"
    open_view = st.session_state.get("dp_overview_view") or "all"
    if overview is not None:
        return open_section == "Overview" and open_view == overview
    return open_section == section


def _render_stat_cards(board: PodBoard) -> None:
    assigned = len(board.pods) - len(board.unassigned_pods())
    values = {
        "Pods": str(len(board.pods)),
        "Technicians": str(len(board.techs_sorted())),
        "Service advisors": str(len(board.advisors_sorted())),
        "Assigned": str(assigned),
        "Unassigned": str(len(board.unassigned_pods())),
    }
    columns = st.columns(5)
    for column, (label, accent, icon, button_key, section, overview) in zip(columns, _STAT_CARDS):
        active = " is-active" if _card_is_active(section, overview) else ""
        card = stat_card(label, values[label], accent, icon)
        with column:
            st.markdown(
                f'<div class="dp-stat-card-marker accent-{html_text(accent)}{active}">{card}</div>',
                unsafe_allow_html=True,
            )
            st.button(
                label,
                key=button_key,
                use_container_width=True,
                help=f"Open {label}",
                on_click=_select_card,
                args=(section, overview),
            )

_PERSON_UI = {
    ROLE_TECHNICIAN: {
        "title": "Technicians",
        "blurb": "These names are only for pod assignments. Payroll teams and pay plans stay as they are.",
        "name_label": "Technician name",
        "add_label": "Add technician",
        "import_empty": "The payroll roster has no technician names to add.",
        "empty": "No technicians yet.",
        "select_label": "Technician",
        "pods_label": "Pods assigned to this technician",
        "save_label": "Save technician",
        "remove_label": "Remove technician",
        "added_label": "technician(s)",
        "name_key": "dp_new_tech_name",
        "add_key": "dp_add_tech",
        "import_key": "dp_import_roster",
        "edit_key": "dp_edit_tech",
        "rename_prefix": "dp_rename_tech_",
        "pods_prefix": "dp_tech_pods_",
        "save_key": "dp_save_tech",
        "ask_remove_key": "dp_ask_remove_tech",
        "confirm_key": "dp_confirm_remove_tech",
        "confirm_btn": "dp_confirm_remove_tech_btn",
        "cancel_btn": "dp_cancel_remove_tech",
    },
    ROLE_ADVISOR: {
        "title": "Service Advisors",
        "blurb": "Advisors can hold diagnostic pods too. Payroll plans and pay stay as they are.",
        "name_label": "Service advisor name",
        "add_label": "Add service advisor",
        "import_empty": "The payroll roster has no service advisor names to add.",
        "empty": "No service advisors yet.",
        "select_label": "Service advisor",
        "pods_label": "Pods assigned to this service advisor",
        "save_label": "Save service advisor",
        "remove_label": "Remove service advisor",
        "added_label": "service advisor(s)",
        "name_key": "dp_new_advisor_name",
        "add_key": "dp_add_advisor",
        "import_key": "dp_import_advisors",
        "edit_key": "dp_edit_advisor",
        "rename_prefix": "dp_rename_advisor_",
        "pods_prefix": "dp_advisor_pods_",
        "save_key": "dp_save_advisor",
        "ask_remove_key": "dp_ask_remove_advisor",
        "confirm_key": "dp_confirm_remove_advisor",
        "confirm_btn": "dp_confirm_remove_advisor_btn",
        "cancel_btn": "dp_cancel_remove_advisor",
    },
}


def _render_overview(board: PodBoard) -> None:
    st.markdown(
        section_title(
            "Who has each pod",
            "Search by pod, serial, technician, or service advisor. One pod can be assigned to several people.",
        ),
        unsafe_allow_html=True,
    )
    exported_at = datetime.now(ZoneInfo("America/New_York"))
    tech_export, advisor_export = st.columns(2)
    with tech_export:
        st.download_button(
            "Export Technicians PDF",
            data=generate_diagnostic_pods_pdf(board, ROLE_TECHNICIAN, generated_at=exported_at),
            file_name=diagnostic_pods_pdf_filename(ROLE_TECHNICIAN, exported_at),
            mime="application/pdf",
            key="dp_export_techs_pdf",
            use_container_width=True,
            help="Technicians A to Z, with each pod name and serial.",
        )
    with advisor_export:
        st.download_button(
            "Export Service Advisors PDF",
            data=generate_diagnostic_pods_pdf(board, ROLE_ADVISOR, generated_at=exported_at),
            file_name=diagnostic_pods_pdf_filename(ROLE_ADVISOR, exported_at),
            mime="application/pdf",
            key="dp_export_advisors_pdf",
            use_container_width=True,
            help="Service advisors A to Z, with each pod name and serial.",
        )
    query = st.text_input(
        "Search pods, technicians, or service advisors",
        key="dp_overview_search",
        placeholder="Pod name, serial, technician, or service advisor",
    )
    filter_col, clear_col = st.columns([4, 1])
    with filter_col:
        mode = st.radio(
            "Show",
            options=["all", "assigned", "by_tech", "by_advisor", "unassigned"],
            format_func=lambda value: _OVERVIEW_LABELS[value],
            horizontal=True,
            key="dp_overview_view",
        )
    with clear_col:
        if mode in ("assigned", "unassigned"):
            st.button(
                "Show all pods",
                key="dp_clear_pod_filter",
                use_container_width=True,
                on_click=_select_card,
                args=("Overview", "all"),
            )
    if mode == "assigned":
        st.caption("Showing pods that have at least one technician or service advisor.")
    elif mode == "unassigned":
        st.caption("Showing pods with nobody assigned.")
    if board.is_empty():
        st.info(
            "No diagnostic pods yet. Add technicians or service advisors, then assign pods, "
            "or paste a list under Bulk entry."
        )
        return

    pod_rows, person_rows = board.overview(query, mode)
    if mode in ("by_tech", "by_advisor"):
        spec = _PERSON_UI[ROLE_TECHNICIAN if mode == "by_tech" else ROLE_ADVISOR]
        singular = "technician" if mode == "by_tech" else "service advisor"
        if not person_rows and not query.strip():
            st.info(f"No {spec['title'].lower()} yet. Add them on the {spec['title']} tab.")
        elif not person_rows:
            st.info(f"No {singular} matches that search.")
        else:
            table = _markdown_table(
                [spec["select_label"], "Pods"],
                [
                    [row.tech.name, ", ".join(row.pod_names) if row.pod_names else "No pod"]
                    for row in person_rows
                ],
            )
            st.markdown(f"**By {singular}**\n\n" + table)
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
        ["Pod", "Status", "Serial", "Technicians", "Service advisors"],
        [
            [
                row.pod.name,
                status_label(row.pod.status),
                row.pod.serial_number or "—",
                ", ".join(row.tech_names) if row.tech_names else "—",
                ", ".join(row.advisor_names) if row.advisor_names else "—",
            ]
            for row in pod_rows
        ],
    )
    label = {
        "unassigned": "Unassigned pods",
        "assigned": "Assigned pods",
    }.get(mode, "All pods")
    st.markdown(f"**{label}**\n\n" + table)
    noted = [row.pod for row in pod_rows if row.pod.notes]
    for pod in noted:
        st.caption(f"{pod.name}: {pod.notes}")


def _render_people(
    store: DiagnosticPodStore,
    board: PodBoard,
    role: str,
    payroll_names: Optional[Sequence[str]],
) -> None:
    spec = _PERSON_UI[role]
    st.markdown(section_title(spec["title"], spec["blurb"]), unsafe_allow_html=True)
    new_name = st.text_input(spec["name_label"], key=spec["name_key"])
    add_col, import_col = st.columns(2)
    with add_col:
        if st.button(spec["add_label"], type="primary", key=spec["add_key"], use_container_width=True):
            try:
                person = board.add_tech(new_name, role=role)
                _commit(store, board, f"Added {person_label(person)}.")
                _queue_reset(spec["name_key"])
                st.rerun()
            except DiagnosticPodError as exc:
                st.error(str(exc))
    with import_col:
        if st.button("Add names from payroll roster", key=spec["import_key"], use_container_width=True):
            _import_roster(store, board, payroll_names, role)

    people = board.people_sorted(role)
    if not people:
        st.info(spec["empty"])
        return

    labels = {person.id: person.name for person in people}
    edit_key = spec["edit_key"]
    if st.session_state.get(edit_key) not in labels:
        st.session_state.pop(edit_key, None)
    person_id = st.selectbox(
        spec["select_label"],
        list(labels),
        format_func=lambda item: labels[item],
        key=edit_key,
    )
    person = board.techs[person_id]
    pods = board.pods_for_tech(person.id)
    st.caption("Pods: " + (", ".join(pod.name for pod in pods) if pods else "none"))
    st.caption(role_label(person.role))

    name_key = f"{spec['rename_prefix']}{person.id}"
    pods_key = f"{spec['pods_prefix']}{person.id}"
    pod_names = [pod.name for pod in board.pods_sorted()]
    current_pods = [pod.name for pod in pods if pod.name in pod_names]
    renamed = st.text_input("Name", key=name_key, **_if_new(name_key, value=person.name))
    chosen_pods = st.multiselect(
        spec["pods_label"],
        pod_names,
        key=pods_key,
        **_if_new(pods_key, default=current_pods),
    )
    if st.button(spec["save_label"], type="primary", key=spec["save_key"]):
        try:
            board.rename_tech(person.id, renamed)
            board.set_tech_pods(person.id, _pod_ids_for_names(board, chosen_pods))
            saved = board.techs[person.id]
            _commit(store, board, f"Saved {person_label(saved)}.")
            _queue_reset(
                name_key,
                pods_key,
                "dp_assign_techs_*",
                "dp_assign_advisors_*",
                "dp_tech_pods_*",
                "dp_advisor_pods_*",
            )
            st.rerun()
        except DiagnosticPodError as exc:
            st.error(str(exc))

    if st.button(spec["remove_label"], key=spec["ask_remove_key"]):
        st.session_state[spec["confirm_key"]] = person.id
        st.rerun()
    if st.session_state.get(spec["confirm_key"]) == person.id:
        st.warning(f"Remove {person.name}? They will be taken off every pod.")
        yes_col, no_col = st.columns(2)
        with yes_col:
            if st.button("Confirm remove", key=spec["confirm_btn"]):
                removed = board.remove_tech(person.id)
                _commit(store, board, f"Removed {person_label(removed)}.")
                st.session_state.pop(spec["confirm_key"], None)
                _queue_reset(
                    edit_key,
                    f"{spec['rename_prefix']}*",
                    f"{spec['pods_prefix']}*",
                    "dp_assign_techs_*",
                    "dp_assign_advisors_*",
                    "dp_new_pod_techs" if role == ROLE_TECHNICIAN else "dp_new_pod_advisors",
                )
                st.rerun()
        with no_col:
            if st.button("Cancel", key=spec["cancel_btn"]):
                st.session_state.pop(spec["confirm_key"], None)
                st.rerun()


def _import_roster(
    store: DiagnosticPodStore,
    board: PodBoard,
    payroll_names: Optional[Sequence[str]],
    role: str,
) -> None:
    spec = _PERSON_UI[role]
    try:
        if payroll_names is not None:
            names = list(payroll_names)
        elif role == ROLE_ADVISOR:
            names = load_payroll_advisor_names()
        else:
            names = load_payroll_technician_names()
    except Exception:
        st.error("Could not read the payroll roster. Type the names on this page instead.")
        return
    if not names:
        st.info(spec["import_empty"])
        return
    added = board.import_people(names, role=role)
    if not added:
        st.info("Everyone on the payroll roster is already on this list.")
        return
    _commit(store, board, f"Added {len(added)} {spec['added_label']} from the payroll roster.")
    st.rerun()


def _render_pods(store: DiagnosticPodStore, board: PodBoard) -> None:
    st.markdown(
        section_title(
            "Add a pod",
            "Leave both people lists empty to keep it unassigned. You can assign several technicians and service advisors to one pod.",
        ),
        unsafe_allow_html=True,
    )
    tech_names = [tech.name for tech in board.techs_sorted()]
    advisor_names = [advisor.name for advisor in board.advisors_sorted()]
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
    people_left, people_right = st.columns(2)
    with people_left:
        chosen = st.multiselect("Assign technicians", tech_names, key="dp_new_pod_techs")
    with people_right:
        chosen_advisors = st.multiselect(
            "Assign service advisors",
            advisor_names,
            key="dp_new_pod_advisors",
        )
    notes = st.text_area("Notes (optional)", key="dp_new_pod_notes", height=80)
    if st.button("Add pod", type="primary", key="dp_add_pod"):
        try:
            pod = board.add_pod(
                name,
                serial_number=serial,
                notes=notes,
                status=status,
                tech_ids=(
                    _ids_for_names(board, chosen, ROLE_TECHNICIAN)
                    + _ids_for_names(board, chosen_advisors, ROLE_ADVISOR)
                ),
            )
            _commit(store, board, f"Added {pod.name}.")
            _queue_reset(
                "dp_new_pod_name",
                "dp_new_pod_serial",
                "dp_new_pod_notes",
                "dp_new_pod_status",
                "dp_new_pod_techs",
                "dp_new_pod_advisors",
                "dp_tech_pods_*",
                "dp_advisor_pods_*",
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
    advisor_key = f"dp_assign_advisors_{pod.id}"
    current_techs = [tech.name for tech in board.people_for_pod(pod.id, ROLE_TECHNICIAN)]
    current_advisors = [advisor.name for advisor in board.people_for_pod(pod.id, ROLE_ADVISOR)]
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
        edited_advisors = st.multiselect(
            "Service advisors on this pod",
            advisor_names,
            key=advisor_key,
            **_if_new(advisor_key, default=current_advisors),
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
                board.set_pod_techs(
                    pod.id,
                    _ids_for_names(board, edited_techs, ROLE_TECHNICIAN)
                    + _ids_for_names(board, edited_advisors, ROLE_ADVISOR),
                )
                saved_name = board.pods[pod.id].name
                people = board.techs_for_pod(pod.id)
                if people:
                    detail = "Assigned to " + ", ".join(person_label(person) for person in people) + "."
                else:
                    detail = "Marked unassigned."
                _commit(store, board, f"Saved {saved_name}. {detail}")
                _queue_reset(
                    name_key,
                    serial_key,
                    notes_key,
                    status_key,
                    assign_key,
                    advisor_key,
                    "dp_tech_pods_*",
                    "dp_advisor_pods_*",
                )
                st.rerun()
            except DiagnosticPodError as exc:
                st.error(str(exc))
    with clear_col:
        if st.button("Mark unassigned", key="dp_unassign_pod", use_container_width=True):
            try:
                board.unassign_pod(pod.id)
                _commit(store, board, f"{pod.name} is unassigned.")
                _queue_reset(assign_key, advisor_key, "dp_tech_pods_*", "dp_advisor_pods_*")
                st.rerun()
            except DiagnosticPodError as exc:
                st.error(str(exc))
    with delete_col:
        if st.button("Delete pod", key="dp_ask_delete_pod", use_container_width=True):
            st.session_state["dp_confirm_delete_pod"] = pod.id
            st.rerun()

    if st.session_state.get("dp_confirm_delete_pod") == pod.id:
        st.warning(f"Delete {pod.name}? This takes it off every technician and service advisor.")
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
                    "dp_assign_advisors_*",
                    "dp_tech_pods_*",
                    "dp_advisor_pods_*",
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
        st.caption("Service advisors are added on the Service Advisors tab, not in this list.")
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
