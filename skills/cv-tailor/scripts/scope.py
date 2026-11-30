#!/usr/bin/env python3
"""scope.py - mobile-platform evidence on a page whose ad names no mobile platform. OPT-IN.

An optional rule for a candidate whose history includes mobile work they do not want pitched on
web or backend ads. It runs only when ledger §6 carries the line

    Suppress mobile evidence on non-mobile ads

and otherwise prints 'skip (not enabled)' and exits 0. When enabled, a page for an ad that names
no mobile platform carries no mobile evidence in the parts a reader takes as the current pitch:
the headline, the summary, the current role's bullets and the skills rows. The earlier roles are
history and keep their titles and lines (a role line must match the candidate's public profile),
so they are never read here, and neither is a skills row whose label starts with "Earlier".

The defect it catches: a CV for a web/AI ad carrying an iOS SDK in a current-role bullet, an
iOS-Android parity check in another and a "Frontend & Mobile" skills row, which every other gate
passes because no rule reads the page against the ad's platform.

    python3 scope.py <abs page.html> <abs jd.txt> [--ledger <abs ledger.md>] [--force]

Exit 0: not enabled, the ad names a mobile platform (nothing to check), or the page is clean.
Exit 1: a mobile term in the headline, summary, current role or a skills row.
Exit 2: usage error (a file missing, or an empty ad).

It names terms, never lines to add: a hit is cut or rewritten, never answered with more text.
It is a term scan, so a line whose object is a mobile SDK but names no platform is not caught;
V-facts reads those against the ledger.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cvlib as C  # noqa: E402

# The platform terms. Case-insensitive except Swift, which is also an English adjective.
MOBILE_I = re.compile(
    r"(?<![A-Za-z0-9])(mobile|iOS|Android|React Native|Kotlin|Flutter|Xcode|SwiftUI|"
    r"Objective-C|Jetpack Compose|App Store|Google Play|iPhone|iPad)(?![A-Za-z0-9])",
    re.I,
)
MOBILE_CS = re.compile(r"(?<![A-Za-z0-9])Swift(?![A-Za-z0-9])")


def terms(text: str) -> list[str]:
    found = [m.group(1) for m in MOBILE_I.finditer(text)] + [m.group(0) for m in MOBILE_CS.finditer(text)]
    seen, out = set(), []
    for t in found:
        k = t.lower()
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out


def parts(s: C.Source) -> list[tuple[str, str]]:
    """The places a reader takes as the current pitch, each with a label for the report."""
    out = [("headline", s.headline), ("summary", s.summary)]
    out += [(f"bullet {i}", b) for i, b in enumerate(s.bullets, 1)]
    out += [(f"skills row '{k}'", f"{k} {v}") for k, v in s.skill_rows
            if not k.strip().lower().startswith("earlier")]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("html", help="absolute path to the page source")
    ap.add_argument("ad", help="absolute path to the ad (jd.txt)")
    ap.add_argument("--ledger", "--playbook", dest="playbook",
                    help="absolute path to the fact ledger, read for §6's opt-in line (default: "
                         "the shared order)")
    ap.add_argument("--force", action="store_true",
                    help="run the check even when ledger §6 does not opt in")
    a = ap.parse_args(argv)
    for p in (a.html, a.ad):
        if not os.path.isfile(p):
            print(f"scope.py: no such file: {p}", file=sys.stderr)
            return 2
    ad = open(a.ad, encoding="utf-8").read()
    if not ad.strip():
        print("scope.py: the ad is empty", file=sys.stderr)
        return 2
    try:
        enabled = a.force or C.page_settings(a.playbook)["mobile"]
    except C.LedgerError as e:
        print(f"scope.py: {e}", file=sys.stderr)
        return 2
    print(f"scope.py  {os.path.basename(a.html)}  vs  {os.path.basename(a.ad)}")
    if not enabled:
        print("  skip  not enabled: ledger §6 has no 'Suppress mobile evidence on non-mobile ads' "
              "line (opt-in)")
        return 0
    s = C.Source(a.html)
    ad_terms = terms(ad)
    if ad_terms:
        print(f"  skip  the ad names a mobile platform ({', '.join(ad_terms)}): mobile evidence may stay")
        return 0
    hits = [(where, terms(text)) for where, text in parts(s)]
    hits = [(w, t) for w, t in hits if t]
    if not hits:
        print("  ok    the ad names no mobile platform, and the headline, summary, current role and")
        print("        skills rows carry none (earlier roles not read)")
        return 0
    print("  FAIL  the ad names no mobile platform, but the page's current pitch does:")
    for where, t in hits:
        print(f"        {where}: {', '.join(t)}")
    print("        cut or rewrite each (a skills row 'Frontend & Mobile' becomes 'Frontend');")
    print("        earlier roles keep their lines")
    return 1


if __name__ == "__main__":
    sys.exit(main())
