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
"""
from __future__ import annotations

import glob
import json
import os
import shutil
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
