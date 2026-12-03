"""Create prescriptions, inspect safety results and browse prescription history."""

import pandas as pd
import streamlit as st
from psycopg import errors as pg_errors

from app import session, ui, validation
from medisentinel import constants, db
from ml.score import alert_inputs, predict_risk

conn = session.require_login()
can_write = session.can_write()
context = session.page_context("2_Prescriptions")
patients = {patient["patient_id"]: patient for patient in db.list_patients(conn)}

ui.page_header("Clinical workspace", "Prescriptions",
               "Check new prescriptions against patient records and review saved medication orders.")

tab_names = ["New prescription", "History"] if can_write else ["History"]
if context.get("tab") in tab_names:
    st.session_state["rx_tab"] = context["tab"]
tabs = st.tabs(tab_names, key="rx_tab", on_change="rerun")
history_tab = tabs[-1]


def show_history():
    if context:
        st.session_state["rx_history_patient"] = context.get("patient_id")
        for key in ("rx_history_search", "rx_history_status"):
            st.session_state.pop(key, None)
        st.session_state["rx_history_id"] = context.get("prescription_id")

    with st.container(border=True, key="panel_rx_history"):
        st.subheader("Prescription history")
        search_col, patient_col, status_col = st.columns([1.65, 1.45, .9])
        search = search_col.text_input("Search prescriptions", placeholder="Rx number, prescriber or medicine",
                                       icon=":material/search:", key="rx_history_search")
        patient_id = patient_col.selectbox("Patient", [None, *patients], key="rx_history_patient",
                                           placeholder="All patients",
                                           format_func=lambda value: ui.patient_label(patients[value])
                                           if value in patients else "All patients")
        status = status_col.selectbox("Status", [None, "ACTIVE", "STOPPED"], key="rx_history_status",
                                      placeholder="All statuses",
                                      format_func=lambda value: value.capitalize() if value else "All statuses")
        focused_id = st.session_state.get("rx_linked_id")
        if context:
            focused_id = context.get("prescription_id")
            st.session_state["rx_linked_id"] = focused_id
        recent = db.recent_prescriptions(conn, limit=75, patient_id=patient_id, status=status, search=search)
        if focused_id and all(row["prescription_id"] != focused_id for row in recent):
            recent += db.recent_prescriptions(conn, limit=1, patient_id=patient_id, status=status,
                                               search=search, prescription_id=focused_id)

        if not recent:
            st.info("No prescriptions match these filters.")
            return
        ui.prescription_table(recent, height=min(390, 40 + 36 * len(recent)))
        st.caption("Up to 75 recent matching prescriptions. Use filters to narrow the results.")
        by_id = {row["prescription_id"]: row for row in recent}
        if st.session_state.get("rx_history_id") not in by_id:
            st.session_state["rx_history_id"] = next(iter(by_id))
        rx_id = st.selectbox(
            "Prescription to inspect", list(by_id), key="rx_history_id",
            format_func=lambda value: f"Rx #{value} · {by_id[value]['patient']} · "
                                      f"{by_id[value]['prescribed_date']:%d %b %Y}",
        )
    with st.container(border=True, key="panel_rx_record"):
        st.subheader(f"Prescription #{rx_id}")
        selected = by_id[rx_id]
        st.text(f"{selected['patient']} · {selected['doctor']} · {selected['status'] or 'Status unrecorded'}")
        items, alerts = db.prescription_details(conn, rx_id)
        if items:
            st.dataframe(
                pd.DataFrame(items), hide_index=True, width="stretch", alt="Prescribed medication items",
                column_config={"medication": "Medicine", "dose": "Dose", "frequency": "Frequency",
                               "start_date": st.column_config.DateColumn("Starts", format="DD MMM YYYY"),
                               "end_date": st.column_config.DateColumn("Ends", format="DD MMM YYYY")},
            )
        st.markdown(f"**Recorded alerts ({len(alerts)})**")
        for alert in alerts:
            status = "Overridden" if alert["overridden"] else "Active"
            ui.alert_card(alert, meta=f"Alert #{alert['alert_id']} · {status}")
            if not alert["overridden"]:
                if st.button(f"Review alert #{alert['alert_id']}", key=f"rx_history_alert_{alert['alert_id']}",
                             type="tertiary", icon=":material/arrow_forward:"):
                    session.open_page("3_Alerts", alert_id=alert["alert_id"])
        if not alerts:
            st.caption("No alerts were recorded for this order.")


def show_safety_context(patient_id):
    with st.container(border=True, key="panel_rx_context"):
        st.subheader("Patient safety context")
        profile = db.patient_profile(conn, patient_id) if patient_id is not None else None
        if profile is None:
            st.caption("Select a patient to review their current safety information.")
            return
        st.text(ui.patient_label(profile))
        st.markdown("**Active medicines**")
        ui.chips([f"{med['name']} {med['dose'] or ''}".strip() for med in profile["active_medicines"]],
                 empty="No active medicines")
        st.markdown("**Conditions**")
        ui.chips(profile["conditions"])
        st.markdown("**Allergies**")
        ui.chips([item["substance"] or "Unknown substance" for item in profile["allergies"]],
                 warn=True, empty="No allergies recorded")
        if st.button("Open patient record", icon=":material/person:", key="rx_open_patient"):
            session.open_page("1_Patients", patient_id=patient_id, tab="Patient records")


def show_result(result):
    rx_id, patient_name, alerts = result
    with st.container(border=True, key="panel_rx_result"):
        title, dismiss = st.columns([4, 1], vertical_alignment="center")
        title.subheader(f"Prescription #{rx_id} saved")
        if dismiss.button("Dismiss", key="rx_dismiss_result"):
            st.session_state.pop("rx_result", None)
            st.rerun()
        st.text(patient_name)
        if not alerts:
            st.success("No safety rules triggered for the medicines in this prescription.")
            return
        majors = sum(alert["severity"] == "MAJOR" for alert in alerts)
        st.warning(f"{len(alerts):,} safety alerts recorded, including {majors:,} major. Review before dispensing.")
        inputs = {row["alert_id"]: row for row in alert_inputs(conn, [alert["alert_id"] for alert in alerts])}
        for alert in alerts:
            row = inputs.get(alert["alert_id"])
            score = row["risk_score"] if row else None
            live = False
            if score is None and row:
                try:
                    score = round(predict_risk(row["features"]), 3)
                    live = True
                except (FileNotFoundError, ValueError):
                    pass
            summary, model = st.columns([2, 1], vertical_alignment="center")
            with summary:
                ui.alert_card(alert, meta=f"Alert #{alert['alert_id']}")
                if st.button(f"Review alert #{alert['alert_id']}", key=f"rx_result_alert_{alert['alert_id']}",
                             type="tertiary", icon=":material/arrow_forward:"):
                    session.open_page("3_Alerts", alert_id=alert["alert_id"])
            with model:
                st.caption("Report seriousness model score" + (" · live estimate" if live else ""))
                ui.risk_meter(score)


def create_form():
    doctors = {doctor["doctor_id"]: doctor for doctor in db.list_doctors(conn)}
    medications = {
        med["med_id"]: f"{med['name']} · {med['generic_name'] or 'No generic name'} · #{med['med_id']}"
        for med in db.list_medications(conn)
    }
    if not patients or not doctors or not medications:
        st.warning("Add patient, prescriber and medication records before creating a prescription.")
        return

    if context.get("patient_id") in patients:
        st.session_state["rx_patient"] = context["patient_id"]
        st.session_state.pop("rx_result", None)
    if result := st.session_state.get("rx_result"):
        show_result(result)

    form_col, context_col = st.columns([1.65, 1], gap="medium")
    with form_col:
        with st.container(border=True, key="panel_rx_entry"):
            st.subheader("New medication order")
            patient_col, prescriber_col = st.columns(2)
            patient_id = patient_col.selectbox(
                "Patient", list(patients), index=None, key="rx_patient",
                format_func=lambda value: ui.patient_label(patients[value]), placeholder="Select a patient",
            )
            doctor_id = prescriber_col.selectbox(
                "Prescriber", list(doctors), index=None, placeholder="Select a prescriber",
                format_func=lambda value: f"{doctors[value]['full_name']} · {doctors[value]['specialty'] or 'General'}",
            )
            count = st.number_input("Medication lines", min_value=1, max_value=6, value=1, step=1)
            draft = st.session_state.get("rx_draft", 0)
            with st.container():
                items = []
                for index in range(count):
                    med_col, dose_col, freq_col = st.columns([2, 1, 1.25])
                    item_key = f"{draft}_{index}"
                    med_id = med_col.selectbox(
                        f"Medicine {index + 1}", list(medications), index=None, format_func=medications.get,
                        placeholder="Select medicine", key=f"rx_med_{item_key}",
                    )
                    dose = dose_col.text_input(f"Dose {index + 1}", placeholder="e.g. 5 mg",
                                               key=f"rx_dose_{item_key}", max_chars=40)
                    frequency = freq_col.selectbox(
                        f"Frequency {index + 1}", constants.FREQUENCIES, index=None, key=f"rx_freq_{item_key}",
                        placeholder="Select frequency",
                    )
                    items.append({"med_id": med_id, "dose": dose.strip(), "frequency": frequency})
                submitted = st.button("Check and save", type="primary", icon=":material/verified_user:")
            if submitted:
                errors = validation.validate_items(items)
                if patient_id is None or doctor_id is None:
                    errors.insert(0, "Select a patient and a prescriber.")
                if errors:
                    for error in errors:
                        st.error(error)
                else:
                    try:
                        rx_id, alerts = db.create_prescription(conn, patient_id, doctor_id, items)
                    except pg_errors.UniqueViolation:
                        st.error("This medicine is already on the prescription.")
                    except pg_errors.InsufficientPrivilege:
                        st.error("Your role does not have permission to create prescriptions.")
                    else:
                        st.session_state["rx_result"] = (rx_id, patients[patient_id]["full_name"], alerts)
                        st.session_state["rx_draft"] = draft + 1
                        st.rerun()

    with context_col:
        with st.container(border=True, key="panel_rx_preview"):
            st.subheader("Safety preview")
            chosen = [item["med_id"] for item in items if item["med_id"] is not None]
            if patient_id is None or not chosen:
                st.caption("Select a patient and at least one medicine to preview safety alerts.")
            else:
                preview = db.preview_conflicts(conn, patient_id, chosen)
                if preview:
                    rank = {severity: index for index, severity in enumerate(ui.SEVERITY_STYLE)}
                    for alert in sorted(preview, key=lambda row: rank.get(row["severity"], len(rank))):
                        ui.alert_card(alert)
                else:
                    st.success("No matching rules in this preview.")
                st.caption("The database checks again when you save.")
        show_safety_context(patient_id)


if can_write and tabs[0].open:
    with tabs[0]:
        create_form()
if history_tab.open:
    with history_tab:
        show_history()
