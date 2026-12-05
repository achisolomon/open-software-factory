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
import shutil
import stat
import subprocess
import time

STALE_SECONDS = 24 * 3600  # a session folder untouched this long belongs to a session that ended without SessionEnd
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
WORKTREE_FIELD = "worktree "  # a field of `git worktree list --porcelain -z`
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

UNCOMMITTED = "uncommitted"
TIMEOUT = "timeout"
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


def bounded_walk(path, visit) -> str | None:
    """Call visit(top, dirs, files) for every folder at or below path, never following links, within a budget.

    Returns the reason the walk stopped early (WALK_LIMIT, TIMEOUT) or could not read a folder
    (SCAN_INCOMPLETE), else None. visit may prune dirs in place.
    """
    unreadable: list[OSError] = []
    deadline = time.monotonic() + WALK_SECONDS
    seen = 0
    for top, dirs, files in os.walk(path, onerror=unreadable.append):
        seen += len(dirs) + len(files)
        if seen > WALK_ENTRY_LIMIT:
            return WALK_LIMIT
        if time.monotonic() > deadline:
            return TIMEOUT
        visit(top, dirs, files)
    return SCAN_INCOMPLETE if unreadable else None


def git_roots(path) -> tuple[list[Path], str | None]:
    """Every folder at or below path that holds a .git entry, and the reason the scan stopped early, if it did.
    The name is compared in lower case for case-insensitive volumes."""
    roots: list[Path] = []

    def visit(top, dirs, files):
        if any(name.lower() == GIT_DIR_NAME for name in (*dirs, *files)):
            roots.append(Path(top))
        dirs[:] = [name for name in dirs if name.lower() != GIT_DIR_NAME]

    return roots, bounded_walk(path, visit)


def newest_mtime(folder) -> tuple[float, str | None]:
    """The newest mtime of the folder and of everything in it (a link counts as itself), and the reason the
    scan stopped early, if it did. An entry that vanishes mid-scan counts as touched now."""
    newest = os.lstat(folder).st_mtime

    def visit(top, dirs, files):
        nonlocal newest
        for name in (*dirs, *files):
            try:
                newest = max(newest, os.lstat(os.path.join(top, name)).st_mtime)
            except OSError:
                newest = time.time()

    problem = bounded_walk(folder, visit)
    return newest, problem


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
        return False, failure_reason(result, "worktree remove")
    return True, "removed"


def explain(reason: str) -> str:
    """The reason as printed: the first word of an uncommitted keep reads as the full phrase."""
    if reason.startswith(UNCOMMITTED):
        return "uncommitted changes" + reason[len(UNCOMMITTED):]
    return reason


def printable(text) -> str:
    """The text with control characters (below 0x20, and 0x7f) written as \\xNN, so a crafted name cannot
    forge or hide a printed line."""
    return CONTROL_CHARS.sub(lambda m: f"\\x{ord(m.group()):02x}", str(text))


def real_folder(path) -> bool:
    """True when path itself is a directory and not a link (a link in a parent is the caller's own path)."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def remove_tree(folder, project) -> None:
    """Delete a folder and prune the worktree registrations it held."""
    shutil.rmtree(folder, ignore_errors=True)
    git(["worktree", "prune"], cwd=str(project))


def sweep_stale(base, project, keep) -> list[tuple[Path, str]]:
    """Delete session folders under base untouched for STALE_SECONDS, except keep. Returns (folder, reason)
    for each stale folder left alone: one holding uncommitted work, or one whose age could not be read.

    Age is the newest mtime inside the folder, never following links. Nothing is touched when base is a
    link; a link child is never entered.
    """
    kept: list[tuple[Path, str]] = []
    if not real_folder(base):
        return kept
    now = time.time()
    with os.scandir(base) as entries:
        folders = [Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)]
    for folder in folders:
        if folder == Path(keep):
            continue
        newest, reason = newest_mtime(folder)
        if not reason and now - newest <= STALE_SECONDS:
            continue
        reason = reason or kept_reason(folder)
        if reason:
            kept.append((folder, reason))
        else:
            remove_tree(folder, project)
    return kept


def remove_except(folder: Path, keep) -> None:
    """Delete everything in folder except the keep paths and the folders on the way to them."""
    with os.scandir(folder) as entries:
        children = list(entries)
    for entry in children:
        path = Path(entry.path)
        if path in keep:
            continue
        if not entry.is_dir(follow_symlinks=False):
            os.unlink(path)
        elif any(path in kept.parents for kept in keep):
            remove_except(path, keep)
        else:
            shutil.rmtree(path, ignore_errors=True)


def remove_session_folder(folder, project) -> list[tuple[Path, str]]:
    """Delete a session's scratch folder, except registered worktrees of the project's repository inside it
    that cannot be removed safely (uncommitted changes, an unreadable state, too large to scan). Returns
    (path, reason) for each one kept. Only worktrees strictly inside this folder are touched. When git
    cannot answer in time nothing is deleted."""
    top = Path(os.path.realpath(folder))
    listing = git(["worktree", "list", "--porcelain", "-z"], cwd=str(project))
    common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=str(project))
    if TIMEOUT_EXIT in (listing.returncode, common.returncode):
        return [(top, TIMEOUT)]
    registered = []
    if listing.returncode == 0 and common.returncode == 0:
        registered = [Path(os.path.realpath(field[len(WORKTREE_FIELD):])) for field in listing.stdout.split("\0")
                      if field.startswith(WORKTREE_FIELD)]
    kept = []
    for worktree in sorted((w for w in registered if top in w.parents), key=lambda w: len(w.parts), reverse=True):
        removed, reason = remove_worktree(worktree, common.stdout.strip())
        if not removed:
            kept.append((worktree, reason))
    remove_except(top, {path for path, _ in kept})
    git(["worktree", "prune"], cwd=str(project))
    try:
        top.rmdir()
    except OSError:
        pass  # something was kept inside
    return kept
