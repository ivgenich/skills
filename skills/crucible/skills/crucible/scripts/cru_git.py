"""Read-only git helpers shared by the crucible scripts.

Every call runs with GIT_OPTIONAL_LOCKS=0 so that porcelain commands such as
`git diff` never refresh and rewrite the index while authors keep working, and
with --no-ext-diff / --no-textconv where a diff is produced so that no
repository-configured program can run. Timeouts come from subprocess, not from
a `timeout` binary (stock macOS has none).
"""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

_ENV = dict(os.environ)
_ENV.update({
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_PAGER": "cat",
    "LC_ALL": "C",
})


class GitError(RuntimeError):
    pass


def run(repo: str, *args: str, check: bool = True, timeout: int = 60,
        binary: bool = False):
    """Run `git <args>` in `repo`; return stdout (str, or bytes if binary)."""
    cmd = ["git", "-c", "core.quotepath=off", *args]
    try:
        proc = subprocess.run(cmd, cwd=repo, capture_output=True,
                              timeout=timeout, env=_ENV)
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"timed out after {timeout}s: git {' '.join(args)}") from exc
    if check and proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)}: {msg}")
    if binary:
        return proc.stdout
    return proc.stdout.decode("utf-8", "surrogateescape")


def ok(repo: str, *args: str, timeout: int = 60) -> str | None:
    """Like run() but returns None on failure and strips the output."""
    try:
        return run(repo, *args, timeout=timeout).strip()
    except (GitError, OSError):
        return None


def blob_sha(data: bytes) -> str:
    """Content hash identical to `git hash-object --no-filters`."""
    h = hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


def file_sha(path: str) -> str | None:
    try:
        with open(path, "rb") as fh:
            return blob_sha(fh.read())
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def _parts(path: str) -> list:
    return path.replace("\\", "/").split("/") if os.name == "nt" else path.split("/")


def relative_ok(path: str) -> bool:
    """True for a plain repo-relative path: not absolute, no drive letter, no `..`."""
    if not path or "\0" in path or path.startswith("/"):
        return False
    if os.name == "nt" and (path.startswith("\\") or (len(path) > 1 and path[1] == ":")):
        return False
    return ".." not in _parts(path) and ".." not in path.split("\\")


def safe_worktree_path(repo: str, path: str) -> str | None:
    """Absolute working-tree path of repo-relative `path`, or None when reading it could
    leave the repository.

    A reviewed branch can commit a symlink (`settings.ini -> ../../.aws/credentials`) or a
    symlinked directory (`cfg -> ../..`), and a candidate path can carry `../`. Following
    either would put a file from outside the repository into a finding, the SARIF and a
    posted PR comment. So: no absolute path, no `..` component, no symlink at any component
    (git never lists a path beyond a symlink, so real diffs lose nothing), and the result's
    realpath must stay under the repository's realpath.
    """
    if not relative_ok(path):
        return None
    root = os.path.realpath(repo)
    cur = root
    for part in _parts(path):
        if part in ("", "."):
            continue
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            return None
    if cur == root:
        return None
    real = os.path.realpath(cur)
    if not real.startswith(root + os.sep):
        return None
    return cur


def _read_worktree(repo: str, path: str) -> bytes | None:
    """Bytes of a regular file inside the working tree; None for anything else."""
    full = safe_worktree_path(repo, path)
    if full is None:
        return None
    try:
        fd = os.open(full, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            return fh.read()
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def worktree_sha(repo: str, path: str) -> str | None:
    """`file_sha` for a repo-relative path, refusing symlinks and out-of-repo paths."""
    data = _read_worktree(repo, path)
    return None if data is None else blob_sha(data)


def worktree_bytes(repo: str, path: str) -> bytes | None:
    return _read_worktree(repo, path)


def is_unsafe_entry(repo: str, path: str) -> bool:
    """True when `path` exists in the working tree (possibly as a dangling link) but cannot
    be read safely: a symlink, or reached through one."""
    return os.path.lexists(os.path.join(repo, path)) and safe_worktree_path(repo, path) is None


def read_text(repo: str, path: str, source: str = "worktree") -> str | None:
    """Content of `path` from the working tree or from commit `source`.

    Working-tree reads never follow a symlink and never leave the repository
    (`safe_worktree_path`); commit reads take repo-relative paths only.
    """
    if not relative_ok(path):
        return None
    if source == "worktree":
        data = _read_worktree(repo, path)
        return None if data is None else data.decode("utf-8", "surrogateescape")
    try:
        return run(repo, "show", f"{source}:{path}")
    except GitError:
        return None


def is_binary(data: bytes) -> bool:
    return b"\0" in data[:8000]
