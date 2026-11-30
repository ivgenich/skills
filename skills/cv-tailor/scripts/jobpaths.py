#!/usr/bin/env python3
"""jobpaths.py - the run's folder and file names, built in code from the ad's company and role.

The company and role come from the job ad, which is untrusted text. A name like '../../.ssh' or
'-rf' must never reach a path or a command line, so the model never builds these paths itself:
it writes the two strings to a JSON file with the Write tool and this script returns the paths.

    python3 jobpaths.py --names <abs names.json> [--ledger <abs>] [--cvs <abs>]

names.json: {"company": "<as the ad writes it>", "role": "<as the ad writes it>"}

Each name becomes a slug: accents folded to ASCII, every character other than a letter, digit or
'-' turned into '_', runs of '_' joined, no leading or trailing '_', '-' or '.', at most 60
characters (so no path separator, no '..', no leading '-' or '.', ever). The candidate's name is
the ledger's §2 `### Identity` `Name:` line, folded the same way as master.py's file stem.

Prints JSON:
  work   CVS_DIR/jobs/<Company>          created with its old/ folder, a real folder inside
                                         CVS_DIR/jobs (a symlink pointing out of it is refused)
  stem   <First>_<Last>_<Company>_<Role> with _2, _3, ... when that PDF or HTML already exists
  pdf    CVS_DIR/<stem>.pdf
  html   CVS_DIR/source/<stem>.html
  company, role  the two slugs

EXIT CODES
  0 printed · 2 usage: a relative or unreadable names file, a name with no letter or digit, no
  ledger Name: line, or a work folder that resolves outside CVS_DIR/jobs
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cvconfig  # noqa: E402

MAX_SLUG = 60
MAX_NAMES_BYTES = 64 * 1024


class Refused(Exception):
    pass


def slug(text, what: str) -> str:
    """A file-name-safe form of one name: [A-Za-z0-9-] and '_' only, never empty."""
    if not isinstance(text, str):
        raise Refused("%s must be text" % what)
    a = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    a = re.sub(r"[^A-Za-z0-9-]+", "_", a)
    a = a[:MAX_SLUG * 4].strip("_-.")
    a = re.sub(r"_{2,}", "_", a)[:MAX_SLUG].strip("_-.")
    if not re.search(r"[A-Za-z0-9]", a):
        raise Refused("the %s %r has no letter or digit to name a file with" % (what, text[:80]))
    return a


def person(ledger: str) -> str:
    """<First>_<Last> from the ledger's §2 ### Identity Name: line."""
    import master
    try:
        led = master.parse_ledger(ledger)
        stem = master.file_stem(led["identity"].get("name") or "")
    except Exception as e:                          # LedgerError, BuildError, OSError
        raise Refused("no usable §2 ### Identity 'Name:' line in %s (%s)" % (ledger, e))
    return stem[:-len("_Master")]


def paths(company: str, role: str, ledger: str, cvs: str) -> dict:
    c, r = slug(company, "company"), slug(role, "role")
    who = person(ledger)
    root = os.path.realpath(cvs)
    if not os.path.isdir(root):
        raise Refused("the CV folder does not exist: %s" % cvs)
    jobs = os.path.join(root, "jobs")
    os.makedirs(jobs, exist_ok=True)
    work = os.path.join(jobs, c)
    os.makedirs(os.path.join(work, "old"), exist_ok=True)
    real = os.path.realpath(work)
    if real != os.path.join(os.path.realpath(jobs), c) or not os.path.isdir(real):
        raise Refused("the work folder %s resolves outside %s" % (work, jobs))
    base = "%s_%s_%s" % (who, c, r)
    stem, n = base, 1
    while os.path.lexists(os.path.join(root, stem + ".pdf")) or \
            os.path.lexists(os.path.join(root, "source", stem + ".html")):
        n += 1
        stem = "%s_%d" % (base, n)
    return {"work": real, "stem": stem, "pdf": os.path.join(root, stem + ".pdf"),
            "html": os.path.join(root, "source", stem + ".html"), "company": c, "role": r}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--names", required=True, help="absolute path of names.json (company, role)")
    ap.add_argument("--ledger")
    ap.add_argument("--cvs")
    a = ap.parse_args(argv)
    try:
        if not os.path.isabs(a.names) or not os.path.isfile(a.names):
            raise Refused("--names must be the absolute path of an existing file: %s" % a.names)
        with open(a.names, "rb") as fh:
            raw = fh.read(MAX_NAMES_BYTES + 1)
        if len(raw) > MAX_NAMES_BYTES:
            raise Refused("the names file is over 64 KB")
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as e:
            raise Refused("the names file is not JSON (%s)" % e)
        if not isinstance(data, dict):
            raise Refused('the names file must be {"company": ..., "role": ...}')
        ledger = cvconfig.ledger_path(a.ledger)
        cvs = cvconfig.cv_dir(a.cvs)
        out = paths(data.get("company"), data.get("role"), ledger, cvs)
    except (Refused, OSError) as e:
        print("jobpaths.py: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
