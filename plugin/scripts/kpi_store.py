#!/usr/bin/env python3
"""KPI history store (RT-015): one record per project per retro run, kept as append-only JSONL.

  kpi_store.py append --scan FILE --kind daily|now|week   add one record made from a scan file
  kpi_store.py import                                     add the rows of retro-metrics.jsonl once (idempotent)

This is the only code that touches the store, so a later backend (a database, a sheet) replaces this one file.
Record: {schema, at, project_slug, project_key, since, until, window_days, kind, groups: {attention, quality, cost,
speed}, supporting: {key: number or null}, whys}. project_key (12 hex of the realpath's sha256) tells apart projects
whose slugs collide; `retro-check trend` reads only the 7-day week rows. A KPI that was
not measured is null, never 0; `whys` says why. No project paths, only the slug. State: <state>/kpi/history.jsonl.
The daily meeting (RT-017) keeps its commitments and its list of covered scan folders in <state>/kpi/meetings.jsonl,
an append-only stream of {type: commitment | close | discussed} rows written only by the functions below.
Stdlib only, Python 3.9+.
"""

import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import math
import os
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


def project_key(project):
    """Not a path: 12 hex of the sha256 of the project's realpath. Slugs cut at 16 characters can collide, this cannot."""
    return hashlib.sha256(os.path.realpath(project).encode()).hexdigest()[:12]


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def parse_time(text):
    """An aware datetime of an ISO time (naive reads as UTC), or None."""
    try:
        moment = datetime.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)


def window_days(since, until):
    """Whole days from since to until, or None when either is not a time."""
    start, end = parse_time(since), parse_time(until)
    return None if start is None or end is None else (end - start).days


def make_record(scan, kind):
    """The record of a scan (retro-scan output) or of a retro-metrics.jsonl row (since and until at the top)."""
    window = scan.get("window") or scan
    groups, whys = retro_kpi.groups_of(scan)
    card = scan.get("scorecard") or {}
    supporting = {}
    for key in retro_kpi.SUPPORTING:
        value = retro_kpi.scalar(key, card.get(retro_kpi.SUPPORTING_SOURCE.get(key, key)))[0]
        supporting[key] = value if is_number(value) else None
    return {"schema": SCHEMA, "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "project_slug": slug_of(scan["project"]), "project_key": project_key(scan["project"]),
            "since": window.get("since"), "until": window.get("until"),
            "window_days": window_days(window.get("since"), window.get("until")),
            "kind": kind, "groups": groups, "supporting": supporting, "whys": whys}


def sound(record):
    """True for a record the digest can add up: groups is a dict of dicts whose values are None or finite numbers."""
    groups = record.get("groups")
    return isinstance(groups, dict) and all(
        isinstance(group, dict) and all(v is None or is_number(v) for v in group.values()) for group in groups.values())


def read(project=None, since=None):
    """Valid records, oldest first. A corrupt or hostile line (wrong type, NaN) is skipped with a warning; a link in
    place of the file reads as no store. since is an ISO time compared to `until`."""
    try:
        text = overlay.read_text_safe(store_file())
    except OSError:
        return
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        if not isinstance(record, dict) or not sound(record):
            print(f"kpi_store: skipped corrupt line {number}", file=sys.stderr)
            continue
        if (project is None or record.get("project_slug") == project) and (since is None or str(record.get("until")) >= since):
            yield record


def week_rows(key):
    """The project's 7-day week rows, oldest first. window_days must be the int 7: rows from before 0.12.1 have none."""
    rows = [r for r in read() if r.get("kind") == "week" and r.get("project_key") == key
            and type(r.get("window_days")) is int and r["window_days"] == 7]
    earliest = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)  # a row with no readable time sorts first
    return sorted(rows, key=lambda r: parse_time(r.get("until")) or earliest)


def has_recent_week(key, now):
    """True when a week row of the project ended less than 7 days before now (an aware datetime)."""
    for row in week_rows(key):
        ended = parse_time(row.get("until"))
        if ended is not None and now - ended < datetime.timedelta(days=7):
            return True
    return False


def append(record):
    """Add one record. Refused when the store holds a record of a newer schema than this code writes."""
    if any(isinstance(r.get("schema"), int) and r["schema"] > SCHEMA for r in read()):
        raise StoreError(f"the store was written by a newer schema than {SCHEMA}: update the plugin")
    overlay.append_text_safe(store_file(), json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")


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


def meetings_file():
    return overlay.state_dir() / "kpi" / "meetings.jsonl"


def read_meeting_rows():
    """Valid rows of the meeting stream (RT-017), oldest first. A corrupt line is skipped."""
    try:
        text = overlay.read_text_safe(meetings_file())
    except OSError:
        return []
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("type"), str):
            rows.append(row)
    return rows


def append_meeting_row(row):
    """The one writer of meetings.jsonl. Refused when the stream holds a newer schema than this code writes."""
    if any(isinstance(r.get("schema"), int) and r["schema"] > SCHEMA for r in read_meeting_rows()):
        raise StoreError(f"the meeting store was written by a newer schema than {SCHEMA}: update the plugin")
    overlay.append_text_safe(meetings_file(), json.dumps(dict(row, schema=SCHEMA), ensure_ascii=False) + "\n")


@contextlib.contextmanager
def meetings_lock():
    """Hold an exclusive lock on <state>/kpi/meetings.lock around a read-check-append. The OS frees it if the process
    dies, so a crash never blocks the rerun that completes the missing rows."""
    with overlay.open_append_safe(meetings_file().with_suffix(".lock")) as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def append_commitment(day, role, text, kpi, expected, baseline, carrier, overlay_id=None, horizon_days=7):
    """Record one open commitment and return it; the stored row when the same day, role, KPI and text is already there.
    The id is stable: c-<day>-<role>-<n>."""
    with meetings_lock():
        same = [r for r in read_meeting_rows() if r["type"] == "commitment" and r.get("day") == day and r.get("role") == role]
        for row in same:
            if row.get("kpi") == kpi and row.get("text") == text:
                return row
        record = {"type": "commitment", "id": f"c-{day.replace('-', '')}-{role}-{len(same) + 1}", "day": day, "role": role,
                  "text": text, "kpi": kpi, "expected": expected, "baseline": baseline, "horizon_days": horizon_days,
                  "carrier": carrier, "overlay_id": overlay_id}
        append_meeting_row(record)
        return record


def read_commitments(only_open=False):
    """Every commitment with its state: open, or closed with the outcome word of its close row."""
    commitments, closed = {}, {}
    for row in read_meeting_rows():
        if row["type"] == "commitment" and isinstance(row.get("id"), str):
            commitments[row["id"]] = row
        elif row["type"] == "close":
            closed[row.get("id")] = row.get("outcome")
    out = [dict(c, state="closed" if c["id"] in closed else "open", outcome=closed.get(c["id"])) for c in commitments.values()]
    return [c for c in out if c["state"] == "open"] if only_open else out


def close_commitment(commitment_id, outcome):
    """Close one commitment; an id that already has a close row is left alone."""
    with meetings_lock():
        if any(r["type"] == "close" and r.get("id") == commitment_id for r in read_meeting_rows()):
            return
        append_meeting_row({"type": "close", "id": commitment_id, "outcome": outcome})


def mark_discussed(day, slug):
    """Note that one project's scan folder (day and slug) was covered by a meeting; once only."""
    with meetings_lock():
        if (day, slug) in read_discussed():
            return
        append_meeting_row({"type": "discussed", "day": day, "slug": slug})


def read_discussed():
    """{(day, slug)} of the scan folders a meeting already covered."""
    return {(r.get("day"), r.get("slug")) for r in read_meeting_rows() if r["type"] == "discussed"}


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
        scan = json.loads(overlay.read_text_safe(a.scan))
        append(make_record(scan, a.kind))
    except (OSError, ValueError, KeyError, StoreError) as err:
        print(f"kpi_store: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
