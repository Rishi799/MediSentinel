"""Streamlit entry point for sign-in and workspace navigation."""

from base64 import b64encode
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from app import session, ui

APP_DIR = Path(__file__).resolve().parent

st.set_page_config(
    page_title="MediSentinel",
    page_icon=str(ui.ASSETS / "icon.svg"),
    layout="wide",
    initial_sidebar_state="auto",
)
ui.apply_styles()
session.init_session()


def login_page():
    brand, access = st.columns([1.14, 1], gap="large", vertical_alignment="center")

    with brand:
        logo = b64encode((ui.ASSETS / "icon.svg").read_bytes()).decode("ascii")
        st.html(
            '<section class="ms-login-hero"><div>'
            f'<img class="ms-login-mark" src="data:image/svg+xml;base64,{logo}" alt="">'
            '<div class="ms-section">Medication safety workspace</div>'
            '<h1>MediSentinel</h1>'
            '<p>Review prescriptions, monitor patient-specific alerts, and explore drug safety evidence.</p>'
            '</div><div class="ms-login-capabilities">'
            '<div><span aria-hidden="true">✓</span> Interaction, contraindication and allergy checks</div>'
            '<div><span aria-hidden="true">✓</span> Prescription history and alert overrides</div>'
            '<div><span aria-hidden="true">✓</span> openFDA label and adverse-event data</div>'
            '</div></section>'
        )
        st.html('<p class="ms-colophon">RV College of Engineering · DBMS Laboratory</p>')

    with access:
        with st.container(border=True, key="panel_sign_in"):
            st.subheader("Sign in")
            st.caption("Enter your assigned MediSentinel database credentials.")
            with st.form("login_form", border=False):
                username = st.text_input("Username", placeholder="e.g. ms_doctor", max_chars=64)
                password = st.text_input("Password", type="password", placeholder="Enter your password")
                submitted = st.form_submit_button("Sign in", type="primary", width="stretch",
                                                 icon=":material/arrow_forward:")
            if submitted:
                success, error = session.login(username, password)
                if success:
                    st.rerun()
                st.error(error)
            with st.expander("Available roles"):
                st.markdown(
                    "- **Doctor** · Register patients, prescribe, and record alert overrides.\n"
                    "- **Pharmacist** · Review records, alerts, and surveillance data.\n"
                    "- **Administrator** · Manage data and access clinical forms."
                )


if not session.is_logged_in():
    nav = st.navigation([st.Page(login_page, title="Sign in")], position="hidden")
else:
    st.logo(str(ui.ASSETS / "logo.svg"), icon_image=str(ui.ASSETS / "icon.svg"), size="large")
    pages = APP_DIR / "pages"
    nav = st.navigation({
        "Overview": [
            st.Page(pages / "0_Dashboard.py", title="Dashboard", icon=":material/dashboard:", default=True),
        ],
        "Clinical workspace": [
            st.Page(pages / "1_Patients.py", title="Patients", icon=":material/group:"),
            st.Page(pages / "2_Prescriptions.py", title="Prescriptions", icon=":material/medication:"),
            st.Page(pages / "3_Alerts.py", title="Safety alerts", icon=":material/notifications_active:"),
        ],
        "Surveillance": [
            st.Page(pages / "4_Drug_Safety.py", title="Drug safety data", icon=":material/manage_search:"),
            st.Page(pages / "5_Analytics.py", title="Analytics", icon=":material/monitoring:"),
        ],
    })
    session.render_sidebar_status()

nav.run()
