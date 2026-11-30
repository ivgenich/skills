#!/usr/bin/env python3
"""crucible — deterministic stages of the /crucible review, as one CLI.

    crucible.py args     [--effort E] [--cwd DIR] --text '<raw arguments>'
    crucible.py scope    --state FILE
    crucible.py plan     --state FILE
    crucible.py collect  --state FILE [--sweep] --json '<finder outputs>'
    crucible.py tally    --state FILE --json '<validator outputs>'
    crucible.py tools    --state FILE              (only with --with-tools)
    crucible.py finalize --state FILE [--keep] [--json '<extras>']
    crucible.py sarif    [REPORT.json]             JSON report -> SARIF 2.1.0 on stdout
    crucible.py gate     [OUTPUT]                  exit 0 pass / 1 S0 survived / 2 error

Data goes in as ONE single-quoted argument, not a heredoc: Claude Code's permission
matcher does not match multi-line heredoc commands against a `Bash(python3 ...)` grant,
and its safety check rejects brace-and-quote text in heredoc bodies. Write apostrophes
inside the data as the typographic ’; the scripts treat it as ' when matching code.
Stdin is still accepted when the argument is omitted.

`args` creates the state file and prints its path; every later stage reads and
updates it, so the orchestrator never has to re-type file lists or hashes. State files
live in a per-user 0700 directory (`<temp dir>/crucible-<uid>`), and `--state` accepts
only a file `args` created there: the state carries the --with-tools opt-in, and the
later stages rewrite or delete the file they are given.
Python 3.9+ standard library only. Never writes inside the repository.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cru_args      # noqa: E402
import cru_findings  # noqa: E402
import cru_plan      # noqa: E402
import cru_report    # noqa: E402
import cru_resume    # noqa: E402
import cru_scope     # noqa: E402
import cru_tools     # noqa: E402

VERSION = "1.0.1"

REFS = os.path.join(os.path.dirname(HERE), "references")


STATE_NAME = re.compile(r"^crucible-[a-z0-9_]{8}\.json$")   # what mkstemp makes in `args`


class StateError(Exception):
    pass


def _check_state(path: str) -> str:
    """The --state path, if it is a state file `args` created; else StateError.

    It must sit directly in the per-user directory, be named like mkstemp's output, be a
    regular file (not a symlink), and be owned by this user with mode 0600. A state file
    committed to the reviewed repository, or any other JSON with a `parsed` key, would
    otherwise switch on --with-tools by itself, and `finalize` would delete it.
    """
    try:
        home = os.path.realpath(cru_resume.private_dir())
    except OSError as exc:
        raise StateError(str(exc)) from exc
    if os.path.realpath(os.path.dirname(os.path.abspath(path))) != home or \
            not STATE_NAME.match(os.path.basename(path)):
        raise StateError(f"{path} is not a crucible state file (expected {home}/crucible-"
                         f"<8 characters>.json, as printed by `crucible.py args`)")
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise StateError(f"cannot read {path}: {exc.strerror}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise StateError(f"{path} is not a regular file")
    if hasattr(os, "getuid") and (st.st_uid != os.getuid() or st.st_mode & 0o077):
        raise StateError(f"{path} is not a private file of this user")
    return path


def _load(path: str) -> dict:
    text = cru_resume.read_private(_check_state(path))
    if text is None:
        raise StateError(f"cannot read {path}")
    state = json.loads(text)
    if not isinstance(state, dict) or not isinstance(state.get("parsed"), dict):
        raise StateError(f"{path} is not a crucible state file (no parsed arguments)")
    return state


def _save(path: str, state: dict) -> None:
    cru_resume.write_private(path, state)        # atomic, mode 0600


def _stdin_json(default, arg=None):
    if arg is not None:
        data = arg
    else:
        data = sys.stdin.read() if not sys.stdin.isatty() else ""
    data = data.strip()
    if not data:
        return default
    return json.loads(data)


def _print(obj) -> None:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")


def cmd_args(ns) -> int:
    if ns.text is not None:
        text = ns.text
    else:
        text = sys.stdin.read() if not sys.stdin.isatty() else ""
    text = text.replace("\u2019", "'")
    effort = ns.effort if ns.effort and not ns.effort.startswith("$") else None
    ns.cwd = os.path.abspath(ns.cwd or os.getcwd())
    parsed = cru_args.parse(text, effort, ns.cwd)
    try:
        home = cru_resume.private_dir()
    except OSError as exc:
        print(f"crucible.py args: {exc}", file=sys.stderr)
        return 2
    fd, path = tempfile.mkstemp(prefix="crucible-", suffix=".json", dir=home)
    os.close(fd)
    _save(path, {"version": 1, "parsed": parsed, "cwd": ns.cwd or os.getcwd()})
    _print({"state": path, **parsed})
    return 0


def cmd_scope(ns) -> int:
    st = _load(ns.state)
    built = cru_scope.build(st.get("cwd") or os.getcwd(), st["parsed"])
    built["cwd"] = st.get("cwd")
    since = st["parsed"].get("since")
    if since and not built.get("stop"):
        resume = cru_resume.load(since)
        if resume is None or resume.get("repo") != built["repo"]:
            built["lines"].append(f"Note: resume token {since} not found for this repository "
                                  f"(expired temp file, other machine, or other repo); "
                                  f"reviewed everything.")
        else:
            built["lines"] += cru_resume.apply_since(built, resume)
    _save(ns.state, built)
    out = cru_scope.summary(built)
    if built.get("since"):
        out["since_ranges"] = built["since"]["ranges"]
    _print(out)
    return 0


def _reviewed_paths(st: dict) -> list:
    return [f["path"] for f in st.get("files", []) if f["class"] in ("REVIEW", "SCAN")
            and not f.get("binary")]


def cmd_tools(ns) -> int:
    st = _load(ns.state)
    if not st["parsed"].get("with_tools"):
        _print({"ran": [], "lines": ["--with-tools was not given; nothing ran."]})
        return 0
    if st.get("stop") or st.get("empty"):
        _print({"ran": [], "lines": []})
        return 0
    paths = _reviewed_paths(st)
    if st.get("content_source") != "worktree":
        line = ("Tools: not run — the reviewed content is not the checked-out tree, so "
                "checker output would describe different code.")
        st["tool_lines"], st["tool_evidence"] = [line], {}
    else:
        found = cru_tools.detect(st["repo"], paths)
        results = cru_tools.run(st["repo"], found, paths)
        st["tool_evidence"] = cru_tools.by_path(results, paths)
        if results:
            desc = ", ".join(f"{r['name']} (refused: {r['refused']})" if r.get("refused") else
                             f"{r['name']} ("
                             + ("timed out" if r["timed_out"] else f"exit {r['exit']}")
                             + f", {len(r['lines'])} lines on reviewed files)" for r in results)
            st["tool_lines"] = [f"Tools: {desc}"]
        else:
            st["tool_lines"] = ["Tools: none configured here and installed outside the "
                                "repository for the reviewed files (looked for tsc, go vet, "
                                "ruff on PATH; eslint is never run)."]
    _save(ns.state, st)
    _print({"lines": st["tool_lines"], "evidence": st["tool_evidence"]})
    return 0


def cmd_plan(ns) -> int:
    st = _load(ns.state)
    if st.get("stop") or st.get("empty"):
        _print({"n_eff": 0, "lines": [], "budget_line": "Budget: 0 agents"})
        return 0
    p = cru_plan.plan(st, REFS)
    st["plan"] = p
    _save(ns.state, st)
    _print(p)
    return 0


def _flatten(payload) -> tuple[list, list, list]:
    """Accept one finder output, a list of them, or a bare candidate list."""
    if isinstance(payload, dict):
        payload = [payload]
    cands, clean, unchecked = [], [], []
    for item in payload or []:
        if isinstance(item, dict) and "candidates" in item:
            for c in item.get("candidates") or []:
                cands.append({**c, "lens": item.get("lens", c.get("lens", "?"))})
            clean += item.get("checked_and_clean") or []
            unchecked += item.get("not_checked") or []
        elif isinstance(item, dict):
            cands.append(item)
    return cands, clean, unchecked


def cmd_collect(ns) -> int:
    st = _load(ns.state)
    cands, clean, unchecked = _flatten(_stdin_json([], ns.json))
    kept, dropped = cru_findings.anchor(st, cands)
    plan = st.get("plan", {})
    m = plan.get("m", st["parsed"]["m"])
    lines = []
    if ns.sweep:
        existing = st.get("findings", [])
        fresh = []
        for c in kept:
            dup = any(cru_findings.dedup([dict(e, id="x"), dict(c, id="y")]).__len__() == 1
                      for e in existing if e["path"] == c["path"])
            if not dup:
                fresh.append({**c, "lens": "sweep"})
        merged = cru_findings.dedup(fresh)
        start = len(existing)
        for k, f in enumerate(merged):
            f["id"] = f"F{start + k + 1}"
        limit = cru_plan.SWEEP_GROUPS if m else 10 ** 6
        groups, over = cru_findings.group(merged, limit)
        gstart = len(st.get("groups", []))
        for k, g in enumerate(groups + over):
            g["id"] = f"G{gstart + k + 1}"
        st["findings"] = existing + merged
        st["groups"] = st.get("groups", []) + groups
        st["dropped_groups"] = st.get("dropped_groups", []) + over
    else:
        merged = cru_findings.dedup(kept)
        limit = plan.get("max_groups", 10 ** 6) if m else 10 ** 6
        groups, over = cru_findings.group(merged, limit)
        st["findings"], st["groups"], st["dropped_groups"] = merged, groups, over
    st["checked_and_clean"] = st.get("checked_and_clean", []) + clean
    st["not_checked"] = st.get("not_checked", []) + unchecked
    st["anchor_dropped"] = st.get("anchor_dropped", []) + dropped
    if st["dropped_groups"] and m:
        locs = ", ".join(f"{cru_report.safe(g['path'])}:{g['line']}" for g in st["dropped_groups"])
        lines.append(f"Dropped: {len(st['dropped_groups'])} unvalidated candidate locations — "
                     f"{locs}")
    st["collect_lines"] = lines
    _save(ns.state, st)
    by_id = {f["id"]: f for f in st["findings"]}
    _print({
        "findings": len(st["findings"]),
        "anchor_dropped": [{"path": d.get("path"), "evidence": d.get("evidence"),
                            "why": d["drop"]} for d in dropped],
        "groups_to_validate": [
            {"group": g["id"], "path": g["path"], "line": g["line"], "evidence": g["evidence"],
             "tool_evidence": st.get("tool_evidence", {}).get(g["path"], [])[:20],
             "claims": [{"index": k, "finding": fid, "mechanism": by_id[fid].get("mechanism"),
                         "failure_scenario": by_id[fid].get("failure_scenario"),
                         "also_claimed": by_id[fid].get("also_claimed") or []}
                        for k, fid in enumerate(g["finding_ids"])]}
            for g in (groups if not ns.sweep else groups)],
        "lines": lines,
    })
    return 0


def cmd_tally(ns) -> int:
    st = _load(ns.state)
    payload = _stdin_json({}, ns.json)
    groups = {g["id"]: g for g in st.get("groups", [])}
    votes: dict[str, list] = {}
    for gid, outputs in payload.items():
        g = groups.get(gid)
        if not g:
            continue
        for fid in g["finding_ids"]:
            votes.setdefault(fid, [])
        for out in outputs or []:
            for v in (out or {}).get("verdicts", []):
                idx = v.get("index")
                if isinstance(idx, int) and 0 <= idx < len(g["finding_ids"]):
                    votes[g["finding_ids"][idx]].append(v)
    m = st.get("plan", {}).get("m", st["parsed"]["m"])
    validated = {fid for g in groups.values() for fid in g["finding_ids"]}
    pending = [f for f in st["findings"] if f["id"] in validated or m == 0]
    rest = [f for f in st["findings"] if f not in pending]
    added = {t for rows in st.get("added_lines", {}).values() for _, t in rows if t}
    tallied = cru_findings.tally(pending, votes, m, st["repo"],
                                 st.get("content_source", "worktree"), added)
    st["findings"] = tallied + [{**f, "status": "dropped-unvalidated"} for f in rest]
    st["tallied"] = True
    missing = [g for g in groups.values() if g["id"] not in payload]
    failed = [g for g in groups.values() if g["id"] in payload
              and not any(votes.get(fid) for fid in g["finding_ids"])]
    st["tally_lines"] = []
    if m and missing:
        st["tally_lines"].append(
            f"Dropped: {len(missing)} location(s) never validated (no validator output) — "
            + ", ".join(f"{cru_report.safe(g['path'])}:{g['line']}" for g in missing))
    if m and failed:
        st["tally_lines"].append(
            f"Degraded: every validator failed at {len(failed)} location(s) — "
            + ", ".join(f"{cru_report.safe(g['path'])}:{g['line']}" for g in failed))
    _save(ns.state, st)
    _print({"findings": [{k: f.get(k) for k in ("id", "path", "line", "severity", "status",
                                                 "verdict", "tally", "vote_notes")}
                         for f in st["findings"]]})
    return 0


def cmd_finalize(ns) -> int:
    st = _load(ns.state)
    extra = _stdin_json({}, ns.json)
    parsed = st["parsed"]
    plan = st.get("plan", {})
    m = plan.get("m", parsed["m"])
    drop = set(extra.get("drop") or [])
    if m == 0:                  # M=0 has no tally step: every candidate ships unvalidated
        for f in st.get("findings", []):
            if f.get("status") is None:
                f["status"], f["verdict"] = "unvalidated", None
    findings = [f for f in st.get("findings", [])
                if f.get("status") in ("report", "unvalidated", "needs-human")
                and f.get("id") not in drop]
    ver = cru_findings.verify(st, findings) if st.get("content_source") else \
        {"findings": findings, "lines": [], "absence_review": []}
    ranked = cru_findings.rank(ver["findings"], m)

    counts = st.get("counts", {})
    files = st.get("files", [])
    skipped = [f for f in files if f["class"] == "SKIP"]
    reasons = sorted({f["reason"].split(" from ")[0] for f in skipped})
    sha = (st.get("subject_sha") or st.get("head_sha") or "")[:7]
    reviewed = counts.get("review", 0) + counts.get("scan", 0)
    n_eff = plan.get("n_eff", 0)
    header = [parsed["scope_line"]]
    header += [ln for ln in st.get("lines", []) if not ln.startswith(
        ("Partial review:", "Secret material"))]
    header += [ln for ln in plan.get("lines", []) if ln.startswith("Clamped:")]
    if st.get("stop"):
        header.append(st["stop"])
    elif st.get("empty"):
        header.append(st["empty"])
    else:
        header.append(f"Reviewed {reviewed}/{counts.get('changed', 0)} files at {sha}"
                      + (" + uncommitted changes" if st.get("uncommitted") or
                         st["target"]["kind"] in ("worktree", "unstaged", "staged") else "")
                      + f" | {n_eff} reviewers × {m} validators"
                      + (f" | skipped: {len(skipped)} ({', '.join(reasons)})" if skipped
                         else ""))
    header += [ln for ln in st.get("lines", []) if ln.startswith("Secret material")]
    header += [ln for ln in st.get("lines", []) if ln.startswith("Partial review:")]
    if extra.get("intent_mismatch"):
        header.append(f"Intent mismatch: {extra['intent_mismatch']}")
    header += [ln for ln in ver["lines"] if ln.startswith("Stale:")]
    header += [ln for ln in ver["lines"] if ln.startswith("NOT REVIEWED:")]
    header += [ln for ln in ver["lines"] if ln.startswith("Note: HEAD moved")]
    if extra.get("degraded"):
        header.append(f"Degraded: {extra['degraded']}")
    if m == 0 and not st.get("empty") and not st.get("stop"):
        header.append("UNVALIDATED — no verifier ran (validators=0). Findings are unrefuted "
                      "reviewer claims.")
    header += st.get("collect_lines", [])
    header += st.get("tally_lines", [])
    header += st.get("tool_lines", [])
    # judged-or-not accounting: candidates that never reached a verdict
    error = None
    live = not st.get("stop") and not st.get("empty")
    if live and reviewed and n_eff == 0:
        header.append(f"NOT REVIEWED: {reviewed} reviewable file(s), but no reviewer ran "
                      f"(the plan step did not run or launched 0 agents).")
        error = "no reviewer ran on the reviewable files"
    never = [f for f in st.get("findings", []) if live and m and f.get("status") is None]
    if never:
        header.append(f"Degraded: validation never ran — {len(never)} candidate finding(s) "
                      f"were not judged and are not shown.")
    unjudged = never + [f for f in st.get("findings", [])
                        if live and m and f.get("unvalidated_reason")]
    if any(str(f.get("severity", "")).upper() == "S0" for f in unjudged):
        error = error or "an S0 candidate was never judged by a validator"
    if extra.get("no_agent_tool"):
        header.append(f"NOT REVIEWED AS REQUESTED: Agent tool unavailable — ran {n_eff} lenses "
                      f"inline, no independent validation. This was a single-pass review, not "
                      f"the multi-agent fan-out.")

    if drop:
        header.append(f"Stale: {len(drop)} absence finding(s) dropped — the missing piece now "
                      f"exists ({extra.get('drop_reason') or 'see the new hits'}).")
    pending_absence = ver.get("absence_review", []) and not extra.get("absence_checked")
    reported = ranked["shown"]
    prior, resume = None, None
    if st.get("since") and not pending_absence:
        resume = cru_resume.load(st["since"]["token"])
        if resume:
            prior = cru_resume.prior_status(st, resume, reported)
    stat = cru_report.status(reported, st.get("stop"), error, prior)
    header.append(stat["line"])
    token = None
    # No token after ERROR: unjudged candidates are not in it, so a later --since would
    # turn an unfinished review into PASS.
    if not st.get("stop") and not st.get("empty") and not pending_absence \
            and stat["status"] != "error":
        try:
            token = cru_resume.save(st, reported, resume, prior)
            header.append(f"Resume: re-review only what changes next with --since {token}")
        except OSError:
            pass

    def slim(f):
        return {k: f.get(k) for k in ("id", "severity", "category", "verdict", "tally", "path",
                                      "line", "evidence", "removed", "mechanism", "also_claimed",
                                      "failure_scenario", "fix", "settled_by", "sources",
                                      "language_confidence")}
    report = {
        "tool": {"name": "crucible", "version": VERSION},
        "status": {k: stat[k] for k in ("status", "reason")},
        "resume_token": token,
        "since": (st.get("since") or {}).get("token"),
        "target": st.get("target"),
        "base_sha": st.get("base_sha"),
        "subject_sha": st.get("subject_sha") or st.get("head_sha"),
        "lenses": ["+".join(ls) for ls in plan.get("lenses", [])],
        "header_lines": header,
        "findings": [slim(f) for f in ranked["shown"]],
        "suppressed_line": (f"+{ranked['suppressed']} lower-severity findings suppressed."
                            if ranked["suppressed"] else None),
        "needs_human": [slim(f) for f in ranked["needs_human"]],
        "absence_review": ver.get("absence_review", []),
        "skipped": [{"path": f["path"], "reason": f["reason"]} for f in skipped],
        "checked_and_clean": st.get("checked_and_clean", [])[:8],
        "not_checked": st.get("not_checked", [])[:6],
        "prior": prior,
        "empty": bool(st.get("empty")),
    }
    fmt = parsed.get("format", "text")
    if pending_absence:
        out = None
    elif fmt == "json":
        out = json.dumps(report, indent=2, ensure_ascii=False)
    elif fmt == "sarif":
        out = json.dumps(cru_report.sarif(report, VERSION), indent=2, ensure_ascii=False)
    else:
        out = cru_report.render_text(report, unvalidated=(m == 0))
    if out:                     # data reached the scripts with ’ for '; give back plain ASCII
        out = out.replace("\u2019", "'")
    keep = ns.keep or pending_absence
    _print({**report, "format": fmt, "output": out,
            "next": ("adjudicate absence_review, then run finalize again with "
                     "absence_checked=true and drop=[ids]") if pending_absence else
            "print `output` verbatim as your whole final message",
            "state_file": "kept" if keep else "deleted"})
    if not keep:
        try:
            os.unlink(ns.state)
        except OSError:
            pass
    return 0


def _read_input(path):
    if path and path != "-":
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    return sys.stdin.read()


def cmd_sarif(ns) -> int:
    try:
        return _sarif(ns)
    except Exception as exc:                       # noqa: BLE001
        print(f"crucible.py sarif: cannot convert: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 2


def _sarif(ns) -> int:
    text = _read_input(ns.input).strip()
    doc = json.loads(text)
    if isinstance(doc, dict) and isinstance(doc.get("result"), str):   # claude -p envelope
        doc = json.loads(re.sub(r"^```[a-z]*\n|\n```$", "", doc["result"].strip()))
    if doc.get("version") == "2.1.0" and doc.get("runs"):
        _print(doc)
        return 0
    _print(cru_report.sarif(doc, VERSION))
    return 0


def cmd_gate(ns) -> int:
    try:
        text = _read_input(ns.input)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"cannot read {ns.input}: {exc}", file=sys.stderr)
        return 2
    code, why = cru_report.gate(text)
    print(why, file=sys.stderr)
    return code


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="crucible.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("args")
    a.add_argument("--effort", default="")
    a.add_argument("--cwd", default=None)
    a.add_argument("--text", default=None, help="the raw /crucible arguments")
    for name in ("sarif", "gate"):
        p = sub.add_parser(name)
        p.add_argument("input", nargs="?", default="-",
                       help="file to read (default stdin); a claude -p JSON envelope is fine")
    for name in ("scope", "plan", "tools", "collect", "tally", "finalize"):
        p = sub.add_parser(name)
        p.add_argument("--state", required=True)
        if name in ("collect", "tally", "finalize"):
            p.add_argument("--json", default=None, help="JSON payload (else stdin)")
        if name == "collect":
            p.add_argument("--sweep", action="store_true")
        if name == "finalize":
            p.add_argument("--keep", action="store_true",
                           help="keep the state file (it is deleted by default)")
    ns = ap.parse_args(argv)
    handler = {"args": cmd_args, "scope": cmd_scope, "plan": cmd_plan, "collect": cmd_collect,
               "tally": cmd_tally, "finalize": cmd_finalize, "tools": cmd_tools,
               "sarif": cmd_sarif, "gate": cmd_gate}[ns.cmd]
    try:
        return handler(ns)
    except json.JSONDecodeError as exc:
        print(f"crucible.py {ns.cmd}: stdin is not valid JSON: {exc}", file=sys.stderr)
        return 2
    except StateError as exc:
        print(f"crucible.py {ns.cmd}: refusing --state: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
