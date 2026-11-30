"""Tests for scripts/ledgerfmt.py, the shared ledger checker (byte-identical in job-scan and
cv-tailor). Standard library unittest; pytest collects it too.

    python3 -m unittest tests/test_ledgerfmt.py        (from the skill folder)

The conformance tests at the end run against whichever skill this copy sits in: job-scan's own
parser (scripts/scoring.py) or cv-tailor's (scripts/cvlib.py). Every run is isolated from the
real home folder: HOME, XDG_* and (when unset) JOBSCAN_CONFIG_DIR/JOBSCAN_STATE_DIR point into a
temporary folder for the duration of this module.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
FIX = os.path.join(HERE, "fixtures", "ledger_format")
TOOL = os.path.join(SCRIPTS, "ledgerfmt.py")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import ledgerfmt as L  # noqa: E402

_SAVED_ENV: dict = {}
_TMP = {"root": ""}
_ISOLATE = ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
            "JOBSCAN_LEDGER", "JOBSCAN_CVS", "JOBSCAN_CONFIG_DIR", "JOBSCAN_STATE_DIR")


def setUpModule():
    root = tempfile.mkdtemp(prefix="ledgerfmt-test-")
    _TMP["root"] = root
    for k in _ISOLATE:
        _SAVED_ENV[k] = os.environ.get(k)
    home = os.path.join(root, "home")
    os.makedirs(home)
    os.environ["HOME"] = home
    for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        os.environ[k] = os.path.join(root, k.lower())
    for k in ("JOBSCAN_LEDGER", "JOBSCAN_CVS"):
        os.environ.pop(k, None)
    # job-scan's testenv already points these at a throwaway sample config; keep that one.
    os.environ.setdefault("JOBSCAN_CONFIG_DIR", os.path.join(root, "config"))
    os.environ.setdefault("JOBSCAN_STATE_DIR", os.path.join(root, "state"))


def tearDownModule():
    for k, v in _SAVED_ENV.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(_TMP["root"], ignore_errors=True)


def read(name: str) -> str:
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


def codes(items) -> list:
    return sorted(i["code"] for i in items)


LEDGER_OK = """## 2. Confirmed facts

### Acme Robotics — Backend Team Lead | 2021 – Present

- Leads a team of seven engineers.

## 3. Prohibitions — never claim these

| Never write | Why |
|---|---|
| **Elixir** | Never used. |

## 5. Open questions
"""


class FixtureTable(unittest.TestCase):
    def test_expected_codes(self):
        with open(os.path.join(FIX, "expected.json"), encoding="utf-8") as fh:
            table = json.load(fh)
        self.assertGreaterEqual(len(table), 10)
        for name, want in sorted(table.items()):
            with self.subTest(fixture=name):
                cv = read(want["cv_text"]) if want.get("cv_text") else None
                res = L.check(read(name), "both", cv)
                self.assertEqual(codes(res["errors"]), sorted(want["errors"]),
                                 json.dumps(res["errors"], ensure_ascii=False))
                if "roles" in want:
                    self.assertEqual(len(res["roles"]), want["roles"])
                if "warnings" in want:
                    self.assertEqual(codes(res["warnings"]), sorted(want["warnings"]),
                                     json.dumps(res["warnings"], ensure_ascii=False))

    def test_every_error_code_has_a_bad_fixture(self):
        names = os.listdir(FIX)
        for code in ("F03", "F04", "F05", "F06", "F07", "F08"):
            self.assertTrue(any(n.startswith("bad_%s" % code) for n in names), code)

    def test_valid_minimal_is_the_job_scan_sample(self):
        candidates = [os.path.join(SKILL, "config.example", "ledger.md"),
                      os.path.join(os.path.dirname(SKILL), "job-scan", "config.example", "ledger.md")]
        sample = next((p for p in candidates if os.path.exists(p)), None)
        if sample is None:
            self.skipTest("job-scan's config.example/ledger.md is not beside this skill")
        with open(sample, "rb") as a, open(os.path.join(FIX, "valid_minimal.md"), "rb") as b:
            self.assertEqual(a.read(), b.read(), "valid_minimal.md must be a byte copy of %s" % sample)

    def test_valid_full_has_every_section(self):
        text = read("valid_full.md")
        nums = re.findall(r"^## (\d+)\.", text, re.M)
        self.assertEqual(nums, [str(n) for n in range(11)])
        res = L.check(text, "cv-tailor")
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["warnings"], [])
        self.assertEqual([r["employer"] for r in res["roles"]], ["Acme Robotics", "Example Labs"])
        self.assertEqual(res["roles"][0]["dates"], "2021 – Present")


class Structure(unittest.TestCase):
    def test_starts_at_section_2(self):
        self.assertTrue(LEDGER_OK.startswith("## 2."))
        self.assertEqual(L.check(LEDGER_OK)["errors"], [])

    def test_empty_section_3_with_marker_is_valid(self):
        res = L.check(read("valid_starts_at_2.md"))
        self.assertEqual(res["errors"], [])
        self.assertIn(L.EMPTY_MARKER, read("valid_starts_at_2.md"))

    def test_empty_section_3_without_marker_fails(self):
        text = LEDGER_OK.replace("| Never write | Why |\n|---|---|\n| **Elixir** | Never used. |\n", "")
        self.assertEqual(codes(L.check(text)["errors"]), ["F06"])

    def test_dash_items_count_as_section_3_rows(self):
        text = LEDGER_OK.replace("| Never write | Why |\n|---|---|\n| **Elixir** | Never used. |\n",
                                 "- **Elixir**: never used.\n")
        self.assertEqual(L.check(text)["errors"], [])

    def test_fenced_headings_are_ignored(self):
        text = LEDGER_OK + "\n```\n## 2. Not a section\n## Notes\n```\n\n~~~md\n## 9.\n~~~\n"
        self.assertEqual(L.check(text)["errors"], [])

    def test_unclosed_fence_hides_the_rest(self):
        text = LEDGER_OK.replace("## 5. Open questions", "```\n## 5. Open questions")
        self.assertEqual(codes(L.check(text)["errors"]), ["F07"])

    def test_malformed_headings(self):
        for bad in ("##2. Confirmed facts", "## Two. Facts", "## 2 Facts", "## Experience", "##"):
            with self.subTest(heading=bad):
                text = LEDGER_OK + "\n" + bad + "\n"
                self.assertIn("F03", codes(L.check(text)["errors"]))

    def test_h3_and_h1_are_not_h2(self):
        text = "# Title\n\n" + LEDGER_OK + "\n### Extra\n#### Deeper\n"
        self.assertEqual(L.check(text)["errors"], [])

    def test_duplicate_section(self):
        res = L.check(LEDGER_OK + "\n## 2. Confirmed facts again\n\n- More.\n")
        self.assertEqual(codes(res["errors"]), ["F04"])

    def test_second_prohibitions_section(self):
        res = L.check(LEDGER_OK + "\n## 7. Prohibitions, scoped\n\n- **Go**\n")
        self.assertEqual(codes(res["errors"]), ["F04"])

    def test_missing_sections_report_line_zero(self):
        res = L.check("# Only a title\n")
        self.assertEqual(codes(res["errors"]), ["F05", "F06", "F07"])
        self.assertTrue(all(e["line"] == 0 for e in res["errors"]))

    def test_section_3_title_case_insensitive(self):
        text = LEDGER_OK.replace("## 3. Prohibitions", "## 3. PROHIBITIONS")
        self.assertEqual(L.check(text)["errors"], [])

    def test_empty_section_5_is_valid(self):
        self.assertTrue(LEDGER_OK.rstrip().endswith("## 5. Open questions"))
        self.assertEqual(L.check(LEDGER_OK)["errors"], [])

    def test_crlf_and_bom(self):
        text = "﻿" + LEDGER_OK.replace("\n", "\r\n")
        res = L.check(text)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["roles"][0]["line"], 3)

    def test_line_numbers_are_one_based(self):
        res = L.check(LEDGER_OK + "\n## Notes\n")
        f03 = [e for e in res["errors"] if e["code"] == "F03"][0]
        self.assertEqual(f03["line"], LEDGER_OK.count("\n") + 2)

    def test_role_heading_en_dash_and_em_dash(self):
        text = LEDGER_OK.replace("### Acme Robotics — Backend", "### Acme Robotics – Backend")
        res = L.check(text)
        self.assertEqual(res["roles"][0], {"employer": "Acme Robotics", "title": "Backend Team Lead",
                                           "dates": "2021 – Present", "line": 3})

    def test_project_heading_is_not_a_role(self):
        res = L.check(read("valid_full.md"))
        self.assertNotIn("Shelf Scout", [r["employer"] for r in res["roles"]])

    def test_bad_for_value(self):
        with self.assertRaises(ValueError):
            L.check(LEDGER_OK, "jobscan")


class Warnings(unittest.TestCase):
    def test_w02_unbolded_first_cell(self):
        text = LEDGER_OK.replace("| **Elixir** |", "| Elixir |")
        res = L.check(text)
        self.assertEqual(res["errors"], [])
        self.assertEqual(codes(res["warnings"]), ["W02"])

    def test_w03_no_role_heading(self):
        text = LEDGER_OK.replace("### Acme Robotics — Backend Team Lead | 2021 – Present\n", "")
        self.assertEqual(codes(L.check(text)["warnings"]), ["W03"])

    def scoped(self, scope: str) -> str:
        return LEDGER_OK.replace(
            "| Never write | Why |\n|---|---|\n| **Elixir** | Never used. |\n",
            "| Never write | Why | Scope |\n|---|---|---|\n| **Elixir** | Never used. | %s |\n" % scope)

    def test_w10_scope_tokens(self):
        for good in ("page", "project", "current", "acme", "Acme", "robotics", "except-entry:shelf-scout",
                     "`page`"):
            with self.subTest(scope=good):
                self.assertEqual(L.check(self.scoped(good), "cv-tailor")["warnings"], [])
        # cvlib drops the spaces of a Scope cell before matching, so a two-word employer name
        # never matches; the token is one word of the employer (the spec says so).
        for bad in ("globex", "except-entry:", "everywhere", "", "Acme Robotics"):
            with self.subTest(scope=bad):
                self.assertEqual(codes(L.check(self.scoped(bad), "cv-tailor")["warnings"]), ["W10"])
                self.assertEqual(codes(L.check(self.scoped(bad), "both")["warnings"]), ["W10"])
                self.assertEqual(L.check(self.scoped(bad), "job-scan")["warnings"], [])

    def test_w11_ai_first_both_or_neither(self):
        lead = "- **Every CV leads** `Backend Team Lead | <per ad>`\n"
        order = "- **Section order, AI-first:** Summary · Projects · Experience.\n"
        base = LEDGER_OK + "\n## 6. Layout\n\n"
        self.assertEqual(L.check(base + lead + order, "cv-tailor")["warnings"], [])
        self.assertEqual(L.check(base + "- Current-role bullets: 6-9\n", "cv-tailor")["warnings"], [])
        self.assertEqual(codes(L.check(base + lead, "cv-tailor")["warnings"]), ["W11"])
        self.assertEqual(codes(L.check(base + order, "both")["warnings"]), ["W11"])
        self.assertEqual(codes(L.check(base + lead + lead + order, "cv-tailor")["warnings"]), ["W11"])
        self.assertEqual(L.check(base + lead, "job-scan")["warnings"], [])


class PermittedNumbers(unittest.TestCase):
    """W12: cv-tailor's N1 reads every backticked value of '### Permitted numbers' and nothing
    outside the backticks; a comma list there once passed check with 0 warnings and permitted 3
    of 10 figures. W12 warns exactly about a figure N1 does not permit (CVT-6: it once said
    'permits nothing' about lines N1 reads in full)."""
    BASE = LEDGER_OK.replace("## 3.", "### Permitted numbers\n\n%s\n\n## 3.")

    def warns(self, body, for_="both"):
        return codes(L.check(self.BASE % body, for_)["warnings"])

    def test_one_backticked_value_per_line_is_clean(self):
        self.assertEqual(self.warns("- `seven` (*a team of seven engineers*)\n- `35%`\n"
                                    "- The dates above."), [])

    def test_comma_list_warns(self):
        self.assertEqual(self.warns("- 12 years, 7 engineers, 35%"), ["W12"])

    def test_two_figures_in_one_value_warns(self):
        self.assertEqual(self.warns("- `12 years, 7 engineers` (*two*)"), ["W12"])

    def test_bare_figure_and_figure_outside_backticks_warn(self):
        self.assertEqual(self.warns("- 7 engineers\n- `seven` and 12 more"), ["W12", "W12"])

    def test_figure_outside_backticks_is_named(self):
        res = L.check(self.BASE % "- `35%` (*cut spend by 35% in 3 months*)", "cv-tailor")["warnings"]
        self.assertEqual(codes(res), ["W12"])
        self.assertIn("3 on", res[0]["msg"])
        self.assertNotIn("permits nothing", res[0]["msg"])

    def test_lines_the_gate_reads_in_full_do_not_warn(self):
        # CVT-6: N1 permits 40 from the first line and 12 and 7 from the second; W12 once told the
        # user both 'permit nothing'.
        body = "- `40%` (cut build time by 40%)\n- `12+` and `7+` years\n- `seven` and more prose"
        self.assertEqual(self.warns(body), [])

    def test_word_value_repeated_as_digits_does_not_warn(self):
        # CVT-ADV-4: N1 reads `seven` as 7 and takes the unit from the example, so the 7 in
        # '(*a team of 7 engineers*)' repeats the span; W12 once called it outside the backticks.
        self.assertEqual(self.warns("- `seven` (*a team of 7 engineers*)"), [])
        self.assertEqual(self.warns("- `seven` (*a team of 9 engineers*)"), ["W12"])

    def test_range_names_why(self):
        res = L.check(self.BASE % "- `10-15%` (*grew 10-15%*)", "cv-tailor")["warnings"]
        self.assertEqual(codes(res), ["W12"])
        self.assertIn("only 10", res[0]["msg"])

    def test_no_backticks_message_says_permits_nothing(self):
        res = L.check(self.BASE % "- 12 years, 7 engineers", "cv-tailor")["warnings"]
        self.assertIn("permits nothing", res[0]["msg"])

    def test_job_scan_check_does_not_warn(self):
        self.assertEqual(self.warns("- 12 years, 7 engineers", "job-scan"), [])

    def test_lines_after_the_subsection_are_not_read(self):
        text = LEDGER_OK.replace("## 3.", "### Permitted numbers\n\n- `seven`\n\n"
                                 "### Example Labs — Engineer | 2017 – 2021\n\n- 12 years, 3 teams\n\n## 3.")
        self.assertEqual(codes(L.check(text)["warnings"]), [])

    def test_the_gate_reads_every_figure_check_accepts(self):
        import importlib
        try:
            C = importlib.import_module("cvlib")
        except ImportError:
            self.skipTest("cv-tailor's cvlib is not beside this copy")
        body = "- `seven` (*a team of seven engineers*)\n- `35%` (*cut spend by 35%*)"
        path = os.path.join(_TMP["root"], "pn.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.BASE % body)
        self.assertEqual(self.warns(body), [])
        permitted = C.ledger_numbers(path)["permitted"]
        self.assertIn("35", permitted)
        self.assertGreaterEqual(len(permitted), 3, permitted)   # seven, 35 and the role years
        # ... and every line W12 lets through is one N1 reads: the figures are permitted.
        body = "- `40%` (cut build time by 40%)\n- `12+` and `7+` years"
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.BASE % body)
        self.assertEqual(self.warns(body), [])
        self.assertTrue({"40", "12", "7"} <= C.ledger_numbers(path)["permitted"])
        # ... and a figure W12 names is one N1 does not permit.
        body = "- `35%` (*cut spend by 35% in 3 months*)"
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.BASE % body)
        self.assertEqual(self.warns(body), ["W12"])
        self.assertNotIn("3", C.ledger_numbers(path)["permitted"])
        # ... and a word value with its digit in the example: N1 permits 7 engineers, W12 is quiet.
        body = "- `seven` (*a team of 7 engineers*)"
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.BASE % body)
        self.assertEqual(self.warns(body), [])
        self.assertEqual(C.ledger_numbers(path)["permitted_units"].get("7"), {"engineer"})


class DigitCheck(unittest.TestCase):
    CV = "Dana Example\nAcme Robotics, Backend Team Lead, 2021 - Present\nLeads a team of seven.\n"

    def ledger(self, line: str) -> str:
        return LEDGER_OK.replace("- Leads a team of seven engineers.\n",
                                 "- Leads a team of seven engineers.\n%s\n" % line)

    def test_invented_percentage_fails(self):
        res = L.check(self.ledger("- Cut latency by 40%"), "both", self.CV)
        self.assertEqual(codes(res["errors"]), ["F08"])
        self.assertIn("'40'", res["errors"][0]["msg"])

    def test_printed_number_passes(self):
        res = L.check(self.ledger("- Cut latency by 40%"), "both", self.CV + "Cut latency by 40%.\n")
        self.assertEqual(res["errors"], [])

    def test_user_confirmed_line_passes(self):
        res = L.check(self.ledger("- Cut latency by 40% (user-confirmed 2026-01-15)"), "both", self.CV)
        self.assertEqual(res["errors"], [])

    def test_no_cv_text_means_no_digit_check(self):
        self.assertEqual(L.check(self.ledger("- Cut latency by 40%"))["errors"], [])

    def test_role_heading_dates_are_checked(self):
        text = LEDGER_OK.replace("2021 – Present", "2019 – Present")
        self.assertEqual(codes(L.check(text, "both", self.CV)["errors"]), ["F08"])

    def test_identity_lines_are_checked(self):
        res = L.check(self.ledger("Phone: +1 512 555 0100"), "both", self.CV)
        self.assertEqual(codes(res["errors"]), ["F08"])

    def test_digits_inside_product_names_are_not_numbers(self):
        res = L.check(self.ledger("- Built B2B features on S3 and EC2 with OAuth2."), "both", self.CV)
        self.assertEqual(res["errors"], [])

    def test_multiplier_is_a_number(self):
        res = L.check(self.ledger("- Made builds 10x faster."), "both", self.CV)
        self.assertEqual(codes(res["errors"]), ["F08"])

    def test_thousands_separator_matches_either_way(self):
        res = L.check(self.ledger("- Served 1,200 customers."), "both", self.CV + "1200 customers\n")
        self.assertEqual(res["errors"], [])

    def test_digits_outside_section_2_are_not_checked(self):
        text = LEDGER_OK + "- [ ] Team of 12 at the largest point?\n"
        self.assertEqual(L.check(text, "both", self.CV)["errors"], [])

    def test_one_error_per_line(self):
        res = L.check(self.ledger("- Cut latency by 40% and cost by 30%"), "both", self.CV)
        self.assertEqual(len(res["errors"]), 1)


def sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class StageSave(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledgerfmt-save-", dir=_TMP["root"] or None)
        self.draft = os.path.join(self.tmp, "draft.md")
        with open(self.draft, "w", encoding="utf-8") as fh:
            fh.write(LEDGER_OK)
        self.stage_dir = os.path.join(self.tmp, "setup")
        self.target = os.path.join(self.tmp, "config", "ledger.md")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stage_modes_and_hash(self):
        out = L.stage(self.draft, self.stage_dir)
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["sha12"], hashlib.sha256(LEDGER_OK.encode()).hexdigest()[:12])
        self.assertEqual(out["path"], os.path.join(os.path.abspath(self.stage_dir), L.DRAFT_NAME))
        self.assertEqual(stat.S_IMODE(os.stat(self.stage_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(out["path"]).st_mode), 0o600)
        with open(os.path.join(self.stage_dir, ".gitignore"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "*\n")

    def test_stage_reports_errors_but_still_stages(self):
        with open(self.draft, "w", encoding="utf-8") as fh:
            fh.write("# empty\n")
        out = L.stage(self.draft, self.stage_dir)
        self.assertEqual(codes(out["errors"]), ["F05", "F06", "F07"])
        self.assertTrue(os.path.exists(out["path"]))

    def test_save_roundtrip(self):
        out = L.stage(self.draft, self.stage_dir)
        res = L.save(self.stage_dir, out["sha12"], self.target)
        self.assertEqual(res, {"saved": os.path.realpath(self.target), "backup": None,
                               "sha12": out["sha12"]})
        self.assertEqual(stat.S_IMODE(os.stat(self.target).st_mode), 0o600)
        with open(self.target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), LEDGER_OK)
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.target))
                          if n.startswith(".ledgerfmt-")], [])

    def test_save_accepts_uppercase_hash(self):
        out = L.stage(self.draft, self.stage_dir)
        L.save(self.stage_dir, out["sha12"].upper(), self.target)
        self.assertTrue(os.path.exists(self.target))

    def test_wrong_hash_refuses(self):
        L.stage(self.draft, self.stage_dir)
        with self.assertRaises(L.SaveError) as cm:
            L.save(self.stage_dir, "000000000000", self.target)
        self.assertEqual(cm.exception.code, "S02")
        self.assertFalse(os.path.exists(self.target))

    def test_draft_edited_after_staging_refuses(self):
        out = L.stage(self.draft, self.stage_dir)
        with open(out["path"], "a", encoding="utf-8") as fh:
            fh.write("- [ ] sneaked in\n")
        with self.assertRaises(L.SaveError) as cm:
            L.save(self.stage_dir, out["sha12"], self.target)
        self.assertEqual(cm.exception.code, "S02")

    def test_no_draft_refuses(self):
        with self.assertRaises(L.SaveError) as cm:
            L.save(self.stage_dir, "000000000000", self.target)
        self.assertEqual(cm.exception.code, "S01")

    def test_existing_target_without_replace_refuses_unchanged(self):
        os.makedirs(os.path.dirname(self.target))
        with open(self.target, "w", encoding="utf-8") as fh:
            fh.write("old ledger\n")
        before = sha256(self.target)
        out = L.stage(self.draft, self.stage_dir)
        with self.assertRaises(L.SaveError) as cm:
            L.save(self.stage_dir, out["sha12"], self.target)
        self.assertEqual(cm.exception.code, "S03")
        self.assertIn("--replace", cm.exception.msg)
        self.assertEqual(sha256(self.target), before)

    def test_replace_keeps_a_backup(self):
        os.makedirs(os.path.dirname(self.target))
        with open(self.target, "w", encoding="utf-8") as fh:
            fh.write("old ledger\n")
        out = L.stage(self.draft, self.stage_dir)
        res = L.save(self.stage_dir, out["sha12"], self.target, replace=True)
        self.assertTrue(re.search(r"\.bak-\d{14}(-\d+)?$", res["backup"]))
        with open(res["backup"], encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "old ledger\n")
        self.assertEqual(stat.S_IMODE(os.stat(res["backup"]).st_mode), 0o600)
        with open(self.target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), LEDGER_OK)
        res2 = L.save(self.stage_dir, out["sha12"], self.target, replace=True)
        self.assertNotEqual(res2["backup"], res["backup"])

    def test_draft_with_errors_refuses(self):
        with open(self.draft, "w", encoding="utf-8") as fh:
            fh.write("# empty\n")
        out = L.stage(self.draft, self.stage_dir)
        with self.assertRaises(L.SaveError) as cm:
            L.save(self.stage_dir, out["sha12"], self.target)
        self.assertEqual(cm.exception.code, "S04")
        self.assertFalse(os.path.exists(self.target))

    def test_digit_check_at_save(self):
        text = LEDGER_OK.replace("- Leads a team of seven engineers.\n",
                                 "- Leads a team of seven engineers.\n- Cut latency by 40%\n")
        with open(self.draft, "w", encoding="utf-8") as fh:
            fh.write(text)
        out = L.stage(self.draft, self.stage_dir, cv_text="Acme 2021")
        self.assertEqual(codes(out["errors"]), ["F08"])
        with self.assertRaises(L.SaveError) as cm:
            L.save(self.stage_dir, out["sha12"], self.target, cv_text="Acme 2021")
        self.assertEqual(cm.exception.code, "S04")

    def test_symlinked_target_keeps_the_link(self):
        real_dir = os.path.join(self.tmp, "synced")
        os.makedirs(real_dir)
        real = os.path.join(real_dir, "ledger.md")
        with open(real, "w", encoding="utf-8") as fh:
            fh.write("old\n")
        os.makedirs(os.path.dirname(self.target))
        os.symlink(real, self.target)
        out = L.stage(self.draft, self.stage_dir)
        L.save(self.stage_dir, out["sha12"], self.target, replace=True)
        self.assertTrue(os.path.islink(self.target))
        with open(real, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), LEDGER_OK)

    def test_stage_the_staged_file_itself(self):
        out = L.stage(self.draft, self.stage_dir)
        again = L.stage(out["path"], self.stage_dir)
        self.assertEqual(again["sha12"], out["sha12"])


class Cli(unittest.TestCase):
    def run_tool(self, *args):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.run([sys.executable, TOOL] + list(args), capture_output=True, text=True,
                           env=env, cwd=_TMP["root"] or None)
        return p.returncode, p.stdout, p.stderr

    def test_check_exit_codes(self):
        self.assertEqual(self.run_tool("check", os.path.join(FIX, "valid_full.md"))[0], 0)
        self.assertEqual(self.run_tool("check", os.path.join(FIX, "bad_F07.md"))[0], 1)
        self.assertEqual(self.run_tool("check", os.path.join(FIX, "missing.md"))[0], 2)
        self.assertEqual(self.run_tool("check")[0], 2)
        self.assertEqual(self.run_tool()[0], 2)
        self.assertEqual(self.run_tool("check", os.path.join(FIX, "valid_full.md"), "--for", "x")[0], 2)

    def test_check_json(self):
        rc, out, _ = self.run_tool("check", os.path.join(FIX, "bad_F08.md"), "--json", "--for", "job-scan",
                                   "--cv-text", os.path.join(FIX, "bad_F08.cv.txt"))
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertEqual(codes(data["errors"]), ["F08"])
        self.assertEqual(data["for"], "job-scan")
        self.assertFalse(data["ok"])

    def test_stage_and_save_cli(self):
        d = tempfile.mkdtemp(prefix="cli-", dir=_TMP["root"] or None)
        rc, out, _ = self.run_tool("stage", os.path.join(FIX, "valid_minimal.md"), "--dir",
                                   os.path.join(d, "setup"))
        self.assertEqual(rc, 0)
        staged = json.loads(out)
        target = os.path.join(d, "ledger.md")
        rc, out, _ = self.run_tool("save", "--dir", os.path.join(d, "setup"), "--approve", "abc",
                                   "--target", target)
        self.assertEqual((rc, json.loads(out)["code"]), (1, "S02"))
        rc, out, _ = self.run_tool("save", "--dir", os.path.join(d, "setup"), "--approve",
                                   staged["sha12"], "--target", target)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["saved"], os.path.realpath(target))
        rc, out, _ = self.run_tool("save", "--dir", os.path.join(d, "setup"), "--approve",
                                   staged["sha12"], "--target", target)
        self.assertEqual((rc, json.loads(out)["code"]), (1, "S03"))
        rc, out, _ = self.run_tool("save", "--dir", os.path.join(d, "setup"), "--approve",
                                   staged["sha12"], "--target", target, "--replace")
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["backup"])

    def test_stdlib_only(self):
        with open(TOOL, encoding="utf-8") as fh:
            src = fh.read()
        mods = set(re.findall(r"^(?:import|from)\s+([A-Za-z_][\w.]*)", src, re.M))
        self.assertLessEqual(mods, {"__future__", "argparse", "hashlib", "json", "os", "re", "sys",
                                    "tempfile", "time"})


# ---------------------------------------------------------------------------------------------
# Conformance: this skill's own parser reads every valid fixture the way the checker does
# ---------------------------------------------------------------------------------------------

VALID = ("valid_minimal.md", "valid_full.md", "valid_starts_at_2.md")


def bold_terms(text: str) -> list:
    """The bold first-cell terms of section 3's tables, comma-split (what both readers ban)."""
    m = re.search(r"^## 3\..*?(?=^## \d+\.|\Z)", text, re.M | re.S)
    out = []
    for line in (m.group(0) if m else "").splitlines():
        if line.startswith("|") and "---" not in line:
            for span in re.findall(r"\*\*(.+?)\*\*", line.strip("|").split("|")[0]):
                out.extend(t.strip() for t in span.split(","))
    return out


@unittest.skipUnless(os.path.exists(os.path.join(SCRIPTS, "scoring.py")), "not the job-scan tree")
class JobScanConformance(unittest.TestCase):
    def test_scoring_reads_every_valid_fixture(self):
        import scoring
        for name in VALID:
            with self.subTest(fixture=name):
                path = os.path.join(FIX, name)
                secs = scoring.ledger_sections(path)
                for n in ("2", "3", "5"):
                    self.assertIn(n, secs)
                self.assertTrue(scoring.section2_norm(path).strip())
                got = {b["term"] for b in scoring.load_bans(path)}
                self.assertEqual(got, set(bold_terms(read(name))))
                self.assertEqual(L.check(read(name), "job-scan")["errors"], [])


@unittest.skipUnless(os.path.exists(os.path.join(SCRIPTS, "cvlib.py")), "not the cv-tailor tree")
class CvTailorConformance(unittest.TestCase):
    def test_cvlib_reads_every_valid_fixture(self):
        import cvlib
        for name in VALID:
            with self.subTest(fixture=name):
                path = os.path.join(FIX, name)
                self.assertTrue(cvlib.ledger_facts(path).strip())
                bans = cvlib.playbook_bans(path)
                literal = {str(b.get("term", "")).strip().lower() for b in bans}
                for term in bold_terms(read(name)):
                    self.assertIn(term.lower(), literal)
                res = L.check(read(name), "cv-tailor")
                self.assertEqual(res["errors"], [])
                employers = cvlib.ledger_employers(read(name))
                for role in res["roles"]:
                    self.assertIn(role["employer"].lower(), employers)

    def test_empty_marker_gives_no_bans(self):
        import cvlib
        self.assertEqual(cvlib.playbook_bans(os.path.join(FIX, "valid_starts_at_2.md")), [])


if __name__ == "__main__":
    unittest.main()
