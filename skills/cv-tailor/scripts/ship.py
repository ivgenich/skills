#!/usr/bin/env python3
"""ship.py - Phase 6 in one call: every ship-time tool in the method's order, with the exact
arguments it prescribes, each tool's output printed verbatim, then a summary table and the
report's Measured: line.

    python3 ship.py <abs final.html> --pdf <abs final.pdf> --jd <abs jd.txt>
                    --master <abs master.html> --ledger <abs ledger> --declared <abs declared.txt>
                    [--map <abs map.md>] [--scratch <abs dir>] [--no-render] [--json]
                    [--report <abs work/report.md>] [--handoff-file <abs args file>]
    python3 ship.py --report-check <abs work/report.md>

WHAT RUNS, in order (every path absolute; the scratch is exported to each tool)
  pagecheck.py <html>                                     no script, event handler, frame, remote or
                                                          file:// URL; runs first, DEGRADED included
  node render.mjs <html> <pdf> --scratch <dir>            pages, chars, splits
  gate.py <html> --master <master> --ledger <ledger>      R1-R10, Q, M1, E1-E9, N1, B1-B4, L1-L8, O1
  ats.py <pdf> --source <html> --jd <jd> --ledger <l> [--map <map>]   A1-A15 on the PDF
  singleton.py <html> <master> --declared <declared>      1 -> 0 losses, declared or exit 1
  coverage.py <html> <jd> [--map <map>]                   requirement coverage against the ad
  scope.py <html> <jd> --ledger <ledger>                  opt-in (ledger §6): no mobile evidence on
                                                          a non-mobile ad; else 'skip (not enabled)'
  --map reaches ats.py and coverage.py only when it is given here. --ledger (alias --playbook)
  defaults to the shared order: $JOBSCAN_LEDGER, profile.json ledger_path in the job-scan config
  dir, <config dir>/ledger.md.

DEGRADED (--no-render): when no PDF renderer is available (render.mjs --check exits 4 or 5), the
  render and ats.py steps do not run and gate.py runs with --no-render. The run can never pass:
  it exits 3 and prints "SHIP DEGRADED", naming the rows nobody measured (A1-A15, E4-E6, E9 and
  L4's page-1 half).

THE REPLY'S FIRST LINE, decided here and never by the caller
  SHIP PASS      Shipped: <abs pdf>
  SHIP FAIL      Degraded: SHIP FAIL at <step> (<its FAIL rows>); PDF not shipped ...; HTML at <html>
                 With --report, the failed PDF is moved out of the CV folder into
                 <dir of report>/old/<name>.ship-fail.pdf, so the CV folder only ever holds PDFs
                 that passed and job-scan never links a failed one.
  DEGRADED       Degraded: no PDF renderer (<what render.mjs --check reports missing>); HTML at <html>
  ship.py prints it as `Reply first line: ...`; the chat reply opens with exactly that line.

REPORT (--report <abs path>, Phase 6's <work>/report.md): every run writes it, as a skeleton in
  the report's order with the first line, the Measured: line, the LinkedIn: line (the role lines'
  titles and dates, read from the HTML) and the Linked: line filled in, and a [[fill: ...]]
  placeholder on every line only the run can write (Top-third:, Carried-as:, Cut:, Absent:, Ask:,
  Interview risks:, Propose:, Prior:). A filled report.md from an earlier run is first moved to
  <dir>/old/report_<time>.md; an unfilled skeleton is overwritten.
  --report-check <abs path> exits 0 only when the file opens with Shipped: or Degraded:, carries
  every marker line, and no [[fill placeholder is left; else exit 1, naming what is missing.

HAND-OFF (--handoff-file <abs>, the file holding the skill's arguments verbatim, written with the
  Write tool and never through a heredoc; handoff.py): when the arguments are job-scan's one-line
  hand-off with job_key= and link_cmd=, ship.py runs that link-prep with the PDF's file name after
  a SHIP PASS only, and prints `Linked: <job_key>`, or `Linked: none (<why>)` after a SHIP FAIL, a
  DEGRADED run, a link-prep error or a hand-off file it cannot read (that never stops the ship). Without the hand-off it prints nothing about linking.
  --handoff-stdin reads the same text from stdin, and --job-key <K> --link-cmd '<prefix>' takes the
  two values as arguments; both are kept for older callers and checked the same way.

Nothing a tool prints is summarised away: its stdout and stderr appear under a one-line banner
exactly as written. The summary table and the Measured: line are read from those same lines,
never re-measured; a value a tool did not print reads "unmeasured".

EXIT CODES
  0 every step exited 0
  3 --no-render and every step that ran exited 0: DEGRADED, never a pass
  otherwise the first failing step's own exit code (gate.py's 3, INCOMPLETE, fails like any
    other); the summary names the step
  2 usage: a relative or missing path, no scratch directory (--scratch or $CV_TAILOR_SCRATCH), a
    scratch that is not a private folder of yours (cvconfig.private_dir: a real folder you own
    that no other account can write), or a PDF file name other than letters, digits, '_' and '-'
    then .pdf
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cvconfig  # noqa: E402
import handoff  # noqa: E402

ROW = re.compile(r"^  (ok  |FAIL|warn|skip|info) (\S+) (.*)$")
# The shipped PDF's name: Phase 0's <First>_<Last>_<Company>_<Role>.pdf, as jobpaths.py builds it.
PDF_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}\.pdf")
NOTE = re.compile(r"^ {12}(\S.*)$")


def die(msg: str) -> None:
    print(f"ship.py: {msg}", file=sys.stderr)
    sys.exit(2)


def build_steps(a) -> list[tuple[str, list[str]]]:
    """The commands, exactly as Phase 6 prescribes them. --map only when the caller gave it."""
    py, s = sys.executable, lambda n: os.path.join(HERE, n)
    mp = ["--map", a.map] if a.map else []
    lg = ["--ledger", a.playbook]
    nr = ["--no-render"] if a.no_render else []
    steps = [
        ("page", [py, s("pagecheck.py"), a.html]),
        ("render", ["node", s("render.mjs"), a.html, a.pdf, "--scratch", a.scratch]),
        ("gate", [py, s("gate.py"), a.html, "--master", a.master, *lg, *nr]),
        ("ats", [py, s("ats.py"), a.pdf, "--source", a.html, "--jd", a.jd, *lg, *mp]),
        ("singleton", [py, s("singleton.py"), a.html, a.master, "--declared", a.declared, *lg, *nr]),
        ("coverage", [py, s("coverage.py"), a.html, a.jd, *mp, *nr]),
        ("scope", [py, s("scope.py"), a.html, a.jd, *lg]),
    ]
    if a.no_render:
        steps = [x for x in steps if x[0] not in ("render", "ats")]
    return steps


def rows(out: str) -> dict[str, dict]:
    """A gate.py or ats.py report, read back from its printed rows (cvlib.Report.render):
    ``  mark id rule<34 value   target  [master x]`` and 12-space-indented note lines."""
    table, last = {}, None
    for ln in out.splitlines():
        m = ROW.match(ln)
        if m:
            mark, rid, rest = m.groups()
            mm = re.search(r"  \[master (.*)\]$", rest)
            rest = rest[:mm.start()] if mm else rest.rstrip()
            parts = re.split(r"\s{3,}", rest.strip())
            if len(parts) >= 3:
                value, target = " ".join(parts[1:-1]), parts[-1]
            elif len(parts) == 2:
                head, target = parts
                value = head[34:].strip() if len(head) > 34 else head.rsplit(" ", 1)[-1]
            else:
                value, target = "", rest.strip()
            last = table[rid] = {"status": mark.strip(), "value": value, "target": target,
                                 "master": mm.group(1) if mm else None, "note": []}
        elif last is not None and NOTE.match(ln):
            last["note"].append(ln.strip())
        else:
            last = None
    return table


def verdict(out: str) -> str:
    """The line after the report's closing rule, e.g. ALL PASS (1 warn, 0 skip)."""
    lines = out.splitlines()
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("----"):
            return next((ln.strip() for ln in lines[i + 1:] if ln.strip()), "")
    return ""


def last_line(out: str) -> str:
    return next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip()), "(no output)")


def measure(name: str, out: str, rc: int) -> tuple[str, str, object]:
    """(summary-table status, Measured: fragment, JSON value) for one step, from its own lines."""
    if name == "page":
        found = [ln.strip()[2:] for ln in out.splitlines() if ln.startswith("  - ")]
        if rc == 0:
            return "ok", "", {"exit": 0}
        return (f"REFUSED ({len(found)} findings)", f"page REFUSED ({'; '.join(found)[:300]})",
                {"exit": rc, "findings": found})
    if name == "render":
        got = {k: re.search(rf"^\s+{k}\s+(\d+)", out, re.M) for k in ("pages", "chars", "hyphen splits")}
        if rc == 0 and all(got.values()):
            v = {k.split()[-1]: int(m.group(1)) for k, m in got.items()}
            s = f"{v['pages']} pages, {v['chars']} chars, {v['splits']} splits"
            return s, "render " + s, v
        return last_line(out), f"render exit {rc} ({last_line(out)})", {"exit": rc}
    if name in ("gate", "ats"):
        t, vd = rows(out), verdict(out) or last_line(out)
        fails = [f"{rid} {r['value']}" for rid, r in t.items() if r["status"] == "FAIL"]
        head = f"{name} {vd}" + (f" [{', '.join(fails)}]" if fails else "")

        def v(rid: str, vs: bool = False, note: bool = False) -> str:
            r = t.get(rid)
            if not r:
                return f"{rid} unmeasured"
            s = f"{rid} {r['value']}"
            if vs and r["master"] is not None:
                s += f" vs master {r['master']}"
            if note and r["note"] and (r["status"] != "ok" or rid in ("E3", "A13")) and r["value"] != "0":
                s += (f" {r['status']}: " if r["status"] != "ok" else " ") + r["note"][0]
            return s
        if name == "gate":
            ls = [x for x in ("L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8") if x in t]
            bad = [f"{x} {t[x]['status'].upper()}" for x in ls if t[x]["status"] != "ok"]
            bits = [v("R2"), v("R4", True), v("R5"), v("R6"), v("R8"), v("E2", True), v("E3", note=True),
                    v("E5"), v("E6"), v("E9"), v("M1", True), v("Q2", note=True), v("B1"), v("N1"),
                    "L1-L8 " + (", ".join(bad) if bad else "ok") if ls else "L1-L8 unmeasured",
                    v("O1", note=True)]
        else:
            a13 = t.get("A13")
            bits = [v("A11"), v("A11b"), f"A13 {a13['value']} {a13['target']}"
                    + (f", {a13['note'][0]}" if a13["note"] else "") if a13 else "A13 unmeasured"]
        return head[len(name) + 1:], f"{head} ({', '.join(bits)})", {"verdict": vd, "rows": t}
    if name == "singleton":
        lb = re.search(r"LOAD-BEARING\s+(\d+)", out)
        dc = re.search(r"(\d+) declared", out)
        if lb:
            n, d = int(lb.group(1)), int(dc.group(1)) if dc else 0
            s = f"exit {rc}, {n} load-bearing lost, {d} declared"
            return f"{last_line(out)}; {s}", "singleton " + s, {"exit": rc, "load_bearing": n, "declared": d}
    if name == "coverage":
        ls = [re.sub(r"\s{2,}", ", ", ln.strip()) for ln in out.splitlines()
              if re.match(r"^\s+(\d+/\d+ MATCHED|required \d+/\d+|confirmed, (not carried|near variant only): \d+)", ln)]
        if ls:
            s = "; ".join(ls).replace(";,", ";")
            return s, "coverage " + s, ls
    if name == "scope":
        m = re.search(r"^  (ok|skip|FAIL)\s+(.*)$", out, re.M)
        if m:
            st, txt = m.groups()
            if st == "ok":
                s = "ok (no mobile)"
            elif st == "skip" and "not enabled" in txt:
                s = "skip (not enabled)"
            elif st == "skip":
                terms = re.search(r"\((.*?)\)", txt)
                s = f"skip (mobile ad: {terms.group(1) if terms else '?'})"
            else:
                hits = [ln.strip() for ln in out.splitlines()[out.splitlines().index(m.group(0)) + 1:]
                        if re.match(r"^ {8}\S.*: ", ln) and not ln.strip().startswith("cut or")]
                s = f"FAIL ({'; '.join(hits)})"
            return s, "scope " + s, s
    return last_line(out), f"{name} exit {rc} ({last_line(out)})", {"exit": rc}


FILL = "[[fill:"
REPORT_MARKERS = ("Measured:", "Top-third:", "Carried-as:", "Cut:", "Absent:", "Ask:",
                  "Interview risks:", "Propose:", "LinkedIn:", "Prior:")
_FILLS = {
    "Top-third:": "one row per Rank 1-3 map row: the ledger noun and where it sits",
    "Carried-as:": "every confirmed row's anchor on the page, or named under Cut:",
    "Cut:": "what was dropped and why, one line each; the lines of declared.txt",
    "Absent:": "the map's absent rows, then one Referral: line per absent must-have",
    "Ask:": "the gap question when the candidate was not in the session, or 'none'",
    "Interview risks:": "claims on the candidate's word alone, then the gap questions",
    "Propose:": "ledger corrections as a diff, never written; or 'none'",
    "Prior:": "the earlier CV to this company, or 'none'",
}


def role_lines(html_path: str) -> list[str]:
    """The role lines' titles and dates, as printed, from the experience sections only: each
    current role's org name with its role line, and each prior role's line."""
    try:
        import cvlib as C
        src = C.nocomment(open(html_path, encoding="utf-8").read())
    except (OSError, ImportError, UnicodeDecodeError):
        return []
    out = []
    for head, _, b, e in C.h2_sections(src):
        if not C.is_experience(head):
            continue
        sec = src[b:e]
        for m in re.finditer(r'<div class="org"[^>]*>(.*?)</div>\s*<div class="role"[^>]*>(.*?)</div>'
                             r'|<div class="prior"[^>]*>(.*?)</div>', sec, re.S):
            if m.group(3) is not None:
                txt = C.fold(C.strip_tags(m.group(3)))
            else:
                nm = re.search(r'<span class="name"[^>]*>(.*?)</span>', m.group(1), re.S)
                org = C.fold(C.strip_tags(nm.group(1) if nm else m.group(1)))
                txt = f"{org} | {C.fold(C.strip_tags(m.group(2)))}"
            txt = re.sub(r"\s*\|\s*", " | ", txt).strip(" |")
            if txt:
                out.append(txt)
    return out


def renderer_note() -> str:
    """What render.mjs --check reports missing, in one line, for the DEGRADED first line."""
    try:
        p = subprocess.run(["node", os.path.join(HERE, "render.mjs"), "--check"], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"render.mjs --check could not run: {e}"
    bits = [re.sub(r"\s+", " ", ln.strip()) for ln in p.stdout.splitlines()
            if "NOT FOUND" in ln or "too old" in ln]
    if not bits:
        return f"render.mjs --check exit {p.returncode}" + ("; --no-render was asked for" if p.returncode == 0 else "")
    note = "; ".join(dict.fromkeys(bits))
    return f"render.mjs --check exit {p.returncode}: " + (note if len(note) <= 240 else note[:237] + "...")


def first_line(code: int, a, steps: list, measured: dict, moved: str | None, note: str = "") -> str:
    """The reply's first line (see THE REPLY'S FIRST LINE above)."""
    if code == 0:
        return f"Shipped: {a.pdf}"
    if a.no_render and not any(s["exit"] != 0 for s in steps):
        return f"Degraded: no PDF renderer ({note or 'render.mjs --check not run'}); HTML at {a.html}"
    bad = next(s for s in steps if s["exit"] != 0)
    rows = (measured.get(bad["step"]) or {}).get("rows") if isinstance(measured.get(bad["step"]), dict) else None
    fails = [rid for rid, r in (rows or {}).items() if r["status"] == "FAIL"]
    what = f"{bad['step']} ({', '.join(fails)})" if fails else f"{bad['step']} (exit {bad['exit']})"
    where = (f"kept at {moved}" if moved else f"at {a.pdf}, not to be sent" if os.path.exists(a.pdf)
             else "none rendered")
    return f"Degraded: SHIP FAIL at {what}; PDF not shipped ({where}); HTML at {a.html}"


def quarantine(pdf: str, report: str) -> str | None:
    """Move a PDF that failed the ship out of the CV folder into <dir of report>/old/."""
    if not os.path.isfile(pdf):
        return None
    old = os.path.join(os.path.dirname(report), "old")
    os.makedirs(old, exist_ok=True)
    dest = os.path.join(old, os.path.splitext(os.path.basename(pdf))[0] + ".ship-fail.pdf")
    os.replace(pdf, dest)
    return dest


def write_report(path: str, head: str, measured_line: str, linkedin: list[str],
                 linked: str | None) -> str | None:
    """Write the report skeleton; returns where an earlier filled report was moved, if any."""
    moved = None
    if os.path.isfile(path):
        try:
            prev = open(path, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            prev = ""
        if FILL not in prev:
            old = os.path.join(os.path.dirname(path), "old")
            os.makedirs(old, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(os.path.getmtime(path)))
            moved = os.path.join(old, f"report_{stamp}.md")
            n = 2
            while os.path.exists(moved):
                moved = os.path.join(old, f"report_{stamp}_{n}.md")
                n += 1
            os.replace(path, moved)
    li = ("LinkedIn: titles and dates on this CV: " + "; ".join(linkedin)
          + ". Compare them with your LinkedIn experience entries." if linkedin else
          f"LinkedIn: {FILL} the CV's role-line titles and dates]]")
    lines = [head, measured_line]
    for m in REPORT_MARKERS[1:]:
        lines.append(li if m == "LinkedIn:" else f"{m} {FILL} {_FILLS[m]}]]")
    if linked:
        lines.append(linked)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return moved


def report_check(path: str) -> int:
    try:
        text = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError) as e:
        print(f"report-check: cannot read {path}: {e}")
        return 1
    lines = text.splitlines()
    probs = []
    if not lines or not lines[0].startswith(("Shipped: ", "Degraded: ")):
        probs.append("the first line is not 'Shipped: <pdf>' or 'Degraded: ...'")
    for m in REPORT_MARKERS:
        if not any(ln.startswith(m) for ln in lines):
            probs.append(f"no {m} line")
    left = [next((m for m in REPORT_MARKERS + ("Shipped:", "Degraded:") if ln.startswith(m)),
                 ln.split(" ", 1)[0]) for ln in lines if FILL in ln]
    if left:
        probs.append("unfilled: " + ", ".join(left))
    if probs:
        print("report-check FAIL: " + "; ".join(probs))
        return 1
    print(f"report-check ok: {len(lines)} lines, every marker present")
    return 0


def main() -> int:
    if sys.argv[1:2] == ["--report-check"]:
        if len(sys.argv) != 3 or not os.path.isabs(sys.argv[2]):
            die("--report-check takes one absolute path")
        return report_check(sys.argv[2])
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog="\n\n".join(__doc__.split("\n\n")[2:]),
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("html", help="absolute path to the final .html")
    for flag, what in (("--pdf", "the PDF to render (its folder must exist)"), ("--jd", "jd.txt"),
                       ("--master", "the master .html"),
                       ("--declared", "declared.txt, the deliberate off-ad cuts")):
        ap.add_argument(flag, required=True, help=f"absolute path to {what}")
    ap.add_argument("--ledger", "--playbook", dest="playbook",
                    help="absolute path to the fact ledger (default: the shared order)")
    ap.add_argument("--map", help="absolute path to map.md; passed to ats.py and coverage.py only when given")
    ap.add_argument("--scratch", default=os.environ.get("CV_TAILOR_SCRATCH"),
                    help="absolute scratch dir for every tool (default $CV_TAILOR_SCRATCH; required)")
    ap.add_argument("--no-render", action="store_true",
                    help="DEGRADED run when no PDF renderer exists: skip render and ats.py, gate "
                         "with --no-render, exit 3 (never a pass)")
    ap.add_argument("--json", action="store_true", help="one JSON object instead of the verbatim outputs and table")
    ap.add_argument("--report", help="absolute path of <work>/report.md: write the report skeleton there")
    ap.add_argument("--handoff-file", dest="handoff_file",
                    help="absolute path of the file holding the skill's arguments verbatim; link the PDF "
                         "to job-scan's job after a SHIP PASS")
    ap.add_argument("--handoff-stdin", dest="handoff_stdin", action="store_true",
                    help="the same, the arguments read from stdin")
    ap.add_argument("--job-key", dest="job_key",
                    help="job-scan's job_key= (with --link-cmd): the hand-off without stdin")
    ap.add_argument("--link-cmd", dest="link_cmd",
                    help="job-scan's link_cmd= prefix as one argument (with --job-key)")
    a = ap.parse_args()
    if (a.job_key is None) != (a.link_cmd is None):
        die("--job-key and --link-cmd go together")
    if (a.job_key is not None) + bool(a.handoff_stdin) + bool(a.handoff_file) > 1:
        die("pass the hand-off once: --handoff-file, --handoff-stdin, or --job-key with --link-cmd")
    if a.job_key is not None:
        info = handoff.tokens(a.job_key, a.link_cmd)
    elif a.handoff_file:
        try:
            info = handoff.parse(handoff.read_args(a.handoff_file))
        except ValueError as e:
            # A missing or unreadable hand-off file never costs the ship: render, gate and the
            # report still run, and the reply says why nothing was linked (Linked: none (...)).
            print("ship.py: --handoff-file: %s; the ship runs, nothing will be linked" % e, file=sys.stderr)
            info = {"handoff": True, "error": str(e)}
    else:
        info = handoff.parse(sys.stdin.read()) if a.handoff_stdin else {"handoff": False}
    if not a.scratch:
        die("no scratch directory: pass --scratch <abs dir> or export CV_TAILOR_SCRATCH")
    if not a.playbook:
        a.playbook = cvconfig.ledger_path()
        if not os.path.isfile(a.playbook):
            die(cvconfig.ledger_missing_message(a.playbook))
    for what, p in (("html", a.html), ("--jd", a.jd), ("--master", a.master), ("--playbook", a.playbook),
                    ("--declared", a.declared), ("--map", a.map), ("--pdf", a.pdf), ("--scratch", a.scratch),
                    ("--report", a.report)):
        if p is None:
            continue
        if not os.path.isabs(p):
            die(f"{what} must be an absolute path (render.mjs refuses a relative one): {p}")
        if what in ("--pdf", "--scratch", "--report"):
            if not os.path.isdir(a.scratch if what == "--scratch" else os.path.dirname(p)):
                die(f"{what}: the directory does not exist: {p}")
        elif not os.path.isfile(p):
            die(f"{what}: no such file: {p}")
    if not PDF_NAME.fullmatch(os.path.basename(a.pdf)):
        die(f"--pdf: the file name must be letters, digits, '_' and '-' then .pdf (Phase 0's name, "
            f"from jobpaths.py): {os.path.basename(a.pdf)!r}")
    try:
        a.scratch = cvconfig.private_dir(a.scratch)
    except (ValueError, OSError) as e:
        die(f"--scratch: {e}. Use a private folder of your own, e.g. the one cvconfig.py --mktemp prints")
    env = {**os.environ, "CV_TAILOR_SCRATCH": a.scratch}
    steps, measured, frags, out_json = [], {}, [], a.json
    for name, cmd in build_steps(a):
        if not out_json:
            print(f"==== {name}  $ {' '.join(shlex.quote(c) for c in cmd)}", flush=True)
        t0 = time.perf_counter()
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
            out, rc = p.stdout, p.returncode
        except OSError as e:
            out, rc = f"{name}: could not run {cmd[0]}: {e}\n", 127
        if not out_json:
            sys.stdout.write(out if out.endswith("\n") or not out else out + "\n")
            print(flush=True)
        status, frag, val = measure(name, out, rc)
        measured[name] = val
        if frag:
            frags.append(frag)
        steps.append({"step": name, "cmd": cmd, "exit": rc, "seconds": round(time.perf_counter() - t0, 1),
                      "status": status, "output": out})
    # the report's order: gate; ats; render; scope; coverage; singleton (; corpus)
    order = {n: i for i, n in enumerate(("page", "gate", "ats", "render", "scope", "coverage", "singleton"))}
    if a.no_render:
        frags += ["render unmeasured (no renderer)", "ats unmeasured (no PDF)"]
    line = "Measured: " + "; ".join(sorted(frags, key=lambda f: order[f.split()[0]])) + "."
    bad = [s for s in steps if s["exit"] != 0]
    code = bad[0]["exit"] if bad else (3 if a.no_render else 0)
    also = ", ".join(f"{s['step']} (exit {s['exit']})" for s in bad[1:])
    tail = (f"SHIP FAIL: first failing step {bad[0]['step']} (exit {bad[0]['exit']})" + (f"; also {also}" if also else "")
            if bad else
            "SHIP DEGRADED: no PDF renderer; A1-A15, E4-E6, E9 and L4's page-1 half not measured "
            "(exit 3, never a pass)" if a.no_render else "SHIP PASS: every step exited 0")
    moved = quarantine(a.pdf, a.report) if (bad and a.report and not a.no_render) else None
    note = renderer_note() if (a.no_render and not bad) else ""
    head = first_line(code, a, steps, measured, moved, note)
    linked = None
    if info.get("handoff"):
        if code == 0:
            linked = handoff.link(info, a.pdf)[1]
        else:
            linked = "Linked: none (the ship did not pass; nothing is linked)"
    prev_report = write_report(a.report, head, line, role_lines(a.html), linked) if a.report else None
    if out_json:
        print(json.dumps({"html": a.html, "pdf": a.pdf, "scratch": a.scratch, "steps": steps, "measured": measured,
                          "measured_line": line, "first_failure": bad[0]["step"] if bad else None,
                          "verdict": tail, "exit": code, "reply_first_line": head, "pdf_moved": moved,
                          "linked": linked, "report": a.report, "report_previous": prev_report}, indent=2))
        return code
    print(f"ship.py  {os.path.basename(a.html)}")
    print("-" * 78)
    print(f"  {'step':<11}{'exit':>4}  {'s':>5}  status")
    for s in steps:
        print(f"  {s['step']:<11}{s['exit']:>4}  {s['seconds']:>5}  {s['status']}")
    print("-" * 78)
    print(f"  {tail}")
    print(line)
    if moved:
        print(f"PDF moved out of the CV folder (not shipped): {moved}")
    if linked:
        print(linked)
    if a.report:
        print(f"Report skeleton: {a.report}" + (f" (the earlier one moved to {prev_report})" if prev_report else "")
              + "; fill every [[fill: ...]] line, then ship.py --report-check")
    print(f"Reply first line: {head}")
    return code


if __name__ == "__main__":
    sys.exit(main())
