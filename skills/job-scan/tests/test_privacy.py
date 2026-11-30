"""Guards for the public tree: no LinkedIn job link is hidden from a release grep by splitting the
string literal, and the US sample carries no Israel-specific company lists (they live in
config.example/presets/israel/additions.json)."""
from __future__ import annotations

import json
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SPLIT_LI = re.compile(r"""linkedin\.com/(?:comm/)?jobs/["']\s*(?:\+\s*)?["']view""")
HEBREW = re.compile(r"[֐-׿]")


def _text_files():
    for dp, dn, fn in os.walk(SKILL):
        dn[:] = [d for d in dn if d not in (".git", "__pycache__")]
        for f in fn:
            if f.endswith((".py", ".md", ".json", ".sh", ".html", ".txt")):
                yield os.path.join(dp, f)


class TestPublicTree(unittest.TestCase):
    def test_no_split_linkedin_job_links(self):
        hits = []
        for p in _text_files():
            with open(p, encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f, 1):
                    if SPLIT_LI.search(line):
                        hits.append("%s:%d" % (os.path.relpath(p, SKILL), i))
        self.assertEqual(hits, [])

    def test_us_sample_company_lists_are_not_israeli(self):
        with open(os.path.join(SKILL, "config.example", "titles.json"), encoding="utf-8") as f:
            company = json.load(f)["company"]
        for key in ("hidden", "hidden_contains", "agencies", "agency_contains"):
            self.assertEqual([x for x in company[key] if HEBREW.search(x)], [], key)
        with open(os.path.join(SKILL, "config.example", "presets", "israel", "additions.json"), encoding="utf-8") as f:
            add = json.load(f)
        self.assertTrue(any(HEBREW.search(x) for x in add["titles_company_append"]["agencies"]))

    def test_us_sample_names_no_place_of_the_israel_preset(self):
        # Israeli cities live only in presets/israel; the US sample may name the country, no town.
        with open(os.path.join(SKILL, "config.example", "presets", "israel", "locations.json"), encoding="utf-8") as f:
            il = json.load(f)
        towns = {a.lower() for tier in ("core", "edge", "out") for e in il[tier] for a in [e["city"]] + e["aliases"]}
        with open(os.path.join(SKILL, "config.example", "locations.json"), encoding="utf-8") as f:
            us = json.dumps(json.load(f), ensure_ascii=False).lower()
        self.assertEqual(sorted(t for t in towns if re.search(r"(?<![\w])%s(?![\w])" % re.escape(t), us)), [])

    def test_samples_describe_no_real_person(self):
        pat = re.compile(r"author['’]s own|own setup|the author\b", re.I)
        hits = []
        for p in _text_files():
            if os.path.abspath(p) == os.path.abspath(__file__):
                continue
            rel = os.path.relpath(p, SKILL)
            if rel.split(os.sep)[0] not in ("config.example", "scripts", "references", "page", "tests") \
                    and rel not in ("SKILL.md", "CONTRACT.md"):
                continue
            with open(p, encoding="utf-8", errors="replace") as f:
                hits += ["%s:%d" % (rel, i) for i, line in enumerate(f, 1) if pat.search(line)]
        self.assertEqual(hits, [])

    def test_sample_capability_bans_come_from_the_sample_ledger(self):
        with open(os.path.join(SKILL, "config.example", "profile.json"), encoding="utf-8") as f:
            bans = {t.lower() for t in json.load(f)["capability_bans"]}
        with open(os.path.join(SKILL, "config.example", "ledger.md"), encoding="utf-8") as f:
            sec3 = f.read().split("## 3.", 1)[1].split("\n## ", 1)[0]
        bold = {x.strip().lower() for span in re.findall(r"\*\*(.+?)\*\*", sec3) for x in span.split(",")}
        self.assertTrue(bans)
        self.assertEqual(sorted(bans - bold), [])


if __name__ == "__main__":
    unittest.main()
