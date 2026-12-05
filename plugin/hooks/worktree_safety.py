"""Shared worktree safety: a hardened git runner and a removal that keeps uncommitted work.

Used by scripts/scratch-clean and, later, by the session scratch hook and the cleaner. Stdlib only.
"""

from __future__ import annotations

import os
from pathlib import Path
import pwd
import re
import subprocess
import time
from typing import List, Optional, Tuple

GIT_TIMEOUT_SECONDS = 30
TIMEOUT_EXIT = 124
WALK_ENTRY_LIMIT = 100_000
WALK_SECONDS = 5
TRUSTED_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"

# Repo-supplied commands (fsmonitor, hooks), cached untracked data and network protocols stay off.
GIT_PREFIX = (
    "git",
    "--no-optional-locks",
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.untrackedCache=false",
    "-c", "protocol.allow=never",
)
STATUS_ARGS = ("status", "--porcelain=v1", "-z", "--untracked-files=normal", "--ignore-submodules=all")
FILTER_KEY = re.compile(r"filter\.(.+)\.(?:clean|smudge|process|required)\Z")
FILTER_SETTINGS = ("clean", "smudge", "process")

UNCOMMITTED = "uncommitted"
TIMEOUT = "timeout"
STATUS_FAILED = "git status failed"
SCAN_INCOMPLETE = "scan incomplete"


def clean_env() -> dict:
    """An environment built from scratch: no inherited GIT_* variables, no inherited PATH."""
    return {
        "PATH": TRUSTED_PATH,
        "HOME": pwd.getpwuid(os.getuid()).pw_dir,
        "LANG": "C",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
    }


def git(args, cwd=None, timeout: int = GIT_TIMEOUT_SECONDS) -> subprocess.CompletedProcess:
    """Run git with the hardened prefix and env. A timeout is returned as TIMEOUT_EXIT."""
    try:
        return subprocess.run(
            [*GIT_PREFIX, *args], cwd=cwd, env=clean_env(), capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(args), TIMEOUT_EXIT, "", TIMEOUT)


def failure_reason(result: subprocess.CompletedProcess) -> str:
    if result.returncode == TIMEOUT_EXIT:
        return TIMEOUT
    return f"{STATUS_FAILED}: {result.stderr.strip()}"


def filter_overrides(git_args, cwd) -> Tuple[List[str], Optional[str]]:
    """`-c` overrides that switch off every filter driver the config defines, or a reason to keep.

    A .gitattributes entry in the tree picks a driver by name, so each configured driver is blanked here.
    """
    listing = git([*git_args, "config", "--list", "--name-only", "-z"], cwd=cwd)
    if listing.returncode != 0:
        return [], failure_reason(listing)
    names = {m.group(1) for key in listing.stdout.split("\0") if (m := FILTER_KEY.fullmatch(key))}
    if any("=" in name or "\n" in name for name in names):
        return [], "unsafe filter name in git config"
    overrides = []
    for name in sorted(names):
        overrides += [arg for setting in FILTER_SETTINGS for arg in ("-c", f"filter.{name}.{setting}=")]
        overrides += ["-c", f"filter.{name}.required=false"]
    return overrides, None


def worktree_dirty(path) -> Optional[str]:
    """Why this worktree must be kept (uncommitted, timeout, a failed git call), or None when it is clean.

    Fails closed: a status that cannot be read, or a folder that is not the top of its own work tree,
    counts as a reason to keep.
    """
    top = git(["rev-parse", "--show-toplevel"], cwd=str(path))
    if top.returncode != 0:
        return failure_reason(top)
    if os.path.realpath(top.stdout.strip()) != os.path.realpath(path):
        return f"{STATUS_FAILED}: {path} is not the top of a git work tree"
    overrides, failure = filter_overrides([], str(path))
    if failure:
        return failure
    result = git([*overrides, *STATUS_ARGS], cwd=str(path))
    if result.returncode != 0:
        return failure_reason(result)
    return UNCOMMITTED if result.stdout else None


def git_roots(path) -> Tuple[List[Path], Optional[str]]:
    """Every folder at or below path that holds a .git entry, never following links, within a budget.

    Returns the roots found and, when the scan stopped early or could not read a folder, the reason.
    """
    roots: List[Path] = []
    unreadable: List[OSError] = []
    deadline = time.monotonic() + WALK_SECONDS
    seen = 0
    for top, dirs, files in os.walk(path, onerror=unreadable.append):
        seen += len(dirs) + len(files)
        if seen > WALK_ENTRY_LIMIT or time.monotonic() > deadline:
            return roots, TIMEOUT
        if ".git" in dirs or ".git" in files:
            roots.append(Path(top))
        if ".git" in dirs:
            dirs.remove(".git")
    return roots, SCAN_INCOMPLETE if unreadable else None


def kept_reason(path) -> Optional[str]:
    """Why deleting path would lose work: a git folder at or below it that is dirty or unreadable."""
    roots, problem = git_roots(path)
    if problem:
        return problem
    for root in roots:
        reason = worktree_dirty(root)
        if reason:
            return reason if root == Path(path) else f"{reason} (nested in {root})"
    return None


def remove_worktree(path, common_dir, discard_changes: bool = False) -> Tuple[bool, str]:
    """Remove a registered worktree. Without discard_changes a dirty one, or one holding a dirty
    nested worktree, is kept and git runs without --force."""
    if not discard_changes:
        reason = kept_reason(path)
        if reason:
            return False, reason
    git_dir = f"--git-dir={common_dir}"
    overrides, failure = filter_overrides([git_dir], str(Path(common_dir)))
    if failure:
        return False, failure
    force = ["--force"] if discard_changes else []
    result = git([*overrides, git_dir, "worktree", "remove", *force, str(path)], cwd=str(Path(common_dir)))
    git([git_dir, "worktree", "prune"], cwd=str(Path(common_dir)))
    if result.returncode != 0 and Path(path).exists():
        return False, result.stderr.strip() or "git could not remove it"
    return True, "removed"
