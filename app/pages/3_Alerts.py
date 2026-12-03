"""Filter the alert queue, inspect evidence, and record doctor overrides."""

import pandas as pd
import streamlit as st
from psycopg import errors as pg_errors

from app import session, ui
from app.explain import explain_alert
from medisentinel import db
from ml.score import alert_inputs

conn = session.require_login()
context = session.page_context("3_Alerts")
ui.page_header("Clinical workspace", "Safety alerts",
               "Prioritize active alerts, inspect the supporting evidence and review override history.")

if flash := st.session_state.pop("alerts_flash", None):
    st.success(flash)

if context:
    st.session_state["alerts_tab"] = "Active queue"
active_tab, audit_tab = st.tabs(["Active queue", "Override history"], key="alerts_tab", on_change="rerun")

if active_tab.open:
    with active_tab:
        patients = {row["patient_id"]: ui.patient_label(row) for row in db.list_patients(conn)}
        if context:
            target_patient = context.get("patient_id")
            st.session_state["alerts_patient"] = target_patient if target_patient in patients else None
            for key in ("alerts_search", "alerts_severity", "alerts_type"):
                st.session_state.pop(key, None)

        with st.container(border=True, key="panel_alert_filters"):
            search_col, patient_col, sort_col = st.columns([2, 1.5, 1.2])
            query = search_col.text_input("Search alerts", placeholder="Alert number, medicine or message",
                                          key="alerts_search", icon=":material/search:").strip().casefold()
            patient_id = patient_col.selectbox("Patient", [None, *patients], key="alerts_patient",
                                               placeholder="All patients",
                                               format_func=lambda value: patients.get(value, "All patients"))
            ordering = sort_col.selectbox("Sort by", ["Severity", "Most recent", "Highest model score"])
            severity_col, type_col = st.columns(2)
            severities = severity_col.multiselect("Severity", list(ui.SEVERITY_STYLE), key="alerts_severity",
                                                  format_func=ui.severity_label, placeholder="All severities")
            types = type_col.multiselect("Alert type", list(ui.ALERT_TYPE_LABEL), key="alerts_type",
                                         format_func=ui.ALERT_TYPE_LABEL.get, placeholder="All types")

        alerts = [
            alert for alert in db.get_active_alerts(conn, patient_id, priority=ordering == "Severity")
            if (not severities or alert["severity"] in severities)
            and (not types or alert["alert_type"] in types)
            and (not query or query in " ".join(str(alert.get(key) or "") for key in
                                               ("alert_id", "patient", "medication", "message")).casefold())
        ]
        if ordering == "Highest model score":
            alerts.sort(key=lambda a: a["risk_score"] if a["risk_score"] is not None else -1, reverse=True)

        if not alerts:
            st.info("No active alerts match these filters.")
        else:
            queue, detail_panel = st.columns([1.43, 1], gap="medium")
            by_id = {alert["alert_id"]: alert for alert in alerts}
            if context.get("alert_id") in by_id:
                st.session_state["inspect_alert"] = context["alert_id"]
            if st.session_state.get("inspect_alert") not in by_id:
                st.session_state["inspect_alert"] = next(iter(by_id))

            with queue:
                with st.container(border=True, key="panel_alert_queue"):
                    st.subheader("Review queue")
                    major = sum(alert["severity"] == "MAJOR" for alert in alerts)
                    st.caption(f"{len(alerts):,} matching active alerts · {major:,} major")
                    alert_id = st.selectbox(
                        "Alert to inspect", list(by_id), key="inspect_alert",
                        format_func=lambda value: f"#{value} · {by_id[value]['medication']} · {by_id[value]['patient']}",
                    )
                    frame = pd.DataFrame(alerts)
                    frame["severity"] = frame["severity"].map(ui.severity_label)
                    frame["risk_score"] = pd.to_numeric(frame["risk_score"])
                    st.dataframe(
                        frame, hide_index=True, width="stretch", height=min(410, 40 + 36 * len(alerts)),
                        row_height=36, alt="Filtered active safety alerts",
                        column_order=["alert_id", "severity", "patient", "medication", "risk_score", "created_at"],
                        column_config={
                            "alert_id": st.column_config.NumberColumn("Alert #", format="%d", width="small"),
                            "severity": "Severity", "patient": "Patient", "medication": "Medicine",
                            "risk_score": st.column_config.NumberColumn("Model score", format="percent"),
                            "created_at": st.column_config.DatetimeColumn("Raised", format="DD MMM YYYY, HH:mm"),
                        },
                    )

            with detail_panel:
                with st.container(border=True, key="panel_alert_inspection"):
                    alert = by_id[alert_id]
                    st.subheader(f"Alert #{alert_id}")
                    ui.alert_card(alert, meta=f"{alert['patient']} · Rx #{alert['prescription_id']}")
                    with st.container(horizontal=True, gap="small"):
                        if st.button("Patient record", icon=":material/person:", key="alert_patient_record"):
                            session.open_page("1_Patients", patient_id=alert["patient_id"], tab="Patient records")
                        if st.button("Prescription", icon=":material/receipt_long:", key="alert_prescription"):
                            session.open_page("2_Prescriptions", tab="History", prescription_id=alert["prescription_id"])
                    detail = explain_alert(conn, alert_id)
                    if detail:
                        st.markdown("**Report seriousness model score**")
                        ui.risk_meter(detail["score"])
                        if detail["score"] is not None:
                            st.caption("The model estimates report seriousness. Rule severity is shown on the alert.")
                        with st.expander("Current model inputs", on_change="rerun", key="alert_model_inputs") as model:
                            if model.open:
                                inputs = alert_inputs(conn, [alert_id])
                                if inputs:
                                    age, sex, medicines, severity, pairs, signal = inputs[0]["features"]
                                    st.write({"Age": f"{age:.0f} years", "Recorded sex": ("Male", "Female", "Other")[sex],
                                              "Active medication entries": medicines,
                                              "Strongest interaction": ("None", "Minor", "Moderate", "Major")[severity],
                                              "Interacting pairs": pairs, "Known safety signal": bool(signal)})
                                    st.caption("These inputs reflect the current record and can differ from the saved score’s inputs.")
                        st.markdown("**Evidence**")
                        st.text(detail["status"])
                        if detail.get("sentence"):
                            st.text(detail["sentence"], width="stretch")
                        elif detail.get("source_id"):
                            st.caption("No matching label excerpt is available.")
                        if detail.get("brand"):
                            st.caption(detail["brand"])
                        if detail.get("source_id"):
                            st.link_button("Open source label", detail["url"], icon=":material/open_in_new:")

                    if session.get_role() == "doctor":
                        with st.expander("Record an override", icon=":material/fact_check:"):
                            with st.form(f"override_{alert_id}", border=False, clear_on_submit=True):
                                reason = st.text_area("Clinical justification", max_chars=500)
                                submitted = st.form_submit_button(f"Override alert #{alert_id}", type="primary")
                            if submitted:
                                if not reason.strip():
                                    st.error("Enter a clinical justification for the override.")
                                else:
                                    try:
                                        if db.override_alert(conn, alert_id, reason):
                                            st.session_state["alerts_flash"] = f"Alert #{alert_id} moved to override history."
                                            st.rerun()
                                        st.warning("This alert has already been overridden.")
                                    except pg_errors.InsufficientPrivilege:
                                        st.error("Your role does not have permission to override this alert.")
                    else:
                        st.caption("Doctors can record an override.")

if audit_tab.open:
    with audit_tab:
        with st.container(border=True, key="panel_alert_audit"):
            st.subheader("Override history")
            trail = db.get_overridden_alerts(conn)
            if trail:
                frame = pd.DataFrame(trail)
                frame["severity"] = frame["severity"].map(ui.severity_label)
                frame["alert_type"] = frame["alert_type"].map(ui.ALERT_TYPE_LABEL).fillna(frame["alert_type"])
                st.dataframe(
                    frame, hide_index=True, width="stretch", alt="Recent override history",
                    column_order=["alert_id", "severity", "alert_type", "patient", "medication",
                                  "override_reason", "overridden_at", "overridden_by", "created_at"],
                    column_config={
                        "alert_id": st.column_config.NumberColumn("Alert #", format="%d"),
                        "severity": "Severity", "alert_type": "Type", "patient": "Patient", "medication": "Medicine",
                        "override_reason": st.column_config.TextColumn("Clinical justification", width="large"),
                        "overridden_at": st.column_config.DatetimeColumn("Overridden", format="DD MMM YYYY, HH:mm"),
                        "overridden_by": "Database login",
                        "created_at": st.column_config.DatetimeColumn("Alert raised", format="DD MMM YYYY, HH:mm"),
                    },
                )
                st.caption("Latest 50 overrides. Earlier records may have an unknown time or database login.")
            else:
                st.info("No overrides have been recorded.")
