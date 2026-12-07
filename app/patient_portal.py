"""Patient workspace in the MediSentinel app."""
from datetime import date

import pandas as pd
import psycopg
import streamlit as st

from app import session, ui
from medisentinel import portal
from medisentinel.portal_exports import FIELDS, TITLES, medication_csv, medication_pdf

def first_password(token):
    ui.page_header("Set your password", "Choose a new password before opening your records.", "Patient portal")
    with st.form("patient_change_password", clear_on_submit=True):
        old = st.text_input("Current password", type="password", max_chars=128)
        new = st.text_input("New password", type="password", max_chars=128, help="At least 12 characters.")
        repeat = st.text_input("Confirm password", type="password", max_chars=128)
        submitted = st.form_submit_button("Update password", type="primary")
    if submitted:
        if new == repeat and portal.change_password(token, old, new):
            session.logout(rerun=False)
            st.session_state["patient_password_changed"] = True
            st.rerun()
        st.error("Password could not be updated. Check your entries and choose a different password.")


def medication_list(rows, current):
    if not rows:
        st.info("There are no medicines in this list.")
        return
    display = pd.DataFrame([{title: row[field] for title, field in zip(TITLES, FIELDS)} for row in rows])
    st.dataframe(display, hide_index=True, width="stretch")
    if current:
        reminders = [(row["name"], row["frequency"]) for row in rows if row["frequency"]]
        if reminders:
            st.subheader("Medication reminders")
            for name, schedule in reminders:
                st.text(f"{name} · {schedule}")
            st.caption("Follow the timing instructions your care team provided.")
    label = "current" if current else "past"
    with st.container(horizontal=True):
        st.download_button("Download CSV", medication_csv(rows), f"medications-{label}.csv",
                           "text/csv", key=f"csv_{label}", on_click="ignore")
        st.download_button("Download PDF", medication_pdf(rows), f"medications-{label}.pdf",
                           "application/pdf", key=f"pdf_{label}", on_click="ignore")


def overview(token):
    ui.page_header("My health information", "Review the medication information in your record.", "Patient portal")
    st.caption("For information only. Follow your care team’s instructions, and contact them with questions.")
    meds_tab, history_tab, notes_tab, context_tab, report_tab = st.tabs(
        ["My medications", "Past medications", "Safety notes", "Allergies and conditions", "Report a side effect"],
        key="portal_tabs", on_change="rerun",
    )
    if meds_tab.open or history_tab.open:
        with portal.access(token) as conn:
            rows = portal.medications(conn)
        active = meds_tab.open
        with meds_tab if active else history_tab:
            medication_list([row for row in rows if row["active"] == active], active)
    if notes_tab.open:
        with notes_tab:
            with portal.access(token) as conn:
                rows = portal.notes(conn)
            if rows:
                for row in rows:
                    with st.container(border=True):
                        st.text(row["note"])
            else:
                st.info("There are no safety notes to show.")
    if context_tab.open:
        with context_tab:
            with portal.access(token) as conn:
                conditions, allergies = portal.conditions_and_allergies(conn)
            left, right = st.columns(2)
            with left:
                st.subheader("Allergies")
                ui.chips([f"{r['substance']} · {r['reaction']}" if r["reaction"] else r["substance"]
                          for r in allergies])
            with right:
                st.subheader("Conditions")
                ui.chips([r["condition_name"] for r in conditions])
            with st.form("portal_feedback", clear_on_submit=True):
                message = st.text_area("Report a problem with this information", max_chars=2000)
                submitted = st.form_submit_button("Send feedback", type="primary")
            if submitted:
                if len(message.strip()) < 8:
                    st.error("Please describe the problem in at least 8 characters.")
                else:
                    with portal.access(token) as conn:
                        portal.feedback(conn, message)
                    st.success("Your feedback was recorded.")
    if report_tab.open:
        with report_tab:
            with portal.access(token) as conn:
                choices = {
                    row["med_id"]: row["name"] for row in conn.execute(
                        "SELECT DISTINCT med_id,name FROM ms_portal.v_medications ORDER BY name")
                }
            with st.form("portal_report", clear_on_submit=True):
                medicine = st.selectbox("Related medicine", list(choices), format_func=choices.get,
                                        index=None, placeholder="Choose a medicine if known")
                onset = st.date_input("When did it start?", value=None, max_value=date.today())
                symptoms = st.text_area("What did you notice?", max_chars=2000)
                submitted = st.form_submit_button("Send report", type="primary")
            if submitted:
                if len(symptoms.strip()) < 8:
                    st.error("Please describe what you noticed in at least 8 characters.")
                else:
                    with portal.access(token) as conn:
                        portal.report(conn, medicine, onset, symptoms)
                    st.success("Your report was recorded for your care team.")


def render():
    token = session.patient_token()
    try:
        info = portal.session_info(token) if token else None
        if not info:
            return_to_sign_in()
        elif info["must_change_password"]:
            first_password(token)
        else:
            overview(token)
    except psycopg.errors.InvalidAuthorizationSpecification:
        return_to_sign_in()
    except (psycopg.Error, RuntimeError):
        st.error("The patient portal could not complete this request. Please try again later.")


def return_to_sign_in():
    session.logout(rerun=False)
    st.session_state["patient_session_expired"] = True
    st.rerun()
