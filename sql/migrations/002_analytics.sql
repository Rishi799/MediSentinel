-- Public-data analytics and review metadata. Clinical tables retain their existing keys.
CREATE SCHEMA IF NOT EXISTS ms_ext;
REVOKE ALL ON SCHEMA ms_ext FROM PUBLIC;

ALTER TABLE public.adverse_signal
    ADD COLUMN IF NOT EXISTS prr_lower double precision,
    ADD COLUMN IF NOT EXISTS prr_upper double precision,
    ADD COLUMN IF NOT EXISTS ror_lower double precision,
    ADD COLUMN IF NOT EXISTS ror_upper double precision,
    ADD COLUMN IF NOT EXISTS evans_flag boolean,
    ADD COLUMN IF NOT EXISTS chi_square double precision;
ALTER TABLE public.adverse_signal
    ALTER COLUMN prr TYPE numeric, ALTER COLUMN ror TYPE numeric;

CREATE TABLE IF NOT EXISTS ms_ext.rxnorm_name (
    normalized_name text PRIMARY KEY CHECK (normalized_name <> ''),
    rxcui varchar(20) REFERENCES public.medication(rxcui),
    source text NOT NULL CHECK (source IN ('openFDA', 'RxNav', 'unmapped')),
    checked_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ms_ext.rule_review (
    rule_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('interaction','contraindication')),
    med_id int NOT NULL REFERENCES public.medication,
    other_med_id int REFERENCES public.medication,
    condition_name varchar(100),
    severity varchar(15) NOT NULL CHECK (severity IN ('MINOR','MODERATE','MAJOR')),
    evidence text,
    confidence double precision NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    source_label_id varchar(60) NOT NULL,
    source text NOT NULL CHECK (btrim(source) <> ''),
    license text NOT NULL CHECK (btrim(license) <> ''),
    status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','APPROVED','REJECTED')),
    reviewer name,
    reviewed_at timestamptz,
    promoted_at timestamptz,
    CHECK (
        (kind = 'interaction' AND other_med_id IS NOT NULL AND med_id < other_med_id AND condition_name IS NULL)
        OR (kind = 'contraindication' AND other_med_id IS NULL AND nullif(btrim(condition_name),'') IS NOT NULL)
    ),
    CHECK (
        (status = 'PENDING' AND reviewer IS NULL AND reviewed_at IS NULL)
        OR (status <> 'PENDING' AND reviewer IS NOT NULL AND reviewed_at IS NOT NULL)
    ),
    CHECK (promoted_at IS NULL OR status = 'APPROVED'),
    UNIQUE NULLS NOT DISTINCT (source_label_id, kind, med_id, other_med_id, condition_name)
);

CREATE INDEX IF NOT EXISTS idx_review_pending
    ON ms_ext.rule_review (rule_id) WHERE status = 'APPROVED' AND promoted_at IS NULL;

CREATE OR REPLACE FUNCTION ms_ext.review_rule(candidate bigint, decision text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF decision IS NULL OR decision NOT IN ('APPROVED', 'REJECTED') THEN
        RAISE EXCEPTION 'Invalid review decision' USING ERRCODE = 'check_violation';
    END IF;
    UPDATE ms_ext.rule_review SET status = decision, reviewer = session_user, reviewed_at = clock_timestamp()
    WHERE rule_id = candidate AND status = 'PENDING';
    RETURN FOUND;
END;
$$;
REVOKE ALL ON FUNCTION ms_ext.review_rule(bigint,text) FROM PUBLIC;

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ms_admin') THEN
        GRANT USAGE ON SCHEMA ms_ext TO ms_admin;
        GRANT SELECT, INSERT, UPDATE ON ms_ext.rxnorm_name TO ms_admin;
        GRANT SELECT ON ms_ext.rule_review TO ms_admin;
        GRANT INSERT (kind, med_id, other_med_id, condition_name, severity, evidence, confidence,
                      source_label_id, source, license) ON ms_ext.rule_review TO ms_admin;
        GRANT EXECUTE ON FUNCTION ms_ext.review_rule(bigint,text) TO ms_admin;
    END IF;
END $$;
