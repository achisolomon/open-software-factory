"""Shared worktree safety: a hardened git runner and a removal that keeps uncommitted work.

Used by scripts/scratch-clean and, later, by the session scratch hook and the cleaner. Stdlib only.

A path is kept (never deleted) when any git folder at or below it has uncommitted changes, when git
cannot read its state (a failed call, a timeout, an unreadable config), or when the folder cannot be
scanned completely (too many entries, too slow, an unreadable subfolder). The reason is returned as text.
"""

from __future__ import annotations

import os
from pathlib import Path
import pwd
import re
import subprocess
import time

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
GIT_DIR_NAME = ".git"

UNCOMMITTED = "uncommitted"
TIMEOUT = "timeout"
STATUS_FAILED = "git status failed"
SCAN_INCOMPLETE = "scan incomplete"
WALK_LIMIT = "too many entries to scan"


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


def failure_reason(result: subprocess.CompletedProcess, command: str) -> str:
    """The keep reason for a failed git call: the command name and the first line of its stderr."""
    if result.returncode == TIMEOUT_EXIT:
        return TIMEOUT
    lines = result.stderr.strip().splitlines()
    return f"git {command} failed: {lines[0] if lines else 'no message'}"


def filter_overrides(*contexts) -> tuple[list[str], str | None]:
    """`-c` overrides that switch off every filter driver defined in any of the given contexts, or a keep reason.

    A context is (git_args, cwd). A .gitattributes entry in the tree picks a driver by name, so each
    configured driver is blanked. A worktree can define drivers its main repository does not (a per-worktree
    config, an includeIf on its branch), so the caller lists the main repository and the worktree both.
    """
    names: set[str] = set()
    for git_args, cwd in contexts:
        listing = git([*git_args, "config", "--list", "--name-only", "-z"], cwd=cwd)
        if listing.returncode != 0:
            return [], failure_reason(listing, "config")
        names |= {m.group(1) for key in listing.stdout.split("\0") if (m := FILTER_KEY.fullmatch(key))}
    if any("=" in name or "\n" in name for name in names):
        return [], "unsafe filter name in git config"
    overrides = []
    for name in sorted(names):
        overrides += [arg for setting in FILTER_SETTINGS for arg in ("-c", f"filter.{name}.{setting}=")]
        overrides += ["-c", f"filter.{name}.required=false"]
    return overrides, None


def worktree_dirty(path) -> str | None:
    """Why this worktree must be kept (uncommitted, timeout, a failed git call), or None when it is clean.

    Fails closed: a status that cannot be read, or a folder that is not the top of its own work tree,
    counts as a reason to keep.
    """
    top = git(["rev-parse", "--show-toplevel"], cwd=str(path))
    if top.returncode != 0:
        return failure_reason(top, "rev-parse")
    if os.path.realpath(top.stdout.strip()) != os.path.realpath(path):
        return f"{path} is not the top of a git work tree"
    overrides, failure = filter_overrides(([], str(path)))
    if failure:
        return failure
    result = git([*overrides, *STATUS_ARGS], cwd=str(path))
    if result.returncode != 0:
        return failure_reason(result, "status")
    return UNCOMMITTED if result.stdout else None


def git_roots(path) -> tuple[list[Path], str | None]:
    """Every folder at or below path that holds a .git entry, never following links, within a budget.

    Returns the roots found and, when the scan stopped early (WALK_LIMIT, TIMEOUT) or could not read a
    folder (SCAN_INCOMPLETE), the reason. The name is compared in lower case for case-insensitive volumes.
    """
    roots: list[Path] = []
    unreadable: list[OSError] = []
    deadline = time.monotonic() + WALK_SECONDS
    seen = 0
    for top, dirs, files in os.walk(path, onerror=unreadable.append):
        seen += len(dirs) + len(files)
        if seen > WALK_ENTRY_LIMIT:
            return roots, WALK_LIMIT
        if time.monotonic() > deadline:
            return roots, TIMEOUT
        if any(name.lower() == GIT_DIR_NAME for name in (*dirs, *files)):
            roots.append(Path(top))
        dirs[:] = [name for name in dirs if name.lower() != GIT_DIR_NAME]
    return roots, SCAN_INCOMPLETE if unreadable else None


def kept_reason(path) -> str | None:
    """Why deleting path is unsafe: a git folder at or below it that is dirty or unreadable, or a scan that
    could not finish. None when it is safe."""
    roots, problem = git_roots(path)
    if problem:
        return problem
    for root in roots:
        reason = worktree_dirty(root)
        if reason:
            return reason if root == Path(path) else f"{reason} (nested in {root})"
    return None


def remove_worktree(path, common_dir, discard_changes: bool = False) -> tuple[bool, str]:
    """Remove a registered worktree. Without discard_changes a dirty one, one holding a dirty nested
    worktree, or one that cannot be fully scanned (a clean worktree over the entry limit included) is kept
    and git runs without --force. Git's own config for the worktree is listed too, so no filter driver runs."""
    if not discard_changes:
        reason = kept_reason(path)
        if reason:
            return False, reason
    common = str(common_dir)
    git_dir = f"--git-dir={common}"
    overrides, failure = filter_overrides(([git_dir], common), ([], str(path)))
    if failure:
        return False, failure
    force = ["--force"] if discard_changes else []
    result = git([*overrides, git_dir, "worktree", "remove", *force, str(path)], cwd=common)
    git([git_dir, "worktree", "prune"], cwd=common)
    if result.returncode != 0 and Path(path).exists():
        return False, result.stderr.strip().splitlines()[0] if result.stderr.strip() else "git could not remove it"
    return True, "removed"
