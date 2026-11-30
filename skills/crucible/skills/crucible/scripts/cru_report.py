"""Machine-readable output: report JSON with a status, SARIF 2.1.0, and a CI gate.

The status signal: a review FAILS when at least one S0 finding survived validation
(or, with M=0, was reported unvalidated). Everything else PASSES. The skill cannot set
the exit code of `claude -p`, so the signal travels inside the output (`Status:` header
line, `"status"` in JSON, `properties.status` in SARIF) and `crucible.py gate` turns it
into an exit code in CI.
"""
from __future__ import annotations

import json
import re
import textwrap
import urllib.parse


def safe(s) -> str:
    """A path or name as one printable line: control characters (a newline in a file name
    can forge a `Status:` line) are shown as escapes, never emitted raw."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii")
                   for ch in str(s))

TOOL_NAME = "crucible"
INFO_URI = "https://github.com/ivgenich/skills/tree/main/skills/crucible"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
EXIT = {"pass": 0, "fail": 1, "error": 2}
LEVEL = {"S0": "error", "S1": "error", "S2": "warning", "S3": "note"}


def status(findings: list, stopped: str | None = None, error: str | None = None,
           prior: list | None = None) -> dict:
    """pass / fail / error. FAIL needs an S0 that survived, or a prior S0 still present
    (--since). ERROR when the review stopped, or could not finish judging what it found
    (`error`): an unjudged S0 is never a pass."""
    if stopped:
        return {"status": "error", "reason": stopped,
                "line": "Status: ERROR — the review did not run (see above)."}
    s0 = [f for f in findings if str(f.get("severity", "")).upper() == "S0"]
    old = [p for p in (prior or []) if p.get("status") == "still-present"
           and str(p.get("severity", "")).upper() == "S0" and not p.get("reported_again")]
    if s0 or old:
        parts = []
        if s0:
            parts.append(f"{len(s0)} S0 finding(s) survived")
        if old:
            parts.append(f"{len(old)} earlier S0 finding(s) still present")
        reason = "; ".join(parts)
        return {"status": "fail", "reason": reason, "line": f"Status: FAIL — {reason}."}
    if error:
        return {"status": "error", "reason": error, "line": f"Status: ERROR — {error}."}
    return {"status": "pass", "reason": "no S0 finding survived",
            "line": "Status: PASS — no S0 finding survived."}


def _message(f: dict) -> str:
    parts = [f.get("mechanism") or f.get("category") or "finding"]
    parts += ["Also: " + a for a in f.get("also_claimed") or []]
    if f.get("failure_scenario"):
        parts.append("Repro: " + f["failure_scenario"])
    if f.get("fix"):
        parts.append("Fix: " + f["fix"])
    if f.get("verdict"):
        parts.append(f"Verdict: {f['verdict']} {f.get('tally') or ''}".strip())
    return " ".join(parts)


def sarif(report: dict, version: str = "1.0.1") -> dict:
    """SARIF 2.1.0 log from a `finalize` report (findings + needs_human)."""
    rules: dict[str, dict] = {}
    results = []
    for f, kind in [(x, "finding") for x in report.get("findings", [])] + \
                   [(x, "needs-human") for x in report.get("needs_human", [])]:
        cat = re.sub(r"[^a-z0-9-]+", "-", str(f.get("category") or "finding").lower()).strip("-")
        rule_id = cat or "finding"
        rules.setdefault(rule_id, {"id": rule_id, "name": rule_id,
                                   "shortDescription": {"text": rule_id.replace("-", " ")}})
        line = f.get("line") or 1
        res = {
            "ruleId": rule_id,
            "level": "note" if kind == "needs-human" else LEVEL.get(f.get("severity"), "warning"),
            "message": {"text": _message(f)},
            "locations": [{"physicalLocation": {
                "artifactLocation": {"uri": urllib.parse.quote(f.get("path", "")),
                                      "uriBaseId": "%SRCROOT%"},
                "region": {"startLine": max(1, int(line)),
                           "snippet": {"text": f.get("evidence") or ""}}}}],
            "properties": {"severity": f.get("severity"), "verdict": f.get("verdict"),
                           "tally": f.get("tally"), "kind": kind},
        }
        if f.get("evidence"):
            res["partialFingerprints"] = {
                "crucibleEvidence/v1": f"{f.get('path')}:{rule_id}:{f['evidence'].strip()}"}
        results.append(res)
    st = report.get("status") or status(report.get("findings", []))
    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {"name": TOOL_NAME, "version": version,
                                "informationUri": INFO_URI, "rules": list(rules.values())}},
            "results": results,
            "properties": {"status": st["status"] if isinstance(st, dict) else st,
                           "header": report.get("header_lines", []),
                           "resumeToken": report.get("resume_token")},
        }],
    }


def gate(text: str) -> tuple[int, str]:
    """See _gate. Any malformed input is exit 2, never 1 (FAIL) or 0 (PASS)."""
    try:
        return _gate(text)
    except Exception as exc:                       # noqa: BLE001 - CI must get 2
        return 2, f"could not read a crucible status: {type(exc).__name__}: {exc}"


def _gate(text: str) -> tuple[int, str]:
    """Exit code for CI from any crucible output: JSON report, SARIF, or text.

    0 = pass, 1 = fail (an S0 survived), 2 = error: the review stopped, or no crucible
    status was found at all (a review that did not run must not look like a pass).
    """
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n|\n```$", "", text)
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    if isinstance(doc, dict) and "result" in doc and isinstance(doc["result"], str):
        return _gate(doc["result"])         # `claude -p --output-format json` envelope
    if isinstance(doc, dict):
        st = doc.get("status")
        if isinstance(st, dict):
            st = st.get("status")
        if st is None and isinstance(doc.get("runs"), list) and doc["runs"] and \
                isinstance(doc["runs"][0], dict):
            st = (doc["runs"][0].get("properties") or {}).get("status")
        if st in EXIT:
            return EXIT[st], f"crucible status: {st}"
    found = list(re.finditer(r"^Status: (PASS|FAIL|ERROR)\b.*$", text, re.M))
    if len(found) > 1:              # a real report prints exactly one; more means forged text
        return 2, f"ambiguous: {len(found)} Status lines in the output — refusing to pass"
    if found:
        m = found[0]
        return EXIT[m.group(1).lower()], m.group(0)
    return 2, "no crucible status found in the output (did the review run?)"


# ---- text rendering ----------------------------------------------------------
# The final message is rendered here, not by the model: a model asked to "format the
# report" in a conversational session drifts into a friendly prose summary (observed in
# the first real runs). A string printed verbatim cannot.

def _wrap(label: str, text: str, width: int = 92) -> list:
    body = textwrap.wrap(" ".join((text or "").split()), width - 15) or [""]
    return [f"    {label:<11}{body[0]}"] + [f"    {'':<11}{b}" for b in body[1:]]


def finding_block(f: dict, unvalidated: bool) -> list:
    label = "UNVALIDATED" if unvalidated else f"{f.get('verdict') or ''} {f.get('tally') or ''}".strip()
    out = [f"{f.get('severity')}  {f.get('category')}  {label}".rstrip(),
           f"    {safe(f.get('path'))}:{f.get('line')}"]
    ev = (f.get("evidence") or "").strip()
    out.append(f"    {'Evidence:':<11}{ev}")
    if f.get("removed"):
        rem = textwrap.dedent(str(f["removed"]).strip("\n")).rstrip().split("\n")
        out.append(f"    {'Removed:':<11}{rem[0]}")
        out += [f"    {'':<11}{r}" for r in rem[1:]]
    out += _wrap("Mechanism:", f.get("mechanism") or "")
    for extra in f.get("also_claimed") or []:   # a second mechanism on the same line
        out += _wrap("Also:", extra)
    out += _wrap("Repro:", f.get("failure_scenario") or "")
    out += _wrap("Fix:", f.get("fix") or "")
    return out


def render_text(rep_: dict, unvalidated: bool) -> str:
    lines = list(rep_.get("header_lines", []))
    findings = rep_.get("findings", [])
    stopped = rep_.get("status", {}).get("status") == "error" or rep_.get("empty")
    if findings:
        for f in findings:
            lines.append("")
            lines += finding_block(f, unvalidated)
    elif not stopped:
        lines.append("")
        lines.append(f"No findings. Reviewed with lenses: {', '.join(rep_.get('lenses') or []) or 'none'}.")
        clean = rep_.get("checked_and_clean") or []
        lines.append("Checked and clean: " + ("; ".join(clean) if clean else
                                              "no finder reported a checked item."))
        if rep_.get("not_checked"):
            lines.append("Not checked: " + "; ".join(rep_["not_checked"]))
    if rep_.get("suppressed_line"):
        lines += ["", rep_["suppressed_line"]]
    if rep_.get("needs_human"):
        lines += ["", "Needs human judgment"]
        for f in rep_["needs_human"]:
            lines.append(f"  {f.get('severity')}  {safe(f.get('path'))}:{f.get('line')} — "
                         f"{f.get('mechanism') or f.get('category')}")
            if f.get("settled_by"):
                lines.append(f"      Settled by: {f['settled_by']}")
    if rep_.get("prior"):
        lines += ["", f"Since {rep_.get('since')}"]
        for p in rep_["prior"]:
            lines.append(f"  {p['status']:<13} {p.get('severity')}  {p.get('category')}  "
                         f"{safe(p['path'])}:{p.get('line_now') or p.get('line')}")
    if rep_.get("skipped"):
        lines += ["", "Skipped: " + "; ".join(f"{safe(s['path'])} ({s['reason']})"
                                              for s in rep_["skipped"][:12])
                  + (f"; +{len(rep_['skipped']) - 12} more" if len(rep_["skipped"]) > 12 else "")]
    return "```text\n" + "\n".join(lines) + "\n```"
