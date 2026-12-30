"""Read-only surveillance queries, executed with the signed-in PostgreSQL role."""
from medisentinel import db


def rule_totals(conn):
    return conn.execute("""
        SELECT 'Interaction' AS kind, count(*) AS total,
               count(source_label_id) AS learned
        FROM Interaction
        UNION ALL
        SELECT 'Contraindication', count(*), count(source_label_id)
        FROM Contraindication
    """).fetchall()


def rules_in_review(conn):
    """FDA rules extracted from labels that still wait for a reviewer."""
    return conn.execute("SELECT count(*) AS n FROM ms_ext.rule_review WHERE status = 'PENDING'").fetchone()["n"]


def review_by_severity(conn):
    """Extracted rules waiting for review, by type and severity."""
    return conn.execute("""
        SELECT initcap(kind) AS kind, severity, count(*) AS rules
        FROM ms_ext.rule_review WHERE status = 'PENDING'
        GROUP BY 1, 2 ORDER BY 1, 2
    """).fetchall()


def review_per_medicine(conn, limit=5):
    """Medicines with the most rules waiting for review (catalogue generics only)."""
    return conn.execute("""
        WITH r AS (
            SELECT med_id FROM ms_ext.rule_review WHERE status = 'PENDING'
            UNION ALL
            SELECT other_med_id FROM ms_ext.rule_review WHERE status = 'PENDING' AND other_med_id IS NOT NULL
        )
        SELECT m.name AS medicine, count(*) AS rules
        FROM r JOIN Medication m USING (med_id)
        WHERE m.rxcui IS NOT NULL OR m.med_id <= 10
        GROUP BY m.name ORDER BY rules DESC, m.name LIMIT %s
    """, (limit,)).fetchall()


def alert_totals(conn):
    return conn.execute("""
        SELECT count(*) AS total, count(risk_score) AS scored,
               count(*) FILTER (WHERE overridden) AS overridden,
               (SELECT count(*) FROM Adverse_Signal) AS signals
        FROM Alert_Log
    """).fetchone()


def prescription_alert_outcomes(conn):
    """How many saved prescriptions produced at least one recorded safety alert."""
    return conn.execute("""
        SELECT count(*) AS total,
               count(*) FILTER (WHERE EXISTS (
                   SELECT 1 FROM Prescription_Item i JOIN Alert_Log a USING (item_id)
                   WHERE i.prescription_id = p.prescription_id
               )) AS with_alert
        FROM Prescription p
    """).fetchone()


def learned_by_severity(conn):
    return conn.execute("""
        WITH learned AS (
            SELECT 'Interaction' AS kind, severity
            FROM Interaction WHERE source_label_id IS NOT NULL
            UNION ALL
            SELECT 'Contraindication', severity
            FROM Contraindication WHERE source_label_id IS NOT NULL
        ), counts AS (
            SELECT kind, CASE WHEN severity IN ('MAJOR', 'MODERATE', 'MINOR')
                             THEN severity ELSE 'Unknown' END AS severity, count(*) AS rules
            FROM learned GROUP BY 1, 2
        )
        SELECT k.kind, s.severity, coalesce(c.rules, 0) AS rules
        FROM (VALUES ('Interaction'), ('Contraindication')) k(kind)
        CROSS JOIN (VALUES ('MAJOR'), ('MODERATE'), ('MINOR'), ('Unknown')) s(severity)
        LEFT JOIN counts c USING (kind, severity)
        ORDER BY k.kind, s.severity
    """).fetchall()


def risk_distribution(conn):
    return conn.execute("""
        WITH binned AS (
            SELECT least(floor(risk_score * 10)::int, 9) AS bin,
                   coalesce(severity, 'Unknown') AS severity
            FROM Alert_Log WHERE risk_score IS NOT NULL
        )
        SELECT bin / 10.0 AS lower, (bin + 1) / 10.0 AS upper, severity, count(*) AS alerts
        FROM binned GROUP BY bin, severity ORDER BY bin, severity
    """).fetchall()


def signal_map(conn):
    return conn.execute("""
        SELECT m.name AS medicine, s.reaction_term AS reaction, s.report_count AS reports,
               s.prr::float AS prr, s.evans_flag,
               CASE WHEN s.prr > %s THEN 'Above 2' ELSE '2 or below' END AS band
        FROM Adverse_Signal s JOIN Medication m USING (med_id)
        WHERE s.prr IS NOT NULL AND s.report_count IS NOT NULL
        ORDER BY s.prr DESC, s.signal_id
    """, (2,)).fetchall()


def alerts_by_department(conn):
    return conn.execute("""
        SELECT coalesce(nullif(trim(d.specialty), ''), 'Unspecified') AS department,
               coalesce(a.severity, 'Unknown') AS severity, count(*) AS alerts
        FROM Alert_Log a JOIN Prescription_Item i USING (item_id)
        JOIN Prescription p USING (prescription_id) JOIN Doctor d USING (doctor_id)
        GROUP BY 1, 2 ORDER BY 1, 2
    """).fetchall()


def recent_overrides(conn):
    return db.get_overridden_alerts(conn, limit=20)


def risk_summary(conn):
    """Mean model score and how many active alerts are high risk (score >= 0.66)."""
    return conn.execute("""
        SELECT avg(risk_score)::float AS mean_score,
               count(*) FILTER (WHERE risk_score >= 0.66 AND NOT overridden) AS high_risk
        FROM Alert_Log WHERE risk_score IS NOT NULL
    """).fetchone()


def top_signals(conn, limit=8):
    """Strongest signals with at least 3 reports, strongest first."""
    return conn.execute("""
        SELECT m.name AS medicine, s.reaction_term AS reaction, s.report_count AS reports,
               s.prr::float AS prr, s.ror::float AS ror
        FROM Adverse_Signal s JOIN Medication m USING (med_id)
        WHERE s.evans_flag IS TRUE
        ORDER BY s.prr DESC, s.report_count DESC LIMIT %s
    """, (limit,)).fetchall()


def rules_per_medicine(conn, limit=8):
    """Medicines with the most FDA-derived interaction and contraindication rules (catalogue generics only)."""
    return conn.execute("""
        WITH r AS (
            SELECT med_id_1 AS med_id FROM Interaction WHERE source_label_id IS NOT NULL
            UNION ALL SELECT med_id_2 FROM Interaction WHERE source_label_id IS NOT NULL
            UNION ALL SELECT med_id FROM Contraindication WHERE source_label_id IS NOT NULL
        )
        SELECT m.name AS medicine, count(*) AS rules
        FROM r JOIN Medication m USING (med_id)
        WHERE m.rxcui IS NOT NULL OR m.med_id <= 10
        GROUP BY m.name ORDER BY rules DESC, m.name LIMIT %s
    """, (limit,)).fetchall()
