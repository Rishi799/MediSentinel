import argparse
from collections import defaultdict

from pymongo import MongoClient

from medisentinel import config, db


def label_to_medication(label: dict) -> dict | None:
    """Map one openFDA label to its harmonized primary medication concept."""
    if not isinstance(label, dict) or not isinstance(label.get("openfda"), dict):
        return None
    openfda = label["openfda"]
    generic_names = openfda.get("generic_name")
    if not generic_names or not generic_names[0] or not str(generic_names[0]).strip():
        return None
    raw_generic = str(generic_names[0]).strip()
    brands = openfda.get("brand_name") or []
    raw_name = str(brands[0]).strip() if brands and brands[0] else raw_generic
    rxcuis = openfda.get("rxcui") or []
    rxcui = str(rxcuis[0]).strip()[:20] if rxcuis and rxcuis[0] else None
    classes = openfda.get("pharm_class_epc") or []
    drug_class = str(classes[0]).strip().removesuffix(" [EPC]")[:100] if classes and classes[0] else None
    return {"name": (raw_name or raw_generic).title()[:150], "generic_name": raw_generic.lower()[:150],
            "rxcui": rxcui, "drug_class": drug_class}


def normalize(value):
    return " ".join(str(value or "").lower().split())


def catalogue(labels):
    by_concept, unmapped, aliases = {}, {}, defaultdict(set)
    for label in labels:
        med = label_to_medication(label)
        if med is None:
            continue
        concept = med["rxcui"]
        if concept:
            by_concept.setdefault(concept, med)
        else:
            unmapped.setdefault(med["generic_name"], med)
        for name in [med["name"], med["generic_name"], *(label["openfda"].get("brand_name") or [])]:
            if normalized := normalize(name):
                if concept:
                    aliases[normalized].add(concept)
                else:
                    aliases[normalized]
    return by_concept, unmapped, aliases


def load_medications(limit=0):
    with MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000) as client:
        labels = client[config.MONGO_DB].medication_labels
        with labels.find({}, {"openfda": 1}, batch_size=2000).sort("_id").limit(limit) as cursor:
            mapped, unmapped, aliases = catalogue(cursor)
    with db.connect_as("ms_admin") as conn, conn.transaction():
        conn.execute("""CREATE TEMP TABLE catalogue_load (
            rxcui varchar(20),name varchar(150),generic_name varchar(150),drug_class varchar(100)
        ) ON COMMIT DROP""")
        with conn.cursor() as cur, cur.copy("COPY catalogue_load FROM STDIN") as copy:
            for rows in (mapped.values(), unmapped.values()):
                for row in rows:
                    copy.write_row(tuple(row[key] for key in ("rxcui","name","generic_name","drug_class")))
        matched = conn.execute("""
            INSERT INTO Medication(rxcui,name,generic_name,drug_class)
            SELECT * FROM catalogue_load WHERE rxcui IS NOT NULL
            ON CONFLICT (rxcui) DO UPDATE SET
                generic_name=coalesce(Medication.generic_name,excluded.generic_name),
                drug_class=coalesce(Medication.drug_class,excluded.drug_class)
            WHERE (Medication.generic_name IS NULL AND excluded.generic_name IS NOT NULL) OR
                  (Medication.drug_class IS NULL AND excluded.drug_class IS NOT NULL)
        """).rowcount
        other = conn.execute("""
            INSERT INTO Medication(rxcui,name,generic_name,drug_class)
            SELECT * FROM catalogue_load c WHERE rxcui IS NULL AND NOT EXISTS (
                SELECT FROM Medication m WHERE lower(m.generic_name)=lower(c.generic_name))
        """).rowcount
        cache = conn.execute("SELECT to_regclass('ms_ext.rxnorm_name') IS NOT NULL AS present").fetchone()
        if cache["present"]:
            conn.execute("CREATE TEMP TABLE name_load (name text,rxcui varchar(20),source text) ON COMMIT DROP")
            with conn.cursor() as cur, cur.copy("COPY name_load FROM STDIN") as copy:
                for name, concepts in aliases.items():
                    concept = next(iter(concepts)) if len(concepts) == 1 else None
                    copy.write_row((name, concept, "openFDA" if concept else "unmapped"))
            conn.execute("""
                INSERT INTO ms_ext.rxnorm_name(normalized_name,rxcui,source)
                SELECT * FROM name_load
                ON CONFLICT (normalized_name) DO UPDATE SET rxcui=excluded.rxcui,
                     source=excluded.source,checked_at=now()
                WHERE ms_ext.rxnorm_name.source <> 'RxNav'
            """)
        print(f"Official RxCUIs found: {len(mapped):,} | new or enriched concepts: {matched:,} | "
              f"unmapped medicines added: {other:,} | cached label aliases: {len(aliases) if cache['present'] else 0:,}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Refresh the medication catalogue from harmonized openFDA labels.")
    parser.add_argument("--limit", type=int, default=0, help="Maximum labels for a test run. Zero uses all labels.")
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("Limit cannot be negative.")
    load_medications(args.limit)
