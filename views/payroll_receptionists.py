import streamlit as st
import pandas as pd

from lib.page_ui import stat_card, status_banner
from lib.receptionist_payroll_calc import (
    CSI_TIER_KEYS,
    CSI_TIER_NONE,
    DEFAULT_WARRANTY_BONUS,
    RECALL_PULSE_STRETCH_BONUS,
    RECEPTIONIST_CSI_TIER_OPTIONS,
    TIRE_PAY_RATE,
    calculate_receptionist_payroll,
    describe_declined_services_pay,
    describe_recall_pulse_appointment_pay,
    flat_addon_checkbox_label,
)
from lib.receptionist_payroll_export_data import build_receptionist_payroll_snapshot
from lib.receptionist_payroll_parser import parse_cashiers_report
from lib.receptionist_payroll_pdf_export import generate_receptionist_payroll_pdf
from lib.receptionist_payroll_storage import save_receptionist_payroll_run
from lib.receptionist_roster import (
    add_employee,
    build_receptionist_full_name,
    clone_roster,
    flatten_roster,
    format_receptionist_display_name,
    remove_employee,
    reset_roster,
    save_roster,
    update_employee,
)
from views.receptionist_payroll_helpers import (
    all_receptionists_synced,
    apply_cashiers_report_to_session,
    apply_receptionist_value_store,
    apply_roster_to_session,
    capture_open_receptionist_inputs,
    capture_receptionist_values,
    init_receptionist_payroll_session,
    persist_appointments_change,
    persist_receptionist_changes,
    rec_key,
    refresh_receptionist_value_store,
    section_open_key,
    section_toggle_key,
    sync_all_appointment_rates_to_roster,
    sync_receptionist,
    toggle_receptionist_section,
    _appointment_rate_text_key,
    _appointments_text_key,
    _read_appointment_rate,
    _tires_text_key,
)
from views.payroll_helpers import render_payroll_sync_error, render_roster_sync_error


def _money(v: float) -> str:
    return f"${v:,.2f}"


def _apply_roster_change(mutator):
    rows = flatten_roster(st.session_state.receptionist_roster)
    values = capture_receptionist_values(rows)
    roster = clone_roster(st.session_state.receptionist_roster)
    ok, message = mutator(roster)
    if not ok:
        st.warning(message)
        return
    save_roster(roster)
    apply_roster_to_session(roster, values)
    st.success(message)
    st.rerun()


def _render_roster_manager():
    with st.expander("👥 Manage receptionist roster", expanded=False):
        render_roster_sync_error("_receptionist_roster_sync_error")
        st.caption("Add, edit, or remove receptionists. Set $/appointment in Edit or in each person's pay section.")

        for row in flatten_roster(st.session_state.receptionist_roster):
            display_name = format_receptionist_display_name(row)
            c1, c2, c3 = st.columns([2, 2.2, 0.8])
            with c1:
                st.write(display_name)
                if row.has_warranty_bonus:
                    st.caption(f"Warranty bonus eligible · {_money(row.warranty_bonus_amount)}")
                if row.has_csi_bonus:
                    st.caption("CSI bonus eligible · $1,000 / $500")
                if row.has_recall_pulse_plan:
                    st.caption("RecallPulse tiered appt bonus · $500 stretch")
                if float(row.flat_addon_amount or 0) > 0:
                    st.caption(flat_addon_checkbox_label(row.flat_addon_amount))
            with c2:
                codes = ", ".join(row.taker_codes) if row.taker_codes else "—"
                if row.has_recall_pulse_plan:
                    st.caption(f"Tiered recall bonus · Codes: {codes}")
                else:
                    rate = float(row.appointment_rate or 0)
                    st.caption(f"${rate:.2f}/appt · Codes: {codes}")
            with c3:
                with st.popover("Edit", use_container_width=True):
                    new_name = st.text_input("First name", value=row.name.split()[0], key=f"rec_edit_name_{row.name}")
                    new_last = st.text_input(
                        "Last name (for CASHIERS match)",
                        value=row.last_name.title() if row.last_name else "",
                        key=f"rec_edit_last_{row.name}",
                    )
                    new_rate = st.number_input(
                        "$ per appointment set",
                        min_value=0.0,
                        step=0.5,
                        value=float(row.appointment_rate or 0),
                        key=f"rec_edit_rate_{row.name}",
                        help="Dollars paid for each appointment this receptionist sets.",
                    )
                    new_codes = st.text_input(
                        "Taker codes (comma-separated)",
                        value=", ".join(row.taker_codes),
                        key=f"rec_edit_codes_{row.name}",
                    )
                    warranty_eligible = st.checkbox(
                        "Extended warranty schedule bonus",
                        value=row.has_warranty_bonus,
                        key=f"rec_edit_warranty_{row.name}",
                    )
                    warranty_amount = st.number_input(
                        "Warranty bonus amount ($)",
                        min_value=0.0,
                        step=1.0,
                        value=float(row.warranty_bonus_amount or DEFAULT_WARRANTY_BONUS),
                        key=f"rec_edit_warranty_amt_{row.name}",
                    )
                    csi_eligible = st.checkbox(
                        "CSI bonus eligible",
                        value=row.has_csi_bonus,
                        key=f"rec_edit_csi_{row.name}",
                        help="Shows CSI tier toggles on payroll ($1,000 at/above national avg, $500 between national and business center avg).",
                    )
                    if st.button("Save changes", key=f"rec_save_{row.name}", use_container_width=True):
                        codes = [c.strip() for c in new_codes.split(",") if c.strip()]
                        full_name = build_receptionist_full_name(new_name, new_last)
                        _apply_roster_change(
                            lambda r, n=row.name, fn=full_name: (
                                update_employee(
                                    r,
                                    n,
                                    new_name=fn,
                                    last_name=new_last,
                                    appointment_rate=new_rate,
                                    taker_codes=codes,
                                    has_warranty_bonus=warranty_eligible,
                                    warranty_bonus_amount=warranty_amount,
                                    has_csi_bonus=csi_eligible,
                                )
                            )
                        )
                if st.button("Remove", key=f"rec_rm_{row.name}", use_container_width=True):
                    _apply_roster_change(lambda r, n=row.name: remove_employee(r, n))

        st.markdown("**Add receptionist**")
        c1, c2, c3, c4, c5 = st.columns([1.5, 1.2, 1, 1.5, 0.8])
        with c1:
            new_name = st.text_input("First name", key="rec_add_name", placeholder="Megan")
        with c2:
            new_last = st.text_input("Last name", key="rec_add_last", placeholder="Schneider")
        with c3:
            new_rate = st.number_input("$ / appt", min_value=0.0, step=0.5, value=2.0, key="rec_add_rate")
        with c4:
            new_codes = st.text_input("Taker codes", key="rec_add_codes", placeholder="22SMITHJ")
        with c5:
            if st.button("Add", key="rec_add_btn", use_container_width=True):
                codes = [c.strip() for c in new_codes.split(",") if c.strip()]
                full_name = build_receptionist_full_name(new_name, new_last)
                _apply_roster_change(
                    lambda r: add_employee(
                        r,
                        full_name or new_name,
                        last_name=new_last,
                        taker_codes=codes,
                        appointment_rate=new_rate,
                    )
                )

        if st.button("Reset roster to defaults", key="rec_reset_roster"):
            values = capture_receptionist_values(flatten_roster(st.session_state.receptionist_roster))
            apply_roster_to_session(reset_roster(), values)
            st.success("Roster reset.")
            st.rerun()


def _csi_label(tier_key: str) -> str:
    label, amount = RECEPTIONIST_CSI_TIER_OPTIONS.get(tier_key, RECEPTIONIST_CSI_TIER_OPTIONS[CSI_TIER_NONE])
    if amount:
        return f"{label} · {_money(amount)}"
    return label


def _live_receptionist_payroll():
    capture_open_receptionist_inputs()
    refresh_receptionist_value_store()
    employee_rows = flatten_roster(st.session_state.receptionist_roster)
    synced_employees = all_receptionists_synced()
    employee_results = [calculate_receptionist_payroll(e) for e in synced_employees]
    return employee_rows, synced_employees, employee_results


def _render_receptionist_csi_buttons(row) -> None:
    current = st.session_state.get(rec_key(row.name, "csi_tier"), CSI_TIER_NONE)
    if current not in CSI_TIER_KEYS:
        current = CSI_TIER_NONE

    st.caption("CSI bonus — paid on first payroll of the following month")
    cols = st.columns(len(CSI_TIER_KEYS))
    for col, tier_key in zip(cols, CSI_TIER_KEYS):
        label, amount = RECEPTIONIST_CSI_TIER_OPTIONS[tier_key]
        with col:
            selected = current == tier_key
            if st.button(
                f"{label}\n{_money(amount)}",
                key=f"rec_csi_pick_{row.name}_{tier_key}",
                use_container_width=True,
                type="primary" if selected else "secondary",
            ):
                st.session_state[rec_key(row.name, "csi_tier")] = tier_key
                persist_receptionist_changes(row.name)


def _summary_row(row, synced, result) -> dict:
    appt_plan = (
        "RecallPulse tier (rate on all appts)"
        if row.has_recall_pulse_plan
        else f"${float(synced.appointment_rate or 0):.2f}"
    )
    return {
        "Receptionist": format_receptionist_display_name(row),
        "Appt Plan": appt_plan,
        "Appts": synced.appointments_set,
        "Appt Pay": result.appointment_pay,
        "Declined": result.declined_pay,
        "Stretch": result.stretch_pay,
        "Tires": synced.tires_sold,
        "Tire Pay": result.tire_pay,
        "Warranty": result.warranty_pay,
        "CSI": result.csi_pay,
        "SPIFF": result.spiff_pay,
        "Bonus": result.flat_addon_pay,
        "Total Pay": result.total_pay,
    }


def _render_recall_pulse_plan_panel(row) -> None:
    st.markdown("##### RecallPulse tiered appointment bonus")
    st.caption(
        "Effective 06/26/26 — the highest tier reached sets the rate on **every** appointment "
        "in the pay period: 1–15 @ $3 · 16–25 @ $8 · 26–35 @ $12 · 36+ @ $15. "
        "Example: 45 appts qualifies for Tier 4 → 45 × $15 = $675."
    )
    st.checkbox(
        f"Monthly stretch bonus — {_money(RECALL_PULSE_STRETCH_BONUS)} "
        "(70 recall appointments in the calendar month)",
        key=rec_key(row.name, "stretch_bonus"),
        on_change=persist_receptionist_changes,
        args=(row.name,),
        help="Turn on when Brandy met the monthly stretch target. Paid on the first payroll of the following month.",
    )


def _render_receptionist_section(row) -> None:
    st.caption("Edits apply to the summary chart below as soon as you change a field.")

    if row.has_recall_pulse_plan:
        _render_recall_pulse_plan_panel(row)
    else:
        st.text_input(
            "$ per appointment set",
            key=_appointment_rate_text_key(row.name),
            on_change=persist_receptionist_changes,
            args=(row.name,),
            help="Type the dollars paid per appointment (e.g. 3 or 3.00).",
        )

    c1, c2 = st.columns(2)
    with c1:
        st.text_input(
            "Appointments set",
            key=_appointments_text_key(row.name),
            on_change=persist_appointments_change,
            args=(row.name,),
            help=(
                "Enter RecallPulse appointments. CASHIERS import does not fill this field."
                if row.has_recall_pulse_plan
                else "Auto-filled from CASHIERS .xlsx. Type a new number to keep it if you re-import."
            ),
        )
    with c2:
        st.text_input(
            f"Tires sold (${TIRE_PAY_RATE:.0f} each)",
            key=_tires_text_key(row.name),
            on_change=persist_receptionist_changes,
            args=(row.name,),
            help="Type the number of tires sold this pay period.",
        )

    if row.has_declined_services_plan:
        st.markdown("##### Declined services incentive (RecallPulse)")
        st.caption(
            f"Pay plan addendum — **${float(row.declined_appointment_rate or 6):.0f}** for each "
            "declined-service appointment booked from the RecallPulse declined list. "
            "Regular appointments stay at the rate above and are paid on the next paycheck."
        )
        st.number_input(
            "Declined-service appointments booked",
            min_value=0.0,
            step=1.0,
            key=rec_key(row.name, "declined_appointments_set"),
            on_change=persist_receptionist_changes,
            args=(row.name,),
            help="Count from RecallPulse for this pay period only.",
        )

    if row.has_warranty_bonus:
        st.checkbox(
            f"Extended warranty schedule bonus — {_money(row.warranty_bonus_amount)}",
            key=rec_key(row.name, "warranty_bonus"),
            on_change=persist_receptionist_changes,
            args=(row.name,),
            help="Turn on when this receptionist earned the monthly extended warranty bonus.",
        )

    if float(row.flat_addon_amount or 0) > 0:
        st.checkbox(
            flat_addon_checkbox_label(row.flat_addon_amount),
            key=rec_key(row.name, "flat_addon"),
            on_change=persist_receptionist_changes,
            args=(row.name,),
            help="Turn on to add this amount to this pay period's payroll total. Leave it off and pay stays the same.",
        )

    st.number_input(
        "SPIFF ($)",
        min_value=0.0,
        step=1.0,
        key=rec_key(row.name, "spiff"),
        on_change=persist_receptionist_changes,
        args=(row.name,),
    )

    st.text_area(
        "Notes for payroll clerk",
        key=rec_key(row.name, "notes"),
        on_change=persist_receptionist_changes,
        args=(row.name,),
        placeholder="Optional — prints on the payroll PDF for accounting",
        height=68,
    )

    if row.has_csi_bonus:
        _render_receptionist_csi_buttons(row)

    synced = sync_receptionist(row)
    result = calculate_receptionist_payroll(synced)

    pay_rows = []
    if row.has_recall_pulse_plan:
        pay_rows.append({
            "Pay": "Appointment bonus",
            "Amount": result.appointment_pay,
            "Detail": describe_recall_pulse_appointment_pay(synced.appointments_set),
        })
    else:
        pay_rows.append({
            "Pay": "Appointment pay",
            "Amount": result.appointment_pay,
            "Detail": f"{synced.appointments_set:.0f} appts × {_money(synced.appointment_rate)}",
        })
    if row.has_declined_services_plan:
        pay_rows.append({
            "Pay": "Declined services",
            "Amount": result.declined_pay,
            "Detail": describe_declined_services_pay(
                synced.declined_appointments_set,
                synced.declined_appointment_rate,
            ),
        })
    pay_rows.append({
        "Pay": "Tire pay",
        "Amount": result.tire_pay,
        "Detail": f"{synced.tires_sold:.0f} tires × {_money(TIRE_PAY_RATE)}",
    })
    if row.has_recall_pulse_plan:
        pay_rows.append({
            "Pay": "Stretch bonus",
            "Amount": result.stretch_pay,
            "Detail": "Qualified" if synced.stretch_bonus_qualified else "Toggle off",
        })
    if row.has_warranty_bonus:
        pay_rows.append({
            "Pay": "Warranty bonus",
            "Amount": result.warranty_pay,
            "Detail": "Qualified" if synced.warranty_bonus_qualified else "Toggle off",
        })
    if row.has_csi_bonus:
        pay_rows.append({
            "Pay": "CSI bonus",
            "Amount": result.csi_pay,
            "Detail": _csi_label(synced.csi_tier),
        })
    if float(row.flat_addon_amount or 0) > 0:
        pay_rows.append({
            "Pay": flat_addon_checkbox_label(row.flat_addon_amount),
            "Amount": result.flat_addon_pay,
            "Detail": "Checked" if synced.flat_addon_qualified else "Unchecked",
        })
    pay_rows.extend([
        {"Pay": "SPIFF", "Amount": result.spiff_pay, "Detail": ""},
        {"Pay": "TOTAL", "Amount": result.total_pay, "Detail": ""},
    ])
    st.dataframe(
        pd.DataFrame(pay_rows),
        use_container_width=True,
        hide_index=True,
        column_config={"Amount": st.column_config.NumberColumn(format="$%.2f")},
    )


def render():
    init_receptionist_payroll_session()

    st.markdown(
        '<span class="legend-chip chip-manual">Click a name · enter appts, tires, SPIFF, bonuses</span> '
        '<span class="legend-chip chip-calc">CASHIERS fills appointments except Brandy (RecallPulse) — all counts are editable</span> '
        '<span class="legend-chip chip-live">Summary chart updates on each change</span>',
        unsafe_allow_html=True,
    )

    if st.session_state.get("active_receptionist_run_id"):
        label = "Reopened" if st.session_state.get("receptionist_payroll_completed") else "Editing"
        st.markdown(
            status_banner(
                f"{label} receptionist payroll · {st.session_state.pay_period or '—'} · "
                "Make corrections, export PDF, then check Complete & Save again.",
                "warn" if label == "Reopened" else "success",
            ),
            unsafe_allow_html=True,
        )

    render_payroll_sync_error("_receptionist_payroll_sync_error", table="receptionist_payroll_runs")

    report_file = st.file_uploader(
        "Upload CASHIERS report (.xlsx)",
        type=["xlsx"],
        help="Import from OFFICE SCANNER/CASHIERS .xlsx — fills appointments by last name / taker code.",
    )

    if report_file:
        try:
            from io import BytesIO

            report_file.seek(0)
            report_bytes = report_file.read()
            report_sig = f"{report_file.name}:{len(report_bytes)}"
            if st.session_state.get("cashiers_processed_sig") != report_sig:
                matched = apply_cashiers_report_to_session(
                    parse_cashiers_report(BytesIO(report_bytes))
                )
                st.session_state.cashiers_processed_sig = report_sig
                st.markdown(
                    status_banner(
                        f"✓ Loaded CASHIERS report — matched {matched} receptionists. "
                        "Brandy’s appointments stay on RecallPulse. Typed appointment counts are kept.",
                        "success",
                    ),
                    unsafe_allow_html=True,
                )
                for miss in st.session_state.get("cashiers_unmatched", []):
                    st.warning(
                        f"CASHIERS code **{miss['code']}** ({miss['label']}) has "
                        f"**{miss['appointments']:.0f}** appointments but is not on the roster. "
                        "Add them under Manage team roster with that taker code, then re-upload."
                    )
            else:
                st.session_state.receptionist_report_loaded = True
        except Exception as exc:
            st.markdown(status_banner(f"Report import failed: {exc}", "warn"), unsafe_allow_html=True)

    if not st.session_state.receptionist_report_loaded:
        st.info("Upload CASHIERS .xlsx to auto-fill appointments set.")

    _render_roster_manager()
    st.markdown("---")
    st.caption("Click a receptionist's name to open their pay details.")

    employee_rows = flatten_roster(st.session_state.receptionist_roster)
    apply_receptionist_value_store()

    employee_names = [row.name for row in employee_rows]
    for row in employee_rows:
        open_key = section_open_key(row.name)
        is_open = bool(st.session_state.get(open_key, False))
        synced = next(s for s in all_receptionists_synced() if s.name == row.name)
        result = calculate_receptionist_payroll(synced)
        arrow = "▼" if is_open else "▶"
        display_rate = (
            "Tiered recall bonus"
            if row.has_recall_pulse_plan
            else f"{_money(float(synced.appointment_rate or row.appointment_rate or 0))}/appt"
        )
        button_label = (
            f"{arrow}  {format_receptionist_display_name(row)}  ·  {display_rate}  ·  "
            f"Total {_money(result.total_pay)}"
        )
        if st.button(
            button_label,
            key=section_toggle_key(row.name),
            use_container_width=True,
            type="primary" if is_open else "secondary",
        ):
            toggle_receptionist_section(row.name, employee_names)

        is_open = bool(st.session_state.get(open_key, False))
        if is_open:
            _render_receptionist_section(row)

    employee_rows, synced_employees, employee_results = _live_receptionist_payroll()
    summary_rows = [
        _summary_row(row, synced_employees[i], employee_results[i])
        for i, row in enumerate(employee_rows)
    ]
    grand_total = sum(r["Total Pay"] for r in summary_rows)

    st.markdown("---")
    st.markdown("##### Receptionist payroll summary")
    st.dataframe(
        pd.DataFrame(summary_rows),
        use_container_width=True,
        hide_index=True,
        column_config={
            "Appts": st.column_config.NumberColumn(format="%.0f"),
            "Appt Pay": st.column_config.NumberColumn(format="$%.2f"),
            "Stretch": st.column_config.NumberColumn(format="$%.2f"),
            "Tires": st.column_config.NumberColumn(format="%.0f"),
            "Tire Pay": st.column_config.NumberColumn(format="$%.2f"),
            "Warranty": st.column_config.NumberColumn(format="$%.2f"),
            "CSI": st.column_config.NumberColumn(format="$%.2f"),
            "SPIFF": st.column_config.NumberColumn(format="$%.2f"),
            "Bonus": st.column_config.NumberColumn(format="$%.2f"),
            "Total Pay": st.column_config.NumberColumn(format="$%.2f"),
        },
    )

    c1, c2 = st.columns(2)
    with c1:
        st.markdown(
            stat_card("Receptionists", str(len(employee_rows)), "violet", "🧑‍💼"),
            unsafe_allow_html=True,
        )
    with c2:
        st.markdown(stat_card("Total Pay", _money(grand_total), "green", "💰"), unsafe_allow_html=True)

    if employee_rows and st.session_state.get("pay_period"):
        period_slug = (st.session_state.pay_period or "payroll").replace("/", "-")
        capture_open_receptionist_inputs()
        export_synced = all_receptionists_synced()
        export_results = [calculate_receptionist_payroll(e) for e in export_synced]
        export_pdf = generate_receptionist_payroll_pdf(
            build_receptionist_payroll_snapshot(
                export_synced,
                export_results,
                st.session_state.pay_period,
            )
        )
        st.download_button(
            label="📄 Export receptionist payroll PDF for accounting",
            data=export_pdf,
            file_name=f"RECEPTIONIST_PAYROLL_{period_slug}.pdf",
            mime="application/pdf",
            use_container_width=True,
            type="primary",
        )

        st.markdown("---")
        st.markdown("##### ✅ Complete receptionist payroll")
        st.markdown(
            '<div class="glass-panel"><p style="color:#94a3b8;margin:0;">'
            "Saves this pay period to <strong>Reports → Receptionist Payroll</strong>. "
            "Reopen anytime from Reports to fix and resubmit.</p></div>",
            unsafe_allow_html=True,
        )

        if saved_period := st.session_state.pop("_receptionist_payroll_saved_period", None):
            if st.session_state.get("_receptionist_payroll_sync_error"):
                st.error(
                    f"Receptionist payroll for {saved_period} was saved on this session only — "
                    "cloud backup failed. Open Reports after fixing the connection, or save again."
                )
            else:
                st.success(f"Receptionist payroll saved — find it in Reports under {saved_period}")
                st.balloons()

        confirm = st.checkbox(
            "This receptionist payroll is complete and ready to save",
            key="receptionist_payroll_complete_confirm",
            on_change=capture_open_receptionist_inputs,
        )

        if st.button(
            "Complete & Save to Reports",
            type="primary",
            disabled=not confirm,
            use_container_width=True,
        ):
            capture_open_receptionist_inputs()
            refresh_receptionist_value_store()
            for row in employee_rows:
                update_employee(
                    st.session_state.receptionist_roster,
                    row.name,
                    appointment_rate=_read_appointment_rate(row.name, row),
                )
            save_roster(st.session_state.receptionist_roster)
            run_id, sync_error = save_receptionist_payroll_run(
                all_receptionists_synced(),
                st.session_state.pay_period,
                run_id=st.session_state.get("active_receptionist_run_id"),
                status="completed",
            )
            st.session_state.active_receptionist_run_id = run_id
            st.session_state.receptionist_payroll_completed = True
            if sync_error:
                st.session_state["_receptionist_payroll_sync_error"] = sync_error
            else:
                st.session_state.pop("_receptionist_payroll_sync_error", None)
            st.session_state["_receptionist_payroll_saved_period"] = st.session_state.pay_period
            del st.session_state["receptionist_payroll_complete_confirm"]
            st.rerun()

    sync_all_appointment_rates_to_roster()
    capture_open_receptionist_inputs()
