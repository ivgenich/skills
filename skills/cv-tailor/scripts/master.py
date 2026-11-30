#!/usr/bin/env python3
"""master.py - build the master CV page from the fact ledger, show it, save it on approval.

The master is the untailored CV source every tailored page starts from (SKILL.md Phase 1). A
user who ran only /job-scan setup has a ledger but no master, so cv-tailor builds one on its
first run, under the same rule as /cv-tailor setup: show the whole page, save it only after the
user's explicit approval of that exact page.

  master.py build --dir <abs staging dir> [--ledger <abs>] [--cvs <abs>] [--template <abs>] [--letter]
      Fills templates/master.html from ledger §2, deterministically, and writes
      <dir>/<First>_<Last>_Master.html. Prints one JSON object: {path, sha12, file, target,
      target_exists, layout, sections, roles, projects, skipped, dropped, todo, cv_source}, and
      on stderr a 'LEFT OFF THE PAGE:' list of every §2 heading and line it did not copy, to
      show the user beside the page. Every sentence
      on the page is a §2 line (emphasis, arrows and '(user-confirmed ...)' tails taken out);
      annotation lines (Permitted:, Ceiling:, Provenance (...):, ...), 'interview only' and
      '- not confirmed' entries, rejected-claim tables and 'Still NOT confirmed' sentences never
      reach it; the words 'not confirmed' inside a fact do not drop it. The template's head (its CSS, the
      ATS fixes) is kept byte for byte. When ledger §6 sets the AI-first layout, the page takes
      its prefix, its headings and its section order.
  master.py text <abs.html>
      The page's visible text, one block per line: what to show the user before approval. The
      last line is `sha12: <digest>` of the exact bytes that text was read from; that digest,
      from the `text` run whose output was shown, is the one save --approve takes. After any
      edit to the staged page, run `text` again and show it again: build's sha12 is the
      unedited page's.
  master.py save --dir <abs staging dir> --approve <sha12> [--cvs <abs>] [--replace]
      Copies the one staged *_Master.html to <cv_dir>/source/ only when its sha12 equals
      --approve (the page changed since it was shown otherwise: M01, which never prints the
      staged page's digest, so the only way to a new one is a fresh `text`), and never over an existing
      master unless --replace, which keeps the old file as <file>.bak-YYYYmmddHHMMSS. Atomic.

cv_source in build's output is <config dir>/cv-source/cv.txt when job-scan's setup imported the
user's CV there: the CV the ledger was drafted from, to compare the page's order with. It is
read by the model, never copied onto the page: only §2 is.

Exit codes: 0 ok · 1 save refused (M01 changed since shown, M02 a master exists, M03 no single
staged page) · 2 usage, or a ledger this script cannot build from (no ledger, no §2 Name line,
no role heading).
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cvconfig  # noqa: E402
import cvlib as C  # noqa: E402

TEMPLATE = os.path.join(os.path.dirname(HERE), "templates", "master.html")
ROLE_HEAD = re.compile(r"^(?P<emp>[^\n—–|]+?)\s+[—–]\s+(?P<title>[^\n|]+?)\s*\|\s*(?P<span>[^\n]+?)\s*$")
PROJECT_HEAD = re.compile(r"^(?P<name>[^\n—–|]+?)\s+[—–]\s+(?P<label>[^\n|]+?)\s*$")
# The annotation keys references/ledger.md and ledger-format.md write after a §2 fact: its
# Permitted:/Ceiling: bounds, provenance and scope notes, an unconfirmed or rejected claim, a ban.
INTERVIEW_ONLY = re.compile(r"interview[\s-]+only", re.I)
_KEYS = (r"Permitted|Ceiling|Floor|Provenance|Scope(?:\s+note)?|Effect|Propose|Still\s+NOT\s+confirmed|"
         r"(?:Still\s+)?not\s+(?:yet\s+)?confirmed|Unconfirmed|Interview[\s-]+only|Rejected|Banned|"
         r"Never\s+write|Do\s+not\s+write|Not\s+true|Caveat|Note")
# A line or sentence that IS such an annotation: the key itself, optionally in emphasis and with a
# '(who, when)' tail, then directly a colon. Anchored to the key, so a fact that only starts with
# the same letters ('Note-taking SDK: ...', 'Rejected 40% of vendor proposals after review: ...',
# 'Floor-plan editor: ...') is a fact, never an annotation.
NON_FACT_HEAD = re.compile(r"^\s*(?:[-*]\s+)?[*_]*(?:%s)(?:\s*\([^)\n]{0,80}\))?[*_]*\s*:" % _KEYS, re.I)
# Under a bullet (an indented line) the same keys also take a dash ('Ceiling - does NOT confirm X'),
# and any 'Word words (tail): ' head is an annotation, never a continuation of the fact.
ANNOTATION = re.compile(r"^\s+[*_]*(?:(?i:%s)[*_]*\s+[-\u2013\u2014]\s|[A-Z][A-Za-z /-]{0,30}"
                        r"(?:\s*\([^)\n]{0,80}\))?[*_]*\s*:[*_]*\s)" % _KEYS)
# 'not confirmed' marks a claim only where the documented shapes put it: a sentence that starts
# with it ('Still NOT confirmed: ...', 'Not confirmed - ...'), a '(not confirmed)' tag, or a
# trailing ': not confirmed.' / '- unconfirmed'. Inside a fact ('retries unconfirmed bank
# transfers', 'orders that are not confirmed by the merchant') the words are the fact itself.
NOT_CONFIRMED = re.compile(
    r"^[*_]*(?:still\s+not\s+(?:yet\s+)?confirmed\b|(?-i:NOT\s+confirmed)\b|(?:not\s+(?:yet\s+)?confirmed|"
    r"unconfirmed)[*_]*\s*(?:[:.;,\u2013\u2014]|-\s|$))"
    r"|\((?:still\s+)?(?:not\s+(?:yet\s+)?confirmed|unconfirmed)\b[^)]*\)"
    r"|(?:[:;,\u2013\u2014]|\s-)\s*[*_]*(?:still\s+)?(?:not\s+(?:yet\s+)?confirm(?:ed)?|unconfirmed)\b[^.]{0,60}[.!]?\s*$"
    r"|\b(?-i:does\s+NOT\s+confirm)\b", re.I)
# A heading whose label marks the whole entry: '### Kafka migration - not confirmed'.
HEAD_NOT_CONFIRMED = re.compile(r"[\u2013\u2014|(-]\s*(?:still\s+)?(?:not\s+(?:yet\s+)?confirmed|"
                                r"unconfirmed)\b", re.I)
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z*_`(\"'])")
SKIP_HEADS = {"identity", "skills", "permitted numbers", "rejected claims"}
IDENTITY_KEYS = {"name", "location", "email", "phone", "linkedin", "github", "website", "education",
                 "languages"}
DEGREE = re.compile(r"(?:B\.?\s?S\.?c?|B\.?\s?A\.?|M\.?\s?S\.?c?|M\.?\s?A\.?|MBA|Ph\.?\s?D|BEng|MEng|"
                    r"Bachelor|Master|Doctor)\b")
ASCII_MAP = {"—": "-", "–": "-", "‐": "-", "‑": "-", "’": "'", "‘": "'", "“": '"', "”": '"',
             "…": "...", " ": " ", "·": "|"}


class BuildError(Exception):
    pass


class SaveError(Exception):
    def __init__(self, code: str, msg: str):
        super().__init__("%s %s" % (code, msg))
        self.code = code


def sha12(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


# ------------------------------------------------------------------ ledger §2 -> structure
def _plain(text: str) -> str:
    """A §2 line as page text: no Markdown emphasis or code ticks, no arrow tail, no
    '(user-confirmed ...)' provenance, ASCII punctuation, single spaces."""
    t = re.sub(r"\s*\((?:user-confirmed|confirmed)[^)]*\)", "", text, flags=re.I)
    t = t.split("→")[0]
    t = re.sub(r"\*\*|__|`", "", t)
    t = re.sub(r"(?<![\w*])\*(?!\s)([^*]+?)\*(?!\w)", r"\1", t)
    for a, b in ASCII_MAP.items():
        t = t.replace(a, b)
    return C.fold(t).strip()


def _blocks(facts: str) -> list[tuple[str, list[str]]]:
    out: list[tuple[str, list[str]]] = []
    head, body = None, []
    for line in facts.split("\n"):
        if line.startswith("### "):
            out.append((head, body))
            head, body = line[4:].strip(), []
        else:
            body.append(line)
    out.append((head, body))
    return out


def _facts(text: str) -> str:
    """One §2 item with every non-fact sentence taken out: a sentence that is an annotation
    ('Permitted: ...', 'Still NOT confirmed: ...'), carries a '(not confirmed)' or trailing
    ': not confirmed' marker, or says 'interview only'. '' when nothing is left. The words
    'not confirmed' inside a fact ('orders that are not confirmed by the merchant') are the fact."""
    keep = []
    for sent in SENTENCE.split(text.strip()):
        if NON_FACT_HEAD.match(sent) or NOT_CONFIRMED.search(sent) or INTERVIEW_ONLY.search(sent):
            continue
        keep.append(sent)
    return " ".join(keep).strip()


SUMMARY_KEYS = {"summary", "headline", "profile", "about", "bio"}
_BULLET = re.compile(r"^\s*[-*+]\s+")
KEY_LINE = re.compile(r"^([A-Z][A-Za-z ]{0,24}):\s+(.+)$")


def _items(body: list[str], identity: bool = False) -> tuple[list[str], list[str], list[str]]:
    """(prose items, bullet items, dropped lines) of one §2 block, whitelisting fact lines only.

    A bullet is an unindented '- ' line plus its continuation lines: indented ones, and unindented
    ones right under it (Markdown's lazy continuation). It stops at an annotation line
    ('  Permitted: ...', '  Ceiling - does NOT confirm ...', '  Provenance (who, when): ...'), an
    indented sub-bullet, a table row or a blank line; none of those is ever merged into it. A prose
    item is a run of unindented non-bullet lines (before the first bullet in a role block; anywhere
    in ### Identity, where a 'Summary: ...' style line is a summary fact too). Dropped, and listed
    in build's `dropped`: table rows (a '| Rejected | Why |' table, a ban column), annotation lines
    with or without an indent, sub-bullets, any item marked 'interview only', and every sentence
    starting 'Still NOT confirmed' or tagged '(not confirmed)'."""
    prose: list[list[str]] = []
    items: list[list[str]] = []
    dropped: list[str] = []
    cur: list[str] | None = None          # the item continuation lines join, if any
    for line in body:
        st = line.strip()
        indented = line.startswith((" ", "\t"))
        if not st:
            cur = None
            continue
        if st.startswith("|"):
            dropped.append(st)
            cur = None
            continue
        if NON_FACT_HEAD.match(line) or (indented and ANNOTATION.match(line)):
            dropped.append(st)
            cur = None
            continue
        if _BULLET.match(line):
            if indented:
                dropped.append(st)
                cur = None
                continue
            items.append([_BULLET.sub("", line)])
            cur = items[-1]
        elif identity and not indented and KEY_LINE.match(st):
            m = KEY_LINE.match(st)        # 'Headline: ...', 'Work authorization: ...': its own item
            prose.append([m.group(2)] if m.group(1).lower() in SUMMARY_KEYS else [st])
            cur = prose[-1]
        elif cur is not None:
            cur.append(st)        # an indented continuation, or a lazy one right under the item
        elif indented:
            dropped.append(st)    # runs on from a dropped line: never a fact of its own
        elif not items or identity:
            prose.append([st])
            cur = prose[-1]
        else:
            dropped.append(st)
    out: list[list[str]] = [[], []]
    for k, group in enumerate((prose, items)):
        for it in group:
            text = " ".join(it)
            if INTERVIEW_ONLY.search(text) and k == 1:
                dropped.append(text)
                continue
            kept = _facts(text)
            if kept != text.strip():
                dropped.append(text)
            if kept:
                out[k].append(kept)
    return out[0], out[1], dropped


def parse_ledger(path: str) -> dict:
    facts = C.ledger_facts(path)
    led: dict = {"identity": {}, "summary": [], "skills": [], "roles": [], "projects": [],
                 "skipped": [], "dropped": []}
    for head, body in _blocks(facts):
        if head is None:
            continue
        key = _plain(head).lower()
        if key == "identity":
            # Contact lines come with or without a leading '- ' (ledger-from-cv writes them
            # bare); every other fact line, bullet or prose, is a summary fact, except a degree
            # line. Annotation lines, tables, 'interview only' and 'not confirmed' text are not
            # facts (_items) and never reach the summary.
            facts = []
            for line in body:
                m = re.match(r"^\s*(?:[-*]\s+)?([A-Za-z]+):\s*(.+?)\s*$", line)
                if m and m.group(1).lower() in IDENTITY_KEYS:
                    led["identity"][m.group(1).lower()] = _plain(m.group(2))
                    facts.append("")          # a contact line ends the item before it
                else:
                    facts.append(line)
            prose, bullets, dropped = _items(facts, identity=True)
            led["dropped"] += ["Identity: " + d for d in dropped]
            for item in prose + bullets:
                if DEGREE.match(item) and "education" not in led["identity"]:
                    led["identity"]["education"] = _plain(item)
                    continue
                for sent in SENTENCE.split(item):
                    s_ = _plain(sent).rstrip(" .;:,")
                    if re.search(r"[A-Za-z]", s_):
                        led["summary"].append(s_ + ".")
            continue
        if key == "skills":
            for line in body:
                m = re.match(r"^\s*[-*]\s+([^:\n]{1,40}):\s*(.+?)\s*$", line)
                if m:
                    led["skills"].append((_plain(m.group(1)), _plain(m.group(2))))
            continue
        if key in SKIP_HEADS or INTERVIEW_ONLY.search(head) or HEAD_NOT_CONFIRMED.search(head):
            led["skipped"].append(_plain(head))
            continue
        prose_raw, items_raw, dropped = _items(body)
        led["dropped"] += ["%s: %s" % (_plain(head), d) for d in dropped]
        prose = [p for p in (_plain(x) for x in prose_raw) if p]
        bullets = [b for b in (_plain(x) for x in items_raw) if b]
        rm = ROLE_HEAD.match(head)
        if rm:
            span = _plain(rm.group("span"))
            led["roles"].append({"employer": _plain(rm.group("emp")), "title": _plain(rm.group("title")),
                                 "span": span, "current": bool(re.search(r"present", span, re.I)),
                                 "desc": prose[0] if prose else "", "bullets": bullets})
            continue
        pm = PROJECT_HEAD.match(head)
        if pm and bullets:
            led["projects"].append({"name": _plain(pm.group("name")), "label": _plain(pm.group("label")),
                                    "bullets": bullets})
            continue
        led["skipped"].append(_plain(head))
    return led


# ------------------------------------------------------------------ structure -> HTML
def _nb(text: str) -> str:
    """HTML-escape, then wrap every hyphenated token in .nb (template invariant 5)."""
    esc = html.escape(text, quote=False)
    return re.sub(r"(?<![\w>])([A-Za-z0-9][\w.+#/]*(?:-[\w.+#/]+)+)",
                  r'<span class="nb">\1</span>', esc)


def _sentence(text: str) -> str:
    t = text.strip()
    return t if t.endswith((".", "!", "?")) else t + "."


def file_stem(name: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    parts = [re.sub(r"[^A-Za-z0-9]", "", w) for w in ascii_.split()]
    parts = [p[:1].upper() + p[1:] for p in parts if p]
    if not parts:
        raise BuildError("§2 ### Identity has no usable 'Name:' line; add it to the ledger first")
    return "_".join(parts) + "_Master"


def _contact(ident: dict) -> str:
    bits = []
    if ident.get("location"):
        bits.append(_nb(ident["location"]))
    if ident.get("email"):
        e = html.escape(ident["email"])
        bits.append(f'<a href="mailto:{e}">{e}</a>')
    if ident.get("phone"):
        bits.append(f'<span class="nb">{html.escape(ident["phone"])}</span>')
    for k in ("linkedin", "github"):
        if ident.get(k):
            v = html.escape(ident[k])
            href = v if v.startswith("http") else "https://" + v
            bits.append(f'<a href="{href}"><span class="nb">{v}</span></a>')
    return " | ".join(bits)


def _org(role: dict) -> str:
    desc = role["desc"].rstrip(" .")
    if desc.lower().startswith(role["employer"].lower() + " "):
        desc = desc[len(role["employer"]) + 1:]   # 'Acme builds robots' under the Acme name
    d = f'<span class="desc">: {_nb(desc)}</span>' if desc else ""
    return (f'<div class="org"><span class="name">{_nb(role["employer"])}</span>{d}</div>\n'
            f'<div class="role">{_nb(role["title"])} | {_nb(role["span"])}</div>\n<ul>\n'
            + "".join(f"  <li>{_nb(_sentence(b))}</li>\n" for b in role["bullets"]) + "</ul>\n")


def _prior(role: dict) -> str:
    body = " ".join(_sentence(b) for b in role["bullets"])
    return (f'<div class="prior"><span class="name">{_nb(role["employer"])}</span> '
            f'<span class="t">| {_nb(role["title"])} |</span> <span class="d">{_nb(role["span"])}</span></div>\n'
            + (f'<div class="pdesc">{_nb(body)}</div>\n' if body else ""))


def _project_entry(p: dict) -> str:
    body = " ".join(_sentence(b) for b in p["bullets"])
    return (f'<div class="prior"><span class="name">{_nb(p["name"])}</span> '
            f'<span class="t">| {_nb(p["label"][:1].upper() + p["label"][1:])}</span></div>\n'
            f'<div class="pdesc">{_nb(body)}</div>\n')


def _project_paragraph(projects: list[dict]) -> str:
    parts = []
    for p in projects:
        label = p["label"] if re.search(r"personal", p["label"], re.I) else "personal " + p["label"]
        parts.append(f"{p['name']} ({label}): " + " ".join(_sentence(b) for b in p["bullets"]))
    return f'<div class="pdesc">{_nb(" ".join(parts))}</div>\n'


def _skills(rows: list[tuple[str, str]], first_label: str | None) -> str:
    rows = list(rows)
    if first_label:
        key = first_label.lower().replace("&", "and")
        hit = next((r for r in rows if r[0].lower().replace("&", "and") == key), None)
        if hit:
            rows.remove(hit)
            rows.insert(0, (first_label, hit[1]))
    return ('<div class="skills">\n' + "".join(
        f'  <div class="row"><div class="k">{html.escape(k)}</div><div class="v">{_nb(v)}</div></div>\n'
        for k, v in rows) + "</div>\n")


def build_html(led: dict, layout: dict | None, template: str, letter: bool = False) -> tuple[str, dict]:
    ident = led["identity"]
    name = ident.get("name")
    if not name:
        raise BuildError("§2 ### Identity has no 'Name:' line; add it to the ledger first")
    if not led["roles"]:
        raise BuildError("§2 has no role heading ('### <Employer> — <Title> | <years>'); the "
                         "master needs at least one")
    current = [r for r in led["roles"] if r["current"]] or led["roles"][:1]
    prior = [r for r in led["roles"] if r not in current]
    title = current[0]["title"]
    todo: list[str] = []

    if layout:
        prefix = layout["prefix"]
        headline = prefix if title.lower() in prefix.lower() else f"{prefix} | {title}"
        todo.append("layout: §6 sets the AI-first layout; L1-L3 want one per-ad headline segment "
                    "and an AI term in summary sentence 1 and bullets 1-3. Meet them by choosing "
                    "and ordering §2 lines, never by writing new ones")
    else:
        headline = title
    tpl = open(template, encoding="utf-8").read()
    head = tpl.split("<body>", 1)[0]
    head = re.sub(r"<title>.*?</title>", lambda _m: f"<title>{html.escape(name)} - {html.escape(title)}</title>",
                  head, count=1, flags=re.S)
    if letter:
        head = re.sub(r"@page \{ size: A4;[^}]*\}", "@page { size: Letter; margin: 12mm 14mm 11mm 14mm; }",
                      head, count=1)
    if not led["summary"]:
        todo.append("summary: §2 ### Identity carries no prose line to summarise from; write the "
                    "summary from §2 lines before showing the page")

    sec: dict[str, str] = {}
    sec["summary"] = f'<p class="summary">{_nb(" ".join(led["summary"]))}</p>\n'
    edu = []
    if ident.get("education"):
        edu.append(f'<div class="meta"><span class="k">Education</span> {_nb(ident["education"])}</div>\n')
    if ident.get("languages"):
        edu.append(f'<div class="meta"><span class="k">Languages</span> {_nb(ident["languages"])}</div>\n')

    out = ["<body>\n\n<!-- cv-tailor master, built by scripts/master.py from ledger section 2. Every "
           "sentence is a section 2 line.\n     Keep the markup, the class names and the CSS; the "
           "invariants are in templates/master.html. -->\n\n",
           f"<h1>{html.escape(name.upper())}</h1>\n",
           f'<div class="headline">{_nb(headline)}</div>\n',
           f'<div class="contact">{_contact(ident)}</div>\n\n']
    sections: list[str] = []

    def add(heading: str, body: str) -> None:
        sections.append(heading)
        out.append(f"<h2>{html.escape(heading)}</h2>\n{body}\n")

    if layout:
        for item in layout["order"]:
            low = item.lower()
            if low == "summary":
                add(item, sec["summary"])
            elif item == layout["current"]:
                add(item, "".join(_org(r) for r in current))
            elif item == layout["projects"]:
                if led["projects"]:
                    add(item, _project_paragraph(led["projects"]))
            elif item == layout["earlier"]:
                if prior:
                    add(item, "".join(_prior(r) for r in prior))
            elif item == layout["skills"]:
                if led["skills"]:
                    add(item, _skills(led["skills"], layout["skills_label"]))
            elif "education" in low or "language" in low:
                if edu:
                    add(item, "".join(edu))
            else:
                todo.append(f"section {item!r} of §6's order has no §2 source the builder reads; "
                            f"add it by hand from §2 or leave it out")
    else:
        add("Summary", sec["summary"])
        add("Professional Experience", "".join(_org(r) for r in current) + "\n"
            + "".join(_prior(r) for r in prior))
        if led["projects"]:
            add("Projects", "".join(_project_entry(p) for p in led["projects"]))
        if led["skills"]:
            add("Technical Skills", _skills(led["skills"], None))
        if edu:
            add("Education & Languages", "".join(edu))
    out.append("</body>\n</html>\n")
    page = head + "".join(out)
    non_ascii = sorted({ch for ch in page.split("<body>", 1)[1] if ord(ch) > 127})
    if non_ascii:
        todo.append("non-ASCII characters on the page (ats.py A7): " + " ".join(non_ascii))
    info = {"layout": "ai-first" if layout else "classic", "sections": sections,
            "roles": [f"{r['employer']} | {r['title']} | {r['span']}" for r in led["roles"]],
            "projects": [p["name"] for p in led["projects"]], "skipped": led["skipped"],
            "dropped": led.get("dropped", []), "todo": todo}
    return page, info


# ------------------------------------------------------------------ commands
def _atomic(path: str, data: bytes, private: bool = False) -> None:
    """Atomic write. ``private`` (the staging copy, which holds the user's CV facts): a folder
    created here is 0700. The file is 0600 either way (mkstemp's mode)."""
    d = os.path.dirname(path)
    if private:
        try:
            cvconfig.private_dir(d)               # created 0700; an existing one must be yours
        except ValueError as e:
            raise BuildError("the staging folder %s" % e if str(e).startswith(d) else
                             "the staging folder %s: %s" % (d, e))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".master.", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def build(dir_: str, ledger: str | None = None, cvs: str | None = None,
          template: str = TEMPLATE, letter: bool = False) -> dict:
    lp = cvconfig.ledger_path(ledger)
    if not os.path.isfile(lp):
        raise BuildError(cvconfig.ledger_missing_message(lp, ledger))
    led = parse_ledger(lp)
    layout = C.layout_policy(lp)
    page, info = build_html(led, layout, template, letter)
    stem = file_stem(led["identity"]["name"])
    path = os.path.join(os.path.abspath(dir_), stem + ".html")
    data = page.encode("utf-8")
    _atomic(path, data, private=True)
    target = os.path.join(cvconfig.cv_dir(cvs), "source", stem + ".html")
    src = os.path.join(cvconfig.config_dir(), "cv-source", "cv.txt")
    return dict(path=path, sha12=sha12(data), file=stem + ".html", target=target,
                target_exists=os.path.exists(target), ledger=lp,
                cv_source=src if os.path.isfile(src) else None, **info)


def left_out_report(res: dict) -> str:
    """The §2 lines build left off the page, one per line, for the user to see beside the page
    (SKILL.md Setup step 3): a true fact the filter misread is caught here, never lost silently."""
    rows = ["  heading skipped: " + h for h in res.get("skipped", [])
            if _plain(h).lower() not in SKIP_HEADS]
    rows += ["  line dropped: " + d for d in res.get("dropped", [])]
    if not rows:
        return "LEFT OFF THE PAGE: nothing (every §2 fact line is on it)"
    return ("LEFT OFF THE PAGE: %d §2 item(s) not copied (annotations, interview-only, not-confirmed "
            "or unreadable). Show this list to the user with the page; a real fact here goes back "
            "on the page by hand, from its §2 line:\n" % len(rows)) + "\n".join(rows)


def save(dir_: str, approve: str, cvs: str | None = None, replace: bool = False) -> dict:
    staged = sorted(f for f in os.listdir(dir_) if f.endswith("_Master.html"))
    if len(staged) != 1:
        raise SaveError("M03", "expected one staged *_Master.html in %s, found %d" % (dir_, len(staged)))
    src = os.path.join(dir_, staged[0])
    data = open(src, "rb").read()
    digest = sha12(data)
    if digest != approve:
        raise SaveError("M01", "the staged page is not the one approved (%s): run `master.py text "
                        "%s` again, show that output, ask again, and approve with the sha12 it "
                        "prints last" % (approve, src))
    target = os.path.join(cvconfig.cv_dir(cvs), "source", staged[0])
    backup = None
    if os.path.exists(target):
        if not replace:
            raise SaveError("M02", "a master already exists at %s: pass --replace only after the "
                            "user says to replace it" % target)
        backup = "%s.bak-%s" % (target, datetime.datetime.now().strftime("%Y%m%d%H%M%S"))
        shutil.copy2(target, backup)
    _atomic(target, data)
    return {"saved": target, "backup": backup, "sha12": digest}


def page_text(path: str, data: bytes | None = None) -> str:
    raw = (data if data is not None else open(path, "rb").read()).decode("utf-8")
    body = raw.split("<body>", 1)[-1]
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    body = body.replace('</div><div class="v">', ": ")
    body = re.sub(r"</(div|p|li|h1|h2|ul)>", "\n", body)
    body = re.sub(r"<li>", "- ", body)
    body = re.sub(r"<[^>]+>", "", body)
    lines = [C.fold(html.unescape(l)) for l in body.split("\n")]
    return "\n".join(l for l in lines if l)


def main() -> int:
    ap = argparse.ArgumentParser(prog="master.py", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--dir", required=True, help="absolute staging directory")
    b.add_argument("--ledger", "--playbook", dest="ledger")
    b.add_argument("--cvs")
    b.add_argument("--template", default=TEMPLATE)
    b.add_argument("--letter", action="store_true", help="US Letter instead of A4")
    t = sub.add_parser("text")
    t.add_argument("page")
    s = sub.add_parser("save")
    s.add_argument("--dir", required=True)
    s.add_argument("--approve", required=True)
    s.add_argument("--cvs")
    s.add_argument("--replace", action="store_true")
    a = ap.parse_args()
    try:
        if a.cmd == "build":
            if not os.path.isabs(a.dir):
                ap.error("--dir must be an absolute path")
            res = build(a.dir, a.ledger, a.cvs, a.template, a.letter)
            print(json.dumps(res, indent=2))
            print(left_out_report(res), file=sys.stderr)
        elif a.cmd == "text":
            # One read: the digest is of the very bytes the text shown was made from.
            data = open(C.require_abs(a.page, "page"), "rb").read()
            print(page_text(a.page, data))
            print("sha12: %s" % sha12(data))
        else:
            print(json.dumps(save(a.dir, a.approve, a.cvs, a.replace)))
    except SaveError as e:
        print("master.py: %s" % e, file=sys.stderr)
        return 1
    except (BuildError, C.LedgerError) as e:
        print("master.py: %s" % e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
