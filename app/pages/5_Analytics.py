"""Admin overview of safety-rule provenance and recorded alert reviews."""

import altair as alt
import pandas as pd
import streamlit as st

from app import analytics_queries as queries
from app import session, ui
from medisentinel import db

conn = session.require_role("admin")
ui.page_header("Safety oversight", "Which rules are active, and what happened to recorded alerts.",
               eyebrow="Administration")

rules = {row["kind"]: row for row in queries.rule_totals(conn)}
totals = queries.alert_totals(conn)
waiting = queries.rules_in_review(conn)
learned = sum(row["learned"] for row in rules.values())
curated = sum(row["total"] - row["learned"] for row in rules.values())

cols = st.columns(4)
with cols[0]:
    ui.kpi("Curated rules", curated, "Manually defined", "shield")
with cols[1]:
    ui.kpi("FDA-sourced rules", learned, "Active in this demo", "file", "brand")
with cols[2]:
    ui.kpi("Awaiting review", waiting, "Not active yet", "history")
with cols[3]:
    ui.kpi("Overrides", totals["overridden"], f"Of {totals['total']:,} recorded alerts", "alert")

st.caption("FDA-sourced rules were bulk-promoted for this technical demo. Individual clinical review is not claimed.")

with st.container(border=True, key="rule_overview"):
    ui.card_title("Active FDA-sourced rules", "Interaction and contraindication rules grouped by recorded severity.")
    rows = pd.DataFrame(queries.learned_by_severity(conn))
    rows = rows[(rows["rules"] > 0) & rows["severity"].isin(ui.SEVERITY_STYLE)] if not rows.empty else rows
    if rows.empty:
        ui.empty_state("file", "No active FDA-sourced rules", "Curated rules can still raise alerts.")
    else:
        rows["Severity"] = rows["severity"].map(lambda value: ui.SEVERITY_STYLE[value]["label"])
        chart = alt.Chart(rows).mark_bar(height=32, cornerRadiusEnd=4).encode(
            y=alt.Y("kind:N", title=None, sort=["Interaction", "Contraindication"]),
            x=alt.X("sum(rules):Q", title="Active rules", axis=alt.Axis(format="d", tickMinStep=1)),
            color=alt.Color("Severity:N", scale=alt.Scale(
                domain=["Major", "Moderate", "Minor"],
                range=[ui.SEVERITY_STYLE[s]["color"] for s in ("MAJOR", "MODERATE", "MINOR")])),
            tooltip=[alt.Tooltip("kind:N", title="Rule type"), "Severity:N",
                     alt.Tooltip("sum(rules):Q", title="Rules")],
        )
        st.altair_chart(ui.chart_style(chart, 170), width="stretch", theme=None)
    st.caption("Counts show rule coverage, not how dangerous a medicine is.")

left, right = st.columns(2, gap="medium")
with left:
    with st.container(border=True, key="alert_types"):
        ui.card_title("Active alerts by check", "Which database safety checks currently raised alerts.")
        breakdown = pd.DataFrame(db.alert_breakdown(conn))
        if breakdown.empty:
            ui.empty_state("check", "No active alerts")
        else:
            breakdown["Check"] = breakdown["alert_type"].map(ui.ALERT_TYPE_LABEL).fillna(breakdown["alert_type"])
            breakdown["Severity"] = breakdown["severity"].map(lambda value: ui.SEVERITY_STYLE.get(value, {}).get("label", value))
            chart = alt.Chart(breakdown).mark_bar(height=22, cornerRadiusEnd=3).encode(
                y=alt.Y("Check:N", title=None, sort="-x"),
                x=alt.X("sum(n):Q", title="Active alerts", axis=alt.Axis(format="d", tickMinStep=1)),
                color=alt.Color("Severity:N", scale=alt.Scale(
                    domain=["Major", "Moderate", "Minor"],
                    range=[ui.SEVERITY_STYLE[s]["color"] for s in ("MAJOR", "MODERATE", "MINOR")])),
                tooltip=["Check:N", "Severity:N", alt.Tooltip("sum(n):Q", title="Alerts")],
            )
            st.altair_chart(ui.chart_style(chart, 220), width="stretch", theme=None)
        st.caption("Counts reflect recorded alerts, not the rate of harm to patients.")

with right:
    with st.container(border=True, key="alert_review"):
        ui.card_title("Alert review status", "Recorded alerts with and without a doctor's override.")
        status = pd.DataFrame([
            {"Status": "Not overridden", "Alerts": totals["total"] - totals["overridden"]},
            {"Status": "Overridden with reason", "Alerts": totals["overridden"]},
        ])
        if totals["total"]:
            chart = alt.Chart(status).mark_bar(height=35, cornerRadiusEnd=4, color=ui.BRAND).encode(
                y=alt.Y("Status:N", title=None, sort=["Not overridden", "Overridden with reason"]),
                x=alt.X("Alerts:Q", title="Recorded alerts", axis=alt.Axis(format="d", tickMinStep=1)),
                tooltip=["Status:N", alt.Tooltip("Alerts:Q", format=",")],
            )
            st.altair_chart(ui.chart_style(chart, 220), width="stretch", theme=None)
        else:
            ui.empty_state("alert", "No alerts recorded yet")
        st.caption("An override records the doctor's reason; it does not remove the original alert.")

with st.container(border=True, key="prescription_outcomes"):
    ui.card_title("Prescription safety-check outcomes", "Saved prescriptions with and without a recorded alert.")
    outcome = queries.prescription_alert_outcomes(conn)
    if not outcome["total"]:
        ui.empty_state("file", "No prescriptions saved yet")
    else:
        counts = pd.DataFrame([
            {"Outcome": "Alert recorded", "Prescriptions": outcome["with_alert"]},
            {"Outcome": "No alert recorded", "Prescriptions": outcome["total"] - outcome["with_alert"]},
        ])
        chart = alt.Chart(counts).mark_bar(height=32, cornerRadiusEnd=4, color=ui.BRAND).encode(
            y=alt.Y("Outcome:N", title=None, sort=["Alert recorded", "No alert recorded"]),
            x=alt.X("Prescriptions:Q", title="Saved prescriptions", axis=alt.Axis(format="d", tickMinStep=1)),
            tooltip=["Outcome:N", alt.Tooltip("Prescriptions:Q", format=",")],
        )
        st.altair_chart(ui.chart_style(chart, 160), width="stretch", theme=None)
    st.caption("No recorded alert means no configured rule matched; it is not a guarantee of safety.")

with st.container(border=True, key="override_audit"):
    ui.card_title("Override audit", "Doctor overrides with their recorded reasons.")
    overrides = queries.recent_overrides(conn)
    if not overrides:
        ui.empty_state("history", "No overrides yet", "A doctor's reviewed override appears here.")
    else:
        display = [{"id": f"#{row['alert_id']}", "severity": ui.severity_pill(row["severity"]),
                    "patient": row["patient"], "medication": row["medication"],
                    "reason": row["override_reason"]} for row in overrides]
        ui.table(display, [("id", "Alert", "num"), ("severity", "Severity", "html"),
                           ("patient", "Patient", "strong"), ("medication", "Medicine", ""),
                           ("reason", "Recorded reason", "")])
