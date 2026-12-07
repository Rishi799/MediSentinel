# MediSentinel

**An Intelligent Medication Safety and Adverse-Reaction Surveillance System**
DBMS Laboratory Project (CD252IA) · RV College of Engineering · Dept. of CSE (AI & ML)

When a medicine is added to a patient's prescription, a database trigger checks it
against the patient's other active medicines (interactions), medical conditions
(contraindications) and allergies, and records an alert for anything unsafe.
Large openFDA datasets live in MongoDB and keep the safety rules up to date.

## Folder structure

```
MediSentinel/
├── README.md
├── CONTRIBUTING.md          how we use git (branches, pull requests, rules)
├── requirements.txt         Python packages
├── pyproject.toml           makes `medisentinel` importable everywhere (pip install -e .)
├── .env.example             copy to .env and fill in (never commit .env)
├── medisentinel/            shared Python code                                  (Person A)
│   ├── config.py            settings from .env
│   ├── constants.py         dropdown values shared by forms and test data
│   └── db/                  PostgreSQL functions used by the app and scripts
├── app/                     Streamlit app: login, dashboard, forms, alerts, analytics (Person C)
├── ingestion/               openFDA → MongoDB, Medication loader, Indian brands, test data (Person B)
├── nlp/                     rule extraction from FDA label text, gold set and evaluation (Phase 2)
├── ml/                      risk model: features, training, alert scoring           (Phase 2)
├── analytics/               rule bridge (labels → SQL rules), PRR/ROR signal mining  (Phase 2)
├── reports/                 report chapters, paper sections, figures, screenshots
├── sql/
│   ├── schema.sql           tables, keys, constraints, indexes, trigger, function, view
│   ├── roles.sql            login roles ms_doctor / ms_pharmacist / ms_admin / ms_patient, rights and Row-Level Security
│   ├── seed_demo.sql        sample data (fires the safety trigger)
│   ├── queries.sql          joins, subquery, aggregation, window function
│   ├── benchmark.sql        EXPLAIN ANALYZE queries used by tools/benchmark.py
│   ├── test_invalid_inserts.sql  invalid writes the database must refuse (validation demo)
│   └── 00_run_all.sql       one-shot schema + seed for psql
├── tests/                   automated tests (python -m pytest)
└── tools/
    ├── check_setup.py       checks .env, PostgreSQL logins and MongoDB on your machine
    ├── benchmark.py         index and trigger benchmarks → reports/benchmark_results.md
    └── run_demo.py          zero-install check of the SQL logic (Python sqlite3)
```

## Setup (each member, once)

Needs **PostgreSQL 18**, **MongoDB 8** and **Python 3.13**.

1. **Clone and install**
   ```bash
   git clone https://github.com/Rishi799/MediSentinel.git
   cd MediSentinel
   py -3.13 -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   pip install -e .
   ```
2. **Create `.env`**: copy `.env.example` to `.env` and choose three passwords for
   `MS_DOCTOR_PASSWORD`, `MS_PHARMACIST_PASSWORD` and `MS_ADMIN_PASSWORD`.
3. **Build the database** (in a terminal, as the `postgres` user):
   ```bash
   createdb -U postgres medisentinel
   psql -U postgres -d medisentinel -f sql/schema.sql
   psql -U postgres -d medisentinel -f sql/seed_demo.sql
   psql -U postgres -d medisentinel -f sql/roles.sql -v doctor_pw=... -v pharmacist_pw=... -v admin_pw=...
   ```
   Use the same three passwords as in your `.env`. Re-run `roles.sql` whenever you rebuild `schema.sql`.
4. **Check everything:**
   ```bash
   python tools/check_setup.py
   python -m pytest
   ```
   All lines should say OK and all tests should pass.
5. **Load the openFDA data and demo patients** (once):
   ```bash
   python ingestion/load_openfda.py
   python ingestion/load_medications.py
   python ingestion/generate_synthetic.py
   ```

## Phase 2 pipeline

Run these in order after the Phase 1 data is loaded (each step can be re-run safely):

```bash
python -m nlp.extract_rules              # FDA label text → nlp/output/rules.jsonl
python -m analytics.bridge               # rules → Interaction / Contraindication (with source_label_id)
python ingestion/load_indian_brands.py   # Indian brands (Dolo 650, Ecosprin …) + their generic's rules
python -m analytics.signal_mining        # FAERS reports → PRR / ROR signals in Adverse_Signal
python -m ml.score_alerts                # model risk score on every alert (Alert_Log.risk_score)
python -m nlp.evaluate --reviewed        # precision / recall / F1 against nlp/gold/gold_sheet.csv
python tools/benchmark.py                # index and trigger benchmarks → reports/benchmark_results.md
```

To train the risk model again: `python -m ml.build_dataset` then `python -m ml.train_risk_model`.

## Run the app

```bash
streamlit run app/Home.py
```

Sign in with `ms_doctor`, `ms_pharmacist` or `ms_admin` and the matching password from your `.env`.
To try the patient view, sign in as `ms_admin`, open a patient on the Patients page and create their
login under **Patient login**, then sign in as `pt_<patient_id>` with that password.

| Page | What it shows |
|---|---|
| Dashboard | headline numbers, active alerts by type and severity, latest alerts and prescriptions |
| Patients | searchable records, a profile with conditions, allergies, active medicines and alerts; registration form with optional patient login (admin) |
| Prescriptions | new prescription beside the patient's safety context, the trigger's verdict as alert cards; history |
| Safety alerts | filters by patient, severity and type; doctor override with a reason; override audit trail |
| Drug safety data | openFDA labels and adverse-event reports from MongoDB, label lookup, PRR/ROR signals |
| Analytics | rules learned from FDA labels, risk-score distribution, signal map, alerts by department, override audit |
| My health | patients only: their own profile, medicines, prescriptions and safety alerts (read only) |

## Login roles

| Role | Can |
|---|---|
| `ms_doctor` | write prescriptions, view patients, view and override alerts |
| `ms_pharmacist` | view only |
| `ms_admin` | registers patients and creates their logins; medication master and data loading; everything except writing prescriptions |
| `pt_<patient_id>` (group `ms_patient`) | view **only their own** record, prescriptions and alerts |

Work is split like a hospital: the **admin registers** a patient, a **doctor prescribes**. PostgreSQL enforces it:
only `ms_admin` may INSERT into Patient, Patient_Condition and Allergy, and only `ms_doctor` into Prescription
and Prescription_Item.

Alerts are written **only by the safety trigger** (`SECURITY DEFINER`); no login can create,
edit or delete an alert directly. A doctor can only mark one as overridden, with a reason.

A patient's limits are enforced by PostgreSQL, not the app: **Row-Level Security** policies on
Patient, Patient_Condition, Allergy, Prescription, Prescription_Item and Alert_Log return only rows
of `current_patient_id()` (read from the `pt_<id>` login name), and column grants hide the clinical
`override_reason` and `risk_score`. No table or the ER design changed. The safety trigger runs as the
table owner, so RLS never hides an allergy or interaction from it.

## Data model

- **7 entity types:** Patient, Doctor, Prescription, Prescription_Item, Medication, Alert, Adverse_Signal
- **8 relationships:** Receives, Writes, Contains, For, Raises, Allergic_To, Interacts_With (recursive), Has_Signal
- **11 tables** (BCNF): Patient, Doctor, Medication, Prescription, Prescription_Item,
  Interaction, Contraindication, Patient_Condition, Allergy, Adverse_Signal, Alert_Log

## Technology

PostgreSQL 18 · MongoDB 8 · Python 3.13 (psycopg, pymongo, Streamlit) · openFDA + RxNorm data ·
Phase 2: spaCy/scispaCy (NLP), scikit-learn (ML)

## Status

| Phase | Scope | Status |
|---|---|---|
| Design | ER diagram, relational mapping, DFD, synopsis, SRS | Done |
| 1 | Database layer, login roles, MongoDB + openFDA data, forms with validation → Partial Demo | Done (tag `v1-partial-demo`) |
| 2 | NLP rule extraction, PRR/ROR signals, ML risk score, dashboard, paper and report | In progress |

## Team

| USN | Name | Role |
|---|---|---|
| | Rishi Agarwal | Person A – repo lead, database & integration |
| | Sambhav | Person B – data & NoSQL |
| | Priyanshi Gupta | Person C – application & AI |
