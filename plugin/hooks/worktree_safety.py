"""Shared worktree safety: a hardened git runner and a removal that keeps uncommitted work.

Used by scripts/scratch-clean and, later, by the session scratch hook and the cleaner. Stdlib only.
"""

from __future__ import annotations

import os
from pathlib import Path
import pwd
import subprocess
from typing import Optional, Tuple

GIT_TIMEOUT_SECONDS = 30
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

UNCOMMITTED = "uncommitted"
TIMEOUT = "timeout"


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
    """Run git with the hardened prefix and env. A timeout is returned as returncode 124."""
    try:
        return subprocess.run(
            [*GIT_PREFIX, *args], cwd=cwd, env=clean_env(), capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(args), 124, "", TIMEOUT)


def worktree_dirty(path) -> Optional[str]:
    """Why this worktree must be kept (uncommitted, timeout), or None when it is clean.

    Fails closed: a status that cannot be read counts as a reason to keep.
    """
    result = git(STATUS_ARGS, cwd=str(path))
    if result.returncode == 124:
        return TIMEOUT
    if result.returncode != 0 or result.stdout:
        return UNCOMMITTED
    return None


def remove_worktree(path, common_dir, discard_changes: bool = False) -> Tuple[bool, str]:
    """Remove a registered worktree. Without discard_changes a dirty one is kept and git runs without --force."""
    if not discard_changes:
        reason = worktree_dirty(path)
        if reason:
            return False, reason
    force = ["--force"] if discard_changes else []
    git_dir = f"--git-dir={common_dir}"
    result = git([git_dir, "worktree", "remove", *force, str(path)], cwd=str(Path(common_dir)))
    git([git_dir, "worktree", "prune"], cwd=str(Path(common_dir)))
    if result.returncode != 0 and Path(path).exists():
        return False, result.stderr.strip() or "git could not remove it"
    return True, "removed"
