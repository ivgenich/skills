#!/usr/bin/env python3
"""ledgerfmt - check, stage and save a fact ledger (Python 3.9+ standard library only).

The same file ships in job-scan and in cv-tailor, byte for byte. The format it checks is
references/ledger-format.md, which ships beside it in both skills.

CLI
  ledgerfmt.py check <path> [--for job-scan|cv-tailor|both] [--cv-text FILE] [--json]
      exit 0 no errors, 1 errors, 2 usage error or unreadable file
  ledgerfmt.py stage <draft.md> --dir DIR [--for ...] [--cv-text FILE]
      copies the draft to DIR/ledger.draft.md (DIR 0700 with a '*' .gitignore, file 0600) and
      prints {"path", "sha12", "errors", "warnings"}; exit 0, or 1 when the draft has errors
  ledgerfmt.py save --dir DIR --approve SHA12 --target PATH [--replace] [--for ...] [--cv-text FILE]
      writes the staged draft to PATH and prints {"saved", "backup", "sha12"}; exit 0, or 1 with
      {"error", "code"} when it refuses

Library
  check(text, for_="both", cv_text=None) -> {"errors": [...], "warnings": [...], "roles": [...]}
      each error or warning is {"code", "line", "msg"}; each role is
      {"employer", "title", "dates", "line"}
  sha12(data: bytes) -> str          the first 12 hex digits of sha256(data)
  stage(draft_path, dir_, for_="both", cv_text=None) -> {"path", "sha12", "errors", "warnings"}
  save(dir_, approve, target, replace=False, for_="both", cv_text=None)
      -> {"saved", "backup", "sha12"}; raises SaveError(code, msg) when it refuses

Error codes
  F03 malformed H2 heading (only '## N. Title' is allowed)
  F04 a section number used twice, or a second section titled Prohibitions
  F05 section 2 missing or empty
  F06 section 3 missing, not titled 'Prohibitions...', or empty without the marker line
      '*(No prohibitions recorded yet.)*'
  F07 section 5 missing
  F08 a digit in section 2 that the CV text does not contain, on a line without the
      '(user-confirmed YYYY-MM-DD)' suffix (only when cv_text is given)
Warnings
  W02 a section-3 table row whose first cell has no **bold** term
  W03 section 2 has no role heading '### <Employer> — <Title> | <YYYY> – <YYYY|Present>'
  W10 (cv-tailor, both) a section-3 Scope value the gate cannot place
  W11 (cv-tailor, both) section 6 has one AI-first layout bullet without the other, or a doubled one
  W12 (cv-tailor, both) a '### Permitted numbers' line holding a figure cv-tailor's number gate
      (N1) does not permit: N1 reads every `backticked` value on the line and nothing outside
      the backticks, so a line with figures and no backticks (a comma list) permits nothing, a
      figure written only outside the backticks is not permitted, and a value with two figures
      may read as one (`10-15%` permits only 10)
Save refusals
  S01 no staged draft   S02 the draft changed since it was shown   S03 a ledger already exists
  S04 the draft has errors

Code cannot see the user's "yes". The approval hash only proves that the bytes saved are the
exact bytes that were staged and shown; asking for and waiting on the approval is the skill's job.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time

DRAFT_NAME = "ledger.draft.md"
EMPTY_MARKER = "*(No prohibitions recorded yet.)*"
SCOPES = ("page", "project", "current")
EXCEPT_ENTRY = "except-entry:"

_EMPTY_RX = re.compile(r"\*\(\s*No prohibitions recorded yet\.?\s*\)\*", re.I)
_H2_ANY = re.compile(r"^##(?!#)")
_H2_OK = re.compile(r"^##[ \t]+(\d+)\.(?:[ \t]+(.*?))?[ \t]*$")
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_ROLE = re.compile(r"^###[ \t]+(.+?)[ \t]+[—–][ \t]+(.+?)[ \t]*\|[ \t]*(.+?)[ \t]*$")
_DASH_HEADING = re.compile(r"^###[ \t]+([^\n—–|]+?)[ \t]+[—–][ \t]")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}")
_CONFIRMED = re.compile(r"\(user-confirmed \d{4}-\d{2}-\d{2}\)")
_DIGITS = re.compile(r"\d+(?:[.,]\d+)*")
# A digit run that starts inside a word (B2B, S3, EC2, OAuth2, K8s) names a product, not a
# number; a run with letters only after it (10x, 5k, 3rd) is still a number and is checked.
_CLAIM_DIGITS = re.compile(r"(?<![A-Za-z])\d+(?:[.,]\d+)*")
_LEAD_BULLET = re.compile(r"\bEvery CV leads\b")
_ORDER_BULLET = re.compile(r"\bSection order,\s*AI-first\b", re.I)
_PERMITTED_HEAD = re.compile(r"^###[ \t]+Permitted numbers\b", re.I)


class SaveError(Exception):
    """stage/save refused. .code is S01-S04 (or S00 for an unreadable file)."""

    def __init__(self, code: str, msg: str):
        Exception.__init__(self, msg)
        self.code = code
        self.msg = msg


# ---------------------------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------------------------

def _fenced_mask(lines: list) -> list:
    """True for every line inside (or opening/closing) a fenced code block."""
    out, fence = [], None
    for line in lines:
        m = _FENCE.match(line)
        if fence is None:
            if m:
                fence = m.group(1)[0] * 3
                out.append(True)
                continue
            out.append(False)
        else:
            out.append(True)
            if m and m.group(1).startswith(fence):
                fence = None
    return out


def _cells(line: str) -> list:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _issue(code: str, line: int, msg: str) -> dict:
    return {"code": code, "line": line, "msg": msg}


def _sections(lines: list, fenced: list, errors: list) -> list:
    """[{num, title, line, start, end}] for every '## N.' heading (start/end are 0-based line
    indexes of the body). Malformed H2 headings are reported as F03 and end the previous section
    so nothing after them is silently read as part of it."""
    heads = []
    for i, line in enumerate(lines):
        if fenced[i] or not _H2_ANY.match(line):
            continue
        m = _H2_OK.match(line)
        if not m:
            errors.append(_issue("F03", i + 1, "malformed H2 heading %r: a ledger allows only "
                                 "'## N. Title' headings (one space, a number, a dot)" % line.strip()))
            heads.append({"num": None, "title": "", "line": i + 1, "start": i + 1})
            continue
        heads.append({"num": m.group(1), "title": (m.group(2) or "").strip(), "line": i + 1,
                      "start": i + 1})
    for k, h in enumerate(heads):
        h["end"] = heads[k + 1]["line"] - 1 if k + 1 < len(heads) else len(lines)
    return [h for h in heads if h["num"] is not None]


def _body(lines: list, fenced: list, sec: dict) -> list:
    """[(1-based line number, text)] of a section's body lines outside fences."""
    return [(i + 1, lines[i]) for i in range(sec["start"], sec["end"]) if not fenced[i]]


def _has_content(body: list) -> bool:
    for _, line in body:
        st = line.strip()
        if not st or st.startswith("#") or re.fullmatch(r"[-*_]{3,}", st):
            continue
        return True
    return False


def _digit_tokens(s: str) -> set:
    out = set()
    for m in _DIGITS.finditer(s):
        tok = m.group(0)
        out.add(tok)
        out.add(re.sub(r"[.,]", "", tok))
    return out


def _figs(text: str) -> list:
    """The digit figures of a text, commas taken out ('1,000' is '1000'), as N1 compares them."""
    return [f.replace(",", "") for f in _CLAIM_DIGITS.findall(text)]


# The number words cv-tailor's N1 reads as figures (cvlib.NUMBER_WORDS, its digit-valued part): a
# span `seven` permits 7, so a 7 in its italic example repeats the span.
_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split()) if i}
_WORD_FIG = re.compile(r"(?<![\w-])(%s)(?![\w-])" % "|".join(_NUMBER_WORDS), re.I)


def _span_figs(text: str) -> list:
    """A span's figures as N1 reads them: its digit figures and its number words as digits."""
    return _figs(text) + [_NUMBER_WORDS[m.group(1).lower()] for m in _WORD_FIG.finditer(text)]


def _permitted_shape(body2: list) -> list:
    """W12 for every item of section 2's '### Permitted numbers' subsection holding a figure that
    cv-tailor's N1 (cvlib.ledger_numbers) does not permit. N1 takes every `backtick` span of the
    subsection and the figures in it, and nothing outside a span; an italic (*example*) after a
    span only lends a bare word value its unit. So:
      - a figure on a line with no span (``- 12 years, 7 engineers``) permits nothing;
      - a figure outside every span that no span on the line repeats is not permitted
        (``- `40%` (*cut spend by 40%*)`` is fine: the 40 outside repeats the span);
      - a span with two figures is ambiguous (`10-15%` reads as 10 only).
    A span's number word counts as its digit value, as N1 reads it: ``- `seven` (*a team of 7
    engineers*)`` repeats the span. A line with no digit, such as "- The dates above." or
    "- `seven`", passes. A continuation
    line is read with its item."""
    out, inside, items = [], False, []
    for ln, line in body2:
        st = line.strip()
        if st.startswith("#"):
            inside = bool(_PERMITTED_HEAD.match(st))
            continue
        if not inside or not st:
            continue
        if re.match(r"[-*][ \t]+", st) or not items:
            items.append([ln, st])
        else:
            items[-1][1] += " " + st
    for ln, st in items:
        spans = re.findall(r"`([^`\n]+)`", st)
        outside = _figs(re.sub(r"`[^`\n]*`", " ", st))
        if not spans:
            if outside:
                out.append(_issue("W12", ln, "Permitted numbers: %r has no `backticked` value, so "
                                  "cv-tailor's number gate permits nothing from it; write one "
                                  "'- `value` (*context*)' line per figure" % st[:80]))
            continue
        inner = [f for sp in spans for f in _span_figs(sp)]
        multi = [sp for sp in spans if len(_figs(sp)) > 1]
        loose = sorted(set(outside) - set(inner), key=outside.index)
        if multi:
            out.append(_issue("W12", ln, "Permitted numbers: `%s` holds more than one figure, and "
                              "the number gate may read only part of it (a range like `10-15%%` "
                              "permits only 10); write one '- `value` (*context*)' line per "
                              "figure" % multi[0][:60]))
        elif loose:
            out.append(_issue("W12", ln, "Permitted numbers: %s on %r is outside the backticks, so "
                              "the number gate does not permit it; give it its own '- `value` "
                              "(*context*)' line" % (", ".join(loose), st[:80])))
    return out


def check(text: str, for_: str = "both", cv_text: str | None = None) -> dict:
    """Check ledger text against references/ledger-format.md. See the module docstring."""
    if for_ not in ("job-scan", "cv-tailor", "both"):
        raise ValueError("for_ must be job-scan, cv-tailor or both")
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    fenced = _fenced_mask(lines)
    errors: list = []
    warnings: list = []
    secs = _sections(lines, fenced, errors)

    by_num: dict = {}
    for s in secs:
        if s["num"] in by_num:
            errors.append(_issue("F04", s["line"], "section %s appears twice (first at line %d); "
                                 "each number is used at most once" % (s["num"], by_num[s["num"]]["line"])))
            continue
        by_num[s["num"]] = s

    # Section 2 -------------------------------------------------------------------------------
    roles: list = []
    employers: list = []
    s2 = by_num.get("2")
    if s2 is None:
        errors.append(_issue("F05", 0, "no '## 2.' section (confirmed facts); it is required"))
    else:
        body2 = _body(lines, fenced, s2)
        if not _has_content(body2):
            errors.append(_issue("F05", s2["line"], "section 2 is empty; it must hold at least "
                                 "one confirmed fact"))
        for ln, line in body2:
            m = _ROLE.match(line)
            if m:
                roles.append({"employer": m.group(1).strip(), "title": m.group(2).strip(),
                              "dates": m.group(3).strip(), "line": ln})
            d = _DASH_HEADING.match(line)
            if d:
                employers.append(d.group(1).strip().lower())
        if not roles:
            warnings.append(_issue("W03", s2["line"], "section 2 has no role heading shaped "
                                   "'### <Employer> — <Title> | <YYYY> – <YYYY|Present>'"))
        if for_ in ("cv-tailor", "both"):
            warnings.extend(_permitted_shape(body2))
        if cv_text is not None:
            have = _digit_tokens(cv_text)
            for ln, line in body2:
                if _CONFIRMED.search(line):
                    continue
                for m in _CLAIM_DIGITS.finditer(line):
                    tok = m.group(0)
                    if tok not in have and re.sub(r"[.,]", "", tok) not in have:
                        errors.append(_issue("F08", ln, "%r is not in the CV text; write only "
                                             "numbers the CV prints, or end the line with "
                                             "'(user-confirmed YYYY-MM-DD)' after the user "
                                             "confirms it" % tok))
                        break

    # Section 3 -------------------------------------------------------------------------------
    s3 = by_num.get("3")
    if s3 is None:
        errors.append(_issue("F06", 0, "no '## 3. Prohibitions' section; it is required (it may "
                             "hold only the line %s)" % EMPTY_MARKER))
    elif not s3["title"].lower().startswith("prohibitions"):
        errors.append(_issue("F06", s3["line"], "section 3 must be titled 'Prohibitions...', "
                             "found %r" % s3["title"]))
    for s in secs:
        if s is not s3 and s["num"] != "3" and s["title"].lower().startswith("prohibitions"):
            errors.append(_issue("F04", s["line"], "section %s is titled Prohibitions; only "
                                 "section 3 may be" % s["num"]))
    if s3 is not None:
        body3 = _body(lines, fenced, s3)
        rows = 0
        marker = False
        header = None
        for k, (ln, line) in enumerate(body3):
            st = line.strip()
            if _EMPTY_RX.search(st):
                marker = True
            if st.startswith("#"):
                header = None
                continue
            if st.startswith("|"):
                nxt = body3[k + 1][1] if k + 1 < len(body3) else ""
                if _TABLE_SEP.match(st):
                    continue
                if _TABLE_SEP.match(nxt.strip()):
                    header = [re.sub(r"[*`_]", "", c).strip().lower() for c in _cells(st)]
                    continue
                rows += 1
                cells = _cells(st)
                if cells and "**" not in cells[0]:
                    warnings.append(_issue("W02", ln, "the first cell of this section-3 row has "
                                           "no **bold** term; job-scan ignores it and cv-tailor "
                                           "only reports it"))
                if for_ in ("cv-tailor", "both") and header and "scope" in header:
                    si = header.index("scope")
                    raw = cells[si] if si < len(cells) else ""
                    scope = re.sub(r"[*`_\s]", "", raw).lower()
                    ok = (scope in SCOPES
                          or (scope.startswith(EXCEPT_ENTRY) and len(scope) > len(EXCEPT_ENTRY))
                          or (scope and any(scope in e for e in employers)))
                    if not ok:
                        warnings.append(_issue("W10", ln, "Scope %r is not page, project, "
                                               "current, except-entry:<token> or an employer "
                                               "named by a section-2 role heading; cv-tailor's "
                                               "gate refuses it" % raw))
                continue
            header = None
            if re.match(r"[-*]\s+\S", st) and not re.fullmatch(r"[-*_]{3,}", st):
                rows += 1
        if s3["title"].lower().startswith("prohibitions") and rows == 0 and not marker:
            errors.append(_issue("F06", s3["line"], "section 3 has no rows; an empty section 3 "
                                 "must hold the line %s" % EMPTY_MARKER))

    # Section 5 -------------------------------------------------------------------------------
    if "5" not in by_num:
        errors.append(_issue("F07", 0, "no '## 5.' section (open questions); it is required and "
                             "may be empty"))

    # Section 6 (cv-tailor) -------------------------------------------------------------------
    s6 = by_num.get("6")
    if s6 is not None and for_ in ("cv-tailor", "both"):
        lead = [ln for ln, line in _body(lines, fenced, s6)
                if line.strip().startswith(("- ", "* ")) and _LEAD_BULLET.search(line)]
        order = [ln for ln, line in _body(lines, fenced, s6)
                 if line.strip().startswith(("- ", "* ")) and _ORDER_BULLET.search(line)]
        if bool(lead) != bool(order):
            have, miss = (("Every CV leads", "Section order, AI-first") if lead
                          else ("Section order, AI-first", "Every CV leads"))
            warnings.append(_issue("W11", (lead or order)[0], "section 6 has the %r bullet but "
                                   "no %r bullet: the AI-first layout needs both, or neither"
                                   % (have, miss)))
        for name, found in (("Every CV leads", lead), ("Section order, AI-first", order)):
            if len(found) > 1:
                warnings.append(_issue("W11", found[1], "section 6 has %d %r bullets; cv-tailor "
                                       "reads one" % (len(found), name)))

    errors.sort(key=lambda e: (e["line"], e["code"]))
    warnings.sort(key=lambda e: (e["line"], e["code"]))
    return {"errors": errors, "warnings": warnings, "roles": roles}


# ---------------------------------------------------------------------------------------------
# stage / save
# ---------------------------------------------------------------------------------------------

def sha12(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _private_dir(d: str) -> None:
    """Create d with mode 0700 and a .gitignore holding '*' (both only when missing)."""
    if not os.path.isdir(d):
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    gi = os.path.join(d, ".gitignore")
    if not os.path.exists(gi):
        _atomic_write(gi, b"*\n")


def _atomic_write(path: str, data: bytes) -> None:
    """Write data to path through a temp file in the same folder, fsync, rename; mode 0600."""
    parent = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".ledgerfmt-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)


def _decode(data: bytes, where: str) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SaveError("S00", "%s is not UTF-8 text" % where)


def stage(draft_path: str, dir_: str, for_: str = "both", cv_text: str | None = None) -> dict:
    """Copy a draft into dir_/ledger.draft.md and return its hash and its check result. The
    caller then shows the user the WHOLE staged file and waits for an explicit approval."""
    try:
        with open(draft_path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        raise SaveError("S00", "cannot read %s: %s" % (draft_path, e.strerror or e))
    res = check(_decode(data, draft_path), for_, cv_text)
    _private_dir(dir_)
    dest = os.path.join(dir_, DRAFT_NAME)
    if not (os.path.exists(dest) and os.path.samefile(dest, draft_path)):
        _atomic_write(dest, data)
    else:
        os.chmod(dest, 0o600)
    return {"path": os.path.abspath(dest), "sha12": sha12(data), "errors": res["errors"],
            "warnings": res["warnings"]}


def save(dir_: str, approve: str, target: str, replace: bool = False, for_: str = "both",
         cv_text: str | None = None) -> dict:
    """Write the staged draft to target, only when approve equals its sha12, it has no errors,
    and target is absent or replace is True (then the old file is kept as
    <target>.bak-YYYYmmddHHMMSS). The write is atomic and the file mode is 0600."""
    src = os.path.join(dir_, DRAFT_NAME)
    try:
        with open(src, "rb") as fh:
            data = fh.read()
    except OSError:
        raise SaveError("S01", "no staged draft at %s: stage the draft and show it first" % src)
    digest = sha12(data)
    if (approve or "").strip().lower() != digest:
        raise SaveError("S02", "the draft changed since it was shown (staged sha12 %s, approved "
                        "%s): show it again and ask again" % (digest, (approve or "").strip()))
    res = check(_decode(data, src), for_, cv_text)
    if res["errors"]:
        raise SaveError("S04", "the staged draft has %d error(s), first: %s %s" % (
            len(res["errors"]), res["errors"][0]["code"], res["errors"][0]["msg"]))
    real = os.path.realpath(os.path.expanduser(target))
    backup = None
    if os.path.exists(real):
        if not replace:
            raise SaveError("S03", "a ledger already exists at %s: pass --replace only after the "
                            "user says to replace it" % real)
        stamp = time.strftime("%Y%m%d%H%M%S")
        backup = "%s.bak-%s" % (real, stamp)
        n = 1
        while os.path.exists(backup):
            backup = "%s.bak-%s-%d" % (real, stamp, n)
            n += 1
        with open(real, "rb") as fh:
            old = fh.read()
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(old)
        os.chmod(backup, 0o600)
    parent = os.path.dirname(real)
    if not os.path.isdir(parent):
        os.makedirs(parent, mode=0o700, exist_ok=True)
    _atomic_write(real, data)
    return {"saved": real, "backup": backup, "sha12": digest}


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("ledgerfmt: %s\n" % message)
        sys.exit(2)


def _read_text(path: str) -> str:
    with open(path, "rb") as fh:
        data = fh.read()
    return data.decode("utf-8-sig")


def _emit(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def main(argv=None) -> int:
    ap = _Parser(prog="ledgerfmt.py", description="Check, stage and save a fact ledger.")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("check", "stage", "save"):
        p = sub.add_parser(name)
        p.add_argument("--for", dest="for_", default="both",
                       choices=("job-scan", "cv-tailor", "both"))
        p.add_argument("--cv-text", dest="cv_text")
        if name == "check":
            p.add_argument("path")
            p.add_argument("--json", action="store_true")
        elif name == "stage":
            p.add_argument("draft")
            p.add_argument("--dir", required=True)
        else:
            p.add_argument("--dir", required=True)
            p.add_argument("--approve", required=True)
            p.add_argument("--target", required=True)
            p.add_argument("--replace", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_usage(sys.stderr)
        return 2
    cv_text = None
    if a.cv_text:
        try:
            cv_text = _read_text(a.cv_text)
        except (OSError, UnicodeDecodeError) as e:
            sys.stderr.write("ledgerfmt: cannot read --cv-text %s: %s\n" % (a.cv_text, e))
            return 2

    if a.cmd == "check":
        try:
            text = _read_text(a.path)
        except (OSError, UnicodeDecodeError) as e:
            sys.stderr.write("ledgerfmt: cannot read %s: %s\n" % (a.path, e))
            return 2
        res = check(text, a.for_, cv_text)
        if a.json:
            _emit(dict(res, ok=not res["errors"], path=os.path.abspath(a.path), **{"for": a.for_}))
        else:
            for kind, items in (("ERROR", res["errors"]), ("WARN", res["warnings"])):
                for it in items:
                    sys.stdout.write("%s %s line %d: %s\n" % (kind, it["code"], it["line"], it["msg"]))
            sys.stdout.write("%s: %d error(s), %d warning(s), %d role heading(s)\n" % (
                "OK" if not res["errors"] else "FAIL", len(res["errors"]), len(res["warnings"]),
                len(res["roles"])))
        return 1 if res["errors"] else 0

    try:
        if a.cmd == "stage":
            out = stage(a.draft, a.dir, a.for_, cv_text)
            _emit(out)
            return 1 if out["errors"] else 0
        out = save(a.dir, a.approve, a.target, a.replace, a.for_, cv_text)
        _emit(out)
        return 0
    except SaveError as e:
        _emit({"error": e.msg, "code": e.code})
        return 2 if e.code == "S00" else 1


if __name__ == "__main__":
    sys.exit(main())
