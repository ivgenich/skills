#!/usr/bin/env python3
"""ats.py - the playbook's §6 assertions, run on the RENDERED PDF's text layer.

The HTML looking right proves nothing about what a parser reads. Every rule here exists because
a defect shipped: headings extracting as ``S U M M A R Y`` in four CVs at once, a hyphenated
keyword broken across a line so exact matching failed, a degree split across a line in two PDFs
that went out before anyone extracted the text, a middot in the contact line that swallowed the
email regex.

It also reports what an LLM screener notices and a keyword parser never does: whether the dated
timeline reconciles with the years the page claims. Undated roles sum to zero, so a screener
reads fewer years than the candidate has. That is a finding, not a footnote.

A15 is the one row that does not read the pdfjs text: it reads the fonts' ToUnicode maps. From
Chrome m156 Helvetica Neue Bold's space glyph maps to a line feed, which pdfjs hides and
pdfminer/pypdf print as one word per line.

Severities: FAIL is a parser-visible defect, or a current role longer than §6's range (A11).
WARN is a drafting-range or reconciliation finding that a human decides. Exit status: 1 on any
FAIL, 3 when a must-measure row (A3, A11, A14) was skipped without --no-source, else 0.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cvlib as C  # noqa: E402

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
LETTER_SPACED = re.compile(r"(?<![A-Za-z])(?:[A-Z] ){3,}[A-Z](?![A-Za-z])")
ROLE_HEADER = re.compile(r"\|.*(?:(?:19|20)\d{2}|Present)\s*$")
MAX_PAGES = 2
# A11b: words across the current role's bullets (default; ledger §6 'Current-role words: N'
# overrides). Tailored CVs that ran past ~250 words in 11-12 bullets hit the length a screener
# stops reading at.
ROLE_WORDS = C.DEFAULT_ROLE_WORDS
# Bold runs, with or without attributes, <strong> or <b>; never <br> or <body>.
BOLD = re.compile(r"<(strong|b)\b[^>]*>(.*?)</\1\s*>", re.S | re.I)


def phrase_set(src: C.Source, jd_terms: set[str] | None = None,
               jd_label: str = "jd") -> dict[str, str]:
    """Multi-word terms that must survive the line break, each tagged with its pool.

    Pools, in trust order:
      declared  every multi-word ``.nb`` span. The author marked it load-bearing, so NO length
                cap applies - the 2-3-word cap silently dropped 'native iOS and Android' and the
                check passed while exactly that phrase split in a shipped render.
                A declared phrase missing from the text layer entirely is itself a FAIL.
      jd        multi-word salient terms of the ad (--jd), filtered by jd_phrases(). The ad's own
                phrases are weight-bearing by definition and do not depend on the author's
                wrapping discipline. Absent-from-document is fine (not every ad term is
                claimable); split is a FAIL. With --map the pool is the Phase 2 map's 'ad's own
                term' column instead (map_phrases) and is tagged ``map``: ``jd_label`` names it.
      inferred  skills items and bolded phrases, capped at three words / 40 chars, because a
                long bold clause is SUPPOSED to wrap and flagging it is noise. Split is a FAIL;
                missing is a note.
    No phrase is listed here: a phrase known to split ('B.Sc. Software Engineering', say) is a
    .nb span on every source that carries it, so it rides in the declared pool.
    """
    pools: dict[str, str] = {}

    def put(p: str, pool: str):
        p = C.fold(p)
        if len(p.split()) >= 2 and re.search(r"[A-Za-z]", p):
            pools.setdefault(p, pool)

    for x in src.nb:                                 # the author marked these; trust them
        put(x, "declared")
    for t in jd_terms or ():
        put(t, jd_label)

    inferred = []
    for _, value in src.skill_rows:
        inferred += [i.strip(" .&") for i in
                     re.split(r",|\u00b7|\u2022", value.replace("(", ", ").replace(")", ", "))]
    inferred += [C.fold(C.strip_tags(x)) for _, x in BOLD.findall(src.src)]
    # A comma-split skills value yields clause fragments as well as terms: "cross-functional
    # delivery with product, design and QA" gives "design and QA", which is not a term and
    # wrapping it is not a defect. A compound noun carries no bare connector; an author-declared
    # .nb span may ("authentication and authorization"), which is why the pools differ.
    CONNECTOR = {"and", "or", "with", "the", "of", "in", "to", "for", "a", "an", "on", "at"}
    for i in inferred:
        if {w.lower() for w in C.fold(i).split()} & CONNECTOR:
            continue
        p = C.fold(i)
        if len(p.split()) <= 3 and len(p) <= 40:
            put(p, "inferred")
    return pools


def reconcile(total: int, biggest: int, undated: int) -> tuple[str, str]:
    """A13's verdict: (status, note) for ``total`` dated years against the page's largest years
    claim, with ``undated`` role headers that carry no dates.

    A shortfall of at most one year per undated role is the undated roles themselves: the
    screener's sum leaves them out, the page does not. That is accepted and prints ok. A
    shortfall the undated roles cannot cover is a WARN for a human; never a FAIL, because a
    parser reads nothing wrong here.
    """
    short = biggest - total
    note = f"dated spans sum to {total} years; the page's largest years claim is {biggest}+"
    if undated:
        note += (f"\n{undated} role header(s) carry no dates and therefore contribute ZERO to a "
                 f"summed timeline")
    if short <= 0:
        return C.PASS, note
    if short <= undated:
        return C.PASS, (f"accepted: {undated} undated roles; {total}y dated vs {biggest}+\n"
                        + note)
    note += (f"\nan LLM screener that sums the timeline reads fewer years than the page claims:"
             f" {short} short, " + (f"{undated} undated role(s) cover at most {undated}"
                                    if undated else "no undated role covers it"))
    return C.WARN, note


def jd_phrases(jd_text: str) -> set[str]:
    """The ad's multi-word terms for A3's jd pool: coverage.py's salient terms of every parsed
    requirement, filtered. Unfiltered, one real ad gave 71 terms, among them 'Engineer
    leading', 'Kubernetes AWS Python', 'Managers Support' and 'one. Drive': pairs
    straddling a clause or a list comma, which no page carries and whose split means nothing.
    A term is dropped when it
      - carries sentence punctuation (. ! ? , ; :) before a space or at its end ('one. Drive';
        'Node.js services' keeps its dot),
      - has a token of fewer than three letters or digits ('Go or'),
      - runs to five or more words,
      - does not stand, in that order, inside one line of the ad: 'Kubernetes AWS Python' and
        'Managers Support' are name runs read across the ad's commas,
      - consists only of generic words: cvlib's STOPWORDS and ROLE_VOCAB and coverage.py's
        BOILER and GENERIC, compared as written, by stem and by lemma ('using' is 'use',
        'Managers' is 'manager'); 'Tech Lead', 'Senior Engineer', 'software development' go.
    One entry per term, case folded. No list of the ad's phrases is written here.
    """
    import importlib
    cov = importlib.import_module("coverage")   # the sibling script, not the pip package
    keep = _phrase_filter([C.fold(ln) for ln in jd_text.splitlines() if ln.strip()])
    out: dict[str, str] = {}
    for req in cov.parse_requirements(jd_text):
        for t in cov.salient_terms(req["text"]):
            t = C.fold(t)
            if t.lower() not in out and keep(t):
                out[t.lower()] = t
    return set(out.values())


def map_phrases(map_text: str) -> set[str]:
    """A3's map pool (--map): the multi-word entries of the Phase 2 map's 'ad's own term'
    column (coverage.parse_map), through the same filters as jd_phrases(). The 'inside one
    line' filter runs over the map's own lines, which a term in its cell always satisfies: the
    map's terms are hand-written phrases, not name runs read across commas."""
    import importlib
    cov = importlib.import_module("coverage")
    keep = _phrase_filter([C.fold(ln) for ln in map_text.splitlines() if ln.strip()])
    out: dict[str, str] = {}
    for row in cov.parse_map(map_text):
        for t in row["map_terms"]:
            t = C.fold(t)
            if t.lower() not in out and keep(t):
                out[t.lower()] = t
    return set(out.values())


def _phrase_filter(lines: list[str]):
    """The jd_phrases() filters as one predicate over a candidate term, so the jd pool and the
    map pool are filtered the same way. ``lines`` are the folded non-empty lines of the text the
    term must stand inside, in that order, on one line."""
    import importlib
    cov = importlib.import_module("coverage")
    generic = ({w.lower() for w in C.STOPWORDS} | {w.lower() for w in C.ROLE_VOCAB}
               | {w.lower() for w in cov.BOILER} | set(cov.GENERIC))
    generic_lemmas = {C.lemma(w) for w in generic}

    def is_generic(tok: str) -> bool:
        t = tok.lower().strip("'’")
        return t in generic or C.stem(t) in generic or C.lemma(t) in generic_lemmas

    def keep(t: str) -> bool:
        toks = t.split()
        if len(toks) < 2 or len(toks) >= 5:
            return False
        if re.search(r"[.!?,;:](?:\s|$)", t):
            return False
        if any(len(re.sub(r"[^A-Za-z0-9]", "", x)) < 3 for x in toks):
            return False
        pat = C.term_regex(t)
        if not any(pat.search(ln) for ln in lines):
            return False
        return not all(is_generic(x) for x in toks)

    return keep


def check(pdf: str, source: str | None, bullets_range: tuple[int, int],
          jd_terms: set[str] | None = None, master: str | None = None,
          no_source: bool = False, jd_label: str = "jd",
          role_words: int = ROLE_WORDS) -> C.Report:
    """``no_source`` says the operator asked for a source-less run (--no-source): the rows that
    need the source then SKIP as requested. Without it a missing source is an INCOMPLETE run.
    ``jd_label`` names the pool ``jd_terms`` came from in A3's note and split tags: 'jd' for
    --jd, 'map' for --map."""
    ext = C.extract_pdf(pdf, source=source)
    raw, folded = ext["text"], C.fold(ext["text"])
    src = C.Source(source) if source else None
    rep = C.Report("ats.py", pdf)

    rep.add("A1", "pages", ext["pages"], f"<= {MAX_PAGES}",
            C.PASS if ext["pages"] <= MAX_PAGES else C.FAIL)

    splits = re.findall(r"(\w+)-\n\s*(\w+)", raw)
    rep.add("A2", "hyphen+newline splits", len(splits), "== 0",
            C.PASS if not splits else C.FAIL,
            ", ".join(f"{a}-↵{b}" for a, b in splits[:6]) +
            ("\nwrap each in <span class=\"nb\">; Chrome writes a real newline after the hyphen"
             if splits else ""))

    if src:
        broken, missing_declared, missing_note = [], [], []
        pools = phrase_set(src, jd_terms, jd_label)
        sizes = {k: sum(1 for v in pools.values() if v == k)
                 for k in ("declared", jd_label, "inferred")}
        for p, pool in pools.items():
            pat = C.term_regex(p)
            if not pat.search(folded):
                if pool == "declared":
                    missing_declared.append(p)   # the author wrapped it; it must exist
                elif pool == "inferred":
                    missing_note.append(p)
                continue                          # an absent jd phrase is simply not claimed
            if any("\n" in m.group(0) for m in pat.finditer(raw)):
                broken.append(f"{p} [{pool}]")
        rep.add("A3", "multi-word phrase splits", len(broken) + len(missing_declared), "== 0",
                C.PASS if not (broken or missing_declared) else C.FAIL,
                f"phrase pool: declared {sizes['declared']} / {jd_label} {sizes[jd_label]} / "
                f"inferred {sizes['inferred']}" + ("" if jd_terms is not None else " (no --jd)") +
                ("\nsplit: " + ", ".join(repr(b) for b in broken[:8]) if broken else "") +
                (("\ndeclared .nb phrase missing from the text layer entirely: "
                  + ", ".join(repr(x) for x in missing_declared[:6])) if missing_declared else "") +
                (f"\ninferred, not found (note only): {missing_note[:6]}" if missing_note else ""))
    else:
        rep.add("A3", "multi-word phrase splits", "-", "== 0", C.SKIP,
                "needs --source: the term set is the document's own .nb spans, skills items and\n"
                "bolded phrases. A phrase can be absent from the raw text and present once the\n"
                "newlines are folded out, which is exactly how it hides from a naive check.",
                requested=no_source)

    lig = re.findall(r"[ﬀ-ﬆ]", raw)
    rep.add("A4", "ligatures", len(lig), "== 0", C.PASS if not lig else C.FAIL,
            "a ligature makes the whole word invisible to exact keyword matching")

    spaced = LETTER_SPACED.findall(raw)
    hmiss = []
    if src:
        hmiss = [h for h in src.h2 if not C.term_regex(h).search(folded)]
    rep.add("A5", "section headings unbroken", len(spaced) + len(hmiss), "== 0",
            C.PASS if not (spaced or hmiss) else C.FAIL,
            (f"letter-spaced: {spaced[:4]}  (keep heading letter-spacing <= 0.8px)" if spaced else "") +
            (f"\nheadings missing from the text layer: {hmiss}" if hmiss else "") +
            ("" if (spaced or hmiss) else
             ("checked " + ", ".join(src.h2) if src else "no --source: letter-spacing check only")))

    brit = C.british_hits(folded)
    rep.add("A6", "American spelling", len(brit), "== 0", C.PASS if not brit else C.FAIL,
            ", ".join(f"{b} -> {a}" for b, a in brit[:8]))

    # Pure ASCII: the em dash fails like any other character (the org line takes a colon).
    nonascii = re.findall(r"[^\x00-\x7F]", raw)
    kinds = sorted(set(nonascii))
    rep.add("A7", "non-ASCII, em dash included", len(nonascii), "== 0 (pure ASCII)",
            C.PASS if not nonascii else C.FAIL,
            ("; ".join(f"{hex(ord(c))} {c!r} x{nonascii.count(c)}" for c in kinds) +
             ("\nno em dash on the page: an org line takes a colon ('Name: what it does')"
              if "—" in kinds else "") +
             "\nligatures, en dashes, smart quotes and middots hide words from exact matching"
             if nonascii else
             "the cheap catch-all: it also catches en dashes in dates, a middot in the contact\n"
             "line, smart quotes and ligatures, each hiding a word from exact matching"))

    serial = re.findall(r"\w+, (?:and|or) \w+", folded)
    rep.add("A8", "serial commas", len(serial), "== 0", C.PASS if not serial else C.FAIL,
            "; ".join(serial[:4]))

    spans = C.date_spans(folded)
    wrong = [f"{a}{s}{b}" for a, b, s in spans if s != "-"]
    rep.add("A9", "date ranges use U+002D", len(wrong), "== 0", C.PASS if not wrong else C.FAIL,
            ", ".join(wrong[:6]) or f"{len(spans)} ranges, all plain hyphens")

    # Orphaned role header: the header line alone at the foot of a page with its description
    # starting the next one. page-break-inside on .prior protects the line from splitting, not
    # the header from its body; only page-break-after: avoid does that.
    orphans = []
    by_page: dict[int, list[str]] = {}
    for ln in ext["lines"]:
        by_page.setdefault(ln["page"], []).append(ln["text"])
    for page in sorted(by_page)[:-1]:
        last = by_page[page][-1].strip()
        nxt = by_page[page + 1][0].strip() if by_page.get(page + 1) else ""
        looks_header = bool(ROLE_HEADER.search(last)) or (
            src is not None and any(C.fold(p) == last for p in src.prior_all)
        )
        if looks_header and not (ROLE_HEADER.search(nxt) or re.match(r"^[A-Z][A-Z &]+$", nxt)):
            orphans.append(f"p{page} ends '{last[:46]}' and p{page+1} starts '{nxt[:40]}'")
    rep.add("A10", "no orphaned role header", len(orphans), "== 0",
            C.PASS if not orphans else C.FAIL,
            "\n".join(orphans) or "every page break lands between a role and the next, not inside one")

    lo, hi = bullets_range
    if src:
        # Above the range FAILs: 12-bullet CVs once shipped with this row a WARN
        # nobody read. Below it stays a WARN, because a short role is a choice a human can make.
        n = len(src.bullets)
        rep.add("A11", "bullets in the current role", n, f"{lo}-{hi}",
                C.PASS if lo <= n <= hi else (C.FAIL if n > hi else C.WARN),
                "" if lo <= n <= hi else
                (f"over §6's {lo}-{hi}: a longer block is a block that does not get read. Merge two\n"
                 f"bullets that carry one fact, or move one into a prior role or the project"
                 if n > hi else
                 f"under §6's {lo}-{hi}: a WARN, not a parser defect; check nothing was cut to fit"))
        words = sum(src.bullet_lengths)
        mwords = None
        if master and os.path.exists(master):
            mwords = sum(C.Source(master).bullet_lengths)
        rep.add("A11b", "words in the current role", words,
                f"<= {role_words} (warn)" + (f"; master {mwords}" if mwords is not None else ""),
                C.PASS if words <= role_words else C.WARN,
                "" if words <= role_words else
                "the role reads long at any bullet count; cut qualifiers before cutting a fact")
    else:
        rep.add("A11", "bullets in the current role", "-", f"{lo}-{hi}", C.SKIP, "needs --source",
                requested=no_source)
        rep.add("A11b", "words in the current role", "-", f"<= {role_words} (warn)", C.SKIP,
                "needs --source", requested=no_source)

    ident = []
    if not EMAIL.search(folded):
        ident.append("no address matching an email regex in the text layer")
    if src:
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", src.src, re.S)
        name = C.fold(C.strip_tags(h1.group(1))) if h1 else ""
        if name and not C.term_regex(name).search(folded):
            ident.append(f"the name {name!r} does not extract")
    rep.add("A12", "name and email extract", len(ident), "== 0",
            C.PASS if not ident else C.FAIL, "; ".join(ident))

    # Internal consistency, which is the AI screener's own check and no parser's.
    total = C.timeline_years(folded)
    claims = sorted({int(m) for m in C.YEARS_CLAIM.findall(folded)}, reverse=True)
    undated = 0
    if src:
        undated = sum(1 for h in src.prior if not re.search(r"(?:19|20)\d{2}", h))
    biggest = claims[0] if claims else 0
    status, note = reconcile(total, biggest, undated)
    rep.add("A13", "timeline reconciles with claim", f"{total}y vs {biggest}+",
            "no shortfall", status, note)

    if src:
        dirty = [
            C.fold(C.strip_tags(d))
            for d in re.findall(r'<span class="d"[^>]*>(.*?)</span>', src.src, re.S)
            if re.sub(r"[\s|]", "", re.sub(r"(?:19|20)\d{2}|Present|[-–—]", "",
                                          C.fold(C.strip_tags(d)), flags=re.I))
        ]
        rep.add("A14", "date field holds only a date", len(dirty), "== 0",
                C.PASS if not dirty else C.FAIL,
                ", ".join(repr(d) for d in dirty[:4]) +
                ("\nmove the qualifier into the description line; a parser reads this span as the\n"
                 "employment date" if dirty else ""))
    else:
        rep.add("A14", "date field holds only a date", "-", "== 0", C.SKIP, "needs --source",
                requested=no_source)

    # A15 reads the PDF's font text maps, not the pdfjs text above: pdfjs rebuilds lines by
    # position and hides this defect completely.
    ctrl = C.pdf_control_maps(pdf)
    rep.add("A15", "spaces read as spaces (font text maps)", len(ctrl), "== 0",
            C.PASS if not ctrl else C.FAIL,
            ", ".join(ctrl[:4]) +
            ("\na font's text map turns a printed glyph into a control character, so pdfminer and\n"
             "pypdf put every word in that font on its own line. Chrome m156+ does this to Helvetica\n"
             "Neue Bold: keep the master's @font-face that sends weight 700 to Helvetica Bold"
             if ctrl else ""))
    return rep


def guess_source(pdf: str) -> str | None:
    stem = re.sub(r"\.pdf$", "", os.path.basename(pdf), flags=re.I)
    d = os.path.dirname(os.path.abspath(pdf))
    for cand in (
        os.path.join(d, "source", stem + ".html"),
        os.path.join(d, stem + ".html"),
        os.path.join(os.path.dirname(d), "source", stem + ".html"),
    ):
        if os.path.exists(cand):
            return cand
    return None


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="ats.py",
        description="the playbook's §6 assertions on a rendered PDF's text layer",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
EXAMPLES
  python3 ats.py /abs/out/Candidate_Company.pdf
  python3 ats.py /abs/out/draft.pdf --source /abs/source/draft.html
  python3 ats.py /abs/out/draft.pdf --source /abs/source/draft.html --jd /abs/jobs/co/jd.txt
  python3 ats.py /abs/out/draft.pdf --source /abs/source/draft.html --map /abs/jobs/co/map.md
  python3 ats.py /abs/out/draft.pdf --json

LEDGER §6 (optional lines; defaults when absent)
  Current-role bullets: MIN-MAX   A11's range (default 8-11; --bullets overrides)
  Current-role words: N           A11b's cap (default 230)

A3's POOL: --jd AND --map
  --jd adds the ad's multi-word phrases (jd_phrases, filtered) to A3 as the "jd" pool. --map
  builds that pool from the Phase 2 map's "ad's own term" column instead (map_phrases, the
  same filters), tagged [map] in the split list, and the pool line reads
  "declared N / map N / inferred N". Given both, the map pool replaces the jd pool.

WHY --source
  Four checks need the document's own vocabulary rather than a list hardcoded here: which
  multi-word phrases must survive a line break (A3), which section headings must extract
  unbroken (A5), the bullet count and length (A11, A11b) and the date fields (A14). ats.py
  looks for <pdfdir>/source/<stem>.html, <pdfdir>/<stem>.html and <pdfdir>/../source/<stem>.html
  on its own. When none resolves it exits 2 rather than skip them: a run that silently skipped
  A3 once printed no FAIL over a split keyword. --no-source asks for that run on purpose.

EXIT CODES
  0 no FAIL rows (WARN and requested SKIPs do not fail)   1 at least one FAIL
  2 usage error, or no source resolved without --no-source
  3 INCOMPLETE: not reachable from this CLI. A missing source exits 2 first, and --no-source
    makes every skip a requested one; the code exists for callers of check()
""",
    )
    ap.add_argument("pdf", help="absolute path to the rendered .pdf")
    ap.add_argument("--source", help="absolute path to the .html it was rendered from")
    ap.add_argument("--no-source", action="store_true",
                    help="run without a source on purpose; A3, A11, A11b and A14 SKIP as requested")
    ap.add_argument("--master", help="absolute path to the master .html, for A11b's comparison "
                                     "(default: a *Master*.html beside the source, else the "
                                     "ledger's source/ folder)")
    ap.add_argument("--jd", help="absolute path to jd.txt; its multi-word terms, filtered "
                                 "(jd_phrases: no clause punctuation, no token under three "
                                 "letters, under five words, on one line of the ad, not all "
                                 "generic words), join the A3 set as the jd pool")
    ap.add_argument("--map", help="absolute path to the Phase 2 map.md; the multi-word entries "
                                  "of its 'ad's own term' column, through the same filters as "
                                  "--jd, form A3's pool, tagged [map]. With --jd too, the map "
                                  "pool REPLACES the jd pool")
    ap.add_argument("--print-jd-pool", action="store_true",
                    help="with --jd or --map: list the filtered pool on stderr before the report")
    ap.add_argument("--bullets", default=None, metavar="MIN:MAX",
                    help="bullet range for the current role: above MAX FAILs (A11), below MIN "
                         "warns. Default: ledger §6 'Current-role bullets: MIN-MAX', else 8:11")
    ap.add_argument("--ledger", "--playbook", dest="playbook",
                    help="absolute path to the fact ledger, read for §6's 'Current-role bullets:' "
                         "and 'Current-role words:' lines (default: the shared order; a missing "
                         "ledger leaves the defaults 8-11 and 230)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    pdf = C.require_abs(a.pdf, "pdf")
    source = None if a.no_source else (a.source or guess_source(pdf))
    if source:
        source = C.require_abs(source, "--source")
    elif not a.no_source:
        print(f"ats.py: no source .html resolved for {os.path.basename(pdf)}; looked in "
              f"<pdfdir>/source, <pdfdir> and <pdfdir>/../source.\n"
              f"        pass --source /abs/<stem>.html, or --no-source to run A3, A11, A11b and "
              f"A14 as skips on purpose.", file=sys.stderr)
        return 2
    master = None
    if source:
        master = C.require_abs(a.master, "--master") if a.master else C.master_path(None, near=source)
    try:
        settings = C.page_settings(a.playbook)
    except C.LedgerError as e:
        print("ats.py: %s" % e, file=sys.stderr)
        return 2
    if a.bullets:
        try:
            lo, hi = (int(x) for x in a.bullets.split(":"))
        except ValueError:
            C.usage_exit("ats.py: --bullets wants MIN:MAX, e.g. 8:11, got %r" % a.bullets)
    else:
        lo, hi = settings["bullets"]
    jd_terms, jd_label = None, "jd"
    if a.jd and not a.map:
        jd_path = C.require_abs(a.jd, "jd")
        jd_terms = jd_phrases(open(jd_path, encoding="utf-8").read())
    elif a.map:
        jd_path = C.require_abs(a.map, "map")
        jd_terms, jd_label = map_phrases(open(jd_path, encoding="utf-8").read()), "map"
        if a.jd:
            print(f"ats.py: --map given; its pool replaces the jd pool of "
                  f"{os.path.basename(a.jd)}", file=sys.stderr)
    if jd_terms is not None and a.print_jd_pool:
        print(f"ats.py: {jd_label} pool, {len(jd_terms)} terms from {os.path.basename(jd_path)}:"
              "\n  " + "\n  ".join(sorted(jd_terms, key=str.lower)), file=sys.stderr)

    rep = check(pdf, source, (lo, hi), jd_terms=jd_terms, master=master, no_source=a.no_source,
                jd_label=jd_label, role_words=settings["role_words"])
    print(rep.to_json() if a.json else rep.render())
    return rep.exit_code()


if __name__ == "__main__":
    sys.exit(main())
