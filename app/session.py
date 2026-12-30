"""Session state and role-based access management for MediSentinel Streamlit app."""

from html import escape

import psycopg
import streamlit as st
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from app import ui
from medisentinel import config, db, portal
from medisentinel.staff_auth import allow_attempt, clear_client_attempts

# Keys used in st.session_state
SESSION_CONN = "db_conn"
SESSION_ROLE = "user_role"
SESSION_USERNAME = "username"
PATIENT_TOKEN = "patient_portal_session"


def init_session() -> None:
    """Initialize session state keys if they are not already present."""
    if SESSION_CONN not in st.session_state:
        st.session_state[SESSION_CONN] = None
    if SESSION_ROLE not in st.session_state:
        st.session_state[SESSION_ROLE] = None
    if SESSION_USERNAME not in st.session_state:
        st.session_state[SESSION_USERNAME] = None


def get_connection():
    """Return the active database connection, if any."""
    init_session()
    conn = st.session_state.get(SESSION_CONN)
    if conn is None:
        return None
    if getattr(conn, "closed", False):
        st.session_state[SESSION_CONN] = None
        st.session_state[SESSION_ROLE] = None
        st.session_state[SESSION_USERNAME] = None
        return None
    return conn


def patient_token() -> str | None:
    return st.session_state.get(PATIENT_TOKEN)


def get_role() -> str | None:
    """Return the role for the patient session or open database connection."""
    if patient_token():
        return "patient"
    return st.session_state.get(SESSION_ROLE) if get_connection() is not None else None


def get_username() -> str | None:
    """Return the logged-in username (e.g. 'ms_doctor') or None."""
    if get_role() is None:
        return None
    return st.session_state.get(SESSION_USERNAME)


def can_register_patients() -> bool:
    """Only the admin registers patients (the database grants INSERT on Patient to ms_admin alone)."""
    return get_role() == "admin"


def can_prescribe() -> bool:
    """Only a doctor writes prescriptions (the database grants INSERT on Prescription to ms_doctor alone)."""
    return get_role() == "doctor"


def can_write() -> bool:
    """Return True if the current user role is authorized to perform write operations.

    Doctors and admins have write access; pharmacists and patients are read-only.
    """
    return get_role() in ("doctor", "admin")


def login(username: str, password: str) -> tuple[bool, str | None]:
    """Authenticate through the staff connection or patient portal broker.

    Returns:
        (True, None) on success.
        (False, error_message) on failure.
    Never exposes internal system or database error details on bad credentials.
    """
    init_session()
    # Close any existing active connection
    logout(rerun=False)

    clean_user = username.strip().lower() if username else ""
    if not clean_user or not password:
        return False, "Please enter both username and password."

    if len(clean_user) > 64 or len(password) > 256:
        return False, "Invalid username or password"
    client = getattr(st.context, "ip_address", None)
    staff_role = db.ROLES.get(clean_user)
    database_patient = db.PATIENT_LOGIN.fullmatch(clean_user) is not None
    attempt_key = clean_user if staff_role else "patient"
    if not allow_attempt(attempt_key, client):
        return False, "Invalid username or password"

    try:
        if staff_role or database_patient:
            conn = db.connect(clean_user, password)
            try:
                role = db.role_of(conn)
                if role is None:
                    return False, "Invalid username or password"
                st.session_state[SESSION_CONN] = conn
                st.session_state[SESSION_ROLE] = role
            finally:
                if st.session_state.get(SESSION_CONN) is not conn:
                    conn.close()
        else:
            token = portal.authenticate(clean_user, password)
            if token is None:
                return False, "Invalid username or password"
            st.session_state[PATIENT_TOKEN] = token
        st.session_state[SESSION_USERNAME] = clean_user
        clear_client_attempts(attempt_key, client)
        return True, None
    except (psycopg.Error, RuntimeError):
        return False, "Invalid username or password"


def logout(rerun: bool = True) -> None:
    """Close the staff connection or revoke the patient token, then clear session state."""
    init_session()
    conn = st.session_state.get(SESSION_CONN)
    if conn is not None and not getattr(conn, "closed", False):
        try:
            conn.close()
        except Exception:
            pass
    token = patient_token()
    if token:
        try:
            portal.logout(token)
        except (psycopg.Error, RuntimeError):
            pass
    st.session_state.clear()
    init_session()
    if rerun:
        st.rerun()


def require_login():
    """Require an active staff connection for clinical workspace pages."""
    conn = get_connection()
    if conn is None or get_role() == "patient":
        st.warning("You must be signed in to view this page.", icon=":material/lock:")
        st.stop()
    return conn


def require_role(*roles: str):
    """Guard function: stops page execution if the logged-in role is not in the allowed list."""
    conn = get_connection()
    role = get_role()
    if conn is None or role not in roles:
        st.error("⛔ **Access Denied**: Your current role does not have permission to view or use this page.")
        st.caption(f"Logged in as: **{role}** · Required role: {', '.join(roles)}")
        st.stop()
    return conn


def open_page(page, **context):
    """Pass selected records to another page in the current login session."""
    st.session_state["workspace_navigation"] = (page, context)
    st.switch_page(f"pages/{page}.py")


def page_context(page):
    pending = st.session_state.get("workspace_navigation")
    if pending and pending[0] == page:
        return st.session_state.pop("workspace_navigation")[1]
    return {}


def render_sidebar_status() -> None:
    """Show the current role and sign-out action."""
    role = get_role()
    if role is None:
        return
    user = get_username()
    title = ui.ROLE_LABEL[role]
    access = {"pharmacist": "Clinical review", "patient": "Personal records",
              "doctor": "Prescribe & review", "admin": "Administration"}.get(role, "")
    with st.sidebar:
        st.html(
            f'<div class="ms-account"><div class="ms-avatar">{escape(title[:2].upper())}</div>'
            f'<div><div class="ms-account-name">{escape(title)}</div>'
            f'<div class="ms-account-meta">{escape(user or "")} · {access}</div></div></div>'
        )
        st.button("Sign out", key="sidebar_logout_button", icon=":material/logout:", width="stretch",
                  on_click=logout, kwargs={"rerun": False})
        if role != "patient":
            services = (("PostgreSQL", get_connection() is not None), ("MongoDB", _mongo_reachable()))
            status = "".join(
                f'<div class="ms-status-row"><span class="ms-status-dot" style="background:{"#4FAE8A" if ok else "#D46A6A"}">'
                f'</span>{name}<span class="ms-status-val">{"Connected" if ok else "Offline"}</span></div>'
                for name, ok in services
            )
            st.html(f'<div class="ms-status"><div class="ms-status-title">System status</div>{status}'
                    '<div class="ms-status-note">Every prescription is checked by the database trigger; '
                    'permissions are enforced by PostgreSQL.</div></div>')


@st.cache_data(ttl=30, show_spinner=False)
def _mongo_reachable() -> bool:
    try:
        with MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=800) as client:
            client.admin.command("ping")
    except PyMongoError:
        return False
    return True
