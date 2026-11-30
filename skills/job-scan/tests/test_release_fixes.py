import testenv  # noqa: F401  (throwaway config and state before any script module loads)
"""Regression tests for the 1.0.0 release fixes that have no older suite of their own:

- HTTPS certificate failures (a python.org macOS Python without its certificates): one error per
  board, one digest line naming the fix, and status showing it. The network is never touched:
  urlopen is replaced by a function that raises the error Python raises.
- board-probe keeps "could not check" apart from "no board".
- run-start refuses a session id that is not a UUID; pause refuses a past date.
- title patterns: partnerships, corporate development and policy roles do not pass.

    python3 tests/run_tests.py release_fixes
"""
import json
import os
import shutil
import ssl
import sys
import tempfile
import types
import unittest
import urllib.error
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import feeds  # noqa: E402
import jobscan as J  # noqa: E402
import render as R  # noqa: E402
import store as ST  # noqa: E402

SID = "5e7a1c2b-0d4f-4c6a-9b8e-112233445566"


def cert_failure(*a, **kw):
    """What urllib raises on a Python with no CA certificates."""
    raise urllib.error.URLError(ssl.SSLCertVerificationError(
        1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer "
           "certificate (_ssl.c:997)"))


class StateEnv(unittest.TestCase):
    KEYS = ("JOBSCAN_STATE_DIR", "JOBSCAN_NOW")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-relfix-")
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        os.environ["JOBSCAN_STATE_DIR"] = os.path.join(self.tmp, "state")
        os.environ.pop("JOBSCAN_NOW", None)
        self._gap = feeds.HOST_GAP_S
        feeds.HOST_GAP_S = 0
        self._feeds = sys.modules.get("feeds")

    def tearDown(self):
        feeds.HOST_GAP_S = self._gap
        if self._feeds is not None:
            sys.modules["feeds"] = self._feeds
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *argv, stdin=None):
        return J.dispatch([str(a) for a in argv], stdin_text=stdin)


class TestCertificates(StateEnv):
    BOARDS = [{"company": "Globex", "ats": "greenhouse", "slug": "globex"},
              {"company": "Initech", "ats": "lever", "slug": "initech"},
              {"company": "Hooli", "ats": "ashby", "slug": "hooli"}]

    def test_request_reports_the_certificate_error(self):
        with mock.patch.object(feeds.urllib.request, "urlopen", cert_failure):
            st, text, err = feeds.http_get("https://boards-api.greenhouse.io/v1/boards/globex/jobs")
        self.assertEqual((st, text, err), (None, "", feeds.CERT_ERROR))
        with mock.patch.object(feeds.urllib.request, "urlopen", side_effect=TimeoutError("t")):
            self.assertTrue(feeds.http_get("https://x.example.test/jobs")[2].startswith("network"))

    def test_board_health_and_the_one_digest_line(self):
        with mock.patch.object(feeds.urllib.request, "urlopen", cert_failure):
            _, health = feeds.fetch_all(self.BOARDS, 5)
        self.assertEqual({h["error"] for h in health.values()}, {feeds.CERT_ERROR})
        line = R.sources_line({"boards_total": 3, "boards_ok": 0,
                               "failed": [{"company": k, "error": h["error"], "streak": 2}
                                          for k, h in health.items()]})
        self.assertEqual(line.count("Install Certificates.command"), 1, line)
        self.assertIn("/usr/bin/python3", line)
        self.assertIn("3 boards", line)
        for name in ("Globex", "Initech", "Hooli"):
            self.assertNotIn(name, line)
        # Other failures keep their own names next to it.
        line = R.sources_line({"boards_total": 2, "boards_ok": 0, "failed": [
            {"company": "Globex", "error": feeds.CERT_ERROR}, {"company": "Umbrella", "error": "http 500"}]})
        self.assertIn("Umbrella (http 500)", line)
        self.assertIn("1 board:", line)

    def test_collect_ats_and_status_name_the_fix(self):
        wl = os.path.join(os.environ["JOBSCAN_CONFIG_DIR"], "watchlist.json")
        with open(wl, encoding="utf-8") as fh:
            saved = fh.read()
        self.addCleanup(lambda: open(wl, "w", encoding="utf-8").write(saved))
        with open(wl, "w", encoding="utf-8") as fh:
            json.dump({"boards": self.BOARDS}, fh)
        self.cli("run-start", "--mode", "manual")
        with mock.patch.object(feeds.urllib.request, "urlopen", cert_failure):
            res = self.cli("collect-ats")
        self.assertEqual(res["ok"], 0)
        self.assertEqual(res["network_hint"], feeds.CERT_FIX)
        self.cli("run-finish")
        with mock.patch.object(feeds, "ssl_trust_problem", return_value=None):
            st = self.cli("status")
        self.assertFalse(st["https"]["ok"])
        self.assertIn("Install Certificates.command", st["https"]["fix"])
        self.assertIn("3 boards", st["https"]["fix"])

    def test_status_spots_a_python_without_certificates_offline(self):
        empty = ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", "/nonexistent/cert.pem", "SSL_CERT_DIR",
                                       "/nonexistent/certs")
        ctx = mock.Mock()
        ctx.cert_store_stats.return_value = {"x509": 0, "crl": 0, "x509_ca": 0}
        with mock.patch.object(feeds.ssl, "get_default_verify_paths", return_value=empty), \
                mock.patch.object(feeds.ssl, "create_default_context", return_value=ctx):
            self.assertEqual(feeds.ssl_trust_problem(), feeds.CERT_FIX)
            st = self.cli("status")
        self.assertEqual(st["https"], {"ok": False, "fix": feeds.CERT_FIX})
        ok = ssl.DefaultVerifyPaths("/etc/ssl/cert.pem", None, "SSL_CERT_FILE", "/etc/ssl/cert.pem",
                                    "SSL_CERT_DIR", "/etc/ssl/certs")
        with mock.patch.object(feeds.ssl, "get_default_verify_paths", return_value=ok):
            self.assertIsNone(feeds.ssl_trust_problem())
        ctx.cert_store_stats.return_value = {"x509": 40, "crl": 0, "x509_ca": 40}   # a system store (Windows)
        with mock.patch.object(feeds.ssl, "get_default_verify_paths", return_value=empty), \
                mock.patch.object(feeds.ssl, "create_default_context", return_value=ctx):
            self.assertIsNone(feeds.ssl_trust_problem())


class TestBoardProbeErrors(StateEnv):
    def fake(self, error):
        mod = types.ModuleType("feeds")
        mod.BOARD_DEFAULTS = dict(feeds.BOARD_DEFAULTS)
        mod.CERT_ERROR, mod.CERT_FIX = feeds.CERT_ERROR, feeds.CERT_FIX
        mod.fetch_all = lambda boards, timeout=20, want_detail=None: (
            [], {b["company"]: {"ok": False, "total": 0, "count": 0, "error": error} for b in boards})
        sys.modules["feeds"] = mod

    def test_an_unreachable_board_is_not_reported_as_no_board(self):
        self.fake(feeds.CERT_ERROR)
        r = self.cli("board-probe", "--company", "Examplecorp")
        c = r["companies"][0]
        self.assertEqual(c["found"], [])
        self.assertTrue(c["errors"])
        self.assertEqual({e["error"] for e in c["errors"]}, {feeds.CERT_ERROR})
        self.assertEqual(r["network_hint"], feeds.CERT_FIX)

    def test_a_404_is_simply_no_board(self):
        self.fake("http 404")
        r = self.cli("board-probe", "--company", "Examplecorp")
        self.assertEqual((r["companies"][0]["found"], r["companies"][0]["errors"]), ([], []))
        self.assertNotIn("network_hint", r)


class TestRunStartAndPause(StateEnv):
    def test_run_start_refuses_a_session_id_that_is_not_a_uuid(self):
        for bad in ("sess-j9", "M1", "abcd1234-1111-2222-3333-44445555666", "x" * 36):
            with self.assertRaises(J.CliError, msg=bad) as cm:
                self.cli("run-start", "--mode", "manual", "--session-id", bad)
            self.assertIn("UUID", str(cm.exception))
        self.assertIsNone(ST.active_flag())
        out = self.cli("run-start", "--mode", "manual", "--session-id", SID)
        self.assertFalse(out.get("skip"), out)
        self.assertEqual(ST.active_flag()["session_id"], SID)
        self.cli("run-finish")

    def test_pause_refuses_a_date_in_the_past(self):
        os.environ["JOBSCAN_NOW"] = "2037-11-29T09:00:00Z"
        with self.assertRaises(J.CliError) as cm:
            self.cli("pause", "--until", "2037-11-01")
        self.assertIn("in the past", str(cm.exception))
        self.assertIsNone(self.cli("status")["paused_until"])
        self.assertEqual(self.cli("pause", "--until", "2037-11-29")["paused_until"], "2037-11-29")
        self.assertEqual(self.cli("pause", "--until", "2037-12-24")["paused_until"], "2037-12-24")


class TestTitlePatterns(StateEnv):
    def test_partnership_corporate_development_and_policy_roles_do_not_pass(self):
        bad = ("Partner Development Manager", "Corporate Development Lead", "Policy Lead, AI Tooling",
               "Head of Public Policy", "Strategic Development Manager")
        r = self.cli("title-check", *sum((["--title", t] for t in bad), []))["titles"]
        for t, row in zip(bad, r):
            self.assertFalse(row["passes"], (t, row))
        good = ("Software Development Manager", "Engineering Manager, AI Platform", "Development Director",
                "Team Lead, AI Infrastructure", "Policy Engine Team Lead")
        r = self.cli("title-check", *sum((["--title", t] for t in good), []))["titles"]
        for t, row in zip(good, r):
            self.assertTrue(row["passes"], (t, row))


if __name__ == "__main__":
    unittest.main()
