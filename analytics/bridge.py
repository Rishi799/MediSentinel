"""Stage FDA label candidates and promote only explicitly reviewed rules.

Interaction pairs are stored once with the smaller med_id first (the schema's CHECK), curated rules are
never overwritten, and every rule keeps the openFDA label it came from in source_label_id.
Run:  python -m analytics.bridge            (add --dry-run to only count)
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

from medisentinel import db

RULES_PATH = Path(__file__).resolve().parent.parent / "nlp" / "output" / "rules.jsonl"
SEVERITY_RANK = {"MAJOR": 3, "MODERATE": 2, "MINOR": 1}


def rank(rule):
    return SEVERITY_RANK[rule["severity"]], rule.get("confidence", 0.6)


def plan_rows(rules, med_ids_by_generic):
    """Turn extracted rules into Interaction and Contraindication rows (no database access).

    med_ids_by_generic: lower-case generic name -> list of med_ids. Returns (interactions, contras, skipped)
    where interactions maps (med_id_1, med_id_2) -> row with med_id_1 < med_id_2, keeping the most severe rule.
    """
    interactions, contras, skipped = {}, {}, 0
    for rule in rules:
        drugs = med_ids_by_generic.get(rule["drug"].lower(), [])
        if rule["kind"] == "interaction":
            others = med_ids_by_generic.get(rule["other"].lower(), [])
            if not drugs or not others:
                skipped += 1
                continue
            for a in drugs:
                for b in others:
                    if a == b:
                        continue
                    key = (min(a, b), max(a, b))
                    old = interactions.get(key)
                    if old is None or rank(rule) > rank(old):
                        interactions[key] = {"severity": rule["severity"], "mechanism": rule["mechanism"],
                                             "source_label_id": rule["source_label_id"], "confidence": rule.get("confidence", 0.6)}
        else:
            if not drugs:
                skipped += 1
                continue
            for med_id in drugs:
                key = (med_id, rule["condition"].strip().lower())
                old = contras.get(key)
                if old is None or rank(rule) > rank(old):
                    contras[key] = {"severity": rule["severity"], "source_label_id": rule["source_label_id"],
                                    "confidence": rule.get("confidence", 0.6), "mechanism": rule.get("mechanism")}
    return interactions, contras, skipped


def stage(conn, source):
    with source.open(encoding="utf-8") as output:
        rules = [json.loads(line) for line in output if line.strip()]
    aliases = defaultdict(set)
    for row in conn.execute("SELECT med_id,generic_name,name FROM Medication"):
        for name in (row["generic_name"],row["name"]):
            if name:
                aliases[name.strip().lower()].add(row["med_id"])
    pairs, conditions, skipped = plan_rows(rules, aliases)
    rows = [("interaction", a, b, None, rule["severity"], rule["mechanism"], rule["confidence"],
             rule["source_label_id"]) for (a,b),rule in pairs.items()]
    rows += [("contraindication", med, None, condition, rule["severity"], rule["mechanism"], rule["confidence"],
              rule["source_label_id"]) for (med,condition),rule in conditions.items()]
    return rows, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules", type=Path, default=RULES_PATH)
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--dry-run", action="store_true")
    commands.add_argument("--review", nargs=2, metavar=("RULE_ID","DECISION"))
    commands.add_argument("--promote-approved", action="store_true")
    args = parser.parse_args()
    with db.connect_as("ms_admin") as conn:
        if args.review:
            candidate, decision = args.review
            if not candidate.isdecimal() or decision.upper() not in ("APPROVED","REJECTED"):
                parser.error("Review requires a numeric rule ID and APPROVED or REJECTED.")
            changed = conn.execute("SELECT ms_ext.review_rule(%s,%s) AS result",
                                   (int(candidate),decision.upper())).fetchone()["result"]
            print("Review recorded." if changed else "No pending candidate with that ID.")
            return
        if args.promote_approved:
            pending = conn.execute("SELECT rule_id FROM ms_ext.rule_review WHERE status='APPROVED' "
                                   "AND promoted_at IS NULL ORDER BY rule_id").fetchall()
            count = sum(conn.execute("SELECT ms_ext.promote_rule(%s) AS result",
                                     (row["rule_id"],)).fetchone()["result"] for row in pending)
            print(f"Processed {count:,} approved rules and re-scanned affected active orders.")
            return
        rows, skipped = stage(conn, args.rules)
        print(f"Resolved candidates: {len(rows):,} | unmatched extracted rules: {skipped:,}")
        if args.dry_run:
            return
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO ms_ext.rule_review(kind,med_id,other_med_id,condition_name,severity,evidence,
                    confidence,source_label_id,source,license)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'FDA openFDA drug labeling','openFDA terms of service')
                ON CONFLICT DO NOTHING
            """, rows)
            print(f"Staged {cur.rowcount:,} new candidates. Their status is PENDING.")


if __name__ == "__main__":
    main()
