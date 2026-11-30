#!/usr/bin/env python3
"""Carry job-scan's state between cloud scheduled runs through a private git data repository.

A cloud scheduled run starts on a fresh VM with a fresh clone of the data repository and no disk
that survives the run. This helper is wired as two hooks in the data repository's
.claude/settings.json (see docs/cloud.md):

    session-start   SessionStart hook. Rebuilds STATE/state.db from the committed text dump
                    STATE/db.sql, points a fixed path (default /tmp/job-scan-data) at the clone and
                    links the XDG default config/state folders to the clone's config/ and state/.
    stop            Stop hook. Dumps STATE/state.db back to STATE/db.sql, checks the dump restores
                    to the same row counts, commits state/ and pushes it to origin's default
                    branch (whatever branch the session is on). Reports "guard: active|absent".

JOBSCAN_STATE_BRANCH (optional, e.g. claude/state) keeps state commits off a protected default
branch: session-start switches the clone to that branch and merges the default branch into it, and
stop pushes there. It may be set in the committed settings' env or as a cloud environment variable.
A push that cannot land on its target goes to a side branch claude/job-scan-state-<UTC>; a commit is
never left only on the VM without trying that.

Both do nothing unless CLAUDE_CODE_REMOTE is "true" (a cloud session) or --force is given, so the
same settings file is harmless when the owner opens the data repository on a laptop.

Why a text dump: state.db is a binary SQLite file of several MB that changes on every run; a sorted
SQL dump lets git store each run as a small delta and lets a person read what a run changed.

Never exits 2: for a Stop hook, exit 2 would keep the session going. 0 = done or nothing to do,
1 = failed (the message is on stderr; the run's digest has already gone out by then).

Python 3.9 standard library only. Tests: tests/cloud/test_state_sync.py.

    python3 state_sync.py session-start [--repo DIR] [--force]
    python3 state_sync.py stop          [--repo DIR] [--force] [--no-push]
    python3 state_sync.py dump    --state DIR      # STATE/state.db -> STATE/db.sql
    python3 state_sync.py restore --state DIR      # STATE/db.sql   -> STATE/state.db
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time

DB_NAME = "state.db"
DUMP_NAME = "db.sql"
DEFAULT_LINK = "/tmp/job-scan-data"
FAIL_MARKER = os.path.join(tempfile.gettempdir(), "job-scan-restore-failed")
HEADER = "-- job-scan state dump"
COUNTS_PREFIX = "-- job-scan counts "
END_MARKER = "-- job-scan end of dump"
SHRINK_RATIO = 0.5          # a dump with under half the committed rows is refused...
SHRINK_MIN_ROWS = 200       # ...once the committed dump holds at least this many rows
FLOOR_TABLES = ("jobs", "postings")   # ...and so is one that halves either of these tables
FLOOR_MIN_ROWS = 50                    # ...once the committed table holds at least this many rows
PUSH_TRIES = 3
FALLBACK_PREFIX = "claude/job-scan-state-"


class SyncError(Exception):
    pass


def log(msg: str) -> None:
    sys.stderr.write("job-scan state-sync: %s\n" % msg)


def is_remote() -> bool:
    return os.environ.get("CLAUDE_CODE_REMOTE", "").strip().lower() == "true"


# --------------------------------------------------------------------------- dump / restore

def _user_version(conn) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def table_counts(conn) -> dict:
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {n: int(conn.execute('SELECT COUNT(*) FROM "%s"' % n.replace('"', '""')).fetchone()[0])
            for n in names}


def _ro(db_path: str):
    conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    # A stray non-UTF-8 byte in a TEXT column must not make the whole dump fail.
    conn.text_factory = lambda b: b.decode("utf-8", "replace")
    return conn


def dump_text(db_path: str) -> str:
    """The database as SQL text. Line 1: header with user_version; line 2: the per-table row
    counts as JSON; then sqlite3's iterdump (tables in name order, rows in rowid order, so two dumps
    of one database are identical); last line: an end marker. restore() checks both, so a truncated
    or emptied db.sql fails instead of loading part of the history."""
    conn = _ro(db_path)
    try:
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise SyncError("%s fails integrity_check: %s" % (db_path, ok))
        lines = ["%s user_version=%d" % (HEADER, _user_version(conn)),
                 COUNTS_PREFIX + json.dumps(table_counts(conn), sort_keys=True, separators=(",", ":"))]
        lines.extend(conn.iterdump())
        lines.append(END_MARKER)
    finally:
        conn.close()
    return "\n".join(lines) + "\n"


def declared_counts(text: str) -> dict:
    """The counts a dump declares in its header. Raises SyncError for a dump without its header or
    end marker: empty, truncated, or not written by this tool."""
    lines = text.split("\n", 2)
    if len(lines) < 2 or not lines[0].startswith(HEADER) or not lines[1].startswith(COUNTS_PREFIX):
        raise SyncError("%s has no job-scan header (empty, damaged or not a job-scan dump)" % DUMP_NAME)
    if text.rstrip("\n").rsplit("\n", 1)[-1] != END_MARKER:
        raise SyncError("%s has no end marker: the file is truncated" % DUMP_NAME)
    try:
        counts = json.loads(lines[1][len(COUNTS_PREFIX):])
    except ValueError:
        raise SyncError("%s has an unreadable counts line" % DUMP_NAME) from None
    if not isinstance(counts, dict):
        raise SyncError("%s has an unreadable counts line" % DUMP_NAME)
    return {str(k): int(v) for k, v in counts.items()}


def _load_text(conn, text: str) -> None:
    want = declared_counts(text)
    m = re.match(r"%s user_version=(\d+)" % re.escape(HEADER), text)
    conn.executescript(text)
    if m:
        conn.execute("PRAGMA user_version=%d" % int(m.group(1)))
    conn.commit()
    got = table_counts(conn)
    if got != want:
        raise SyncError("%s loads %s rows but declares %s" % (DUMP_NAME, got, want))


def counts_of_text(text: str) -> dict:
    conn = sqlite3.connect(":memory:")
    try:
        _load_text(conn, text)
        return table_counts(conn)
    finally:
        conn.close()


def check_shrink(old: dict, new: dict) -> None:
    """Refuse a dump that would throw away most of the committed history: half the rows overall, or
    half the jobs or postings (a run that started on an empty or wrong database)."""
    old_rows, new_rows = sum(old.values()), sum(new.values())
    if old_rows >= SHRINK_MIN_ROWS and new_rows < old_rows * SHRINK_RATIO:
        raise SyncError("refusing to replace %s: %d rows -> %d (set JOBSCAN_ALLOW_SHRINK=1 if that "
                        "is intended)" % (DUMP_NAME, old_rows, new_rows))
    for t in FLOOR_TABLES:
        o, n = old.get(t, 0), new.get(t, 0)
        if o >= FLOOR_MIN_ROWS and n < o * SHRINK_RATIO:
            raise SyncError("refusing to replace %s: table %s %d rows -> %d (set "
                            "JOBSCAN_ALLOW_SHRINK=1 if that is intended)" % (DUMP_NAME, t, o, n))


def _atomic_write(path: str, data: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def dump(state: str, allow_shrink: bool = False) -> dict:
    """STATE/state.db -> STATE/db.sql, only after the new text restores to the database's own row
    counts. Refuses a dump that would drop most of the committed rows (a run that started on an
    empty database must not overwrite the history)."""
    db = os.path.join(state, DB_NAME)
    out = os.path.join(state, DUMP_NAME)
    if not os.path.exists(db):
        return {"dumped": False, "reason": "no %s" % DB_NAME}
    text = dump_text(db)
    conn = _ro(db)
    try:
        want = table_counts(conn)
    finally:
        conn.close()
    got = counts_of_text(text)
    if got != want:
        raise SyncError("the dump does not restore to the same rows (%s != %s)" % (got, want))
    new_rows = sum(want.values())
    if os.path.exists(out):
        with open(out, encoding="utf-8", errors="replace") as fh:
            old_text = fh.read()
        if old_text == text:
            return {"dumped": False, "reason": "unchanged", "rows": new_rows}
        if not allow_shrink:
            try:
                old = declared_counts(old_text)
            except SyncError:
                old = {}   # a damaged committed dump: session-start already refused it, nothing to keep
            check_shrink(old, want)
    _atomic_write(out, text)
    return {"dumped": True, "rows": new_rows, "bytes": len(text.encode("utf-8"))}


def restore(state: str, overwrite: bool = False) -> dict:
    """STATE/db.sql -> STATE/state.db. An existing state.db is kept (a resumed session holds newer
    data than the dump) unless overwrite is set. Builds into a temp file, then renames."""
    src = os.path.join(state, DUMP_NAME)
    db = os.path.join(state, DB_NAME)
    if not os.path.exists(src):
        return {"restored": False, "reason": "no %s (a first run starts an empty state)" % DUMP_NAME}
    if os.path.exists(db) and not overwrite:
        return {"restored": False, "reason": "%s already present" % DB_NAME}
    with open(src, encoding="utf-8") as fh:
        text = fh.read()
    fd, tmp = tempfile.mkstemp(prefix=".restore-", suffix=".db", dir=state)
    os.close(fd)
    try:
        conn = sqlite3.connect(tmp)
        try:
            _load_text(conn, text)
            ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                raise SyncError("restored database fails integrity_check: %s" % ok)
            counts = table_counts(conn)
        finally:
            conn.close()
        os.replace(tmp, db)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return {"restored": True, "rows": sum(counts.values()), "jobs": counts.get("jobs")}


# --------------------------------------------------------------------------- links

def _link(target: str, path: str) -> str:
    """Point `path` at `target`. Replaces only a symlink; a real folder or file there is left alone."""
    if os.path.islink(path):
        if os.path.realpath(path) == os.path.realpath(target):
            return "kept"
        os.unlink(path)
    elif os.path.exists(path):
        return "skipped (exists)"
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    os.symlink(target, path)
    return "linked"


def make_links(repo: str) -> dict:
    home = os.path.expanduser("~")
    cfg_home = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    st_home = os.environ.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    link = os.environ.get("JOBSCAN_DATA_LINK") or DEFAULT_LINK
    main = _link(repo, link)
    if main.startswith("skipped"):
        # JOBSCAN_*_DIR point through this path: a real folder there would take the run's state.
        raise SyncError("%s exists and is not a symlink: remove it" % link)
    return {
        link: main,
        os.path.join(cfg_home, "job-scan"): _link(os.path.join(repo, "config"), os.path.join(cfg_home, "job-scan")),
        os.path.join(st_home, "job-scan"): _link(os.path.join(repo, "state"), os.path.join(st_home, "job-scan")),
    }


# --------------------------------------------------------------------------- git

def git(repo: str, *args, check: bool = True, quiet: bool = False) -> subprocess.CompletedProcess:
    p = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=120)
    if check and p.returncode != 0:
        raise SyncError("git %s failed (%d): %s" % (" ".join(args), p.returncode,
                                                    (p.stderr or p.stdout).strip()[:500]))
    if not quiet and p.returncode != 0:
        log("git %s -> %d: %s" % (" ".join(args), p.returncode, (p.stderr or "").strip()[:300]))
    return p


def _identity(repo: str) -> list:
    email = git(repo, "config", "user.email", check=False, quiet=True).stdout.strip()
    name = git(repo, "config", "user.name", check=False, quiet=True).stdout.strip()
    out = []
    if not name:
        out += ["-c", "user.name=%s" % (os.environ.get("JOBSCAN_GIT_NAME") or "job-scan")]
    if not email:
        out += ["-c", "user.email=%s" % (os.environ.get("JOBSCAN_GIT_EMAIL") or "job-scan@users.noreply.github.com")]
    return out


def default_branch(repo: str) -> str:
    """origin's default branch (the one every scheduled run clones), or "" when it can't be told.
    Never the current branch: a session may sit on a claude/* branch or a detached HEAD."""
    p = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False, quiet=True)
    name = p.stdout.strip()
    if p.returncode == 0 and name.startswith("origin/") and len(name) > len("origin/"):
        return name[len("origin/"):]
    p = git(repo, "ls-remote", "--symref", "origin", "HEAD", check=False, quiet=True)
    for line in p.stdout.splitlines():
        m = re.match(r"ref:\s+refs/heads/(\S+)\s+HEAD$", line.strip())
        if m:
            return m.group(1)
    return ""


def push_target(repo: str) -> str:
    return os.environ.get("JOBSCAN_STATE_BRANCH", "").strip() or default_branch(repo)


def _unshallow(repo: str) -> None:
    if os.path.exists(os.path.join(repo, ".git", "shallow")):
        git(repo, "fetch", "-q", "--unshallow", "origin")


def use_state_branch(repo: str, branch: str) -> str:
    """JOBSCAN_STATE_BRANCH mode, for a data repository whose default branch is protected: the
    clone starts on the default branch, so switch to the state branch and merge the default branch
    into it (config and skill updates), letting the Stop hook push a fast-forward. A merge conflict
    fails the restore rather than guess."""
    base = default_branch(repo)
    if not base:
        raise SyncError("cannot tell origin's default branch to merge into %s" % branch)
    if base == branch:
        raise SyncError("JOBSCAN_STATE_BRANCH is the default branch %s: unset it instead" % branch)
    _unshallow(repo)    # a merge needs the common history
    git(repo, "fetch", "-q", "origin", base)
    base_ref = git(repo, "rev-parse", "FETCH_HEAD").stdout.strip()
    if git(repo, "fetch", "-q", "origin", branch, check=False, quiet=True).returncode != 0:
        git(repo, "checkout", "-q", "-B", branch, base_ref)
        return "created %s from %s" % (branch, base)
    git(repo, "checkout", "-q", "-B", branch, "FETCH_HEAD")
    p = git(repo, *(_identity(repo) + ["merge", "-q", "--no-edit", base_ref]), check=False)
    if p.returncode != 0:
        git(repo, "merge", "--abort", check=False, quiet=True)
        raise SyncError("merging %s into %s failed: %s" % (base, branch, (p.stderr or p.stdout).strip()[:300]))
    return "on %s, merged %s" % (branch, base)


def dump_in_history(repo: str) -> bool:
    """True when some commit ever held state/db.sql: then a missing dump is damage, not a first run."""
    try:
        _unshallow(repo)
    except SyncError as e:
        log("could not unshallow to check history: %s" % e)
    p = git(repo, "log", "-1", "--format=%H", "--all", "--", "state/%s" % DUMP_NAME, check=False, quiet=True)
    return p.returncode == 0 and bool(p.stdout.strip())


def guard_status(state: str) -> str:
    """Whether the skill's run guard ran during this session's run: it writes runs/<id>/guard/,
    which .gitignore keeps out of the repository, so on a fresh clone only this session can make it."""
    rid = _last_run_id(state)
    if not rid:
        return "no run"
    return "active" if os.path.isdir(os.path.join(state, "runs", rid, "guard")) else "absent"


def _last_run_id(state: str) -> str:
    runs = os.path.join(state, "runs")
    try:
        ids = sorted(n for n in os.listdir(runs) if re.fullmatch(r"\d{8}-\d{6}", n))
    except OSError:
        ids = []
    return ids[-1] if ids else ""


def commit_and_push(repo: str, push: bool = True) -> dict:
    state = os.path.join(repo, "state")
    if git(repo, "rev-parse", "--is-inside-work-tree", check=False, quiet=True).returncode != 0:
        raise SyncError("%s is not a git checkout" % repo)
    # runs/<run>/in/ holds the run's JSON payload files (raw extraction input; extract/ keeps the
    # scrubbed copy). Never committed, even when the data repo's .gitignore predates that folder.
    # 1.0.1: nor postrun/, the guard's per-session fence of the session that just ran.
    git(repo, "add", "-A", "--", "state", ":(exclude,glob)state/runs/*/in/**", ":(exclude,glob)state/postrun/**")
    if git(repo, "diff", "--cached", "--quiet", check=False, quiet=True).returncode == 0:
        return {"committed": False, "reason": "no state changes"}
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    rid = _last_run_id(state)
    msg = "state: job-scan %s(%s)" % (("run %s " % rid) if rid else "", stamp)
    git(repo, *(_identity(repo) + ["commit", "-q", "-m", msg]))
    sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    res = {"committed": True, "commit": sha[:12], "message": msg}
    if not push:
        return res
    # From here on a local commit exists: every path ends in a push somewhere or a loud error.
    why = ""
    try:
        branch = push_target(repo)
    except Exception as e:  # noqa: BLE001
        branch, why = "", str(e)
    if not branch:
        why = why or "cannot tell origin's default branch"
    for attempt in range(1, PUSH_TRIES + 1):
        if not branch:
            break
        p = git(repo, "push", "-q", "origin", "HEAD:refs/heads/%s" % branch, check=False)
        if p.returncode == 0:
            res.update(pushed=branch, attempts=attempt)
            return res
        why = (p.stderr or "").strip()[:300]
        if not _replay_on(repo, branch):
            break
        time.sleep(2 * attempt)
    side = FALLBACK_PREFIX + _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    if git(repo, "push", "-q", "origin", "HEAD:refs/heads/%s" % side, check=False).returncode == 0:
        raise SyncError("could not push to %s (%s); the state commit is on branch %s instead: merge it "
                        "before the next run (see docs/cloud.md, recovery)" % (branch or "?", why, side))
    raise SyncError("could not push the state commit %s to %s or to a side branch (%s)"
                    % (sha[:12], branch or "?", why))


def _replay_on(repo: str, branch: str) -> bool:
    """After a rejected push: rebase the state commit onto the remote branch, but only when the
    remote moved outside state/ (the owner editing config). If another run changed state/ in the
    meantime, two histories diverged: return False so the commit goes to a side branch for a person
    to look at. A text merge of two dumps is never attempted."""
    if git(repo, "fetch", "-q", "origin", branch, check=False).returncode != 0:
        return False
    remote = git(repo, "rev-parse", "FETCH_HEAD").stdout.strip()
    base = git(repo, "merge-base", "HEAD", remote, check=False, quiet=True).stdout.strip()
    if not base:
        return False
    if git(repo, "diff", "--quiet", base, remote, "--", "state", check=False, quiet=True).returncode != 0:
        log("%s changed state/ since this run started: not merging two state histories" % branch)
        return False
    if git(repo, *(_identity(repo) + ["rebase", "-q", remote]), check=False).returncode != 0:
        git(repo, "rebase", "--abort", check=False, quiet=True)
        return False
    return True


# --------------------------------------------------------------------------- hook commands

def _repo(arg) -> str:
    return os.path.abspath(arg or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def cmd_session_start(a) -> int:
    if not (a.force or is_remote()):
        return 0
    repo = _repo(a.repo)
    state = os.path.join(repo, "state")
    try:
        if os.path.exists(FAIL_MARKER):
            os.unlink(FAIL_MARKER)
        branch = os.environ.get("JOBSCAN_STATE_BRANCH", "").strip()
        branch_note = use_state_branch(repo, branch) if branch else ""
        os.makedirs(state, exist_ok=True)
        links = make_links(repo)
        if not os.path.exists(os.path.join(state, DUMP_NAME)) and not os.path.exists(
                os.path.join(state, DB_NAME)) and dump_in_history(repo):
            raise SyncError("state/%s is missing but the repository history has one: restore it "
                            "(git checkout <last state commit> -- state/)" % DUMP_NAME)
        res = restore(state)
    except Exception as e:  # noqa: BLE001  any failure must stop the run, not start it on empty state
        try:
            with open(FAIL_MARKER, "w", encoding="utf-8") as fh:
                fh.write("%s\n" % e)
        except OSError:
            pass
        # SessionStart stdout reaches Claude's context: the task prompt says to stop on this line.
        print("JOB-SCAN STATE RESTORE FAILED: %s. Do not run job-scan in this session." % e)
        log("restore failed: %s" % e)
        return 0
    if res.get("restored"):
        print("job-scan data repo ready: state restored from state/%s (%s rows, %s jobs)."
              % (DUMP_NAME, res["rows"], res.get("jobs")))
    else:
        print("job-scan data repo ready: %s." % res.get("reason"))
    if branch_note:
        log("state branch: %s" % branch_note)
    log("links: %s" % json.dumps(links))
    return 0


def cmd_stop(a) -> int:
    if not (a.force or is_remote()):
        return 0
    repo = _repo(a.repo)
    state = os.path.join(repo, "state")
    if os.path.exists(FAIL_MARKER):
        log("state restore failed at session start; not committing anything")
        return 1
    guard = guard_status(state)
    log("guard: %s" % guard)
    try:
        d = dump(state, allow_shrink=os.environ.get("JOBSCAN_ALLOW_SHRINK") == "1")
        c = commit_and_push(repo, push=not a.no_push)
    except Exception as e:  # noqa: BLE001
        log("FAILED: %s" % e)
        return 1
    print("job-scan state-sync: guard: %s %s" % (guard, json.dumps({"dump": d, "git": c})))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    for name in ("session-start", "stop"):
        sp = sub.add_parser(name)
        sp.add_argument("--repo", default=None, help="data repository root (default: $CLAUDE_PROJECT_DIR, else cwd)")
        sp.add_argument("--force", action="store_true", help="run outside a cloud session too")
        if name == "stop":
            sp.add_argument("--no-push", action="store_true", help="commit only")
    for name in ("dump", "restore"):
        sp = sub.add_parser(name)
        sp.add_argument("--state", required=True, help="the state folder")
        if name == "restore":
            sp.add_argument("--overwrite", action="store_true", help="replace an existing state.db")
        else:
            sp.add_argument("--allow-shrink", action="store_true")
    a = ap.parse_args(argv)
    # A hook gets its event as JSON on stdin; nothing here needs it, and leaving it unread is fine.
    try:
        if a.cmd == "session-start":
            return cmd_session_start(a)
        if a.cmd == "stop":
            return cmd_stop(a)
        if a.cmd == "dump":
            print(json.dumps(dump(os.path.abspath(a.state), allow_shrink=a.allow_shrink)))
            return 0
        if a.cmd == "restore":
            print(json.dumps(restore(os.path.abspath(a.state), overwrite=a.overwrite)))
            return 0
    except (SyncError, sqlite3.Error, OSError) as e:
        log("FAILED: %s" % e)
        return 1
    ap.print_help(sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
