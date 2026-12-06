"""Shared worktree safety: a hardened git runner and a removal that keeps uncommitted work.

Used by scripts/scratch-clean and hooks/scratch.py, and later by the cleaner. Stdlib only, Python 3.9+.

A path is kept (never deleted) when any git folder at or below it has uncommitted changes, when git
cannot read its state (a failed call, a timeout, an unreadable config), or when the folder cannot be
scanned completely (too many entries, too slow, an unreadable subfolder). The reason is returned as text.
The session folder sweep and removal delete relative to open descriptors and never follow a link, and keep a
git folder with uncommitted changes (or one they cannot fully check) wherever it sits in the session folder,
the session folder itself included.
"""

from __future__ import annotations

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import time
import unicodedata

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
NOT_A_REPO = "not a git repository"
ESCAPED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs"})
SWEEP_SECONDS = 4  # the SessionStart hook times out at 10 s
END_SECONDS = 8  # the SessionEnd hook times out at 10 s
FAILURES = (OSError, RecursionError)  # a folder is kept, not deleted, when a check or delete raises one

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


def time_left(deadline) -> float:
    """Seconds until a time.monotonic() deadline; unlimited for None."""
    return float("inf") if deadline is None else deadline - time.monotonic()


def describe(error) -> str:
    """A short reason for a failure that keeps a folder."""
    if isinstance(error, RecursionError):
        return "too deep to check"
    return error.strerror or str(error)


def git(args, cwd=None, timeout: float = GIT_TIMEOUT_SECONDS, deadline=None) -> subprocess.CompletedProcess:
    """Run git with the hardened prefix and env. A timeout, or a deadline already passed, is returned as
    TIMEOUT_EXIT; a deadline also caps the timeout."""
    left = time_left(deadline)
    if left <= 0:
        return subprocess.CompletedProcess(list(args), TIMEOUT_EXIT, "", TIMEOUT)
    timeout = min(timeout, left)
    try:
        return subprocess.run(
            [*GIT_PREFIX, *args], cwd=cwd, env=clean_env(), capture_output=True, text=True,
            errors="surrogateescape", timeout=timeout  # a name that is not UTF-8 stays text, printable() escapes it
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(args), TIMEOUT_EXIT, "", TIMEOUT)


def failure_reason(result: subprocess.CompletedProcess, command: str) -> str:
    """The keep reason for a failed git call: the command name and the first line of its stderr."""
    if result.returncode == TIMEOUT_EXIT:
        return TIMEOUT
    lines = result.stderr.strip().splitlines()
    return f"git {command} failed: {lines[0] if lines else 'no message'}"


def filter_overrides(*contexts, deadline=None) -> tuple[list[str], str | None]:
    """`-c` overrides that switch off every filter driver defined in any of the given contexts, or a keep reason.

    A context is (git_args, cwd). A .gitattributes entry in the tree picks a driver by name, so each
    configured driver is blanked. A worktree can define drivers its main repository does not (a per-worktree
    config, an includeIf on its branch), so the caller lists the main repository and the worktree both.
    """
    names: set[str] = set()
    for git_args, cwd in contexts:
        listing = git([*git_args, "config", "--list", "--name-only", "-z"], cwd=cwd, deadline=deadline)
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


def worktree_dirty(path, deadline=None) -> str | None:
    """Why this worktree must be kept (uncommitted, timeout, a failed git call), or None when it is clean.

    Fails closed: a status that cannot be read, or a folder that is not the top of its own work tree,
    counts as a reason to keep. No git call outlasts a time.monotonic() deadline.
    """
    top = git(["rev-parse", "--show-toplevel"], cwd=str(path), deadline=deadline)
    if top.returncode != 0:
        return failure_reason(top, "rev-parse")
    if os.path.realpath(top.stdout.strip()) != os.path.realpath(path):
        return f"{path} is not the top of a git work tree"
    overrides, failure = filter_overrides(([], str(path)), deadline=deadline)
    if failure:
        return failure
    result = git([*overrides, *STATUS_ARGS], cwd=str(path), deadline=deadline)
    if result.returncode != 0:
        return failure_reason(result, "status")
    return UNCOMMITTED if result.stdout else None


def bounded_walk(path, visit, deadline=None) -> str | None:
    """Call visit(top, dirs, files) for every folder at or below path, never following links, within a budget
    (entries, WALK_SECONDS, and a time.monotonic() deadline when given).

    Returns the reason the walk stopped early (WALK_LIMIT, TIMEOUT) or could not read a folder, or was too
    deep to read (SCAN_INCOMPLETE), else None. visit may prune dirs in place.
    """
    unreadable: list[OSError] = []
    limit = time.monotonic() + WALK_SECONDS
    if deadline is not None:
        limit = min(limit, deadline)
    seen = 0
    try:
        for top, dirs, files in os.walk(path, onerror=unreadable.append):
            seen += len(dirs) + len(files)
            if seen > WALK_ENTRY_LIMIT:
                return WALK_LIMIT
            if time.monotonic() > limit:
                return TIMEOUT
            visit(top, dirs, files)
    except RecursionError:
        return SCAN_INCOMPLETE  # os.walk recurses on Python 3.9
    return SCAN_INCOMPLETE if unreadable else None


def git_roots(path, deadline=None) -> tuple[list[Path], str | None]:
    """Every folder at or below path that holds a .git entry, and the reason the scan stopped early, if it did.
    The name is compared in lower case for case-insensitive volumes."""
    roots: list[Path] = []

    def visit(top, dirs, files):
        if any(name.lower() == GIT_DIR_NAME for name in (*dirs, *files)):
            roots.append(Path(top))
        dirs[:] = [name for name in dirs if name.lower() != GIT_DIR_NAME]

    return roots, bounded_walk(path, visit, deadline)


def newest_mtime(folder, deadline=None) -> tuple[float, str | None]:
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

    problem = bounded_walk(folder, visit, deadline)
    return newest, problem


def kept_reason(path, deadline=None) -> str | None:
    """Why deleting path is unsafe: a git folder at or below it that is dirty or unreadable (a broken .git
    pointer included), or a scan that could not finish, also within a time.monotonic() deadline.
    None when it is safe."""
    roots, problem = git_roots(path, deadline)
    if problem:
        return problem
    for root in roots:
        reason = worktree_dirty(root, deadline)
        if reason:
            return reason if root == Path(path) else f"{reason} (nested in {root})"
    return None


def remove_worktree(path, common_dir, discard_changes: bool = False, deadline=None) -> tuple[bool, str]:
    """Remove a registered worktree. Without discard_changes a dirty one, one holding a dirty nested
    worktree, or one that cannot be fully scanned (a clean worktree over the entry limit included) is kept
    and git runs without --force. Git's own config for the worktree is listed too, so no filter driver runs.
    No git call outlasts a time.monotonic() deadline; past it the worktree is kept."""
    if not discard_changes:
        reason = kept_reason(path, deadline)
        if reason:
            return False, reason
    common = str(common_dir)
    git_dir = f"--git-dir={common}"
    overrides, failure = filter_overrides(([git_dir], common), ([], str(path)), deadline=deadline)
    if failure:
        return False, failure
    force = ["--force"] if discard_changes else []
    result = git([*overrides, git_dir, "worktree", "remove", *force, str(path)], cwd=common, deadline=deadline)
    git([git_dir, "worktree", "prune"], cwd=common)
    if result.returncode != 0 and Path(path).exists():
        return False, failure_reason(result, "worktree remove")
    return True, "removed"


def explain(reason: str) -> str:
    """The reason as printed: the first word of an uncommitted keep reads as the full phrase."""
    if reason.startswith(UNCOMMITTED):
        return "uncommitted changes" + reason[len(UNCOMMITTED):]
    return reason


def escape_char(char: str) -> str:
    code = ord(char)
    if code < 0x100:
        return f"\\x{code:02x}"
    return f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"


def printable(text) -> str:
    """The text with control, format, line and paragraph separator characters (Unicode Cc, Cf, Zl, Zp, and
    lone surrogates Cs) written as \\xNN, \\uNNNN or \\UNNNNNNNN, so a crafted name cannot forge or hide a
    printed line."""
    return "".join(escape_char(c) if unicodedata.category(c) in ESCAPED_CATEGORIES else c for c in str(text))


@contextmanager
def folder_fd(name, dir_fd=None, expected=None):
    """Open a folder for descriptor-relative work. A link in the last part of the name is refused
    (O_NOFOLLOW); with expected=(st_dev, st_ino) a different folder than the one planned is refused too."""
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        opened = os.fstat(fd)
        if expected is not None and (opened.st_dev, opened.st_ino) != expected:
            raise OSError(errno.ESTALE, "folder changed")
        yield fd
    finally:
        os.close(fd)


def remove_dir(parent_fd, name, expected=None) -> None:
    """Delete the folder name inside parent_fd: its children relative to its own descriptor, then the folder.
    A link is removed, never followed. shutil.rmtree has no dir_fd on Python 3.9."""
    with folder_fd(name, parent_fd, expected) as fd:
        device = os.fstat(fd).st_dev
        for child in os.listdir(fd):
            remove_at(fd, child, device)
    os.rmdir(name, dir_fd=parent_fd)


def child_stat(parent_fd, name, device) -> os.stat_result:
    """lstat of a child, refusing one on another filesystem than its parent (a mount point is not ours)."""
    info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if info.st_dev != device:
        raise OSError(errno.EXDEV, "other filesystem")
    return info


def remove_at(parent_fd, name, device) -> None:
    if stat.S_ISDIR(child_stat(parent_fd, name, device).st_mode):
        remove_dir(parent_fd, name)
    else:
        os.unlink(name, dir_fd=parent_fd)


def sweep_folder(base_fd, folder: Path, now: float, deadline=None) -> tuple[bool, str | None]:
    """Delete one folder of base when it is stale and holds no uncommitted work. Returns (removed, why it was
    left alone). A live folder is skipped on its own mtime, before any deep walk; every check stops at the
    time.monotonic() deadline and keeps the folder."""
    planned = os.stat(folder.name, dir_fd=base_fd, follow_symlinks=False)
    if not stat.S_ISDIR(planned.st_mode) or now - planned.st_mtime <= STALE_SECONDS:
        return False, None
    newest, reason = newest_mtime(folder, deadline)
    if not reason and now - newest <= STALE_SECONDS:
        return False, None
    reason = reason or kept_reason(folder, deadline)
    if reason:
        return False, reason
    remove_dir(base_fd, folder.name, (planned.st_dev, planned.st_ino))
    return True, None


def sweep_stale(base, project, keep, seconds: float = SWEEP_SECONDS) -> list[tuple[Path, str]]:
    """Delete session folders under base untouched for STALE_SECONDS, except keep. Returns (folder, reason)
    for each stale folder left alone: one holding uncommitted work, one whose age could not be read, one that
    changed while it was checked. Gives up after `seconds`; the rest waits for the next start.

    Age is the newest mtime inside the folder, never following links. Deletes run relative to descriptors
    opened without following links, so a folder swapped for a link mid-run is refused, not followed.
    """
    kept: list[tuple[Path, str]] = []
    removed_any = False
    try:
        with folder_fd(base) as base_fd:
            now = time.time()
            deadline = time.monotonic() + seconds
            for name in os.listdir(base_fd):
                folder = Path(base) / name
                if time.monotonic() > deadline:
                    break  # the rest waits for the next start
                if folder == Path(keep):
                    continue
                try:
                    removed, reason = sweep_folder(base_fd, folder, now, deadline)
                except FileNotFoundError:
                    continue  # it vanished: another session ended
                except FAILURES as error:
                    removed, reason = False, describe(error)
                removed_any = removed_any or removed
                if reason:
                    kept.append((folder, reason))
    except FileNotFoundError:
        return kept
    except FAILURES as error:
        return [(Path(base), describe(error))]
    if removed_any:
        git(["worktree", "prune"], cwd=str(project))
    return kept


def own_reason(folder, deadline=None) -> str | None:
    """Why the git folder at folder itself (it holds a .git entry) must be kept: uncommitted changes, an
    unreadable state, a timeout. None when it holds no .git entry or is clean. Folders below it are not judged."""
    if not any(name.lower() == GIT_DIR_NAME for name in os.listdir(folder)):
        return None
    return worktree_dirty(folder, deadline)


def remove_except(dir_fd, keep, judge, judge_own, here=()) -> list[tuple[tuple, str]]:
    """Delete everything in the folder dir_fd refers to except the keep paths (tuples of names below the
    top folder) and the folders on the way to them. A folder for which judge(path) gives a reason (it and
    everything below it are checked), a folder on the way to a keep path for which judge_own(path) gives a
    reason (it is kept whole, the keep path inside it too), one on another filesystem, and one that cannot be
    deleted (or is too deep) is kept as well. Returns (path, reason) for each of those."""
    held = []
    device = os.fstat(dir_fd).st_dev
    for name in os.listdir(dir_fd):
        path = (*here, name)
        if path in keep:
            continue
        try:
            if any(kept[:len(path)] == path for kept in keep):
                reason = judge_own(path)
                if reason:
                    held.append((path, reason))
                    continue
                with folder_fd(name, dir_fd) as child:
                    held += remove_except(child, keep, judge, judge_own, path)
                continue
            reason = judge(path) if stat.S_ISDIR(child_stat(dir_fd, name, device).st_mode) else None
            if reason:
                held.append((path, reason))
            else:
                remove_at(dir_fd, name, device)
        except FAILURES as error:
            held.append((path, describe(error)))
    return held


def worktrees_inside(project, top: Path, deadline=None):
    """(registered worktrees of the project's repository strictly inside top, deepest first; the repository's
    common git dir; the failure reason). Fails closed: any git failure is a reason, except that a project
    that is not a git repository has none. Forms that need git 2.31 (--path-format) or 2.36 (list -z)
    are avoided or fail closed."""
    common = git(["rev-parse", "--git-common-dir"], cwd=str(project), deadline=deadline)
    if common.returncode != 0:
        return [], None, None if NOT_A_REPO in common.stderr else failure_reason(common, "rev-parse")
    listing = git(["worktree", "list", "--porcelain", "-z"], cwd=str(project), deadline=deadline)
    if listing.returncode != 0:
        return [], None, failure_reason(listing, "worktree list")
    registered = [Path(os.path.realpath(field[len(WORKTREE_FIELD):])) for field in listing.stdout.split("\0")
                  if field.startswith(WORKTREE_FIELD)]
    inside = sorted((w for w in registered if top in w.parents), key=lambda w: len(w.parts), reverse=True)
    return inside, os.path.realpath(os.path.join(project, common.stdout.strip())), None


def remove_session_folder(folder, project, seconds: float = END_SECONDS) -> list[tuple[Path, str]]:
    """Delete a session's scratch folder, except what is not safe to delete. The session folder itself, when
    it is a git folder (a worktree or a repository) with a reason to keep, is kept whole. The project's
    registered worktrees inside it are removed unless they cannot be removed safely (uncommitted changes, an
    unreadable state, too large to scan); every other folder is judged by kept_reason, like start and
    scratch-clean do, so a dirty clone, another repository's worktree and a broken .git pointer are kept,
    and so is a git folder on the way to a kept worktree. Returns (path, reason) for each one kept. When git
    cannot answer, the time (`seconds`, under the SessionEnd hook's 10 s) runs out, or the folder is a link,
    changes under us or is not the folder that was resolved by name, nothing more is deleted and the folder
    is named with the reason. A missing folder is not an error."""
    folder = Path(folder)
    top = Path(os.path.realpath(folder))
    deadline = time.monotonic() + seconds
    try:
        with folder_fd(folder.parent) as base_fd, folder_fd(folder.name, base_fd) as fd:
            opened, resolved = os.fstat(fd), os.stat(top)
            if (opened.st_dev, opened.st_ino) != (resolved.st_dev, resolved.st_ino):
                return [(folder, "folder changed")]  # top, and so the worktrees found inside it, is not this folder
            failure = own_reason(top, deadline)
            if failure:
                return [(folder, failure)]
            worktrees, common, failure = worktrees_inside(project, top, deadline)
            if failure:
                return [(folder, failure)]
            kept = []
            for worktree in worktrees:
                removed, reason = remove_worktree(worktree, common, deadline=deadline)
                if not removed:
                    kept.append((worktree, reason))
            held = remove_except(fd, {path.relative_to(top).parts for path, _ in kept},
                                 lambda path: kept_reason(top.joinpath(*path), deadline),
                                 lambda path: own_reason(top.joinpath(*path), deadline))
            kept += [(top.joinpath(*path), reason) for path, reason in held]
            git(["worktree", "prune"], cwd=str(project))
            if not kept:
                os.rmdir(folder.name, dir_fd=base_fd)
            return kept
    except FileNotFoundError:
        return []
    except FAILURES as error:
        return [(folder, describe(error))]
