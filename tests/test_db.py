"""Tests for medisentinel.db against the local medisentinel database (after schema + seed + roles).

Every test cleans up the rows it creates, so the demo data stays as it was.
Run from the repo root:  python -m pytest
"""
import datetime

import psycopg
import pytest

from medisentinel import db


@pytest.fixture(scope="module")
def doctor():
    with db.connect_as("ms_doctor") as conn:
        yield conn


@pytest.fixture(scope="module")
def pharmacist():
    with db.connect_as("ms_pharmacist") as conn:
        yield conn


@pytest.fixture(scope="module")
def admin():
    with db.connect_as("ms_admin") as conn:
        yield conn


@pytest.fixture
def med(doctor):
    """med_id by medication name (from the demo seed)."""
    return lambda name: next(m["med_id"] for m in db.list_medications(doctor, name) if m["name"] == name)


@pytest.fixture
def new_patient(doctor, admin):
    """A patient with a peptic ulcer, removed again (with everything that refers to them) after the test."""
    patient_id = db.add_patient(admin, "Test Patient", datetime.date(1960, 5, 1), "M", "normal", "normal",
                                conditions=["peptic ulcer"])
    yield patient_id
    with admin.transaction():
        admin.execute("DELETE FROM Alert_Log WHERE item_id IN (SELECT pi.item_id FROM Prescription_Item pi "
                      "JOIN Prescription p USING (prescription_id) WHERE p.patient_id = %s)", (patient_id,))
        admin.execute("DELETE FROM Prescription_Item WHERE prescription_id IN "
                      "(SELECT prescription_id FROM Prescription WHERE patient_id = %s)", (patient_id,))
        for table in ("Prescription", "Allergy", "Patient_Condition", "Patient"):
            admin.execute(f"DELETE FROM {table} WHERE patient_id = %s", (patient_id,))


def first_doctor(conn):
    return db.list_doctors(conn)[0]["doctor_id"]


def test_lists_for_the_forms(doctor):
    assert "peptic ulcer" in db.list_conditions(doctor)
    assert any(m["name"] == "Aspirin" for m in db.list_medications(doctor, "asp"))
    assert db.list_doctors(doctor) and db.list_patients(doctor)


def test_roles_are_recognised(doctor, pharmacist, admin):
    assert (db.role_of(doctor), db.role_of(pharmacist), db.role_of(admin)) == ("doctor", "pharmacist", "admin")


def test_prescription_raises_safety_alerts(doctor, med, new_patient):
    items = [{"med_id": med("Warfarin"), "dose": "5 mg", "frequency": "once daily"},
             {"med_id": med("Aspirin"), "dose": "75 mg", "frequency": "once daily"}]
    prescription_id, alerts = db.create_prescription(doctor, new_patient, first_doctor(doctor), items)
    found = {(a["alert_type"], a["severity"]) for a in alerts}
    assert prescription_id > 0
    assert ("INTERACTION", "MAJOR") in found  # Warfarin + Aspirin
    assert ("CONTRA", "MAJOR") in found       # Aspirin with peptic ulcer
    assert len(db.get_active_alerts(doctor, new_patient)) == len(alerts)


def test_failed_item_saves_nothing(doctor, admin, med, new_patient):
    items = [{"med_id": med("Warfarin"), "dose": "5 mg", "frequency": "once daily"},
             {"med_id": 999999, "dose": "1 mg", "frequency": "once daily"}]  # no such medication
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.create_prescription(doctor, new_patient, first_doctor(doctor), items)
    count = admin.execute("SELECT count(*) AS n FROM Prescription WHERE patient_id = %s",
                          (new_patient,)).fetchone()["n"]
    assert count == 0  # the header was rolled back together with the items


def test_same_medicine_twice_rejected(doctor, admin, med, new_patient):
    item = {"med_id": med("Warfarin"), "dose": "5 mg", "frequency": "once daily"}
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.create_prescription(doctor, new_patient, first_doctor(doctor), [item, dict(item)])
    count = admin.execute("SELECT count(*) AS n FROM Prescription WHERE patient_id = %s",
                          (new_patient,)).fetchone()["n"]
    assert count == 0


def test_empty_prescription_rejected(doctor, new_patient):
    with pytest.raises(ValueError):
        db.create_prescription(doctor, new_patient, first_doctor(doctor), [])


def test_override_needs_reason_and_happens_once(doctor, med, new_patient):
    items = [{"med_id": med("Aspirin"), "dose": "75 mg", "frequency": "once daily"}]
    _, alerts = db.create_prescription(doctor, new_patient, first_doctor(doctor), items)
    alert_id = alerts[0]["alert_id"]
    with pytest.raises(ValueError):
        db.override_alert(doctor, alert_id, "  ")
    assert db.override_alert(doctor, alert_id, "Benefit outweighs risk; monitored")
    assert not db.override_alert(doctor, alert_id, "again")


def test_only_admin_registers_patients(doctor):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.add_patient(doctor, "Not Allowed", datetime.date(1990, 1, 1), "F", "normal", "normal")


def test_only_doctor_prescribes(admin, med, new_patient):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.create_prescription(admin, new_patient, first_doctor(admin),
                               [{"med_id": med("Aspirin"), "dose": "75 mg", "frequency": "once daily"}])
    assert db.patient_profile(admin, new_patient)["active_medicines"] == []


def test_pharmacist_cannot_write(pharmacist):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.add_patient(pharmacist, "Not Allowed", datetime.date(1990, 1, 1), "F", "normal", "normal")


def test_doctor_cannot_forge_or_delete_alerts(doctor):
    item_id = doctor.execute("SELECT min(item_id) AS i FROM Prescription_Item").fetchone()["i"]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        doctor.execute("INSERT INTO Alert_Log(item_id, alert_type, severity, message) "
                       "VALUES (%s, 'INTERACTION', 'MINOR', 'forged')", (item_id,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        doctor.execute("DELETE FROM Alert_Log")


def test_dashboard_summaries(pharmacist):
    counts = db.dashboard_counts(pharmacist)
    assert counts["patients"] >= 3 and counts["medications"] >= 10
    assert counts["active_alerts"] == sum(r["n"] for r in db.alert_breakdown(pharmacist))
    recent = db.recent_prescriptions(pharmacist, limit=3)
    assert 0 < len(recent) <= 3 and all(r["medicines"] for r in recent)
    prrs = [s["prr"] for s in db.list_signals(pharmacist, limit=5)]
    assert prrs and prrs == sorted(prrs, reverse=True)  # strongest signals first


def test_patient_profile_shows_what_the_trigger_checks(doctor, med, new_patient):
    db.create_prescription(doctor, new_patient, first_doctor(doctor),
                           [{"med_id": med("Warfarin"), "dose": "5 mg", "frequency": "once daily"}])
    profile = db.patient_profile(doctor, new_patient)
    assert profile["conditions"] == ["peptic ulcer"]
    assert [m["name"] for m in profile["active_medicines"]] == ["Warfarin"]
    assert len(db.recent_prescriptions(doctor, patient_id=new_patient)) == 1
    assert db.patient_profile(doctor, 999999) is None


def test_override_appears_in_audit_trail(doctor, med, new_patient):
    _, alerts = db.create_prescription(doctor, new_patient, first_doctor(doctor),
                                       [{"med_id": med("Aspirin"), "dose": "75 mg", "frequency": "once daily"}])
    db.override_alert(doctor, alerts[0]["alert_id"], "Short course, monitored")
    trail = {a["alert_id"]: a["override_reason"] for a in db.get_overridden_alerts(doctor)}
    assert trail[alerts[0]["alert_id"]] == "Short course, monitored"


def test_preview_matches_what_the_trigger_raises(doctor, med, new_patient):
    meds = [med("Warfarin"), med("Aspirin")]
    preview = db.preview_conflicts(doctor, new_patient, meds)
    assert {(p["alert_type"], p["severity"]) for p in preview} == {("INTERACTION", "MAJOR"), ("CONTRA", "MAJOR")}
    _, alerts = db.create_prescription(doctor, new_patient, first_doctor(doctor),
                                       [{"med_id": m, "dose": "5 mg", "frequency": "once daily"} for m in meds])
    assert len(alerts) == len(preview)  # nothing was saved by the preview; the trigger raised the same alerts
    assert db.preview_conflicts(doctor, new_patient, []) == []


def test_activity_summaries(pharmacist):
    days = db.daily_activity(pharmacist, days=7)
    assert len(days) == 7 and days[-1]["day"] == datetime.date.today()
    top = db.top_alert_medicines(pharmacist, limit=3)
    assert len(top) <= 3 and all(t["major"] <= t["alerts"] for t in top)
