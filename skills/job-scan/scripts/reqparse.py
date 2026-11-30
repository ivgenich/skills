"""Requirement-line parser for job ads (standard library only).

Splits a job ad into candidate requirement lines: its bullets, the short unbulleted lines that sit
under a requirements-style heading, and every "X+ years" clause wherever it sits. Heading lines are
returned too (kind "heading"): scoring.requirement_split decides on its own rules which of them are
section headings, so a stored requirement that is really a heading can be recognised and dropped.

The parser never decides what the candidate has; it only finds what the ad asks for.
"""
from __future__ import annotations

import re

BULLET = re.compile(r"^\s*(?:[-*•‣●▪–—·o]\s+|\d+[.)]\s+)")
# A section heading: a short line that ends in a colon and carries nothing after it.
HEADING = re.compile(r"^[#>*\s]*[A-Za-z][^:\n]{0,60}:\s*$")
# A heading without a colon is recognised by its words, and must be heading-shaped: six words or
# fewer, no end punctuation.
OPEN_HEADING = re.compile(
    r"(?:(?:key|main|core|minimum|basic|preferred|required|your|the|our)\s+)?"
    r"(?:responsibilities|requirements|qualifications|skills|nice[\s-]to[\s-]haves?|advantages?|"
    r"bonus(?:\s+points)?|must[\s-]haves?|what\s+you(?:['’]ll|\s+will)\s+(?:do|bring|need)|"
    r"who\s+you\s+are|about\s+you|what\s+we(?:['’]re|\s+are)\s+looking\s+for|you\s+have|"
    r"you\s+bring)"
    r"(?:\s*(?:&|and|/)\s*[\w\s'’-]{1,40})?", re.I)
NICE_HEADING = re.compile(r"nice[\s-]to[\s-]have|advantage|bonus|preferred|\bplus\b", re.I)
# Where an ad stops listing requirements (benefits, about us, ...). Searched only in a
# heading-shaped line, so a requirement that begins "Ready to ..." is never dropped.
CLOSE_HEADING = re.compile(
    r"benefits|perks|about\s+us|why\s+join|what\s+we\s+offer|equal\s+opportunit|ready\s+to|"
    r"compensation|about\s+the\s+company|additional\s+information|who\s+we\s+are", re.I)
# Closing blocks that name the company or ask a question, matched on the whole heading
# ("Why you'll love working here", "Why Acme?", "About Acme:"). "About you" and "About the role"
# open a region and are excluded.
CLOSE_NAMED = re.compile(
    r"why\s+you['’]?ll\s+love|^why\s+[\w&.-]+\??$|"
    r"^about\s+(?!you\b|the\s+(?:role|position|job|team)\b|this\s+(?:role|position)\b)[\w&.'’-]+$|"
    r"^other$", re.I)
YEARS_CLAIM = re.compile(r"(\d{1,2})\s*\+?\s*years?", re.I)


def fold(text: str) -> str:
    """Collapse every whitespace run to one space."""
    return re.sub(r"\s+", " ", text).strip()


def heading_kind(raw: str) -> str | None:
    """'req', 'nice' or 'close' for a heading the lexicons recognise, 'neutral' for any other
    line ending in a colon, None for a line that is not a heading."""
    if BULLET.match(raw):
        return None
    core = re.sub(r"^[#>*\s]+|[*\s]+$", "", raw)
    colon = core.endswith(":")
    # A trailing '?' is heading punctuation like the colon ("Why join us?").
    core = core.rstrip("?: ").strip("* ")
    if not core:
        return None
    shaped = len(core.split()) <= 6 and not re.search(r"[.!?,;]$", core)
    if shaped and OPEN_HEADING.fullmatch(core):
        return "nice" if NICE_HEADING.search(core) else "req"
    # "What you'll do - day to day", "ADVANTAGES (preferred, not required)": an opening
    # heading with a qualifier after a spaced dash or in brackets.
    main = re.split(r"\s+[-–—]\s+|\s*\(", core, maxsplit=1)[0].strip()
    if main != core and len(main.split()) <= 6 and OPEN_HEADING.fullmatch(main):
        return "nice" if NICE_HEADING.search(core) else "req"
    if shaped and CLOSE_HEADING.search(core):
        return "close"
    if len(core.split()) <= 6 and not re.search(r"[.!,;]$", core) and CLOSE_NAMED.search(core):
        return "close"
    # A heading that opens with a nice-to-have word ("Preferred Experience", "Bonus points if
    # you have") opens a nice region.
    if (shaped and ":" not in core and NICE_HEADING.match(core)
            and not CLOSE_HEADING.search(core)):
        return "nice"
    if colon and HEADING.match(core + ":"):
        return "neutral"
    return None


def parse_requirements(jd: str) -> list:
    """[{"text", "kind", "nice"}] in ad order. kind: "bullet", "years", "heading"
    (a heading line without a colon) or "closed" (a line under a closing heading such as Benefits)."""
    reqs: list = []
    seen: set = set()

    def push(text: str, kind: str, nice: bool = False):
        t = fold(re.sub(r"^[#>\s]*", "", text)).strip(" .;:")
        t = re.sub(r"^\*\*(.*?)\*\*$", r"\1", t)
        if len(t.split()) < 3 or len(t) > 400:
            return
        key = t.lower()
        if key in seen:
            return
        seen.add(key)
        reqs.append({"text": t, "kind": kind, "nice": nice})

    # Join wrapped bullets: a continuation line is an indented, non-empty line that does not
    # itself start a bullet or a heading.
    joined, lines = [], (jd or "").splitlines()
    for raw in lines:
        if (joined and raw[:1] in " \t" and raw.strip()
                and not BULLET.match(raw) and not raw.lstrip().startswith("#")
                and BULLET.match(joined[-1])):
            joined[-1] = joined[-1].rstrip() + " " + raw.strip()
        else:
            joined.append(raw)

    # Many ads carry one requirement per line with no bullet marker, under a heading. A heading
    # opens a region: 'req', or 'nice' under a nice-to-have heading. A closing heading (Benefits,
    # About us) turns the region 'closed', and nothing in a closed region is a requirement until
    # an opening heading. A neutral colon heading opens 'req' unless a nice or closed region is
    # running. Two blank lines end an open region.
    state = None
    blanks = 0
    region: dict = {}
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
        if where == "closed":
            # Returned so the caller can name why it is not a requirement (offer text, an
            # equal-opportunity statement, ...); never a requirement.
            if raw.strip():
                push(BULLET.sub("", raw, count=1), "closed")
            continue
        if where == "heading":
            # A heading without a colon ("Nice to have", "About the Role") is returned for the
            # caller's own heading rules; a colon heading is unambiguous and never returned.
            if not raw.rstrip().endswith(":"):
                push(raw.strip(), "heading")
            continue
        if BULLET.match(raw):
            body = BULLET.sub("", raw, count=1)
            push(body, "years" if YEARS_CLAIM.search(body) else "bullet", where == "nice")
        elif where in ("req", "nice"):
            body = raw.strip()
            # A prose paragraph under a heading is not a requirement line.
            if len(body.split()) <= 45:
                push(body, "years" if YEARS_CLAIM.search(body) else "bullet", where == "nice")

    open_text = "\n".join("" if region.get(i) == "closed" else raw for i, raw in enumerate(joined))
    for sent in re.split(r"(?<=[.!?])\s+|\n{2,}", open_text):
        if YEARS_CLAIM.search(sent):
            for part in re.split(r"[•\n]|(?<=\d)\s*years?\s*,", sent):
                if YEARS_CLAIM.search(part):
                    push(BULLET.sub("", part, count=1), "years")
    return reqs
