#!/usr/bin/env python3
"""edit.py - anchored edits with a count guarantee: every OLD occurs exactly once (or exactly the
count its pair declares), every pair is written or none is, and a whole <li> moves as one
element. It replaces the ad-hoc replace helpers each merge used to rewrite (merge.md, step 5).

    python3 edit.py <abs file> --replace OLD NEW [--replace OLD NEW ...] [--pairs <abs file>]
                    [--move-li "<text in one li>" (--before | --after) "<text in another li>"]
                    [--dry-run] [--backup]

PAIRS FILE (multi-line OLD and NEW; a shell argument cannot carry a newline cleanly)
  Blocks separated by a line holding only ---. Each block:
      old:
      <one or more lines, taken exactly as written, joined with newlines>
      new:
      <one or more lines; no line at all deletes OLD>
  Text on the old: or new: line itself, after one space, is the first line. A `count: N` line
  before old: requires exactly N occurrences (default 1); a line starting with # before old:
  is a comment. --replace pairs apply first, then the file's, in order, each counted against
  the text as the earlier pairs left it.

--move-li
  Both anchors are matched against each <li>...</li> element's raw HTML and its tag-stripped
  text, so the visible words work even when a <span> breaks them up in the source. The element
  moves with its own line (indentation and newline), so the markup stays valid.

OUTPUT
  replaced N: <first 60 chars of OLD>                 per pair, newlines shown as \\n
  moved li: <first 60 chars> before|after <first 60 chars>

EXIT CODES
  0 written (with --dry-run: every edit would apply; nothing written)
  1 refused: an OLD found 0 or 2+ times (the message names the pair and its count), or a
    --move-li anchor matching more or less than one <li>. Nothing is written, not one pair.
  2 usage: a relative or missing path, no edit asked for, a malformed pairs file
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys

LI = re.compile(r"<li\b[^>]*>.*?</li>", re.S)


def die(msg: str) -> None:
    print(f"edit.py: {msg}", file=sys.stderr)
    sys.exit(2)


def short(s: str) -> str:
    return s.replace("\n", "\\n")[:60]


def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s)).strip()


def parse_pairs(path: str) -> list[tuple[str, str, int]]:
    """The pairs file: --- separated blocks of count:/# lines, old:, its lines, new:, its lines."""
    pairs = []
    for i, block in enumerate(re.split(r"(?m)^---\s*$", open(path, encoding="utf-8").read()), 1):
        lines = block.split("\n")
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            continue
        count, k = 1, 0
        while k < len(lines) and not lines[k].startswith("old:"):
            if lines[k].startswith("count:"):
                count = int(lines[k][6:].strip() or "1")
            elif not lines[k].startswith("#"):
                die(f"pairs block {i}: expected old:, count: or a # comment, got {lines[k]!r}")
            k += 1
        if k == len(lines):
            die(f"pairs block {i}: no old: line")

        def first(ln: str) -> list[str]:
            rest = ln[4:]
            return [rest[1:] if rest.startswith(" ") else rest] if rest.strip() else []
        old, k = first(lines[k]), k + 1
        while k < len(lines) and not lines[k].startswith("new:"):
            old.append(lines[k])
            k += 1
        if k == len(lines):
            die(f"pairs block {i}: no new: line")
        new = first(lines[k]) + lines[k + 1:]
        if not "\n".join(old):
            die(f"pairs block {i}: empty old:")
        pairs.append(("\n".join(old), "\n".join(new), count))
    return pairs


def apply_pairs(text: str, pairs: list[tuple[str, str, int]]) -> tuple[str, list[str], list[str]]:
    """(new text, what changed, refusals). A refusal stops nothing being written by the caller."""
    done, bad = [], []
    for old, new, count in pairs:
        n = text.count(old)
        if n != count:
            bad.append(f"refused ({n} found, {count} required): {short(old)}")
            continue
        text = text.replace(old, new)
        done.append(f"replaced {n}: {short(old)}")
    return text, done, bad


def find_li(text: str, anchor: str) -> list[re.Match]:
    return [m for m in LI.finditer(text) if anchor in m.group(0) or anchor in strip_tags(m.group(0))]


def line_span(text: str, m: re.Match) -> tuple[int, int]:
    """The element's span widened to its own line when nothing else shares that line."""
    s, e = m.start(), m.end()
    ls = text.rfind("\n", 0, s) + 1
    if not text[ls:s].strip():
        s = ls
    le = text.find("\n", e)
    if le != -1 and not text[e:le].strip():
        e = le + 1
    return s, e


def move_li(text: str, what: str, target: str, before: bool) -> tuple[str, list[str], list[str]]:
    a, b = find_li(text, what), find_li(text, target)
    where = "before" if before else "after"
    bad = [f"refused --move-li: {len(x)} <li> match {short(t)!r}, need exactly 1"
           for x, t in ((a, what), (b, target)) if len(x) != 1]
    if not bad and a[0].start() == b[0].start():
        bad.append("refused --move-li: both anchors name the same <li>")
    if bad:
        return text, [], bad
    s, e = line_span(text, a[0])
    chunk = text[s:e] if text[s:e].endswith("\n") else text[s:e] + "\n"
    rest = text[:s] + text[e:]
    ts, te = line_span(rest, find_li(rest, target)[0])
    if before:
        out = rest[:ts] + chunk + rest[ts:]
    else:
        tail = rest[ts:te]
        out = rest[:te] + ("" if tail.endswith("\n") else "\n") + chunk + rest[te:]
        out = out if rest[te:] or tail.endswith("\n") else out.rstrip("\n")
    return out, [f"moved li: {short(strip_tags(a[0].group(0)))} {where} {short(strip_tags(b[0].group(0)))}"], []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 epilog="\n\n".join(__doc__.split("\n\n")[2:]),
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", help="absolute path to the file to edit (the CV source .html)")
    ap.add_argument("--replace", nargs=2, action="append", default=[], metavar=("OLD", "NEW"),
                    help="replace OLD, which must occur exactly once, with NEW; repeatable")
    ap.add_argument("--pairs", metavar="FILE", help="absolute path to a pairs file (format below)")
    ap.add_argument("--move-li", metavar="TEXT", help="unique text inside the <li> to move")
    ap.add_argument("--before", metavar="TEXT", help="unique text inside the <li> to land before")
    ap.add_argument("--after", metavar="TEXT", help="unique text inside the <li> to land after")
    ap.add_argument("--dry-run", action="store_true", help="print the plan; write nothing")
    ap.add_argument("--backup", action="store_true", help="write <file>.bak before the file")
    a = ap.parse_args()
    for p in (a.file, a.pairs):
        if p is not None and not os.path.isabs(p):
            die(f"absolute paths only: {p}")
        if p is not None and not os.path.isfile(p):
            die(f"no such file: {p}")
    if (a.before or a.after) and not a.move_li:
        die("--before/--after need --move-li")
    if a.move_li and bool(a.before) == bool(a.after):
        die("--move-li takes exactly one of --before or --after")
    if not (a.replace or a.pairs or a.move_li):
        die("nothing to do: give --replace, --pairs or --move-li")
    text = open(a.file, encoding="utf-8", newline="").read()
    pairs = [(o, n, 1) for o, n in a.replace] + (parse_pairs(a.pairs) if a.pairs else [])
    new, done, bad = apply_pairs(text, pairs)
    if a.move_li:
        new, moved, bad2 = move_li(new, a.move_li, a.before or a.after, bool(a.before))
        done, bad = done + moved, bad + bad2
    if bad:
        for b in bad:
            print(f"  {b}", file=sys.stderr)
        print(f"edit.py: {len(bad)} of {len(pairs) + bool(a.move_li)} edits refused; nothing written",
              file=sys.stderr)
        return 1
    for d in done:
        print(("  would have " if a.dry_run else "  ") + d)
    if a.dry_run:
        print(f"edit.py: dry run, nothing written ({len(done)} edits would apply)")
        return 0
    if a.backup:
        shutil.copy2(a.file, a.file + ".bak")
    open(a.file, "w", encoding="utf-8", newline="").write(new)
    print(f"edit.py: wrote {a.file}" + (f" (backup {os.path.basename(a.file)}.bak)" if a.backup else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
