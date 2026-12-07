"""Generate report-level drug–reaction counts, confidence intervals and Evans flags."""
import argparse
from collections import defaultdict
from math import exp, log, sqrt

from pymongo import MongoClient

from medisentinel import config, db

MIN_REPORTS, MIN_PRR, MIN_CHI2 = 3, 2.0, 4.0


def normalized_values(array, field):
    return {"$setUnion": [{"$filter": {
        "input": {"$map": {"input": {"$ifNull": [array, []]}, "as": "entry",
                           "in": {"$trim": {"input": {"$toLower": field}}}}},
        "as": "value", "cond": {"$ne": ["$$value", ""]},
    }}, []]}


REPORT_SETS = [{"$project": {
    "drugs": normalized_values("$patient.drug", {"$ifNull": [
        {"$first": "$$entry.openfda.generic_name"}, "$$entry.medicinalproduct", "",
    ]}),
    "reactions": normalized_values("$patient.reaction", {"$ifNull": ["$$entry.reactionmeddrapt", ""]}),
}}]


def estimates(a, n_drug, n_reaction, n_total):
    """Return PRR/ROR, 95% log intervals and Yates-corrected chi-square.

    The half-cell correction is used only when a cell is zero and all margins are estimable.
    """
    b, c = n_drug - a, n_reaction - a
    d = n_total - a - b - c
    if min(a, b, c, d) < 0:
        raise ValueError("Inconsistent report contingency table")
    margins = (a+b, c+d, a+c, b+d)
    if not a or not all(margins):
        return None
    chi2 = n_total * max(0, abs(a*d - b*c) - n_total/2) ** 2 / (
        margins[0] * margins[1] * margins[2] * margins[3]
    )
    w, x, y, z = (a, b, c, d) if min(a, b, c, d) else (a+.5, b+.5, c+.5, d+.5)
    prr = (w / (w+x)) / (y / (y+z))
    ror = w*z / (x*y)
    se_prr = sqrt(max(0, 1/w - 1/(w+x) + 1/y - 1/(y+z)))
    se_ror = sqrt(1/w + 1/x + 1/y + 1/z)
    return {
        "prr": prr, "ror": ror, "chi2": chi2,
        "prr_lower": exp(log(prr) - 1.96*se_prr), "prr_upper": exp(log(prr) + 1.96*se_prr),
        "ror_lower": exp(log(ror) - 1.96*se_ror), "ror_upper": exp(log(ror) + 1.96*se_ror),
        "evans": a >= MIN_REPORTS and prr >= MIN_PRR and chi2 >= MIN_CHI2,
    }


def disproportionality(a, n_drug, n_reaction, n_total):
    """Compatibility API for the original three-value, uncorrected-cell calculation."""
    if min(a, n_drug-a, n_reaction-a, n_total-n_drug-n_reaction+a) <= 0:
        return None
    stats = estimates(a, n_drug, n_reaction, n_total)
    return round(stats["prr"], 3), round(stats["ror"], 3), round(stats["chi2"], 2)


def is_signal(a, stats):
    return stats is not None and a >= MIN_REPORTS and stats[0] >= MIN_PRR and stats[2] >= MIN_CHI2


def calculate(reports, limit=None):
    prefix = [{"$sort": {"_id": 1}}, {"$limit": limit}] if limit else []
    n_total = min(reports.count_documents({}), limit) if limit else reports.count_documents({})
    pipeline = prefix + REPORT_SETS

    def margins(field):
        return {r["_id"]: r["n"] for r in reports.aggregate(pipeline + [
            {"$unwind": f"${field}"}, {"$group": {"_id": f"${field}", "n": {"$sum": 1}}},
        ], allowDiskUse=True)}

    drugs, reactions = margins("drugs"), margins("reactions")
    cursor = reports.aggregate(pipeline + [
        {"$unwind": "$drugs"}, {"$unwind": "$reactions"},
        {"$group": {"_id": {"drug": "$drugs", "reaction": "$reactions"}, "a": {"$sum": 1}}},
        {"$match": {"a": {"$gte": MIN_REPORTS}}},
    ], allowDiskUse=True, batchSize=2000)

    def rows():
        with cursor:
            for row in cursor:
                drug, reaction = row["_id"]["drug"], row["_id"]["reaction"]
                count = row["a"]
                yield drug, reaction, count, estimates(count, drugs[drug], reactions[reaction], n_total)

    return n_total, rows()


def mine(reports):
    """Original API used by the demo, returning the Evans-positive subset."""
    total, rows = calculate(reports)
    signals = [{"drug": drug, "reaction": reaction, "a": count, **stats}
               for drug, reaction, count, stats in rows if stats and stats["evans"]]
    return total, sorted(signals, key=lambda s: (-s["prr"], -s["a"]))


def persist(conn, rows, medicines):
    fields = ("prr", "ror", "prr_lower", "prr_upper", "ror_lower", "ror_upper", "evans", "chi2")
    with conn.transaction():
        conn.execute("""
            CREATE TEMP TABLE signal_load (
                med_id int,reaction_term varchar(120),report_count int,prr numeric,ror numeric,
                prr_lower float8,prr_upper float8,ror_lower float8,ror_upper float8,evans_flag bool,chi_square float8
            ) ON COMMIT DROP
        """)
        with conn.cursor() as cur, cur.copy("COPY signal_load FROM STDIN") as copy:
            for drug, reaction, count, stats in rows:
                values = [stats.get(key) if stats else None for key in fields]
                if stats is None:
                    values[-2] = False
                for med_id in medicines.get(drug, ()):
                    copy.write_row((med_id, reaction[:120], count, *values))
        return conn.execute("""
            INSERT INTO public.adverse_signal (med_id,reaction_term,report_count,prr,ror,prr_lower,prr_upper,
                                               ror_lower,ror_upper,evans_flag,chi_square)
            SELECT DISTINCT ON (med_id,reaction_term) * FROM signal_load
            ORDER BY med_id,reaction_term,report_count DESC,prr DESC NULLS LAST
            ON CONFLICT (med_id,reaction_term) DO UPDATE SET report_count=excluded.report_count,
                prr=excluded.prr,ror=excluded.ror,prr_lower=excluded.prr_lower,prr_upper=excluded.prr_upper,
                ror_lower=excluded.ror_lower,ror_upper=excluded.ror_upper,evans_flag=excluded.evans_flag,
                chi_square=excluded.chi_square,computed_at=now()
        """).rowcount


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--sample", type=int, help="Stable ID-ordered prefix for testing.")
    args = parser.parse_args()
    if args.sample is not None and args.sample < 1:
        parser.error("Sample must be positive.")
    with MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000) as client:
        total, rows = calculate(client[config.MONGO_DB].adverse_reports, args.sample)
        if args.dry_run:
            count = positive = 0
            for _, _, _, stats in rows:
                count += 1
                positive += bool(stats and stats["evans"])
            print(f"Reports: {total:,} | pairs with at least three reports: {count:,} | Evans flags: {positive:,}")
            return
        with db.connect_as("ms_admin") as conn:
            medicines = defaultdict(set)
            for entry in conn.execute("SELECT med_id,generic_name,name FROM public.medication"):
                for name in (entry["generic_name"], entry["name"]):
                    if name:
                        medicines[name.strip().lower()].add(entry["med_id"])
            for entry in conn.execute("""
                SELECT r.normalized_name,m.med_id FROM ms_ext.rxnorm_name r
                JOIN public.medication m USING (rxcui)
            """):
                medicines[entry["normalized_name"]].add(entry["med_id"])
            written = persist(conn, rows, medicines)
        print(f"Reports: {total:,} | catalogue signal rows written: {written:,}")


if __name__ == "__main__":
    main()
