#!/usr/bin/env python3
"""handoff.py - job-scan's tailor hand-off: read job_key= and link_cmd= from the skill's
arguments, and link the shipped PDF to the job by running job-scan's own link-prep.

job-scan's `tailor` mode hands cv-tailor one line of arguments, exactly

    <URL or ad=<abs file>> [ledger=<abs>] [cvs=<abs>] job_key=<16 hex> link_cmd=<quoted prefix> [NxM]

where the prefix is `python3 "<abs path>/jobscan.py" link-prep --job-key <K> --cv` (with
` --config-dir "<abs>"` and ` --state-dir "<abs>"` before --cv when job-scan was started with
them), shell-quoted as one token by Python's shlex.quote, and the PDF's file name (no folder) is
appended as the LAST argument.

Only that whole shape is a hand-off. job_key= or link_cmd= anywhere else (inside a pasted ad, a
URL with extra words after it, a second line) is ad text: parse answers {"handoff": false} with an
"ignored" note, so an ad can never pick a command to run. The prefix itself must be exactly what
job-scan writes: the interpreter `python3`, an existing absolute .../jobscan.py, each path in
double quotes with none of $ ` \\ " ! or a control character in it, the flags in job-scan's order;
anything else is refused. It is never handed to a shell: link() runs it as an argv list.

The arguments reach this script through a FILE the model writes with the Write tool (--args-file),
never through a heredoc: a line of ad text that equals the heredoc's delimiter would end it and
run every later line as a shell command.

CLI
  handoff.py parse --args-file <abs file> [--out <abs json>]   (or the arguments on stdin)
      {"handoff": false} when neither token is present, or {"handoff": false, "ignored": <why>}
      when they appear outside job-scan's shape; {"handoff": true, "job_key", "link_argv",
      "link_cmd"} when the hand-off is valid; {"handoff": true, "error"} when job-scan's shape is
      there but its link_cmd is missing or refused.
      exit 0 absent, ignored or valid · 1 present but invalid (link nothing; say so in the report)
      · 2 usage (a relative or unreadable --args-file / --out)
  handoff.py link --handoff <abs json> --pdf <abs pdf>
      runs link_argv + [basename(pdf)] and prints `Linked: <K>` (exit 0) or
      `Linked: none (<why>)` (exit 1). Only after a ship that passed: ship.py --handoff-file
      calls this itself after SHIP PASS and never after SHIP FAIL or DEGRADED.

Library
  parse(raw) -> dict as above      tokens(key, prefix) -> the same, from the two values
  link(info, pdf) -> (ok: bool, line: str)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys

JOB_KEY = re.compile(r"^[0-9a-f]{16}$")
_CV_NAME_BAD = re.compile(r"[/\\\x00-\x1f\x7f]")
# job-scan's own rule for a path it puts in link_cmd (jsetup._LINK_PATH_BAD): literal inside
# double quotes in bash and zsh.
_PATH_BAD = re.compile(r'[$`\\"!\x00-\x1f\x7f]')
TIMEOUT = 60
DIR_FLAGS = ("--config-dir", "--state-dir")
# shlex.quote's output for a string holding a space: '...' with each ' written as '"'"'.
_QUOTED = r"'[^'\n]*'(?:\"'\"'[^'\n]*')*"
_COUNT = r"(?:\d+[xX]\d+|(?:drafters|agents|n|validators|v|m)=\d+|[0-9])"
# The whole argument line job-scan's tailor-prep writes, plus the counts its step 4 may append.
SHAPE = re.compile(
    r"(?P<route>https?://\S+|ad=/\S+)"
    r"(?P<opts>(?:[ \t]+(?:ledger|cvs)=/\S+)*)"
    r"[ \t]+job_key=(?P<key>\S+)"
    r"(?:[ \t]+link_cmd=(?P<cmd>[^\n]+?))?"
    r"(?P<counts>(?:[ \t]+" + _COUNT + r")*)[ \t]*")


def _bad(msg: str) -> dict:
    return {"handoff": True, "error": msg}


def expected_prefix(script: str, key: str, dirs: dict) -> str:
    """The prefix job-scan's jsetup.link_cmd writes for these values, character for character."""
    words = ['python3 "%s" link-prep --job-key %s' % (script, key)]
    for flag in DIR_FLAGS:
        if dirs.get(flag):
            words.append('%s "%s"' % (flag, dirs[flag]))
    return " ".join(words) + " --cv"


def _check_argv(argv: list, key: str) -> str | None:
    """None when argv is exactly job-scan's link-prep prefix for key, else why not:
    python3 <abs .../jobscan.py> link-prep --job-key <K> [--config-dir <abs>] [--state-dir <abs>] --cv
    (each flag at most once, in that order; no path with a character job-scan never writes)."""
    argv = list(argv or [])
    if len(argv) < 6 or len(argv) % 2:
        return ("link_cmd must be python3 <abs jobscan.py> link-prep --job-key <K> "
                "[--config-dir <abs>] [--state-dir <abs>] --cv, found %d words" % len(argv))
    py, script, sub, kflag, kval = argv[:5]
    if py != "python3":
        return "link_cmd must start with python3 (found %r)" % py
    if not (os.path.isabs(script) and os.path.basename(script) == "jobscan.py"):
        return "link_cmd's script must be an absolute path to jobscan.py (found %r)" % script
    if sub != "link-prep" or kflag != "--job-key" or argv[-1] != "--cv":
        return "link_cmd must run `link-prep --job-key <K> ... --cv` (found %r)" % " ".join(argv[2:])
    if kval != key:
        return "link_cmd's --job-key %r differs from job_key=%s" % (kval, key)
    mid = argv[5:-1]
    flags = mid[::2]
    if any(f not in DIR_FLAGS for f in flags) or len(set(flags)) != len(flags) \
            or flags != [f for f in DIR_FLAGS if f in flags]:
        return ("link_cmd may carry only --config-dir then --state-dir (once each) before --cv "
                "(found %r)" % " ".join(flags))
    paths = [script] + mid[1::2]
    for flag, val in zip(flags, mid[1::2]):
        if not os.path.isabs(val):
            return "link_cmd's %s must be an absolute path (found %r)" % (flag, val)
    if any(_PATH_BAD.search(p) for p in paths):
        return "link_cmd holds a path with a character job-scan never writes there"
    if not os.path.isfile(script):
        return "link_cmd's script does not exist: %s" % script
    return None


def tokens(key: str, prefix: str) -> dict:
    """Validate job_key and link_cmd's value (unquoted once): exactly job-scan's prefix."""
    if not JOB_KEY.match(key or ""):
        return _bad("job_key=%r is not a 16-hex job key" % key)
    try:
        argv = shlex.split(prefix or "", posix=True)
    except ValueError as e:
        return _bad("link_cmd does not parse as shell words (%s)" % e)
    why = _check_argv(argv, key)
    if why:
        return _bad(why)
    mid = argv[5:-1]
    if prefix != expected_prefix(argv[1], key, dict(zip(mid[::2], mid[1::2]))):
        return _bad("link_cmd is not written the way job-scan writes it: "
                    'python3 "<abs jobscan.py>" link-prep --job-key <K> --cv')
    return {"handoff": True, "job_key": key, "link_argv": argv, "link_cmd": prefix}


def parse(raw: str) -> dict:
    """Read job_key= and link_cmd= from the skill's raw argument line: only when the whole line
    is job-scan's hand-off shape (see the module docstring)."""
    raw = (raw or "").strip()
    if "job_key=" not in raw and "link_cmd=" not in raw:
        return {"handoff": False}
    m = SHAPE.fullmatch(raw)
    if not m:
        return {"handoff": False, "ignored": "job_key= / link_cmd= appear outside job-scan's "
                "one-line hand-off shape, so they are ad text, not a hand-off"}
    opts = re.findall(r"(ledger|cvs)=", m.group("opts"))
    if opts not in ([], ["ledger"], ["cvs"], ["ledger", "cvs"]):
        return {"handoff": False, "ignored": "ledger= / cvs= are not in job-scan's order, so "
                "this line is not job-scan's hand-off"}
    key, cmd = m.group("key"), m.group("cmd")
    if not JOB_KEY.match(key):
        return _bad("job_key=%r is not a 16-hex job key" % key)
    if cmd is None:
        return _bad("job_key= came without link_cmd= (job-scan leaves it out when its path has a "
                    "character a shell would expand): link the CV with /job-scan link")
    if not re.fullmatch(_QUOTED, cmd):
        return _bad("link_cmd= is not one shell-quoted word, the way job-scan passes it")
    prefix = shlex.split(cmd, posix=True)[0]
    if shlex.quote(prefix) != cmd:
        return _bad("link_cmd= is not quoted the way job-scan quotes it")
    return tokens(key, prefix)


def link(info: dict, pdf: str) -> tuple:
    """Run link-prep for the shipped PDF. (True, 'Linked: <K>') or (False, 'Linked: none (...)')."""
    if not info or not info.get("handoff"):
        return False, "Linked: none (no job-scan hand-off in the arguments)"
    if info.get("error"):
        return False, "Linked: none (hand-off refused: %s)" % info["error"]
    key = info.get("job_key", "")
    argv = list(info.get("link_argv") or [])
    why = _check_argv(argv, key) if JOB_KEY.match(key or "") else "bad job_key"
    if why:
        return False, "Linked: none (hand-off refused: %s)" % why
    name = os.path.basename(pdf or "")
    if not (pdf and os.path.isabs(pdf) and os.path.isfile(pdf)):
        return False, "Linked: none (no PDF at %s)" % pdf
    if not name or name.startswith(".") or _CV_NAME_BAD.search(name) or not name.lower().endswith(".pdf"):
        return False, "Linked: none (unusable PDF file name %r)" % name
    try:
        p = subprocess.run(argv + [name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, "Linked: none (link-prep did not run: %s)" % e
    out = (p.stdout or "").strip()
    ok = p.returncode == 0
    if ok:
        try:
            ok = bool(json.loads(out).get("ok"))
        except (ValueError, AttributeError):
            ok = False
    if ok:
        return True, "Linked: %s" % key
    first = next((ln.strip() for ln in out.splitlines() if ln.strip()), "no output")
    return False, "Linked: none (link-prep exit %d: %s)" % (p.returncode, first[:200])


def read_args(path: str) -> str:
    """The skill's arguments from the file the model wrote with the Write tool. ValueError when
    the path is relative or the file cannot be read as UTF-8 text."""
    if not os.path.isabs(path or ""):
        raise ValueError("--args-file must be an absolute path")
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read(1 << 20)
    except (OSError, UnicodeDecodeError) as e:
        raise ValueError("cannot read the arguments file %s: %s" % (path, e))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("parse", help="read the skill's arguments from --args-file (or stdin)")
    p.add_argument("--args-file", dest="args_file",
                   help="absolute path of the file holding the skill's arguments, verbatim")
    p.add_argument("--out", help="also write the JSON to this absolute path")
    k = sub.add_parser("link", help="link the shipped PDF to the job")
    k.add_argument("--handoff", required=True, help="the JSON parse --out wrote")
    k.add_argument("--pdf", required=True, help="absolute path of the shipped PDF")
    a = ap.parse_args(argv)
    if a.cmd == "parse":
        try:
            raw = read_args(a.args_file) if a.args_file else sys.stdin.read()
        except ValueError as e:
            print("handoff.py: %s" % e, file=sys.stderr)
            return 2
        info = parse(raw)
        text = json.dumps(info, indent=1)
        if a.out:
            if not os.path.isabs(a.out):
                print("handoff.py: --out must be an absolute path", file=sys.stderr)
                return 2
            with open(a.out, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        print(text)
        return 1 if info.get("error") else 0
    try:
        with open(a.handoff, encoding="utf-8") as fh:
            info = json.load(fh)
    except (OSError, ValueError) as e:
        print("Linked: none (cannot read %s: %s)" % (a.handoff, e))
        return 1
    ok, line = link(info, a.pdf)
    print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
