-- Clinical views require both a transaction-scoped patient selector and a valid opaque token.
CREATE SCHEMA IF NOT EXISTS ms_portal;
REVOKE ALL ON SCHEMA ms_portal FROM PUBLIC;
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ms_patient_portal') THEN
        CREATE ROLE ms_patient_portal LOGIN NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ms_portal_auth') THEN
        CREATE ROLE ms_portal_auth LOGIN NOINHERIT;
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS ms_portal.patient_account (
    account_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    patient_id int NOT NULL UNIQUE REFERENCES public.patient,
    username text NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_.-]{3,64}$'),
    password_hash text NOT NULL CHECK (password_hash LIKE '$argon2id$%'),
    failed_attempts int NOT NULL DEFAULT 0 CHECK (failed_attempts BETWEEN 0 AND 5),
    locked_until timestamptz,
    must_change_password boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_login timestamptz
);

CREATE TABLE IF NOT EXISTS ms_portal.patient_session (
    token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
    account_id bigint NOT NULL REFERENCES ms_portal.patient_account ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_portal_session_account ON ms_portal.patient_session(account_id);
CREATE INDEX IF NOT EXISTS idx_portal_session_expiry ON ms_portal.patient_session(expires_at);

CREATE TABLE IF NOT EXISTS ms_portal.patient_feedback (
    feedback_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    patient_id int NOT NULL REFERENCES public.patient,
    message text NOT NULL CHECK (length(btrim(message)) BETWEEN 8 AND 2000),
    submitted_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ms_portal.patient_report (
    report_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    patient_id int NOT NULL REFERENCES public.patient,
    med_id int REFERENCES public.medication,
    onset_date date,
    symptoms text NOT NULL CHECK (length(btrim(symptoms)) BETWEEN 8 AND 2000),
    submitted_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_portal_feedback_patient ON ms_portal.patient_feedback(patient_id);
CREATE INDEX IF NOT EXISTS idx_portal_report_patient ON ms_portal.patient_report(patient_id);
CREATE OR REPLACE TRIGGER trg_portal_report_audit AFTER INSERT ON ms_portal.patient_report
FOR EACH ROW EXECUTE FUNCTION ms_ext.audit_row('report_id');
CREATE OR REPLACE TRIGGER trg_portal_feedback_audit AFTER INSERT ON ms_portal.patient_feedback
FOR EACH ROW EXECUTE FUNCTION ms_ext.audit_row('feedback_id');

-- A shared staff login cannot represent an individual doctor. Bind dedicated login identities.
CREATE TABLE IF NOT EXISTS ms_portal.clinician_binding (
    login name PRIMARY KEY,
    doctor_id int NOT NULL REFERENCES public.doctor
);

CREATE OR REPLACE FUNCTION ms_portal.lookup_login(login_name text)
RETURNS TABLE(account_id bigint, password_hash text, locked boolean)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT a.account_id, a.password_hash, coalesce(a.locked_until > clock_timestamp(),false)
    FROM ms_portal.patient_account a WHERE a.username = login_name FOR UPDATE;
$$;

CREATE OR REPLACE FUNCTION ms_portal.finish_login(account bigint, success boolean, token text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    attempts int;
    blocked_until timestamptz;
BEGIN
    SELECT failed_attempts, locked_until INTO attempts, blocked_until
    FROM ms_portal.patient_account WHERE account_id = account FOR UPDATE;
    success := coalesce(success AND FOUND AND (blocked_until IS NULL OR blocked_until <= clock_timestamp())
                        AND length(token) = 64,false);
    IF success THEN
        UPDATE ms_portal.patient_account SET failed_attempts = 0, locked_until = NULL, last_login = clock_timestamp()
        WHERE account_id = account;
        DELETE FROM ms_portal.patient_session WHERE expires_at <= clock_timestamp();
        INSERT INTO ms_portal.patient_session VALUES
            (sha256(convert_to(token,'UTF8')),account,clock_timestamp()+interval '20 minutes');
    ELSIF account IS NOT NULL AND (blocked_until IS NULL OR blocked_until <= clock_timestamp()) THEN
        attempts := CASE WHEN blocked_until IS NULL THEN least(attempts+1,5) ELSE 1 END;
        UPDATE ms_portal.patient_account SET failed_attempts = attempts, locked_until =
            CASE WHEN attempts = 5 THEN clock_timestamp()+interval '15 minutes' END WHERE account_id = account;
    END IF;
    INSERT INTO ms_ext.audit_log(actor,actor_role,action,table_name,row_id)
    VALUES ('portal:'||coalesce(account::text,'anonymous'),session_user,
            CASE WHEN success THEN 'LOGIN' ELSE 'LOGIN_FAILED' END,'ms_portal.patient_account',account::text);
    RETURN success;
END;
$$;

CREATE OR REPLACE FUNCTION ms_portal.session_account(token text)
RETURNS TABLE(account_id bigint,patient_id int,must_change_password boolean,password_hash text)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT a.account_id,a.patient_id,a.must_change_password,a.password_hash
    FROM ms_portal.patient_session s JOIN ms_portal.patient_account a USING (account_id)
    WHERE length(token)=64 AND s.token_hash=sha256(convert_to(token,'UTF8')) AND s.expires_at > clock_timestamp();
$$;

CREATE OR REPLACE FUNCTION ms_portal.change_password(token text, new_hash text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    account bigint;
BEGIN
    SELECT s.account_id INTO account FROM ms_portal.session_account(token) s FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM a.account_id FROM ms_portal.patient_account a WHERE a.account_id=account FOR UPDATE;
    IF NOT EXISTS (SELECT FROM ms_portal.session_account(token)) THEN RETURN false; END IF;
    UPDATE ms_portal.patient_account SET password_hash=new_hash,must_change_password=false WHERE account_id=account;
    DELETE FROM ms_portal.patient_session WHERE account_id=account;
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION ms_portal.end_session(token text)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    DELETE FROM ms_portal.patient_session
    WHERE length(token)=64 AND token_hash=sha256(convert_to(token,'UTF8'));
$$;

CREATE OR REPLACE FUNCTION ms_portal.enter(token text)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    person record;
BEGIN
    SELECT * INTO person FROM ms_portal.session_account(token);
    IF NOT FOUND OR person.must_change_password THEN
        RAISE EXCEPTION 'Portal session unavailable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    UPDATE ms_portal.patient_session SET expires_at=clock_timestamp()+interval '20 minutes'
    WHERE token_hash=sha256(convert_to(token,'UTF8')) AND expires_at>clock_timestamp();
    IF NOT FOUND THEN RAISE EXCEPTION 'Portal session unavailable' USING ERRCODE = 'invalid_authorization_specification'; END IF;
    PERFORM set_config('app.current_patient_id',person.patient_id::text,true);
    PERFORM set_config('app.portal_token',token,true);
    RETURN person.patient_id;
END;
$$;

CREATE OR REPLACE FUNCTION ms_portal.current_patient()
RETURNS int LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT a.patient_id FROM ms_portal.session_account(current_setting('app.portal_token',true)) a
    WHERE NOT a.must_change_password AND a.patient_id::text = current_setting('app.current_patient_id',true);
$$;

CREATE OR REPLACE VIEW ms_portal.v_medications WITH (security_barrier=true) AS
SELECT p.patient_id,i.item_id,m.med_id,m.name,m.generic_name,i.dose,i.frequency,i.start_date,i.end_date,
       d.full_name AS prescriber,d.specialty,p.status,
       p.status='ACTIVE' AND (i.start_date IS NULL OR i.start_date <= CURRENT_DATE)
                         AND (i.end_date IS NULL OR i.end_date >= CURRENT_DATE) AS active
FROM public.prescription p JOIN public.prescription_item i USING (prescription_id)
JOIN public.medication m USING (med_id) JOIN public.doctor d USING (doctor_id)
WHERE p.patient_id = (SELECT ms_portal.current_patient());

CREATE OR REPLACE VIEW ms_portal.v_safety_notes WITH (security_barrier=true) AS
SELECT m.patient_id,a.alert_id,m.name AS medication,a.created_at,
       CASE a.alert_type
          WHEN 'INTERACTION' THEN 'The care team has a note about a possible interaction involving ' || m.name || '.'
          WHEN 'CONTRA' THEN 'The care team has a note about ' || m.name || ' and a medical condition in your record.'
          WHEN 'ALLERGY' THEN 'The care team has a note about a recorded allergy that may relate to ' || m.name || '.'
          ELSE 'The care team has a note to review ' || m.name || '.' END AS note
FROM ms_portal.v_medications m JOIN public.alert_log a USING (item_id)
WHERE a.state IN ('NEW','ACKNOWLEDGED');

CREATE OR REPLACE VIEW ms_portal.v_allergies WITH (security_barrier=true) AS
SELECT a.patient_id,coalesce(m.name,a.substance) AS substance,a.reaction
FROM public.allergy a LEFT JOIN public.medication m USING (med_id)
WHERE a.patient_id = (SELECT ms_portal.current_patient());

CREATE OR REPLACE VIEW ms_portal.v_conditions WITH (security_barrier=true) AS
SELECT patient_id,condition_name FROM public.patient_condition
WHERE patient_id = (SELECT ms_portal.current_patient());

CREATE OR REPLACE VIEW ms_portal.v_treating_doctor_reports WITH (security_barrier=true) AS
SELECT r.report_id,r.patient_id,m.name AS medicine,r.onset_date,r.symptoms,r.submitted_at
FROM ms_portal.patient_report r LEFT JOIN public.medication m USING (med_id)
WHERE EXISTS (SELECT FROM public.prescription p JOIN ms_portal.clinician_binding b USING (doctor_id)
              WHERE b.login = session_user AND p.patient_id = r.patient_id);

CREATE OR REPLACE VIEW ms_portal.v_treating_doctor_feedback WITH (security_barrier=true) AS
SELECT f.feedback_id,f.patient_id,f.message,f.submitted_at FROM ms_portal.patient_feedback f
WHERE EXISTS (SELECT FROM public.prescription p JOIN ms_portal.clinician_binding b USING (doctor_id)
              WHERE b.login = session_user AND p.patient_id = f.patient_id);

CREATE OR REPLACE FUNCTION ms_portal.record_medication_view()
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    INSERT INTO ms_ext.audit_log(actor,actor_role,action,table_name,row_id)
    SELECT 'patient:'||person::text,session_user,'VIEW','ms_portal.v_medications',person::text
    FROM (SELECT ms_portal.current_patient() AS person) p WHERE person IS NOT NULL;
$$;

CREATE OR REPLACE FUNCTION ms_portal.submit_feedback(feedback text)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    INSERT INTO ms_portal.patient_feedback(patient_id,message)
    VALUES (ms_portal.current_patient(),btrim(feedback));
$$;

CREATE OR REPLACE FUNCTION ms_portal.submit_report(medicine int, onset date, description text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF onset > CURRENT_DATE OR (medicine IS NOT NULL AND NOT EXISTS (
       SELECT FROM ms_portal.v_medications m WHERE m.med_id=medicine)) THEN
        RAISE EXCEPTION 'Invalid report input' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO ms_portal.patient_report(patient_id,med_id,onset_date,symptoms)
    VALUES (ms_portal.current_patient(),medicine,onset,btrim(description));
END;
$$;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA ms_portal FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA ms_portal FROM PUBLIC,ms_patient_portal,ms_portal_auth;
GRANT USAGE ON SCHEMA ms_portal TO ms_patient_portal,ms_portal_auth;
GRANT SELECT ON ms_portal.v_medications,ms_portal.v_safety_notes,ms_portal.v_allergies,ms_portal.v_conditions
    TO ms_patient_portal;
GRANT EXECUTE ON FUNCTION ms_portal.enter(text),ms_portal.current_patient(),
    ms_portal.record_medication_view(),ms_portal.submit_feedback(text),ms_portal.submit_report(int,date,text)
    TO ms_patient_portal;
GRANT EXECUTE ON FUNCTION ms_portal.lookup_login(text),ms_portal.finish_login(bigint,boolean,text),
    ms_portal.session_account(text),ms_portal.change_password(text,text),ms_portal.end_session(text)
    TO ms_portal_auth;
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='ms_doctor') THEN
        GRANT USAGE ON SCHEMA ms_portal TO ms_doctor;
        GRANT SELECT ON ms_portal.v_treating_doctor_reports,ms_portal.v_treating_doctor_feedback TO ms_doctor;
    END IF;
END $$;
