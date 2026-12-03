"""Shared presentation components for the clinical workspace."""

from datetime import date
from html import escape
from pathlib import Path

import pandas as pd
import streamlit as st

ASSETS = Path(__file__).resolve().parent / "assets"

SEVERITY_STYLE = {
    "MAJOR": {"color": "#a62540", "bg": "#fce9ee", "label": "Major"},
    "MODERATE": {"color": "#955018", "bg": "#fff0de", "label": "Moderate"},
    "MINOR": {"color": "#205d92", "bg": "#e6f1fc", "label": "Minor"},
}
ALERT_TYPE_LABEL = {"INTERACTION": "Drug interaction", "CONTRA": "Contraindication", "ALLERGY": "Allergy"}
ROLE_LABEL = {"doctor": "Doctor", "pharmacist": "Pharmacist", "admin": "Administrator"}
CHART_BLUE = "#237fa6"
CHART_TEAL = "#007f72"


def apply_styles():
    st.html(ASSETS / "workspace.css")


def page_header(section, title, subtitle=""):
    sub = f"<p>{escape(subtitle)}</p>" if subtitle else ""
    label = f'<div class="ms-section">{escape(section)}</div>' if section else ""
    st.html(f'<header class="ms-header">{label}<h1>{escape(title)}</h1>{sub}</header>')


def dashboard_header():
    stamp = date.today().strftime("%a, %d %b %Y")
    st.html(
        '<header class="ms-hero"><div><div class="ms-section">Clinical operations</div>'
        '<h1>Safety overview</h1>'
        '<p>Monitor active alerts, prescribing activity and your medication catalogue.</p></div>'
        f'<time class="ms-hero-date" datetime="{date.today().isoformat()}">{stamp}</time></header>'
    )


def _kpi(label, value, note="", tone=""):
    note_html = f'<div class="ms-kpi-note">{escape(note)}</div>' if note else ""
    value_text = f"{value:,}" if isinstance(value, int) else escape(str(value))
    return (
        f'<div class="ms-kpi ms-{escape(tone)}"><div class="ms-kpi-label">{escape(label)}</div>'
        f'<div class="ms-kpi-value">{value_text}</div>{note_html}</div>'
    )


def kpi_grid(metrics):
    st.html('<div class="ms-kpi-grid">' + "".join(_kpi(*metric) for metric in metrics) + "</div>")


def severity_label(severity):
    return SEVERITY_STYLE.get(severity, {}).get("label", "Unclassified")


def severity_badge(severity):
    style = SEVERITY_STYLE.get(severity, {"color": "#425c6a", "bg": "#edf3f5", "label": "Unclassified"})
    return (
        f'<span class="ms-badge" style="background:{style["bg"]};color:{style["color"]}">'
        f'{style["label"].upper()}</span>'
    )


def alert_card(alert, meta=""):
    """Show the trigger's severity and explanation for a linked medication."""
    severity = (alert.get("severity") or "").upper()
    color = SEVERITY_STYLE.get(severity, {}).get("color", "#8da1ab")
    kind = ALERT_TYPE_LABEL.get(alert.get("alert_type"), alert.get("alert_type") or "Alert")
    medication = alert.get("medication")
    title = f"{medication} · {kind}" if medication else kind
    meta_html = f'<div class="ms-alert-meta">{escape(meta)}</div>' if meta else ""
    message = alert.get("message") or "No explanation recorded."
    st.html(
        f'<article class="ms-alert" style="border-left-color:{color}">'
        f'<div class="ms-alert-top">{severity_badge(severity)}'
        f'<span class="ms-alert-title">{escape(title)}</span></div>'
        f'<div class="ms-alert-msg">{escape(message)}</div>{meta_html}</article>'
    )


def risk_meter(score):
    """Show the saved or estimated report-seriousness model score."""
    if score is None:
        st.caption("No model score available.")
        return
    score = float(score)
    if score < 0.33:
        label, severity = "Low", "MINOR"
    elif score < 0.66:
        label, severity = "Medium", "MODERATE"
    else:
        label, severity = "High", "MAJOR"
    color = SEVERITY_STYLE[severity]["color"]
    percentage = f"{score:.1%}"
    st.html(
        '<div style="display:grid;gap:.38rem;padding:.2rem 0 .5rem">'
        f'<span style="color:{color};font-size:.86rem;font-weight:700">{label} · {percentage}</span>'
        f'<div role="meter" aria-label="Report seriousness model score" aria-valuemin="0" '
        f'aria-valuemax="100" aria-valuenow="{score * 100:.1f}" aria-valuetext="{label} {percentage}" '
        'style="height:.45rem;border-radius:1rem;background:#e5edf0;overflow:hidden">'
        f'<div style="height:100%;width:{percentage};background:{color}"></div></div></div>'
    )


def chips(items, warn=False, empty="None recorded"):
    if not items:
        st.html(f'<span class="ms-muted">{escape(empty)}</span>')
        return
    css = "ms-chip ms-warn" if warn else "ms-chip"
    st.html("".join(f'<span class="{css}">{escape(str(item))}</span>' for item in items))


def patient_label(patient):
    return f"{patient['full_name']} · #{patient['patient_id']}"


def age_of(dob):
    today = date.today()
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def prescription_table(rows, **kwargs):
    return st.dataframe(
        pd.DataFrame(rows), hide_index=True, width="stretch", row_height=36, alt="Prescriptions",
        column_order=["prescription_id", "prescribed_date", "patient", "doctor", "medicines", "alerts", "status"],
        column_config={
            "prescription_id": st.column_config.NumberColumn("Rx #", format="%d", width="small"),
            "prescribed_date": st.column_config.DateColumn("Prescribed", format="DD MMM YYYY"),
            "patient": "Patient", "doctor": "Prescriber",
            "medicines": st.column_config.TextColumn("Medicines", width="large"),
            "alerts": st.column_config.NumberColumn("Alerts", format="%d", width="small"),
            "status": st.column_config.TextColumn("Status", width="small"),
        },
        **kwargs,
    )
