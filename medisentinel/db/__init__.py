"""PostgreSQL functions shared by the app, the scripts and the tests.

Every function takes a connection from connect(). The role that logged in on that
connection (ms_doctor, ms_pharmacist, ms_admin, or a patient login pt_<id>) decides what the database allows,
so permissions are enforced by PostgreSQL itself (see sql/roles.sql).
Rows come back as dicts. All values are passed as query parameters, never pasted
into the SQL text, which rules out SQL injection.
"""
import re

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from medisentinel import config

ROLES = {"ms_doctor": "doctor", "ms_pharmacist": "pharmacist", "ms_admin": "admin"}
PATIENT_LOGIN = re.compile(r"^pt_(\d+)$")  # pt_7 is the login of patient 7
_PRESCRIBE_LOCK = 1  # namespace for the per-patient advisory lock

# Keep the read path available before the matching PostgreSQL view is installed.
ACTIVE_MEDICATION_SQL = """
    SELECT p.patient_id, i.med_id, i.dose, i.frequency
    FROM Prescription p JOIN Prescription_Item i USING (prescription_id)
    WHERE p.status = 'ACTIVE'
      AND (i.start_date IS NULL OR i.start_date <= CURRENT_DATE)
      AND (i.end_date IS NULL OR i.end_date >= CURRENT_DATE)
"""


def connect(username, password):
    """Log in as a PostgreSQL role. A wrong username/password raises psycopg.OperationalError.

    Autocommit is on, so reads need no commit; every write below wraps its statements
    in conn.transaction(), which commits them together or rolls all of them back.
    """
    return psycopg.connect(host=config.PG_HOST, port=config.PG_PORT, dbname=config.PG_DB,
                           user=username, password=password, row_factory=dict_row, autocommit=True,
                           connect_timeout=5)


def connect_as(role):
    """Log in with a role password from .env (for scripts and tests; the app uses connect())."""
    password = config.ROLE_PASSWORDS.get(role)
    if not password:
        raise RuntimeError(f"no password for {role} in .env")
    return connect(role, password)


def role_of(conn):
    """'doctor', 'pharmacist', 'admin' or 'patient' for the logged-in role, None for any other login.

    A patient is a pt_<patient_id> login that is a member of the ms_patient group role.
    """
    user = conn.info.user
    if user in ROLES:
        return ROLES[user]
    if PATIENT_LOGIN.match(user) and conn.execute(
            "SELECT pg_has_role(current_user, 'ms_patient', 'MEMBER') AS ok").fetchone()["ok"]:
        return "patient"
    return None


def patient_login_name(patient_id):
    return f"pt_{int(patient_id)}"


def my_patient_id(conn):
    """The patient_id of a signed-in patient (from the login name), None for staff."""
    match = PATIENT_LOGIN.match(conn.info.user)
    return int(match.group(1)) if match else None


def my_alerts(conn):
    """Safety alerts on the signed-in patient's own prescriptions, newest first.

    Lists its columns: a patient may not read override_reason or risk_score, and
    Row-Level Security already limits the rows to this patient's own.
    """
    return conn.execute(
        "SELECT a.alert_id, m.name AS medication, a.alert_type, a.severity, a.message, "
        "       a.created_at, a.overridden "
        "FROM Alert_Log a "
        "JOIN Prescription_Item pi ON pi.item_id = a.item_id "
        "JOIN Medication m ON m.med_id = pi.med_id "
        "ORDER BY a.created_at DESC").fetchall()


def my_prescriptions(conn):
    """The signed-in patient's prescriptions with doctor and medicines (RLS keeps them to their own)."""
    return conn.execute(
        "SELECT p.prescription_id, p.prescribed_date, p.status, d.full_name AS doctor, "
        "       string_agg(m.name || ' ' || coalesce(pi.dose, '') || "
        "                  coalesce(' · ' || pi.frequency, ''), ', ' ORDER BY m.name) AS medicines "
        "FROM Prescription p "
        "JOIN Doctor d ON d.doctor_id = p.doctor_id "
        "JOIN Prescription_Item pi ON pi.prescription_id = p.prescription_id "
        "JOIN Medication m ON m.med_id = pi.med_id "
        "GROUP BY p.prescription_id, d.full_name "
        "ORDER BY p.prescribed_date DESC, p.prescription_id DESC").fetchall()


def patient_login_exists(conn, patient_id):
    return conn.execute("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname = %s) AS ok",
                        (patient_login_name(patient_id),)).fetchone()["ok"]


def set_patient_login(conn, patient_id, password):
    """Create the login pt_<patient_id> (or reset its password). Run as ms_admin.

    Returns the login name. Raises ValueError for a short password or an unknown patient.
    """
    if not password or len(password) < 8:
        raise ValueError("the password needs at least 8 characters")
    if conn.execute("SELECT 1 FROM Patient WHERE patient_id = %s", (patient_id,)).fetchone() is None:
        raise ValueError("no such patient")
    name = patient_login_name(patient_id)
    # role names and passwords cannot be query parameters in CREATE/ALTER ROLE,
    # so they are quoted safely by psycopg.sql instead of pasted into the text
    if patient_login_exists(conn, patient_id):
        statement = sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}")
    else:
        statement = sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE ms_patient")
    conn.execute(statement.format(sql.Identifier(name), sql.Literal(password)))
    return name


def remove_patient_login(conn, patient_id):
    """Drop the patient's login (their data stays). Returns False if they had none."""
    if not patient_login_exists(conn, patient_id):
        return False
    conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(patient_login_name(patient_id))))
    return True


def list_doctors(conn):
    return conn.execute("SELECT doctor_id, full_name, specialty FROM Doctor ORDER BY full_name").fetchall()


def list_patients(conn):
    return conn.execute(
        "SELECT patient_id, full_name, date_of_birth, gender FROM Patient ORDER BY full_name").fetchall()


def list_medications(conn, search=""):
    """Medications whose brand or generic name contains `search` (case-insensitive)."""
    pattern = f"%{search}%"
    return conn.execute(
        "SELECT med_id, name, generic_name FROM Medication "
        "WHERE name ILIKE %s OR generic_name ILIKE %s ORDER BY name", (pattern, pattern)).fetchall()


def list_conditions(conn):
    """Condition names known to the system (from contraindication rules and existing patients)."""
    rows = conn.execute("SELECT condition_name FROM Contraindication UNION "
                        "SELECT condition_name FROM Patient_Condition ORDER BY 1").fetchall()
    return [row["condition_name"] for row in rows]


def add_patient(conn, full_name, dob, gender, renal, hepatic, conditions=(), allergies=()):
    """Save a patient with their conditions and allergies as one transaction; returns patient_id.

    conditions: condition names. allergies: (med_id, reaction) pairs.
    """
    with conn.transaction():
        patient_id = conn.execute(
            "INSERT INTO Patient(full_name, date_of_birth, gender, renal_function, hepatic_function) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING patient_id",
            (full_name, dob, gender, renal, hepatic)).fetchone()["patient_id"]
        for condition in conditions:
            conn.execute("INSERT INTO Patient_Condition(patient_id, condition_name) VALUES (%s, %s) "
                         "ON CONFLICT DO NOTHING", (patient_id, condition.strip()))
        for med_id, reaction in allergies:
            conn.execute("INSERT INTO Allergy(patient_id, med_id, reaction) VALUES (%s, %s, %s)",
                         (patient_id, med_id, reaction))
    return patient_id


def create_prescription(conn, patient_id, doctor_id, items):
    """Save a prescription and all its medicines as one transaction.

    items: dicts with med_id, dose and frequency. The safety trigger checks each item as it
    is inserted; returns (prescription_id, alerts the trigger raised for this prescription).
    If any item fails, nothing is saved.

    Prescriptions for the same patient are serialised with an advisory lock, so two doctors
    prescribing at the same moment always see each other's medicines.
    """
    if not items:
        raise ValueError("a prescription needs at least one medicine")
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s::int, %s::int)", (_PRESCRIBE_LOCK, patient_id))
        prescription_id = conn.execute(
            "INSERT INTO Prescription(patient_id, doctor_id) VALUES (%s, %s) RETURNING prescription_id",
            (patient_id, doctor_id)).fetchone()["prescription_id"]
        item_ids = [
            conn.execute(
                "INSERT INTO Prescription_Item(prescription_id, med_id, dose, frequency) "
                "VALUES (%s, %s, %s, %s) RETURNING item_id",
                (prescription_id, item["med_id"], item["dose"], item["frequency"])).fetchone()["item_id"]
            for item in items
        ]
        alerts = conn.execute(
            "SELECT a.alert_id, m.name AS medication, a.alert_type, a.severity, a.message "
            "FROM Alert_Log a "
            "JOIN Prescription_Item pi ON pi.item_id = a.item_id "
            "JOIN Medication m ON m.med_id = pi.med_id "
            "WHERE a.item_id = ANY(%s) ORDER BY a.alert_id", (item_ids,)).fetchall()
    return prescription_id, alerts


def get_active_alerts(conn, patient_id=None, *, limit=None, priority=False):
    """Return active alerts with their patient and prescription context."""
    return conn.execute("""
        SELECT v.*, p.patient_id, p.prescription_id, a.risk_score
        FROM v_active_alerts v
        JOIN Alert_Log a ON a.alert_id = v.alert_id
        JOIN Prescription_Item pi ON pi.item_id = a.item_id
        JOIN Prescription p ON p.prescription_id = pi.prescription_id
        WHERE (%(patient)s::int IS NULL OR p.patient_id = %(patient)s)
        ORDER BY CASE WHEN %(priority)s THEN
            CASE v.severity WHEN 'MAJOR' THEN 1 WHEN 'MODERATE' THEN 2 WHEN 'MINOR' THEN 3 ELSE 4 END
        END, v.created_at DESC NULLS LAST, v.alert_id DESC
        LIMIT %(limit)s
    """, {"patient": patient_id, "priority": priority, "limit": limit}).fetchall()


def override_alert(conn, alert_id, reason):
    """Mark an alert as overridden, keeping the reason as an audit trail.

    Returns False if the alert does not exist or was already overridden.
    """
    if not reason or not reason.strip():
        raise ValueError("an override needs a reason")
    with conn.transaction():
        updated = conn.execute(
            "UPDATE Alert_Log SET overridden = TRUE, override_reason = %s "
            "WHERE alert_id = %s AND NOT overridden", (reason.strip(), alert_id)).rowcount
    return updated == 1


# ---------- read-only summaries for the app's dashboard and detail panels ----------

def dashboard_counts(conn):
    """Headline numbers: patients, doctors, medications, prescriptions and alert totals."""
    return conn.execute(
        "SELECT (SELECT count(*) FROM Patient)      AS patients, "
        "       (SELECT count(*) FROM Doctor)       AS doctors, "
        "       (SELECT count(*) FROM Medication)   AS medications, "
        "       (SELECT count(*) FROM Prescription) AS prescriptions, "
        "       (SELECT count(*) FROM v_active_alerts) AS active_alerts, "
        "       (SELECT count(*) FROM v_active_alerts WHERE severity = 'MAJOR') AS major_alerts, "
        "       (SELECT count(*) FROM v_active_alerts v JOIN Alert_Log a USING (alert_id) "
        "        WHERE a.risk_score >= 0.66) AS high_risk_alerts, "
        "       count(*) FILTER (WHERE overridden)                          AS overridden_alerts "
        "FROM Alert_Log").fetchone()


def alert_breakdown(conn):
    """Active alerts counted by type and severity (for the dashboard chart)."""
    return conn.execute(
        "SELECT alert_type, severity, count(*) AS n FROM v_active_alerts "
        "GROUP BY alert_type, severity ORDER BY alert_type, severity").fetchall()


def weekly_activity(conn, weeks):
    """Prescription and alert totals by calendar week, including empty weeks."""
    return conn.execute("""
        WITH bounds AS (
            SELECT date_trunc('week', CURRENT_DATE) AS end_week,
                   date_trunc('week', CURRENT_DATE) - (%(weeks)s - 1) * interval '1 week' AS start_week
        ), prescriptions AS (
            SELECT date_trunc('week', prescribed_date) AS week, count(*) AS total
            FROM Prescription, bounds WHERE prescribed_date >= start_week AND prescribed_date <= CURRENT_DATE
            GROUP BY 1
        ), alerts AS (
            SELECT date_trunc('week', created_at) AS week, count(*) AS total
            FROM Alert_Log, bounds WHERE created_at >= start_week AND created_at < CURRENT_DATE + 1
            GROUP BY 1
        )
        SELECT weeks.week::date, coalesce(prescriptions.total, 0) AS prescriptions,
               coalesce(alerts.total, 0) AS alerts
        FROM bounds, generate_series(start_week, end_week, interval '1 week') weeks(week)
        LEFT JOIN prescriptions USING (week) LEFT JOIN alerts USING (week)
        ORDER BY weeks.week
    """, {"weeks": weeks}).fetchall()


def recent_prescriptions(conn, limit=10, patient_id=None, *, status=None, search="", prescription_id=None):
    """Newest prescriptions with their medicines and how many alerts each raised."""
    return conn.execute(
        "SELECT p.prescription_id, p.prescribed_date, p.status, pt.full_name AS patient, "
        "       d.full_name AS doctor, "
        "       string_agg(m.name || ' ' || coalesce(pi.dose, ''), ', ' ORDER BY m.name) AS medicines, "
        "       (SELECT count(*) FROM Alert_Log a JOIN Prescription_Item x ON x.item_id = a.item_id "
        "         WHERE x.prescription_id = p.prescription_id) AS alerts "
        "FROM Prescription p "
        "JOIN Patient pt ON pt.patient_id = p.patient_id "
        "JOIN Doctor d ON d.doctor_id = p.doctor_id "
        "JOIN Prescription_Item pi ON pi.prescription_id = p.prescription_id "
        "JOIN Medication m ON m.med_id = pi.med_id "
        "WHERE (%(patient)s::int IS NULL OR p.patient_id = %(patient)s) "
        "AND (%(status)s::text IS NULL OR p.status = %(status)s) "
        "AND (%(prescription)s::int IS NULL OR p.prescription_id = %(prescription)s) "
        "GROUP BY p.prescription_id, pt.full_name, d.full_name "
        "HAVING (%(search)s = '' OR strpos(lower(concat_ws(' ', p.prescription_id, pt.full_name, "
        "d.full_name, string_agg(m.name, ' '))), lower(%(search)s)) > 0) "
        "ORDER BY p.prescription_id DESC LIMIT %(limit)s",
        {"patient": patient_id, "limit": limit, "status": status, "search": search.strip(),
         "prescription": prescription_id}).fetchall()


def prescription_details(conn, prescription_id):
    """Return line items and their recorded alerts for one prescription."""
    items = conn.execute("""
        SELECT m.name AS medication, i.dose, i.frequency, i.start_date, i.end_date
        FROM Prescription_Item i JOIN Medication m USING (med_id)
        WHERE i.prescription_id = %s ORDER BY i.item_id
    """, (prescription_id,)).fetchall()
    alerts = conn.execute("""
        SELECT a.alert_id, a.alert_type, a.severity, a.message, a.overridden,
               a.risk_score, m.name AS medication
        FROM Alert_Log a JOIN Prescription_Item i USING (item_id) JOIN Medication m USING (med_id)
        WHERE i.prescription_id = %s ORDER BY a.alert_id
    """, (prescription_id,)).fetchall()
    return items, alerts


# Active ingredients of a medicine, first word each: 'sitagliptin and metformin hydrochloride' -> sitagliptin, metformin
_INGREDIENTS = r"""
    SELECT split_part(regexp_replace(btrim(part), '^(sodium|potassium|calcium|magnesium|zinc|ferrous)\s+', ''), ' ', 1)
    FROM regexp_split_to_table(lower(coalesce({0}.generic_name, {0}.name)), '\s*(,|;|/|\mand\M)\s*') part
    WHERE btrim(part) <> ''
"""


def dispense_list(conn, patient_id):
    """Every prescribed medicine of one patient with what the pharmacist can do: SELL, ASK or STOP.

    STOP: the order is stopped, not started yet or finished. ASK: an alert has not been overridden by a doctor,
    or the medicine shares an ingredient with a recorded allergy (the trigger matches only the same medicine).
    SELL: neither. Nothing is written.
    """
    return conn.execute(f"""
        SELECT p.prescription_id, p.prescribed_date, d.full_name AS doctor, m.name AS medicine,
               i.dose, i.frequency,
               CASE WHEN p.status <> 'ACTIVE' OR i.start_date > CURRENT_DATE OR i.end_date < CURRENT_DATE THEN 'STOP'
                    WHEN a.open_alerts > 0 OR s.allergy IS NOT NULL THEN 'ASK'
                    ELSE 'SELL' END AS decision,
               CASE WHEN p.status <> 'ACTIVE' THEN 'Prescription was stopped'
                    WHEN i.start_date > CURRENT_DATE THEN 'Starts on ' || to_char(i.start_date, 'DD Mon YYYY')
                    WHEN i.end_date < CURRENT_DATE THEN 'Ended on ' || to_char(i.end_date, 'DD Mon YYYY')
                    WHEN a.open_alerts > 0 THEN a.open_messages
                    WHEN s.allergy IS NOT NULL THEN 'Same ingredient as allergy: ' || s.allergy
                    WHEN a.reasons IS NOT NULL THEN 'Doctor override recorded: ' || a.reasons
                    ELSE 'No safety alert' END AS reason
        FROM Prescription p
        JOIN Doctor d USING (doctor_id)
        JOIN Prescription_Item i USING (prescription_id)
        JOIN Medication m USING (med_id)
        CROSS JOIN LATERAL (
            SELECT count(*) FILTER (WHERE NOT overridden) AS open_alerts,
                   string_agg(message, '; ' ORDER BY alert_id) FILTER (WHERE NOT overridden) AS open_messages,
                   string_agg(override_reason, '; ' ORDER BY alert_id) FILTER (WHERE overridden) AS reasons
            FROM Alert_Log WHERE item_id = i.item_id
        ) a
        CROSS JOIN LATERAL (
            SELECT string_agg(DISTINCT am.name, ', ') AS allergy
            FROM Allergy al JOIN Medication am ON am.med_id = al.med_id
            WHERE al.patient_id = p.patient_id AND am.med_id <> m.med_id
              AND EXISTS ({_INGREDIENTS.format('m')} INTERSECT {_INGREDIENTS.format('am')})
        ) s
        WHERE p.patient_id = %s
        ORDER BY p.prescription_id DESC, i.item_id
    """, (patient_id,)).fetchall()


def patient_profile(conn, patient_id):
    """One patient with the facts the safety trigger checks: conditions, allergies, active medicines.

    Returns None if there is no such patient.
    """
    patient = conn.execute(
        "SELECT patient_id, full_name, date_of_birth, gender, renal_function, hepatic_function "
        "FROM Patient WHERE patient_id = %s", (patient_id,)).fetchone()
    if patient is None:
        return None
    patient["conditions"] = [r["condition_name"] for r in conn.execute(
        "SELECT condition_name FROM Patient_Condition WHERE patient_id = %s ORDER BY 1",
        (patient_id,)).fetchall()]
    patient["allergies"] = conn.execute(
        "SELECT a.med_id, coalesce(m.name, a.substance) AS substance, a.reaction FROM Allergy a "
        "LEFT JOIN Medication m ON m.med_id = a.med_id WHERE a.patient_id = %s ORDER BY 1",
        (patient_id,)).fetchall()
    patient["active_medicines"] = conn.execute(f"""
        SELECT DISTINCT m.name, active.dose, active.frequency
        FROM ({ACTIVE_MEDICATION_SQL}) active JOIN Medication m USING (med_id)
        WHERE active.patient_id = %s ORDER BY m.name
    """, (patient_id,)).fetchall()
    return patient


def get_overridden_alerts(conn, limit=50):
    """Audit trail: alerts a doctor overrode, with the reason given."""
    return conn.execute(
        "SELECT a.alert_id, pt.full_name AS patient, m.name AS medication, a.alert_type, "
        "       a.severity, a.message, a.override_reason, a.created_at, "
        "       (to_jsonb(a)->>'overridden_at')::timestamptz AS overridden_at, "
        "       to_jsonb(a)->>'overridden_by' AS overridden_by "
        "FROM Alert_Log a "
        "JOIN Prescription_Item pi ON pi.item_id = a.item_id "
        "JOIN Prescription p ON p.prescription_id = pi.prescription_id "
        "JOIN Patient pt ON pt.patient_id = p.patient_id "
        "JOIN Medication m ON m.med_id = pi.med_id "
        "WHERE a.overridden ORDER BY overridden_at DESC NULLS LAST, a.alert_id DESC LIMIT %s",
        (limit,)).fetchall()


def list_signals(conn, limit=20, *, search="", min_reports=None):
    """Return matching adverse-reaction signals ordered by PRR."""
    return conn.execute(
        "SELECT m.name AS medication, s.reaction_term, s.report_count, s.prr, s.ror, s.evans_flag "
        "FROM Adverse_Signal s JOIN Medication m ON m.med_id = s.med_id "
        "WHERE (%(search)s = '' OR strpos(lower(concat_ws(' ', m.name, m.generic_name, s.reaction_term)), "
        "lower(%(search)s)) > 0) AND (%(minimum)s::int IS NULL OR s.report_count >= %(minimum)s) "
        "ORDER BY s.prr DESC NULLS LAST, s.signal_id LIMIT %(limit)s",
        {"limit": limit, "search": search.strip(), "minimum": min_reports}).fetchall()


def preview_conflicts(conn, patient_id, med_ids):
    """Preview safety rules for medication lines starting today without saving an order."""
    new_meds = list(dict.fromkeys(med_id for med_id in med_ids if med_id is not None))
    if not new_meds or patient_id is None:
        return []
    return conn.execute("""
        WITH candidates AS (
            SELECT unnest(%(meds)s::int[]) AS med_id
        ), regimen AS (
            SELECT med_id FROM candidates
            UNION
            SELECT i.med_id FROM Prescription_Item i JOIN Prescription p USING (prescription_id)
            WHERE p.patient_id = %(patient)s AND p.status = 'ACTIVE'
              AND (i.end_date IS NULL OR i.end_date >= CURRENT_DATE)
        )
        SELECT 'INTERACTION' AS alert_type, i.severity, m1.name || ' + ' || m2.name AS medication,
               coalesce(i.mechanism, 'Known drug interaction') AS message
        FROM Interaction i
        JOIN Medication m1 ON m1.med_id = i.med_id_1
        JOIN Medication m2 ON m2.med_id = i.med_id_2
        WHERE (i.med_id_1 IN (SELECT med_id FROM candidates) AND i.med_id_2 IN (SELECT med_id FROM regimen))
           OR (i.med_id_2 IN (SELECT med_id FROM candidates) AND i.med_id_1 IN (SELECT med_id FROM regimen))
        UNION ALL
        SELECT 'CONTRA', c.severity, m.name, 'Contraindicated for condition: ' || c.condition_name
        FROM Contraindication c JOIN Medication m USING (med_id)
        WHERE c.med_id IN (SELECT med_id FROM candidates)
          AND EXISTS (SELECT FROM Patient_Condition pc WHERE pc.patient_id = %(patient)s
                      AND lower(btrim(pc.condition_name)) = lower(btrim(c.condition_name)))
        UNION ALL
        SELECT 'ALLERGY', 'MAJOR', m.name, 'Patient allergy: ' || coalesce(nullif(btrim(a.reaction), ''),
                                                                         'reaction not recorded')
        FROM Allergy a JOIN Medication m USING (med_id)
        WHERE a.patient_id = %(patient)s AND a.med_id IN (SELECT med_id FROM candidates)
        ORDER BY severity, alert_type, medication
    """, {"meds": new_meds, "patient": patient_id}).fetchall()


def preview_duplicate_therapy(conn, patient_id, med_ids):
    """Preview the installed duplicate-class trigger for medicines starting today."""
    new_meds = list(dict.fromkeys(med_id for med_id in med_ids if med_id is not None))
    if not new_meds or patient_id is None:
        return []
    return conn.execute("""
        WITH candidates AS (
            SELECT m.med_id, m.name, nullif(btrim(m.drug_class), '') AS drug_class, picked.position
            FROM unnest(%(meds)s::int[]) WITH ORDINALITY AS picked(med_id, position)
            JOIN Medication m ON m.med_id = picked.med_id
        ), regimen AS (
            SELECT i.med_id, m.drug_class
            FROM Prescription p JOIN Prescription_Item i USING (prescription_id)
            JOIN Medication m USING (med_id)
            WHERE p.patient_id = %(patient)s AND p.status = 'ACTIVE'
              AND (i.start_date IS NULL OR i.start_date <= CURRENT_DATE)
              AND (i.end_date IS NULL OR i.end_date >= CURRENT_DATE)
        )
        SELECT 'DUPLICATE_THERAPY' AS alert_type, 'MODERATE' AS severity,
               c.name AS medication, 'Overlapping medicines in class: ' || c.drug_class AS message
        FROM candidates c
        WHERE c.drug_class IS NOT NULL AND EXISTS (
            SELECT FROM regimen r WHERE r.med_id <> c.med_id
              AND lower(btrim(r.drug_class)) = lower(c.drug_class)
            UNION ALL
            SELECT FROM candidates other WHERE other.position < c.position
              AND lower(other.drug_class) = lower(c.drug_class)
        )
        ORDER BY c.name
    """, {"meds": new_meds, "patient": patient_id}).fetchall()


def daily_activity(conn, days=14):
    """Prescriptions written and alerts raised per day for the last `days` days (zero-filled)."""
    return conn.execute(
        "WITH d AS (SELECT generate_series(CURRENT_DATE - (%(days)s - 1) * INTERVAL '1 day', CURRENT_DATE, "
        "                                  INTERVAL '1 day')::date AS day) "
        "SELECT d.day, "
        "       (SELECT count(*) FROM Prescription p WHERE p.prescribed_date = d.day) AS prescriptions, "
        "       (SELECT count(*) FROM Alert_Log a WHERE a.created_at >= d.day AND a.created_at < d.day + 1) AS alerts "
        "FROM d ORDER BY d.day", {"days": days}).fetchall()


def top_alert_medicines(conn, limit=6):
    """Medicines with the most active alerts, with how many of those are major."""
    return conn.execute(
        "SELECT m.name AS medication, count(*) AS alerts, "
        "       count(*) FILTER (WHERE a.severity = 'MAJOR') AS major "
        "FROM v_active_alerts v JOIN Alert_Log a USING (alert_id) JOIN Prescription_Item pi ON pi.item_id = a.item_id "
        "JOIN Medication m ON m.med_id = pi.med_id "
        "GROUP BY m.name ORDER BY alerts DESC, major DESC, m.name LIMIT %s",
        (limit,)).fetchall()
