import testenv  # noqa: F401  (throwaway config and state before any script module loads)
"""tailor-prep: what job-scan hands cv-tailor for one job, and the link back after `Shipped:`.

Route order: a Greenhouse URL, else ad=<file> holding the stored (or pasted) ad, else another
job URL that is not LinkedIn, else kind "paste". A LinkedIn URL is never returned.

    python3 tests/run_tests.py tailorprep
"""

import json
import os
import shlex
import shutil
import subprocess
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
FIX = os.path.join(HERE, "fixtures")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jobscan as J  # noqa: E402
import jsetup as JSET  # noqa: E402
import textnorm as T  # noqa: E402

AD = ("About the role\nLead a team of backend engineers on our scheduling platform.\n\nRequirements:\n"
      "- Experience leading engineers\n- Ruby on Rails or Spring Boot services\n")


def posting(source, key, company, title, url, desc="", li_job_id=None):
    return {"source": source, "source_key": key, "company": company, "title": title,
            "location": "Tel Aviv, Israel", "workplace": "unknown", "url": url, "posted_at": None,
            "description": desc, "li_job_id": li_job_id, "apply_url": None, "extra": {}}


def gh(jid, company, title, desc=AD):
    return posting("greenhouse", "gh:%s:%s" % (company.lower(), jid), company, title,
                   "https://job-boards.greenhouse.io/%s/jobs/%s" % (company.lower(), jid), desc)


def sr(pid, company, title, desc=""):
    return posting("smartrecruiters", "sr:%s1:%s" % (company, pid), company, title,
                   "https://jobs.smartrecruiters.com/%s1/%s" % (company, pid), desc)


def li(jid, company, title):
    return posting("linkedin_alert", "li:%s" % jid, company, title,
                   "https://www.linkedin.com/jobs/view/%s/" % jid, li_job_id=str(jid))


class TailorEnv(unittest.TestCase):
    KEYS = ("JOBSCAN_STATE_DIR", "JOBSCAN_LEDGER", "JOBSCAN_CVS", "JOBSCAN_NOW", "CV_TAILOR_MASTER")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-tailor-")
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        self.state = os.path.join(self.tmp, "state")
        self.cvs = os.path.join(self.tmp, "cvs")
        os.environ["JOBSCAN_STATE_DIR"] = self.state
        os.environ["JOBSCAN_LEDGER"] = os.path.join(FIX, "setup_ledger.md")
        os.environ["JOBSCAN_CVS"] = self.cvs
        os.environ.pop("JOBSCAN_NOW", None)
        os.environ.pop("CV_TAILOR_MASTER", None)
        JSET.clear_caches()
        self.cli("run-start", "--mode", "manual")
        self.cli("run-finish")

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        JSET.clear_caches()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *argv, stdin=None):
        return J.dispatch([str(a) for a in argv], stdin_text=stdin)

    def ingest(self, source, posts):
        return self.cli("ingest", "--source", source, "--stdin", stdin=json.dumps(posts))

    def key(self, company, title):
        return T.sha16(T.norm_company(company) + "|" + T.norm_title(title))

    def prep(self, job_key, stdin=None):
        argv = ["tailor-prep", "--job-key", job_key] + (["--stdin"] if stdin is not None else [])
        out = self.cli(*argv, stdin=stdin)
        self.assertNotIn("linkedin.com", json.dumps(out).lower())
        return out

    def assertArgs(self, out):
        cmd = 'python3 "%s" link-prep --job-key %s --cv' % (os.path.join(SCRIPTS, "jobscan.py"), out["job_key"])
        self.assertEqual(out["link_cmd"], cmd)
        self.assertEqual(out["args"], "%s ledger=%s cvs=%s job_key=%s link_cmd=%s" % (
            out["route"], os.path.join(FIX, "setup_ledger.md"), self.cvs, out["job_key"], shlex.quote(cmd)))
        self.assertTrue(out["ledger_exists"])


class TestRoutes(TailorEnv):
    def test_greenhouse_url_comes_first(self):
        self.ingest("greenhouse", [gh(4000001, "Gamma", "Backend Team Lead")])
        self.ingest("linkedin_alert", [li(4790000001, "Gamma", "Backend Team Lead")])
        out = self.prep(self.key("Gamma", "Backend Team Lead"))
        self.assertEqual((out["kind"], out["route"], out["ad_file"]),
                         ("url", "https://job-boards.greenhouse.io/gamma/jobs/4000001", None))
        self.assertArgs(out)

    def test_a_stored_ad_goes_to_a_private_file(self):
        self.ingest("smartrecruiters", [sr("744001", "Betaco", "Engineering Manager", desc=AD)])
        out = self.prep(self.key("Betaco", "Engineering Manager"))
        self.assertEqual(out["kind"], "ad_file")
        self.assertEqual(out["route"], "ad=" + out["ad_file"])
        self.assertTrue(out["ad_file"].startswith(os.path.join(self.state, "tailor") + os.sep))
        with open(out["ad_file"], encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("Engineering Manager — Betaco\nTel Aviv, Israel\n"))
        self.assertIn("Experience leading engineers", text)
        self.assertEqual(stat.S_IMODE(os.stat(out["ad_file"]).st_mode), 0o600)
        self.assertArgs(out)

    def test_a_job_link_that_is_not_linkedin(self):
        self.ingest("linkedin_alert", [li(4790000002, "Betaco", "Platform Team Lead")])
        self.ingest("smartrecruiters", [sr("744002", "Betaco", "Platform Team Lead")])
        out = self.prep(self.key("Betaco", "Platform Team Lead"))
        self.assertEqual((out["kind"], out["route"]), ("url", "https://jobs.smartrecruiters.com/Betaco1/744002"))
        self.assertArgs(out)

    def test_a_linkedin_only_job_asks_for_the_ad_and_never_returns_its_link(self):
        k = self.key("Deltaco", "Backend Team Lead")
        self.ingest("linkedin_alert", [li(4790000003, "Deltaco", "Backend Team Lead")])
        out = self.prep(k)
        self.assertEqual((out["kind"], out["route"], out["args"], out["ad_file"]), ("paste", None, None, None))
        self.assertTrue(any("paste" in n for n in out["notes"]))
        pasted = self.prep(k, stdin="Backend Team Lead at Deltaco\nRequirements: leading engineers\n")
        self.assertEqual(pasted["kind"], "ad_file")
        with open(pasted["ad_file"], encoding="utf-8") as fh:
            self.assertIn("Requirements: leading engineers", fh.read())
        self.assertArgs(pasted)

    def test_tailor_input_never_returns_a_linkedin_link(self):
        k = self.key("Deltaco", "Backend Team Lead")
        self.ingest("linkedin_alert", [li(4790000003, "Deltaco", "Backend Team Lead")])
        out = self.cli("tailor-input", "--job-key", k)
        self.assertNotIn("linkedin.com", json.dumps(out).lower())
        self.assertEqual((out["kind"], out["value"]), ("paste", None))
        self.assertIn("paste", out["note"])
        self.ingest("smartrecruiters", [sr("744009", "Deltaco", "Backend Team Lead")])
        out = self.cli("tailor-input", "--job-key", k)
        self.assertEqual((out["kind"], out["value"]), ("url", "https://jobs.smartrecruiters.com/Deltaco1/744009"))

    def test_is_linkedin_catches_short_links_and_redirect_wrappers(self):
        short = "lnkd" + ".in"   # the short-link host, split so no link literal sits in the source
        for u in ("https://www.%s/abc" % short, "https://%s/abc" % short,
                  "https://click.example.test/url?q=https://www.linkedin.com/jobs/view/1",
                  "https://out.example.test/r?u=https%3A%2F%2Fwww.linkedin.com%2Fjobs%2Fview%2F2"):
            self.assertTrue(JSET.is_linkedin(u), u)
        for u in ("https://jobs.smartrecruiters.com/Betaco1/744001",
                  "https://job-boards.greenhouse.io/gamma/jobs/1?utm_source=linkedin.com"):
            self.assertFalse(JSET.is_linkedin(u), u)

    def test_master_page_is_reported(self):
        self.ingest("greenhouse", [gh(4000004, "Gamma", "Platform Team Lead")])
        k = self.key("Gamma", "Platform Team Lead")
        out = self.prep(k)
        self.assertFalse(out["master_exists"])
        self.assertTrue(any("master CV page" in n and "approve" in n for n in out["notes"]))
        os.makedirs(os.path.join(self.cvs, "source"))
        with open(os.path.join(self.cvs, "source", "Dana_Example_Master.html"), "w") as fh:
            fh.write("<h1>Dana Example</h1>\n")
        out = self.prep(k)
        self.assertTrue(out["master_exists"])
        self.assertFalse(any("master CV page" in n for n in out["notes"]))

    def test_unknown_job_key_gives_the_cloud_hint(self):
        with self.assertRaises(J.CliError) as cm:
            self.cli("tailor-prep", "--job-key", "0123456789abcdef")
        self.assertIn("cloud", str(cm.exception))
        with self.assertRaises(J.CliError):
            self.cli("tailor-prep", "--job-key", "../../etc/passwd")

    def test_paths_with_spaces_stay_out_of_the_args(self):
        os.environ["JOBSCAN_CVS"] = os.path.join(self.tmp, "my cvs")
        self.ingest("greenhouse", [gh(4000002, "Gamma", "Engineering Manager")])
        out = self.prep(self.key("Gamma", "Engineering Manager"))
        self.assertNotIn("cvs=", out["args"])
        self.assertIn("ledger=", out["args"])
        self.assertTrue(any("space" in n for n in out["notes"]))

    def test_no_ledger_is_reported(self):
        os.environ["JOBSCAN_LEDGER"] = os.path.join(self.tmp, "none.md")
        self.ingest("greenhouse", [gh(4000003, "Gamma", "Data Team Lead")])
        out = self.prep(self.key("Gamma", "Data Team Lead"))
        self.assertFalse(out["ledger_exists"])
        self.assertTrue(any("run /job-scan setup" in n for n in out["notes"]))


class TestLinkAfterShipped(TailorEnv):
    def test_link_prep_finds_the_pdf_cv_tailor_wrote_under_cv_dir(self):
        self.ingest("greenhouse", [gh(4000004, "Gamma", "Backend Team Lead")])
        k = self.key("Gamma", "Backend Team Lead")
        out = self.prep(k)
        os.makedirs(out["cv_dir"])
        pdf = os.path.join(out["cv_dir"], "Dana_Example_Gamma_Backend_Team_Lead.pdf")
        with open(pdf, "wb") as fh:
            fh.write(b"%PDF-1.4\n")
        r = self.cli("link-prep", "--job-key", k, "--cv", os.path.basename(pdf))
        self.assertEqual(r["prep"]["cv"], os.path.basename(pdf))


class TestHandOffContract(TailorEnv):
    """D3: tailor-prep's args carry job_key=<K> and link_cmd=<shell-quoted prefix>; cv-tailor runs
    the prefix with the shipped PDF's file name appended last, and TAILOR step 6 verifies with
    link-prep --show."""

    def ship(self, k, name):
        os.makedirs(self.cvs, exist_ok=True)
        with open(os.path.join(self.cvs, name), "wb") as fh:
            fh.write(b"%PDF-1.4\n")

    def args_dict(self, out):
        return dict(tok.split("=", 1) for tok in shlex.split(out["args"]) if "=" in tok and
                    not tok.startswith("http"))

    def test_link_cmd_run_by_cv_tailor_links_the_shipped_pdf(self):
        self.ingest("greenhouse", [gh(4000011, "Gamma", "Backend Team Lead")])
        k = self.key("Gamma", "Backend Team Lead")
        out = self.prep(k)
        args = self.args_dict(out)
        self.assertEqual(args["job_key"], k)
        self.assertEqual(self.cli("link-prep", "--job-key", k, "--show")["prep"], None)
        name = "Dana_Example_Gamma_Backend_Team_Lead.pdf"
        self.ship(k, name)
        # What cv-tailor does: the prefix, then the PDF's basename as the LAST argument, in a shell.
        proc = subprocess.run(["/bin/bash", "-c", args["link_cmd"] + " " + shlex.quote(name)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ), timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout.decode() + proc.stderr.decode())
        self.assertEqual(json.loads(proc.stdout.decode())["prep"]["cv"], name)
        shown = self.cli("link-prep", "--job-key", k, "--show")
        self.assertEqual(shown["prep"], {"cv": name, "urls": []})
        with self.assertRaises(J.CliError):
            self.cli("link-prep", "--job-key", k, "--show", "--cv", name)

    def test_every_route_carries_the_contract(self):
        self.ingest("smartrecruiters", [sr("744011", "Betaco", "Engineering Manager", desc=AD)])
        out = self.prep(self.key("Betaco", "Engineering Manager"))
        self.assertEqual(out["kind"], "ad_file")
        self.assertArgs(out)
        self.assertTrue(out["args"].startswith("ad="))

    def test_dirs_given_on_the_command_line_reach_link_prep(self):
        self.ingest("greenhouse", [gh(4000012, "Gamma", "Data Team Lead")])
        k = self.key("Gamma", "Data Team Lead")
        cfg = os.environ["JOBSCAN_CONFIG_DIR"]
        out = self.cli("tailor-prep", "--job-key", k, "--config-dir", cfg, "--state-dir", self.state)
        self.assertEqual(out["link_cmd"], 'python3 "%s" link-prep --job-key %s --config-dir "%s" --state-dir "%s" --cv'
                         % (os.path.join(SCRIPTS, "jobscan.py"), k, cfg, self.state))
        self.assertEqual(self.args_dict(out)["link_cmd"], out["link_cmd"])
        plain = self.prep(k)   # a later command without the flags does not repeat them
        self.assertNotIn("--state-dir", plain["link_cmd"])

    def test_a_path_a_shell_would_expand_gets_no_link_cmd(self):
        saved = dict(JSET.jsconf.CLI_DIRS)
        try:
            JSET.jsconf.CLI_DIRS.clear()
            JSET.jsconf.CLI_DIRS["--state-dir"] = "/tmp/$(touch x)"
            self.assertIsNone(JSET.link_cmd("0123456789abcdef"))
            JSET.jsconf.CLI_DIRS["--state-dir"] = '/tmp/a"b'
            self.assertIsNone(JSET.link_cmd("0123456789abcdef"))
        finally:
            JSET.jsconf.CLI_DIRS.clear()
            JSET.jsconf.CLI_DIRS.update(saved)
        self.assertIsNone(JSET.link_cmd("../x"))


if __name__ == "__main__":
    unittest.main()
