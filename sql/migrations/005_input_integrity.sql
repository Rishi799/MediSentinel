-- Reject invalid future clinical writes while retaining legacy rows for cleanup.
-- Existing records can be inspected and these constraints validated after remediation.
ALTER TABLE public.patient
    ADD CONSTRAINT patient_dob_not_future CHECK (date_of_birth <= CURRENT_DATE) NOT VALID;

ALTER TABLE public.prescription_item
    ADD CONSTRAINT prescription_item_dose_format
        CHECK (dose IS NOT NULL AND dose ~* '^\s*[0-9]+(\.[0-9]+)?\s*(mg|g|mcg|ml|iu|units)\s*$'
               AND substring(dose from '^\s*([0-9]+(\.[0-9]+)?)')::numeric > 0) NOT VALID,
    ADD CONSTRAINT prescription_item_frequency_domain
        CHECK (frequency IS NOT NULL AND frequency IN
            ('once daily','twice daily','three times daily','four times daily',
             'every 8 hours','at bedtime','as needed')) NOT VALID;
