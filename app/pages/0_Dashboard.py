"""Role-specific staff entry page. All data uses existing read-only queries."""
import streamlit as st
from app import session, ui
from medisentinel import db

conn = session.require_login()
role = session.get_role()
counts = db.dashboard_counts(conn)
recent = db.recent_prescriptions(conn, limit=8)
alerts = db.get_active_alerts(conn, limit=8, priority=True)

def orders(rows):
    if not rows:
        ui.empty_state("file", "No prescriptions yet")
        return
    ui.table([{"rx": f"RX-{r['prescription_id']:05d}", "patient": r["patient"],
               "doctor": r["doctor"], "medicines": r["medicines"], "alerts": r["alerts"]}
              for r in rows],
             [("rx", "Order", "strong"), ("patient", "Patient", ""),
              ("doctor", "Prescriber", ""), ("medicines", "Medicines", ""),
              ("alerts", "Alerts", "num")])

if role == "doctor":
    ui.page_header("Doctor workspace", "Prescribe medicines and review database safety alerts.", "Clinical")
    st.caption("This demo uses a shared doctor login. Counts cover the dataset; individual clinician attribution is unavailable.")
    a, b, c = st.columns(3)
    with a: ui.kpi("Active alerts", counts["active_alerts"], f"{counts['major_alerts']} major", "alert", "danger")
    with b: ui.kpi("Patients", counts["patients"], "In the demo database", "users")
    with c: ui.kpi("Prescriptions", counts["prescriptions"], "All prescribers", "file")
    st.page_link("pages/2_Prescriptions.py", label="Create prescription", icon=":material/add:")
    st.subheader("Alerts to review")
    if alerts:
        ui.alert_list(alerts[:5], meta=lambda a: a["patient"])
        st.page_link("pages/3_Alerts.py", label="Open safety alerts", icon=":material/arrow_forward:")
    else:
        ui.empty_state("check", "No active alerts")
    st.subheader("Recent prescriptions")
    orders(recent[:5])
elif role == "pharmacist":
    ui.page_header("Pharmacist workspace", "Find a prescription and check its medicines and safety alerts.", "Clinical review")
    st.caption("Review only: this version does not record a dispensing decision or mark an order as dispensed.")
    a, b = st.columns(2)
    with a: ui.kpi("Active alerts", counts["active_alerts"], "Across saved orders", "alert", "danger")
    with b: ui.kpi("Major alerts", counts["major_alerts"], "Check with prescriber", "shield", "danger")
    st.page_link("pages/2_Prescriptions.py", label="Find and review a prescription", icon=":material/search:")
    st.page_link("pages/3_Alerts.py", label="Inspect active safety alerts", icon=":material/notifications:")
else:
    ui.page_header("Administrator workspace", "Manage patient access and monitor data and audits.", "Operations")
    a, b, c, d = st.columns(4)
    with a: ui.kpi("Patients", counts["patients"], "Registered records", "users")
    with b: ui.kpi("Medicines", counts["medications"], "In the catalog", "pill")
    with c: ui.kpi("Prescriptions", counts["prescriptions"], "Created by doctors", "file")
    with d: ui.kpi("Overrides", counts["overridden_alerts"], "Recorded reasons", "history")
    st.page_link("pages/1_Patients.py", label="Register patient or manage login", icon=":material/group:")
    st.page_link("pages/5_Analytics.py", label="Review analytics and audit", icon=":material/insights:")
    st.subheader("Recent prescriptions")
    orders(recent[:5])
    st.page_link("pages/2_Prescriptions.py", label="Open prescription history", icon=":material/arrow_forward:")
    st.caption("Prescribing and clinical overrides remain doctor actions.")
