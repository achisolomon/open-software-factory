"""SessionStart hook (startup): start the day's retro for the folder this session opened, in the background.

Runs only when the user turned the daily retro on (<state>/retro-auto, made by scripts/retro-schedule install), at most
once per 3-hour slot per folder, and never inside a headless retro run. The retro inherits this session's folder access,
so macOS needs no Full Disk Access grant. retro-daily --under checks and runs only the projects this folder covers; a
session in the home folder passes no --under and checks every project. Prints nothing and never blocks the session.
"""

import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

RECHECK_HOURS = 3


def stamp_name(folder, day, slot):
    # keeps the <day>- prefix: the cleanup below keys on it, and the launcher's own claims share this folder
    return f"{day}-s{slot}-{hashlib.sha256(folder.encode()).hexdigest()[:16]}"


def claim_slot(stamps, folder, day, slot):
    """True for the first session in this folder in this slot of the day. Stamps of earlier days are removed."""
    import overlay
    # the state folder is sandbox-writable and this hook is not: never follow a link planted as the stamp folder
    stamps = overlay.make_dir(stamps)
    fd = os.open(stamps, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with os.scandir(fd) as entries:
            old_names = [e.name for e in entries if not e.name.startswith(day)]
        for name in old_names:
            try:
                os.unlink(name, dir_fd=fd)
            except (FileNotFoundError, IsADirectoryError, PermissionError):
                pass  # a folder or a racing delete is not a stamp
        try:
            os.close(os.open(stamp_name(folder, day, slot), os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                             0o600, dir_fd=fd))
        except FileExistsError:
            return False
        return True
    finally:
        os.close(fd)


def launcher_args(folder, home):
    """Launcher arguments for a session in folder: [] for home itself (every project), None to start nothing (a folder
    above home), else --under <folder>."""
    import overlay
    if not overlay.is_home_or_above(folder, home):
        return ["--under", folder]
    return [] if os.path.samestat(os.stat(folder), os.stat(home)) else None


def main(now=None):
    try:
        data = json.loads(sys.stdin.read() or "{}")
        if os.environ.get("RETRO_HEADLESS"):  # the retro's own headless session must not start another retro
            return 0
        import overlay
        state = overlay.state_dir()
        if not (state / overlay.AUTO_FILE).is_file():
            return 0
        folder = os.path.realpath(data.get("cwd") or os.getcwd())
        args = launcher_args(folder, Path.home().resolve())
        now = now or datetime.datetime.now()
        if args is None or not claim_slot(state / "retro-started", folder, now.date().isoformat(), now.hour // RECHECK_HOURS):
            return 0
        subprocess.Popen([sys.executable, str(overlay.PLUGIN_ROOT / "scripts" / "retro-daily"), *args],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=str(state), start_new_session=True)  # retro-daily writes its own log
    except Exception:  # never block the session start over the retro
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
