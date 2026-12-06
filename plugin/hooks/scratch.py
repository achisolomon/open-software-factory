"""SessionStart / SessionEnd hook: give each session one scratch folder inside the project and delete it
when the session ends.

  python3 scratch.py start   SessionStart: export FACTORY_TMP=<project>/.software-factory-tmp/<session_id> to Bash,
                             keep .software-factory-tmp out of git, and delete folders crashed sessions left behind.
                             It creates no folder: a session that never needs scratch leaves the project untouched.
  python3 scratch.py end     SessionEnd: delete this session's folder (and .software-factory-tmp once it is empty),
                             except a git folder with uncommitted changes, or a folder it cannot fully check, which is
                             kept and named in one line.

A linked .software-factory-tmp or session folder is never entered. Folders are judged by the newest mtime inside.

Never blocks the session: any error is swallowed.
"""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

from worktree_safety import explain, folder_fd, printable, remove_session_folder, sweep_stale

IGNORE = ".software-factory-tmp/"


def scratch_paths(payload):
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd())
    base = project / ".software-factory-tmp"
    session = "".join(c for c in str(payload.get("session_id") or "") if c.isalnum() or c in "-_")
    return project, base, (base / session if session else None)


def remove_if_empty(base):
    # .gitignore is what 0.7.3 and 0.7.4 wrote there; nothing else is left once the session folders are gone
    try:
        with folder_fd(base) as fd:
            names = os.listdir(fd)
            if set(names) - {".gitignore"}:
                return
            for name in names:
                os.unlink(name, dir_fd=fd)
        os.rmdir(base)
    except OSError:
        pass  # missing, a link, or filled in meanwhile


def ignore_in_git(project):
    """Keep .software-factory-tmp out of git through .git/info/exclude, which is never shown or committed."""
    found = subprocess.run(["git", "-C", str(project), "rev-parse", "--git-path", "info/exclude"],
                           capture_output=True, text=True, timeout=5)
    if found.returncode:
        return  # not a git repo: nothing to keep out
    exclude = project / found.stdout.strip()  # an absolute path stays absolute
    text = exclude.read_text() if exclude.is_file() else ""
    if IGNORE not in text.splitlines():
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with open(exclude, "a") as f:
            f.write(("" if not text or text.endswith("\n") else "\n") + IGNORE + "\n")


def start(payload):
    project, base, folder = scratch_paths(payload)
    if folder is None:
        return
    ignore_in_git(project)
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    if env_file:
        with open(env_file, "a") as f:
            f.write(f"export FACTORY_TMP={shlex.quote(str(folder))}\n")
    try:  # the export above and the context below must survive a sweep that fails or runs long
        sweep_stale(base, project, folder)
        remove_if_empty(base)
    finally:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": (
            f"Scratch folder for this session: {folder} (also $FACTORY_TMP in Bash). It does not exist until you "
            f"need it: create it then (mkdir -p \"$FACTORY_TMP\"). Put every scratch file, export, fake HOME and "
            f"throwaway worktree there, never outside the project; it is deleted when the session ends, except "
            f"a git folder with uncommitted changes, or a folder it cannot fully check, which is kept and named.")}}))


def end(payload):
    project, base, folder = scratch_paths(payload)
    if folder is not None:
        for path, reason in remove_session_folder(folder, project):
            print(printable(f"scratch: kept {path}, {explain(reason)}"))
    remove_if_empty(base)


def main():
    try:
        payload = json.load(sys.stdin)
        payload = payload if isinstance(payload, dict) else {}
        {"start": start, "end": end}[sys.argv[1]](payload)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
