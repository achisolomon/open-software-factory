#!/usr/bin/env python3
"""KPI history store (RT-015): one record per project per retro run, kept as append-only JSONL.

  kpi_store.py append --scan FILE --kind daily|now|week   add one record made from a scan file
  kpi_store.py import                                     add the rows of retro-metrics.jsonl once (idempotent)

This is the only code that touches the store, so a later backend (a database, a sheet) replaces this one file.
Record: {schema, at, project_slug, since, until, kind, groups: {attention, quality, cost, speed}, whys}. A KPI that was
not measured is null, never 0; `whys` says why. No project paths, only the slug. State: <state>/kpi/history.jsonl.
Stdlib only, Python 3.9+.
"""

import argparse
import datetime
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import overlay  # noqa: E402
import retro_kpi  # noqa: E402

SCHEMA = 1
KINDS = ("daily", "now", "week")


class StoreError(Exception):
    pass


def store_file():
    return overlay.state_dir() / "kpi" / "history.jsonl"


def slug_of(project):
    return re.sub(r"[^a-z0-9]", "-", Path(project).name.lower())[:16]


def make_record(scan, kind):
    """The record of a scan (retro-scan output) or of a retro-metrics.jsonl row (since and until at the top)."""
    window = scan.get("window") or scan
    groups, whys = retro_kpi.groups_of(scan)
    return {"schema": SCHEMA, "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "project_slug": slug_of(scan["project"]), "since": window.get("since"), "until": window.get("until"),
            "kind": kind, "groups": groups, "whys": whys}


def read(project=None, since=None):
    """Valid records, oldest first. A corrupt line is skipped with a warning. since is an ISO time compared to `until`."""
    path = store_file()
    if not path.is_file():
        return
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        if not isinstance(record, dict) or not isinstance(record.get("groups"), dict):
            print(f"kpi_store: skipped corrupt line {number}", file=sys.stderr)
            continue
        if (project is None or record.get("project_slug") == project) and (since is None or str(record.get("until")) >= since):
            yield record


def append(record):
    """Add one record. Refused when the store holds a record of a newer schema than this code writes."""
    if any(isinstance(r.get("schema"), int) and r["schema"] > SCHEMA for r in read()):
        raise StoreError(f"the store was written by a newer schema than {SCHEMA}: update the plugin")
    path = store_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as out:
        out.write(json.dumps(record, ensure_ascii=False) + "\n")


def import_history():
    """Add the rows of retro-metrics.jsonl not yet in the store (key: project_slug + until). Returns how many."""
    known = {(r.get("project_slug"), r.get("until")) for r in read()}
    added = 0
    for row in overlay.read_jsonl(overlay.history_file()):
        if not isinstance(row, dict) or not isinstance(row.get("project"), str) or not isinstance(row.get("scorecard"), dict):
            continue
        record = make_record(row, row.get("kind") if row.get("kind") in KINDS else "daily")
        key = (record["project_slug"], record["until"])
        if key not in known:
            append(record)
            known.add(key)
            added += 1
    return added


def main(argv=None):
    ap = argparse.ArgumentParser(description="KPI history store.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("append")
    p.add_argument("--scan", required=True)
    p.add_argument("--kind", choices=KINDS, required=True)
    sub.add_parser("import")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "import":
            print(json.dumps({"added": import_history()}))
            return 0
        scan = json.loads(Path(a.scan).read_text(encoding="utf-8"))
        append(make_record(scan, a.kind))
    except (OSError, ValueError, KeyError, StoreError) as err:
        print(f"kpi_store: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
