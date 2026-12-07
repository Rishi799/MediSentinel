-- =====================================================================
--  MediSentinel — login roles and permissions (run as the postgres superuser)
--  Re-run after every schema.sql rebuild (dropping tables drops their grants).
--
--  psql -U postgres -d medisentinel -f sql/roles.sql \
--       -v doctor_pw=... -v pharmacist_pw=... -v admin_pw=...
--
--  Patient logins (pt_<patient_id>) are created afterwards by ms_admin, from the
--  Patients page in the app (an admin opens a patient and sets their login password).
-- =====================================================================

-- ---------- roles (created once, passwords reset on every run) ----------
SELECT 'CREATE ROLE ms_doctor'     WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ms_doctor')     \gexec
SELECT 'CREATE ROLE ms_pharmacist' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ms_pharmacist') \gexec
SELECT 'CREATE ROLE ms_admin'      WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ms_admin')      \gexec

ALTER ROLE ms_doctor     WITH LOGIN PASSWORD :'doctor_pw';
ALTER ROLE ms_pharmacist WITH LOGIN PASSWORD :'pharmacist_pw';
ALTER ROLE ms_admin      WITH LOGIN PASSWORD :'admin_pw';

GRANT CONNECT ON DATABASE medisentinel TO ms_doctor, ms_pharmacist, ms_admin;
GRANT USAGE ON SCHEMA public TO ms_doctor, ms_pharmacist, ms_admin;

-- ---------- pharmacist: read only ----------
GRANT SELECT ON ALL TABLES IN SCHEMA public TO ms_pharmacist;

-- ---------- doctor: read everything, write prescriptions (patients are registered by the admin) ----------
GRANT SELECT ON ALL TABLES IN SCHEMA public TO ms_doctor;
REVOKE INSERT ON Patient, Patient_Condition, Allergy FROM ms_doctor;  -- older setups granted these
GRANT INSERT ON Prescription, Prescription_Item TO ms_doctor;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO ms_doctor;
-- a doctor may override an alert but never create, edit or delete one:
-- alerts are written only by the SECURITY DEFINER trigger
GRANT UPDATE (overridden, override_reason) ON Alert_Log TO ms_doctor;

-- ---------- admin: full control (medication master, data loading, patient registration) ----------
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO ms_admin;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO ms_admin;
-- ...except prescribing: only a doctor may write a prescription (admin can still correct or remove one)
REVOKE INSERT ON Prescription, Prescription_Item FROM ms_admin;
REVOKE INSERT, UPDATE, TRUNCATE, REFERENCES, TRIGGER ON Alert_Log FROM ms_admin;
GRANT UPDATE (risk_score) ON Alert_Log TO ms_admin;

-- =====================================================================
--  Patient role: each patient signs in as pt_<patient_id> and sees only
--  their own record. Row-Level Security (RLS) enforces this inside
--  PostgreSQL, so the tables and the ER design are unchanged.
-- =====================================================================

-- ---------- group role holding every patient permission (cannot log in itself) ----------
SELECT 'CREATE ROLE ms_patient NOLOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ms_patient') \gexec

GRANT CONNECT ON DATABASE medisentinel TO ms_patient;
GRANT USAGE ON SCHEMA public TO ms_patient;

-- ---------- patient: read only, and only the tables about their own care ----------
GRANT SELECT ON Patient, Patient_Condition, Allergy, Prescription, Prescription_Item, Medication TO ms_patient;
GRANT SELECT (doctor_id, full_name, specialty) ON Doctor TO ms_patient;
-- override_reason and risk_score are clinical notes: not granted, so a patient can never read them
GRANT SELECT (alert_id, item_id, alert_type, severity, message, created_at, overridden) ON Alert_Log TO ms_patient;

-- ---------- admin creates and resets patient logins ----------
-- CREATEROLE (PostgreSQL 16+) only lets ms_admin manage the roles it creates itself.
-- ADMIN on ms_patient lets it add new logins to the group; INHERIT/SET FALSE means
-- ms_admin never acts as a patient.
ALTER ROLE ms_admin CREATEROLE;
GRANT ms_patient TO ms_admin WITH ADMIN TRUE, INHERIT FALSE, SET FALSE;

-- ---------- which patient is signed in?  pt_7 -> 7, any other login -> NULL ----------
CREATE OR REPLACE FUNCTION current_patient_id() RETURNS INT
LANGUAGE sql STABLE AS
$$ SELECT substring(current_user FROM '^pt_(\d+)$')::INT $$;

SET client_min_messages = warning;  -- hide "policy does not exist, skipping" on the first run

-- ---------- Row-Level Security ----------
-- Staff keep seeing every row (staff_all). A patient sees only rows that belong to
-- current_patient_id() (patient_own). The table owner (postgres) is not affected, so the
-- SECURITY DEFINER safety trigger still checks every allergy and interaction.
DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['patient', 'patient_condition', 'allergy', 'prescription',
                             'prescription_item', 'alert_log'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS staff_all ON %I', t);
        EXECUTE format('CREATE POLICY staff_all ON %I TO ms_doctor, ms_pharmacist, ms_admin '
                       'USING (true) WITH CHECK (true)', t);
        EXECUTE format('DROP POLICY IF EXISTS patient_own ON %I', t);
    END LOOP;
END $$;

CREATE POLICY patient_own ON Patient FOR SELECT TO ms_patient
    USING (patient_id = current_patient_id());
CREATE POLICY patient_own ON Patient_Condition FOR SELECT TO ms_patient
    USING (patient_id = current_patient_id());
CREATE POLICY patient_own ON Allergy FOR SELECT TO ms_patient
    USING (patient_id = current_patient_id());
CREATE POLICY patient_own ON Prescription FOR SELECT TO ms_patient
    USING (patient_id = current_patient_id());
CREATE POLICY patient_own ON Prescription_Item FOR SELECT TO ms_patient
    USING (EXISTS (SELECT 1 FROM Prescription p
                   WHERE p.prescription_id = Prescription_Item.prescription_id
                     AND p.patient_id = current_patient_id()));
CREATE POLICY patient_own ON Alert_Log FOR SELECT TO ms_patient
    USING (EXISTS (SELECT 1 FROM Prescription_Item i
                   JOIN Prescription p ON p.prescription_id = i.prescription_id
                   WHERE i.item_id = Alert_Log.item_id
                     AND p.patient_id = current_patient_id()));
