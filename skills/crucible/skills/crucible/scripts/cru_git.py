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


def read_text(repo: str, path: str, source: str = "worktree") -> str | None:
    """Content of `path` from the working tree or from commit `source`."""
    if source == "worktree":
        try:
            with open(os.path.join(repo, path), "rb") as fh:
                return fh.read().decode("utf-8", "surrogateescape")
        except OSError:
            return None
    try:
        return run(repo, "show", f"{source}:{path}")
    except GitError:
        return None


def is_binary(data: bytes) -> bool:
    return b"\0" in data[:8000]
