-- Add backend state, audit and safety checks without changing the staff entry point.
ALTER TABLE public.alert_log
    ADD COLUMN IF NOT EXISTS model_version text,
    ADD COLUMN IF NOT EXISTS override_by name,
    ADD COLUMN IF NOT EXISTS state text,
    ADD COLUMN IF NOT EXISTS finding_key bytea;

UPDATE public.alert_log SET state = CASE WHEN overridden THEN 'OVERRIDDEN' ELSE 'NEW' END
WHERE state IS NULL;
UPDATE public.alert_log SET override_by = overridden_by
WHERE override_by IS NULL AND overridden_by IS NOT NULL;

ALTER TABLE public.alert_log ALTER COLUMN state SET DEFAULT 'NEW';
ALTER TABLE public.alert_log ALTER COLUMN state SET NOT NULL;
ALTER TABLE public.alert_log DROP CONSTRAINT IF EXISTS alert_type_domain;
ALTER TABLE public.alert_log ADD CONSTRAINT alert_type_domain
    CHECK (alert_type IN ('INTERACTION','CONTRA','ALLERGY','DOSE','DUPLICATE_THERAPY'));
ALTER TABLE public.alert_log DROP CONSTRAINT IF EXISTS alert_state_domain;
ALTER TABLE public.alert_log ADD CONSTRAINT alert_state_domain
    CHECK (state IN ('NEW','ACKNOWLEDGED','OVERRIDDEN','RESOLVED') AND overridden = (state = 'OVERRIDDEN'));

CREATE UNIQUE INDEX IF NOT EXISTS ux_open_item_finding
    ON public.alert_log (item_id, alert_type, finding_key) WHERE state IN ('NEW','ACKNOWLEDGED');
CREATE INDEX IF NOT EXISTS idx_medication_class ON public.medication (lower(btrim(drug_class)))
    WHERE drug_class IS NOT NULL;

CREATE TABLE IF NOT EXISTS ms_ext.audit_log (
    audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor text NOT NULL,
    actor_role name NOT NULL,
    action text NOT NULL,
    table_name text NOT NULL,
    row_id text,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    old_row jsonb,
    new_row jsonb
);
CREATE INDEX IF NOT EXISTS idx_audit_row ON ms_ext.audit_log (table_name,row_id,occurred_at DESC);

CREATE OR REPLACE FUNCTION ms_ext.audit_row()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    before_row jsonb;
    after_row jsonb;
    event_name text := TG_OP;
BEGIN
    IF TG_OP <> 'INSERT' THEN before_row := to_jsonb(OLD); END IF;
    IF TG_OP <> 'DELETE' THEN after_row := to_jsonb(NEW); END IF;
    IF TG_TABLE_NAME = 'alert_log' AND before_row->>'overridden' = 'false'
       AND after_row->>'overridden' = 'true' THEN
        event_name := 'OVERRIDE';
    END IF;
    INSERT INTO ms_ext.audit_log(actor,actor_role,action,table_name,row_id,old_row,new_row)
    VALUES (CASE WHEN TG_TABLE_SCHEMA = 'ms_portal'
                 THEN 'patient:' || coalesce(after_row->>'patient_id',before_row->>'patient_id')
                 ELSE session_user::text END,
            coalesce(nullif(current_setting('role',true),'none'),session_user)::name,
            event_name, TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME,
            coalesce(after_row->>TG_ARGV[0],before_row->>TG_ARGV[0]), before_row, after_row);
    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION ms_ext.audit_row() FROM PUBLIC;

DO $$
DECLARE item record;
BEGIN
    FOR item IN SELECT * FROM (VALUES ('public','prescription','prescription_id'),
               ('public','prescription_item','item_id'), ('public','alert_log','alert_id'),
               ('public','interaction','interaction_id'), ('public','contraindication','contra_id'),
               ('ms_ext','rule_review','rule_id')) AS cols(s,t,k)
    LOOP
        EXECUTE format('CREATE OR REPLACE TRIGGER trg_ms_audit AFTER INSERT OR UPDATE OR DELETE ON %I.%I '
                       'FOR EACH ROW EXECUTE FUNCTION ms_ext.audit_row(%L)',item.s,item.t,item.k);
    END LOOP;
END $$;

CREATE OR REPLACE FUNCTION ms_ext.sync_alert()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NEW.overridden THEN
        NEW.state := 'OVERRIDDEN';
        NEW.override_by := NEW.overridden_by;
    END IF;
    IF TG_OP = 'INSERT' THEN
        NEW.finding_key := sha256(convert_to(coalesce(NEW.rule_subject, NEW.message, ''),'UTF8'));
        IF NEW.state IN ('NEW','ACKNOWLEDGED') AND EXISTS (
            SELECT FROM public.alert_log a WHERE a.item_id = NEW.item_id
            AND a.alert_type = NEW.alert_type AND a.state IN ('NEW','ACKNOWLEDGED')
            AND (a.finding_key = NEW.finding_key OR
                 (a.finding_key IS NULL AND coalesce(a.rule_subject,a.message,'') =
                                             coalesce(NEW.rule_subject,NEW.message,'')))
        ) THEN
            RETURN NULL;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION ms_ext.sync_alert() FROM PUBLIC;
-- PostgreSQL orders same-timing triggers by name. This runs after the existing override trigger.
CREATE OR REPLACE TRIGGER zz_sync_alert BEFORE INSERT OR UPDATE ON public.alert_log
FOR EACH ROW EXECUTE FUNCTION ms_ext.sync_alert();

CREATE OR REPLACE VIEW public.v_active_alerts AS
SELECT a.alert_id, pt.full_name AS patient, m.name AS medication,
       a.alert_type, a.severity, a.message, a.created_at
FROM public.alert_log a
JOIN public.prescription_item pi USING (item_id)
JOIN public.prescription p USING (prescription_id)
JOIN public.patient pt USING (patient_id)
JOIN public.medication m USING (med_id)
WHERE a.state IN ('NEW','ACKNOWLEDGED');

CREATE OR REPLACE VIEW ms_ext.v_combined_risk AS
SELECT alert_id, CASE WHEN severity = 'MAJOR' OR risk_score >= 0.66 THEN 'HIGH'
                      WHEN severity = 'MODERATE' OR risk_score >= 0.33 THEN 'MEDIUM'
                      ELSE 'LOW' END AS combined_risk
FROM public.alert_log;

CREATE OR REPLACE VIEW ms_ext.v_override_rate AS
SELECT date_trunc('day',created_at)::date AS alert_day, count(*) AS raised,
       count(*) FILTER (WHERE overridden) AS overridden,
       count(*) FILTER (WHERE overridden)::numeric / count(*) AS override_rate
FROM public.alert_log GROUP BY 1;

CREATE TABLE IF NOT EXISTS ms_ext.dose_rule (
    med_id int NOT NULL REFERENCES public.medication,
    organ text NOT NULL CHECK (organ IN ('general','renal','hepatic')),
    grade text NOT NULL CHECK (grade IN ('any','normal','impaired','severe')),
    max_daily_mg numeric NOT NULL CHECK (max_daily_mg > 0 AND max_daily_mg < 'Infinity'::numeric),
    source text NOT NULL CHECK (nullif(btrim(source),'') IS NOT NULL),
    PRIMARY KEY (med_id,organ,grade),
    CHECK ((organ = 'general') = (grade = 'any'))
);

CREATE OR REPLACE FUNCTION ms_ext.medication_extras()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    person record;
    amount text[];
    times_per_day int;
    daily_mg numeric;
    dose_limit record;
    class_name text;
BEGIN
    SELECT p.patient_id, p.status, pt.renal_function, pt.hepatic_function INTO STRICT person
    FROM public.prescription p JOIN public.patient pt USING (patient_id)
    WHERE p.prescription_id = NEW.prescription_id;
    IF person.status <> 'ACTIVE' THEN RETURN NEW; END IF;
    PERFORM pg_advisory_xact_lock(1,person.patient_id);

    amount := regexp_match(lower(NEW.dose),'^\s*([0-9]+(?:\.[0-9]+)?)\s*(mg|mcg|g)\s*$');
    times_per_day := CASE lower(NEW.frequency) WHEN 'once daily' THEN 1 WHEN 'at bedtime' THEN 1
        WHEN 'twice daily' THEN 2 WHEN 'three times daily' THEN 3 WHEN 'every 8 hours' THEN 3
        WHEN 'four times daily' THEN 4 END;
    IF amount IS NOT NULL AND times_per_day IS NOT NULL THEN
        daily_mg := amount[1]::numeric * times_per_day *
            CASE amount[2] WHEN 'g' THEN 1000 WHEN 'mcg' THEN 0.001 ELSE 1 END;
        SELECT r.* INTO dose_limit FROM ms_ext.dose_rule r
        WHERE r.med_id = NEW.med_id AND (r.organ = 'general'
               OR (r.organ = 'renal' AND r.grade = person.renal_function)
               OR (r.organ = 'hepatic' AND r.grade = person.hepatic_function))
        ORDER BY r.max_daily_mg, r.organ LIMIT 1;
        IF FOUND AND daily_mg > dose_limit.max_daily_mg THEN
            INSERT INTO public.alert_log(item_id,alert_type,severity,message,rule_subject,rule_evidence)
            VALUES (NEW.item_id,'DOSE','MAJOR','Daily dose exceeds the recorded ' || dose_limit.organ || ' limit.',
                    'daily dose limit',dose_limit.source);
        END IF;
    END IF;

    SELECT nullif(btrim(drug_class),'') INTO class_name FROM public.medication WHERE med_id = NEW.med_id;
    IF class_name IS NOT NULL AND EXISTS (
        SELECT FROM public.prescription p JOIN public.prescription_item i USING (prescription_id)
        JOIN public.medication m USING (med_id)
        WHERE p.patient_id = person.patient_id AND p.status = 'ACTIVE' AND i.med_id <> NEW.med_id
          AND lower(btrim(m.drug_class)) = lower(class_name)
          AND daterange(i.start_date,i.end_date,'[]') && daterange(NEW.start_date,NEW.end_date,'[]')
    ) THEN
        INSERT INTO public.alert_log(item_id,alert_type,severity,message,rule_subject)
        VALUES (NEW.item_id,'DUPLICATE_THERAPY','MODERATE','Overlapping medicines in class: ' || class_name,class_name);
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION ms_ext.medication_extras() FROM PUBLIC;
CREATE OR REPLACE TRIGGER trg_medication_safety_extras AFTER INSERT ON public.prescription_item
FOR EACH ROW EXECUTE FUNCTION ms_ext.medication_extras();

CREATE OR REPLACE FUNCTION ms_ext.promote_rule(candidate bigint)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    reviewed ms_ext.rule_review%ROWTYPE;
    affected record;
    target text;
    message_text text;
    alert_kind varchar(20);
BEGIN
    SELECT * INTO reviewed FROM ms_ext.rule_review
    WHERE rule_id = candidate AND status = 'APPROVED' AND promoted_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    IF reviewed.kind = 'interaction' THEN
        INSERT INTO public.interaction(med_id_1, med_id_2, severity, mechanism,source_label_id)
        VALUES (reviewed.med_id,reviewed.other_med_id,reviewed.severity,reviewed.evidence,reviewed.source_label_id)
        ON CONFLICT (med_id_1,med_id_2) DO NOTHING;
        IF NOT FOUND THEN
            UPDATE ms_ext.rule_review SET promoted_at = clock_timestamp() WHERE rule_id = candidate;
            RETURN true;
        END IF;
        SELECT name INTO STRICT target FROM public.medication WHERE med_id = reviewed.other_med_id;
        alert_kind := 'INTERACTION';
        message_text := 'Interaction with current medication: ' || target;
    ELSE
        INSERT INTO public.contraindication(med_id,condition_name,severity,source_label_id)
        VALUES (reviewed.med_id,reviewed.condition_name,reviewed.severity,reviewed.source_label_id)
        ON CONFLICT DO NOTHING;
        IF NOT FOUND THEN
            UPDATE ms_ext.rule_review SET promoted_at = clock_timestamp() WHERE rule_id = candidate;
            RETURN true;
        END IF;
        target := reviewed.condition_name;
        alert_kind := 'CONTRA';
        message_text := 'Contraindicated for condition: ' || target;
    END IF;

    FOR affected IN
        SELECT DISTINCT a.patient_id FROM public.v_patient_active_medication a
        WHERE a.med_id = reviewed.med_id ORDER BY a.patient_id
    LOOP
        PERFORM pg_advisory_xact_lock(1,affected.patient_id);
        INSERT INTO public.alert_log(item_id,alert_type,severity,message,source_label_id,rule_subject,rule_evidence)
        SELECT a.item_id,alert_kind,reviewed.severity,message_text,reviewed.source_label_id,target,reviewed.evidence
        FROM public.v_patient_active_medication a
        WHERE a.patient_id = affected.patient_id AND a.med_id = reviewed.med_id
          AND ((reviewed.kind = 'interaction' AND EXISTS (
               SELECT FROM public.v_patient_active_medication x
               WHERE x.patient_id = a.patient_id AND x.med_id = reviewed.other_med_id))
            OR (reviewed.kind = 'contraindication' AND EXISTS (
               SELECT FROM public.patient_condition pc WHERE pc.patient_id = a.patient_id
                 AND lower(btrim(pc.condition_name)) = lower(btrim(reviewed.condition_name)))))
          AND NOT EXISTS (SELECT FROM public.alert_log l JOIN public.prescription_item i USING (item_id)
                          JOIN public.prescription p USING (prescription_id)
                          WHERE p.patient_id = a.patient_id AND i.med_id = a.med_id AND l.alert_type = alert_kind
                          AND l.state IN ('NEW','ACKNOWLEDGED') AND l.message = message_text)
        ORDER BY a.start_date DESC NULLS LAST, a.item_id DESC LIMIT 1
        ON CONFLICT DO NOTHING;
    END LOOP;
    UPDATE ms_ext.rule_review SET promoted_at = clock_timestamp() WHERE rule_id = candidate;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION ms_ext.promote_rule(bigint) FROM PUBLIC;

DO $$
DECLARE staff name;
BEGIN
    FOR staff IN SELECT rolname FROM pg_roles WHERE rolname IN ('ms_doctor','ms_pharmacist','ms_admin')
    LOOP
        EXECUTE format('GRANT USAGE ON SCHEMA ms_ext TO %I',staff);
        EXECUTE format('GRANT SELECT ON ms_ext.v_combined_risk,ms_ext.v_override_rate TO %I',staff);
    END LOOP;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ms_admin') THEN
        GRANT SELECT ON ms_ext.audit_log TO ms_admin;
        GRANT SELECT,INSERT,UPDATE,DELETE ON ms_ext.dose_rule TO ms_admin;
        GRANT UPDATE (model_version,state) ON public.alert_log TO ms_admin;
        GRANT EXECUTE ON FUNCTION ms_ext.promote_rule(bigint) TO ms_admin;
    END IF;
END $$;
