"""Tests for the patient role (sql/roles.sql): Row-Level Security and column grants.

Each test patient gets a temporary pt_<id> login, created by ms_admin with a random
password and dropped again afterwards, so the demo data and roles stay as they were.
Run from the repo root:  python -m pytest
"""
import datetime
import secrets

import psycopg
import pytest

from medisentinel import db


@pytest.fixture(scope="module")
def doctor():
    with db.connect_as("ms_doctor") as conn:
        yield conn


@pytest.fixture(scope="module")
def admin():
    with db.connect_as("ms_admin") as conn:
        yield conn


def _med(conn, name):
    return next(m["med_id"] for m in db.list_medications(conn, name) if m["name"] == name)


def _delete_patient(admin, patient_id):
    with admin.transaction():
        admin.execute("DELETE FROM Alert_Log WHERE item_id IN (SELECT pi.item_id FROM Prescription_Item pi "
                      "JOIN Prescription p USING (prescription_id) WHERE p.patient_id = %s)", (patient_id,))
        admin.execute("DELETE FROM Prescription_Item WHERE prescription_id IN "
                      "(SELECT prescription_id FROM Prescription WHERE patient_id = %s)", (patient_id,))
        for table in ("Prescription", "Allergy", "Patient_Condition", "Patient"):
            admin.execute(f"DELETE FROM {table} WHERE patient_id = %s", (patient_id,))


@pytest.fixture(scope="module")
def two_patients(doctor, admin):
    """Two patients with a Warfarin + Aspirin prescription each (so each has alerts)."""
    doctor_id = db.list_doctors(doctor)[0]["doctor_id"]
    items = [{"med_id": _med(doctor, "Warfarin"), "dose": "5 mg", "frequency": "once daily"},
             {"med_id": _med(doctor, "Aspirin"), "dose": "75 mg", "frequency": "once daily"}]
    ids = []
    for name in ("Patient Role A", "Patient Role B"):
        pid = db.add_patient(admin, name, datetime.date(1970, 1, 1), "F", "normal", "normal",
                             conditions=["peptic ulcer"], allergies=[(_med(doctor, "Amoxicillin"), "rash")]
                             if name.endswith("A") else [])
        db.create_prescription(doctor, pid, doctor_id, items)
        ids.append(pid)
    yield ids
    for pid in ids:
        db.remove_patient_login(admin, pid)
        _delete_patient(admin, pid)


@pytest.fixture(scope="module")
def patient(admin, two_patients):
    """Signed in as the first test patient, through their own pt_<id> login."""
    password = secrets.token_urlsafe(16)
    login = db.set_patient_login(admin, two_patients[0], password)
    with db.connect(login, password) as conn:
        yield conn


def test_patient_login_is_recognised(patient, two_patients):
    assert db.role_of(patient) == "patient"
    assert db.my_patient_id(patient) == two_patients[0]


def test_patient_sees_only_their_own_rows(patient, two_patients):
    own, other = two_patients
    for table in ("Patient", "Patient_Condition", "Allergy", "Prescription"):
        ids = {r["patient_id"] for r in patient.execute(f"SELECT patient_id FROM {table}").fetchall()}
        assert ids == {own}, table
    assert db.patient_profile(patient, other) is None
    assert patient.execute("SELECT count(*) AS n FROM Prescription_Item").fetchone()["n"] == 2
    alerts = db.my_alerts(patient)
    assert alerts and len(alerts) == len({a["alert_id"] for a in alerts})


def test_patient_profile_and_prescriptions(patient, two_patients):
    profile = db.patient_profile(patient, two_patients[0])
    assert profile["conditions"] == ["peptic ulcer"]
    assert [a["substance"] for a in profile["allergies"]] == ["Amoxicillin"]
    assert len(db.my_prescriptions(patient)) == 1


@pytest.mark.parametrize("statement", [
    "INSERT INTO Patient(full_name, date_of_birth) VALUES ('X', '2000-01-01')",
    "UPDATE Patient SET full_name = 'X'",
    "DELETE FROM Allergy",
    "UPDATE Alert_Log SET overridden = TRUE",
    "INSERT INTO Interaction(med_id_1, med_id_2) VALUES (1, 2)",
])
def test_patient_cannot_write(patient, statement):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        patient.execute(statement)


@pytest.mark.parametrize("column", ["override_reason", "risk_score"])
def test_patient_cannot_read_clinical_notes(patient, column):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        patient.execute(f"SELECT {column} FROM Alert_Log")


@pytest.mark.parametrize("table", ["Interaction", "Contraindication", "Adverse_Signal", "v_active_alerts"])
def test_patient_cannot_read_other_tables(patient, table):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        patient.execute(f"SELECT 1 FROM {table}")


def test_staff_still_see_every_patient(doctor, admin, two_patients):
    for conn in (doctor, admin):
        ids = {r["patient_id"] for r in conn.execute("SELECT patient_id FROM Patient").fetchall()}
        assert set(two_patients) <= ids and len(ids) > 2


def test_trigger_still_sees_everything(doctor, patient, two_patients):
    """The safety trigger (SECURITY DEFINER) is not limited by RLS: a new risky item raises an alert,
    and the patient sees it on their own page."""
    before = len(db.my_alerts(patient))
    doctor_id = db.list_doctors(doctor)[0]["doctor_id"]
    _, alerts = db.create_prescription(doctor, two_patients[0], doctor_id,
                                       [{"med_id": _med(doctor, "Amoxicillin"), "dose": "500 mg",
                                         "frequency": "twice daily"}])
    assert ("ALLERGY", "MAJOR") in {(a["alert_type"], a["severity"]) for a in alerts}
    assert len(db.my_alerts(patient)) == before + len(alerts)


def test_unknown_patient_and_short_password_are_rejected(admin):
    with pytest.raises(ValueError):
        db.set_patient_login(admin, 1, "short")
    with pytest.raises(ValueError):
        db.set_patient_login(admin, 999999, "long enough password")


def test_other_staff_cannot_create_patient_logins(doctor, two_patients):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.set_patient_login(doctor, two_patients[1], "long enough password")
