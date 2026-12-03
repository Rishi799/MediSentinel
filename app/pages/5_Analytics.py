"""Explore alert patterns, rule coverage and adverse-reaction signals."""

from datetime import date, timedelta

import altair as alt
import pandas as pd
import streamlit as st

from app import analytics_queries as queries
from app import session, ui

conn = session.require_login()
ui.page_header("Surveillance", "Analytics", "Monitor alert patterns, safety rules and adverse-reaction signals.")

severity_order = ["Major", "Moderate", "Minor", "Unclassified"]
severity_color = alt.Color(
    "severity:N", title=None,
    scale=alt.Scale(domain=severity_order, range=[item["color"] for item in ui.SEVERITY_STYLE.values()]
                    + ["#607782"]),
    legend=alt.Legend(orient="top"),
)


def chart_panel(key, title, caption, rows, make_chart, empty):
    with st.container(border=True, key=f"panel_{key}"):
        st.subheader(title)
        st.caption(caption)
        if not rows:
            st.info(empty)
            return
        frame = pd.DataFrame(rows)
        if "severity" in frame:
            frame["severity"] = frame["severity"].map(ui.severity_label)
        chart = (
            make_chart(frame).properties(height=238)
            .configure_axis(gridColor="#e6eef2").configure_view(stroke=None)
        )
        st.altair_chart(chart, width="stretch", alt=title)
        with st.expander("View chart data"):
            st.dataframe(frame, hide_index=True, width="stretch", alt=f"{title} source data")
            st.download_button("Download CSV", frame.to_csv(index=False), f"medisentinel-{key}.csv",
                               "text/csv", key=f"download_{key}", on_click="ignore",
                               icon=":material/download:")


def learned_chart(data):
    return alt.Chart(data).mark_bar().encode(
        x=alt.X("kind:N", title=None, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("sum(rules):Q", title="Rules", axis=alt.Axis(format="d", tickMinStep=1)),
        color=severity_color,
        tooltip=["kind:N", "severity:N", alt.Tooltip("sum(rules):Q", title="Rules")],
    )


def risk_chart(data):
    data = data.astype({"lower": float, "upper": float})
    return alt.Chart(data).mark_bar().encode(
        x=alt.X("lower:Q", bin=alt.Bin(binned=True, step=0.1), title="Model score",
                scale=alt.Scale(domain=[0, 1]), axis=alt.Axis(format=".0%", tickCount=6)),
        x2="upper:Q",
        y=alt.Y("alerts:Q", stack="zero", title="Alerts", axis=alt.Axis(tickMinStep=1)),
        color=severity_color,
        tooltip=[alt.Tooltip("lower:Q", title="From", format=".0%"),
                 alt.Tooltip("upper:Q", title="To", format=".0%"), "severity:N", "alerts:Q"],
    )


def signal_chart(data):
    return alt.Chart(data).mark_circle(size=122, opacity=0.88).encode(
        x=alt.X("reports:Q", title="Report count"),
        y=alt.Y("prr:Q", title="Proportional reporting ratio"),
        color=alt.Color("band:N", title="PRR",
                        scale=alt.Scale(domain=["Above 2", "2 or below"], range=[ui.CHART_TEAL, "#607782"]),
                        legend=alt.Legend(orient="top")),
        tooltip=[alt.Tooltip("medicine:N", title="Medicine"), alt.Tooltip("reaction:N", title="Reaction"),
                 alt.Tooltip("reports:Q", title="Reports"), alt.Tooltip("prr:Q", title="PRR", format=".2f")],
    )


def department_chart(data):
    return alt.Chart(data).mark_bar().encode(
        x=alt.X("sum(alerts):Q", title="Alerts", axis=alt.Axis(tickMinStep=1)),
        y=alt.Y("department:N", sort="-x", title=None, axis=alt.Axis(labelLimit=170)),
        color=severity_color,
        tooltip=[alt.Tooltip("department:N", title="Specialty"), "severity:N",
                 alt.Tooltip("sum(alerts):Q", title="Alerts")],
    )


alerts_tab, rules_tab, signals_tab = st.tabs(
    ["Alert patterns", "Rule coverage", "Signal map"], key="analytics_tab", on_change="rerun",
)

if alerts_tab.open:
    with alerts_tab:
        period = st.segmented_control(
            "Date range", ["All time", "Last 30 days", "Last 90 days"], default="All time", key="analytics_period",
        )
        days = {"Last 30 days": 30, "Last 90 days": 90}.get(period)
        since = date.today() - timedelta(days=days - 1) if days else None
        totals = queries.alert_totals(conn, since)
        override_rate = totals["overridden"] / totals["total"] if totals["total"] else 0
        mean = f"Mean {totals['mean_score']:.1%}" if totals["mean_score"] is not None else "No saved scores"
        ui.kpi_grid([
            ("Alerts raised", totals["total"], "In the selected date range", "accent"),
            ("Scored alerts", totals["scored"], mean),
            ("Override rate", f"{override_rate:.1%}", f"{totals['overridden']:,} alerts overridden"),
        ])
        left, right = st.columns(2, gap="medium")
        with left:
            chart_panel("risk_distribution", "Model score distribution",
                        "Saved report-seriousness scores grouped by database rule severity.",
                        queries.risk_distribution(conn, since), risk_chart, "No scores in this date range.")
        with right:
            chart_panel("department_activity", "Alerts by specialty",
                        "Alert counts by the prescribing doctor’s specialty.",
                        queries.alerts_by_department(conn, since), department_chart, "No alerts in this date range.")
        st.page_link("pages/3_Alerts.py", label="Open safety alerts and override history",
                     icon=":material/arrow_forward:")

if rules_tab.open:
    with rules_tab:
        rules = queries.rule_totals(conn)
        ui.kpi_grid([
            (f"{row['kind']} rules", row["total"],
             f"{row['learned']:,} with an FDA label · {row['total'] - row['learned']:,} without") for row in rules
        ])
        chart_panel("rules_by_severity", "FDA-linked rules by severity",
                    "A rule is FDA-linked when it has a stored source label ID.",
                    queries.learned_by_severity(conn) if any(row["learned"] for row in rules) else [],
                    learned_chart, "No rules with a source label ID are currently loaded.")
        top = queries.rules_per_medicine(conn)
        if top:
            with st.container(border=True, key="panel_top_rule_medicines"):
                st.subheader("Medicines with the most FDA-linked rules")
                st.dataframe(pd.DataFrame(top), hide_index=True, width="stretch",
                             column_config={"medicine": "Medicine", "rules": "FDA-linked rules"},
                             alt="Medicines ranked by linked rule count")

if signals_tab.open:
    with signals_tab:
        chart_panel("signal_map", "Adverse-reaction signal map",
                    "Each point is a medicine–reaction pair. PRR values above 2 are highlighted.",
                    queries.signal_map(conn), signal_chart, "No signals have both a PRR and a report count.")
        top = queries.top_signals(conn)
        if top:
            with st.container(border=True, key="panel_top_prr"):
                st.subheader("Highest PRR signals")
                st.dataframe(pd.DataFrame(top), hide_index=True, width="stretch",
                             column_config={"medicine": "Medicine", "reaction": "Reaction", "reports": "Reports",
                                            "prr": st.column_config.NumberColumn("PRR", format="%.2f"),
                                            "ror": st.column_config.NumberColumn("ROR", format="%.2f")},
                             alt="Signals with at least three reports, ranked by PRR")
        st.caption("PRR measures disproportionality in reporting. It does not establish event incidence or causality.")
        st.page_link("pages/4_Drug_Safety.py", label="Explore drug safety data", icon=":material/arrow_forward:")
