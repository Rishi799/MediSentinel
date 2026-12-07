# MediSentinel database extensions

The clinical tables and original prescription safety trigger retain their names and entry points. Apply the numbered migrations with the database owner. The private schemas grant privileges explicitly.

```mermaid
erDiagram
    PATIENT ||--o| PATIENT_ACCOUNT : has
    PATIENT_ACCOUNT ||--o{ PATIENT_SESSION : authenticates
    PATIENT ||--o{ PATIENT_REPORT : submits
    PATIENT ||--o{ PATIENT_FEEDBACK : submits
    MEDICATION o|--o{ PATIENT_REPORT : concerns
    DOCTOR ||--o{ CLINICIAN_BINDING : identifies
    MEDICATION o|--o{ RXNORM_NAME : resolves
    MEDICATION ||--o{ RULE_REVIEW : subjects
    MEDICATION o|--o{ RULE_REVIEW : partners
    MEDICATION ||--o{ DOSE_RULE : limits
    PRESCRIPTION_ITEM ||--o{ ALERT_LOG : generates
```

| Relation | Candidate keys and dependencies |
|---|---|
| ms_migrations.applied | filename → applied_at |
| ms_ext.rxnorm_name | normalized_name → rxcui and reconciliation metadata. rxcui references the medication's alternate key when resolved. |
| ms_ext.rule_review | rule_id and source_label_id + kind + med_id + other_med_id + condition_name each determine the review, evidence and provenance. Optional operands use NULLS NOT DISTINCT for deduplication. |
| ms_ext.dose_rule | med_id + organ + grade → max_daily_mg and source. A general row provides the max daily dose. Renal and hepatic rows supply patient-specific caps. |
| ms_ext.audit_log | audit_id → actor, role, operation, relation, row ID, timestamp and snapshots. JSONB images preserve the historical values at each event. |
| ms_portal.patient_account | account_id, patient_id and username are candidate keys and each determines the authentication attributes. |
| ms_portal.patient_session | token_hash → account_id, expiry and session activity. Multiple logins may belong to one account. |
| ms_portal.patient_feedback | feedback_id → patient_id, message and timestamp. |
| ms_portal.patient_report | report_id → patient_id, optional med_id, onset, symptoms and submission time. |
| ms_portal.clinician_binding | PostgreSQL login → doctor_id. A doctor can have more than one separately identified login. |

Clinical names and demographics are referenced by keys. The independent portal transactions and rules put their attributes under their candidate keys. Audit snapshots and the redundant ALERT_LOG state flag are historical and compatibility exceptions respectively. A CHECK and trigger keep state and the legacy flag aligned.

```mermaid
flowchart LR
    P[Patient] --> A[Authenticate and rotate password]
    A --> S[(Account and hashed session)]
    P --> M[Read medications, safety notes and history]
    M --> V[Security barrier patient views]
    M --> D[Download and reminder display]
    P --> F[Submit feedback or symptoms]
    F --> Q[(Patient feedback and reports)]
    Q --> T[Scoped treating-doctor views]
    A --> L[(Audit events)]
    M --> L
    F --> L
```

## Clinical backend

Combined risk is HIGH for MAJOR rules or a model score of at least 0.66. An otherwise applicable MODERATE rule or a score of at least 0.33 is MEDIUM. The remaining combinations are LOW. Rule severity stays independent of model output. Scores are recalculated with `python -m ml.score_alerts`.

Only reviewed and approved candidates enter the promotion procedure. It rechecks affected active orders with the existing patient advisory lock. Item-specific duplicate findings are suppressed while active. The rescan also avoids a second equivalent active finding on the same medicine and patient. Dose screening needs an explicit source, a supported mg dose, and a recognized frequency. Assigning a shared class may create a duplicate-therapy advisory even when co-prescribing is intentional.

Signal intervals use log-scale 95% confidence intervals. The Evans flag requires at least three reports, PRR at least two and Yates-corrected chi-square at least four. FAERS signals indicate disproportionate reporting and require clinical review. RxNorm mappings use harmonized FDA labels and exact normalized names. Unresolved names remain unresolved.

## Threat model

Preserve the database owner and role separation. The portal clinical database identity can read only patient-facing views and execute allowlisted writes. The request transaction must present the current patient ID and its matching unexpired session token. SQL injection is additionally constrained through bound parameters. Password authentication uses Argon2id and the restricted broker role. Staff login throttling operates per application process. HTTPS, network isolation, a trusted proxy, deployment-level abuse controls and off-host audit retention are operator responsibilities.

Use a dedicated PostgreSQL login for each clinician who reads submissions. Grant its appropriate staff privileges and have the database owner bind that login to a DOCTOR row in `ms_portal.clinician_binding`. Use `ms_portal.v_treating_doctor_reports` and `ms_portal.v_treating_doctor_feedback` from that clinician's connection. Those views limit results to patients the bound doctor has prescribed for. The original shared doctor login has no binding by default.

Patient reminder times are suggestions derived from the displayed frequency. This portal has no external notification delivery. Portal records, exports and audit logs may contain sensitive data. The local demo uses synthetic patients only.
