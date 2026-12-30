-- Preserve earlier direct imports, then enforce review before FDA-sourced rules go live.
-- Curated rules (no source_label_id) remain active for the seeded demonstration.
CREATE TABLE ms_ext.unreviewed_interaction_archive AS
SELECT i.*, clock_timestamp() AS archived_at FROM public.interaction i WHERE false;
CREATE TABLE ms_ext.unreviewed_contraindication_archive AS
SELECT c.*, clock_timestamp() AS archived_at FROM public.contraindication c WHERE false;

INSERT INTO ms_ext.unreviewed_interaction_archive
SELECT i.*, clock_timestamp() FROM public.interaction i WHERE i.source_label_id IS NOT NULL;
INSERT INTO ms_ext.unreviewed_contraindication_archive
SELECT c.*, clock_timestamp() FROM public.contraindication c WHERE c.source_label_id IS NOT NULL;

DELETE FROM public.interaction WHERE source_label_id IS NOT NULL;
DELETE FROM public.contraindication WHERE source_label_id IS NOT NULL;

CREATE FUNCTION ms_ext.require_approved_rule()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.source_label_id IS NULL THEN RETURN NEW; END IF;
    IF TG_TABLE_NAME = 'interaction' THEN
        IF NOT EXISTS (
            SELECT FROM ms_ext.rule_review r
            WHERE r.kind = 'interaction' AND r.status = 'APPROVED'
              AND r.med_id = NEW.med_id_1 AND r.other_med_id = NEW.med_id_2
              AND r.source_label_id = NEW.source_label_id
        ) THEN
            RAISE EXCEPTION 'FDA interaction rule requires an approved review candidate'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NOT EXISTS (
        SELECT FROM ms_ext.rule_review r
        WHERE r.kind = 'contraindication' AND r.status = 'APPROVED'
          AND r.med_id = NEW.med_id
          AND lower(btrim(r.condition_name)) = lower(btrim(NEW.condition_name))
          AND r.source_label_id = NEW.source_label_id
    ) THEN
        RAISE EXCEPTION 'FDA contraindication rule requires an approved review candidate'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION ms_ext.require_approved_rule() FROM PUBLIC;
CREATE TRIGGER trg_interaction_review_gate
BEFORE INSERT OR UPDATE ON public.interaction FOR EACH ROW
EXECUTE FUNCTION ms_ext.require_approved_rule();
CREATE TRIGGER trg_contraindication_review_gate
BEFORE INSERT OR UPDATE ON public.contraindication FOR EACH ROW
EXECUTE FUNCTION ms_ext.require_approved_rule();

REVOKE ALL ON ms_ext.unreviewed_interaction_archive,
              ms_ext.unreviewed_contraindication_archive FROM PUBLIC;
GRANT SELECT ON ms_ext.unreviewed_interaction_archive,
                ms_ext.unreviewed_contraindication_archive TO ms_admin;
