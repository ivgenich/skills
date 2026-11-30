#!/usr/bin/env python3
"""singleton.py - which confirmed terms a draft has dropped relative to the master.

The rule it enforces: **subtraction cannot fabricate, but it CAN delete a confirmed fact.**
Before any cut, refuse one that takes a term from one occurrence to zero. And the second half,
which is the half that actually shipped a defect: never backfill a vacated slot with a widened
claim. Deleting two words from one CV left a gap that was immediately filled with a wider term,
and that scope inflation went out in a real PDF.

So this prints both directions. A LOST list next to an INTRODUCED list is how a backfill looks.

Both pages are RE-RENDERED and re-extracted here. A drafter's reported numbers are a claim, not
a result - on one run a drafter wrote a verification it had never performed into an HTML comment,
where the next run would have read it as true.

Plurals and possessives are stemmed, because a naive token diff reported a term lost from a page
that carried both its plural and its possessive form.

A refusal that fires on every run is a refusal nobody reads: the TitleCase test
made every bullet-opening verb the master uses once (Delivered, Spearheaded, Analyzed, Align,
Own) load-bearing, so every tailored CV exited 1 and the orchestrator waived it by hand. A
TitleCase word that only ever opens a sentence or a bullet in the master is capitalised by
grammar, not a name (bearing). And a loss the author has justified is declared, not waived:
``--declared`` lists it under its own heading with the reason and leaves the exit code to the
losses nobody has answered for.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cvlib as C  # noqa: E402
import gate as G  # noqa: E402  capitalised_mid_sentence and the block mark L6 reads with

# Qualifier compounds the ledger happens to state but that carry no fact of their own: cutting
# 'production-critical' from a bullet loses an adjective, not a claim, and the hard refusal on it
# pushed drafters to keep every qualifier the master had (F1-06). Tested before the ledger
# membership below; every other ledger compound (prompt-engineering, code-quality, AI-generated,
# tool-calling, high-volume) stays load-bearing.
PROSE_COMPOUNDS = {
    "production-critical", "data-heavy", "operator-facing", "long-term", "performance-sensitive",
}


def profile(text: str) -> tuple[dict[str, int], dict[str, set[str]], set[str], set[str]]:
    counts: dict[str, int] = defaultdict(int)
    surfaces: dict[str, set[str]] = defaultdict(set)
    parts: set[str] = set()      # stems of the pieces of every hyphenated token
    pairs: set[str] = set()      # adjacent stems joined with '-', plus hyphenated stems whole
    prev = ""
    for tok in C.fold(text).split():
        clean = tok.strip(".,;:!?()[]{}\"'’—|")
        if not clean or clean.lower() in C.STOPWORDS:
            prev = ""
            continue
        s = C.stem(clean)
        if not s:
            prev = ""
            continue
        counts[s] += 1
        surfaces[s].add(clean)
        if "-" in s:
            pairs.add(s)
            parts.update(p for p in (C.stem(x) for x in s.split("-")) if p)
        if prev:
            pairs.add(f"{prev}-{s}")
        prev = s
    return counts, surfaces, parts, pairs


def segmented(src: C.Source) -> tuple[str, set[str]]:
    """The master as a sentence-start reader needs it: (text, names). The text keeps every
    block - a bullet, a paragraph, a title line, a skills cell - apart with gate.py's block
    mark, so a block's first word reads as a sentence start and a wrapped line never does;
    the <head>, styles and scripts are out, the contact line stays in. The names are the
    tokens of every span.name, the h1 and the contact line: names by construction, wherever
    they sit ('Example Labs' opens its own title line)."""
    html = re.sub(r"<head\b.*?</head\s*>", " ", src.src, flags=re.S | re.I)
    html = re.sub(r"<(style|script)\b.*?</\1\s*>", " ", html, flags=re.S | re.I)
    blocks = (C.fold(x) for x in C.strip_tags(G._BLOCK_TAG.sub("\x00", html)).split("\x00"))
    text = f" {G._SEG} ".join(b for b in blocks if b)
    names = {w.strip(".,;:!?()[]{}\"'’—|")
             for tup in re.findall(r'<span class="name"[^>]*>(.*?)</span>|<h1[^>]*>(.*?)</h1>'
                                   r'|<div class="contact"[^>]*>(.*?)</div>', src.src, re.S)
             for part in tup for w in C.fold(C.strip_tags(part)).split()}
    return text, names - {""}


def bearing(entry: dict, label_stems: set[str], ledger_text: str, master_text: str = "",
            names: set[str] | frozenset = frozenset()) -> bool:
    """Is a lost term a fact (hard refusal) or prose (informational)?

    Tests the SURFACE forms, not entry['term']: the term is stemmed and lowercased by
    profile(), so name_like() and .isupper() can never fire on it - keying off the term
    once collapsed this to 'contains a digit' and turned a real refusal into a pass.
    A hyphenated compound counts as load-bearing when the LEDGER itself states it
    ('code-quality', 'prompt-engineering'): a scope inflation that shipped was exactly such a
    lowercase compound, invisible to the name/digit/acronym tests. Ledger membership is the
    discriminator so that a qualifier compound the ledger never confirmed ('least-privilege')
    stays prose and a deliberate cut of it does not trip the hard refusal.

    ``master_text`` and ``names`` come from segmented(master). With them, a plain TitleCase
    word (name_like's last rule: Python, Kubernetes - and Delivered, Spearheaded, Analyzed,
    Align, Own) is load-bearing only when the master also writes it capitalised somewhere
    other than a sentence or bullet start (gate.capitalised_mid_sentence), or it is a token of
    an org or project name, the h1 or the contact line, or a number word (Six). A word that
    only ever opens a bullet is capitalised by grammar and is prose. Acronyms, inner capitals,
    dotted names, digits and hyphen compounds never reach that test and stay as they were.
    """
    if entry["term"] in label_stems:
        # A skills-row LABEL is document structure, not a fact. The playbook's §7 requires
        # the original label set, so folding a row away is a sanctioned edit.
        return False
    forms = entry.get("surfaces") or [entry["term"]]
    for f in forms:
        if re.search(r"\d", f) or (f.isupper() and len(f) > 1) or f.lower() in C.NUMBER_WORDS:
            return True
        if C.name_like(f):
            if (re.fullmatch(r"[A-Z][a-z]+", f) and master_text and f not in names
                    and not G.capitalised_mid_sentence(f, master_text)):
                continue          # TitleCase only where a sentence or bullet opens: a verb
            return True
        if re.sub(r"(?:['’]s|s)$", "", f.lower()) in PROSE_COMPOUNDS:
            continue
        if "-" in f and ledger_text and C.term_regex(f).search(ledger_text):
            return True
    return False


def declared_losses(path: str) -> list[tuple[str, str, bool]]:
    """(needle, reason, is_cut_line) per line of a --declared file. ``term: reason`` names one
    term; a line beginning ``Cut:`` is a cut note read for the terms it names in passing. Blank
    lines and ``#`` comments are skipped; a bare line is a term with no reason given."""
    out: list[tuple[str, str, bool]] = []
    for raw in open(path, encoding="utf-8"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if re.match(r"cut\s*:", line, re.I):
            out.append((line, line, True))
        elif ":" in line:
            term, reason = line.split(":", 1)
            out.append((term.strip().strip("`*\"'"), reason.strip() or "(no reason given)", False))
        else:
            out.append((line, "(no reason given)", False))
    return out


def declared_reason(entry: dict, decls: list[tuple[str, str, bool]]) -> str | None:
    """The reason a --declared file gives for this loss, or None. A ``term: reason`` line matches
    the term as the report prints it (its stem) or any master form of it; a ``Cut:`` line
    matches when it carries the term or a master form at a word boundary."""
    forms = [entry["term"]] + list(entry.get("surfaces") or [])
    low = {f.lower() for f in forms}
    for needle, reason, cut in decls:
        if cut:
            if any(C.term_regex(f).search(needle) for f in forms):
                return reason
        elif (needle.lower() in low or C.stem(needle) == entry["term"]
              or any(C.term_regex(needle).fullmatch(f) for f in forms)):
            return reason
    return None


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="singleton.py",
        description="report every term the draft takes from 1 occurrence to 0 against the master",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
EXAMPLES
  python3 singleton.py /abs/source/draft.html /abs/source/Master.html
  python3 singleton.py /abs/source/draft.html /abs/source/Master.html --json

HOW TO READ IT
  LOST 1->0    a term the master states exactly once and the draft does not state at all,
               split two ways:
                 LOAD-BEARING  a name, technology, acronym or figure. THIS is the hard refusal
                               the playbook states - restore it, or justify it in writing.
                               A TitleCase word that only ever opens a sentence or a bullet in
                               the master (Delivered, Spearheaded) is a verb, not a name: prose.
                 prose         function words and verbs carried out by a rewritten sentence.
                               Reported so a real loss cannot hide in the list; never a refusal.
               Only the load-bearing list sets the exit code. A refusal that fires on every
               rewritten summary is a refusal that gets ignored.
  DECLARED     a load-bearing loss the --declared file justifies, printed with its reason.
               It is read, not refused: it never sets the exit code.
  LOST n->0    stated more than once in the master and absent here. Usually a deliberate
               suppression (the playbook's §7 does this on purpose); confirm it is.
  INTRODUCED   present here and absent from the master. Read it against the LOST list: a
               vacated slot filled with a wider term is the recorded failure mode.

  --min-master N  only consider terms the master states at least N times (default 1)
  --declared FILE one justified loss per line, 'term: reason' (the term as this report
                  prints it, or its master form); a line beginning 'Cut:' is a cut note and
                  declares every term it names. '#' lines are comments.

EXIT CODES
  0 nothing undeclared went 1->0   1 at least one undeclared load-bearing term did   2 usage error
""",
    )
    ap.add_argument("draft", help="absolute path to the candidate .html")
    ap.add_argument("master", help="absolute path to the master .html")
    ap.add_argument("--min-master", type=int, default=1)
    ap.add_argument("--declared", metavar="FILE",
                    help="absolute path to the justified losses: one 'term: reason' per line, "
                         "or a line beginning 'Cut:' that names the term; a load-bearing loss "
                         "it declares prints under DECLARED with its reason and never sets the "
                         "exit code")
    ap.add_argument("--ledger", "--playbook", dest="playbook",
                    help="absolute path to the fact ledger (default: the shared order: "
                         "$JOBSCAN_LEDGER, profile.json ledger_path, <config dir>/ledger.md)")
    ap.add_argument("--no-render", action="store_true",
                    help="compare the two sources' own text instead of their rendered PDFs (no "
                         "Chrome or pdfjs; ship.py --no-render passes it)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--limit", type=int, default=40, help="rows per list in the table (default 40)")
    a = ap.parse_args()

    draft = C.require_abs(a.draft, "draft")
    master = C.require_abs(a.master, "master")
    decls = declared_losses(C.require_abs(a.declared, "--declared")) if a.declared else []

    if a.no_render:
        d, m = {"text": C.Source(draft).text}, {"text": C.Source(master).text}
    else:
        d = C.render(draft)
        m = C.render(master)
    seg_text, names = segmented(C.Source(master))
    dc, _, dparts, dpairs = profile(d["text"])
    mc, ms, mparts, mpairs = profile(m["text"])

    lost_once, lost_many, introduced = [], [], []
    for stem, n in sorted(mc.items()):
        if n < a.min_master or dc.get(stem, 0):
            continue
        # A pure hyphen/space tokenization move is not a loss: 'prompt engineering' edited to
        # 'prompt-engineering' reported 'prompt' LOST 1->0 while the fact survived. Skip a
        # stem that lives on as a piece of a draft hyphenated token, and a hyphenated stem
        # whose two words stand adjacent in the draft. A compound deleted outright matches
        # neither and still reports.
        if stem in dparts or ("-" in stem and stem in dpairs):
            continue
        entry = {"term": stem, "master": n, "surfaces": sorted(ms[stem])}
        (lost_once if n == 1 else lost_many).append(entry)
    for stem, n in sorted(dc.items()):
        if mc.get(stem, 0):
            continue
        if stem in mparts or ("-" in stem and stem in mpairs):
            continue
        introduced.append({"term": stem, "draft": n})

    label_stems = {
        C.stem(w.strip(".,;:!?()[]{}\"'")) for lab in re.findall(
            r'<div class="k">(.*?)</div>', open(master, encoding="utf-8").read(), re.S)
        for w in C.fold(lab).split()
    } - {""}

    ledger_path = C.playbook_path(getattr(a, "playbook", None))
    ledger_text = open(ledger_path, encoding="utf-8").read() if os.path.exists(ledger_path) else ""
    if not ledger_text:
        print(f"singleton.py: no ledger at {ledger_path}; a lost hyphenated compound reads as "
              f"prose, never load-bearing. Pass --ledger <abs.md>.", file=sys.stderr)
    bearing_list = [e for e in lost_once if bearing(e, label_stems, ledger_text, seg_text, names)]
    prose = [e for e in lost_once if not bearing(e, label_stems, ledger_text, seg_text, names)]
    declared = []
    if decls:
        for e in bearing_list:
            why = declared_reason(e, decls)
            if why is not None:
                e["declared"] = why
        declared = [e for e in bearing_list if "declared" in e]
        bearing_list = [e for e in bearing_list if "declared" not in e]

    if a.json:
        import json
        print(json.dumps({
            "draft": draft, "master": master, "declared_file": a.declared,
            "lost_1_to_0_load_bearing": bearing_list, "lost_1_to_0_declared": declared,
            "lost_1_to_0_prose": prose, "lost_n_to_0": lost_many, "introduced": introduced,
        }, indent=2))
    else:
        print(f"singleton.py  {os.path.basename(draft)}  vs  {os.path.basename(master)}")
        if a.no_render:
            print("  source text (--no-render): no rendered PDF was compared")
        else:
            print(f"  rendered {d['pages']}p/{d['chars']}ch  vs  {m['pages']}p/{m['chars']}ch")
        print("-" * 78)
        print(f"  LOST 1->0, LOAD-BEARING   {len(bearing_list)}   (the hard refusal"
              + (f"; {len(declared)} declared" if decls else "") + ")")
        for e in bearing_list[:a.limit]:
            print(f"      {e['term']:<28} master form: {', '.join(e['surfaces'])}")
        if len(bearing_list) > a.limit:
            print(f"      ... {len(bearing_list) - a.limit} more")
        if decls:
            print(f"  DECLARED    {len(declared)}   (justified in {os.path.basename(a.declared)}; "
                  f"read, not refused)")
            for e in declared[:a.limit]:
                print(f"      {e['term']:<28} master form: {', '.join(e['surfaces'])}")
                print(f"      {'':<28} reason: {e['declared']}")
        print(f"  LOST 1->0, prose          {len(prose)}   (informational, not a refusal)")
        if prose:
            print("      " + ", ".join(e["term"] for e in prose[:a.limit * 2]))
            if len(prose) > a.limit * 2:
                print(f"      ... {len(prose) - a.limit * 2} more")
        print(f"  LOST n->0   {len(lost_many)}   (confirm each suppression was intended)")
        for e in lost_many[:a.limit]:
            print(f"      {e['term']:<28} x{e['master']} in master: {', '.join(e['surfaces'])}")
        if len(lost_many) > a.limit:
            print(f"      ... {len(lost_many) - a.limit} more")
        print(f"  INTRODUCED  {len(introduced)}")
        print("      " + ", ".join(e["term"] for e in introduced[:a.limit * 2]))
        if len(introduced) > a.limit * 2:
            print(f"      ... {len(introduced) - a.limit * 2} more")
        print("-" * 78)
        if bearing_list and introduced:
            print("  CHECK FOR A BACKFILL: terms were dropped and other terms appeared. Read the two")
            print("  lists together before accepting either.")
        print("  " + ("SINGLETON FAIL" if bearing_list else "SINGLETON PASS"))
    return 1 if bearing_list else 0


if __name__ == "__main__":
    sys.exit(main())
