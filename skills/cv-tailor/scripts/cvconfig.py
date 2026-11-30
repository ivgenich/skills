"""cvconfig - where cv-tailor finds the fact ledger, the CV folder and the master (stdlib only).

cv-tailor shares one namespace with job-scan, so a user who has run either skill's setup has
one ledger that both read. The order is the same in both skills:

  config dir   JOBSCAN_CONFIG_DIR > $XDG_CONFIG_HOME/job-scan > ~/.config/job-scan
  ledger       (1) an explicit path (--ledger / --playbook, or a ledger=<abs> token)
               (2) env JOBSCAN_LEDGER
               (3) profile.json "ledger_path" in the config dir (relative to the config dir)
               (4) <config dir>/ledger.md
  cv_dir       (1) an explicit path (a cvs=<abs> token)
               (2) env JOBSCAN_CVS
               (3) profile.json "cv_dir" (relative to the config dir)
               (4) <config dir>/cvs
  master       explicit > env CV_TAILOR_MASTER > a *Master*.html beside the page being gated
               > <cv_dir>/source/*_Master.html > <cv_dir>/source/*Master*.html > None

There is no other fallback. When no ledger exists the caller stops and says so: the skill never
invents facts to fill a missing ledger.

  python3 cvconfig.py                    prints the resolution (config dir, ledger, cv_dir, master)
  python3 cvconfig.py --set-cv-dir ABS   records ABS as "cv_dir" in <config dir>/profile.json and
                                         changes nothing else in that file (job-scan owns it): the
                                         other keys are kept as they are, the old file is kept as
                                         profile.json.bak, and the write is atomic (temp + rename).
                                         Refuses a relative path and an unreadable profile.json.
  python3 cvconfig.py --mktemp           makes a private (0700) folder $TMPDIR/cv-tailor.XXXXXX
                                         (the system temp dir when TMPDIR is unset) and prints
                                         its absolute path: the run's folder for the CV text, the
                                         drafts and the fetched ad. It is what
                                         mktemp -d "${TMPDIR:-/tmp}/cv-tailor.XXXXXX" makes, as one
                                         python3 call a permission rule can allow (a shell
                                         variable in braces is refused under dontAsk and -p).

Private folders (private_dir, scratch_dir): a folder that holds CV text is created 0700. One that
already exists is used only when it is a real folder (not a symlink) that you own and no other
account can write; one that others can merely read is tightened to 0700. Anything else is
refused, never trusted: on a shared host another account can create a predictable /tmp name
first. The render scratch defaults to $CV_TAILOR_SCRATCH, else $TMPDIR/cv-tailor-<uid>; when
that default is unusable a fresh mkdtemp folder replaces it.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import stat
import sys
import tempfile

SETUP_HINT = "Run /job-scan setup or /cv-tailor setup"


def config_dir() -> str:
    """JOBSCAN_CONFIG_DIR, else $XDG_CONFIG_HOME/job-scan, else ~/.config/job-scan."""
    d = os.environ.get("JOBSCAN_CONFIG_DIR")
    if d:
        return os.path.abspath(os.path.expanduser(d))
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "job-scan")


def profile() -> dict:
    """profile.json from the config dir, or {} when it is missing or unreadable. job-scan owns
    this file; cv-tailor only reads ledger_path and cv_dir from it."""
    try:
        with open(os.path.join(config_dir(), "profile.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _config_path(value, default: str) -> str:
    p = os.path.expanduser(str(value or default))
    return p if os.path.isabs(p) else os.path.join(config_dir(), p)


def ledger_candidates(explicit: str | None = None) -> list[tuple[str, str]]:
    """[(where, path)] in resolution order, for error messages: the first one is the answer."""
    out: list[tuple[str, str]] = []
    if explicit:
        out.append(("explicit", os.path.expanduser(explicit)))
    env = os.environ.get("JOBSCAN_LEDGER")
    if env:
        out.append(("JOBSCAN_LEDGER", os.path.expanduser(env)))
    lp = profile().get("ledger_path")
    if lp:
        out.append(("profile.json ledger_path", _config_path(lp, "ledger.md")))
    out.append(("config dir", os.path.join(config_dir(), "ledger.md")))
    return out


def ledger_path(explicit: str | None = None) -> str:
    """The fact ledger's path by the shared order. It may not exist; callers check and stop."""
    return ledger_candidates(explicit)[0][1]


_SOURCE_LABEL = {"explicit": "the explicit ledger= / --ledger path",
                 "JOBSCAN_LEDGER": "env JOBSCAN_LEDGER",
                 "profile.json ledger_path": "profile.json ledger_path",
                 "config dir": "the default <config dir>/ledger.md"}


def ledger_missing_message(path: str, explicit: str | None = None) -> str:
    """Name the path and the ONE source that supplied it. The order has no fallback, so listing
    every candidate would send the user to a key (profile.json ledger_path) or a file that was
    never consulted."""
    where = next((w for w, p in ledger_candidates(explicit)
                  if os.path.abspath(os.path.expanduser(p)) == os.path.abspath(os.path.expanduser(path))),
                 None)
    label = _SOURCE_LABEL.get(where, where) if where else "the path given"
    return "no ledger at %s (tried: %s, from %s). %s" % (path, path, label, SETUP_HINT)


def set_cv_dir(path: str) -> dict:
    """Record ``path`` as profile.json "cv_dir" and change nothing else. Returns {"profile",
    "cv_dir", "backup"}. Raises ValueError for a relative path or an unreadable profile.json
    (rewriting a file it cannot parse would drop the keys job-scan keeps there)."""
    p = os.path.expanduser(str(path or "").strip())
    if not p or not os.path.isabs(p):
        raise ValueError("cv_dir must be an absolute path, got %r" % path)
    p = os.path.normpath(p)
    cfg = config_dir()
    prof = os.path.join(cfg, "profile.json")
    data: dict = {}
    backup = None
    if os.path.exists(prof):
        try:
            with open(prof, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            raise ValueError("cannot read %s (%s); fix it or run /job-scan setup, nothing was "
                             "written" % (prof, e))
        if not isinstance(data, dict):
            raise ValueError("%s does not hold a JSON object; nothing was written" % prof)
        backup = prof + ".bak"
        shutil.copy2(prof, backup)
    data["cv_dir"] = p
    os.makedirs(cfg, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".profile.", suffix=".tmp", dir=cfg)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, prof)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return {"profile": prof, "cv_dir": p, "backup": backup}


def cv_dir(explicit: str | None = None) -> str:
    """Where the CVs live: explicit > JOBSCAN_CVS > profile.json cv_dir > <config dir>/cvs."""
    if explicit:
        return os.path.expanduser(explicit)
    env = os.environ.get("JOBSCAN_CVS")
    if env:
        return os.path.expanduser(env)
    return _config_path(profile().get("cv_dir"), "cvs")


def master_path(explicit: str | None = None, near: str | None = None) -> str | None:
    """The untailored master CV source. None when none exists; callers say so."""
    if explicit:
        return explicit
    env = os.environ.get("CV_TAILOR_MASTER")
    if env and os.path.exists(env):
        return env
    dirs = [os.path.dirname(os.path.abspath(near))] if near else []
    dirs.append(os.path.join(cv_dir(), "source"))
    for d in dirs:
        hits = (sorted(glob.glob(os.path.join(d, "*_Master.html")))
                or sorted(glob.glob(os.path.join(d, "*Master*.html"))))
        if hits:
            return hits[0]
    return None


def private_tmp() -> str:
    """A new 0700 folder cv-tailor.XXXXXX under $TMPDIR (tempfile honours it), never a fixed
    /tmp path; returns its absolute path."""
    d = os.path.realpath(tempfile.mkdtemp(prefix="cv-tailor."))
    os.chmod(d, 0o700)
    return d


def foreign_writable(st) -> bool:
    """Writable by another account: world-writable, or group-writable by a group other than the
    owner's private group (gid == uid, the Debian/Ubuntu user-private-group convention)."""
    return bool(st.st_mode & 0o002) or (bool(st.st_mode & 0o020) and st.st_gid != st.st_uid)


def private_dir(path: str) -> str:
    """``path`` as a private folder: created 0700 when missing; an existing one must be a real
    folder (not a symlink) owned by you that no other account can write, and is tightened to 0700.
    Returns the normalised absolute path; raises ValueError naming what is wrong."""
    if not path or not os.path.isabs(path):
        raise ValueError("must be an absolute path (got %r)" % path)
    path = os.path.normpath(path)
    if not os.path.lexists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass                                  # someone made it meanwhile: checked below
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)                 # O_NOFOLLOW: a symlink at the name is refused
    except OSError as e:
        raise ValueError("%s is a symlink or not a folder (%s)" % (path, e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError("%s is not a folder" % path)
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise ValueError("%s belongs to another account (uid %d)" % (path, st.st_uid))
        if foreign_writable(st):
            raise ValueError("%s can be written by other accounts (mode %o)" % (path, st.st_mode & 0o777))
        if st.st_mode & 0o077:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    return path


_SCRATCH: list = []


def scratch_dir() -> str:
    """The render scratch: $CV_TAILOR_SCRATCH (must pass private_dir, else ValueError), else
    $TMPDIR/cv-tailor-<uid>, else (that default exists but is unusable) a fresh mkdtemp folder.
    The default is decided once per process."""
    explicit = os.environ.get("CV_TAILOR_SCRATCH")
    if explicit:
        try:
            return private_dir(os.path.abspath(os.path.expanduser(explicit)))
        except (ValueError, OSError) as e:
            raise ValueError("CV_TAILOR_SCRATCH: %s. Use a private folder of your own, e.g. the one "
                             "cvconfig.py --mktemp prints" % e)
    if _SCRATCH:
        return _SCRATCH[0]
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    d = os.path.join(base, "cv-tailor-%d" % os.getuid() if hasattr(os, "getuid") else "cv-tailor")
    try:
        d = private_dir(d)
    except (ValueError, OSError) as e:
        fresh = os.path.realpath(tempfile.mkdtemp(prefix="cv-tailor-", dir=base))
        print("cv-tailor: %s; using the new private folder %s" % (e, fresh), file=sys.stderr)
        d = fresh
    _SCRATCH.append(d)
    return d


USAGE = "usage: cvconfig.py [--set-cv-dir <absolute folder> | --mktemp]"

if __name__ == "__main__":
    if sys.argv[1:] == ["--mktemp"]:
        print(private_tmp())
        sys.exit(0)
    if len(sys.argv) > 1:
        if sys.argv[1] != "--set-cv-dir" or len(sys.argv) != 3:
            sys.exit(USAGE)
        try:
            print(json.dumps(set_cv_dir(sys.argv[2])))
        except (ValueError, OSError) as e:
            sys.exit("cvconfig.py: %s" % e)
        sys.exit(0)
    lp = ledger_path()
    print("config dir  %s" % config_dir())
    print("ledger      %s%s" % (lp, "" if os.path.exists(lp) else "  (missing: %s)" % SETUP_HINT))
    print("cv_dir      %s" % cv_dir())
    print("master      %s" % (master_path() or "none found"))
