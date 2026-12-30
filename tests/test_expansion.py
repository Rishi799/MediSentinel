"""Compatibility, security and data pipeline regression tests."""
from datetime import date
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import psycopg
import pytest

from analytics.signal_mining import estimates
from ingestion.load_openfda import documents, partitions, safe_cursor
from medisentinel import db, portal
from medisentinel.portal_exports import medication_csv, medication_pdf

ROOT = Path(__file__).resolve().parents[1]


def test_standalone_demo_keeps_the_four_original_findings():
    output = subprocess.check_output([sys.executable, str(ROOT / "tools/run_demo.py")], text=True)
    assert "4 alerts raised by the trigger" in output
    assert "John <- Aspirin (safe)" in output
    assert "CONTRA       MAJOR     2" in output
    assert "INTERACTION  MAJOR     1" in output
    assert "ALLERGY      MAJOR     1" in output


def test_signal_intervals_and_zero_cells():
    value = estimates(10, 50, 40, 1000)
    assert value["prr"] == pytest.approx(19/3)
    assert value["ror"] == pytest.approx(23/3)
    assert value["prr_lower"] < value["prr"] < value["prr_upper"]
    assert value["ror_lower"] < value["ror"] < value["ror_upper"]
    assert value["evans"]
    assert estimates(5, 5, 40, 1000)["ror"] > 0
    assert estimates(5, 5, 5, 5) is None
    with pytest.raises(ValueError):
        estimates(6, 5, 40, 1000)


def test_zip_stream_and_cursor(tmp_path):
    file = tmp_path / "sample.zip"
    with ZipFile(file, "w") as archive:
        archive.writestr("sample.json", json.dumps({"results": [{"id": "a"}, {"id": "b"}]}))
    assert list(documents(file)) == [{"id": "a"}, {"id": "b"}]
    host = "https://download.open.fda.gov/drug/event/"
    archives = [{"file": host + suffix} for suffix in ("2020q1/part-02", "2021q1/part-01", "2020q1/part-01")]
    assert partitions(archives, "2020q1", "2020q1") == [host+"2020q1/part-01", host+"2020q1/part-02"]
    assert safe_cursor("https://api.fda.gov/drug/event.json?api_key=hidden&limit=1").endswith("?limit=1")
    with pytest.raises(ValueError):
        safe_cursor("https://example.com/")


def test_export_does_not_evaluate_spreadsheet_formulas():
    rows = [{"name": " =1+1", "dose": "5 mg"}]
    assert b"' =1+1" in medication_csv(rows)
    assert medication_pdf(rows).startswith(b"%PDF")


@pytest.fixture
def admin():
    with db.connect_as("ms_admin") as conn:
        yield conn


@pytest.fixture
def database_owner():
    from psycopg.rows import dict_row
    from tools.migrate import owner_connection

    if not (os.getenv("PGPASSWORD") or os.getenv("MS_PROMPT_OWNER_PASSWORD") == "0"):
        pytest.skip("Disposable database owner connection required for a rolled-back fixture.")
    with owner_connection() as conn:
        conn.row_factory = dict_row
        yield conn


@pytest.mark.parametrize("command,error", [
    ("INSERT INTO patient(full_name,date_of_birth,gender) VALUES ('QA','1990-01-01','X')", psycopg.errors.CheckViolation),
    ("INSERT INTO patient(full_name,date_of_birth) VALUES (NULL,'1990-01-01')", psycopg.errors.NotNullViolation),
    ("INSERT INTO prescription(patient_id,doctor_id) VALUES (-12345,1)", psycopg.errors.ForeignKeyViolation),
    ("INSERT INTO prescription_item(prescription_id,med_id,dose,frequency) "
     "VALUES (1,1,'5 mg','once daily')", psycopg.errors.UniqueViolation),
    ("INSERT INTO interaction(med_id_1,med_id_2,severity) VALUES (2,1,'MAJOR')", psycopg.errors.CheckViolation),
    ("INSERT INTO medication(rxcui,name) VALUES ('11289','Test')", psycopg.errors.UniqueViolation),
    ("UPDATE alert_log SET risk_score=1.5 WHERE alert_id=(SELECT min(alert_id) FROM alert_log)", psycopg.errors.CheckViolation),
])
def test_database_rejects_appendix_invalid_writes(database_owner, command, error):
    with pytest.raises(error), database_owner.transaction(force_rollback=True):
        database_owner.execute(command)


def patient(database_owner, name="QA Patient"):
    return db.add_patient(database_owner, name, date(1980,1,1), "F", "severe", "normal")


def item(med):
    return {"med_id": med, "dose": "10 mg", "frequency": "twice daily"}


def test_seeded_postgres_scenarios_and_inactive_order(database_owner):
    rows = database_owner.execute("""
        SELECT p.prescription_id,array_agg(a.alert_type ORDER BY a.alert_type)
            FILTER (WHERE a.alert_id IS NOT NULL) AS kinds
        FROM public.prescription p JOIN public.prescription_item i USING (prescription_id)
        LEFT JOIN public.alert_log a USING (item_id)
        WHERE p.prescription_id BETWEEN 1 AND 4 GROUP BY 1 ORDER BY 1
    """).fetchall()
    assert [r["kinds"] for r in rows] == [["CONTRA","INTERACTION"],["CONTRA"],["ALLERGY"],None]
    with database_owner.transaction(force_rollback=True):
        person = patient(database_owner)
        database_owner.execute("INSERT INTO Allergy(patient_id,substance) VALUES (%s,'Unknown drug')", (person,))
        _, alerts = db.create_prescription(database_owner, person, 1, [item(1)])
        assert alerts == []
        rx = database_owner.execute("INSERT INTO prescription(patient_id,doctor_id,status) VALUES (%s,1,'STOPPED') "
                           "RETURNING prescription_id", (person,)).fetchone()["prescription_id"]
        database_owner.execute("INSERT INTO prescription_item(prescription_id,med_id,dose,frequency) "
                               "VALUES (%s,2,'75 mg','once daily')", (rx,))
        assert db.get_active_alerts(database_owner, person) == []


def test_fda_rule_requires_review_before_promotion(database_owner):
    if not database_owner.execute(
        "SELECT to_regclass('ms_ext.unreviewed_interaction_archive') IS NOT NULL AS ready"
    ).fetchone()["ready"]:
        pytest.skip("Apply the rule review gate migration")
    with database_owner.transaction(force_rollback=True):
        with pytest.raises(psycopg.errors.CheckViolation), database_owner.transaction():
            database_owner.execute("""
                INSERT INTO interaction(med_id_1,med_id_2,severity,source_label_id)
                VALUES (1,10,'MODERATE','qa-review-gate')
            """)
        candidate = database_owner.execute("""
            INSERT INTO ms_ext.rule_review
                (kind,med_id,other_med_id,severity,confidence,source_label_id,source,license)
            VALUES ('interaction',1,10,'MODERATE',1,'qa-review-gate','QA','Test')
            RETURNING rule_id
        """).fetchone()["rule_id"]
        assert database_owner.execute(
            "SELECT ms_ext.review_rule(%s,'APPROVED') AS ok", (candidate,)
        ).fetchone()["ok"]
        assert database_owner.execute(
            "SELECT ms_ext.promote_rule(%s) AS ok", (candidate,)
        ).fetchone()["ok"]
        assert database_owner.execute("""
            SELECT count(*) AS n FROM interaction
            WHERE med_id_1=1 AND med_id_2=10 AND source_label_id='qa-review-gate'
        """).fetchone()["n"] == 1


def test_dose_duplicate_therapy_and_review_gate(database_owner):
    if not database_owner.execute("SELECT to_regclass('ms_ext.dose_rule') IS NOT NULL AS ready").fetchone()["ready"]:
        pytest.skip("Apply expansion migrations for backend regression tests")
    with database_owner.transaction(force_rollback=True):
        person = patient(database_owner)
        m1, m2 = [database_owner.execute("INSERT INTO medication(name,drug_class) VALUES (%s,'QA Class') RETURNING med_id",
                               (name,)).fetchone()["med_id"] for name in ("QA Drug One","QA Drug Two")]
        database_owner.execute("INSERT INTO ms_ext.dose_rule VALUES (%s,'renal','severe',15,'Synthetic QA')", (m1,))
        _, alerts = db.create_prescription(database_owner, person, 1, [item(m1),item(m2)])
        assert {a["alert_type"] for a in alerts} == {"DOSE","DUPLICATE_THERAPY"}
        key = database_owner.execute("""
            INSERT INTO ms_ext.rule_review(kind,med_id,other_med_id,severity,confidence,source_label_id,source,license)
            VALUES ('interaction',%s,%s,'MAJOR',.9,'QA','Synthetic QA','Test')
            RETURNING rule_id
        """, (m1,m2)).fetchone()["rule_id"]
        assert not database_owner.execute("SELECT ms_ext.promote_rule(%s) AS yes", (key,)).fetchone()["yes"]
        assert database_owner.execute("SELECT ms_ext.review_rule(%s,'APPROVED') AS yes", (key,)).fetchone()["yes"]
        assert database_owner.execute("SELECT ms_ext.promote_rule(%s) AS yes", (key,)).fetchone()["yes"]
        assert not database_owner.execute("SELECT ms_ext.promote_rule(%s) AS yes", (key,)).fetchone()["yes"]
        assert sum(a["alert_type"] == "INTERACTION" for a in db.get_active_alerts(database_owner,person)) == 1
        assert database_owner.execute("SELECT count(*) AS n FROM ms_ext.audit_log WHERE action='INSERT' "
                             "AND table_name='public.alert_log'").fetchone()["n"] >= 3


def test_portal_roles_scope_and_require_an_authenticated_session(admin):
    if (not os.getenv("MS_PATIENT_PORTAL_PASSWORD") or not os.getenv("MS_PORTAL_AUTH_PASSWORD")
            or not os.getenv("MS_PORTAL_DEMO_PASSWORD")):
        pytest.skip("Portal integration credentials were not configured.")
    token = portal.authenticate("demo_sara", os.environ["MS_PORTAL_DEMO_PASSWORD"])
    assert token and portal.session_info(token)["must_change_password"]
    with pytest.raises(psycopg.errors.InvalidAuthorizationSpecification), portal.access(token):
        pass
    portal.logout(token)
    assert portal.session_info(token) is None

    # The broker models the newly authenticated patient. The read-only role cannot mint this token.
    from secrets import token_hex
    token = token_hex(32)
    with portal.connect("ms_portal_auth") as conn, conn.transaction():
        account = conn.execute("SELECT * FROM ms_portal.lookup_login('demo_john')").fetchone()
        assert conn.execute("SELECT ms_portal.finish_login(%s,true,%s) AS ok",
                            (account["account_id"],token)).fetchone()["ok"]
    try:
        with portal.connect("ms_patient_portal") as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT * FROM public.patient")
            with conn.transaction():
                conn.execute("SELECT set_config('app.current_patient_id','1',true)")
                assert conn.execute("SELECT * FROM ms_portal.v_medications").fetchall() == []
        # This synthetic fixture may already have completed a password-change test in CI.
        with pytest.raises(psycopg.errors.InvalidAuthorizationSpecification), portal.access(token):
            pass
    finally:
        portal.logout(token)

def test_valid_portal_session_cannot_select_another_patient():
    from secrets import token_hex
    from tools.migrate import owner_connection

    if not (os.getenv("PGPASSWORD") or os.getenv("MS_PROMPT_OWNER_PASSWORD") == "0"):
        pytest.skip("Disposable database owner connection required for a rolled-back session fixture.")
    with owner_connection() as conn, conn.transaction(force_rollback=True):
        token = token_hex(32)
        account = conn.execute("""
            UPDATE ms_portal.patient_account SET must_change_password=false WHERE username='demo_ravi'
            RETURNING account_id,patient_id
        """).fetchone()
        assert account, "Run the synthetic portal seeder on the test database."
        alternate = conn.execute("SELECT patient_id FROM public.patient WHERE full_name='Sara Ali'").fetchone()[0]
        conn.execute("SELECT ms_portal.finish_login(%s,true,%s)", (account[0], token))
        conn.execute("SET LOCAL SESSION AUTHORIZATION ms_patient_portal")
        conn.execute("SELECT ms_portal.enter(%s)", (token,))
        assert conn.execute("SELECT count(*) FROM ms_portal.v_medications").fetchone()[0] == 2
        conn.execute("SELECT set_config('app.current_patient_id',%s,true)", (str(alternate),))
        for view in ("v_medications", "v_safety_notes", "v_conditions", "v_allergies"):
            assert conn.execute(psycopg.sql.SQL("SELECT count(*) FROM ms_portal.{}")
                                .format(psycopg.sql.Identifier(view))).fetchone()[0] == 0
