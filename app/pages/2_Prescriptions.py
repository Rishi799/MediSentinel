"""Prescriptions: build a prescription with a live safety preview, then save it through the trigger (Task C4)."""

import pandas as pd
import streamlit as st
from psycopg import errors as pg_errors

from app import session, ui, validation
from medisentinel import constants, db
from ml.score import alert_inputs, predict_risk

conn = session.require_login()
role = session.get_role()

SUBTITLE = {
    "doctor": "Safety problems show up as you choose medicines. The database trigger makes the final check when you save.",
    "pharmacist": "Choose a patient to review prescribed medicines and recorded safety alerts.",
}
ui.page_header("Prescriptions", SUBTITLE.get(role, "Every prescription written by the doctors."), eyebrow="Clinical")

tabs = st.tabs({"doctor": ["New prescription", "History"],
                "pharmacist": ["Medicines to sell", "All prescriptions"]}.get(role, ["History"]))
SEVERITY_RANK = {"MAJOR": 0, "MODERATE": 1, "MINOR": 2}


def show_history(search="", prescription_id=None):
    recent = db.recent_prescriptions(conn, limit=50, search=search, prescription_id=prescription_id)
    if not recent and (search or prescription_id):
        ui.empty_state("file", "No matching prescription", "Check the name or number and try again.")
        return
    if not recent:
        ui.empty_state("file", "No prescriptions yet", "Saved prescriptions appear here.")
        return
    for r in recent:
        r["rx"] = f"RX-{r['prescription_id']:05d}"
        r["date"] = f"{r['prescribed_date']:%d %b %Y}"
        r["alert_pill"] = (ui.neutral_pill(f"{r['alerts']} alert" + ("s" if r["alerts"] != 1 else ""),
                                           "#A94444", "#FCF2F2", "#F2D6D6") if r["alerts"]
                           else ui.neutral_pill("No alert", "#2F7A5E", "#EFF8F4", "#CDE9DD"))
        r["status_pill"] = ui.neutral_pill((r["status"] or "").capitalize())
    ui.table(recent, [("rx", "Prescription", "strong"), ("date", "Date", "num"), ("patient", "Patient", ""),
                      ("doctor", "Doctor", ""), ("medicines", "Medicines", ""), ("alert_pill", "Alerts", "html"),
                      ("status_pill", "Status", "html")])
    st.caption("Latest 50 prescriptions.")


DECISIONS = {"SELL": ("No recorded blocker", "#2F7A5E", "#EFF8F4", "#CDE9DD"),
             "ASK": ("Contact prescriber", "#A94444", "#FCF2F2", "#F2D6D6"),
             "STOP": ("Order not active", "#516174", "#F6F9F8", "#E8EEF3")}


def show_dispense():
    """Pharmacist view: prescribed medicines and recorded safety blockers for one patient."""
    options = {f"{p['full_name']} · #{p['patient_id']}": p["patient_id"] for p in db.list_patients(conn)}
    if not options:
        ui.empty_state("file", "No patients yet", "The administrator registers patients.")
        return
    patient_id = options[st.selectbox("Patient", list(options), help="Click and type a name to search.")]
    profile = db.patient_profile(conn, patient_id)
    rows = db.dispense_list(conn, patient_id)
    st.caption(f"{ui.age_of(profile['date_of_birth'])} years · Allergies: "
               + (", ".join(a["substance"] for a in profile["allergies"]) or "none recorded")
               + " · Conditions: " + (", ".join(profile["conditions"]) or "none recorded"))
    if not rows:
        ui.empty_state("file", "Nothing to sell", "No doctor has written a prescription for this patient.")
        return
    count = {key: sum(r["decision"] == key for r in rows) for key in DECISIONS}
    if count["ASK"]:
        st.warning(f"{count['ASK']} of {len(rows)} medicines have a recorded concern. "
                   "Contact the prescriber before dispensing.", icon=":material/warning:")
    elif count["SELL"]:
        st.info(f"{count['SELL']} of {len(rows)} medicines have no recorded blocker. "
                "Complete the normal pharmacist check before dispensing.")
    else:
        st.info("No active order is ready for review.", icon=":material/info:")
    for r in rows:
        r["rx"] = f"RX-{r['prescription_id']:05d}"
        r["pill"] = ui.neutral_pill(*DECISIONS[r["decision"]])
    ui.table(rows, [("medicine", "Medicine", "strong"), ("dose", "Dose", ""), ("frequency", "Frequency", ""),
                    ("pill", "Recorded status", "html"), ("reason", "Reason", ""), ("rx", "Prescription", ""),
                    ("doctor", "Doctor", "")])
    st.caption("This view checks recorded alerts and linked allergies only. A clear status is not clinical clearance; "
               "the pharmacist makes the final check.")


def show_context(profile):
    ui.label("Already taking · checked for interactions")
    ui.chips([m["name"] for m in profile["active_medicines"]], empty="No active medicines")
    ui.label("Conditions · checked for contraindications")
    ui.chips(profile["conditions"], empty="None recorded")
    ui.label("Allergies")
    ui.chips([a["substance"] for a in profile["allergies"]], warn=True, empty="No known allergies")
    if any(a["med_id"] is None for a in profile["allergies"]):
        st.warning("A free-text allergy is not linked to a medicine. Review it manually before prescribing.")


def empty_items():
    return pd.DataFrame({"Medicine": pd.Series([None], dtype="object"), "Dose": pd.Series([""], dtype="object"),
                         "Frequency": pd.Series([constants.FREQUENCIES[0]], dtype="object")})


if session.can_prescribe():
    with tabs[0]:
        patients = db.list_patients(conn)
        doctors = db.list_doctors(conn)
        medications = db.list_medications(conn)

        if not patients or not doctors or not medications:
            st.warning("Patients, doctors and medicines must exist before a prescription can be written.")
        else:
            patient_options = {f"{p['full_name']} · #{p['patient_id']}": p["patient_id"] for p in patients}
            patient_labels = list(patient_options.keys())
            doctor_options = {f"{d['full_name']} · {d['specialty'] or 'General'}": d["doctor_id"] for d in doctors}
            med_options = {
                (f"{m['name']} ({m['generic_name']})" if m.get("generic_name") else m["name"]): m["med_id"]
                for m in medications
            }

            # a patient handed over from the Patients page is pre-selected
            handover = st.session_state.pop("rx_patient_id", None)
            if handover is not None:
                st.session_state["rx_patient"] = next(
                    (lbl for lbl, pid in patient_options.items() if pid == handover), patient_labels[0])
            st.session_state.setdefault("rx_editor_version", 0)

            form_col, side_col = st.columns([1.65, 1], gap="medium")

            with form_col:
                with st.container(border=True, key="card_1"):
                    ui.card_title("New prescription", "Three steps: choose the patient, add the medicines, then check "
                                                      "and save.")
                    ui.label("1 · Patient and prescriber")
                    p1, p2 = st.columns(2)
                    patient_label = p1.selectbox("Patient", options=patient_labels, key="rx_patient")
                    doctor_label = p2.selectbox("Prescribing doctor", options=list(doctor_options.keys()),
                                                help="Demo uses a shared doctor login. Select the actual prescriber; the login cannot verify individual identity.")
                    patient_id = patient_options[patient_label]

                    ui.label("2 · Medicines")
                    st.caption(f"One row per medicine. Dose is a number and a unit ({', '.join(constants.DOSE_UNITS)}).")
                    edited = st.data_editor(
                        empty_items(), key=f"rx_items_{st.session_state['rx_editor_version']}",
                        num_rows="dynamic", hide_index=True, width="stretch",
                        column_config={
                            "Medicine": st.column_config.SelectboxColumn(
                                "Medicine", options=list(med_options.keys()), required=True, width=270),
                            "Dose": st.column_config.TextColumn(
                                "Dose", help=f"A number and a unit, e.g. 500 mg ({', '.join(constants.DOSE_UNITS)})",
                                width=95),
                            "Frequency": st.column_config.SelectboxColumn(
                                "Frequency", options=list(constants.FREQUENCIES), required=True,
                                default=constants.FREQUENCIES[0], width=140),
                        })
                    rows = [r for r in edited.to_dict("records") if r.get("Medicine") or (r.get("Dose") or "").strip()]
                    items = [{"med_id": med_options.get(r.get("Medicine")), "dose": (r.get("Dose") or "").strip(),
                              "frequency": r.get("Frequency")} for r in rows]

                    ui.label("3 · Check and save")
                    save = st.button("Check and save prescription", type="primary", icon=":material/verified_user:",
                                     disabled=not rows, width="stretch")

            profile = db.patient_profile(conn, patient_id)
            chosen_meds = [i["med_id"] for i in items]
            preview = sorted(db.preview_conflicts(conn, patient_id, chosen_meds)
                             + db.preview_duplicate_therapy(conn, patient_id, chosen_meds),
                             key=lambda a: SEVERITY_RANK.get(a["severity"], 3))

            with side_col:
                with st.container(border=True, key="card_2"):
                    ui.card_title("Safety preview", "Updates as you choose medicines. Nothing is saved yet.")
                    if not any(i["med_id"] for i in items):
                        st.markdown('<span class="ms-muted">Choose a medicine to see interactions, contraindications '
                                    'and allergies for this patient.</span>', unsafe_allow_html=True)
                    elif not preview:
                        st.success("No known problems for this patient.", icon=":material/verified:")
                    else:
                        majors = sum(1 for a in preview if a["severity"] == "MAJOR")
                        st.warning(f"{len(preview)} problem(s) found, {majors} major.", icon=":material/warning:")
                        ui.alert_list(preview)
                    st.caption("The database also checks configured dose limits when saving. A clear preview is not final clearance.")
                with st.container(border=True, key="card_3"):
                    ui.card_title(profile["full_name"], f"Patient #{profile['patient_id']} · "
                                                        f"{ui.age_of(profile['date_of_birth'])} years")
                    show_context(profile)

            if save:
                errors = validation.validate_items(items)
                if errors:
                    with form_col:
                        for err in errors:
                            st.error(err, icon=":material/error:")
                else:
                    try:
                        prescription_id, alerts = db.create_prescription(
                            conn, patient_id=patient_id, doctor_id=doctor_options[doctor_label], items=items)
                        st.session_state["rx_result"] = (prescription_id, profile["full_name"], alerts)
                        st.session_state["rx_editor_version"] += 1  # start the next prescription with an empty table
                        st.rerun()
                    except pg_errors.UniqueViolation:
                        st.error("This medicine is already in the prescription")
                    except pg_errors.InsufficientPrivilege:
                        st.error("Your role is not allowed to do this")
                    except Exception as e:
                        st.error(f"Error creating prescription: {e}")

            result = st.session_state.pop("rx_result", None)
            if result:
                prescription_id, patient_name, alerts = result
                with form_col:
                    with st.container(border=True, key="card_4"):
                        ui.card_title(f"Saved · RX-{prescription_id:05d}", f"For {patient_name}. Checked by the "
                                                                           "database trigger.")
                        if not alerts:
                            st.success("No safety issues found.", icon=":material/verified:")
                        else:
                            majors = sum(1 for a in alerts if a["severity"] == "MAJOR")
                            st.warning(f"{len(alerts)} alert(s) recorded, {majors} major. Review before dispensing.",
                                       icon=":material/warning:")
                            inputs = {row["alert_id"]: row for row in alert_inputs(
                                conn, [alert["alert_id"] for alert in alerts])}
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
                                card, meter = st.columns([2.2, 1], vertical_alignment="center")
                                with card:
                                    ui.alert_list([alert])
                                with meter:
                                    ui.risk_meter(score)
                                    if live:
                                        st.caption("Live model estimate")
                                    if score is not None:
                                        st.caption("Experimental FAERS report-seriousness estimate; not a clinical probability.")
                            st.page_link("pages/3_Alerts.py", label="Review in Safety alerts",
                                         icon=":material/arrow_forward:")
                st.toast(f"RX-{prescription_id:05d} saved", icon=":material/check_circle:")

    with tabs[1]:
        show_history()
elif role == "pharmacist":
    with tabs[0]:
        show_dispense()
    with tabs[1]:
        query = st.text_input("Find prescription", placeholder="Patient name or RX-00001", icon=":material/search:")
        text = query.strip()
        number = text.upper().removeprefix("RX-")
        rx_id = int(number) if number.isdecimal() and len(number) < 10 else None
        show_history("" if rx_id else text, rx_id)
else:
    with tabs[0]:
        st.info("Prescriptions are written by doctors. As administrator you can see every prescription here, "
                "and register new patients on the Patients page.", icon=":material/info:")
        show_history()
