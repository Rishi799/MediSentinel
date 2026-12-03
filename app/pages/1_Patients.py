"""Patient search, clinical profiles and registration."""

import datetime

import pandas as pd
import streamlit as st
from psycopg import errors as pg_errors

from app import session, ui, validation
from medisentinel import constants, db

conn = session.require_login()
can_register = session.can_write()
context = session.page_context("1_Patients")

ui.page_header("Clinical workspace", "Patients",
               "Find patient records and review active medicines, conditions, allergies and alerts.")

if flash := st.session_state.pop("patients_flash", None):
    st.success(flash)

tab_names = ["Patient records", "Register patient"] if can_register else ["Patient records"]
if context.get("tab") in tab_names:
    st.session_state["patients_tab"] = context["tab"]
tabs = st.tabs(tab_names, key="patients_tab", on_change="rerun")


def show_profile(patient_id):
    profile = db.patient_profile(conn, patient_id)
    if profile is None:
        st.info("This patient record is no longer available.")
        return

    st.subheader(profile["full_name"])
    gender = constants.GENDERS.get(profile["gender"], "Gender unrecorded")
    dob = profile["date_of_birth"]
    st.caption(f"Patient #{patient_id} · {gender} · {ui.age_of(dob)} years · Born {dob:%d %b %Y}")

    kidney, liver = st.columns(2)
    for col, name, value in (
        (kidney, "Kidney function", profile["renal_function"]),
        (liver, "Liver function", profile["hepatic_function"]),
    ):
        col.markdown(f"**{name}**")
        col.text(value.capitalize() if value else "Unrecorded")

    st.markdown("**Conditions**")
    ui.chips(profile["conditions"])
    st.markdown("**Allergies**")
    ui.chips(
        [f"{a['substance'] or 'Unknown substance'} · {a['reaction']}" if a["reaction"]
         else a["substance"] or "Unknown substance" for a in profile["allergies"]],
        warn=True, empty="No allergies recorded",
    )
    st.markdown("**Active medicines**")
    ui.chips([f"{m['name']} {m['dose'] or ''}".strip() for m in profile["active_medicines"]],
             empty="No active medicines")

    with st.container(horizontal=True, gap="small"):
        if can_register and st.button("New prescription", type="primary", icon=":material/add:"):
            session.open_page("2_Prescriptions", patient_id=patient_id, tab="New prescription")
        if st.button("Prescription history", icon=":material/receipt_long:"):
            session.open_page("2_Prescriptions", patient_id=patient_id, tab="History")

    alerts = db.get_active_alerts(conn, patient_id, limit=3, priority=True)
    st.markdown("**Active safety alerts**")
    if alerts:
        ui.chips(["Major alert needs review" if alerts[0]["severity"] == "MAJOR" else "Active alerts need review"],
                 warn=alerts[0]["severity"] == "MAJOR")
    for alert in alerts:
        ui.alert_card(alert, meta=f"Alert #{alert['alert_id']} · Rx #{alert['prescription_id']}")
    if alerts:
        if st.button("View patient alerts", icon=":material/arrow_forward:", type="tertiary"):
            session.open_page("3_Alerts", patient_id=patient_id)
    else:
        st.caption("No active alerts for this patient.")


if tabs[0].open:
    with tabs[0]:
        all_patients = db.list_patients(conn)
        if "patient_id" in context:
            st.session_state["patient_search"] = ""
            st.session_state["patient_record"] = context["patient_id"]

        directory, details = st.columns([1.07, 1], gap="medium")
        with directory:
            with st.container(border=True, key="panel_patient_directory"):
                st.subheader("Patient directory")
                search = st.text_input("Search patients", placeholder="Search by name or patient number",
                                       icon=":material/search:", key="patient_search").strip().casefold()
                patients = {
                    row["patient_id"]: row for row in all_patients
                    if not search or search in row["full_name"].casefold() or search.lstrip("#") == str(row["patient_id"])
                }
                selected_id = None
                if patients:
                    if st.session_state.get("patient_record") not in patients:
                        st.session_state["patient_record"] = next(iter(patients))
                    selected_id = st.selectbox("Patient record", list(patients), key="patient_record",
                                               format_func=lambda value: ui.patient_label(patients[value]))
                    frame = pd.DataFrame(patients.values())
                    frame["age"] = frame["date_of_birth"].map(ui.age_of)
                    frame["gender"] = frame["gender"].map(constants.GENDERS).fillna("—")
                    st.dataframe(
                        frame, hide_index=True, width="stretch", height=min(420, 40 + 36 * len(frame)),
                        alt="Matching patient records", row_height=36,
                        column_order=["patient_id", "full_name", "age", "gender"],
                        column_config={
                            "patient_id": st.column_config.NumberColumn("Patient #", format="%d", width="small"),
                            "full_name": "Full name", "age": st.column_config.NumberColumn("Age", format="%d"),
                            "gender": "Gender",
                        },
                    )
                    st.caption(f"{len(patients):,} of {len(all_patients):,} patient records")
                else:
                    st.info("No matching patients." if search else "No patients have been registered.")

        with details:
            with st.container(border=True, key="panel_patient_profile"):
                if selected_id is None:
                    st.info("Patient details appear here when a record is selected.")
                else:
                    show_profile(selected_id)

if can_register and tabs[1].open:
    with tabs[1]:
        details, allergy_panel = st.columns([1.48, 1], gap="medium")
        medications = {
            med["med_id"]: f"{med['name']} · {med['generic_name'] or 'No generic name'} · #{med['med_id']}"
            for med in db.list_medications(conn)
        }
        with allergy_panel:
            with st.container(border=True, key="panel_allergy_entry"):
                st.subheader("Medication allergies")
                allergy_ids = st.multiselect("Record allergies", list(medications), format_func=medications.get,
                                             placeholder="Search the medication catalogue")
                allergies = [
                    (med_id, st.text_input(f"Reaction to {medications[med_id].split(' · ')[0]}",
                                           placeholder="For example, rash", key=f"reaction_med_{med_id}").strip())
                    for med_id in allergy_ids
                ]

        with details:
            with st.container(border=True, key="panel_patient_registration"):
                st.subheader("New patient")
                st.caption("Enter the patient’s details and any known safety information.")
                with st.form("patient_registration_form", border=False):
                    full_name = st.text_input("Full name", placeholder="Given and family name", max_chars=100)
                    dob_col, gender_col = st.columns(2)
                    today = datetime.date.today()
                    dob = dob_col.date_input("Date of birth", value=None,
                                             min_value=today - datetime.timedelta(days=120 * 366),
                                             max_value=today, format="DD/MM/YYYY")
                    gender = gender_col.selectbox("Gender", list(constants.GENDERS), index=None,
                                                  format_func=constants.GENDERS.get)
                    renal_col, hepatic_col = st.columns(2)
                    renal = renal_col.selectbox("Kidney function", [None, *constants.ORGAN_FUNCTION],
                                                format_func=lambda value: value.capitalize() if value else "Unrecorded")
                    hepatic = hepatic_col.selectbox("Liver function", [None, *constants.ORGAN_FUNCTION],
                                                    format_func=lambda value: value.capitalize() if value else "Unrecorded")
                    conditions = st.multiselect("Diagnosed conditions", db.list_conditions(conn),
                                                placeholder="Select known conditions")
                    submitted = st.form_submit_button("Register patient", type="primary", icon=":material/person_add:")
                if submitted:
                    errors = validation.validate_name(full_name) + validation.validate_dob(dob)
                    if gender is None:
                        errors.append("Select a gender.")
                    if errors:
                        for error in errors:
                            st.error(error)
                    else:
                        try:
                            patient_id = db.add_patient(conn, full_name.strip(), dob, gender, renal, hepatic,
                                                        conditions=conditions, allergies=allergies)
                        except pg_errors.InsufficientPrivilege:
                            st.error("Your role does not have permission to register patients.")
                        else:
                            st.session_state["patients_flash"] = f"Patient #{patient_id} registered."
                            session.open_page("1_Patients", tab="Patient records", patient_id=patient_id)
