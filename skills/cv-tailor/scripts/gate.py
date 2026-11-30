#!/usr/bin/env python3
"""gate.py - the nine §9 rules plus the extended measures, on one CV source page.

The nine rules are the playbook's. Every measure after them was invented mid-run because a
document passed all nine and was still wrong; each one is here because it caught a real draft:

  E1  extended R6   the summary measured against each PRIOR-ROLE paragraph and the current
                    role's org line, not only the bullets. When a CV inverts and the evidence
                    moves into the prior roles, a summary that restates them is the same failure
                    outside R6's window. One draft read 21% on R6 and 41% on this; the master's
                    summary once restated its own org line word for word.
  E2  R4'           R4 recomputed WITHOUT the two shortest bullets. Nine bullets in a 22-30 band
                    plus two 7-word stubs passes R4 and fails the instruction behind it: the
                    variance was bought by amputation, not by writing unevenly.
  E3  headline tech The count of named technologies in the headline. A headline that passes R1 by
                    swapping a pipe for a comma while listing the ad's stack back is still a
                    mirror.
  E4  printed lines Lines per bullet measured on the RENDERED PDF. The HTML cannot answer it.
  E5/E6/E9          the printed silhouette: nine equal two-line bullets in a row, no one-line
                    bullet, a project block that runs on. R4 counts words; a reader sees lines.
  E7/E8             restatement the overlap rules do not look at: a phrase the summary repeats
                    from bullets 1-3, a skills item that is a bullet phrase rather than a name.

And the shape rules that came out of a review of real tailored CVs, each from a measured template:

  R8b R9b R10       opening verbs folded to a lemma (adjacent bullets, prior roles), and the
                    ", owning ..." participle tail that opened most current-role blocks
  Q1 Q1b Q2 M1      the padding register: "from design through ...", qualifier stacks, and the
                    median bullet length beside the master's
  N1                every figure on the page must be one ledger §2 confirms
  B1-B4             ledger strings: bans (scoped per block), conditional bans, register-word
                    caps, and §2 Permitted strings pasted whole

And the optional AI-first layout of ledger §6, read from the ledger at runtime - the prefix, the
headings and the skills label are never written here; a ledger whose §6 sets none SKIPs them:

  L1-L7             the positioning line's fixed prefix and one per-ad segment, AI in summary
                    sentence 1 and in one of bullets 1-3, the one projects section (placed,
                    one paragraph with no per-project entry,
                    labelled personal, never dated to Present, its heading and the paragraph
                    on page 1), the current role alone under its heading with every prior role
                    under the prior-role heading, the first skills row's label and backing, and
                    every role line carrying a title §2 records and never the prefix's
                    positioning words. --legacy-layout skips them for a source laid out before
                    the ledger adopted the layout.
  L8                the projects paragraph's technology-like tokens that the master's paragraph
                    lacks (WARN, never FAIL): the layout's rule is that the paragraph names technologies
                    only, in the master's form, so a token the master lacks is a new
                    ledger-backed fact or a drift to catch, and the note names each one.

And the bullet-order rule, read from the ledger at runtime:

  O1                ledger §3's Adjacency bans table: two true bullets whose placement implies a
                    false third (a contribution bullet directly under the team-lead bullet reads
                    as leading that project's team). The order rules used to be hand-copied into each
                    map and shipped broken when a copy missed one; each row now carries its two
                    regular expressions, its Where (adjacent bullets, same bullet, adjacent or
                    same), its false third claim, its ceiling and its source. A floor: the
                    validators still read every pair.

Four measurement bugs are fixed here once rather than re-derived per agent. See cvlib's module
docstring; the shortest version is: comments stripped before every count, the overlap denominator
is the bullet, the semicolon test carries \\s*, and nothing trusts a reported number.

Run --self-test before trusting a CLEAN result. A banned-term scanner that silently matches
nothing reports CLEAN, and that is indistinguishable from a page with nothing wrong.
"""

from __future__ import annotations

import argparse
from html import escape as html_escape
import os
import re
import statistics
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cvlib as C  # noqa: E402

# Thresholds. The nine are the playbook's §9 table. The extended ones were calibrated against the
# runs that produced them and are stated here so a drafter cannot quietly move one. Every FAIL
# threshold below passes the untailored master (run_tests pins it).
T = {
    "R1": 2,        # headline segments, at most
    "R2": 12,       # <strong>/<b> runs in the document, at most
    "R3": 0,        # <strong>/<b> runs inside the summary, exactly
    "R4": 5.0,      # bullet-length population sd, at least
    "R5": 95,       # summary words, at most
    "R6": 35.0,     # summary/bullet content-word overlap %, strictly under
    "R7": 0,        # serial commas, exactly
    "R8": 2,        # bullets sharing an opening-verb lemma, at most
    "R8b": 0,       # adjacent bullet pairs sharing a lemma (WARN).
    "R9": 3,        # prior-role lines on the same two-clause template, at most
    "R9b": 2,       # prior-role descriptions sharing an opening lemma, at most.
    "R10": 2,       # participle tails in the current role, at most - and none in bullet 1
    "Q1": 0,        # "from design through/to" in current-role bullets
    "Q1b": 0,       # any other "from X through/to Y" in current-role bullets (WARN)
    "Q2": 2,        # qualifier nouns in one bullet, at most (WARN above; the note says when
                    # one §2 line states the same stack, stack_in_ledger)
    "E1": 35.0,     # summary/prior-role and summary/org-line overlap %, strictly under
    "E2": 4.5,      # R4' split point. Observed on real drafts: amputated ones near 3, good
                    # ones near 5. Comparative, never a bar to climb.
    "E3": 1,        # named technologies in the headline, at most
    "E4": 2,        # printed lines per bullet, at most
    "E5": 5,        # longest run of bullets with equal printed lines, at most.
    "E6": 3,        # one-line bullets, at least.
    "E7": 0,        # 3-content-word phrases the summary shares with bullets 1-3 (WARN)
    "E8": 0,        # skills items of 3+ words that appear verbatim in a bullet (WARN)
    "E9": 5,        # printed lines of the longest project paragraph, at most (WARN). With one
                    # Personal Project paragraph this is the old whole-block count; the AI-first
                    # layout's several entries are each held to it, not summed.
    "N1": 0,        # figures that appear nowhere in ledger §2
    "B3": {         # register words on the whole page, at most each (WARN). A hand-written CV
                    # rarely needs more than one of each.
        "spanning": 1, "across": 4, "worldwide / deployed globally": 1, "in practice": 1,
        "reliability envelope": 1,
    },
}

# R10. A comma then an -ing word is a participle tail (", owning ...", ", enabling ...") unless
# the -ing word is a noun the stack itself uses.
R10_NOUNS = {
    "including", "monitoring", "alerting", "engineering", "testing", "logging", "tooling",
    "onboarding", "streaming", "pricing", "networking", "caching", "pinning", "gating",
}
# An -ing word that opens a series (", tracing, ...") or follows a one-word item before its
# 'and'/'or' (", tracing, profiling and alerting") is a noun list, not a tail. The main clause
# before ", owning and operating X" is no list item, so that one is still a tail.
TAIL = re.compile(r",\s+([a-z]+ing)\b")
SERIES_NEXT = re.compile(r"\s*,")
COORD_NEXT = re.compile(r"\s+(?:and|or)\b")
# Q1 FAILs only the exact construction the §9 example taught every drafter to paste. Q1b WARNs on
# the generic form, because "from sprint planning to retro" is a confirmed Scrum fact.
FROM_DESIGN = re.compile(r"\bfrom design (?:through|to)\b", re.I)
FROM_TO = re.compile(r"\bfrom\s+[\w/+.-]+(?:\s+[\w/+.-]+){0,2}?\s+(?:through|to)\s+[\w/+.-]+", re.I)
QUALIFIER_NOUNS = ("readiness", "stability", "maintainability", "reliability", "performance",
                   "scalability", "quality")
B3_TERMS = {
    "spanning": ["spanning"], "across": ["across"],
    "worldwide / deployed globally": ["worldwide", "deployed globally"],
    "in practice": ["in practice"], "reliability envelope": ["reliability envelope"],
}
# L4: the label the projects paragraph carries; L5 fails an entry whose title line carries it
# anywhere else. L7's positioning words are never written here: positioning() reads them from
# §6's prefix at runtime.
ENTRY_LABEL = re.compile(r"\bpersonal\b|\blearning[-\s]+project\b", re.I)
PRESENT = re.compile(r"\bpresent\b", re.I)
LAYOUT_TARGETS = (
    ("L1", "positioning prefix + one segment", "prefix + 1"),
    ("L2", "AI term in summary sentence 1", ">= 1"),
    ("L3", "AI term in bullets 1-3", ">= 1 bullet"),
    ("L4", "projects section placed, p1", "1 paragraph, personal"),
    ("L5", "current role alone; priors earlier", "== 0"),
    ("L6", "first skills row, backed", "label; 0 unbacked"),
    ("L7", "role titles held, no positioning", "== 0"),
    ("L8", "paragraph tokens the master lacks", "== 0 (warn)"),
)
LAYOUT_IDS = tuple((rid, nm) for rid, nm, _ in LAYOUT_TARGETS)
# L8's tokens: a word, a dotted or hyphenated name, an acronym with '/', '+' or '#'.
TECH_TOKEN = re.compile(r"[A-Za-z0-9][\w.+#/-]*")


# ---------------------------------------------------------------------------
# Rule helpers - small and pure, so --self-test and run_tests can call each one directly
# ---------------------------------------------------------------------------


def participle_tails(bullets: list[str]) -> list[tuple[int, str]]:
    """(bullet number, word) for every ', <verb>ing' tail outside R10_NOUNS and noun lists."""
    out = []
    for i, b in enumerate(bullets):
        for m in TAIL.finditer(b):
            if m.group(1) in R10_NOUNS or SERIES_NEXT.match(b, m.end()):
                continue
            prev = b[:m.start()].rsplit(",", 1)
            if COORD_NEXT.match(b, m.end()) and len(prev) == 2 and len(prev[1].split()) == 1:
                continue
            out.append((i + 1, m.group(1)))
    return out


def from_to(bullets: list[str]) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """(Q1 hits, Q1b hits), each (bullet number, matched text). A Q1 hit is not repeated in Q1b."""
    q1 = [(i + 1, m.group(0)) for i, b in enumerate(bullets) for m in FROM_DESIGN.finditer(b)]
    q1b = [(i + 1, m.group(0).rstrip(".")) for i, b in enumerate(bullets)
           for m in FROM_TO.finditer(b) if not FROM_DESIGN.search(m.group(0))]
    return q1, q1b


def qualifier_stacks(bullets: list[str]) -> list[tuple[int, list[str]]]:
    out = []
    for i, b in enumerate(bullets):
        found = [w for w in QUALIFIER_NOUNS if re.search(rf"\b{w}\b", b, re.I)]
        if len(found) > T["Q2"]:
            out.append((i + 1, found))
    return out


def stack_in_ledger(nouns: list[str], bullet: str, facts: str | None) -> bool:
    """Does one line of ledger §2 carry these qualifier nouns in the order the bullet stacks
    them? Q2 stays a WARN either way; its note says when the stack is the ledger's own wording
    ('scalability, reliability and day-to-day quality of the billing stack', §2) rather than a
    drafter's padding, so a reader does not go looking for a rewrite the ledger forbids."""
    if not facts:
        return False
    order = sorted(nouns, key=lambda w: re.search(rf"\b{w}\b", bullet, re.I).start())
    pat = re.compile(r"\b" + r"\b.*?\b".join(re.escape(w) for w in order) + r"\b", re.I)
    return any(pat.search(line) for line in facts.splitlines())


def lemma_groups(words: list[str]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for w in words:
        groups.setdefault(C.lemma(w), []).append(w)
    return groups


def adjacent_lemmas(words: list[str]) -> list[tuple[int, int, str]]:
    lem = [C.lemma(w) for w in words]
    return [(i + 1, i + 2, lem[i]) for i in range(len(lem) - 1) if lem[i] == lem[i + 1]]


def longest_equal_run(pl: list[int]) -> int:
    best = cur = 0
    prev = None
    for v in pl:
        cur = cur + 1 if (v == prev and v > 0) else 1
        prev = v
        best = max(best, cur)
    return best


def _content_runs(text: str) -> list[list[tuple[str, str]]]:
    """Per clause, the content words in order as (stem, surface). Clauses break at . ; : ! ?
    and brackets, never at a comma, so 'frontend, backend and infrastructure' is one run."""
    out = []
    for seg in re.split(r"[.;:!?()\[\]]", text):
        toks = [t.strip(".,;:'’\"") for t in C.TOKEN.findall(seg.lower())]
        out.append([(C.stem(t), t) for t in toks
                    if len(t) >= C.CONTENT_MINLEN and t not in C.STOPWORDS])
    return out


def repeated_phrases(summary: str, units: list[str], n: int = 3) -> list[tuple[int, str]]:
    """Phrases of n content words (function words between them allowed) that the summary shares
    with one of the units, as (unit number, the summary's wording)."""
    def grams(text):
        g: dict[tuple, str] = {}
        for run in _content_runs(text):
            for i in range(len(run) - n + 1):
                g.setdefault(tuple(s for s, _ in run[i:i + n]), " ".join(t for _, t in run[i:i + n]))
        return g
    sg, out = grams(summary), []
    for k, u in enumerate(units):
        for key in sorted(sg.keys() & grams(u).keys()):
            out.append((k + 1, sg[key]))
    return out


def skills_restated(s: C.Source) -> list[tuple[int, str]]:
    """Skills items of 3+ words that a current-role bullet carries verbatim, names excluded."""
    lex = {t.lower() for t in s.tech_lexicon()}
    items: list[str] = []
    for _, value in s.skill_rows:
        for it in re.split(r",|·|•", value.replace("(", ", ").replace(")", ", ")):
            it = C.fold(it).strip(" .&")
            if len(it.split()) >= 3 and it.lower() not in lex and it not in items:
                items.append(it)
    hits = []
    for it in items:
        for k, b in enumerate(s.bullets):
            if C.term_regex(it).search(b):
                hits.append((k + 1, it))
                break
    return hits


def _sentence(text: str, a: int, b: int) -> str:
    """The clause around text[a:b], cut at a full stop or semicolon, at most ~120 characters."""
    s = max(text.rfind(". ", 0, a), text.rfind("; ", 0, a), a - 70)
    e = min([x for x in (text.find(". ", b), text.find("; ", b)) if x >= 0] + [b + 70, len(text)])
    return ("..." if s == a - 70 and s > 0 else "") + text[max(s, 0):e].lstrip(".; ").strip()


def number_findings(s: C.Source, numbers: dict) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(figures §2 never states, figures §2 states outside its Permitted numbers), each as
    (surface, the clause around it). A figure is its value AND its unit (C.figure_unit): §2's
    `12+ years` does not license "12 senior engineers" or "a team of 12", and "under 30 words"
    does not license "30 services". A figure with no unit ("ten of them") is compared by value
    alone. Date
    ranges, versions (SAML 2.0, or a whole number after a technology the skills rows name:
    PostgreSQL 16) and number-carrying names the skills rows list (Route 53) are skipped."""
    text = s.body_text
    dates = [(m.start(), m.end()) for m in C.DATE_SEP.finditer(text)]
    span_years = set()
    for d in re.findall(r'<span class="d"[^>]*>(.*?)</span>', s.src, re.S):
        span_years |= set(re.findall(r"(?:19|20)\d{2}", C.strip_tags(d)))
    lex = {t.lower() for t in s.tech_lexicon()}
    pu, au = numbers.get("permitted_units"), numbers.get("allow_units")
    fails, warns = [], []
    for val, unit, a, b, surf in C.figures(text):
        if any(x <= a < y for x, y in dates):
            continue
        # "any one feature", "each one costed": a pronoun, not a count.
        if surf.lower() == "one" and re.search(r"\b(?:any|each|every|no)\s+$", text[max(0, a - 8):a], re.I):
            continue
        prev = re.search(r"([A-Za-z][\w.+#/-]*)\s*$", text[max(0, a - 40):a])
        prev_tok = prev.group(1) if prev else ""
        version = re.fullmatch(r"\d+(?:\.\d+)*", val) and not re.search(r"[%+$x]", surf, re.I)
        if version and (("." in val and prev_tok[:1].isupper()) or prev_tok.lower() in lex):
            continue
        if prev_tok and f"{prev_tok} {surf}".lower() in lex:
            continue
        if pu is None or not unit:
            if val in numbers["permitted"]:
                continue
            known = val in numbers["allow"]
        else:
            if unit in pu.get(val, ()):
                continue
            known = unit in au.get(val, ())
        hit = (surf, _sentence(text, a, b))
        (warns if (known or val in span_years) else fails).append(hit)
    return fails, warns


# ---------------------------------------------------------------------------
# The AI-first layout, ledger §6 (L1-L7). Every heading, the prefix and the skills label come
# from C.layout_policy(); nothing about the candidate is written here.
# ---------------------------------------------------------------------------


def _same_head(a: str, b: str) -> bool:
    return C.fold(a).lower() == C.fold(b).lower()


def _section_index(s: C.Source, heading: str) -> int | None:
    return next((k for k, sec in enumerate(s.sections) if _same_head(sec[0], heading)), None)


def _prior_name(inner_html: str) -> str:
    nm = re.search(r'<span class="name"[^>]*>(.*?)</span>', inner_html, re.S)
    return C.fold(C.strip_tags(nm.group(1) if nm else inner_html))[:48]


def skill_tokens(value: str) -> list[str]:
    """A skills value split at the commas outside parentheses: 'A (x, y), B' -> 'A (x, y)', 'B'."""
    depth, cur, out = 0, "", []
    for ch in value:
        depth = max(0, depth + {"(": 1, ")": -1}.get(ch, 0))
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return [t for t in (C.fold(x).strip(" .;") for x in out) if t]


def name_shaped(word: str) -> bool:
    """L6's name shape: an acronym (two or more capitals, an optional plural s: LLM, SDK, APIs),
    a word with an inner capital (LangGraph, FastMCP, OpenAI, iOS), or a word carrying a digit,
    dot, slash, plus or hash (Node.js, S3, CI/CD, C#). A word that is only capitalised
    (Claude, Production, Enterprise) is not name-shaped: it is an ordinary capitalised word."""
    return bool(re.fullmatch(r"[A-Z]{2,}s?", word) or re.search(r"(?<=.)[A-Z]", word)
                or re.search(r"[0-9./+#]", word))


def name_runs(head: str) -> list[str]:
    """L6 rule 3's phrases: each maximal run of adjacent capitalised or name-shaped words in a
    skills token's head, joined by single spaces. A hyphenated word that is name-shaped as a
    whole stays whole ('LLM-as-judge', 'MCP-based'), so 'LLM-powered search' needs that phrase
    and is never backed by a page that names only LLM; any other hyphenated word is read part
    by part ('Widget-powered' gives Widget). Any lowercase ordinary word, or a piece with no
    letter or digit ('&'), ends a run:
      'Claude Agent SDK'          -> ['Claude Agent SDK']
      'Production LLM systems'    -> ['Production LLM']
      'Claude Code agent skills'  -> ['Claude Code']
      'LLM-as-judge evals'        -> ['LLM-as-judge']
      'order sync between ERPs and partner APIs' -> ['ERPs', 'APIs']
      'agentic workflows'         -> []"""
    runs: list[list[str]] = []
    cur: list[str] = []

    def end() -> None:
        if cur:
            runs.append(cur[:])
            cur.clear()

    for piece in head.split():
        piece = piece.strip(".,;:()[]{}\"'“”‘’")
        if not re.search(r"[A-Za-z0-9]", piece):
            end()
            continue
        whole = piece.strip(".,;:'’\"")
        parts = [whole] if name_shaped(whole) else re.split(r"[-‐‑]+", piece)
        for part in (x.strip(".,;:'’\"") for x in parts):
            if part and (part[0].isupper() or name_shaped(part)):
                cur.append(part)
            else:
                end()
    end()
    return [" ".join(r) for r in runs]


# L6's evidence keeps each block (a bullet, a paragraph, a title line) apart with this mark, so a
# phrase never matches across two blocks and the first word of a block reads as a sentence start.
_SEG = "¶"
_BLOCK_TAG = re.compile(r"</?(?:p|li|ul|ol|div|h[1-6]|br|table|tr|td|th|section|header|footer)\b"
                        r"[^>]*>", re.I)


def _appears(term: str, text: str) -> bool:
    """The B1 matcher: word-boundary safe, '-' == ' ', singular and plural folded, case folded
    except that a short capitalised term (four characters or fewer, C.ban_flags) is case-exact,
    so 'Go' is never backed by 'go live' nor 'RAG' by 'rag'."""
    return bool(C.term_regex(term, C.ban_flags(term), singular=True,
                             hyphen_space=True).search(text))


def _run_appears(run: str, text: str) -> bool:
    """One name run, matched as a phrase. An acronym plural is matched as its singular, whose
    plural tail _appears() allows anyway: 'APIs' is backed by 'API' and 'LLMs' by 'LLM' (the
    matcher's own singular rule skips a word ending in 'is', so 'APIs' needs this)."""
    return _appears(" ".join(w[:-1] if re.fullmatch(r"[A-Z]{2,}s", w) else w
                             for w in run.split()), text)


def capitalised_mid_sentence(word: str, text: str) -> bool:
    """Does ``word`` appear in ``text`` capitalised as written, somewhere other than at a
    sentence start? A sentence starts at the start of a block (_SEG), after '.', '!' or '?',
    and after a title line's '|'; an opening bracket or quote before the word is skipped, so
    '(Claude Code' is mid-sentence and '. (Production' is not."""
    for m in C.term_regex(word, 0, singular=True).finditer(text):
        before = text[:m.start()].rstrip().rstrip("\"'“‘([{").rstrip()
        if before and before[-1] not in ".!?|" + _SEG:
            return True
    return False


def token_backing(token: str, text: str) -> str | None:
    """How one first-row skills token is backed by ``text`` (backing_text), or None.

    The exact rule, in order; the first that holds backs the token:
      1  'token'  the token itself appears.
      2  'head'   its head appears: the token with every parenthetical removed
                  ('Widget API (batching, retries)' -> 'Widget API').
      3  'names'  every name run of the head (name_runs) appears as one phrase: 'Claude Code
                  agent skills' is backed by 'Claude Code', 'LLM-as-judge evals' by
                  'LLM-as-judge', 'order sync between ERPs and partner APIs' by
                  'LLMs' and 'APIs'. 'Claude API', 'Claude Agent SDK', 'Production LLM systems'
                  and 'LLM-powered search' need those very phrases: a page naming Claude Code
                  and APIs, or production-critical work and LLM tooling, does not back them. A
                  run that is one ordinary capitalised word (not name_shaped: the runs of
                  'Enterprise platforms' and of 'Production & Enterprise platforms') never backs
                  unless that word appears capitalised somewhere other than at a sentence start
                  (capitalised_mid_sentence), which a proper name does and a common word does not.
    A head with no run ('agentic workflows', 'prompt engineering') is backed by 1 or 2 only.
    Every match uses _appears(). Backing never needs a bullet to carry the token word for word,
    so a correct page passes L6 without tripping E8 (a 3+-word skills item restated in a
    current-role bullet).
    """
    if _appears(token, text):
        return "token"
    head = token
    while re.search(r"\([^()]*\)", head):
        head = re.sub(r"\([^()]*\)", " ", head)
    head = C.fold(head).strip(" .;")
    if head and head != token and _appears(head, text):
        return "head"
    runs = name_runs(head or token)
    if not runs:
        return None
    if any(" " not in r and not name_shaped(r) and not capitalised_mid_sentence(r, text)
           for r in runs):
        return None
    if all(_run_appears(r, text) for r in runs):
        return "names: " + ", ".join(runs)
    return None


def backing_text(s: C.Source, pol: dict) -> str:
    """L6's evidence: the page body above the skills heading (above the first skills row when the
    page lacks that heading) without the name, the positioning line and the section headings,
    so the summary, the roles and the project entries back a token and a headline does not.
    Each block's text is kept apart by _SEG (see token_backing)."""
    body = s.body_html
    cut = next((a for h, a, _, _ in C.h2_sections(body) if _same_head(h, pol["skills"])), None)
    if cut is None:
        r = re.search(r'<div class="row"', body)
        cut = r.start() if r else len(body)
    html = body[:cut]
    html = re.sub(r"<h1\b.*?</h1\s*>", " ", html, flags=re.S | re.I)
    html = re.sub(r'<div class="headline"[^>]*>.*?</div>', " ", html, flags=re.S)
    html = re.sub(r"<h2[^>]*>.*?</h2>", " ", html, flags=re.S)
    blocks = (C.fold(x) for x in C.strip_tags(_BLOCK_TAG.sub("\x00", html)).split("\x00"))
    return f" {_SEG} ".join(b for b in blocks if b)


def _span_t(html: str) -> str | None:
    """The inner HTML of the first span.t in ``html``, read to its own closing tag, so a span
    nested in it (a no-break span.nb) neither ends it nor hides the text after it. None when
    there is no span.t."""
    m = re.search(r'<span class="t"[^>]*>', html)
    if not m:
        return None
    depth = 1
    for t in re.finditer(r"<(/?)span\b[^>]*>", html[m.end():]):
        depth += -1 if t.group(1) else 1
        if not depth:
            return html[m.end():m.end() + t.start()]
    return html[m.end():]


def title_line(e: C.Entry) -> str:
    """A project entry's title line as L4's page-1 check reads it: its name, then its label
    (span.t, which opens with '|'), without any year in span.d: 'Widget Copilot | Personal
    learning project'. The whole div.prior text (Entry.title) when either part is missing."""
    t = _span_t(e.html.split("</div>", 1)[0])
    lab = C.fold(C.strip_tags(t)).strip() if t is not None else ""
    return f"{e.name} {lab}" if e.name and lab else e.title


def project_paragraphs(s: C.Source, heading: str) -> list[str]:
    """The div.pdesc texts of the first section whose heading is ``heading``, in page order: the
    one paragraph L4 wants, or the entries' paragraphs on a page that still has entries."""
    for h, _, b, e in s.sections:
        if C.fold(h).lower() == C.fold(heading).lower():
            return [C.fold(C.strip_tags(x)) for x in re.findall(C._PDESC, s.src[b:e], re.S)]
    return []


def opening(text: str, words: int = 6) -> str:
    """The first words of the projects paragraph: what L4's page-1 check looks for."""
    return " ".join(text.split()[:words])


def para_tokens(text: str) -> list[str]:
    """L8's technology-like tokens of a paragraph, in page order, each once (by cvlib.stem, so
    'APIs' and 'API' are one): a capitalised word, an acronym, a token carrying a digit, a
    hyphen compound ('tool-use', 'LLM-as-judge'), a dotted name ('claude.ai', 'Node.js') or one
    with '/', '+' or '#'. Not a token: a stop word, plain lower-case prose ('personal',
    'servers', and a lower-case name such as 'pgvector'), and the first word of a sentence when
    it is only capitalised ('Built', 'Also'), which grammar capitalises, not a product name."""
    out: list[str] = []
    seen: set[str] = set()
    for m in TECH_TOKEN.finditer(text):
        tok = m.group(0).rstrip(".,;:")
        if not tok or tok.lower() in C.STOPWORDS:
            continue
        if not re.search(r"[A-Z].*[A-Z]|[a-z][A-Z]|\d|[-.+#/]", tok):
            if not tok[0].isupper():
                continue
            before = text[:m.start()].rstrip().rstrip("\"'“‘([{")
            if not before or before[-1] in ".!?;:":
                continue
        key = _token_key(tok)
        if key not in seen:
            seen.add(key)
            out.append(tok)
    return out


def _token_key(tok: str) -> str:
    """L8's comparison key: cvlib.stem, after an acronym's plural s comes off ('APIs' -> 'api';
    stem alone keeps it, since it reads the 'is' tail of 'apis' as a singular)."""
    return C.stem(tok[:-1] if re.fullmatch(r"[A-Z]{2,}s", tok) else tok)


def extra_tokens(page_para: str, master_para: str) -> list[str]:
    """L8: the page paragraph's tokens (para_tokens) whose key the master's paragraph lacks."""
    have = {_token_key(t) for t in para_tokens(master_para)}
    return [t for t in para_tokens(page_para) if _token_key(t) not in have]


def page1_misses(lines: list[dict], heading: str, title: str) -> str:
    """L4's rendered half, '' when it holds. In the page-1 lines of the render: the line
    holding the projects heading (compared without whitespace or case, because the CSS
    uppercases it), then a LATER page-1 line that starts with ``title``: the paragraph's opening
    words (opening()), or an entry's title line (title_line()) for a page that has entries.
    Whitespace-tolerant, so words wrapped onto the next printed line still start there. The
    same words anywhere else on page 1, in the summary say, do not count, and only the start
    needs page 1: the rest may run onto page 2."""
    sq = lambda t: re.sub(r"\s+", "", t).lower()  # noqa: E731
    p1 = [sq(ln.get("text", "")) for ln in lines if ln.get("page") == 1]
    at = next((k for k, t in enumerate(p1) if t == sq(heading)), None)
    if at is None:
        return f"the {heading!r} heading is not on page 1 of the render"
    want, rest = sq(title), p1[at + 1:]
    if not want or not any("".join(rest[k:]).startswith(want) for k in range(len(rest))):
        return (f"no page-1 line after the {heading!r} heading starts with {title!r}; the same "
                f"words elsewhere on page 1 do not count")
    return ""


def positioning(prefix: str, held: set[str] | None = None) -> list[str]:
    """L7's positioning words: each piece of §6's prefix, split at ' & ' and ' and ', that is
    not a title §2 records (C.title_key against ``held``). 'X Y & Own Title' gives ['X Y'];
    a prefix that is only a held title gives none, so a title the candidate holds is never policed as
    positioning. Read at runtime, never written here."""
    parts = (p.strip() for p in re.split(r"\s+(?:&amp;|&|and)\s+", prefix, flags=re.I))
    return [p for p in parts if p and C.title_key(p) not in (held or set())]


def positioning_regex(words: list[str]) -> re.Pattern | None:
    """Any of the positioning words in any case, with a hyphen, a space or nothing between
    them, and as the start of a longer word: for 'AI Engineer' that is AI-Engineer, AIEngineer,
    ai engineer and AI Engineering. None when they hold no letter or digit."""
    alts = [r"[\s\-‐‑‒–—]*".join(map(re.escape, toks))
            for toks in (re.findall(r"[A-Za-z0-9]+", w) for w in words) if toks]
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(alts) + ")", re.I) if alts else None


def role_lines(s: C.Source, pol: dict) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]]]:
    """L7's two populations. Role lines, each (who, line, title): every div.role, its title
    the text before its first '|'; and the span.t of every div.prior under the current-role or
    the prior-role heading, its title the first non-empty '|' piece. A div.prior there with no
    span.t has no title and fails closed, as an empty one does. Project labels, each (entry
    name, label): the span.t of every div.prior under a projects heading."""
    roles: list[tuple[str, str, str]] = []
    for x in re.findall(r'<div class="role"[^>]*>(.*?)</div>', s.src, re.S):
        line = C.fold(C.strip_tags(x))
        roles.append(("role line", line, line.split("|")[0].strip()))
    labels: list[tuple[str, str]] = []
    for pm in re.finditer(r'<div class="prior"[^>]*>(.*?)</div>', s.src, re.S):
        t = _span_t(pm.group(1))
        h = s.heading_at(pm.start())
        text = C.fold(C.strip_tags(t)) if t is not None else ""
        if h and (_same_head(h, pol["current"]) or _same_head(h, pol["earlier"])):
            title = next((p.strip() for p in text.split("|") if p.strip()), "")
            roles.append((_prior_name(pm.group(1)), text, title))
        elif t is not None and h and (_same_head(h, pol["projects"]) or C.is_project(h)):
            labels.append((_prior_name(pm.group(1)), text))
    return roles, labels


def layout_rows(rep: C.Report, s: C.Source, pol: dict, lines: list[dict] | None,
                render_error: str | None = None, master_para: str | None = None) -> None:
    """L1-L8 against the parsed §6 policy. Each FAIL note names what failed: the token, the
    heading, the line, and the §6 bullet it rests on. ``master_para`` is the master's projects
    paragraph for L8 (gate.py reads it from --master or the *Master*.html it finds); None
    leaves L8 a SKIP."""
    lead = f"§6 'Every CV leads', ledger line {pol['lead_line']}"
    order = f"§6 'Section order, AI-first', ledger line {pol['order_line']}"
    tgt = dict((rid, t) for rid, _, t in LAYOUT_TARGETS)
    name = dict(LAYOUT_IDS)

    # L1 - the fixed prefix, then exactly one per-ad segment.
    pre = pol["prefix"]
    m = re.match(re.escape(pre) + r"\s*\|\s*", s.headline)
    if not m:
        rep.add("L1", name["L1"], "-", tgt["L1"], C.FAIL,
                f"the headline must open {pre + ' |'!r} and then one segment ({lead}); it reads "
                f"{s.headline!r}")
    else:
        rest = s.headline[m.end():].strip()
        n = (1 + len(C.HEADLINE_SEP.findall(rest))) if rest else 0
        rep.add("L1", name["L1"], n, tgt["L1"], C.PASS if n == 1 else C.FAIL,
                f"per-ad segment {rest!r}" if n == 1 else
                (f"no per-ad segment after {pre + ' |'!r} ({lead})" if not n else
                 f"the per-ad half {rest!r} splits into {n} segments; it is one, as §6 writes it "
                 f"({lead})"))

    # L2 - summary sentence 1 carries an AI term.
    sents = C.sentences(s.summary)
    first = sents[0] if sents else ""
    terms = C.ai_terms(first)
    rep.add("L2", name["L2"], len(terms), tgt["L2"], C.PASS if terms else C.FAIL,
            ("sentence 1 carries " + ", ".join(terms)) if terms else
            f"summary sentence 1 carries no AI term (cvlib.AI_VOCAB; {order}): {first[:120]!r}")

    # L3 - one of the current role's bullets 1-3 carries an AI term.
    top = [(k + 1, C.ai_terms(b)) for k, b in enumerate(s.bullets[:3])]
    with_ai = [(k, t) for k, t in top if t]
    rep.add("L3", name["L3"], len(with_ai), tgt["L3"], C.PASS if with_ai else C.FAIL,
            "; ".join(f"b{k} {', '.join(t)}" for k, t in with_ai) if with_ai else
            (f"none of bullets 1-{len(top)} carries an AI term (cvlib.AI_VOCAB; {order}): move "
             f"the AI bullet up" if top else "the current role has no bullets"))

    # L4 - the projects heading: one projects section, placed after the current role and before
    # the prior roles, holding ONE paragraph (one div.pdesc and no per-project div.prior, as
    # ledger §6 sets it) that says 'personal' and never 'Present'; rendered, the
    # heading and the paragraph's opening words on page 1.
    heading = pol["projects"]
    pk = _section_index(s, heading)
    problems, entries, paras = [], [], []
    pheads = [h for h, _, _, _ in s.sections if C.is_project(h)]
    if len(pheads) > 1:
        problems.append(f"{len(pheads)} projects headings ({', '.join(repr(h) for h in pheads)}); "
                        f"every project entry sits in the one {heading!r} section ({order})")
    if pk is None:
        problems.append(f"no {heading!r} heading ({order})")
    else:
        hs = s.sections[pk][1]
        entries = s.entries_under(heading)
        paras = project_paragraphs(s, heading)
        ek, sk = _section_index(s, pol["earlier"]), _section_index(s, pol["skills"])
        if s.role_span is None:
            problems.append("no current role (a title line dated Present) for it to follow")
        elif hs < s.role_span[0]:
            problems.append(f"{heading!r} sits above the current role")
        if ek is not None and s.sections[ek][1] < hs:
            problems.append(f"{heading!r} sits below {pol['earlier']!r}")
        elif ek is None and sk is not None and s.sections[sk][1] < hs:
            problems.append(f"{heading!r} sits below {pol['skills']!r}")
        if entries:
            problems.append(
                f"{len(entries)} per-project entr{'y' if len(entries) == 1 else 'ies'} ("
                + ", ".join(repr(e.name or "(unnamed)") for e in entries)
                + f"): the section holds one paragraph and no div.prior ({order})")
            dated = [e.name or "(unnamed)" for e in entries if PRESENT.search(e.title)]
            if dated:
                problems.append("entries whose title line carries 'Present' (a range to Present "
                                "reads as a concurrent job): " + ", ".join(repr(x) for x in dated))
        elif not paras:
            problems.append(f"{heading!r} holds no paragraph (one div.pdesc)")
        elif len(paras) > 1:
            problems.append(f"{heading!r} holds {len(paras)} paragraphs; it holds one")
        elif not ENTRY_LABEL.search(paras[0]):
            # Personal work is labelled where it is written: with no entry title line, the
            # paragraph itself says so.
            problems.append("the paragraph says neither 'personal' nor 'learning project'")
        if not entries and any(PRESENT.search(p) for p in paras):
            problems.append("the paragraph carries 'Present' (a range to Present reads as a "
                            "concurrent job)")
    count = f"{len(paras)} paragraph, labelled personal"
    if problems:
        rep.add("L4", name["L4"], len(paras) if pk is not None else "-", tgt["L4"], C.FAIL,
                "\n".join(problems))
    elif lines is None:
        # The source half passed; the page-1 half needs the render. Under --no-render that is
        # an asked-for SKIP, like E4's; after a failed render E4 already makes the run
        # INCOMPLETE, and this row says why it could not finish.
        rep.add("L4", name["L4"], len(paras), tgt["L4"], C.SKIP,
                f"source half passes ({count}); page 1 not measured: "
                + ("the render failed" if render_error else "--no-render"),
                requested=not render_error)
    else:
        miss = page1_misses(lines, heading, opening(paras[0]))
        rep.add("L4", name["L4"], len(paras), tgt["L4"], C.FAIL if miss else C.PASS,
                f"{miss} ({order})" if miss
                else f"{count}; the heading and the paragraph on page 1")

    # L5 - the current role alone under its heading; every other div.prior under the
    # prior-role heading or inside the projects section, and an entry labelled personal (its
    # title line: span.name, span.t, span.d) only inside the projects section.
    cur, early = pol["current"], pol["earlier"]
    struct = []
    if _section_index(s, cur) is None:
        struct.append(f"no {cur!r} heading ({order})")
    if s.role_span is None:
        struct.append("no current role (a title line dated Present)")
    else:
        h = s.heading_at(s.role_span[0])
        if not (h and _same_head(h, cur)):
            struct.append(f"the current role sits under {h!r}, not {cur!r}")
    inside, elsewhere, personal = [], [], []
    for pm in re.finditer(r'<div class="prior"[^>]*>(.*?)</div>', s.src, re.S):
        h = s.heading_at(pm.start())
        if h and _same_head(h, heading):
            continue
        who = repr(_prior_name(pm.group(1)))
        if ENTRY_LABEL.search(C.fold(C.strip_tags(pm.group(1)))):
            personal.append(who + (f" under {h!r}" if h else " above any heading"))
        elif h and _same_head(h, early):
            continue
        elif h and _same_head(h, cur):
            inside.append(who)
        else:
            elsewhere.append(who + (f" under {h!r}" if h else " above any heading"))
    found = struct[:]
    if inside:
        found.append(f"{cur!r} holds prior-role lines; it holds the current role only: "
                     + ", ".join(inside))
    if elsewhere:
        found.append(f"prior-role lines outside {early!r}: " + ", ".join(elsewhere))
    if personal:
        found.append(f"entries labelled personal outside {heading!r} (a personal project listed "
                     f"as a job, past the project-scoped bans): " + ", ".join(personal))
    rep.add("L5", name["L5"], len(struct) + len(inside) + len(elsewhere) + len(personal),
            tgt["L5"], C.FAIL if found else C.PASS,
            "\n".join(found) if found else
            f"the current role alone under {cur!r}; every prior role under {early!r}")

    # L6 - the first skills row carries the ledger's label, and every token is backed.
    if not s.skill_rows:
        rep.add("L6", name["L6"], "-", tgt["L6"], C.FAIL,
                "no skills row (a div.row holding div.k and div.v)")
    else:
        key, value = s.skill_rows[0]
        toks = skill_tokens(value)
        text = backing_text(s, pol)
        unbacked = [t for t in toks if not token_backing(t, text)]
        notes = []
        if C.fold(key) != pol["skills_label"]:
            notes.append(f"the first skills row is {key!r}, not {pol['skills_label']!r} ({order})")
        if not toks:
            notes.append("the first skills row holds no token")
        if unbacked:
            notes.append("no line above the skills heading backs: "
                         + ", ".join(repr(t) for t in unbacked))
        rep.add("L6", name["L6"], len(unbacked), tgt["L6"], C.FAIL if notes else C.PASS,
                "\n".join(notes) if notes else f"{key!r}: {len(toks)} tokens, each backed above")

    # L7 - (a) no role line and no project label carries the positioning words; the headline
    # is exempt. (b) every role line's title is one §2's role headings record.
    held = {C.title_key(t) for t in pol.get("titles") or []}
    words = positioning(pol["prefix"], held)
    shown = " or ".join(repr(w) for w in words)
    prx = positioning_regex(words)
    roles, labels = role_lines(s, pol)
    carry = [k for k, (_, line, _) in enumerate(roles) if prx and prx.search(line)]
    unheld = [k for k, (_, _, title) in enumerate(roles) if C.title_key(title) not in held]
    plab = [(who, lab) for who, lab in labels if prx and prx.search(lab)]
    notes = []
    if carry or plab:
        notes.append(f"a role line keeps the title held; {shown} is positioning, never a title "
                     f"({lead}): " + "; ".join([f"{roles[k][0]}: {roles[k][1]!r}" for k in carry]
                                               + [f"{w} (project label): {lab!r}"
                                                  for w, lab in plab]))
    if unheld:
        notes.append("a title never held (no '### Employer — Title | dates' heading of ledger "
                     "§2 records it; case, spaces and '&'/'and' folded): "
                     + "; ".join(f"{roles[k][0]}: " + (repr(roles[k][2]) if roles[k][2] else
                                                       "no title (span.t missing or empty)")
                                 for k in unheld)
                     + ("" if held else "\nledger §2 records no role heading at all"))
    nbad = len(set(carry) | set(unheld)) + len(plab)
    rep.add("L7", name["L7"], nbad, tgt["L7"], C.FAIL if notes else C.PASS,
            "\n".join(notes) if notes else
            f"{len(roles)} role lines and {len(labels)} project labels, none carrying "
            f"{shown or 'positioning words (the prefix is only a held title)'}; every title is "
            f"one §2 records")

    # L8 - the projects paragraph names technologies only, in the master's form (the
    # AI-first layout's rule), so every technology-like token of it should be one the
    # master's paragraph carries. A token the master lacks is either a new ledger-backed fact
    # or a drift to catch: a WARN that names it, never a FAIL.
    if not paras:
        rep.add("L8", name["L8"], "-", tgt["L8"], C.SKIP,
                "no projects paragraph to read (see L4)", requested=True)
    elif master_para is None:
        rep.add("L8", name["L8"], "-", tgt["L8"], C.SKIP,
                "no master paragraph to compare against: pass --master, or keep a *Master*.html "
                "beside the source or in <cv_dir>/source/", requested=True)
    else:
        extra = extra_tokens(" ".join(paras), master_para)
        rep.add("L8", name["L8"], len(extra), tgt["L8"], C.PASS if not extra else C.WARN,
                (f"{len(para_tokens(' '.join(paras)))} technology-like tokens, every one in the "
                 f"master's paragraph") if not extra else
                ("tokens the master's paragraph lacks: " + ", ".join(repr(t) for t in extra)
                 + "\neach is a new ledger-backed fact or a drift: the paragraph names "
                   "technologies only, in the master's form"))


def layout_skip_rows(rep: C.Report, note: str, requested: bool) -> None:
    for rid, nm, target in LAYOUT_TARGETS:
        rep.add(rid, nm, "-", target, C.SKIP, note, requested=requested)


def _row(rep: C.Report, rid: str) -> dict | None:
    return next((r for r in rep.rows if r["id"] == rid), None)


# ---------------------------------------------------------------------------
# O1: the adjacency bans of ledger §3, read at runtime. No rule text lives here.
# ---------------------------------------------------------------------------

ADJ_HEAD = re.compile(r"^###\s+Adjacency bans\b", re.I)
ADJ_COLS = ("id", "line a matches", "line b matches", "where", "false third claim",
            "ceiling it protects", "source")
ADJ_WHERE = ("adjacent bullets", "same bullet", "adjacent or same")
ADJ_SKIP = ("the ledger's §3 has no '### Adjacency bans' table: bullet order is unchecked here, "
            "and the validators' pair read is the only check")


def _adj_cells(line: str) -> list[str]:
    """One table row's cells, split on unescaped pipes. A pipe-led row and a row without the
    outer pipes (the ledger's form, which keeps the ids away from the §3 ban parser) read alike."""
    s = line.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    return [c.strip() for c in re.split(r"(?<!\\)\|", s)]


def _adj_regex(cell: str) -> str:
    c = cell.strip()
    if len(c) >= 2 and c[0] == "`" and c[-1] == "`":
        c = c[1:-1]
    return c.replace("\\|", "|")


def adjacency_bans_from(md: str, where: str = "ledger") -> list[dict] | None:
    """The rows of the '### Adjacency bans' table in the Prohibitions section of ``md``, in
    table order, or None when that section has no such subsection. A subsection whose table
    cannot be read raises C.LedgerError: a table the gate silently failed to parse would print
    O1 PASS on every page."""
    md = re.sub(r"```.*?```", lambda m: re.sub(r"[^\n]", " ", m.group(0)), md, flags=re.S)
    lines = md.split("\n")
    sec = next((i for i, x in enumerate(lines) if re.match(r"##\s*\d+\.\s*Prohibitions", x, re.I)),
               None)
    if sec is None:
        return None
    end = next((i for i in range(sec + 1, len(lines)) if re.match(r"##\s", lines[i])), len(lines))
    head = next((i for i in range(sec + 1, end) if ADJ_HEAD.match(lines[i])), None)
    if head is None:
        return None
    stop = next((i for i in range(head + 1, end) if re.match(r"#{2,3}\s", lines[i])), end)
    hdr = next((i for i in range(head + 1, stop - 1)
                if tuple(re.sub(r"[*`_]", "", c).strip().lower()
                         for c in _adj_cells(lines[i])) == ADJ_COLS
                and re.fullmatch(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?",
                                 lines[i + 1].strip())), None)
    if hdr is None:
        raise C.LedgerError(
            "%s line %d: '### Adjacency bans' has no table with the columns | %s | (a header row, "
            "then a --- row). gate.py O1 cannot read it; fix the table or remove the subsection."
            % (where, head + 1, " | ".join(ADJ_COLS)))
    rules, seen = [], set()
    for i in range(hdr + 2, stop):
        ln = lines[i]
        if not ln.strip():
            # A row typed after a stray blank line would be dropped silently: O1 would under-read.
            late = next((k for k in range(i + 1, stop)
                         if re.match(r"\|?\s*[A-Z]\d+\s*\|", lines[k])), None)
            if late is not None:
                raise C.LedgerError("%s line %d: adjacency ban row after a blank line; the table "
                                    "ends at line %d, so this row would be ignored" %
                                    (where, late + 1, i + 1))
            break
        cells = _adj_cells(ln)
        bad = None
        if len(cells) != len(ADJ_COLS):
            bad = f"{len(cells)} cells, want {len(ADJ_COLS)} (a literal pipe is written \\|)"
        elif not re.fullmatch(r"[A-Z]\d+", cells[0]) or cells[0] in seen:
            bad = f"id {cells[0]!r} is not a fresh A<n>-style id"
        elif cells[3].lower() not in ADJ_WHERE:
            bad = f"Where {cells[3]!r} is not one of: {', '.join(ADJ_WHERE)}"
        elif not all(cells[4:]):
            bad = "every row needs its false third claim, its ceiling and its source"
        if bad is None:
            try:
                rx = [re.compile(_adj_regex(c), re.I) for c in cells[1:3]]
                if any(x.search("") for x in rx):
                    bad = "a regular expression matches the empty string, so it matches every bullet"
            except re.error as e:
                bad = f"a regular expression does not compile: {e}"
        if bad:
            raise C.LedgerError("%s line %d: adjacency ban: %s" % (where, i + 1, bad))
        seen.add(cells[0])
        rules.append({"id": cells[0], "a": rx[0], "b": rx[1], "where": cells[3].lower(),
                      "third": cells[4], "ceiling": cells[5], "source": cells[6], "line": i + 1})
    if not rules:
        raise C.LedgerError("%s line %d: the '### Adjacency bans' table has no rows"
                            % (where, hdr + 1))
    return rules


def adjacency_bans(path: str | None = None) -> list[dict] | None:
    """adjacency_bans_from() on the ledger file. A missing ledger raises, as every reader does."""
    p = C.playbook_path(path)
    if not os.path.exists(p):
        raise C.ledger_missing(p, path)
    return adjacency_bans_from(open(p, encoding="utf-8").read(), p)


def adjacency_hits(bullets: list[str], rules: list[dict]) -> list[tuple[int, int, dict]]:
    """(i, j, rule) per hit, 1-based: j == i for a same-bullet hit, j == i + 1 for an adjacent
    pair in either order. One hit per pair per rule."""
    out = []
    for r in rules:
        a = [bool(r["a"].search(b)) for b in bullets]
        b = [bool(r["b"].search(x)) for x in bullets]
        if r["where"] in ("same bullet", "adjacent or same"):
            out += [(i + 1, i + 1, r) for i in range(len(bullets)) if a[i] and b[i]]
        if r["where"] in ("adjacent bullets", "adjacent or same"):
            out += [(i + 1, i + 2, r) for i in range(len(bullets) - 1)
                    if (a[i] and b[i + 1]) or (b[i] and a[i + 1])]
    order = {id(r): k for k, r in enumerate(rules)}
    return sorted(out, key=lambda h: (h[0], h[1], order[id(h[2])]))


def adjacency_row(rep: C.Report, bullets: list[str], rules: list[dict] | None,
                  skip: tuple[str, bool] | None = None) -> None:
    name = "adjacency bans (§3 table)"
    if skip is not None or rules is None:
        note, requested = skip or (ADJ_SKIP, False)
        rep.add("O1", name, "-", "== 0", C.SKIP, note, requested=requested)
        return
    hits = adjacency_hits(bullets, rules)
    rep.add("O1", name, len(hits), "== 0", C.FAIL if hits else C.PASS,
            "\n".join(f"b{i}/b{j} {r['id']}: {r['third']}" for i, j, r in hits) +
            ("\nrepair: reorder (edit.py --move-li), never reword; the row's ceiling is in §3"
             if hits else f"{len(rules)} rules read"))


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def measure(path: str, lines: list[dict] | None, bans: list[dict], numbers: dict | None = None,
            permitted: list[str] | None = None, master_median: float | None = None,
            ledger_scan: bool = True, render_error: str | None = None,
            layout: dict | None = None,
            layout_skip: tuple[str, bool] | None = None,
            facts: str | None = None, master_para: str | None = None,
            adjacency: list[dict] | None = None,
            adjacency_skip: tuple[str, bool] | None = None,
            bans_empty_ok: bool = False, setup_master: bool = False,
            master_sd: float | None = None) -> C.Report:
    """``lines`` None with no ``render_error`` is the asked-for --no-render; with one, the render
    failed and E4 is an unrequested SKIP, so the run reads INCOMPLETE and exits 3.

    ``layout`` is C.layout_policy()'s dict, which L1-L8 measure against. ``layout_skip`` is
    (note, requested) for a run that does not measure them (--legacy-layout). With neither, the
    ledger set no AI-first layout and L1-L8 SKIP saying so; no L row is ever a must-measure row,
    so none of these makes the run INCOMPLETE. ``facts`` is ledger §2 as text (C.ledger_facts),
    read only for Q2's note (stack_in_ledger); None leaves the note as it was. ``master_para``
    is the master's projects paragraph, for L8; None leaves L8 a SKIP. ``adjacency`` is
    adjacency_bans()'s rows, which O1 applies to the current role's bullets; None (no §3 table)
    or ``adjacency_skip`` (note, requested) makes O1 a SKIP, never INCOMPLETE. ``setup_master``
    (--setup-master) gates the master page setup builds: R4 there is a reading, not a verdict,
    because a faithful master copies the CV's bullets and §2 forbids padding them apart.
    ``master_sd`` is the master's own R4 value: R4 is comparative like E2, so a page below the
    floor that is no more even than its master (sd >= master_sd) WARNs instead of failing; the
    variance a short ledger lacks cannot be bought without padding."""
    s = C.Source(path)
    rep = C.Report("gate.py", path)

    rep.add("R1", "headline segments", s.headline_segments, f"<= {T['R1']}",
            C.PASS if s.headline_segments <= T["R1"] else C.FAIL)

    note = ""
    if s.strong_total_raw != s.strong_total:
        note = (f"raw <strong> count is {s.strong_total_raw}; {s.strong_total_raw - s.strong_total} "
                f"of those sit inside an HTML comment. A count that forgets to strip comments\n"
                f"reports the wrong number and still passes - this is the bug behind the\n"
                f"playbook's recorded R2 for the untailored master.")
    rep.add("R2", "<strong> runs (comments out)", s.strong_total, f"<= {T['R2']}",
            C.PASS if s.strong_total <= T["R2"] else C.FAIL, note)

    rep.add("R3", "<strong> inside summary", s.strong_in_summary, f"== {T['R3']}",
            C.PASS if s.strong_in_summary == T["R3"] else C.FAIL)

    lens = s.bullet_lengths
    sd = C.pstdev(lens)
    if setup_master and sd < T["R4"]:
        rep.add("R4", "bullet-length sd", f"{sd:.2f}", f">= {T['R4']}", C.WARN,
                f"lengths {lens}. --setup-master: the master copies the CV's bullets, so an even "
                f"set is a fact, not a draft defect. Report it; never pad or cut a bullet to move "
                f"it. Tailored pages are still held to the floor.")
    elif sd < T["R4"] and master_sd is not None and round(sd, 2) >= round(master_sd, 2):
        rep.add("R4", "bullet-length sd", f"{sd:.2f}", f">= {T['R4']}", C.WARN,
                f"lengths {lens}. Below the floor, but no more even than the master "
                f"(sd {master_sd:.2f}): comparative, like E2. Report it beside the master's value; "
                f"never pad a bullet to move it.")
    else:
        rep.add("R4", "bullet-length sd", f"{sd:.2f}", f">= {T['R4']}",
                C.PASS if sd >= T["R4"] else C.FAIL, f"lengths {lens}"
                + (f"; the master measures {master_sd:.2f}" if master_sd is not None and sd < T["R4"] else ""))

    sw = len(s.summary.split())
    rep.add("R5", "summary words", sw, f"<= {T['R5']}", C.PASS if sw <= T["R5"] else C.FAIL)

    ovs = [(C.overlap_pct(s.summary, b), i + 1) for i, b in enumerate(s.bullets)]
    r6, which = max(ovs) if ovs else (0.0, 0)
    rep.add("R6", "summary/bullet overlap", f"{r6:.0f}%", f"< {T['R6']:.0f}%",
            C.PASS if r6 < T["R6"] else C.FAIL, f"worst is bullet {which}")

    sc = s.serial_commas()
    rep.add("R7", "serial commas", len(sc), f"== {T['R7']}",
            C.PASS if len(sc) == T["R7"] else C.FAIL, "; ".join(sc[:4]))

    opens = s.opening_words()
    groups = lemma_groups(opens)
    worst = max((len(v) for v in groups.values()), default=0)
    rep.add("R8", "bullets sharing opening verb", worst, f"<= {T['R8']}",
            C.PASS if worst <= T["R8"] else C.FAIL,
            ", ".join(f"{k} x{len(v)} ({', '.join(v)})"
                      for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1])) if len(v) > 1))

    adj = adjacent_lemmas(opens)
    rep.add("R8b", "adjacent bullets, same lemma", len(adj), f"== {T['R8b']} (warn)",
            C.PASS if len(adj) <= T["R8b"] else C.WARN,
            ", ".join(f"b{a}-b{b} {k}" for a, b, k in adj) +
            ("\nreorder, or open one of the pair with a different verb" if adj else ""))

    hits = s.two_clause_hits()
    n = sum(hits)
    rep.add("R9", "prior roles on one template", f"{n}/{len(hits)}", f"<= {T['R9']}/{len(hits)}",
            C.PASS if n <= T["R9"] else C.FAIL)

    pgroups = lemma_groups([p.split()[0] for p in s.pdesc if p.split()])
    pworst = max((len(v) for v in pgroups.values()), default=0)
    rep.add("R9b", "prior roles sharing opening verb", pworst, f"<= {T['R9b']}",
            C.PASS if pworst <= T["R9b"] else C.FAIL,
            ", ".join(f"{k} x{len(v)}" for k, v in pgroups.items() if len(v) > 1))

    tails = participle_tails(s.bullets)
    b1 = [w for i, w in tails if i == 1]
    rep.add("R10", "participle tails, current role", len(tails),
            f"<= {T['R10']}, none in b1",
            C.PASS if len(tails) <= T["R10"] and not b1 else C.FAIL,
            "; ".join(f"b{i} ', {w}'" for i, w in tails) +
            ("\nrepair: a full stop and a finite verb, 'for X', or the fact as its own bullet"
             if (len(tails) > T["R10"] or b1) else ""))

    q1, q1b = from_to(s.bullets)
    rep.add("Q1", "'from design through/to'", len(q1), f"== {T['Q1']}",
            C.PASS if len(q1) <= T["Q1"] else C.FAIL,
            "; ".join(f"b{i} {t!r}" for i, t in q1) +
            ("\nthe §9 qualifier example pasted back; cut it, the arc is not a fact" if q1 else ""))
    rep.add("Q1b", "'from X through/to Y'", len(q1b), f"== {T['Q1b']} (warn)",
            C.PASS if len(q1b) <= T["Q1b"] else C.WARN, "; ".join(f"b{i} {t!r}" for i, t in q1b))

    qs = qualifier_stacks(s.bullets)
    rep.add("Q2", "qualifier stacks (3+ in a bullet)", len(qs), "== 0 (warn)",
            C.PASS if not qs else C.WARN,
            "; ".join(f"b{i} {', '.join(w)}"
                      + (" (§2 states this stack)" if stack_in_ledger(w, s.bullets[i - 1], facts)
                         else "") for i, w in qs))

    med = statistics.median(lens) if lens else 0
    rep.add("M1", "median bullet words", f"{med:g}",
            "compare" + (f": master {master_median:g}" if master_median is not None else
                         ": master n/a"), C.INFO,
            "not pass/fail. Bullets run long by padding; read it against the master's value.")

    # ---- extended -------------------------------------------------------
    povs = [(C.overlap_pct(s.summary, p), f"prior role {i + 1}") for i, p in enumerate(s.pdesc)]
    if s.org_desc:
        povs.append((C.overlap_pct(s.summary, s.org_desc), "the org line"))
    e1, pwhich = max(povs) if povs else (0.0, "-")
    rep.add("E1", "summary/prior-role+org overlap", f"{e1:.0f}%", f"< {T['E1']:.0f}%",
            C.PASS if e1 < T["E1"] else C.FAIL, f"worst is {pwhich}")

    trimmed = sorted(lens)[2:]
    e2 = C.pstdev(trimmed)
    rep.add("E2", "R4' sd, two shortest cut", f"{e2:.2f}", f"~{T['E2']} (compare)",
            C.PASS if e2 >= T["E2"] else C.WARN,
            f"cut {sorted(lens)[:2]}, kept {trimmed}. Comparative, not pass/fail: the "
            f"untailored master measures below this floor too. Read it against the master's "
            f"value, and never raise it by deleting short bullets - that is the defect it "
            f"exists to catch.")

    tech = s.headline_tech()
    rep.add("E3", "named tech in headline", len(tech), f"<= {T['E3']}",
            C.PASS if len(tech) <= T["E3"] else C.FAIL, ", ".join(tech))

    if lines is None:
        why = (f"not measured: the render failed\n{render_error}" if render_error else
               "not measured: --no-render. The playbook records a source-only gate passing a\n"
               "PDF that was one near-blank page. Re-run without --no-render before shipping.")
        rep.add("E4", "printed lines per bullet", "-", f"<= {T['E4']}", C.SKIP, why,
                requested=not render_error)
        for rid, name, target in (("E5", "longest equal-height run", f"<= {T['E5']}"),
                                  ("E6", "one-line bullets", f">= {T['E6']}"),
                                  ("E9", "project description lines", f"<= {T['E9']} (warn)")):
            rep.add(rid, name, "-", target, C.SKIP,
                    "not measured: " + ("the render failed" if render_error else "--no-render"),
                    requested=not render_error)
    else:
        pl, covered = C.printed_lines_for(s.bullets, lines, detail=True)
        unmatched = [i + 1 for i, v in enumerate(pl) if v < 0]
        worst_pl = max([v for v in pl if v > 0] or [0])
        over = [f"b{i+1}={v}" for i, v in enumerate(pl) if v > T["E4"]]
        note = f"per bullet {pl}"
        # The bullets are one contiguous block in the layout, so the per-bullet counts must sum
        # to the number of distinct lines they cover. They did not, once, and a two-line bullet
        # was reported as three. The check stays in because a measurement that cannot be
        # reconciled should not be reported as a result.
        drift = sum(v for v in pl if v > 0) - covered
        if drift and not unmatched:
            note += (f"\nMEASUREMENT DRIFT: per-bullet counts sum to {sum(pl)} over {covered} "
                     f"distinct printed lines. Treat these numbers as unverified.")
        if unmatched:
            note += f"\ncould not locate bullets {unmatched} in the rendered text layer"
        if over:
            note += "\nover the limit: " + ", ".join(over)
        rep.add("E4", "printed lines per bullet", worst_pl, f"<= {T['E4']}",
                C.PASS if worst_pl <= T["E4"] and not unmatched and not drift else C.FAIL, note)

        # The silhouette. R4 counts words; a reader sees nine identical two-line bullets in a
        # row, which is what real tailored CVs printed with R4 green.
        run = longest_equal_run(pl)
        rep.add("E5", "longest equal-height run", run, f"<= {T['E5']}",
                C.PASS if run <= T["E5"] and not unmatched else C.FAIL,
                f"per bullet {pl}" + ("\nrepair: split a two-fact bullet into a one-line bullet, "
                                      "drop qualifiers, or reorder" if run > T["E5"] else ""))
        ones = sum(1 for v in pl if v == 1)
        rep.add("E6", "one-line bullets", ones, f">= {T['E6']}",
                C.PASS if ones >= T["E6"] else C.FAIL,
                "" if ones >= T["E6"] else
                "repair: split a two-fact bullet or cut its qualifiers; never cut a fact "
                "(run singleton.py)")
        if s.project_pdesc:
            # The longest paragraph, not the sum: one Personal Project paragraph reads the same
            # either way, and the AI-first layout's several entries are each held to the cap.
            ppl = C.printed_lines_for(s.project_pdesc, lines)
            plong = max([v for v in ppl if v > 0] or [0])
            rep.add("E9", "project description lines", plong, f"<= {T['E9']} (warn)",
                    C.PASS if plong <= T["E9"] and -1 not in ppl else C.WARN,
                    f"per paragraph {ppl}" + ("\ncould not locate the project text in the "
                                              "rendered layer" if -1 in ppl else ""))
        else:
            rep.add("E9", "project description lines", "-", f"<= {T['E9']} (warn)", C.PASS,
                    "no project section")

    rp = repeated_phrases(s.summary, s.bullets[:3])
    rep.add("E7", "summary repeats bullets 1-3", len(rp), f"== {T['E7']} (warn)",
            C.PASS if len(rp) <= T["E7"] else C.WARN,
            "; ".join(f"b{k} {p!r}" for k, p in rp))
    sk = skills_restated(s)
    rep.add("E8", "skills items restating a bullet", len(sk), f"== {T['E8']} (warn)",
            C.PASS if len(sk) <= T["E8"] else C.WARN,
            "; ".join(f"b{k} {t!r}" for k, t in sk) +
            ("\na skills row names technologies; a bullet phrase repeated there is padding"
             if sk else ""))

    # ---- ledger: figures and prohibitions ------------------------------
    if numbers is None:
        rep.add("N1", "figures outside ledger §2", "-", f"== {T['N1']}", C.SKIP,
                "not measured: --no-ledger-scan" if not ledger_scan else "ledger numbers unavailable",
                requested=not ledger_scan)
    else:
        nf, nw = number_findings(s, numbers)
        note = "\n".join([f"NOT IN §2  {v!r}: {t}" for v, t in nf] +
                         [f"not in Permitted numbers  {v!r}: {t}" for v, t in nw])
        if not numbers.get("subsection"):
            note += "\nthe ledger has no '### Permitted numbers' subsection; every §2 figure warns"
        rep.add("N1", "figures outside ledger §2", len(nf), f"== {T['N1']}",
                C.FAIL if len(nf) > T["N1"] else (C.WARN if nw else C.PASS), note.strip())

    hard = [b for b in bans if b["kind"] == "BAN"]
    soft = [b for b in bans if b["kind"] == "CHECK" and not b.get("prose")]
    prose = [b for b in bans if b.get("prose")]
    if not ledger_scan:
        rep.add("B1", "ledger prohibitions", "-", "== 0", C.SKIP,
                "not scanned: --no-ledger-scan", requested=True)
    elif not hard and bans_empty_ok:
        rep.add("B1", "ledger BAN strings (0)", 0, "== 0", C.PASS,
                "the prohibitions section records none yet ('*(No prohibitions recorded yet.)*'):\n"
                "nothing to scan. Add rows as the candidate rules claims out.")
    elif not hard:
        rep.add("B1", "ledger prohibitions", "-", "== 0", C.SKIP,
                "the ledger parsed to 0 BAN strings - the scan would match nothing and print\n"
                "CLEAN. Run gate.py --self-test against this ledger.")
    else:
        blocks = s.blocks()
        hhits = C.scan_bans(blocks, hard)
        shits = C.scan_bans(blocks, soft)
        def tag(h: dict) -> str:
            sc = h.get("scope", "page")
            if sc == "page":
                return ""
            if C.except_entry_token(sc):
                return f" outside the {sc[len(C.EXCEPT_ENTRY):]} entry"
            return f" in {sc}"
        rep.add("B1", f"ledger BAN strings ({len(hard)})", len(hhits), "== 0",
                C.PASS if not hhits else C.FAIL,
                "\n".join(f"{h['term']!r} x{h['hits']}{tag(h)}  [{h['family']}]" for h in hhits))
        note = ("\n".join(f"{h['term']!r} x{h['hits']}{tag(h)}  [{h['family']}]" for h in shits)
                or "conditional prohibitions: no literal scan can decide these, a reader must")
        if prose:
            note += "\nprose prohibitions, read them:\n" + "\n".join(
                f"  [{b['family']}] {b['term'][:110]}" for b in prose)
        rep.add("B2", f"ledger CHECK strings ({len(soft) + len(prose)})", len(shits), "read them",
                C.PASS if not shits else C.WARN, note)

    counts = {k: sum(len(C.term_regex(t).findall(s.body_text)) for t in terms)
              for k, terms in B3_TERMS.items()}
    over3 = {k: v for k, v in counts.items() if v > T["B3"][k]}
    rep.add("B3", "register words over their cap", len(over3), "== 0 (warn)",
            C.PASS if not over3 else C.WARN,
            ", ".join(f"{k} {v}/{T['B3'][k]}" for k, v in counts.items()))

    if permitted is None:
        rep.add("B4", "§2 Permitted strings pasted", "-", "== 0 (warn)", C.SKIP,
                "not measured without the ledger", requested=not ledger_scan)
    else:
        flat = s.body_text.replace("’", "'")
        found = [p for p in permitted if C.term_regex(p.replace("’", "'")).search(flat)]
        rep.add("B4", "§2 Permitted strings pasted", len(found), "== 0 (warn)",
                C.PASS if not found else C.WARN,
                "\n".join(f"{p!r}" for p in found) +
                ("\na Permitted string is the claim's upper bound, not text to paste: recompose "
                 "it with\nthe anchor's own verb and object" if found else ""))

    # ---- bullet order, ledger §3's Adjacency bans table ------------------
    adjacency_row(rep, s.bullets, adjacency, adjacency_skip)

    # ---- the AI-first layout, ledger §6 ---------------------------------
    if layout_skip is not None:
        layout_skip_rows(rep, *layout_skip)
    elif layout is None:
        layout_skip_rows(rep, "the ledger sets no AI-first layout", False)
    else:
        layout_rows(rep, s, layout, lines, render_error, master_para)
    return rep


# ---------------------------------------------------------------------------
# Self-test: the positive control
# ---------------------------------------------------------------------------

DECOYS_NEGATIVE = [
    # (haystack, needle) - each of these wasted a real run as a substring false positive.
    ("full test coverage across the suite", "RAG"),
    ("dashboards and alerting", "dash"),
    ("code-quality standards and weekly reviews", "RDS"),
    ("a customer in Mongolia", "Mongo"),
    ("ExecStart=/usr/bin/node", "ecs"),
    ("wrote the specs first", "ecs"),
    ("cove", "coverage"),
]
DECOYS_POSITIVE = [
    # The other direction: a term that must still match its inflected form.
    ("runs 1:1s with the team", "1:1"),
    ("ran benchmarks against it", "benchmark"),
    ("owns the SDKs and the SDK's release", "SDK"),
    ("dashboards", "dashboard"),
]
# The ban matcher's own options, on synthetic entries so a ledger edit cannot move them.
BAN_DECOYS = [
    # (entry, haystack, must fire)
    ({"term": "widget farms"}, "built a widget farm", True),            # singular of a plural ban
    ({"term": "widget farms", "plural_only": True}, "built a widget farm", False),
    ({"term": "widget farms", "plural_only": True}, "built widget farms", True),
    ({"term": "glass databases"}, "a glass database", True),            # -ses: database+s
    ({"term": "glass processes"}, "one glass process", True),           # -ses: process+es
    ({"term": "glass policies"}, "a glass policy", True),
    ({"term": "multi-glass"}, "a multi glass setup", True),             # hyphen == space
    ({"term": "glass works"}, "the glass-works team", True),
    ({"term": "RDS"}, "the release standards", False),                  # acronyms stay exact
    ({"term": "status"}, "the statu quo", False),                       # not a plural
]

SELFTEST_HTML = """<!DOCTYPE html><html><body>
<!-- a comment carrying a literal <strong> tag, which is the R2 bug -->
<div class="headline">Some Role | Node.js, Kubernetes and PostgreSQL</div>
<p class="summary">alpha beta gamma delta epsilon zeta building production software platforms
architecture mentoring delivery standards roadmap</p>
<h2>Professional Experience</h2>
<ul><li>alpha beta gamma delta epsilon zeta building production software platforms</li>
<li>short one here</li></ul>
<div class="prior">Co <span class="t">| Role |</span> <span class="d">2011 - 2013</span></div>
<div class="pdesc">Cut deployment time with a hosted <span class="nb">CI runner</span>; led a rebuild of the thing.</div>
<h2>Technical Skills</h2>
<div class="skills"><div class="row"><div class="k">Backend</div>
<div class="v">Node.js, Python, microservices, asynchronous workflows</div></div>
<div class="row"><div class="k">Cloud</div><div class="v">AWS (RDS, S3), Kubernetes, PostgreSQL</div></div></div>
</body></html>"""


def fixture_html(bullets: list[str], pdescs: list[str] | None = None,
                 summary: str = "A plain summary of a working life in a few words.",
                 project: str = "A small project with a plain description.",
                 contact: str = "City | a@b.co", org: str = "example platforms",
                 skills: str = "Example") -> str:
    """A synthetic page with the structure every rule reads. Content is invented, never the
    candidate's: a fixture carrying real ledger text is how ledger content leaks into code."""
    lis = "".join(f"<li>{b}</li>" for b in bullets)
    pd = "".join(
        f'<div class="prior"><span class="name">Co{i}</span> <span class="t">| Role |</span> '
        f'<span class="d">2010 - 2011</span></div><div class="pdesc">{p}</div>'
        for i, p in enumerate(pdescs or ["Kept a prior role short."]))
    return f"""<!DOCTYPE html><html><head><title>fixture</title></head><body>
<h1>FIXTURE</h1><div class="headline">Example Role | Example Scope</div>
<div class="contact">{contact}</div>
<h2>Summary</h2><p class="summary">{summary}</p><h2>Professional Experience</h2>
<div class="org"><span class="name">ExampleCo</span> <span class="desc">- {org}</span></div>
<div class="role">Example Title | 2020 - Present</div><ul>{lis}</ul>{pd}
<h2>Personal Project</h2><div class="prior"><span class="name">Thing</span></div>
<div class="pdesc">{project}</div>
<h2>Technical Skills</h2><div class="skills"><div class="row"><div class="k">Backend</div><div class="v">{skills}</div></div></div>
</body></html>"""


# The policy the self-test measures against when the ledger sets no AI-first layout. Invented,
# and shaped like what layout_policy() guarantees: 'experience' in both role headings, 'project'
# in the projects heading.
SYNTH_POLICY = {"prefix": "Example Positioning & Example Title", "current": "Current Experience",
                "projects": "Side Projects", "earlier": "Prior Experience", "skills": "Skills",
                "skills_label": "Example Row", "order": [], "titles": ["Example Title", "Role"],
                "lead_line": 0, "order_line": 0, "path": "synthetic"}


# The synthetic page's projects section. The AI-first layout keeps one paragraph; the
# entries remain for the scope tests (except-entry, a second projects section) that need one.
SYNTH_PARA = ("Built personal widget agents in a learning project: LLM agents on LangChain, "
              "prompt caching and a Widgetron eval harness.")
SYNTH_ENTRIES = [("Widget Copilot", "Personal learning project",
                  "A LangChain agent over simulated widget data, with prompt caching and a "
                  "Widgetron eval harness."),
                 ("Gadget Board", "Personal project", "A small board for gadget orders.")]


def _held(pol: dict, last: bool = False) -> str:
    """A title the policy records (layout_policy's 'titles', read from §2 at runtime), for the
    synthetic page's role lines; the invented ones when it records none."""
    t = pol.get("titles") or ["Example Title", "Role"]
    return t[-1] if last else t[0]


def ai_first_html(pol: dict, headline: str | None = None, summary: str | None = None,
                  bullets: list[str] | None = None,
                  entries: list[tuple[str, str, str]] | None = None,
                  priors: list[tuple[str, str, str, str]] | None = None,
                  first_row: tuple[str, str] | None = None,
                  title: str | None = None,
                  order: tuple[str, ...] = ("summary", "current", "projects", "earlier", "skills",
                                            "edu"),
                  priors_under_current: bool = False, projects_heading: str | None = None,
                  para: str | None = None) -> str:
    """A synthetic page in the AI-first layout ``pol`` (layout_policy()) describes: the
    headings, the positioning prefix, the skills label and the role-line titles come from it,
    and every other word is invented, never the candidate's. The default page passes L1-L7, E7
    and E8. Its projects section is one paragraph (SYNTH_PARA, or ``para``; "" for none); with
    ``entries`` it holds those entries instead, after ``para`` when one is given too."""
    esc = html_escape
    title = title if title is not None else f"{esc(_held(pol))} | 2020 - Present"
    head = headline if headline is not None else f"{esc(pol['prefix'])} | Example Scope"
    summary = summary or ("Builds LLM agents for widget plants on the side. Twelve years shipping "
                          "widget software, leading one crew.")
    bullets = bullets or ["Lead a small crew of four on the widget console.",
                          "Rolled out LLM coding assistants for the crew.",
                          "Run the release train for the console.", "Wrote the runbook.",
                          "Kept the build green every week."]
    if para is None:
        para = SYNTH_PARA if entries is None else ""
    entries = entries or []
    if priors is None:
        priors = [("Co0", esc(_held(pol, last=True)), "2010 - 2011", "Kept a prior role short.")]
    key, value = first_row or (pol["skills_label"],
                               "LLM agents, LangChain, prompt caching, Widgetron (eval harness)")
    ent = "".join(f'<div class="prior"><span class="name">{n}</span> <span class="t">| {lab}'
                  f'</span></div><div class="pdesc">{d}</div>' for n, lab, d in entries)
    pri = "".join(f'<div class="prior"><span class="name">{o}</span> <span class="t">| {t} |'
                  f'</span> <span class="d">{d}</span></div><div class="pdesc">{x}</div>'
                  for o, t, d, x in priors)
    lis = "".join(f"<li>{b}</li>" for b in bullets)
    secs = {
        "summary": f'<h2>Summary</h2><p class="summary">{summary}</p>',
        "current": (f"<h2>{esc(pol['current'])}</h2>"
                    '<div class="org"><span class="name">ExampleCo</span> '
                    '<span class="desc">- example platforms</span></div>'
                    f'<div class="role">{title}</div><ul>{lis}</ul>'
                    + (pri if priors_under_current else "")),
        "projects": (f"<h2>{esc(projects_heading or pol['projects'])}</h2>"
                     + (f'<div class="pdesc">{para}</div>' if para else "") + ent),
        "earlier": f"<h2>{esc(pol['earlier'])}</h2>{'' if priors_under_current else pri}",
        "skills": (f"<h2>{esc(pol['skills'])}</h2><div class=\"skills\"><div class=\"row\">"
                   f"<div class=\"k\">{esc(key)}</div><div class=\"v\">{value}</div></div>"
                   '<div class="row"><div class="k">Backend</div><div class="v">Example</div>'
                   "</div></div>"),
        "edu": '<h2>Education &amp; Languages</h2><div class="meta">B.Sc. Example</div>',
    }
    return ("<!DOCTYPE html><html><head><title>fixture</title></head><body>\n"
            f'<h1>FIXTURE</h1><div class="headline">{head}</div>\n'
            '<div class="contact">City | a@b.co</div>\n'
            + "\n".join(secs[k] for k in order) + "\n</body></html>")


def lines_for(units: list[str], per_unit: list[int]) -> list[dict]:
    """Synthetic render lines: each unit split into the given number of printed lines."""
    out = []
    for u, n in zip(units, per_unit):
        w = u.split()
        step = max(1, -(-len(w) // n))
        out += [{"text": " ".join(w[k:k + step]), "page": 1} for k in range(0, len(w), step)]
    return out


# The invented ledger N1's self-test rows read: its figures, never any candidate's.
N1_LEDGER = """# Fact ledger (self-test fixture)

## 2. Confirmed facts

### Identity

11+ years building software; leading teams since 2018, so 7+ years leading. Every answer
under 30 words.

### Exampleco — Team Lead | 2018 – Present

- Trimmed nightly build time by 30% after moving the tests onto a shared cache.

### Permitted numbers

- `11+` (*11+ years building software*)
- `7+` (*7+ years leading*)
- `30%` (*trimmed nightly build time by 30%*)

## 3. Prohibitions

*(No prohibitions recorded yet.)*

## 5. Open questions

- [ ] none
"""


def self_test(playbook: str | None) -> int:
    """Every fixture page goes into one directory under $TMPDIR, removed when the test ends,
    pass or fail: a run used to leave about sixty cv-selftest-* directories behind."""
    import shutil
    import tempfile
    root = tempfile.mkdtemp(prefix="cv-selftest-")
    try:
        return _self_test(playbook, root)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _self_test(playbook: str | None, root: str) -> int:
    ok = True

    def check(label: str, condition: bool, detail: str = "") -> None:
        nonlocal ok
        if not condition:
            ok = False
        print(f"  {'ok  ' if condition else 'FAIL'} {label}" + (f"   {detail}" if detail else ""))

    made = [0]

    def page(html: str) -> str:
        made[0] += 1
        p = os.path.join(root, f"fixture-{made[0]}.html")
        open(p, "w", encoding="utf-8").write(html)
        return p

    print("gate.py --self-test")
    print("-" * 78)
    print("1. banned-term positive control (every compiled pattern must fire)")
    try:
        bans = C.playbook_bans(playbook)
    except C.LedgerError as e:
        bans = []
        check("playbook prohibitions loaded", False, str(e))
    hard = [b for b in bans if b["kind"] == "BAN"]
    soft = [b for b in bans if b["kind"] == "CHECK"]
    # The positive control below validates whatever was parsed, so on a §3 that parsed to
    # nothing it has nothing to fail on and the self-test printed PASS. An empty section that
    # says so ('*(No prohibitions recorded yet.)*', a fresh ledger) is 0 bans on purpose; the
    # matcher itself is still proved below on the synthetic BAN_DECOYS.
    try:
        marked_empty = not bans and C.prohibitions_marked_empty(playbook)
    except C.LedgerError:
        marked_empty = False
    if marked_empty:
        check("the prohibitions section parsed to at least one BAN", True,
              "0 BAN: the section carries the empty marker (no prohibitions recorded yet); the "
              "matcher is proved on the synthetic decoys in 3.")
    else:
        check("the prohibitions section parsed to at least one BAN", bool(hard), f"{len(hard)} BAN")
    if bans:
        print(f"       parsed {len(hard)} BAN + {len(soft)} CHECK strings from "
              f"{os.path.basename(C.playbook_path(playbook))}")
        silent = []
        for b in hard:
            probe = b["term"].replace("...", "the thing").replace("…", "the thing")
            sentence = f"The page claims {probe} in a bullet."
            if not C.scan_bans(sentence, [b]):
                silent.append(b["term"])
        check(f"all {len(hard)} BAN patterns fire against their own probe sentence",
              not silent, ("silent: " + "; ".join(repr(t) for t in silent[:6])) if silent else "")
        # One combined sentence per family, so a whole family cannot go dark at once.
        fams: dict[str, list[dict]] = {}
        for b in hard:
            fams.setdefault(b["family"], []).append(b)
        dark = []
        for fam, items in fams.items():
            blob = " ; ".join(
                i["term"].replace("...", "the thing").replace("…", "the thing") for i in items
            )
            if len(C.scan_bans(blob, items)) != len(items):
                dark.append(fam)
        check(f"all {len(fams)} prohibition families fire inside one injected sentence",
              not dark, ("dark: " + ", ".join(dark)) if dark else "")
        # A ### subsection that parses to nothing is a family the scan silently lost - the
        # NOT YET TRUE block did exactly that for weeks. Only the prose-only marker excuses it.
        # Prose entries do not count: a table that lost its bold parses to prose CHECKs only,
        # which the gate reads and never scans.
        empty = [f["family"] for f in C.ban_families(playbook)
                 if not f.get("scannable") and not f["prose_only"]]
        check("every ### subsection of the prohibitions yields a scannable entry or is marked "
              "prose-only",
              not empty, ("silent: " + "; ".join(empty)) if empty else
              f"{len(C.ban_families(playbook))} subsections")

    print("2. substring false positives (each one wasted a real run)")
    for hay, needle in DECOYS_NEGATIVE:
        n = C.term_count(hay, needle)
        check(f"{needle!r} not found in {hay!r}", n == 0, f"got {n}")

    print("3. inflection false negatives (the other direction)")
    for hay, needle in DECOYS_POSITIVE:
        n = C.term_count(hay, needle)
        check(f"{needle!r} found in {hay!r}", n > 0, f"got {n}")
    for entry, hay, want in BAN_DECOYS:
        got = bool(C.scan_bans(hay, [{"kind": "BAN", **entry}]))
        check(f"ban {entry['term']!r}{' (plural-only)' if entry.get('plural_only') else ''} "
              f"{'fires on' if want else 'stays off'} {hay!r}", got == want)
    scoped = {"term": "Widgetron", "kind": "BAN", "scope": "project"}
    check("a project-scoped ban stays off a page that names it outside the project block",
          not C.scan_bans({"page": "Widgetron here", "project": "", "current": ""}, [scoped]))
    check("... and fires inside the project block",
          bool(C.scan_bans({"page": "Widgetron", "project": "Widgetron", "current": ""}, [scoped])))

    print("4. measurement invariants")
    tmp = os.path.join(root, "probe.html")
    open(tmp, "w", encoding="utf-8").write(SELFTEST_HTML)
    s = C.Source(tmp)
    check("comments stripped before counting <strong>",
          s.strong_total == 0 and s.strong_total_raw == 1,
          f"nocomment={s.strong_total} raw={s.strong_total_raw}")
    # R3's own property was left on a literal count after R2's was fixed, and no probe covered
    # it - so the gate reported 0 bold in a summary holding six. Probe every property the rules
    # actually read, not just the one the bug was found in.
    bolded = re.sub(r'(<p class="summary">)(\w+)', r'\1<strong class="hl">\2</strong>',
                    SELFTEST_HTML, count=1)
    check("R3 counts <strong> carrying an attribute", C.Source(page(bolded)).strong_in_summary == 1)
    btag = re.sub(r'(<p class="summary">)(\w+)', r'\1<b>\2</b>', SELFTEST_HTML, count=1)
    check("R3 counts <b> as well (and <br> is not bold)",
          C.Source(page(btag)).strong_in_summary == 1 and not C.STRONG_OPEN.search("<br><body>"))

    b_long = s.bullets[0]
    by_bullet = C.overlap_pct(s.summary, b_long)
    by_summary = C.overlap_pct(b_long, s.summary)
    check("overlap denominator is the bullet, not the summary",
          by_bullet > by_summary, f"bullet-denominated {by_bullet:.0f}% vs {by_summary:.0f}%")
    check("tag-stripped semicolon still matches (the \\s* bug)",
          bool(C.TWO_CLAUSE.search(s.pdesc[0]))
          and re.search(r"\w\s+;", s.pdesc[0]) is not None,
          repr(s.pdesc[0][:60]))
    check("a naive \\w; would have missed it", re.search(r"\w;", s.pdesc[0]) is None)
    check("tag strip inserts a space, so neighbours do not weld",
          "MobileReact" not in s.text and "Backend Node.js" in s.text)
    check("headline tech harvested from the document's own skills rows",
          sorted(s.headline_tech()) == ["Kubernetes", "Node.js", "PostgreSQL"],
          str(s.headline_tech()))
    check("stem folds plurals and possessives",
          C.stem("SDKs") == C.stem("SDK's") == C.stem("sdk") == "sdk")
    check("headline segments: spaced '/' and '·' split, 'CI/CD' does not",
          C.HEADLINE_SEP.findall("Lead / Delivery · People | CI/CD End-to-End") != []
          and len(C.HEADLINE_SEP.findall("Lead / Delivery · People | CI/CD End-to-End")) == 3)
    check("headline segments: a spaced ASCII ' - ' splits too, 'End-to-End' does not",
          len(C.HEADLINE_SEP.findall("Lead - Delivery - Testing Bar - People End-to-End")) == 3)
    check("content words drop a sentence-final period ('worldwide.' is 'worldwide')",
          C.content_words("sold worldwide.") == C.content_words("sold worldwide")
          and "node.js" in C.content_words("on Node.js."))

    print("5. new shape rules on synthetic fixtures (each FAILS the bad case, PASSES the repair)")
    filler = ["Kept the release train moving for the platform group.", "Wrote the runbook.",
              "Reviewed the code every day.", "Ran the planning sessions for the product."]

    def status(bullets, rid, **kw):
        bans = kw.get("bans", [])
        rep = measure(page(fixture_html(bullets, **{k: v for k, v in kw.items()
                                                    if k in ("pdescs", "summary", "project",
                                                             "org", "skills")})),
                      kw.get("lines"), bans, numbers=kw.get("numbers"), ledger_scan=bool(bans))
        return _row(rep, rid)["status"]

    check("R10 'Lead X, owning Y.' in bullet 1 FAILS",
          status(["Lead a small crew of four, owning the release process."] + filler, "R10") == C.FAIL)
    check("R10 'Lead X. Own Y.' PASSES",
          status(["Lead a small crew of four. Own the release process."] + filler, "R10") == C.PASS)
    check("R10 three tails in the role FAIL even outside bullet 1",
          status(filler + ["Built a tool, saving time.", "Ran a service, cutting cost.",
                           "Set a rule, keeping order."], "R10") == C.FAIL)
    check("R10 the noun-ing list is not a tail ('monitoring, alerting')",
          status(["Own the stack, including monitoring, alerting and logging."] + filler,
                 "R10") == C.PASS)
    check("R10 an -ing list outside R10_NOUNS is not a tail either (', tracing, profiling and')",
          status(["Run the cluster, with metrics, tracing, profiling and alerting in place."]
                 + filler, "R10") == C.PASS)
    check("R10 a coordinated tail after the main clause still FAILS (', owning and operating')",
          status(["Lead a small crew of four, owning and operating the release process."]
                 + filler, "R10") == C.FAIL)
    check("Q1 'from design through production' FAILS",
          status(filler + ["Run the services from design through production readiness."],
                 "Q1") == C.FAIL)
    check("Q1 the same bullet without the arc PASSES",
          status(filler + ["Run the services in production."], "Q1") == C.PASS)
    built = ["Built a parser.", "Build the queue.", "Built the cache layer.", "Wrote a plan."]
    check("R8 'Built / Build / Built' is one lemma x3 and FAILS",
          status(built, "R8") == C.FAIL)
    check("R8 the repaired opener set PASSES",
          status(["Built a parser.", "Own the queue.", "Built the cache layer.", "Wrote a plan."],
                 "R8") == C.PASS)
    check("R8b two adjacent same-lemma openers WARN",
          status(["Built a parser.", "Builds the queue.", "Own the cache.", "Wrote a plan."],
                 "R8b") == C.WARN)
    three_led = ["Led a group of four.", "Led the mobile work.", "Led a rebuild.", "Kept a log."]
    check("R9b three prior roles opening 'Led' FAIL",
          status(filler, "R9b", pdescs=three_led) == C.FAIL)
    check("R9b two of them PASS",
          status(filler, "R9b", pdescs=["Led a group of four.", "Ran the mobile work.",
                                        "Led a rebuild.", "Kept a log."]) == C.PASS)
    nine = [f"Bullet number {w} carries enough words to wrap onto a second printed line here."
            for w in ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")]
    shorts = ["Wrote the runbook.", "Ran the planning.", "Set the bar."]
    proj = "A small project with a plain description."
    page_lines = lambda bl, per: lines_for(bl + [proj], per + [1])  # noqa: E731
    check("E5 nine equal two-line bullets in a row FAIL",
          status(nine + shorts, "E5", lines=page_lines(nine + shorts, [2] * 9 + [1] * 3)) == C.FAIL)
    mixed = nine[:4] + shorts[:1] + nine[4:8] + shorts[1:] + nine[8:]
    check("E5 the same bullets reordered into runs of 4 or fewer PASS",
          status(mixed, "E5", lines=page_lines(mixed, [2, 2, 2, 2, 1, 2, 2, 2, 2, 1, 1, 2])) == C.PASS)
    check("E6 fewer than three one-line bullets FAIL",
          status(nine[:6] + shorts[:2], "E6", lines=page_lines(nine[:6] + shorts[:2],
                                                              [2] * 6 + [1] * 2)) == C.FAIL)
    check("E6 three one-line bullets PASS",
          status(nine[:6] + shorts, "E6", lines=page_lines(nine[:6] + shorts,
                                                          [2] * 6 + [1] * 3)) == C.PASS)
    # N1's mechanism is proved on an invented ledger, so the rows below hold for any candidate's
    # figures; the user's own ledger only has to load (and may carry no Permitted numbers).
    try:
        own = C.ledger_numbers(playbook)
        check("ledger §2 figures loaded for N1", True,
              f"{len(own['allow'])} figures in §2, "
              + (f"{len(own['permitted'])} permitted" if own.get("subsection") else
                 "no '### Permitted numbers' subsection (every §2 figure warns on a page)"))
        if not own.get("subsection"):
            print("  SKIP N1 the ledger's own Permitted numbers: it has no '### Permitted numbers' "
                  "subsection; the synthetic rows below still run")
    except C.LedgerError as e:
        check("ledger §2 figures loaded for N1", False, str(e))
    synth = os.path.join(root, "n1-ledger.md")
    open(synth, "w", encoding="utf-8").write(N1_LEDGER)
    numbers = C.ledger_numbers(synth)
    if numbers:
        check("N1 'Cut p95 latency by 40% across 30 services.' FAILS on a figure §2 never states",
              status(["Cut p95 latency by 40% across 30 services."] + filler, "N1",
                     numbers=numbers) == C.FAIL)
        check("N1 a page carrying only Permitted numbers PASSES",
              status(["Trimmed nightly build time by 30%."] + filler, "N1",
                     summary="11+ years building software, 7+ of them as a team lead.",
                     numbers=numbers) == C.PASS)
        check("N1 skips versions, ratios and names (SAML 2.0, 1:1s, S3, EC2)",
              status(["Shipped SAML 2.0 login, runs 1:1s, stores files in S3 on EC2."] + filler,
                     "N1", numbers=numbers) == C.PASS)
        check("N1 skips a whole-number version after a technology the skills rows name",
              status(["Moved the reports onto Widgetbase 16."] + filler, "N1",
                     skills="Widgetbase, Python", numbers=numbers) == C.PASS)
        # A figure is a value AND a unit. Before this, a Permitted `11+ years` licensed
        # "11 engineers", and any §2 figure ("under 30 words") licensed "30 services".
        check("N1 a Permitted value beside another unit FAILS ('11 engineers' vs `11+ years`)",
              status(["Ran a group of 11 engineers."] + filler, "N1",
                     numbers=numbers) == C.FAIL)
        check("N1 a value §2 states only for something else FAILS ('30 services')",
              status(["Cut p95 latency across 30 services."] + filler, "N1",
                     numbers=numbers) == C.FAIL)
        check("N1 a modifier or a bare 'team of N' does not hide the unit ('11 senior "
              "engineers', 'a team of 11')",
              status(["Hired 11 senior engineers."] + filler, "N1", numbers=numbers) == C.FAIL
              and status(["Led a team of 11."] + filler, "N1", numbers=numbers) == C.FAIL)
    org = "glass furnace controllers sold to bottling plants across three continents"
    check("E1 a summary that restates the org line FAILS",
          status(filler, "E1", org=org,
                 summary="Twelve years on glass furnace controllers sold to bottling plants "
                         "across three continents.") == C.FAIL)
    check("E1 the same summary saying what the work was PASSES",
          status(filler, "E1", org=org,
                 summary="Twelve years leading the team behind the controllers, from the "
                         "firmware up to the operator screens.") == C.PASS)
    scoped = [{"term": "Widgetron", "kind": "BAN", "scope": "project", "family": "fixture"}]
    check("B1 a project-scoped ban FAILS the page that names it in the project block",
          status(filler, "B1", bans=scoped, project="Runs on a Widgetron cluster.") == C.FAIL)
    check("B1 the same ban PASSES a page that names it only in a current-role bullet",
          status(filler + ["Moved the reports onto a Widgetron cluster."], "B1",
                 bans=scoped) == C.PASS)
    # An employer Scope follows the org name, not the "Present" date: when the employer
    # becomes a prior role, its bans must not move onto the next employer's bullets.
    emp = [{"term": "Widgetron", "kind": "BAN", "scope": "exampleco", "family": "fixture"}]
    check("B1 an employer-scoped ban FAILS the employer's current-role bullet",
          status(filler + ["Moved the reports onto a Widgetron cluster."], "B1",
                 bans=emp) == C.FAIL)
    prior_emp = [{**emp[0], "scope": "co0"}]
    check("... and follows the employer into a prior role, off the current role's bullets",
          status(filler, "B1", bans=prior_emp, pdescs=["Ran a Widgetron cluster."]) == C.FAIL
          and status(filler + ["Moved the reports onto a Widgetron cluster."], "B1",
                     bans=prior_emp) == C.PASS)
    html = fixture_html(filler, contact="City | he his him").replace(
        "<title>fixture</title>", "<title>his CV, by him</title>")
    pron = C.Source(page(html))
    probes = [{"term": "he", "kind": "BAN"}, {"term": "his", "kind": "BAN"}]
    hits = C.scan_bans(pron.blocks(), probes)
    check("a pronoun in the contact line or <head> is not body text", not hits, str(hits))
    pron2 = C.Source(page(fixture_html(filler, summary="Twelve years; he leads one team.")))
    check("... and the same pronoun in the summary IS", bool(C.scan_bans(pron2.blocks(), probes)))

    print("6. printed-line arithmetic on a real render")
    try:
        r = C.render(tmp, min_chars=200)   # the fixture is a stub, not a two-page CV
        pl, covered = C.printed_lines_for(s.bullets, r["lines"], detail=True)
        check("every bullet was located in the rendered text layer", all(v > 0 for v in pl), str(pl))
        check("per-bullet counts sum to the distinct lines they cover",
              sum(v for v in pl if v > 0) == covered, f"sum {sum(pl)} vs covered {covered}")
        check("the rendered text layer is not the near-empty DNS-failure PDF", r["chars"] > 200,
              f"{r['chars']} chars")
    except SystemExit as e:
        check("render available for the printed-line check", False, str(e))

    print("7. the AI-first layout (L1-L8, ledger §6) and the except-entry scope")
    try:
        pol = C.layout_policy(playbook)
    except C.LedgerError as e:
        pol = None
        check("ledger §6 layout bullets readable", False, str(e))
    if pol:
        print(f"       §6 layout: prefix {pol['prefix']!r}; {pol['current']!r} · "
              f"{pol['projects']!r} · {pol['earlier']!r}; first row {pol['skills_label']!r}")
    else:
        print("       the ledger sets no AI-first layout: L1-L7 are tested on a synthetic one")
    P = pol or SYNTH_POLICY

    def lrep(lines=None, master_para=SYNTH_PARA, **kw):
        return measure(page(ai_first_html(P, **kw)), lines, [], ledger_scan=False, layout=P,
                       master_para=master_para)

    def lstat(rid, lines=None, **kw):
        return _row(lrep(lines, **kw), rid)["status"]

    good = lrep()
    off = {r["id"]: r["status"] for r in good.rows
           if r["id"][:1] == "L" and r["status"] != C.PASS and r["id"] != "L4"}
    check("the AI-first fixture passes L1-L3 and L5-L7 source-only", not off, str(off))
    l4 = _row(good, "L4")
    check("... L4's source half passes and its page-1 half is an asked-for SKIP under --no-render",
          l4["status"] == C.SKIP and l4.get("requested") is True, f"{l4['status']} {l4['note']}")
    check("... and it passes E7 and E8 (no summary phrase from bullets 1-3, no restated skill)",
          _row(good, "E7")["status"] == C.PASS and _row(good, "E8")["status"] == C.PASS,
          f"E7 {_row(good, 'E7')['note']!r} E8 {_row(good, 'E8')['note']!r}")
    on_p1 = [{"text": P["projects"].upper(), "page": 1},
             {"text": "Built personal widget agents in a learning project: LLM agents on",
              "page": 1}]
    on_p2 = [{"text": "x", "page": 1}] + [{**ln, "page": 2} for ln in on_p1]
    check("L4 rendered: the heading and the paragraph on page 1 PASS; on page 2 FAIL",
          lstat("L4", lines=on_p1) == C.PASS and lstat("L4", lines=on_p2) == C.FAIL)
    mention = {"text": "Built personal widget agents in a learning project, on the side.",
               "page": 1}
    r4 = _row(lrep(lines=[mention, on_p1[0], {**on_p1[1], "page": 2}]), "L4")
    check("L4 rendered: the paragraph's opening words on a page-1 line above the heading do not "
          "count; the heading on page 1 with the paragraph on page 2 FAILS",
          r4["status"] == C.FAIL and "no page-1 line after" in r4["note"]
          and lstat("L4", lines=[mention] + [{**x, "page": 2} for x in on_p1]) == C.FAIL,
          r4["note"])
    wrapped = [on_p1[0], {"text": "Built personal widget", "page": 1},
               {"text": "agents in a learning project: LLM agents on LangChain,", "page": 1},
               {"text": "prompt caching and a Widgetron eval harness.", "page": 2}]
    check("L4 rendered: the opening words wrapped onto a second printed line, and the "
          "paragraph's end on page 2, PASS (only its start needs page 1)",
          lstat("L4", lines=wrapped) == C.PASS)
    yr = C.project_entries('<div class="prior"><span class="name">Widget Copilot</span> '
                           '<span class="t">| Personal project</span> <span class="d">2025</span>'
                           '</div><div class="pdesc">A thing.</div>')[0]
    check("L4 rendered: the title line it looks for is the name and the label, without a year",
          title_line(yr) == "Widget Copilot | Personal project"
          and page1_misses([on_p1[0], {"text": "Widget Copilot | Personal project 2025",
                                       "page": 1}], P["projects"], title_line(yr)) == "",
          title_line(yr))

    def with_section(html: str, heading: str, name: str, label: str, desc: str) -> str:
        """The page with one more projects-type section, placed before the prior-role one."""
        anchor = f"<h2>{html_escape(P['earlier'])}</h2>"
        assert html.count(anchor) == 1, anchor
        return html.replace(anchor, f"<h2>{html_escape(heading)}</h2><div class=\"prior\"><span "
                                    f"class=\"name\">{name}</span> <span class=\"t\">| {label}"
                                    f"</span></div><div class=\"pdesc\">{desc}</div>\n" + anchor, 1)

    def sstat(html: str, rid: str) -> str:
        return _row(measure(page(html), None, [], ledger_scan=False, layout=P), rid)["status"]

    side = ("Side Thing", "Personal project", "A side thing.")
    check("L4 two projects headings FAIL: the same heading twice, or another projects heading",
          sstat(with_section(ai_first_html(P), P["projects"], *side), "L4") == C.FAIL
          and sstat(with_section(ai_first_html(P), "Other Projects", *side), "L4") == C.FAIL)
    check("L4 a paragraph carrying 'Present' FAILS (a range to Present reads as a job), and so "
          "does an entry's title line dated to Present",
          lstat("L4", para="Built personal widget agents, 2025 - Present.") == C.FAIL
          and lstat("L4", entries=[("Widget Copilot", "Personal project | 2025 - Present",
                                    "A thing.")]) == C.FAIL)
    pre = html_escape(P["prefix"])
    check("L1 a headline without the fixed prefix FAILS",
          lstat("L1", headline="Example Role | Example Scope") == C.FAIL)
    check("L1 the prefix with no per-ad segment FAILS, and with two segments FAILS",
          lstat("L1", headline=pre) == C.FAIL and lstat("L1", headline=pre + " |") == C.FAIL
          and lstat("L1", headline=pre + " | One / Two") == C.FAIL)
    check("L2 an AI term only in summary sentence 2 FAILS",
          lstat("L2", summary="Twelve years shipping widget software. Builds LLM agents on the "
                              "side.") == C.FAIL)
    check("L3 an AI term only in bullet 4 FAILS",
          lstat("L3", bullets=["Lead a small crew of four.", "Run the release train.",
                               "Wrote the runbook.", "Rolled out LLM coding assistants."])
          == C.FAIL)
    check("L4 a page without the projects heading FAILS",
          lstat("L4", projects_heading="Side Things") == C.FAIL)
    check("L4 the projects section below the prior-role heading FAILS",
          lstat("L4", order=("summary", "current", "earlier", "projects", "skills", "edu"))
          == C.FAIL)
    r4e = _row(lrep(entries=[("Widget Copilot", "Personal learning project", "A thing.")]), "L4")
    check("L4 per-project entries FAIL even when labelled personal (the layout keeps "
          "one paragraph); a paragraph saying neither 'personal' nor 'learning project' FAILS; "
          "no paragraph FAILS; two paragraphs FAIL",
          r4e["status"] == C.FAIL and "per-project entr" in r4e["note"]
          and lstat("L4", para="Built widget agents: LLM agents on LangChain, prompt caching and "
                               "a Widgetron eval harness.") == C.FAIL
          and lstat("L4", para="") == C.FAIL and lstat("L4", entries=[]) == C.FAIL
          and lstat("L4", para=SYNTH_PARA + '</div><div class="pdesc">A second one, personal.')
          == C.FAIL, r4e["note"])
    check("L5 prior roles under the current-role heading FAIL",
          lstat("L5", priors_under_current=True,
                order=("summary", "current", "projects", "skills", "edu")) == C.FAIL)
    check("L5 a page with no prior roles PASSES", lstat("L5", priors=[]) == C.PASS)
    r5 = _row(lrep(priors=[("Side Thing", "Personal learning project", "2024 - 2025",
                            "A side thing in production for customers.")]), "L5")
    check("L5 an entry labelled personal under the prior-role heading FAILS (it would pass the "
          "project-scoped bans), and a labelled entry in a second projects section FAILS too",
          r5["status"] == C.FAIL and "'Side Thing'" in r5["note"]
          and sstat(with_section(ai_first_html(P), "Other Projects", *side), "L5") == C.FAIL,
          r5["note"])
    check("L6 a first skills row under another label FAILS",
          lstat("L6", first_row=("Example Other", "LLM agents, LangChain")) == C.FAIL)
    r6 = _row(lrep(first_row=(P["skills_label"], "LLM agents, Widgetbase, Pinecone")), "L6")
    check("L6 an unbacked token FAILS and the note names it",
          r6["status"] == C.FAIL and "'Pinecone'" in r6["note"] and "'Widgetbase'" in r6["note"],
          r6["note"])
    check("L6 the backing rule: the token, its head, then all of its name runs",
          token_backing("Widgetron (eval harness)", "built Widgetron") == "head"
          and token_backing("LLM-as-judge", "an LLM judge") is None
          and (token_backing("order sync between ERPs and partner APIs",
                             "ERP adapters behind an API gateway") or "").startswith("names")
          and token_backing("agentic workflows", "agent flows") is None
          and token_backing("prompt engineering", "prompt-engineering standards") == "token")
    parts = (f"Production work came first. {_SEG} Rolled out Claude Code to the crew; an agent "
             f"calls internal APIs through an SDK. {_SEG} Ran OpenAI agents over LLM tooling for "
             f"enterprises and their platforms, with an LLM-as-judge vote.")
    thin = ("Claude API", "Claude Agent SDK", "OpenAI Agents SDK", "Production LLM systems",
            "Enterprise LLM platforms", "Enterprise platforms")
    backed = {t: token_backing(t, parts) for t in thin}
    check("L6 a run of names backs only as one phrase: " + ", ".join(repr(t) for t in thin)
          + " stay unbacked on a page that names only their parts",
          not any(backed.values()), str({k: v for k, v in backed.items() if v}))
    check("... while 'Claude Code agent skills' is backed by 'Claude Code' and 'LLM-as-judge "
          "evals' by 'LLM-as-judge'",
          token_backing("Claude Code agent skills", parts) == "names: Claude Code"
          and token_backing("LLM-as-judge evals", parts) == "names: LLM-as-judge")
    hyph = ("LLM-powered search", "AI-driven analytics", "MCP-based agent orchestration")
    named = f"Built LLM search. {_SEG} Ran AI analytics for the crew. {_SEG} An MCP server."
    hb = {t: token_backing(t, named) for t in hyph}
    check("... and a hyphenated name stays whole: " + ", ".join(repr(t) for t in hyph)
          + " stay unbacked on a page that names only LLM, AI and MCP",
          not any(hb.values()), str({k: v for k, v in hb.items() if v}))
    check("... and one ordinary capitalised word backs only when it is capitalised mid-sentence "
          "('Widgetron fleet' yes; 'Production systems' after a full stop, no), run by run "
          "('Production & Enterprise platforms' no)",
          token_backing("Widgetron services", "Ran the Widgetron fleet.") == "names: Widgetron"
          and token_backing("Production systems", "Built it. Production work came after.")
          is None
          and token_backing("Production & Enterprise platforms",
                            "Built it. Enterprise work came after. Production too.") is None
          and token_backing("Widgetron & Gadgetron", "Ran the Widgetron fleet and the Gadgetron "
                                                     "board.") == "names: Widgetron, Gadgetron")
    r6t = _row(lrep(summary="Builds LLM agents with Claude Code over internal APIs and an "
                            "agent SDK. Production work for enterprises.",
                    first_row=(P["skills_label"], "LLM agents, Claude API, Claude Agent SDK, "
                                                  "Production LLM systems")), "L6")
    check("L6 on a page: 'Claude API', 'Claude Agent SDK' and 'Production LLM systems' FAIL and "
          "are named",
          r6t["status"] == C.FAIL and all(f"'{t}'" in r6t["note"] for t in
                                          ("Claude API", "Claude Agent SDK",
                                           "Production LLM systems")), r6t["note"])
    held = _held(P)
    hk = {C.title_key(t) for t in P.get("titles") or []}
    pos_l = positioning(P["prefix"], hk)
    pos = pos_l[0] if pos_l else ""
    check("L7 the positioning words are the pieces of §6's prefix, split at ' & ' or ' and ', "
          "that are not a held title; a prefix that is only a held title gives none",
          len(pos_l) == 1 and pos != P["prefix"] and positioning("X Y and Z") == ["X Y", "Z"]
          and positioning("X Y &amp; Z", {C.title_key("Z")}) == ["X Y"]
          and positioning("Solo Words") == ["Solo Words"] and positioning(held, hk) == [],
          repr(pos_l))
    only = dict(P, prefix=held)
    ronly = _row(measure(page(ai_first_html(only)), None, [], ledger_scan=False, layout=only),
                 "L7")
    check("L7 a §6 prefix that is only a held title polices no role line: the fixture PASSES",
          ronly["status"] == C.PASS, ronly["note"])
    check("L7 the positioning words on the current role line FAIL",
          lstat("L7", title=f"{html_escape(pos)} | 2020 - Present") == C.FAIL)
    variants = [pos.lower(), "-".join(pos.split()), "".join(pos.split())]
    check("L7 ... and on a project label, in any case, hyphenated or joined, FAIL",
          all(lstat("L7", entries=[("Widget Copilot", f"Personal project: {html_escape(v)}",
                                    "A thing.")]) == C.FAIL for v in variants), str(variants))
    check("L7 a title folded into the positioning words on a prior role FAILS",
          lstat("L7", priors=[("Co0", "-".join(pos.split()) + "ing Lead", "2010 - 2011",
                               "Kept it short.")]) == C.FAIL)
    never = ("GenAI Engineer", "AI/ML Engineer", "Artificial Intelligence Engineer",
             "AI Engineering Lead")
    r7 = {t: _row(lrep(title=f"{t} | 2020 - Present"), "L7") for t in never}
    check("L7 a title §2 never records FAILS and is named: " + ", ".join(never),
          all(r["status"] == C.FAIL and repr(t) in r["note"] for t, r in r7.items()),
          "; ".join(f"{t}: {r['status']}" for t, r in r7.items()))
    check("L7 a held title in another case PASSES; '&' and 'and' fold; the headline is exempt",
          lstat("L7", title=f"{html_escape(held.upper())} | 2020 - Present") == C.PASS
          and C.title_key("Widget & Gadget Lead") == C.title_key("widget  and Gadget LEAD")
          and lstat("L7") == C.PASS)
    hl = html_escape(_held(P, last=True))
    rn = _row(lrep(priors=[("Co0", f'<span class="nb">{hl}</span> and {html_escape(pos)}',
                            "2010 - 2011", "Kept it short.")]), "L7")
    nb = C.project_entries('<div class="prior"><span class="name">Widget Copilot</span> '
                           '<span class="t">| <span class="nb">Hands-on</span> personal project'
                           '</span> <span class="d">2025</span></div><div class="pdesc">A thing.'
                           '</div>')[0]
    check("L7 reads span.t to its own closing tag: text after a nested span, on a prior role or "
          "a project label, is checked and FAILS; L4's title line keeps it too",
          rn["status"] == C.FAIL
          and lstat("L7", entries=[("Widget Copilot", f'<span class="nb">Hands-on</span> '
                                    f'personal project as {html_escape(pos)}', "A thing.")])
          == C.FAIL and title_line(nb) == "Widget Copilot | Hands-on personal project",
          rn["note"] + " / " + title_line(nb))
    bare_t = f'<span class="t">| {hl} |</span> '
    base = ai_first_html(P)
    assert base.count(bare_t) == 1, bare_t
    rb = _row(measure(page(base.replace(bare_t, "", 1)), None, [], ledger_scan=False, layout=P),
              "L7")
    check("L7 a prior role printed with no span.t FAILS closed, as an empty one does",
          rb["status"] == C.FAIL and "no title" in rb["note"]
          and lstat("L7", priors=[("Co0", "", "2010 - 2011", "Kept it short.")]) == C.FAIL,
          rb["note"])
    if pol:
        check("the ledger's §2 role headings give the held titles L7 reads",
              bool(pol.get("titles")), f"{len(pol.get('titles') or [])} titles")
    r8 = _row(lrep(para=SYNTH_PARA.replace("prompt caching", "prompt caching, a Gizmotron 2 "
                                                             "cache on fast-path.io")), "L8")
    check("L8 tokens the master's paragraph lacks WARN and are named ('Gizmotron', '2', "
          "'fast-path.io'); the master's own paragraph reads 0 ok",
          r8["status"] == C.WARN and r8["value"] == 3
          and all(repr(t) in r8["note"] for t in ("Gizmotron", "2", "fast-path.io"))
          and _row(lrep(), "L8")["status"] == C.PASS and _row(lrep(), "L8")["value"] == 0,
          r8["note"])
    check("L8 with no master paragraph is a SKIP (asked for), never a FAIL",
          _row(lrep(master_para=None), "L8")["status"] == C.SKIP
          and _row(lrep(master_para=None), "L8").get("requested") is True)
    check("L8 tokens: a capitalised name, an acronym, a digit, a hyphen compound and a dotted "
          "name count; a sentence-opening verb, lower-case prose and stop words do not; "
          "'APIs' folds onto 'API'",
          para_tokens("Built personal agents with the crew. Also a tool-use loop on claude.ai, "
                      "an LLM judge and Gizmo 2 over internal APIs.")
          == ["tool-use", "claude.ai", "LLM", "Gizmo", "2", "APIs"]
          and extra_tokens("Ran the API gateway.", "Built it over internal APIs.") == [],
          str(para_tokens("Built personal agents with the crew. Also a tool-use loop on "
                          "claude.ai, an LLM judge and Gizmo 2 over internal APIs.")))
    check("L2 an abbreviation opening a bracket, or 'vs.', does not end summary sentence 1",
          lstat("L2", summary="Covers the crew's tooling (e.g. LLM agents) and its review loop. "
                              "Twelve years.") == C.PASS
          and lstat("L2", summary="Weighs hand-written code vs. LLM output in review. Twelve "
                                  "years.") == C.PASS
          and C.sentences("A plan (i.e. a draft) here. Then more.")[0] == "A plan (i.e. a draft) "
                                                                          "here."
          and len(C.sentences("Built it. Then shipped it on Node.js. Done.")) == 3)
    legacy = measure(page(ai_first_html(P, headline="Example Role | Example Scope")), None, [],
                     ledger_scan=False, layout_skip=("not measured: --legacy-layout", True))
    lrows = [r for r in legacy.rows if r["id"][:1] == "L"]
    check("--legacy-layout: L1-L8 are asked-for SKIPs on a page without the layout, never "
          "INCOMPLETE",
          len(lrows) == 8 and all(r["status"] == C.SKIP and r["requested"] for r in lrows)
          and not legacy.incomplete)
    none = measure(page(ai_first_html(P)), None, [{"term": "Widgetron", "kind": "BAN",
                                                   "family": "fixture", "scope": "page"}],
                   layout=None)
    nrows = [r for r in none.rows if r["id"][:1] == "L"]
    check("a ledger that sets no AI-first layout: L1-L8 SKIP with that note, never INCOMPLETE",
          len(nrows) == 8 and all(r["status"] == C.SKIP and
                                  r["note"] == "the ledger sets no AI-first layout" for r in nrows)
          and not none.incomplete)

    ex = [{"term": "Widgetron", "kind": "BAN", "scope": "except-entry:widget-copilot",
           "family": "fixture"}]
    row = (P["skills_label"], "LLM agents, LangChain, prompt caching")

    def ex_hits(**kw):
        return bool(C.scan_bans(C.Source(page(ai_first_html(P, first_row=row, **kw))).blocks(),
                                ex))

    check("except-entry: the term inside the named entry does not fire",
          not ex_hits(entries=SYNTH_ENTRIES))
    check("... nor when the entry's name differs in case and hyphens ('WIDGET-COPILOT')",
          not ex_hits(entries=[("WIDGET-COPILOT", "Personal learning project",
                                "Runs on a Widgetron rig.")]))
    check("... it fires in the summary and in another project entry",
          ex_hits(entries=SYNTH_ENTRIES,
                  summary="Builds LLM agents on a Widgetron rig. Twelve years.")
          and ex_hits(entries=[("Widget Copilot", "Personal learning project", "A thing."),
                               ("Gadget Board", "Personal project", "A Widgetron board.")]))
    check("... with no entry carrying the name it scans the whole page (fail closed)",
          ex_hits(entries=[("Widget Helper", "Personal learning project", "A Widgetron rig.")]))
    check("... and a plain string or a plain dict is the whole page",
          bool(C.scan_bans("a Widgetron rig", ex))
          and bool(C.scan_bans({"page": "a Widgetron rig", "project": ""}, ex)))
    second = with_section(ai_first_html(P, first_row=row, entries=[
        ("Gadget Board", "Personal project", "A small board for gadget orders.")]),
        "Other Projects", "Widget Copilot", "Personal learning project", "Runs on a Widgetron rig.")
    blk = C.Source(page(second)).blocks()
    check("a project-scoped ban fires in a second projects section too, and an except-entry "
          "entry there is cut out too (every projects section is read)",
          bool(C.scan_bans(blk, [{"term": "Widgetron", "kind": "BAN", "scope": "project",
                                  "family": "fixture"}])) and not C.scan_bans(blk, ex))
    if bans:
        facts = C.ledger_facts(playbook)
        heads2 = [C.entry_key(h) for h in re.findall(r"^###\s+(.+)$", facts, re.M)]
        toks = sorted({C.except_entry_token(b["scope"]) for b in bans
                       if C.except_entry_token(b.get("scope", ""))})
        stray = [t for t in toks if not any(h.startswith(t) for h in heads2)]
        check("every except-entry Scope in the ledger names a §2 ### heading (a typo would scan "
              "the whole page)", not stray, ", ".join(toks) or "no except-entry rows")

    print("8. adjacency bans (O1, ledger §3 table; an invented table, never the ledger's rows)")
    hdr = " | ".join(c.title() if c != "id" else c for c in ADJ_COLS)

    def adj_md(*rows: str, pipes: bool = False) -> str:
        body = [hdr, " | ".join(["---"] * len(ADJ_COLS)), *rows]
        if pipes:
            body = [f"| {r} |" for r in body]
        return ("## 3. Prohibitions\n\n### Some bans\n\n| **x** | y |\n|---|---|\n\n"
                "### Adjacency bans: fixture\n\nProse.\n\n" + "\n".join(body) +
                "\n\nTrailing prose.\n\n## 4. Next\n")
    r1 = "X1 | `\\bwidget\\b\\|\\bgizmo\\b` | `\\bgadget\\b` | adjacent bullets | t1 | c1 | s1"
    r2 = "X2 | `\\bsprocket\\b` | `\\bflange\\b` | same bullet | t2 | c2 | s2"
    r3 = "X3 | `\\bcog\\b` | `\\bratchet\\b` | adjacent or same | t3 | c3 | s3"
    rules = adjacency_bans_from(adj_md(r1, r2, r3), "fixture")
    check("the table parses: three rows, an escaped pipe inside a code span is one regex",
          rules is not None and [r["id"] for r in rules] == ["X1", "X2", "X3"]
          and bool(rules[0]["a"].search("a Gizmo line")) and rules[0]["third"] == "t1")
    piped = adjacency_bans_from(adj_md(r1, r2, r3, pipes=True), "fixture")
    check("a pipe-led row reads like the ledger's pipe-less one",
          piped is not None and [(r["id"], r["where"]) for r in piped]
          == [(r["id"], r["where"]) for r in rules])

    def ids(bl: list[str]) -> list[str]:
        return [f"b{i}/b{j} {r['id']}" for i, j, r in adjacency_hits(bl, rules)]
    check("adjacent bullets: a hit in either order, none two bullets apart or in one bullet",
          ids(["a widget", "a gadget"]) == ["b1/b2 X1"]
          and ids(["a gadget", "a gizmo"]) == ["b1/b2 X1"]
          and ids(["a widget", "filler", "a gadget"]) == []
          and ids(["a widget and a gadget"]) == [], str(ids(["a widget", "a gadget"])))
    check("same bullet: fires inside one bullet, never across two",
          ids(["a sprocket on a flange"]) == ["b1/b1 X2"]
          and ids(["a sprocket", "a flange"]) == [])
    check("adjacent or same: fires both ways",
          ids(["a cog by a ratchet"]) == ["b1/b1 X3"] and ids(["a ratchet", "a cog"]) == ["b1/b2 X3"])
    rep = measure(page(fixture_html(["a widget", "a gadget", "filler"])), None, [],
                  ledger_scan=False, adjacency=rules)
    o1 = next(r for r in rep.rows if r["id"] == "O1")
    check("O1 FAILS a page with a banned pair and names the pair, the id and the third claim",
          o1["status"] == C.FAIL and o1["value"] == 1 and "b1/b2 X1: t1" in o1["note"])
    rep = measure(page(fixture_html(["a widget", "filler", "a gadget"])), None, [],
                  ledger_scan=False, adjacency=rules)
    o1 = next(r for r in rep.rows if r["id"] == "O1")
    check("... and PASSES the reordered page", o1["status"] == C.PASS and o1["value"] == 0)
    none = adjacency_bans_from("## 3. Prohibitions\n\n### Some bans\n\ntext\n\n## 4. Next\n")
    rep = measure(page(fixture_html(["a widget", "a gadget"])), None, [], ledger_scan=False,
                  adjacency=none)
    o1 = next(r for r in rep.rows if r["id"] == "O1")
    check("no Adjacency bans subsection: None, and O1 SKIPs with that note (never INCOMPLETE)",
          none is None and o1["status"] == C.SKIP and o1["note"] == ADJ_SKIP
          and not rep.incomplete)
    broken = {"a Where outside the three": r1.replace("adjacent bullets", "nearby"),
              "a regex that does not compile": r1.replace("\\bgadget\\b", "(gadget"),
              "an unescaped pipe (eight cells)": r1.replace("\\|", "|"),
              "a reused id": r1 + "\n" + r1,
              "a row after a blank line": r1 + "\n\n" + r2,
              "an empty regex": r1.replace("`\\bgadget\\b`", "``"),
              "a regex that matches the empty string": r1.replace("\\bgadget\\b", "(?:gadget)?")}
    bad = []
    for label, row_md in broken.items():
        try:
            adjacency_bans_from(adj_md(row_md), "fixture")
            bad.append(label)
        except C.LedgerError:
            pass
    try:
        adjacency_bans_from(adj_md(), "fixture")
        bad.append("no rows")
    except C.LedgerError:
        pass
    try:
        adjacency_bans_from(adj_md(r1).replace("False Third Claim", "Claim"), "fixture")
        bad.append("a wrong header")
    except C.LedgerError:
        pass
    check("a table the gate cannot read raises LedgerError (bad Where, bad regex, an unescaped "
          "pipe, a reused id, a row after a blank line, an empty-matching regex, no rows, a wrong "
          "header)", not bad,
          ("parsed: " + ", ".join(bad)) if bad else "")
    if bans:
        try:
            real = adjacency_bans(playbook)
            check("the ledger's §3 Adjacency bans table parses (absent is a SKIP, not a failure)",
                  real is None or bool(real),
                  f"{len(real)} rows" if real else "no table: O1 SKIPs")
            leaked = sorted({b["term"] for b in bans} & {r["id"] for r in real or []})
            check("no table id is read as a §3 banned string (the rows carry no leading pipe)",
                  not leaked, ", ".join(leaked))
        except C.LedgerError as e:
            check("the ledger's §3 Adjacency bans table parses", False, str(e))
    print("-" * 78)
    print("  SELF-TEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="gate.py",
        description="the nine §9 rules plus the extended measures, on a CV source page",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
EXAMPLES
  python3 gate.py /abs/source/Candidate_Company.html --ledger /abs/ledger.md
  python3 gate.py /abs/source/draft.html --master /abs/source/Master.html
  python3 gate.py /abs/source/draft.html --json
  python3 gate.py --self-test --ledger /abs/ledger.md
  python3 gate.py /abs/source/First_Last_Master.html --ledger /abs/ledger.md --setup-master
           the master /cv-tailor setup builds: R4 WARNs instead of failing (its bullets are
           the CV's own; nothing true can spread them)
  R4 is comparative to the master (--master, else the resolved master): a tailored page below
  the 5.0 floor whose sd is at least the master's WARNs instead of failing, like E2.

LEDGER
  --ledger (alias --playbook), else $JOBSCAN_LEDGER, else profile.json ledger_path in the
  job-scan config dir ($JOBSCAN_CONFIG_DIR, $XDG_CONFIG_HOME/job-scan or ~/.config/job-scan),
  else <config dir>/ledger.md. No ledger there is a usage error (exit 2): run /job-scan setup
  or /cv-tailor setup. An empty prohibitions section that carries the line
  '*(No prohibitions recorded yet.)*' is 0 bans on purpose: B1 passes, never INCOMPLETE.

WHAT IT MEASURES
  R1..R9   the playbook's §9 gate. R8 folds opening verbs to a lemma.
  R8b R9b R10 Q1 Q1b Q2 M1
           shape: adjacent openers, prior-role openers, participle tails, "from design
           through", qualifier stacks, median bullet length (beside the master's).
  E1..E9   the extended measures. E4-E6 and E9 need the rendered PDF, so gate.py RENDERS by
           default. --no-render turns them into SKIPs and says so loudly, because a
           source-only gate is exactly what passed a 116-character PDF on a real run.
  N1       every figure on the page must appear in ledger §2; one outside its Permitted
           numbers warns.
  B1..B4   ledger strings read at runtime: bans (a scoped ban only inside its block, an
           except-entry ban everywhere but the named project entry), conditional bans for a
           reader, register-word caps, pasted Permitted strings.
           The skill holds no prohibitions of its own; the ledger is the only authority.
  O1       bullet order: §3's Adjacency bans table, read at runtime (two true bullets whose
           placement implies a false third). Each row's two regular expressions are applied
           to the current role's bullets, adjacent pairs and single bullets per its Where
           column; a hit prints b<i>/b<j> <id>: <false third claim>. No §3 table: SKIP.
           Repair by reordering (edit.py --move-li), never by rewording.
  L1..L7   the AI-first layout of ledger §6, its prefix, headings and skills label read at
           runtime: the positioning line, AI in summary sentence 1 and in bullets 1-3, the
           one projects section (placed, one paragraph with no per-project entry,
           labelled personal, never dated to Present, its heading and the
           paragraph on page 1 when rendered), the current role alone with every
           prior role under the prior-role heading, the first skills row (label, every token
           backed above), every role line's title one §2 records and none carrying the
           positioning words of §6's prefix. A ledger whose §6 sets no such layout prints
           them as SKIP. --legacy-layout skips them on purpose, for the audit of a source
           laid out before the ledger adopted the layout.
  L8       WARN: technology-like tokens of the projects paragraph that the master's
           paragraph lacks (the paragraph names technologies only, in the master's form).
           The master is --master or the *Master*.html found beside the source or in
           <cv_dir>/source/; without one L8 is a SKIP.

EXIT CODES
  0 no FAIL rows   1 at least one FAIL   2 usage or ledger error (a missing ledger is one, and
    so is a §6 layout bullet or a §3 Adjacency bans table the gate cannot read)
  3 INCOMPLETE: B1 or E4 was skipped without being asked to - the ledger parsed to no
    bans, or the render failed. --no-render and --no-ledger-scan are asked-for skips and
    never exit 3, and no L row ever makes a run INCOMPLETE.
""",
    )
    ap.add_argument("source", nargs="?", help="absolute path to the CV source .html")
    ap.add_argument("--master", help="absolute path to the master .html, for a side-by-side column")
    ap.add_argument("--ledger", "--playbook", dest="playbook",
                    help="absolute path to the fact ledger (default: the shared order, see LEDGER)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--no-render", action="store_true",
                    help="skip the render; E4-E6 and E9 become SKIP (loudly)")
    ap.add_argument("--no-ledger-scan", action="store_true",
                    help="skip B1/B2/B4, N1 and O1; use when the ledger has no parseable prohibitions")
    ap.add_argument("--legacy-layout", action="store_true",
                    help="skip L1-L7 on purpose: audit a source laid out before the ledger's "
                         "AI-first layout")
    ap.add_argument("--setup-master", action="store_true",
                    help="gate the master page /cv-tailor setup builds: R4 (bullet-length sd) "
                         "WARNs instead of failing, since the master copies the CV's bullets")
    ap.add_argument("--self-test", action="store_true",
                    help="positive control: inject every banned family and confirm it fires")
    a = ap.parse_args()

    if a.self_test:
        return self_test(a.playbook)
    if not a.source:
        ap.error("need a source .html, or --self-test")

    src = C.require_abs(a.source, "source")
    bans, numbers, permitted, facts, empty_ok = [], None, None, None, False
    if not a.no_ledger_scan:
        try:
            bans = C.playbook_bans(a.playbook)
            empty_ok = C.prohibitions_marked_empty(a.playbook)
            numbers = C.ledger_numbers(a.playbook)
            permitted = C.permitted_strings(a.playbook)
            facts = C.ledger_facts(a.playbook)
        except C.LedgerError as e:
            print("gate.py: %s" % e, file=sys.stderr)
            print("         B1 cannot run. Re-run with --no-ledger-scan to measure "
                  "everything else.", file=sys.stderr)
            return 2
    adjacency, adjacency_skip = None, ("not scanned: --no-ledger-scan", True)
    if not a.no_ledger_scan:
        adjacency_skip = None
        try:
            adjacency = adjacency_bans(a.playbook)
        except C.LedgerError as e:
            print("gate.py: %s" % e, file=sys.stderr)
            print("         O1 cannot run. Fix the §3 Adjacency bans table.", file=sys.stderr)
            return 2
    layout, layout_skip = None, None
    if a.legacy_layout:
        layout_skip = ("not measured: --legacy-layout, the audit of a source laid out before the "
                       "ledger's AI-first layout", True)
    else:
        try:
            layout = C.layout_policy(a.playbook)
        except C.LedgerNotFound as e:
            # Reachable only with --no-ledger-scan: without it the bans above raised first.
            layout_skip = (f"not measured: --no-ledger-scan, and {e}", True)
        except C.LedgerError as e:
            print("gate.py: %s" % e, file=sys.stderr)
            print("         L1-L7 cannot run. Fix the §6 bullet, or pass --legacy-layout for a "
                  "source laid out before the AI-first layout.", file=sys.stderr)
            return 2
    mpath = C.require_abs(a.master, "--master") if a.master else C.master_path(None, near=src)
    master_median, master_para, master_sd = None, None, None
    if mpath and os.path.exists(mpath):
        ms = C.Source(mpath)
        master_median = statistics.median(ms.bullet_lengths) if ms.bullet_lengths else None
        master_sd = C.pstdev(ms.bullet_lengths) if ms.bullet_lengths else None
        if layout:
            mp = project_paragraphs(ms, layout["projects"])   # L8's baseline
            master_para = " ".join(mp) if mp else None
    kw = dict(numbers=numbers, permitted=permitted, master_median=master_median,
              ledger_scan=not a.no_ledger_scan, layout=layout, layout_skip=layout_skip,
              facts=facts, master_para=master_para, adjacency=adjacency,
              adjacency_skip=adjacency_skip, bans_empty_ok=empty_ok)
    rep_kw = dict(kw, setup_master=a.setup_master, master_sd=master_sd)

    def lines_of(page: str) -> tuple[list[dict] | None, str | None]:
        # A failed render is not a FAIL verdict and not a pass: it is E4 unmeasured, which
        # the report states as INCOMPLETE (exit 3). cvlib.render exits on error; catch that.
        if a.no_render:
            return None, None
        try:
            return C.render(page)["lines"], None
        except SystemExit as e:
            return None, str(e.code if e.code is not None else "render.mjs failed")

    lines, rerr = lines_of(src)
    rep = measure(src, lines, bans, render_error=rerr, **rep_kw)

    extra = None
    if a.master:
        mlines, merr = lines_of(mpath)
        mrep = measure(mpath, mlines, bans, render_error=merr, **kw)
        extra = {r["id"]: r["value"] for r in mrep.rows}

    if a.json:
        import json
        payload = {"gate": rep.rows, "verdict": rep.verdict(), "exit": rep.exit_code(),
                   "subject": src}
        if extra:
            payload["master"] = extra
        print(json.dumps(payload, indent=2))
    else:
        if a.no_render:
            print("!! SOURCE-ONLY GATE: E4 not measured. Chrome given a relative path once wrote")
            print("!! a 1-page 116-character PDF that a source-only gate passed. Re-render before")
            print("!! shipping anything.")
        print(rep.render(extra))
    return rep.exit_code()


if __name__ == "__main__":
    sys.exit(main())
