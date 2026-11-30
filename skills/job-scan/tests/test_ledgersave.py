import testenv  # noqa: F401  (throwaway config and state before any script module loads)
"""CV import and the approval-gated ledger: cv-import, ledger-stage, ledger-lint, ledger-save.

The CV fixture (tests/fixtures/setup_cv.txt) and the ledger drafted from it
(tests/fixtures/setup_ledger.md) are a fictional candidate. Every test has its own config dir.

    python3 tests/run_tests.py ledgersave
"""

import glob
import hashlib
import json
import os
import shutil
import sys
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
FIX = os.path.join(HERE, "fixtures")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jobscan as J  # noqa: E402
import ledgerfmt as L  # noqa: E402
import scoring as S  # noqa: E402
from test_setup import RECIPIENT, SetupEnv  # noqa: E402

CV = os.path.join(FIX, "setup_cv.txt")
LEDGER = os.path.join(FIX, "setup_ledger.md")


def read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def sha256(path):
    return hashlib.sha256(read_bytes(path)).hexdigest()


def docx(path, paragraphs):
    body = "".join('<w:p><w:r><w:t xml:space="preserve">%s</w:t></w:r></w:p>' % p for p in paragraphs)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/'
                                          'package/2006/content-types"/>')
        z.writestr("word/document.xml", '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://'
                                        'schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>%s'
                                        '</w:body></w:document>' % body)


class LedgerEnv(SetupEnv):
    def setUp(self):
        super().setUp()
        self.cli("setup-init")
        self.target = os.path.join(self.cfg, "ledger.md")

    def stage_text(self, text):
        return self.cli("ledger-stage", "--stdin", stdin=text)

    def fixture_text(self):
        with open(LEDGER, encoding="utf-8") as fh:
            return fh.read()

    def save(self, sha, *extra):
        return self.cli("ledger-save", "--approve", sha, *extra)

    def refused(self, argv, code):
        with self.assertRaises(J.CliError) as cm:
            self.cli(*argv)
        self.assertTrue(str(cm.exception).startswith(code), str(cm.exception))
        return str(cm.exception)


class TestCvImport(LedgerEnv):
    def test_text_cv_is_copied_private_and_numbered(self):
        r = self.cli("cv-import", "--path", CV)
        d = os.path.join(self.cfg, "cv-source")
        self.assertEqual(self.mode(d), 0o700)
        with open(os.path.join(d, ".gitignore")) as fh:
            self.assertEqual(fh.read(), "*\n")
        for f in ("source.txt", "cv.txt", "import.json"):
            self.assertEqual(self.mode(os.path.join(d, f)), 0o600, f)
        self.assertEqual(read_bytes(os.path.join(d, "source.txt")), read_bytes(CV))
        self.assertEqual(r["lines"][0], [1, "Dana Example"])
        self.assertEqual((r["kind"], r["file_name"], r["needs_read"]), ("txt", "setup_cv.txt", False))
        self.assertEqual(r["sources_line"], "CV source: setup_cv.txt (imported %s)" % r["imported"])
        again = self.cli("cv-import", "--path", CV)
        self.assertEqual((again["sha256"], again["lines"]), (r["sha256"], r["lines"]))
        self.assertEqual(self.cli("setup-show")["cv_source"]["file_name"], "setup_cv.txt")

    def test_docx_text_is_extracted(self):
        p = os.path.join(self.tmp, "Dana Example CV.docx")
        docx(p, ["Dana Example", "Acme Robotics — Backend Team Lead"])
        r = self.cli("cv-import", "--path", p)
        self.assertEqual(r["kind"], "docx")
        self.assertIn([2, "Acme Robotics — Backend Team Lead"], r["lines"])
        self.assertTrue(os.path.isfile(os.path.join(self.cfg, "cv-source", "source.docx")))

    def test_pdf_needs_read_then_takes_the_transcription(self):
        p = os.path.join(self.tmp, "cv.pdf")
        with open(p, "wb") as fh:
            fh.write(b"%PDF-1.4\n% fictional\n")
        r = self.cli("cv-import", "--path", p)
        self.assertEqual((r["kind"], r["needs_read"], r["text_path"]), ("pdf", True, None))
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "cv-source", "cv.txt")))
        t = self.cli("cv-import", "--stdin", stdin="Dana Example\nAustin, TX\n")
        self.assertEqual((t["kind"], t["file_name"]), ("pdf", "cv.pdf"))
        self.assertTrue(os.path.isfile(os.path.join(self.cfg, "cv-source", "source.pdf")))
        self.assertEqual(t["lines"], [[1, "Dana Example"], [2, "Austin, TX"]])

    def test_pasted_cv_and_refusals(self):
        r = self.cli("cv-import", "--stdin", stdin=json.dumps({"text": "Dana Example\n", "from": "paste"}))
        self.assertEqual((r["kind"], r["file_name"]), ("paste", "pasted text"))
        old = os.path.join(self.tmp, "cv.doc")
        with open(old, "wb") as fh:
            fh.write(b"\xd0\xcf\x11\xe0")
        with self.assertRaises(J.CliError) as cm:
            self.cli("cv-import", "--path", old)
        self.assertIn("export it as PDF, DOCX or plain text", str(cm.exception))
        for argv in (("cv-import",), ("cv-import", "--path", CV, "--stdin")):
            with self.assertRaises(J.CliError):
                self.cli(*argv, stdin="x")
        with self.assertRaises(J.CliError):
            self.cli("cv-import", "--path", os.path.join(self.tmp, "missing.txt"))


class TestStageAndLint(LedgerEnv):
    def test_the_fixture_stages_clean_against_its_cv(self):
        self.cli("cv-import", "--path", CV)
        r = self.stage_text(self.fixture_text())
        self.assertEqual((r["errors"], r["warnings"], r["cv_checked"]), ([], [], True))
        staged = os.path.join(self.cfg, "setup", "ledger.draft.md")
        self.assertEqual(r["path"], staged)
        self.assertEqual(r["sha12"], L.sha12(read_bytes(staged)))
        self.assertEqual(self.mode(staged), 0o600)
        with open(os.path.join(self.cfg, "setup", ".gitignore")) as fh:
            self.assertEqual(fh.read(), "*\n")
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "setup", "ledger.input.md")))
        nums = {n for row in r["numbers"] for n in row["numbers"]}
        self.assertEqual(nums, {"10", "2017", "2021", "2015", "2023"})
        self.assertTrue(all(row["on_cv"] for row in r["numbers"]))
        self.assertFalse(os.path.exists(self.target), "staging never writes the ledger")

    def test_an_invented_number_is_an_error_and_cannot_be_saved(self):
        self.cli("cv-import", "--path", CV)
        text = self.fixture_text().replace("- Built Vue.js and Rails features",
                                           "- Cut latency by 40%.\n- Built Vue.js and Rails features")
        r = self.stage_text(text)
        self.assertEqual([e["code"] for e in r["errors"]], ["F08"])
        self.assertIn({"line": r["errors"][0]["line"], "text": "- Cut latency by 40%.", "numbers": ["40"],
                       "on_cv": False, "user_confirmed": False}, r["numbers"])
        self.refused(("ledger-save", "--approve", r["sha12"]), "S04")
        self.assertFalse(os.path.exists(self.target))

    def test_a_user_confirmed_total_passes(self):
        self.cli("cv-import", "--path", CV)
        text = self.fixture_text().replace(
            "- First team-lead title in 2017.",
            "- First team-lead title in 2017.\n- Teams of up to 12 engineers (user-confirmed 2026-01-15)")
        r = self.stage_text(text)
        self.assertEqual(r["errors"], [])
        row = next(x for x in r["numbers"] if "12" in x["numbers"])
        self.assertTrue(row["user_confirmed"])

    def test_stage_and_save_need_the_imported_cv_text(self):
        # Without the CV text F08 cannot run, so an invented number would stage clean: refused.
        text = self.fixture_text().replace("- Built Vue.js and Rails features",
                                           "- Cut latency by 40%.\n- Built Vue.js and Rails features")
        with self.assertRaises(J.CliError) as cm:
            self.stage_text(text)
        self.assertIn("cv-import", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "setup", "ledger.draft.md")))
        self.cli("cv-import", "--path", CV)
        sha = self.stage_text(self.fixture_text())["sha12"]
        os.remove(os.path.join(self.cfg, "cv-source", "cv.txt"))
        self.refused(("ledger-save", "--approve", sha), "no imported CV text")
        self.assertFalse(os.path.exists(self.target))

    def test_structure_errors(self):
        self.cli("cv-import", "--path", CV)
        no3 = self.fixture_text().replace("*(No prohibitions recorded yet.)*\n", "")
        self.assertEqual([e["code"] for e in self.stage_text(no3)["errors"]], ["F06"])
        bad = self.fixture_text().replace("## 5. Open questions", "## Open questions")
        self.assertIn("F03", [e["code"] for e in self.stage_text(bad)["errors"]])
        with self.assertRaises(J.CliError):
            self.stage_text("   \n")

    def test_lint_the_sample_and_the_configured_ledger(self):
        sample = self.cli("ledger-lint", "--file", os.path.join(SKILL, "config.example", "ledger.md"))
        self.assertEqual((sample["ok"], sample["errors"]), (True, []))
        self.assertGreater(sample["bans"], 0)
        missing = self.cli("ledger-lint")
        self.assertEqual((missing["exists"], missing["ok"], missing["errors"][0]["code"]), (False, False, "F00"))
        with self.assertRaises(J.CliError):
            self.cli("ledger-lint", "--cv")          # no CV imported yet
        self.cli("cv-import", "--path", CV)
        self.stage_text(self.fixture_text())
        self.assertTrue(self.cli("ledger-lint", "--draft")["ok"])


    def test_lint_rechecks_section2_numbers_against_the_imported_cv(self):
        # JS-D5: once setup imported a CV, a plain ledger-lint (SETUP S3 step 1) re-checks every §2
        # number against cv-source/cv.txt; before, cv_checked stayed false unless --cv was given.
        self.cli("cv-import", "--path", CV)
        sha = self.stage_text(self.fixture_text())["sha12"]
        self.save(sha)
        clean = self.cli("ledger-lint")
        self.assertEqual((clean["ok"], clean["cv_checked"]), (True, True), clean)
        self.assertTrue(clean["numbers"] and all(n["on_cv"] or n["user_confirmed"] for n in clean["numbers"]))
        text = self.fixture_text()
        lines = text.split("\n")
        start = next(k for k, ln in enumerate(lines) if ln.startswith("## 2."))
        i = next(k for k in range(start, len(lines)) if lines[k].startswith("- ")
                 and "user-confirmed" not in lines[k])
        lines[i] = lines[i] + " Cut costs by 987654 dollars."
        with open(self.target, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        bad = self.cli("ledger-lint")
        self.assertTrue(bad["cv_checked"], bad)
        self.assertFalse(bad["ok"], bad)
        self.assertIn("F08", [e["code"] for e in bad["errors"]])
        self.assertIn(False, [n["on_cv"] for n in bad["numbers"]])
        off = self.cli("ledger-lint", "--no-cv")
        self.assertEqual((off["cv_checked"], off["ok"]), (False, True), off)
        with self.assertRaises(J.CliError):
            self.cli("ledger-lint", "--cv", "--no-cv")


class TestSave(LedgerEnv):
    def staged(self, text=None):
        self.cli("cv-import", "--path", CV)
        return self.stage_text(text or self.fixture_text())["sha12"]

    def test_no_staged_draft(self):
        self.refused(("ledger-save", "--approve", "0123456789ab"), "S01")

    def test_wrong_or_malformed_sha_writes_nothing(self):
        sha = self.staged()
        self.refused(("ledger-save", "--approve", "0123456789ab"), "S02")
        with self.assertRaises(J.CliError):
            self.save("yes")
        self.assertFalse(os.path.exists(self.target))
        self.assertNotEqual(sha, "0123456789ab")

    def test_right_sha_saves_private_and_readable(self):
        sha = self.staged()
        r = self.save(sha)
        self.assertEqual((r["saved"], r["backup"], r["sha12"]), (os.path.realpath(self.target), None, sha))
        self.assertEqual(read_bytes(self.target), read_bytes(LEDGER))
        self.assertEqual(self.mode(self.target), 0o600)
        self.assertEqual(r["sections"], ["1", "2", "3", "5"])
        out = self.cli("ledger", "--sections", "2,3,5")
        self.assertIn("Leads a team of seven engineers", out["text"])
        self.assertEqual(S.load_bans(self.target), [])
        self.assertNotIn("ledger", self.cli("setup-show")["missing"])

    def test_an_existing_ledger_needs_replace_and_keeps_a_backup(self):
        shutil.copy(os.path.join(SKILL, "config.example", "ledger.md"), self.target)
        old_sha, old_bytes = sha256(self.target), read_bytes(self.target)
        sha = self.staged()
        msg = self.refused(("ledger-save", "--approve", sha), "S03")
        self.assertIn("--replace only after the user says", msg)
        self.assertEqual(sha256(self.target), old_sha)
        r = self.save(sha, "--replace")
        self.assertTrue(r["backup"])
        self.assertEqual(read_bytes(r["backup"]), old_bytes)
        self.assertEqual([os.path.realpath(p) for p in glob.glob(self.target + ".bak-*")], [r["backup"]])
        self.assertEqual(read_bytes(self.target), read_bytes(LEDGER))

    def test_a_changed_draft_needs_a_new_approval(self):
        sha = self.staged()
        self.stage_text(self.fixture_text().replace("Kafka", "Kafka or RabbitMQ"))
        self.refused(("ledger-save", "--approve", sha), "S02")

    def test_the_target_follows_the_ledger_resolution_order(self):
        sha = self.staged()
        elsewhere = os.path.join(self.tmp, "elsewhere", "facts.md")
        os.environ["JOBSCAN_LEDGER"] = elsewhere
        self.assertEqual(self.save(sha)["saved"], os.path.realpath(elsewhere))
        os.environ.pop("JOBSCAN_LEDGER")
        self.apply({"recipient": RECIPIENT})
        prof = self.read("profile.json")
        prof["ledger_path"] = "facts/ledger.md"
        with open(os.path.join(self.cfg, "profile.json"), "w", encoding="utf-8") as fh:
            json.dump(prof, fh)
        self.assertEqual(self.save(sha)["saved"], os.path.realpath(os.path.join(self.cfg, "facts", "ledger.md")))

    def test_bans_the_user_confirmed_are_read_by_scoring(self):
        text = self.fixture_text().replace(
            "*(No prohibitions recorded yet.)*",
            "| Never write | Why |\n|---|---|\n| **Elixir, Erlang** | Never used professionally. |")
        r = self.save(self.staged(text))
        self.assertEqual(r["bans"], 2)
        self.assertEqual([b["term"] for b in S.load_bans(self.target)], ["Elixir", "Erlang"])


if __name__ == "__main__":
    unittest.main()
