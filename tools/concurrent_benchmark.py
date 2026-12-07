"""Measure concurrent committed doctor orders on a disposable PostgreSQL database."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Barrier
from time import perf_counter

from psycopg.rows import dict_row

from medisentinel import config, db
from tools.benchmark import bulk_load
from tools.migrate import owner_connection

INSERT = """INSERT INTO Prescription_Item(prescription_id,med_id,dose,frequency)
            VALUES (%s,%s,'10 mg','once daily')"""


def load_workload(conn):
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("ALTER TABLE prescription_item DISABLE TRIGGER trg_medication_safety_extras")
        first, sizes = bulk_load(cur, prescriptions=45_000, seed_alerts=False)
        cur.execute("ALTER TABLE prescription_item ENABLE TRIGGER trg_medication_safety_extras")
        return first, sizes


def run_orders(first, workers, orders):
    ready = Barrier(workers, timeout=30)

    def run(worker):
        durations = []
        with db.connect_as("ms_doctor") as conn:
            ready.wait()
            for index in range(orders):
                # Deliberately contend on the same 16 patients across sessions.
                person = first + (index + worker) % 16
                start = perf_counter()
                db.create_prescription(conn, person, 1, [
                    {"med_id": 2 + index % 3, "dose": "10 mg", "frequency": "once daily"},
                ])
                durations.append((perf_counter() - start) * 1000)
        return durations

    with ThreadPoolExecutor(max_workers=workers) as pool:
        measured = sorted(value for batch in pool.map(run, range(workers)) for value in batch)
    percentiles = [measured[ceil(len(measured) * part) - 1] for part in (.50, .95, .99)]
    return len(measured), percentiles, measured[-1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--orders", type=int, default=50, help="Committed orders per connection.")
    args = parser.parse_args()
    if not config.PG_DB.startswith("ms_benchmark") or min(args.workers, args.orders) < 1:
        parser.error("Use a disposable database named ms_benchmark* and positive workload settings.")
    with owner_connection() as conn:
        exists = conn.execute("SELECT 1 FROM patient WHERE full_name LIKE 'Benchmark patient %' LIMIT 1")
        if exists.fetchone():
            parser.error("Use a fresh disposable database for a repeatable benchmark.")
        first, sizes = load_workload(conn)
        with conn.transaction(force_rollback=True):
            rx = conn.execute("INSERT INTO prescription(patient_id,doctor_id) VALUES (%s,1) "
                              "RETURNING prescription_id", (first,)).fetchone()[0]
            profile = conn.execute("EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) " + INSERT,
                                   (rx, 2)).fetchone()[0][0]
        print(conn.execute("SHOW server_version").fetchone()[0])
    print("Synthetic workload:", sizes)
    print("EXPLAIN execution (ms):", profile["Execution Time"])
    print("EXPLAIN buffer hits/read:", profile["Plan"]["Shared Hit Blocks"], profile["Plan"]["Shared Read Blocks"])
    print("EXPLAIN triggers:", profile.get("Triggers", []))
    count, (p50, p95, p99), maximum = run_orders(first, args.workers, args.orders)
    print(f"{args.workers} concurrent doctor sessions, {count} committed orders: "
          f"p50={p50:.3f} ms, p95={p95:.3f} ms, p99={p99:.3f} ms, max={maximum:.3f} ms")
    if sizes["items"] < 100_000 or p99 >= 1000:
        raise SystemExit("The requested data volume or p99 latency target was missed.")


if __name__ == "__main__":
    main()
