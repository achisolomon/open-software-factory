"""SessionStart hook (matcher startup): nudge when a project's weekly alert review is due.

A factory project opts in with docs/operations/alerts/config.json. The review is due when the newest
weekly/<YYYY-MM-DD>.md is every_days or more days old, missing, or dated in the future.
The output is built only from NUDGE, a parsed date (or "never") and the project path: no file name or
config text is echoed (S-6). The nudge is not a control, so every error prints nothing and exits 0.
"""

from datetime import date
import json
import os
from pathlib import Path
import re
import sys

from factory_scope import factory_roots

NUDGE = "The weekly alert review is due."
DEFAULT_EVERY_DAYS = 7
MAX_EVERY_DAYS = 7
MIN_EVERY_DAYS = 1
MAX_CONFIG_BYTES = 64 * 1024
ALERTS_DIR = Path("docs") / "operations" / "alerts"
WEEKLY_FILE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})\.md")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
NEVER = "never"


def _parse_date(text):
    """A real calendar date from YYYY-MM-DD text, else None."""
    if not ISO_DATE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _read_config(root):
    """The parsed config dict, or None when absent, oversized, unreadable or not a JSON object."""
    path = root / ALERTS_DIR / "config.json"
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_CONFIG_BYTES + 1)
        if len(raw) > MAX_CONFIG_BYTES:
            return None
        config = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    return config if isinstance(config, dict) else None


def _every_days(config):
    value = config.get("every_days")
    if type(value) is not int:  # bool, float, string and null fall back
        return DEFAULT_EVERY_DAYS
    return max(MIN_EVERY_DAYS, min(MAX_EVERY_DAYS, value))


def _newest_report(root):
    """The newest valid weekly report date, or None. Raises OSError when the folder is unreadable."""
    dates = []
    with os.scandir(root / ALERTS_DIR / "weekly") as entries:
        for entry in entries:
            match = WEEKLY_FILE.fullmatch(entry.name)
            parsed = _parse_date(match.group(1)) if match else None
            if parsed:
                dates.append(parsed)
    return max(dates, default=None)


def due(root, today):
    """None when no review is due for root, else the last review date as text (or "never")."""
    root = Path(root)
    config = _read_config(root)
    if config is None:
        return None
    try:
        newest = _newest_report(root)
    except FileNotFoundError:
        newest = None
    except OSError:
        return None
    if newest is None:
        return NEVER
    if newest > today or (today - newest).days >= _every_days(config):
        return newest.isoformat()
    return None


def _today():
    return _parse_date(os.environ.get("SF_TODAY", "")) or date.today()


def _printable(path):
    return "".join(ch if ch.isprintable() else "?" for ch in str(path))


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return 0
        cwd = payload.get("cwd")
        today = _today()
        lines = []
        for root in factory_roots(cwd if isinstance(cwd, str) and cwd else os.getcwd()):
            last = due(root, today)
            if last is not None:
                lines.append(f"{NUDGE} Last review: {last}. Project: {_printable(root)}")
    except Exception:
        return 0
    if lines:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "\n".join(lines)}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
