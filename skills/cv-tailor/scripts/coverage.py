#!/usr/bin/env python3
"""coverage.py - requirement-by-requirement coverage of a job ad, as a term search.

This script serves the second of the CV's three readers. The ATS parser cares only that the text
layer extracts cleanly; a human cares whether a person wrote it. Between them sits the automatic
AI screener: an LLM that reads the whole document and scores it against the ad. It works DOWN the
requirement list, and every requirement it cannot find it scores as missing. So a claim that is
perfectly true but expressed in a synonym the model will not connect to the requirement is a
silent loss.

This is the mechanical half of what that screener does. It tells the merge step which true claims
are phrased in a term the screener will not connect - a VARIANT row is exactly that case.

What it does NOT do, deliberately: it never suggests adding anything. An ABSENT requirement is a
question for the fact ledger, not for a script. The wording is a judgement the drafter makes, by
the rule:

    use the ad's words where they are true.

Where the ledger supports a claim, the page says it in the ad's own terms, at the anchor's depth,
scope and tense. Wording that matches the ad is no defect by itself; a true claim written in a
synonym the screener will not connect is.

In map mode it also names the confirmed rows the page does not carry, and the ones it carries only
in a near variant: a true fact missing from the page, or said in other words than the ad's.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cvlib as C  # noqa: E402

MATCHED, VARIANT, ABSENT = "MATCHED", "VARIANT", "ABSENT"

BULLET = re.compile(r"^\s*(?:[-*•‣●▪–—·o]\s+|\d+[.)]\s+)")
# A section heading: a short line that ends in a colon and carries nothing after it.
# "Requirements:", "In this role you will:", "Nice to have:". It opens a requirement region.
HEADING = re.compile(r"^[#>*\s]*[A-Za-z][^:\n]{0,60}:\s*$")
# A heading WITHOUT a colon is recognised by its words. The colon test alone parsed one raw ad
# - the file SKILL.md tells this script to read - to '0/0 MATCHED' and exited 0, and hand-edited
# copies of the ad piled up to work around it (F3-04). The line must also be
# heading-shaped: six words or fewer, no end punctuation.
OPEN_HEADING = re.compile(
    r"(?:(?:key|main|core|minimum|basic|preferred|required|your|the|our)\s+)?"
    r"(?:responsibilities|requirements|qualifications|skills|nice[\s-]to[\s-]haves?|advantages?|"
    r"bonus(?:\s+points)?|must[\s-]haves?|what\s+you(?:['’]ll|\s+will)\s+(?:do|bring|need)|"
    r"who\s+you\s+are|about\s+you|what\s+we(?:['’]re|\s+are)\s+looking\s+for|you\s+have|"
    r"you\s+bring)"
    r"(?:\s*(?:&|and|/)\s*[\w\s'’-]{1,40})?", re.I)
NICE_HEADING = re.compile(r"nice[\s-]to[\s-]have|advantage|bonus|preferred|\bplus\b", re.I)
# Where an ad stops listing requirements: one raw ad scored 'Competitive salary and
# benefits package' and its About Us block, and another's 'Ready to join the ride?' MATCHED on
# 'Ready'. Searched only in a heading-shaped line, so a requirement that begins "Ready to ..."
# is never dropped.
CLOSE_HEADING = re.compile(
    r"benefits|perks|about\s+us|why\s+join|what\s+we\s+offer|equal\s+opportunit|ready\s+to|"
    r"compensation|about\s+the\s+company|additional\s+information|who\s+we\s+are", re.I)
# Closing blocks that name the company or ask a question, matched on the whole heading: raw ads
# scored 'Why You'll Love Working Here', 'Why Northwind?', 'About Contoso:' and an 'OTHER'
# block's visa line as requirements. 'About you' and 'About the
# role' open a region and are excluded.
CLOSE_NAMED = re.compile(
    r"why\s+you['’]?ll\s+love|^why\s+[\w&.-]+\??$|"
    r"^about\s+(?!you\b|the\s+(?:role|position|job|team)\b|this\s+(?:role|position)\b)[\w&.'’-]+$|"
    r"^other$", re.I)
# Fewer requirement lines than this means the ad's structure was not recognised. Scoring the
# remainder reports a coverage that looks complete and is not, so main() refuses instead.
MIN_REQUIREMENTS = 5
# Requirement boilerplate. Generic ad vocabulary, not technology and not anyone's history.
BOILER = {
    "ability", "able", "advantage", "advantages", "background", "bonus", "candidate", "candidates",
    "comfortable", "deep", "demonstrated", "desirable", "equivalent", "excellent", "experience",
    "experienced", "familiar", "familiarity", "field", "good", "great", "hands", "high", "ideal",
    "knowledge", "least", "level", "like", "look", "looking", "love", "minimum", "must", "nice",
    "others", "passion", "plus", "preferred", "proficiency", "proficient", "proven", "required",
    "requirement", "requirements", "role", "skills", "solid", "strong", "track", "understanding",
    "willing", "work", "working", "years", "you", "your", "etc", "including", "related", "similar",
    "relevant", "plus", "advantageous", "degree", "bsc", "msc", "university", "college",
    "exposure", "extensive", "significant", "substantial", "prior", "previous", "mandatory",
    "preferably", "ideally", "big", "real", "practical", "responsibilities", "about", "join",
    "position", "company", "opportunity", "environment", "day", "world", "will", "someone",
}
# --map: a Phase 2 map row is nice-to-have when its requirement text opens with the marker
# ('Nice to have: "..."') or is one quoted phrase followed by the marker in brackets
# ('"observability" (nice to have)'). A marker inside a longer text ('... + nice to have "..."')
# is a required row that also carries an optional clause, and stays required.
NICE_ROW = re.compile(r"^\s*[\"“]?(?:nice[\s-]to[\s-]haves?|advantages?|bonus|preferred)\b", re.I)
NICE_TAIL = re.compile(r"^\s*[\"“][^\"”]+[\"”]\s*\(\s*(?:nice[\s-]to[\s-]have|advantages?|bonus|"
                       r"preferred)\b[^)]*\)\s*$", re.I)


def heading_kind(raw: str) -> str | None:
    """'req', 'nice' or 'close' for a heading the lexicons recognise, 'neutral' for any other
    line ending in a colon, None for a line that is not a heading."""
    if BULLET.match(raw):
        return None
    core = re.sub(r"^[#>*\s]+|[*\s]+$", "", raw)
    colon = core.endswith(":")
    # A trailing '?' is heading punctuation like the colon: 'Why join us?' is a closing heading,
    # and with the '?' left on it failed the shape test, so the marketing lines under it scored
    # as requirements.
    core = core.rstrip("?: ").strip("* ")
    if not core:
        return None
    shaped = len(core.split()) <= 6 and not re.search(r"[.!?,;]$", core)
    if shaped and OPEN_HEADING.fullmatch(core):
        return "nice" if NICE_HEADING.search(core) else "req"
    # "What you'll do - hands-on build", "ADVANTAGES (preferred, not required)": an opening
    # heading with a qualifier after a spaced dash or in brackets. One ad lost all 14
    # responsibility lines to the qualifier.
    main = re.split(r"\s+[-–—]\s+|\s*\(", core, maxsplit=1)[0].strip()
    if main != core and len(main.split()) <= 6 and OPEN_HEADING.fullmatch(main):
        return "nice" if NICE_HEADING.search(core) else "req"
    if shaped and CLOSE_HEADING.search(core):
        return "close"
    if len(core.split()) <= 6 and not re.search(r"[.!,;]$", core) and CLOSE_NAMED.search(core):
        return "close"
    # A heading that opens with a nice-to-have word ("Preferred Experience", "Bonus points if
    # you have") opens a nice region. Anchored at the start, with no colon inside, so a
    # requirement line ending "... a plus" or "Advantage: Kafka" is never taken for one.
    if (shaped and ":" not in core and NICE_HEADING.match(core)
            and not CLOSE_HEADING.search(core)):
        return "nice"
    if colon and HEADING.match(core + ":"):
        return "neutral"
    return None


def parse_requirements(jd: str) -> list[dict]:
    """Split a job ad into discrete requirement lines: its bullets, plus any 'X+ years' clause
    wherever it sits. A screener works down this list, so this is the list to measure against.
    Each row carries ``nice``: True when it sits under a nice-to-have heading."""
    reqs: list[dict] = []
    seen: set[str] = set()

    def push(text: str, kind: str, nice: bool = False):
        t = C.fold(re.sub(r"^[#>\s]*", "", text)).strip(" .;:")
        t = re.sub(r"^\*\*(.*?)\*\*$", r"\1", t)
        if len(t.split()) < 3 or len(t) > 400:
            return
        key = t.lower()
        if key in seen:
            return
        seen.add(key)
        reqs.append({"text": t, "kind": kind, "nice": nice})

    # Join wrapped bullets before parsing. A requirement split across two physical lines was
    # being read as its first line only, which truncated it mid-clause and left a dangling word
    # the CV could not match - sinking the whole row to ABSENT with need_all set. A continuation
    # line is an indented, non-empty line that does not itself start a bullet or a heading.
    joined, lines = [], jd.splitlines()
    for raw in lines:
        if (joined and raw[:1] in " \t" and raw.strip()
                and not BULLET.match(raw) and not raw.lstrip().startswith("#")
                and BULLET.match(joined[-1])):
            joined[-1] = joined[-1].rstrip() + " " + raw.strip()
        else:
            joined.append(raw)

    # Many real ads - LinkedIn's own paste above all - carry ONE REQUIREMENT PER LINE WITH NO
    # BULLET MARKER, under a heading. Those lines are invisible to the bullet scan. Measured on a
    # real ad: 8 of 10 requirements and all 4 responsibilities were dropped and the report read
    # "2/2 MATCHED", which looks like full coverage and is the most dangerous wrong answer this
    # script can give. A heading opens a region: 'req', or 'nice' under a nice-to-have heading.
    # A closing heading (Benefits, About Us) turns the region 'closed', and nothing in a closed
    # region is a requirement, bullets and years clauses included, until an opening heading.
    # A neutral colon heading ("Delivery Ownership:") opens 'req' unless a nice or closed
    # region is running; a neutral line without a colon never ends a region. Two blank lines end
    # an open region, as before.
    state: str | None = None
    blanks = 0
    region: dict[int, str | None] = {}
    for i, raw in enumerate(joined):
        h = heading_kind(raw)
        if h is not None:
            if h in ("req", "nice"):
                state = h
            elif h == "close":
                state = "closed"
            elif state not in ("nice", "closed"):
                state = "req"
            blanks = 0
            region[i] = "heading"
            continue
        if not raw.strip():
            blanks += 1
            if blanks >= 2 and state in ("req", "nice"):
                state = None
            continue
        blanks = 0
        region[i] = state

    for i, raw in enumerate(joined):
        where = region.get(i)
        if where in ("heading", "closed"):
            continue
        if BULLET.match(raw):
            body = BULLET.sub("", raw, count=1)
            # A bullet that states a years bar is a years requirement. Classifying it as an
            # ordinary bullet is how the arithmetic gets skipped on the one requirement a
            # screener checks arithmetically.
            push(body, "years" if C.YEARS_CLAIM.search(body) else "bullet", where == "nice")
        elif where in ("req", "nice"):
            body = raw.strip()
            # A prose paragraph that happens to sit under a heading is not a requirement line.
            # A requirement line is short; an equal-opportunity paragraph is not.
            if len(body.split()) <= 45:
                push(body, "years" if C.YEARS_CLAIM.search(body) else "bullet", where == "nice")

    open_text = "\n".join("" if region.get(i) == "closed" else raw for i, raw in enumerate(joined))
    for sent in re.split(r"(?<=[.!?])\s+|\n{2,}", open_text):
        if C.YEARS_CLAIM.search(sent):
            for part in re.split(r"[•\n]|(?<=\d)\s*years?\s*,", sent):
                if C.YEARS_CLAIM.search(part):
                    push(BULLET.sub("", part, count=1), "years")
    return reqs


def _map_cells(line: str) -> list[str]:
    """The cells of one markdown table row. A literal pipe inside a cell is written '\\|' in the
    maps ('### Acme Robotics — Backend Team Lead \\| 2021 – Present'), so only an unescaped pipe
    splits, and the escape comes off afterwards."""
    body = re.sub(r"^\|", "", line.strip())
    body = re.sub(r"(?<!\\)\|$", "", body)
    return [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", body)]


def _map_columns(cells: list[str]) -> dict[str, int] | None:
    """Column indexes of a Phase 2 map header, matched by the header words, never by position:
    the 25 maps on disk write 'Requirement, verbatim from the ad' and 'Requirement (ad,
    abbreviated verbatim)', 'The ad's own term' and 'Ad's own term', with and without a Rank
    column. None unless the requirement, term and verdict columns are all found."""
    cols: dict[str, int] = {}
    for k, cell in enumerate(cells):
        c = re.sub(r"[*`_]", "", cell).strip().lower()
        if c in ("#", "no", "no.", "row", "id"):
            cols.setdefault("num", k)
        elif "requirement" in c:
            cols.setdefault("req", k)
        elif "term" in c:
            cols.setdefault("term", k)
        elif "rank" in c:
            cols.setdefault("rank", k)
        elif "verdict" in c:
            cols.setdefault("verdict", k)
    return cols if {"req", "term", "verdict"} <= cols.keys() else None


def parse_map(md: str) -> list[dict]:
    """The rows of a Phase 2 map table (SKILL.md Phase 2), for --map. Each row carries the
    fields parse_requirements() gives (``text``, ``kind``, ``nice``) plus ``num`` (the map's own
    # cell, '1' or 'Q1'), ``map_terms`` (the 'ad's own term' cell split at commas, semicolons and
    middots), ``rank`` (an int when the Rank cell opens with a digit, else None; '(with 1)' and
    '-' are None), ``rank_raw``, ``verdict`` and ``absent`` (the verdict opens with 'absent').
    The table is the first one whose header carries requirement, term and verdict columns; it
    ends at the first line that is not a table row."""
    rows: list[dict] = []
    lines = md.splitlines()
    cols: dict[str, int] | None = None
    for i, raw in enumerate(lines):
        st = raw.strip()
        if not st.startswith("|"):
            if cols is not None and rows:
                break
            continue
        cells = _map_cells(st)
        if cols is None:
            found = _map_columns(cells)
            if found and i + 1 < len(lines) and re.fullmatch(r"[\s|:-]+", lines[i + 1].strip()):
                cols = found
            continue
        if re.fullmatch(r"[\s|:-]+", st) or len(cells) <= max(cols.values()):
            continue
        text = C.fold(cells[cols["req"]])
        terms = [t for t in (C.fold(x).strip(" .;:*`\"“”") for x in
                             re.split(r",|;|·", cells[cols["term"]])) if t]
        if not text and not terms:
            continue
        rank_raw = C.fold(cells[cols["rank"]]) if "rank" in cols else ""
        rm = re.match(r"(\d+)", rank_raw)
        verdict = C.fold(cells[cols["verdict"]])
        num = C.fold(cells[cols["num"]]).strip("*` ") if "num" in cols else str(len(rows) + 1)
        rows.append({"text": text, "kind": "years" if C.YEARS_CLAIM.search(text) else "bullet",
                     "nice": bool(NICE_ROW.match(text) or NICE_TAIL.match(text)),
                     "num": num or str(len(rows) + 1), "map_terms": terms,
                     "rank": int(rm.group(1)) if rm else None, "rank_raw": rank_raw,
                     "verdict": verdict,
                     "absent": bool(re.match(r"[*`\s]*absent\b", verdict, re.I))})
    return rows


def _is_name(tok: str) -> bool:
    """cvlib.name_like, plus a plural acronym (SDKs, APIs). The plural is accepted HERE only:
    name_like also feeds the E3 headline count and singleton's refusal, and widening it there
    moves both measurements (F3-05). A row like 'our SDKs, docs portal and sync jobs' keyed on
    another word alone and read ABSENT while the page said SDKs."""
    return C.name_like(tok) or bool(re.fullmatch(r"[A-Z]{2,}s", tok))


_ABBREV = re.compile(r"\b(?:e\.g|i\.e|etc|incl|vs|approx)\.\s*$", re.I)


def _sentence_initial(req: str, at: int) -> bool:
    """Does the token at ``at`` open a sentence? After . ! ? or ; it does (an abbreviation like
    'e.g.' aside). After a colon it does only when the text before the colon is a Title Case
    label: 'Delivery Ownership: Plan the quarter' opens a sentence with 'Plan'; 'any one of: Vue
    in the browser' opens a list with a name."""
    prev = req[:at].rstrip()
    if not prev:
        return True
    if prev[-1] in ".!?;":
        return not _ABBREV.search(prev)
    if prev[-1] == ":":
        label = re.split(r"[.!?;]", prev[:-1])[-1]
        ws = re.findall(r"[A-Za-z][\w'’-]*", label)
        return bool(ws) and sum(1 for w in ws if w[0].isupper()) * 2 >= len(ws)
    return False


def _name_runs(req: str) -> list[str]:
    """Name-shaped runs and their components, in the order the ad writes them.

    A run at index 0 is only taken when its shape is unambiguous - an acronym, an internal
    capital, a dot or a digit. A requirement bullet opens in sentence case, so "Build", "Deep"
    and "Strong" are capitalised for grammar, not because they are product names, and keying a
    requirement on one of them invents a missing requirement out of punctuation. The same holds
    for the first word of every later sentence ('Decide when to wait', 'Unblock the team')
    and for a capitalised function word ('Our', 'The'), which keyed real rows ABSENT (F3-05).
    """
    toks = [(m.group(0), m.start()) for m in re.finditer(r"[A-Za-z0-9][\w.+#/'-]*", req)]
    out: list[str] = []
    i = 0
    while i < len(toks):
        tok, at = toks[i]
        if tok.lower() in C.STOPWORDS or not _is_name(tok):
            i += 1
            continue
        unambiguous = bool(re.search(r"[a-z][A-Z]|[.+#/0-9]", tok.rstrip(".")) or tok.isupper()
                           or re.fullmatch(r"[A-Z]{2,}s", tok))
        if not unambiguous and ((i == 0 and len(toks) > 3) or _sentence_initial(req, at)):
            i += 1
            continue
        j = i + 1
        while (j < len(toks) and j - i < 3 and toks[j][0].lower() not in C.STOPWORDS
               and _is_name(toks[j][0]) and not _sentence_initial(req, toks[j][1])):
            j += 1
        run = " ".join(t for t, _ in toks[i:j]).strip(".-")
        if run and run.lower() not in BOILER:
            out.append(run)
            if j - i > 1:
                out += [t.strip(".-") for t, _ in toks[i:j]
                        if t.lower() not in BOILER and len(t) > 1]
        i = j
    return out


# A word that names a whole field, and a two-letter acronym, prove nothing as the ONLY key of a
# requirement: 'mobile' satisfied "offline sync and push alerts on web or mobile", 'QA' satisfied
# "run each release end to end ... alongside design and QA", 'production' satisfied "ML-backed
# features or production ML services" (F3-05). Compared by stem. A three-letter acronym (AWS, SQL,
# API) is a name and stays strong.
GENERIC = {C.stem(w) for w in ("production", "systems", "technology", "team", "leader",
                               "product", "ready", "office", "mobile", "web")}


def _specific(term: str) -> list[str]:
    """The words of a key that say something on their own."""
    return [w for w in re.findall(r"[A-Za-z0-9][\w.+#/'-]*", term)
            if C.stem(w) not in GENERIC and w.lower() not in C.STOPWORDS
            and w.lower() not in BOILER and not re.fullmatch(r"[A-Z]{2}", w)]


def weak(term: str) -> bool:
    """A key that cannot satisfy a requirement alone: every word of it is GENERIC, boilerplate or
    a two-letter acronym."""
    return not _specific(term)


def _content(req: str) -> list[str]:
    return [t for t in re.findall(r"[A-Za-z0-9][\w.+#/'-]*", req)
            if t.lower() not in BOILER and t.lower() not in C.STOPWORDS and len(t) > 2]


def _phrases(req: str) -> list[str]:
    content = _content(req)
    out = [f"{a} {b}" for a, b in zip(content, content[1:]) if f"{a} {b}".lower() in req.lower()]
    return out or content


def conjuncts(req: str) -> list[str]:
    """Split a requirement into clauses that must ALL be satisfied.

    A comma is a CONJUNCTION. The exception is a requirement that is nothing but one alternation
    list - "Python, Go or Rust" - where the commas separate alternatives instead.

    Getting this backwards produces a false MATCHED, which is the worst failure this script can
    have: a long conjunctive list that happens to contain one "or" ("Vue or Svelte, desktop
    apps, Go, Nomad, Azure, WAFs") would be satisfied by naming any single item, and the
    screener-coverage table would report a requirement met that is mostly unmet.
    """
    body = req.strip(" .;:")
    ors = re.findall(r"\bor\b", body, re.I)
    if len(ors) == 1 and "," in body:
        tail = re.split(r"\s+or\s+", body, maxsplit=1, flags=re.I)[-1]
        head = re.split(r"\s+or\s+", body, maxsplit=1, flags=re.I)[0]
        # "A, B or C" is an alternation. These look identical to the regex and are not:
        #   "Kubernetes, Terraform, Prometheus or similar"   - an open-ended catch-all
        #   "Node.js, Kafka, managing one or more teams"  - a numeric range inside a conjunct
        # Treating either as an alternation makes any ONE item satisfy the whole requirement,
        # which is the false-MATCHED direction - the worst answer this script can give.
        catch_all = re.match(
            r"(similar|equivalent|equiv|other[s]?|the like|so on|above|related)\b", tail.strip(), re.I)
        numeric_range = re.search(
            r"\b(one|two|three|four|five|several|many|\d+)\s*$", head, re.I) and re.match(
            r"(more|less|fewer|two|three|four|five|\d+)\b", tail.strip(), re.I)
        if numeric_range:
            # "Node.js and Kafka, managing one or more teams": the comma before the gerund is
            # a clause boundary. Collapsing to one clause lets the tech head satisfy the row
            # alone, and the suite's PARSE table once documented that false MATCHED.
            nparts = [p.strip(" .;:") for p in re.split(r"[;,]", body) if p.strip(" .;:")]
            return nparts if len(nparts) > 1 else [body]
        if "," not in tail and ";" not in body and not catch_all:
            return [body]          # "A, B or C" - one clause, alternation handled below
    parts = [p.strip(" .;:") for p in re.split(r"[;,]", body) if p.strip(" .;:")]
    if len(parts) > 1 and not _is_list(parts):
        # A comma is a CONJUNCTION only between LIST ITEMS. In prose it is punctuation, and
        # splitting there demands every clause match independently - which reported a degree
        # requirement ABSENT because "Mathematics" was missing from a CV that states the degree,
        # and turned a seven-clause responsibility into seven guaranteed misses.
        #
        # Both directions of this have shipped wrong. Any-one-matches gave false MATCHED on a
        # requirement whose own key terms the script printed as absent; all-must-match gave
        # 2/15 on a CV that genuinely answered ten. The discriminator is not the comma, it is
        # whether the parts look like THINGS or like PROSE.
        return [body]
    return parts or [body]


def _is_list(parts: list[str]) -> bool:
    """Do these comma-separated parts look like a list of things, or like prose?

    A list item is short and carries no verb phrase: "DynamoDB", "RDS", "CloudFormation".
    A prose clause is longer and reads as a sentence fragment: "through spec writing",
    "fostering good habits and steady progress".
    """
    short = sum(1 for p in parts if len(p.split()) <= 3)
    # A trailing "and X" / "or X" on the last item is normal for a list ("A, B, and C");
    # a leading preposition or gerund on any item says prose ("through spec writing").
    prose_lead = sum(
        1 for p in parts
        if re.match(r"(through|from|with|for|including|by|to|across|while|fostering|"
                    r"ensuring|driving|building|leading|working|managing)\b", p.strip(), re.I))
    return short / len(parts) >= 0.6 and prose_lead == 0


def alternatives(clause: str) -> list[str]:
    """Within ONE clause, "A or B" is satisfied by either.

    Splitting on commas here too would undo conjuncts(): a prose clause it deliberately kept
    whole gets re-split into fragments that must each match, which is how a degree requirement
    the CV answers reported ABSENT. Commas are only alternation separators in a pure list
    ("Python, Go or Rust"); conjuncts() has already made that call for everything else.
    """
    body = clause.strip(" .;:")
    if not re.search(r"\bor\b", body, re.I):
        return [body]
    if re.search(r"\b(one|two|three|four|five|several|many|\d+)\s+or\s+(more|less|fewer)\b",
                 body, re.I):
        return [body]   # "one or more teams" is a numeric range, not an alternation
    comma_parts = [p.strip(" .;:") for p in re.split(r"\s+or\s+|,", body, flags=re.I)
                   if p.strip(" .;:")]
    if "," in body and len(comma_parts) > 1 and _is_list(comma_parts):
        return comma_parts
    parts = [p.strip(" .;:") for p in re.split(r"\s+or\s+", body, flags=re.I)
             if p.strip(" .;:")]
    # "offline sync and push alerts on web or mobile" is two claims that share a head, not the
    # claim "offline sync and push alerts on web" or the bare word "mobile". Split at clause level,
    # the bare tail satisfied the whole row (F3-05). When the right side is a
    # short tail of three words or fewer, the left side's last words of the same length are its
    # parallel, and the rest is the shared head. A catch-all tail ("or equivalent") has no head.
    if len(parts) == 2:
        left, right = parts[0].split(), parts[1].split()
        catch_all = re.match(r"(similar|equivalent|equiv|other[s]?|the like|so on|above|related)\b",
                             parts[1], re.I)
        if 1 <= len(right) <= 3 and len(left) > len(right) and not catch_all and _content(parts[1]):
            head = " ".join(left[:len(left) - len(right)])
            return [parts[0], f"{head} {parts[1]}"]
    return parts or [body]


def _decap(alt: str) -> str:
    """Fold ALL-CAPS emphasis back to sentence case before the name detector sees it.

    Ads shout for emphasis - "MUST", "AGENTIC WORKFLOWS", "HIRING" - and a capitalised run reads
    to a proper-noun detector as a named technology, which flips the requirement to
    all-terms-must-land and reports a claim the CV makes as ABSENT. Acronyms (<=4 chars, no
    space) are left alone: AWS, SQL, API, CI/CD are genuinely names.
    """
    def fold(w: str) -> str:
        # lower, not capitalize: Title Case is still a proper-noun signal, so folding
        # "AGENTIC WORKFLOWS" to "Agentic Workflows" leaves the name detector firing.
        return w if len(w) <= 4 else w.lower()
    return re.sub(r"\b[A-Z]{2,}(?:\s+[A-Z]{2,})*\b",
                  lambda m: " ".join(fold(w) for w in m.group(0).split()), alt)


def key_terms(alt: str) -> tuple[list[str], bool]:
    """The terms this alternative actually turns on, and whether ALL of them are required.

    When an ad names technologies, each named technology is its own line item to a screener, so
    ALL of them must land. When it names none, the requirement is one prose claim and any
    phrasing of it counts. This is what keeps a generic word from promoting a requirement:
    "MongoDB or another document store" turns on MongoDB and on "document store", never on the
    word "store".
    """
    alt = _decap(alt)
    runs = _name_runs(alt)
    if runs:
        # A weak name ('Office', 'QA') never blocks a list whose other names are specific:
        # 'our SDKs ... alongside the Design Office' turns on SDKs. Alone it still keys the row,
        # and score_text caps what it can prove at VARIANT.
        strong = [r for r in runs if not weak(r)]
        return (strong or runs), True
    return _phrases(alt)[:4], False


def salient_terms(req: str) -> list[str]:
    """Every term worth printing for this requirement, keys first. Reporting only."""
    out, seen = [], set()
    for alt in [a for c in conjuncts(req) for a in alternatives(c)]:
        for t in key_terms(alt)[0] + _phrases(alt) + _content(alt):
            k = t.lower()
            if k in seen or len(k) < 2:
                continue
            seen.add(k)
            out.append(t)
    return out[:10]


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def squashed_forms(text: str) -> set[str]:
    """Punctuation-free forms of the page's own tokens and adjacent pairs.

    A SET of whole tokens, never a substring search over the squashed document. Squashing the
    whole page and running ``term in page`` reintroduces the exact bug the word-boundary matcher
    exists to prevent, one bucket further down: "rag" is inside "coverage", "rds" inside
    "standards", "mongo" inside "mongolia". Found that way during this script's own self-test.
    """
    toks = [t.strip(".,;:!?()[]{}\"'’|") for t in text.split()]
    toks = [t for t in toks if t]
    out = {_squash(t) for t in toks}
    out |= {_squash(a + b) for a, b in zip(toks, toks[1:])}
    return {s for s in out if s}


def classify(term: str, cv_text: str, cv_squashed: set[str], cv_stems: set[str],
             cv_acronyms: set[str]) -> str:
    """MATCHED on the ad's own term, VARIANT on a near form, ABSENT otherwise.

    Boundary discipline is not optional here. ``RAG`` inside "coverage", ``dash`` inside
    "dashboards", ``RDS`` inside "standards" and ``Mongo`` inside "Mongolia" each cost a real
    run; so did ``1:1`` failing to match "1:1s". cvlib.term_regex handles both directions and
    gate.py --self-test is its positive control.
    """
    if C.term_regex(term).search(cv_text):
        return MATCHED

    sq = _squash(term)
    if len(sq) >= 3 and sq in cv_squashed:
        return VARIANT                      # CI/CD vs CICD, Node.js vs NodeJS, multi-tenant
    parts = [p for p in re.split(r"[\s/]+", term) if p]
    if parts and all(C.stem(p) in cv_stems for p in parts):
        return VARIANT                      # every word present, inflected or re-ordered
    if re.fullmatch(r"[A-Z0-9]{2,6}", term) and term.lower() in cv_acronyms:
        return VARIANT                      # the ad's acronym spelled out on the page
    if len(parts) >= 2:
        initials = "".join(p[0] for p in parts if p[:1].isalpha()).lower()
        if len(initials) >= 2 and C.term_regex(initials).search(cv_text):
            return VARIANT                  # the ad's phrase, the page's acronym
    return ABSENT


def acronyms_of(text: str) -> set[str]:
    """Initial-letter acronyms the page spells out, so an ad's acronym can be found as a
    VARIANT rather than reported missing."""
    out: set[str] = set()
    words = re.findall(r"[A-Za-z][\w.+-]*", text)
    for n in (2, 3, 4):
        for i in range(len(words) - n + 1):
            win = words[i:i + n]
            if all(w[:1].isupper() for w in win):
                out.add("".join(w[0] for w in win).lower())
    return out


def years_status(req: str, cv_text: str) -> tuple[str, str]:
    want = max(int(n) for n in C.YEARS_CLAIM.findall(req))
    claims = [int(n) for n in C.YEARS_CLAIM.findall(cv_text)]
    best = max(claims) if claims else 0
    timeline = C.timeline_years(cv_text)
    if best >= want:
        return MATCHED, f"page states {best}+ against {want}+"
    if timeline >= want:
        return VARIANT, (f"page states {best}+ but the dated spans sum to {timeline}; "
                         f"a screener summing the timeline reads {timeline}, not {want}")
    return ABSENT, (f"page states {best}+ and the dated spans sum to {timeline}, both under "
                    f"{want}+. Undated roles contribute zero.")


def _prose_state(ks: list[str], states: list[str]) -> str:
    """A prose alternative is MATCHED only when the page carries enough of it: two keys that
    land, one of them specific; or one specific phrase of two or more specific words, verbatim;
    or the claim's only key. One generic word landing out of four proves nothing about the
    sentence a screener scores (F3-05: 'team ships' MATCHED "Bring a metrics-first habit to how
    the team plans, ships and measures features"). Short of that, a landed key is VARIANT."""
    matched = [k for k, x in zip(ks, states) if x == MATCHED]
    strong = [k for k in matched if not weak(k)]
    if strong and (len(matched) >= 2 or len(ks) == 1
                   or any(len(_specific(k)) >= 2 for k in strong)):
        return MATCHED
    return VARIANT if any(x in (MATCHED, VARIANT) for x in states) else ABSENT


def _alt_state(ks: list[str], states: list[str], need_all: bool) -> str:
    """One alternative's status from its keys' states: every key must land when the keys are
    named technologies (a weak name alone caps at VARIANT), else the prose rule."""
    if not need_all:
        return _prose_state(ks, states)
    st = (MATCHED if all(x == MATCHED for x in states)
          else (VARIANT if all(x in (MATCHED, VARIANT) for x in states) else ABSENT))
    if st == MATCHED and ks and all(weak(k) for k in ks):
        return VARIANT                     # only a weak name ('QA', 'Office') landed
    return st


def score_text(text: str, reqs: list[dict]) -> list[dict]:
    """Score parsed requirements against the page's folded text layer. Split from run() so the
    tests can score a stored text layer without a render."""
    squashed = squashed_forms(text)
    stems = {C.stem(t) for t in text.split()}
    acros = acronyms_of(text)
    cls = lambda t: classify(t, text, squashed, stems, acros)  # noqa: E731
    rows = []
    for req in reqs:
        if req.get("map_terms") is not None:
            # A Phase 2 map row (--map): its keys are the map's 'ad's own term' entries, each
            # classified as any key is, and aggregated as one alternative is today - every term
            # must land when one is a named technology, else the prose rule. A years row keeps
            # the arithmetic. 'check' marks an absent-verdict row whose term is on the page: a
            # claim the map never licensed, or a map row to revisit.
            ks = req["map_terms"]
            states = [cls(k) for k in ks]
            note = ""
            if req["kind"] == "years":
                st, note = years_status(req["text"], text)
            elif not ks:
                st = ABSENT
            else:
                st = _alt_state(ks, states, any(_is_name(k.split()[0]) for k in ks))
            terms = [{"term": k, "status": x, "key": True} for k, x in zip(ks, states)]
            low = {k.lower() for k in ks}
            terms += [{"term": t, "status": cls(t), "key": False}
                      for t in salient_terms(req["text"])
                      if t.lower() not in low][:max(0, 10 - len(terms))]
            rows.append({**req, "status": st, "note": note, "terms": terms,
                         "check": bool(req.get("absent") and MATCHED in states)})
            continue
        if req["kind"] == "years":
            st, note = years_status(req["text"], text)
            rows.append({**req, "status": st, "note": note,
                         "terms": [{"term": t, "status": cls(t), "key": False}
                                   for t in salient_terms(req["text"])]})
            continue
        keys: set[str] = set()
        conj_states = []
        for clause in conjuncts(req["text"]):
            alt_states = []
            for alt in alternatives(clause):
                ks, need_all = key_terms(alt)
                keys |= {k.lower() for k in ks}
                states = [cls(k) for k in ks] or [ABSENT]
                alt_states.append(_alt_state(ks, states, need_all))
            # within a clause, ANY alternative satisfies it
            conj_states.append(MATCHED if MATCHED in alt_states
                               else VARIANT if VARIANT in alt_states else ABSENT)
        # across clauses, ALL must land - the worst clause sets the verdict
        st = (ABSENT if ABSENT in conj_states
              else VARIANT if VARIANT in conj_states else MATCHED)
        terms = [{"term": t, "status": cls(t), "key": t.lower() in keys}
                 for t in salient_terms(req["text"])]
        rows.append({**req, "status": st, "terms": terms, "note": ""})
    return rows


def run(cv_html: str, jd_path: str, reqs: list[dict] | None = None,
        no_render: bool = False) -> dict:
    """Score the rendered PDF's text layer, the text an ATS and a screener read. With
    ``no_render`` (no Chrome or pdfjs: ship.py's DEGRADED run) it scores the source's own text
    instead, which can only read higher than the PDF where a phrase splits across lines."""
    if no_render:
        cv = {"text": C.Source(cv_html).text, "pdf": ""}
    else:
        cv = C.render(cv_html)
    text = C.fold(cv["text"])
    if reqs is None:
        reqs = parse_requirements(open(jd_path, encoding="utf-8", errors="replace").read())
    return {"cv": cv_html, "pdf": cv["pdf"], "jd": jd_path, "rows": score_text(text, reqs)}


def render_table(res: dict, width: int = 78) -> str:
    """The table. In map mode (--map) the rows keep the map's order and number, each carries its
    Rank and Verdict, an absent-verdict row whose term is on the page is flagged CHECK, and the
    summary adds the Rank 1-3 count."""
    is_map = bool(res.get("map"))
    out = [f"coverage.py  {os.path.basename(res['cv'])}  vs  {os.path.basename(res['jd'])}"
           + (f"  (map mode: {len(res['rows'])} rows)" if is_map else ""), "-" * width]
    counts = {MATCHED: 0, VARIANT: 0, ABSENT: 0}
    ordered = res["rows"] if is_map else ([r for r in res["rows"] if not r.get("nice")]
                                          + [r for r in res["rows"] if r.get("nice")])
    for i, r in enumerate(ordered, 1):
        counts[r["status"]] += 1
        if not is_map and r.get("nice") and (i == 1 or not ordered[i - 2].get("nice")):
            out.append("  -- nice to have: the ad's own optional block, read apart from the rest --")
        tag = {MATCHED: "MATCHED", VARIANT: "VARIANT", ABSENT: "ABSENT "}[r["status"]]
        if is_map:
            out.append(f"  {tag} {r['num']:>3}. {r['text'][:width - 16]}")
            out.append(f"            map: rank {r['rank_raw'] or '-'} · {r['verdict'] or '-'}"
                       + (" · nice to have" if r.get("nice") else ""))
            if r.get("check"):
                hits = [t["term"] for t in r["terms"] if t["key"] and t["status"] == MATCHED]
                out.append("            CHECK: absent in the map but its term is on the page: "
                           + ", ".join(hits))
        else:
            out.append(f"  {tag} {i:>2}. {r['text'][:width - 15]}")
        if r["note"]:
            out.append(f"            {r['note']}")
        if r["terms"]:
            mark = lambda t: ("*" if t["key"] else "") + t["term"]
            hit = [mark(t) for t in r["terms"] if t["status"] == MATCHED]
            var = [mark(t) for t in r["terms"] if t["status"] == VARIANT]
            gone = [mark(t) for t in r["terms"] if t["status"] == ABSENT]
            if hit:
                out.append("            term on the page:  " + ", ".join(hit))
            if var:
                out.append("            near variant only: " + ", ".join(var))
            if gone:
                out.append("            not on the page:   " + ", ".join(gone))
    total = len(res["rows"])
    out.append("-" * width)
    out.append(f"  {counts[MATCHED]}/{total} MATCHED   {counts[VARIANT]} VARIANT   "
               f"{counts[ABSENT]} ABSENT" + ("   (over the map's rows)" if is_map else ""))
    n_m = lambda rows: sum(1 for r in rows if r["status"] == MATCHED)  # noqa: E731
    if is_map:
        ranked = [r for r in ordered if r.get("rank") in (1, 2, 3)]
        out.append(f"  Rank 1-3: {n_m(ranked)}/{len(ranked)} MATCHED"
                   + ("" if ranked else "   (no row ranks 1-3)"))
    nice = [r for r in ordered if r.get("nice")]
    if nice:
        req = [r for r in ordered if not r.get("nice")]
        out.append(f"  required {n_m(req)}/{len(req)} MATCHED;  nice to have "
                   f"{n_m(nice)}/{len(nice)} MATCHED")
    if is_map:
        absent = [r for r in ordered if r.get("absent")]
        conf = [r for r in ordered if re.match(r"[*`\s]*confirmed\b", r.get("verdict", ""), re.I)]
        checks = [r["num"] for r in ordered if r.get("check")]
        out.append(f"  map verdicts: confirmed {len(conf)}, absent {len(absent)}, other "
                   f"{total - len(conf) - len(absent)};  CHECK rows: "
                   + (", ".join("#" + c for c in checks) if checks else "none"))
        # A confirmed row the page does not carry is a true
        # matching fact a length cut or a synonym lost. Informational: the exit code never moves.
        gone = [r["num"] for r in conf if r["status"] == ABSENT]
        near = [r["num"] for r in conf if r["status"] == VARIANT]
        rl = lambda ns: (f" (row{'s' if len(ns) > 1 else ''} "  # noqa: E731
                         + ", ".join("#" + n for n in ns) + ")") if ns else ""
        out.append(f"  confirmed, not carried: {len(gone)}{rl(gone)}")
        out.append(f"  confirmed, near variant only: {len(near)}{rl(near)}")
    out.append("  * marks a KEY term: the term the requirement's status turns on. An unmarked term is")
    out.append("  context, and never promotes a requirement on its own.")
    out.append("  A VARIANT is a true claim the screener may not connect to the requirement: the")
    out.append("  page says it in a different term. An ABSENT is a question for the ledger.")
    if is_map:
        out.append("  A confirmed row not carried takes a bullet slot ahead of a line that matches no")
        out.append("  row; one carried in a near variant is written in the ad's own words where true.")
    out.append("  This script reports; it does not propose wording. Use the ad's words where they")
    out.append("  are true.")
    return "\n".join(out)


SELFTEST_CV = (
    "Built services on Node.js and Python with full test coverage across dashboards and "
    "standards, deployed with CI/CD to AWS. Runs 1:1s and ran benchmarks. A customer in "
    "Mongolia. Model Context Protocol servers. 9+ years, 2016 - 2025."
)


def self_test() -> int:
    ok = True

    def check(label, cond, detail=""):
        nonlocal ok
        ok = ok and cond
        print(f"  {'ok  ' if cond else 'FAIL'} {label}" + (f"   {detail}" if detail else ""))

    text = C.fold(SELFTEST_CV)
    sq, st, ac = squashed_forms(text), {C.stem(t) for t in text.split()}, acronyms_of(text)
    print("coverage.py --self-test")
    print("-" * 78)
    # The parse baseline. This script shipped wrong TWICE for want of one: first
    # any-one-matches (false MATCHED on a requirement whose key terms it printed as absent),
    # then all-must-match (2/15 on a CV that answered ten). Both passed every other check,
    # because nothing here asserted what a requirement is SUPPOSED to split into.
    print("requirement parse - list vs prose, hand-verified fixtures")
    for req, expect, why in (
        ("BSc in Computer Science, Mathematics or related", 1,
         "prose + alternation is ONE claim, not two must-matches"),
        ("Run each initiative from start to finish: from first sketch and research, through "
         "planning, building, review, rollout, and follow-up.", 1,
         "a prose responsibility is ONE claim; splitting it is 6 guaranteed misses"),
        ("Deep GCP knowledge (Cloud Run, Pub/Sub, BigQuery, Spanner, VPC design, IAM)", 6,
         "a named technology list: every item must land"),
        ("Vue or Svelte, desktop apps, Go, Nomad, Azure, WAFs", 6,
         "a tech list containing an 'or' is still conjunctive"),
        ("Python, Go or Rust", 1, "a pure alternation is one claim"),
        ("Hands-on with Kubernetes, Terraform, Prometheus or similar", 3,
         "'or similar' is a catch-all tail, not an alternation"),
        ("Coach and grow 4-6 engineers, fostering good habits and steady progress", 1,
         "a gerund clause is prose"),
    ):
        got = len(conjuncts(req))
        check(f"{why}", got == expect, f"split into {got}, expected {expect}")

    print()
    print("word-boundary discipline (the substring class, each one a real wasted run)")
    for term in ("RAG", "dash", "RDS", "Mongo", "ecs"):
        got = classify(term, text, sq, st, ac)
        check(f"{term!r} is ABSENT, not matched by a substring", got == ABSENT, got)
    print("terms that must be found")
    for term in ("Node.js", "CI/CD", "AWS", "Python"):
        got = classify(term, text, sq, st, ac)
        check(f"{term!r} MATCHED", got == MATCHED, got)
    print("variant detection")
    check("'NodeJS' is a VARIANT of Node.js", classify("NodeJS", text, sq, st, ac) == VARIANT)
    check("'MCP' is a VARIANT of the spelled-out phrase",
          classify("MCP", text, sq, st, ac) == VARIANT)
    check("'Kafka' is ABSENT", classify("Kafka", text, sq, st, ac) == ABSENT)
    print("requirement parsing")
    reqs = parse_requirements(
        "Requirements:\n- 5+ years of backend experience\n* Strong Python and Kubernetes\n"
        "1. Experience with CI/CD pipelines\nWe need someone with 8+ years leading teams.\n"
    )
    kinds = [r["kind"] for r in reqs]
    check("bullets and years clauses both parsed", len(reqs) >= 4 and "years" in kinds,
          f"{len(reqs)} reqs: {kinds}")
    st5, _ = years_status("5+ years of backend experience", text)
    st9, _ = years_status("20+ years of backend experience", text)
    check("a years bar the page clears is MATCHED", st5 == MATCHED, st5)
    check("a years bar it does not clear is not MATCHED", st9 != MATCHED, st9)

    print("headings without a colon, and where the list ends (F3-04)")
    ad = ("About Exampleco\n\nWe build things for people who need them built.\n\n"
          "Responsibilities\n\nLead the platform team through two releases a year\n"
          "Own the release train and its weekly cadence\n\nRequirements\n\n"
          "Strong Python and Kubernetes experience in production\n"
          "Experience leading a team of engineers on one product\n"
          "Ready to travel twice a year for customer visits abroad\n\nAdvantages\n\n"
          "Experience with Kafka in a regulated industry\n\nBenefits\n"
          "Competitive salary and a generous benefits package\n- Free lunch every single day\n"
          "About Us\nExampleco has 3+ years of profitable growth behind it.\n")
    got = parse_requirements(ad)
    texts = [r["text"] for r in got]
    check("colon-less Responsibilities / Requirements / Advantages open regions",
          len(got) == 6, f"{len(got)} rows: {[t[:24] for t in texts]}")
    check("a Benefits or About Us block is not a requirement, bullets and years included",
          not any(re.search(r"salary|lunch|profitable", t) for t in texts), str(texts[-2:]))
    check("a requirement that begins 'Ready to ...' is kept (only a heading-shaped line closes)",
          any(t.startswith("Ready to travel") for t in texts))
    check("the Advantages rows are flagged nice-to-have, the rest are not",
          [r["nice"] for r in got] == [False] * 5 + [True], str([r["nice"] for r in got]))
    check("the company paragraph before any heading is not a requirement",
          not any("build things" in t for t in texts))
    got = parse_requirements("Requirements\n\nStrong Python and Kubernetes experience in production\n"
                             "Experience leading a team of engineers on one product\n\n"
                             "Why join us?\n\n- Real ownership from day one. Drive decisions.\n"
                             "Your fastest learning years. Build alongside founders.\n")
    check("'Why join us?' is a closing heading: the lines under it are not requirements",
          heading_kind("Why join us?") == "close" and len(got) == 2,
          str([r["text"][:28] for r in got]))

    print("generic keys and shared heads (F3-05)")
    alts = alternatives("Experience with offline sync and push alerts on web or mobile")
    check("'X on web or mobile' distributes the head to both tails",
          alts == ["Experience with offline sync and push alerts on web",
                   "Experience with offline sync and push alerts on mobile"], str(alts))
    check("'or equivalent' is a catch-all, never a tail to distribute",
          alternatives("B.Sc. in Computer Science or equivalent experience")[1]
          == "equivalent experience")
    page = C.fold("We ship the mobile apps and the web console with product and QA.")
    sc = lambda req: score_text(page, [{"text": req, "kind": "bullet", "nice": False}])[0]["status"]  # noqa: E731
    check("a bare 'mobile' on the page does not MATCH an offline-sync requirement",
          sc("Experience with offline sync and push alerts on web or mobile") != MATCHED)
    check("'QA' alone does not MATCH 'run each release ... alongside design and QA'",
          sc("Run each release end to end: scope, schedule and land it on time, alongside design "
             "and QA") == VARIANT)
    page2 = C.fold("Built offline sync and push alerts on mobile with Kafka and QA gates.")
    sc2 = lambda req: score_text(page2, [{"text": req, "kind": "bullet", "nice": False}])[0]["status"]  # noqa: E731
    check("the same offline-sync requirement MATCHES a page that carries its own phrase",
          sc2("Experience with offline sync and push alerts on web or mobile") == MATCHED)
    check("a specific name beside 'QA' still MATCHES ('Kafka and QA')",
          sc2("Experience with Kafka and QA") == MATCHED)
    check("a plural acronym is a name in a requirement ('our SDKs'), and 'Office' drops out",
          key_terms("Shape the roadmap for our SDKs, docs portal and sync jobs, "
                    "alongside the Design Office")[0] == ["SDKs"],
          str(key_terms("Shape the roadmap for our SDKs, docs portal and sync jobs, "
                        "alongside the Design Office")))
    check("a sentence-initial capital is not a name ('Decide when', 'Unblock the team')",
          _name_runs("Steer the design across services. Decide when to wait. Unblock the team")
          == [], str(_name_runs("Steer the design across services. Decide when to wait. "
                                "Unblock the team")))
    check("a name after a list colon is kept ('any one of: Vue in the browser')",
          _name_runs("Shipped work in any one of: Vue in the browser") == ["Vue"],
          str(_name_runs("Shipped work in any one of: Vue in the browser")))
    check("the verb after a Title Case label colon is not a name ('Hiring Plan: Hire ...')",
          "Hire" not in _name_runs("Hiring Plan: Hire the people and set up their onboarding"),
          str(_name_runs("Hiring Plan: Hire the people and set up their onboarding")))
    print("-" * 78)
    print("  SELF-TEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="coverage.py",
        description="requirement-by-requirement term coverage of a job ad, for the AI screener",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
EXAMPLES
  python3 coverage.py /abs/source/draft.html /abs/jd/company.txt
  python3 coverage.py /abs/source/draft.html /abs/jd/company.txt --json
  python3 coverage.py /abs/source/draft.html --map /abs/jobs/company/map.md
  python3 coverage.py --self-test

MAP MODE (--map)
  The rows are the Phase 2 map's rows instead of the ad's lines: one per table row, with its #,
  requirement text, Rank and Verdict, and the "ad's own term" column's entries as the row's KEY
  terms. Scoring against the page is unchanged. The summary adds "Rank 1-3: k/n MATCHED" and
  the required / nice-to-have split (a row is nice-to-have when its text opens with the marker
  or is one quoted phrase followed by "(nice to have)"). A row whose verdict is "absent" and
  whose term is on the page prints CHECK: a claim the map never licensed. The line "confirmed,
  not carried: N (rows ...)" names the confirmed rows the page scores ABSENT, and "confirmed,
  near variant only" the ones it scores VARIANT; both are readings and never change the exit
  code (SKILL.md Phase 5: a matching fact keeps its slot ahead of a non-matching line). The
  table's columns are found by their header words (#, Requirement, term, Rank, Verdict), so
  those names stay as SKILL.md Phase 2 writes them; a literal pipe in a cell is written \\|.
  With both an ad and --map, the map is scored and the ad is ignored.

THE THREE BUCKETS
  MATCHED  the ad's own term appears on the rendered page, at a word boundary.
  VARIANT  only a near form appears - a different inflection, a squashed spelling, the acronym
           where the ad spells it out or the reverse. This is the row that matters: the claim
           is true and the screener may not connect it.
  ABSENT   neither. Whether it can be answered at all is a ledger question.

  Requirements are the ad's bullets plus every "X+ years" clause. A years clause is scored
  against the page's own years claim AND against the sum of its dated spans, because a screener
  checking internal consistency does the same arithmetic and undated roles sum to zero.

  Headings are found with or without a colon (Requirements, Advantages, What you'll do,
  Nice to have ...). A Benefits / Perks / About Us / What we offer / Compensation heading
  closes the requirement list, and a nice-to-have block is scored in its own block.

EXIT CODES
  0 a reading was produced. Coverage is a reading, not a gate: a low count may be the correct
    outcome when the ledger cannot answer the ad.
  2 usage error, or fewer than 5 requirement lines parsed from the ad (fewer than 5 rows from
    the map with --map): its structure was not recognised, and a table built on what little
    parsed would read as full coverage.
""",
    )
    ap.add_argument("cv", nargs="?", help="absolute path to the CV source .html")
    ap.add_argument("jd", nargs="?", help="absolute path to the job ad as plain text")
    ap.add_argument("--map", help="absolute path to the Phase 2 map.md: score its table's rows, "
                                  "with the 'ad's own term' column as each row's key terms, "
                                  "instead of the ad's lines (the ad, if also given, is ignored)")
    ap.add_argument("--ledger", "--playbook", dest="playbook",
                    help="accepted for a uniform call; coverage reads the ad and the page, never "
                         "the ledger")
    ap.add_argument("--no-render", action="store_true",
                    help="score the source's text instead of the rendered PDF (no Chrome or "
                         "pdfjs; ship.py --no-render passes it). The table says so.")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()

    if a.self_test:
        return self_test()
    if not (a.cv and (a.jd or a.map)):
        ap.error("need <abs-cv.html> <abs-jd.txt>, <abs-cv.html> --map <abs-map.md>, or --self-test")

    cv_path = C.require_abs(a.cv, "cv")
    if a.map:
        jd_path = C.require_abs(a.map, "map")
        if a.jd:
            print(f"coverage.py: --map given; the ad {os.path.basename(a.jd)} is ignored",
                  file=sys.stderr)
        reqs = parse_map(open(jd_path, encoding="utf-8", errors="replace").read())
        if len(reqs) < MIN_REQUIREMENTS:
            print(f"coverage.py: FAIL: {len(reqs)} map row(s) parsed from "
                  f"{os.path.basename(jd_path)}, fewer than {MIN_REQUIREMENTS}.\n"
                  f"  The map table was not recognised: its header must carry a '#', a "
                  f"'Requirement ...', an\n  '... own term', a 'Rank' and a 'Verdict' column "
                  f"(SKILL.md Phase 2), followed by the |---| line.", file=sys.stderr)
            return 2
    else:
        jd_path = C.require_abs(a.jd, "jd")
        reqs = parse_requirements(open(jd_path, encoding="utf-8", errors="replace").read())
        if len(reqs) < MIN_REQUIREMENTS:
            print(f"coverage.py: FAIL: {len(reqs)} requirement line(s) parsed from "
                  f"{os.path.basename(jd_path)}, fewer than {MIN_REQUIREMENTS}.\n"
                  f"  The ad's headings were not recognised, so the table would score a fragment and\n"
                  f"  read as coverage. Check the ad text: put each requirement on its own line under a\n"
                  f"  heading such as 'Requirements' or 'What you'll do'.", file=sys.stderr)
            return 2
    res = run(cv_path, jd_path, reqs=reqs, no_render=a.no_render)
    res["map"] = bool(a.map)
    if a.no_render:
        print("coverage.py: --no-render: scored the source's text, not a rendered PDF",
              file=sys.stderr)
    if a.json:
        import json
        print(json.dumps(res, indent=2))
    else:
        print(render_table(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
