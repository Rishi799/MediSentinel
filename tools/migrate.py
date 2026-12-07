"""Apply versioned PostgreSQL migrations using the database owner's connection."""
import argparse
from getpass import getpass
import os
from pathlib import Path

import psycopg
from psycopg import sql

from medisentinel import config

MIGRATIONS = Path(__file__).resolve().parents[1] / "sql" / "migrations"


def owner_connection():
    return psycopg.connect(
        host=config.PG_HOST, port=config.PG_PORT, dbname=config.PG_DB,
        user=os.getenv("PG_OWNER", "postgres"),
        password=os.getenv("PGPASSWORD") or (getpass("PostgreSQL owner password: ") if
            os.getenv("MS_PROMPT_OWNER_PASSWORD", "1") == "1" else None),
        autocommit=True,
    )


def migrate(conn):
    for file in sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")):
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(1763450201)")
            conn.execute("CREATE SCHEMA IF NOT EXISTS ms_migrations")
            conn.execute("REVOKE ALL ON SCHEMA ms_migrations FROM PUBLIC")
            conn.execute("""CREATE TABLE IF NOT EXISTS ms_migrations.applied (
                filename text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())""")
            if conn.execute("SELECT 1 FROM ms_migrations.applied WHERE filename=%s", (file.name,)).fetchone():
                print(f"Already applied: {file.name}")
                continue
            installed_by_bootstrap = file.name.startswith("001_") and conn.execute(
                "SELECT to_regclass('public.v_patient_active_medication') IS NOT NULL"
            ).fetchone()[0]
            if not installed_by_bootstrap:
                conn.execute(file.read_text(encoding="utf-8-sig"), prepare=False)
            conn.execute("INSERT INTO ms_migrations.applied(filename) VALUES (%s)", (file.name,))
            print(f"{'Recorded' if installed_by_bootstrap else 'Applied'}: {file.name}")


def provision(conn, seed_demo):
    from argon2 import PasswordHasher

    accounts = {
        "ms_patient_portal": os.environ["MS_PATIENT_PORTAL_PASSWORD"],
        "ms_portal_auth": os.environ["MS_PORTAL_AUTH_PASSWORD"],
    }
    if any(len(word) < 12 for word in accounts.values()) or len(set(accounts.values())) != len(accounts):
        raise ValueError("Portal service passwords must be distinct and at least 12 characters.")
    with conn.transaction():
        conn.execute("SET LOCAL password_encryption = 'scram-sha-256'")
        for role, word in accounts.items():
            conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(word)))
        if seed_demo:
            temporary = os.environ["MS_PORTAL_DEMO_PASSWORD"]
            if len(temporary) < 12:
                raise ValueError("The temporary demo password must have at least 12 characters.")
            count = 0
            for full_name, birthday, username in (
                ("Ravi Kumar", "1958-04-12", "demo_ravi"),
                ("Sara Ali", "1972-09-30", "demo_sara"),
                ("John DSouza", "1990-01-08", "demo_john"),
            ):
                matches = conn.execute("""
                    SELECT patient_id FROM public.patient
                    WHERE full_name=%s AND date_of_birth=%s
                """, (full_name, birthday)).fetchall()
                if len(matches) != 1:
                    raise ValueError(f"The synthetic seed record for {username} must uniquely exist.")
                count += conn.execute("""
                    INSERT INTO ms_portal.patient_account(patient_id,username,password_hash)
                    VALUES (%s,%s,%s) ON CONFLICT DO NOTHING
                """, (matches[0][0], username, PasswordHasher().hash(temporary))).rowcount
            print(f"Created {count} synthetic demo portal accounts.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portal-roles", action="store_true")
    parser.add_argument("--seed-portal-demo", action="store_true")
    args = parser.parse_args()
    with owner_connection() as conn:
        migrate(conn)
        if args.portal_roles or args.seed_portal_demo:
            provision(conn, args.seed_portal_demo)


if __name__ == "__main__":
    main()
