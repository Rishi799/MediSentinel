"""Resume official openFDA ZIP ingestion or follow API cursors without offset pagination."""
import argparse
import json
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zipfile import ZipFile

import ijson
from pymongo import MongoClient, ReplaceOne
import requests

from medisentinel import config

MANIFEST = "https://api.fda.gov/download.json"
BATCH = 1000
SOURCES = {"event": ("adverse_reports", "safetyreportid"), "label": ("medication_labels", "id")}
STATE = Path("data/openfda/checkpoint.json")


def request(session, url, **kwargs):
    """Retry transient errors, including throttling; keep credentials out of diagnostics."""
    for attempt in range(7):
        delay = min(2 ** attempt, 60)
        try:
            response = session.get(url, timeout=(15, 90), **kwargs)
            if response.ok or response.status_code == 404:
                return response
            status = response.status_code
            retry_after = response.headers.get("Retry-After", "")
            response.close()
            if status not in {408, 429, 500, 502, 503, 504}:
                raise RuntimeError(f"openFDA request returned HTTP {status}")
            if retry_after.isdecimal():
                delay = max(delay, int(retry_after))
        except (requests.ConnectionError, requests.Timeout):
            pass
        if attempt < 6:
            time.sleep(delay)
    raise RuntimeError("openFDA request exceeded its retry budget")


def checkpoint(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(state, file)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    temporary.replace(path)


def partitions(rows, from_quarter, through_quarter):
    """Walk one part per quarter per round to retain a broad time window when capped."""
    grouped = defaultdict(list)
    for row in rows:
        path = urlsplit(row["file"]).path
        quarter = re.search(r"/(\d{4}q[1-4])/", path)
        if quarter:
            key = quarter[1]
            if (from_quarter and key < from_quarter) or (through_quarter and key > through_quarter):
                continue
        else:
            key = ""
        grouped[key].append(row["file"])
    groups = [sorted(files) for _, files in sorted(grouped.items(), reverse=True)]
    return [group[i] for i in range(max(map(len, groups), default=0)) for group in groups if i < len(group)]


def archive(session, url, directory):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "download.open.fda.gov":
        raise ValueError("Unexpected openFDA ZIP origin")
    relative = Path(*parsed.path.strip("/").split("/"))
    if ".." in relative.parts:
        raise ValueError("Unexpected openFDA archive path")
    path = directory / relative
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    for attempt in range(4):
        try:
            with request(session, url, stream=True) as response, partial.open("wb") as output:
                if not response.ok:
                    raise RuntimeError("An FDA archive is no longer available")
                for chunk in response.iter_content(1024 * 1024):
                    output.write(chunk)
            with ZipFile(partial) as source:
                if not any(name.endswith(".json") for name in source.namelist()):
                    raise RuntimeError("The FDA archive contains no JSON member")
            partial.replace(path)
            return path
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
            if attempt == 3:
                raise RuntimeError("An FDA archive download repeatedly disconnected") from None
            time.sleep(2 ** attempt)
        finally:
            partial.unlink(missing_ok=True)
    raise AssertionError("Unreachable")


def documents(path):
    with ZipFile(path) as archive_file:
        for member in archive_file.namelist():
            if member.endswith(".json"):
                with archive_file.open(member) as stream:
                    yield from ijson.items(stream, "results.item", use_float=True)


def write_batch(collection, rows, id_field):
    ops = []
    for row in rows:
        key = row.get(id_field)
        if key:
            payload = {**row, "_id": str(key)}
            ops.append(ReplaceOne({"_id": payload["_id"]}, payload, upsert=True))
    return collection.bulk_write(ops, ordered=False).upserted_count if ops else 0


def ingest_bulk(session, collection, id_field, urls, limit, state, save, directory, workers=4):
    cursor = state.setdefault("parts", {})
    count = collection.count_documents({})
    remaining = [part for part in urls if cursor.get(part, 0) is not None]
    if limit is not None and count >= limit:
        return count

    # Keep a bounded prefetch queue in manifest order. A completed archive can be reused after interruption.
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending_archives = {i: pool.submit(archive, session, part, directory)
                            for i, part in enumerate(remaining[:workers])}
        try:
            return ingest_archives(collection, id_field, remaining, limit, cursor, save, count,
                                   pool, pending_archives, session, directory, workers)
        finally:
            for future in pending_archives.values():
                future.cancel()


def ingest_archives(collection, id_field, urls, limit, cursor, save, count,
                    executor, downloads, session, directory, workers):
    for offset, part in enumerate(urls):
        if limit is not None and count >= limit:
            break
        consumed = cursor.get(part, 0)
        if consumed is None:
            continue
        path = downloads.pop(offset).result()
        next_offset = offset + workers
        if next_offset < len(urls):
            downloads[next_offset] = executor.submit(archive, session, urls[next_offset], directory)
        pending = []
        for index, record in enumerate(documents(path), 1):
            if index <= consumed:
                continue
            pending.append(record)
            if len(pending) == min(BATCH, limit - count if limit is not None else BATCH):
                count += write_batch(collection, pending, id_field)
                pending.clear()
                cursor[part] = index
                save()
                if limit is not None and count >= limit:
                    print(f"{collection.name}: {count:,} documents", flush=True)
                    return count
        if pending:
            count += write_batch(collection, pending, id_field)
        cursor[part] = None
        save()
        print(f"{collection.name}: {count:,} documents", flush=True)
    return count


def safe_cursor(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "api.fda.gov":
        raise ValueError("Unexpected FDA cursor origin")
    query = urlencode([(key, value) for key, value in parse_qsl(parsed.query) if key != "api_key"])
    return urlunsplit(parsed._replace(query=query))


def ingest_api(session, endpoint, collection, id_field, limit, state, save):
    count = collection.count_documents({})
    key = os.environ.get("OPENFDA_API_KEY")
    initial = f"https://api.fda.gov/drug/{endpoint}.json?limit=500"
    if endpoint == "event":
        initial += "&sort=receivedate%3Aasc"
    url = state.get("next", initial)
    while url and (limit is None or count < limit):
        with request(session, url, params={"api_key": key} if key else None) as response:
            if response.status_code == 404:
                state["next"] = None
                save()
                break
            batch = response.json().get("results", [])
            next_link = response.links.get("next", {}).get("url")
        count += write_batch(collection, batch, id_field)
        state["next"] = url = safe_cursor(next_link) if next_link else None
        save()
        print(f"{collection.name}: {count:,} documents", flush=True)
        if not key:
            time.sleep(0.3)
    return count


def indexes(database):
    labels = database.medication_labels
    labels.create_index("openfda.generic_name")
    labels.create_index("openfda.brand_name")
    labels.create_index("openfda.rxcui")
    events = database.adverse_reports
    for key in ("safetyreportid", "receivedate", "patient.drug.medicinalproduct",
                "patient.drug.openfda.rxcui", "patient.reaction.reactionmeddrapt"):
        events.create_index(key)
    events.create_index([("receivedate",1),("_id",1)])


def limit_value(text):
    if text == "all":
        return None
    try:
        value = int(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use a nonnegative number or 'all'.") from error
    if value < 0:
        raise argparse.ArgumentTypeError("Use a nonnegative number or 'all'.")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=limit_value, default=500_000)
    parser.add_argument("--labels", type=limit_value, default=None)
    parser.add_argument("--mode", choices=("bulk", "api"), default="bulk")
    parser.add_argument("--checkpoint", type=Path, default=STATE)
    parser.add_argument("--archives", type=Path, default=STATE.parent / "archives")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--from-quarter")
    parser.add_argument("--through-quarter")
    args = parser.parse_args()
    if not 1 <= args.workers <= 12:
        parser.error("Workers must be between 1 and 12.")
    for value in (args.from_quarter, args.through_quarter):
        if value is not None and not re.fullmatch(r"\d{4}q[1-4]", value):
            parser.error("Quarters must look like 2024q1.")
    if args.mode == "api" and (args.from_quarter or args.through_quarter):
        parser.error("Quarter selection is available in bulk mode.")
    if args.from_quarter and args.through_quarter and args.from_quarter > args.through_quarter:
        parser.error("The starting quarter cannot be later than the ending quarter.")

    identity = [config.MONGO_DB, args.mode, args.from_quarter, args.through_quarter]
    state = json.loads(args.checkpoint.read_text(encoding="utf-8")) if args.checkpoint.exists() else {}
    if state.setdefault("identity", identity) != identity:
        parser.error("Use a separate checkpoint for this database, mode or time window.")
    with requests.Session() as session, MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000) as client:
        database = client[config.MONGO_DB]
        indexes(database)
        manifest = None
        if args.mode == "bulk":
            with request(session, MANIFEST) as response:
                response.raise_for_status()
                manifest = response.json()["results"]["drug"]
        for key, limit in (("event", args.reports), ("label", args.labels)):
            if limit == 0:
                continue
            collection, id_field = SOURCES[key]
            progress = state.setdefault(key, {})
            def save():
                checkpoint(args.checkpoint, state)

            if manifest:
                release = manifest[key].get("meta", {})
                paths = partitions(manifest[key]["partitions"], args.from_quarter, args.through_quarter)
                if progress.setdefault("release", release) != release:
                    parser.error("The FDA snapshot changed. Use a new checkpoint and archive directory.")
                count = ingest_bulk(session, database[collection], id_field, paths, limit, progress, save,
                                    args.archives, args.workers)
            else:
                count = ingest_api(session, key, database[collection], id_field, limit, progress, save)
            if limit is not None and count < limit:
                raise SystemExit(f"{collection}: only {count:,} distinct documents available for the selection.")


if __name__ == "__main__":
    main()
