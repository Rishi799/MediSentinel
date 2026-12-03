"""Clinical overview with an alert queue and recent prescribing activity."""

import altair as alt
import pandas as pd
import streamlit as st

from app import session, ui
from medisentinel import db

conn = session.require_login()

ui.dashboard_header()
counts = db.dashboard_counts(conn)
ui.kpi_grid([
    ("Active alerts", counts["active_alerts"], f"{counts['major_alerts']:,} major", "critical"),
    ("Patients", counts["patients"], "Registered records", "accent"),
    ("Prescriptions", counts["prescriptions"], f"{counts['doctors']:,} prescribers"),
    ("Medication catalogue", counts["medications"], "Medication records"),
    ("Overrides", counts["overridden_alerts"], "Alerts with an override"),
])

with st.container(horizontal=True, gap="small"):
    st.page_link("pages/3_Alerts.py", label="Open alert queue", icon=":material/notifications_active:")
    if session.can_write():
        if st.button("New prescription", type="primary", icon=":material/add:"):
            session.open_page("2_Prescriptions", tab="New prescription")
        if st.button("Register patient", icon=":material/person_add:"):
            session.open_page("1_Patients", tab="Register patient")
    else:
        st.page_link("pages/2_Prescriptions.py", label="Prescription history", icon=":material/receipt_long:")

activity, queue = st.columns([1.55, 1], gap="medium")
with activity:
    with st.container(border=True, key="panel_activity"):
        trend_tab, breakdown_tab = st.tabs(["Activity trend", "Alert breakdown"])
        with trend_tab:
            st.subheader("Prescribing activity")
            weeks = st.segmented_control("Time window", [4, 8, 12], default=12,
                                         format_func=lambda count: f"{count} weeks", label_visibility="collapsed")
            frame = pd.DataFrame(db.weekly_activity(conn, weeks or 12))
            if frame[["prescriptions", "alerts"]].to_numpy().any():
                frame["week"] = pd.to_datetime(frame["week"])
                data = frame.melt("week", var_name="Activity", value_name="Count")
                data["Activity"] = data["Activity"].str.capitalize()
                chart = (
                    alt.Chart(data)
                    .mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3)
                    .encode(
                        x=alt.X("week:O", timeUnit="yearmonthdate", title=None,
                                axis=alt.Axis(format="%d %b", labelAngle=0, labelOverlap="greedy")),
                        xOffset="Activity:N",
                        y=alt.Y("Count:Q", title=None, axis=alt.Axis(tickMinStep=1, gridColor="#e6eef2")),
                        color=alt.Color("Activity:N", title=None,
                                        scale=alt.Scale(domain=["Prescriptions", "Alerts"],
                                                        range=[ui.CHART_TEAL, "#b9576a"]),
                                        legend=alt.Legend(orient="top")),
                        tooltip=[alt.Tooltip("week:T", title="Week of", format="%d %b %Y"), "Activity:N", "Count:Q"],
                    )
                    .properties(height=231, background="#ffffff")
                    .configure_view(stroke=None)
                )
                st.altair_chart(chart, width="stretch", theme=None, alt="Weekly prescription and alert counts")
            else:
                st.info("No prescriptions or alerts in this time window.")
            st.caption("Weekly totals based on the prescription date and the date each alert was raised.")
        with breakdown_tab:
            st.subheader("Active alerts by type and severity")
            totals = db.alert_breakdown(conn)
            if totals:
                frame = pd.DataFrame(totals)
                frame["Type"] = frame["alert_type"].map(ui.ALERT_TYPE_LABEL).fillna(frame["alert_type"]).fillna("Other")
                frame["Severity"] = frame["severity"].map(ui.severity_label)
                chart = (
                    alt.Chart(frame)
                    .mark_bar()
                    .encode(
                        y=alt.Y("Type:N", title=None, sort="-x"),
                        x=alt.X("sum(n):Q", title="Active alerts", axis=alt.Axis(tickMinStep=1)),
                        color=alt.Color(
                            "Severity:N", title=None,
                            scale=alt.Scale(
                                domain=["Major", "Moderate", "Minor", "Unclassified"],
                                range=[item["color"] for item in ui.SEVERITY_STYLE.values()] + ["#607782"],
                            ),
                            legend=alt.Legend(orient="top"),
                        ),
                        tooltip=["Type:N", "Severity:N", alt.Tooltip("sum(n):Q", title="Alerts")],
                    )
                    .properties(height=195, background="#ffffff")
                    .configure_view(stroke=None)
                )
                st.altair_chart(chart, width="stretch", theme=None, alt="Active alerts by type and severity")
            else:
                st.info("No active alerts to display.")


with queue:
    with st.container(border=True, key="panel_priority_queue"):
        st.subheader("Priority queue")
        if counts["high_risk_alerts"]:
            st.caption(f"{counts['high_risk_alerts']:,} active alerts with a model score of 66% or higher.")
        alerts = db.get_active_alerts(conn, limit=3, priority=True)
        for alert in alerts:
            ui.alert_card(alert, meta=f"{alert['patient']} · Rx #{alert['prescription_id']}")
            if st.button(f"Review alert #{alert['alert_id']}", key=f"dashboard_alert_{alert['alert_id']}",
                         icon=":material/arrow_forward:", type="tertiary"):
                session.open_page("3_Alerts", alert_id=alert["alert_id"])
        if not alerts:
            st.success("The active alert queue is clear.")

with st.container(border=True, key="panel_recent_rx"):
    title, action = st.columns([3, 1], vertical_alignment="center")
    title.subheader("Recent prescriptions")
    if action.button("View history", icon=":material/arrow_forward:", width="stretch"):
        session.open_page("2_Prescriptions", tab="History")
    recent = db.recent_prescriptions(conn, limit=8)
    if recent:
        ui.prescription_table(recent, height="auto")
    else:
        st.info("No prescriptions have been recorded.")
