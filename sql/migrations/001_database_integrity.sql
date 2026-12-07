-- Apply once as the schema owner inside a transaction. See README.md.
-- Validate existing rows without changing clinical data.

SET LOCAL lock_timeout = '5s';

-- The deferred constraint trigger validates future writes. Check existing headers first.
LOCK TABLE public.prescription, public.prescription_item IN SHARE ROW EXCLUSIVE MODE;
DO $$
DECLARE
    empty_prescription int;
BEGIN
    SELECT p.prescription_id INTO empty_prescription
    FROM public.prescription p
    WHERE NOT EXISTS (SELECT FROM public.prescription_item i WHERE i.prescription_id = p.prescription_id)
    ORDER BY p.prescription_id LIMIT 1;

    IF FOUND THEN
        RAISE EXCEPTION 'Prescription % has no medication items', empty_prescription
            USING ERRCODE = 'check_violation', CONSTRAINT = 'prescription_requires_item';
    END IF;
END;
$$;

ALTER TABLE public.patient
    ADD CONSTRAINT patient_name_nonblank CHECK (btrim(full_name) <> ''),
    ADD CONSTRAINT patient_renal_domain CHECK (renal_function IN ('normal', 'impaired', 'severe')),
    ADD CONSTRAINT patient_hepatic_domain CHECK (hepatic_function IN ('normal', 'impaired', 'severe'));

ALTER TABLE public.doctor
    ADD CONSTRAINT doctor_name_nonblank CHECK (btrim(full_name) <> '');

ALTER TABLE public.medication
    ADD CONSTRAINT medication_name_nonblank CHECK (btrim(name) <> '');

ALTER TABLE public.prescription
    ALTER COLUMN status SET NOT NULL,
    ADD CONSTRAINT prescription_status_domain CHECK (status IN ('ACTIVE', 'STOPPED'));

ALTER TABLE public.prescription_item
    ADD CONSTRAINT prescription_item_date_order CHECK (end_date >= start_date);

ALTER TABLE public.interaction
    ADD CONSTRAINT interaction_severity_domain CHECK (severity IN ('MINOR', 'MODERATE', 'MAJOR'));

ALTER TABLE public.contraindication
    ADD CONSTRAINT contraindication_severity_domain CHECK (severity IN ('MINOR', 'MODERATE', 'MAJOR')),
    ADD CONSTRAINT contraindication_condition_nonblank CHECK (btrim(condition_name) <> '');

ALTER TABLE public.patient_condition
    ADD CONSTRAINT patient_condition_nonblank CHECK (btrim(condition_name) <> '');

ALTER TABLE public.allergy
    ADD CONSTRAINT allergy_identifies_substance CHECK (med_id IS NOT NULL OR nullif(btrim(substance), '') IS NOT NULL);

ALTER TABLE public.adverse_signal
    ADD CONSTRAINT adverse_signal_reaction_nonblank CHECK (btrim(reaction_term) <> ''),
    ADD CONSTRAINT adverse_signal_report_count_nonnegative CHECK (report_count >= 0),
    ADD CONSTRAINT adverse_signal_prr_nonnegative CHECK (prr >= 0 AND prr <> 'NaN'::numeric),
    ADD CONSTRAINT adverse_signal_ror_nonnegative CHECK (ror >= 0 AND ror <> 'NaN'::numeric);

ALTER TABLE public.alert_log
    ALTER COLUMN overridden SET NOT NULL,
    ADD COLUMN overridden_at timestamptz,
    ADD COLUMN overridden_by name,
    ADD COLUMN source_label_id varchar(60),
    ADD COLUMN rule_subject varchar(150),
    ADD COLUMN rule_evidence text,
    ADD CONSTRAINT alert_type_domain CHECK (alert_type IN ('INTERACTION', 'CONTRA', 'ALLERGY')),
    ADD CONSTRAINT alert_severity_domain CHECK (severity IN ('MINOR', 'MODERATE', 'MAJOR')),
    ADD CONSTRAINT alert_override_audit_consistent CHECK (
        (overridden_at IS NULL) = (overridden_by IS NULL)
        AND (overridden OR (overridden_at IS NULL AND override_reason IS NULL))
    );

COMMENT ON COLUMN public.alert_log.overridden_by IS
    'Database login that recorded the override. Earlier overrides have unknown provenance.';
COMMENT ON COLUMN public.alert_log.rule_subject IS
    'Medication or condition matched when the alert was written. Earlier alerts may lack a snapshot.';

CREATE UNIQUE INDEX ux_patient_condition_match
    ON public.patient_condition (patient_id, lower(btrim(condition_name)));
CREATE UNIQUE INDEX ux_contraindication_match
    ON public.contraindication (med_id, lower(btrim(condition_name)));
CREATE INDEX idx_alert_item ON public.alert_log (item_id);
CREATE INDEX idx_alert_created ON public.alert_log (created_at);
CREATE INDEX idx_alert_active_created
    ON public.alert_log (created_at DESC NULLS LAST, alert_id DESC) WHERE NOT overridden;
CREATE INDEX idx_alert_override_history
    ON public.alert_log (overridden_at DESC NULLS LAST, alert_id DESC) WHERE overridden;
CREATE INDEX idx_allergy_patient_med ON public.allergy (patient_id, med_id) WHERE med_id IS NOT NULL;
CREATE INDEX idx_interaction_med_2 ON public.interaction (med_id_2);

CREATE OR REPLACE VIEW public.v_patient_active_medication
WITH (security_invoker = true) AS
SELECT p.patient_id, p.prescription_id, i.item_id, i.med_id, i.dose, i.frequency,
       i.start_date, i.end_date
FROM public.prescription p
JOIN public.prescription_item i USING (prescription_id)
WHERE p.status = 'ACTIVE'
  AND (i.start_date IS NULL OR i.start_date <= CURRENT_DATE)
  AND (i.end_date IS NULL OR i.end_date >= CURRENT_DATE);

-- Check after the entire transaction, by which time the caller has written the line items.
CREATE FUNCTION public.fn_require_prescription_item()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    checked_id int;
BEGIN
    IF TG_TABLE_NAME = 'prescription' THEN
        checked_id := NEW.prescription_id;
    ELSE
        checked_id := OLD.prescription_id;
    END IF;

    -- Serialize checks when multiple sessions remove lines from the same order.
    PERFORM p.prescription_id
    FROM public.prescription p
    WHERE p.prescription_id = checked_id
    FOR NO KEY UPDATE;

    IF FOUND AND NOT EXISTS (
        SELECT FROM public.prescription_item i WHERE i.prescription_id = checked_id
    ) THEN
        RAISE EXCEPTION 'Prescription % must have at least one medication item', checked_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'prescription_requires_item';
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER prescription_requires_item
AFTER INSERT ON public.prescription
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
EXECUTE FUNCTION public.fn_require_prescription_item();

CREATE CONSTRAINT TRIGGER prescription_retains_item
AFTER DELETE OR UPDATE OF prescription_id ON public.prescription_item
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
EXECUTE FUNCTION public.fn_require_prescription_item();

-- Record provenance at the database boundary, including for overrides issued through SQL.
CREATE FUNCTION public.fn_record_alert_override()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.overridden THEN
            RAISE EXCEPTION 'An override must reference an existing alert'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF OLD.overridden THEN
        IF ROW(NEW.overridden, NEW.override_reason, NEW.overridden_at, NEW.overridden_by)
            IS DISTINCT FROM ROW(OLD.overridden, OLD.override_reason, OLD.overridden_at, OLD.overridden_by) THEN
            RAISE EXCEPTION 'Alert % already has a recorded override', OLD.alert_id
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NEW.overridden THEN
        IF NEW.override_reason IS NULL OR NEW.override_reason !~ '[^[:space:]]' THEN
            RAISE EXCEPTION 'An override requires a clinical justification'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.overridden_at := clock_timestamp();
        NEW.overridden_by := session_user;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_alert_override_audit
BEFORE INSERT OR UPDATE OF overridden, override_reason, overridden_at, overridden_by ON public.alert_log
FOR EACH ROW EXECUTE FUNCTION public.fn_record_alert_override();

CREATE OR REPLACE FUNCTION public.fn_check_medication_safety()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    patient_key int;
    prescription_status varchar(15);
BEGIN
    SELECT p.patient_id, p.status INTO STRICT patient_key, prescription_status
    FROM public.prescription p WHERE p.prescription_id = NEW.prescription_id;

    IF prescription_status <> 'ACTIVE' THEN
        RETURN NEW;
    END IF;

    -- Take the same transaction lock for both application requests and direct SQL inserts.
    PERFORM pg_advisory_xact_lock(1, patient_key);

    -- EXISTS keeps one alert per matching rule even if the same medication appears in several orders.
    INSERT INTO public.alert_log (item_id, alert_type, severity, message, source_label_id, rule_subject, rule_evidence)
    SELECT NEW.item_id, 'INTERACTION', rule.severity, 'Interaction with current medication: ' || m.name,
           rule.source_label_id, m.name, rule.mechanism
    FROM public.interaction rule
    JOIN public.medication m
      ON m.med_id = CASE WHEN rule.med_id_1 = NEW.med_id THEN rule.med_id_2 ELSE rule.med_id_1 END
    WHERE NEW.med_id IN (rule.med_id_1, rule.med_id_2)
      AND EXISTS (
          SELECT
          FROM public.prescription p
          JOIN public.prescription_item i USING (prescription_id)
          WHERE p.patient_id = patient_key
            AND p.status = 'ACTIVE'
            AND i.med_id = m.med_id
            AND daterange(i.start_date, i.end_date, '[]') && daterange(NEW.start_date, NEW.end_date, '[]')
      )
    ORDER BY rule.interaction_id;

    INSERT INTO public.alert_log (item_id, alert_type, severity, message, source_label_id, rule_subject)
    SELECT NEW.item_id, 'CONTRA', rule.severity, 'Contraindicated for condition: ' || rule.condition_name,
           rule.source_label_id, rule.condition_name
    FROM public.contraindication rule
    WHERE rule.med_id = NEW.med_id
      AND EXISTS (
          SELECT FROM public.patient_condition pc
          WHERE pc.patient_id = patient_key AND lower(btrim(pc.condition_name)) = lower(btrim(rule.condition_name))
      )
    ORDER BY rule.contra_id;

    INSERT INTO public.alert_log (item_id, alert_type, severity, message)
    SELECT NEW.item_id, 'ALLERGY', 'MAJOR',
           'Patient allergy: ' || coalesce(nullif(btrim(a.reaction), ''), 'reaction not recorded')
    FROM public.allergy a
    WHERE a.patient_id = patient_key AND a.med_id = NEW.med_id
    ORDER BY a.allergy_id;

    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.fn_check_medication_safety() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION public.fn_require_prescription_item() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION public.fn_record_alert_override() FROM PUBLIC;

-- An existing installation already has its staff roles. Fresh installs grant view access via roles.sql.
DO $$
DECLARE
    staff_role name;
BEGIN
    FOR staff_role IN SELECT rolname FROM pg_roles WHERE rolname IN ('ms_doctor', 'ms_pharmacist', 'ms_admin')
    LOOP
        EXECUTE format('GRANT SELECT ON public.v_patient_active_medication TO %I', staff_role);
    END LOOP;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ms_admin') THEN
        REVOKE INSERT, UPDATE, TRUNCATE, REFERENCES, TRIGGER ON public.alert_log FROM ms_admin;
        GRANT UPDATE (risk_score) ON public.alert_log TO ms_admin;
    END IF;
END;
$$;
