"""Patient portal boundary. Authentication and clinical reads use different PostgreSQL roles."""
from contextlib import contextmanager
import os
import re
from secrets import token_hex

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError

from medisentinel import db

HASHER = PasswordHasher()
DUMMY_HASH = HASHER.hash(token_hex(32))


def connect(role):
    variable = {"ms_portal_auth": "MS_PORTAL_AUTH_PASSWORD",
                "ms_patient_portal": "MS_PATIENT_PORTAL_PASSWORD"}[role]
    credential = os.getenv(variable)
    if not credential:
        raise RuntimeError("Portal service credentials are unavailable")
    return db.connect(role, credential)


def matches(encoded, password):
    try:
        return HASHER.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def authenticate(username, password):
    username = username.strip().lower()
    allowed = re.fullmatch(r"[a-z0-9_.-]{3,64}", username) and 0 < len(password) <= 128
    token = token_hex(32)
    with connect("ms_portal_auth") as conn, conn.transaction():
        account = conn.execute("SELECT * FROM ms_portal.lookup_login(%s)",
                               (username if allowed else "",)).fetchone()
        valid = matches(account["password_hash"] if account else DUMMY_HASH, password[:128])
        login = conn.execute("SELECT ms_portal.finish_login(%s,%s,%s) AS accepted", (
            account["account_id"] if account else None, bool(allowed and valid and account), token,
        )).fetchone()["accepted"]
        return token if login else None


def session_info(token):
    with connect("ms_portal_auth") as conn:
        return conn.execute("SELECT patient_id,must_change_password FROM ms_portal.session_account(%s)",
                            (token,)).fetchone()


def change_password(token, old, new):
    if not 12 <= len(new) <= 128 or len(old) > 128 or new == old:
        return False
    with connect("ms_portal_auth") as conn, conn.transaction():
        account = conn.execute("SELECT password_hash FROM ms_portal.session_account(%s)", (token,)).fetchone()
        if not account or not matches(account["password_hash"], old):
            return False
        return conn.execute("SELECT ms_portal.change_password(%s,%s) AS changed",
                            (token, HASHER.hash(new))).fetchone()["changed"]


def logout(token):
    with connect("ms_portal_auth") as conn:
        conn.execute("SELECT ms_portal.end_session(%s)", (token,))


@contextmanager
def access(token):
    with connect("ms_patient_portal") as conn, conn.transaction():
        conn.execute("SELECT ms_portal.enter(%s)", (token,))
        yield conn


def medications(conn):
    conn.execute("SELECT ms_portal.record_medication_view()")
    return conn.execute("""
        SELECT med_id,name,generic_name,dose,frequency,start_date,end_date,prescriber,specialty,status,active
        FROM ms_portal.v_medications ORDER BY active DESC,start_date DESC NULLS LAST,name,item_id
    """).fetchall()


def notes(conn):
    return conn.execute("SELECT medication,note,created_at FROM ms_portal.v_safety_notes "
                        "ORDER BY created_at DESC NULLS LAST,alert_id DESC").fetchall()


def conditions_and_allergies(conn):
    conditions = conn.execute("SELECT condition_name FROM ms_portal.v_conditions ORDER BY condition_name").fetchall()
    allergies = conn.execute("SELECT substance,reaction FROM ms_portal.v_allergies ORDER BY substance").fetchall()
    return conditions, allergies


def feedback(conn, message):
    conn.execute("SELECT ms_portal.submit_feedback(%s)", (message,))


def report(conn, medicine, onset, symptoms):
    conn.execute("SELECT ms_portal.submit_report(%s,%s,%s)", (medicine, onset, symptoms))
