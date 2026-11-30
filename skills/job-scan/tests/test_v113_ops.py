"""v1.13 ops tests: missed scheduled runs (run.sh, plist, STATE/MISSED, status, digest), cleanup that
never fails a concurrent manual run, li-check's write lock, application follow-up fields and the
Sunday digest lines, and suggest-boards (with a mocked probe: no test touches the network).

run.sh is tested by sourcing it with JOBSCAN_RUNSH_LIB=1 under /bin/bash (3.2 on macOS) with stub
claude, curl and osascript, a sandbox JOBSCAN_STATE_DIR, and nap/keep_awake replaced.

    python3 tests/run_tests.py v113
"""

from __future__ import annotations

import importlib.util
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
FIX = os.path.join(HERE, "fixtures")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jobscan as J  # noqa: E402
import ops as OPS  # noqa: E402
import render as R  # noqa: E402
import scoring as S  # noqa: E402
import store as ST  # noqa: E402
import textnorm as T  # noqa: E402

RUNSH = os.path.join(SCRIPTS, "run.sh")
PLIST_TEMPLATE = os.path.join(SKILL, "contrib", "macos", "job-scan.plist.template")
JOBSCAN = os.path.join(SCRIPTS, "jobscan.py")
CMD = '/usr/bin/python3 "%s"' % JOBSCAN
SUN = "2037-10-18T05:00:00Z"        # Sunday 18 Oct 2037, 08:00 in Israel
MON = "2037-10-19T05:00:00Z"
TUE_0745 = "2037-10-20T04:45:00Z"    # Tuesday 07:45 in Israel


def li(jid, company, title, location="Tel Aviv-Yafo"):
    return {"source": "linkedin_alert", "source_key": "li:%s" % jid, "company": company, "title": title,
            "location": location, "workplace": "unknown", "url": "https://www.linkedin.com/jobs/view/%s/" % jid,
            "posted_at": None, "description": "", "li_job_id": str(jid), "apply_url": None, "extra": {}}


class Env(unittest.TestCase):
    KEYS = ("JOBSCAN_STATE_DIR", "JOBSCAN_LEDGER", "JOBSCAN_NOW", "JOBSCAN_DOC_BYTES")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-v113-")
        self.state = os.path.join(self.tmp, "state")
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        os.environ["JOBSCAN_STATE_DIR"] = self.state
        os.environ["JOBSCAN_LEDGER"] = os.path.join(FIX, "core_ledger.md")
        os.environ.pop("JOBSCAN_NOW", None)
        os.environ.pop("JOBSCAN_DOC_BYTES", None)
        if hasattr(S, "_BANS_CACHE"):
            S._BANS_CACHE.clear()

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def now(self, iso):
        os.environ["JOBSCAN_NOW"] = iso

    def cli(self, *argv, stdin=None):
        return J.dispatch([str(a) for a in argv], stdin_text=stdin)

    def db(self):
        return ST.connect()

    def key(self, company, title):
        return T.sha16(T.norm_company(company) + "|" + T.norm_title(title))

    def finish_baseline(self):
        self.cli("run-start", "--mode", "manual")
        self.cli("run-finish")

    def ingest_li(self, posts):
        return self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(posts))

    def label_all(self, **kw):
        conn = self.db()
        keys = [r["job_key"] for r in ST.rows(conn, "SELECT job_key FROM jobs WHERE passes=1 AND labels_json IS NULL")]
        conn.close()
        if keys:
            self.cli("apply-labels", "--stdin", stdin=json.dumps([dict(
                {"job_key": k, "role": "TL", "level": "lead", "stack_match": 0.8, "domain_match": 0.5, "blockers": []},
                **kw) for k in keys]))
        return keys

    def mail(self, company, role, status, date, msg_id, sender="x@example.com"):
        conn = self.db()
        try:
            ST.record_application(conn, {"company": company, "role": role, "status": status, "date": date},
                                  {"id": msg_id, "sender": sender})
            conn.commit()
        finally:
            conn.close()


# ---------------------------------------------------------------------------------------------
# 1c/1d: STATE/MISSED, status.missed, the digest's "Missed:" line
# ---------------------------------------------------------------------------------------------

class TestMissedRecord(Env):
    def test_record_status_and_later_success(self):
        self.now("2037-10-19T09:00:00Z")
        self.finish_baseline()                                   # Monday's success
        self.now("2037-10-20T06:00:00Z")
        r = self.cli("record-missed", "--reason", "no network after 120 s")
        self.assertTrue(r["recorded"])
        self.assertEqual(r["missed"], {"date": "2037-10-20", "reason": "no network after 120 s",
                                       "at": "2037-10-20T06:00:00Z"})
        self.assertEqual(ST.read_json(ST.spath("MISSED"))["reason"], "no network after 120 s")
        self.assertEqual(oct(os.stat(ST.spath("MISSED")).st_mode & 0o777), "0o600")
        self.assertEqual(self.cli("status")["missed"]["reason"], "no network after 120 s")
        # A later success makes it old news for status (and the manual opener); the file stays.
        self.now("2037-10-20T07:00:00Z")
        self.finish_baseline()
        self.assertIsNone(self.cli("status")["missed"])
        self.assertTrue(os.path.exists(ST.spath("MISSED")))

    def test_nothing_recorded_once_the_day_is_done(self):
        self.now(TUE_0745)
        self.finish_baseline()                                   # writes done/2037-10-20.stamp
        r = self.cli("record-missed", "--reason", "no network after 120 s")
        self.assertFalse(r["recorded"])
        self.assertFalse(os.path.exists(ST.spath("MISSED")))

    def test_reason_is_scrubbed_and_capped(self):
        self.now(TUE_0745)
        r = self.cli("record-missed", "--reason", "x" * 500 + "\n\tlaunch")
        self.assertLessEqual(len(r["missed"]["reason"]), 200)
        self.assertNotIn("\n", r["missed"]["reason"])

    def test_record_missed_never_extends_a_live_flag(self):
        self.now(TUE_0745)
        self.cli("run-start", "--mode", "manual", "--session-id", "dddddddd-0000-4000-8000-0000000000d1")
        before = ST.read_json(ST.flag_path())["expires_at"]
        self.now("2037-10-20T05:00:00Z")                         # 15 min later, flag still valid
        self.cli("record-missed", "--reason", "launch failed")
        self.assertEqual(ST.read_json(ST.flag_path())["expires_at"], before)
        self.assertIn("record-missed", J.NO_TOUCH)

    def test_digest_line_before_sources_only_when_newer_than_previous_digest(self):
        self.now("2037-10-19T09:00:00Z")
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        self.cli("digest")
        self.cli("run-finish", "--digest-sent", "1")             # the previous digest: Mon 12:00
        self.now("2037-10-20T06:00:00Z")
        self.cli("record-missed", "--reason", "no network after 120 s")
        self.now("2037-10-20T07:00:00Z")
        self.cli("run-start", "--mode", "manual")
        lines = self.cli("digest")["body"].splitlines()
        i = [n for n, l in enumerate(lines) if l.startswith("Sources:")][0]
        self.assertEqual(lines[i - 1], "Missed: Tue 07:30 — no network after 120 s")
        self.assertEqual(sum(1 for l in lines if l.startswith("Missed:")), 1)
        self.cli("run-finish", "--digest-sent", "1")
        # Next digest: the record is older than the previous digest, so no line.
        self.now("2037-10-21T05:00:00Z")
        self.cli("run-start", "--mode", "manual")
        self.assertNotIn("Missed:", self.cli("digest")["body"])

    def test_a_success_without_a_digest_does_not_swallow_the_line(self):
        self.now("2037-10-19T09:00:00Z")
        self.finish_baseline()
        self.now("2037-10-20T06:00:00Z")
        self.cli("record-missed", "--reason", "launch failed: no session id from claude --bg (rc 1)")
        self.now("2037-10-20T07:00:00Z")
        self.cli("run-start", "--mode", "manual")
        self.cli("run-finish", "--digest-sent", "0")              # Gmail missing: no digest went out
        self.now("2037-10-21T05:00:00Z")
        self.cli("run-start", "--mode", "manual")
        self.assertIn("Missed: Tue 07:30 — launch failed: no session id from claude --bg (rc 1)",
                      self.cli("digest")["body"])


class TestDigestNotSent(Env):
    """run-finish --digest-sent 0 (a failed or denied send_message): the next digest reports it, and the
    run (scheduled or manual) leaves no done stamp, so run.sh counts a failure and a later slot retries."""

    def test_a_scheduled_run_without_its_email_leaves_the_day_open(self):
        self.now("2037-10-19T09:00:00Z")
        self.finish_baseline()
        self.now("2037-10-20T05:00:00Z")
        self.cli("run-start", "--mode", "scheduled")
        self.cli("digest")
        fin = self.cli("run-finish", "--digest-sent", "0", "--tracker", "1")
        self.assertIsNone(fin["done_stamp"])
        self.assertFalse(os.path.exists(ST.spath("done", ST.today_local() + ".stamp")))
        self.assertEqual(ST.read_json(ST.spath("LAST_FAILURE"))["error"], "digest not sent")
        self.now("2037-10-20T06:00:00Z")
        again = self.cli("run-start", "--mode", "scheduled")
        self.assertFalse(again["skip"], again)
        self.assertIn("Previous run failed: digest not sent", self.cli("digest")["body"])
        fin = self.cli("run-finish", "--digest-sent", "1", "--tracker", "1")
        self.assertTrue(os.path.exists(fin["done_stamp"]))
        self.now("2037-10-21T05:00:00Z")
        self.cli("run-start", "--mode", "manual")
        self.assertNotIn("Previous run failed", self.cli("digest")["body"])

    def test_a_manual_run_without_its_email_leaves_the_day_open_and_reports_it(self):
        self.now("2037-10-19T09:00:00Z")
        self.finish_baseline()
        self.now("2037-10-20T05:00:00Z")
        self.cli("run-start", "--mode", "manual")
        fin = self.cli("run-finish", "--digest-sent", "0")
        self.assertIsNone(fin["done_stamp"])
        self.assertFalse(os.path.exists(ST.spath("done", ST.today_local() + ".stamp")))
        self.now("2037-10-20T06:00:00Z")
        sched = self.cli("run-start", "--mode", "scheduled")     # the day's scheduled digest still goes out
        self.assertFalse(sched["skip"], sched)
        self.assertIn("Previous run failed: digest not sent", self.cli("digest")["body"])
        fin = self.cli("run-finish", "--digest-sent", "1", "--tracker", "1")
        self.assertTrue(os.path.exists(fin["done_stamp"]))


class TestGuardDeniesMaintenance(unittest.TestCase):
    def test_new_subcommands_are_not_run_subcommands(self):
        spec = importlib.util.spec_from_file_location("jobscan_guard_v113", os.path.join(SCRIPTS, "guard.py"))
        g = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(g)
        for sub in ("suggest-boards", "suggest-boards --probe", "suggest-boards --limit 5",
                    'record-missed --reason "x"'):
            reason, _ = g._parse_bash(CMD + " " + sub, "scheduled")
            self.assertTrue(reason and "not available during a run" in reason, sub)
        self.assertIsNone(g._parse_bash(CMD + " status", "scheduled")[0])    # status (now with `missed`) stays allowed


# ---------------------------------------------------------------------------------------------
# 6: the digest's line budget with the notices just before "Sources:"
# ---------------------------------------------------------------------------------------------

class TestDigestBudget(unittest.TestCase):
    PRE = ["Missed: Tue 07:30 — no network after 120 s", "Waiting on mail 14+ days: 23 · oldest: Acme Labs (86 d)",
           "Board candidates: 40 — /job-scan suggest-boards"]

    def data(self, strong=20, look=20, items=30):
        job = {"job_key": "k", "fit": 80, "title": "T", "company": "C", "match": "m", "gap": "g"}
        import datetime as dt
        return {"date": dt.datetime(2037, 10, 18, 8, 0), "strong": [job] * strong, "look": [job] * look,
                "notes": ["n1"], "pre_sources": list(self.PRE),
                "sent": {"mode": "changes", "total": 50, "cap": 4,
                         "items": [{"company": "A", "role": "R", "status": "applied", "day": "1 Oct"}] * items},
                "sources": {}, "tracker_url": "https://t"}

    def test_full_day_stays_within_25_and_keeps_the_notices(self):
        res = R.render_digest(self.data())
        lines = res["body"].splitlines()
        self.assertLessEqual(len(lines), 25)
        self.assertEqual(lines[-5:-2], self.PRE)
        self.assertTrue(lines[-2].startswith("Sources:"))

    def test_quiet_day_order(self):
        lines = R.render_digest(self.data(0, 0, 0))["body"].splitlines()
        self.assertEqual(lines[-5:-2], self.PRE)

    def test_notices_give_way_only_after_the_job_lists(self):
        res = R.render_digest(self.data(), max_lines=9)
        lines = res["body"].splitlines()
        self.assertLessEqual(len(lines), 9)
        self.assertFalse([l for l in lines if l.startswith("80 · ")])   # every job line went first
        self.assertIn(self.PRE[0], lines)                                # Missed is the last notice to go
        self.assertNotIn(self.PRE[2], lines)                             # Board candidates the first


# ---------------------------------------------------------------------------------------------
# 4: application follow-up on tracker rows, and the Sunday "Waiting on mail" line
# ---------------------------------------------------------------------------------------------

class TestFollowUp(Env):
    def setup_apps(self):
        self.now("2037-10-11T05:00:00Z")
        self.finish_baseline()
        self.now(SUN)
        self.cli("run-start", "--mode", "manual")
        self.ingest_li([li(4710000001, "Sentco", "Backend Team Lead")])
        self.label_all()
        self.mail("Sentco", "Backend Team Lead", "applied", "2037-09-20T08:00:00Z", "s1")      # 28 d
        self.mail("Loneco", "Team Lead", "applied", "2037-10-10T08:00:00Z", "l1")              # 8 d
        self.mail("Oldco", "Platform Lead", "viewed", "2037-09-01T08:00:00Z", "o1")            # 47 d
        self.mail("Rejco", "Team Lead", "rejected", "2037-09-01T08:00:00Z", "r1")
        self.mail("Ivco", "Team Lead", "applied", "2037-08-01T08:00:00Z", "i1")
        self.mail("Ivco", "Team Lead", "interviewing", "2037-08-05T08:00:00Z", "i2")
        return self.key("Sentco", "Backend Team Lead")

    def rows_by_key(self, res):
        out = {}
        for d in res["docs"]:
            for r in ST.read_json(d["file_path"])["jobs"]:
                out[r["job_key"]] = r
        return out

    def test_helpers(self):
        a = {"evidence_json": json.dumps([{"kind": "ats_confirmation", "date": "2037-09-01"},
                                          {"kind": "interview", "date": "2037-09-15"},
                                          {"kind": "interview", "date": "2037-09-20"},
                                          {"kind": "seed", "date": "2037-10-01"}]),
             "status_at": "2037-09-20T08:00:00Z", "first_sent_at": "2037-09-01T08:00:00Z"}
        self.assertEqual(ST.mail_follow_up([a]), {"last_mail_at": "2037-09-20", "interview_mails": 2})
        self.assertEqual(ST.mail_follow_up([]), {"last_mail_at": None, "interview_mails": 0})
        self.now(SUN)
        self.assertEqual(ST.days_since("2037-09-20"), 28)
        self.assertEqual(ST.add_mail_age({"last_mail_at": "2037-10-18"})["days_since_mail"], 0)
        self.assertNotIn("days_since_mail", ST.add_mail_age({"last_mail_at": None}))

    def test_rows_carry_the_fields_and_do_not_resend_as_days_tick(self):
        jk = self.setup_apps()
        res = self.cli("tracker-export")
        rows = self.rows_by_key(res)
        job = rows[jk]
        self.assertIn("sent", job["flags"])
        self.assertEqual((job["last_mail_at"], job["days_since_mail"], job["interview_mails"]), ("2037-09-20", 28, 0))
        app_rows = {r["company"]: r for k, r in rows.items() if k.startswith("app_")}
        self.assertEqual((app_rows["Oldco"]["last_mail_at"], app_rows["Oldco"]["days_since_mail"]), ("2037-09-01", 47))
        self.assertEqual((app_rows["Ivco"]["last_mail_at"], app_rows["Ivco"]["interview_mails"]), ("2037-08-05", 1))
        for r in rows.values():                                # unsent job rows keep their old shape
            if "sent" not in (r.get("flags") or []):
                self.assertNotIn("last_mail_at", r)
        self.cli("run-finish", "--tracker", "1")
        # A day later nothing changed but the day count: no row is sent again.
        self.now(MON)
        self.cli("run-start", "--mode", "manual")
        self.assertEqual(self.cli("tracker-export")["rows"], 0)
        # New inbound mail moves last_mail_at: that row is sent again.
        self.mail("Sentco", "Backend Team Lead", "interviewing", "2037-10-19T04:00:00Z", "s2")
        rows = self.rows_by_key(self.cli("tracker-export"))
        self.assertEqual((rows[jk]["last_mail_at"], rows[jk]["days_since_mail"], rows[jk]["interview_mails"]),
                         ("2037-10-19", 0, 1))

    def test_sunday_line_counts_only_waiting_rows(self):
        self.setup_apps()
        body = self.cli("digest")["body"]
        # Oldco (viewed, 47 d) and Sentco (applied, 28 d); never Loneco (8 d), Rejco (rejected) or Ivco (interviewing).
        self.assertIn("Waiting on mail 14+ days: 2 · oldest: Oldco (47 d)\n", body)
        self.assertNotIn("no reply", body.lower())
        items = OPS.waiting_on_mail(self.db())
        self.assertEqual([x["company"] for x in items], ["Oldco", "Sentco"])

    def test_tracker_mark_settles_a_job_and_weekdays_have_no_line(self):
        jk = self.setup_apps()
        conn = self.db()
        conn.execute("UPDATE jobs SET status_manual='interviewing' WHERE job_key=?", (jk,))
        conn.commit()
        conn.close()
        self.assertIn("Waiting on mail 14+ days: 1 · oldest: Oldco (47 d)", self.cli("digest")["body"])
        self.now(MON)
        self.assertNotIn("Waiting on mail", self.cli("digest")["body"])


# ---------------------------------------------------------------------------------------------
# 5: suggest-boards
# ---------------------------------------------------------------------------------------------

def _gh_board(title):
    return json.dumps({"jobs": [{"id": 101, "title": title, "location": {"name": "Tel Aviv-Yafo, Israel"},
                                 "content": "", "updated_at": "2037-10-01T00:00:00Z",
                                 "first_published": "2037-10-01T00:00:00Z", "offices": [], "metadata": []}]})


class TestSuggestBoards(Env):
    def setUp(self):
        super().setUp()
        import feeds
        self.feeds = feeds
        self._http, self._gap = feeds.http_get, feeds.HOST_GAP_S
        feeds.HOST_GAP_S = 0
        self.calls = []

        def no_net(url, timeout=20, accept="application/json"):
            raise AssertionError("real network use in a test: %s" % url)
        feeds.http_get = no_net

    def tearDown(self):
        self.feeds.http_get, self.feeds.HOST_GAP_S = self._http, self._gap
        super().tearDown()

    def seed(self):
        self.now("2037-10-12T05:00:00Z")
        self.finish_baseline()
        self.ingest_li([li(4720000001, "Zetaco", "Backend Team Lead"), li(4720000002, "Zetaco", "Platform Team Lead"),
                        li(4720000003, "Soloco", "Backend Team Lead"),                    # one job only
                        li(4720000004, "Umbrella Labs", "Backend Team Lead"), li(4720000005, "Umbrella Labs", "Data Team Lead"),
                        li(4720000006, "Atsco", "Backend Team Lead"), li(4720000007, "Atsco", "Data Team Lead"),
                        li(4720000008, "Ethosia", "Backend Team Lead"), li(4720000009, "Ethosia", "Data Team Lead"),
                        li(4720000010, "SQLink Group", "Backend Team Lead"),
                        li(4720000011, "SQLink Group", "Data Team Lead")])
        # Atsco's second job also has a company-board posting: only one LinkedIn-only job is left.
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps([
            {"source": "greenhouse", "source_key": "gh:atsco:77", "company": "Atsco", "title": "Data Team Lead",
             "location": "Tel Aviv", "workplace": "unknown", "url": "https://job-boards.greenhouse.io/atsco/jobs/77",
             "posted_at": None, "description": "", "li_job_id": None, "apply_url": None, "extra": {}}]))
        self.label_all()

    def test_candidates_and_exclusions(self):
        self.seed()
        r = self.cli("suggest-boards")
        self.assertEqual([c["company"] for c in r["candidates"]], ["Zetaco"])
        c = r["candidates"][0]
        self.assertEqual((c["jobs"], sorted(c["titles"]), r["probed"]), (2, ["Backend Team Lead", "Platform Team Lead"],
                                                                        False))
        self.assertNotIn("probe", c)
        self.assertIn("only when the user says yes", r["note"])
        self.assertGreater(r["watchlist_boards"], 5)        # the sample watchlist.json (Umbrella Labs is on it)

    def test_aggregators_and_outsourcing_houses_are_not_candidates(self):
        # Job aggregators and outsourcing houses are never board candidates, whether titles.json's agency
        # list names them or the name says what they are.
        self.seed()
        n = 4720000100
        for company in ("Jobfinder", "Acme HR Experts", "Initrode Software Systems", "Prestige Worldwide Source",
                        "Wolfram & Hart Outsourcing", "Fjord Placement"):
            self.ingest_li([li(n, company, "Backend Team Lead"), li(n + 1, company, "Data Team Lead")])
            n += 2
        self.label_all()
        r = self.cli("suggest-boards")
        self.assertEqual([c["company"] for c in r["candidates"]], ["Zetaco"])

    def test_limit_is_checked(self):
        for bad in ("0", "101"):
            with self.assertRaises(J.CliError):
                self.cli("suggest-boards", "--limit", bad)

    def test_probe_uses_feeds_fetch_helpers_only(self):
        self.seed()

        def fake(url, timeout=20, accept="application/json"):
            self.calls.append(url)
            if url == "https://boards-api.greenhouse.io/v1/boards/zetaco/jobs?content=true":
                return 200, _gh_board("Backend Team Lead"), None
            return 404, "", "http 404"
        self.feeds.http_get = fake
        r = self.cli("suggest-boards", "--probe")
        c = r["candidates"][0]
        self.assertTrue(r["probed"])
        self.assertEqual(c["probe"]["tried"], 4)                             # one slug x 4 ATS kinds
        self.assertEqual(c["probe"]["found"], [{"ats": "greenhouse", "slug": "zetaco", "jobs": 1, "in_region": 1,
                                                "title_hits": 1}])
        hosts = sorted({u.split("/")[2] for u in self.calls})
        self.assertEqual(hosts, ["api.ashbyhq.com", "api.lever.co", "apply.workable.com", "boards-api.greenhouse.io"])
        # A probe never edits the watchlist.
        with open(os.path.join(os.environ["JOBSCAN_CONFIG_DIR"], "watchlist.json"), encoding="utf-8") as f:
            self.assertNotIn("zetaco", f.read().lower())

    def test_slugs_come_from_the_name_only(self):
        self.assertEqual(OPS.slug_guesses("Pollos Bros"), ["pollosbros", "pollos-bros"])
        self.assertEqual(OPS.slug_guesses("spacely.io"), ["spacely", "spacelyio", "spacely-io"])
        self.assertEqual(OPS.slug_guesses("Zorg Software"),
                         ["zorgsoftware", "zorg-software", "zorg"])
        self.assertEqual(OPS.slug_guesses("Tyrell (Formerly Eldon)"), ["tyrell"])
        for name in ("a/../b?x=1 <script>", "https://evil.example/x", "גלובקס | Globex – מקבוצת אקמה", ""):
            for s in OPS.slug_guesses(name):
                self.assertRegex(s, r"^[a-z0-9][a-z0-9-]{1,39}$")

    def test_sunday_digest_line_reads_the_database_only(self):
        self.seed()
        self.now(SUN)
        self.cli("run-start", "--mode", "manual")
        body = self.cli("digest")["body"]                     # http_get raises: no network was used
        self.assertIn("Board candidates: 1 — /job-scan suggest-boards\nSources:", body)
        self.now(MON)
        self.assertNotIn("Board candidates", self.cli("digest")["body"])


# ---------------------------------------------------------------------------------------------
# 1a/1b/1c/1e/2: run.sh (sourced) and the plist
# ---------------------------------------------------------------------------------------------

CLAUDE_STUB = r"""#!/bin/bash
# stub claude: STUB_MODE = noid | id | id_sched | id_manual | noid_manual
echo "$*" >> "$STUB_DIR/claude.calls"
case "$1" in
  --bg)
    case "$STUB_MODE" in
      id_sched) /usr/bin/python3 "$JS" run-start --mode scheduled --session-id abcd1234-1111-2222-3333-444455556666 >/dev/null ;;
      id_manual|noid_manual) /usr/bin/python3 "$JS" run-start --mode manual --session-id dddddddd-0000-4000-8000-0000000000d1 >/dev/null ;;
    esac
    case "$STUB_MODE" in
      id|id_sched|id_manual) printf 'Starting background service\xe2\x80\xa6 backgrounded \xc2\xb7 abcd1234   claude agents\n' ;;
      *) echo "error: could not start"; exit 1 ;;
    esac ;;
  agents) echo "[]" ;;
  *) exit 0 ;;
esac
"""

CURL_STUB = r"""#!/bin/bash
n=$(( $(cat "$STUB_DIR/curl.count" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$STUB_DIR/curl.count"
[ "$n" -ge "${STUB_CURL_OK_AT:-999999}" ] && exit 0
exit 7
"""

OSA_STUB = r"""#!/bin/bash
for a in "$@"; do printf '%s|' "$a"; done >> "$STUB_DIR/osa.calls"
echo >> "$STUB_DIR/osa.calls"
"""


@unittest.skipUnless(sys.platform == "darwin", "run.sh is the macOS scheduler wrapper (BSD stat, osascript)")
class RunShBase(Env):
    def setUp(self):
        super().setUp()
        self.stubs = os.path.join(self.tmp, "stubs")
        os.makedirs(self.stubs)
        os.makedirs(self.state, exist_ok=True)
        for name, body in (("claude", CLAUDE_STUB), ("curl", CURL_STUB), ("osascript", OSA_STUB)):
            p = os.path.join(self.stubs, name)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, 0o755)
        self.clock = os.path.join(self.tmp, "clock")

    def bash(self, body, mode="noid", **env):
        script = os.path.join(self.tmp, "t.sh")
        with open(script, "w") as f:
            f.write('set -u\n. "%s"\n' % RUNSH)
            f.write('CLAUDE="$STUB_DIR/claude"; CURL="$STUB_DIR/curl"; OSASCRIPT="$STUB_DIR/osascript"\n')
            f.write("nap() { :; }\nkeep_awake() { :; }\nPOLL_MAX=1\n")
            f.write(body + "\n")
        e = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.environ.get("HOME", "/tmp"),
             "JOBSCAN_STATE_DIR": self.state, "JOBSCAN_CONFIG_DIR": os.environ["JOBSCAN_CONFIG_DIR"],
             "JOBSCAN_RUNSH_LIB": "1", "STUB_DIR": self.stubs, "STUB_MODE": mode,
             "JS": JOBSCAN, "JOBSCAN_LEDGER": os.environ["JOBSCAN_LEDGER"],
             # find_claude honours CLAUDE_BIN first: the stub, never a real claude on this machine.
             "CLAUDE_BIN": os.path.join(self.stubs, "claude")}
        e.update({k: str(v) for k, v in env.items()})
        p = subprocess.run(["/bin/bash", script], env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=120)
        return p

    def read(self, name, default=""):
        p = os.path.join(self.stubs, name)
        if not os.path.exists(p):
            return default
        with open(p) as f:
            return f.read()

    def manual_run(self):
        return self.cli("run-start", "--mode", "manual", "--session-id", "dddddddd-0000-4000-8000-0000000000d1")

    def run_status(self, run_id):
        conn = self.db()
        try:
            return ST.one(conn, "SELECT status FROM runs WHERE run_id=?", (run_id,))["status"]
        finally:
            conn.close()

    def log_text(self):
        out = ""
        for f in sorted(os.listdir(os.path.join(self.state, "logs"))):
            if f.startswith("run-"):
                with open(os.path.join(self.state, "logs", f)) as fh:
                    out += fh.read()
        return out


class TestRunShNetwork(RunShBase):
    def test_harness_find_claude_is_the_stub(self):
        # Hermetic: cmd_run's find_claude must resolve to the stub whatever is installed on the
        # machine (and must not fail when no claude is found under the throwaway HOME).
        p = self.bash('echo "found=$(find_claude)"')
        self.assertIn("found=%s" % os.path.join(self.stubs, "claude"), p.stdout, p.stderr)

    def test_wait_is_by_wall_clock_not_passes(self):
        # Each nap "sleeps" an hour (a Mac asleep on battery): the deadline passes at the first nap,
        # the first wake gets its one 30 s grace, the next nap overshoots it, and the wait gives up
        # after 3 tries. Before v1.13: 24 tries, 24 hours.
        with open(self.clock, "w") as f:
            f.write("1000000\n")
        p = self.bash('now_s() { cat "%s"; }\nnap() { echo $(( $(cat "%s") + 3600 )) > "%s"; }\n'
                      'wait_network; echo "rc=$?"' % (self.clock, self.clock, self.clock))
        self.assertIn("rc=1", p.stdout, p.stderr)
        self.assertEqual(self.read("curl.count").strip(), "3")
        self.assertIn("the Mac slept 3600 s; 30 s more after the wake", self.log_text())

    def _sleep_once(self):
        with open(self.clock, "w") as f:
            f.write("1000000\n")
        naps = os.path.join(self.tmp, "naps")
        return ('now_s() { cat "%s"; }\n'
                'nap() { n=$(( $(cat "%s" 2>/dev/null || echo 0) + 1 )); echo $n > "%s"; '
                'if [ $n -eq 1 ]; then d=3600; else d=5; fi; echo $(( $(cat "%s") + d )) > "%s"; }\n'
                % (self.clock, naps, naps, self.clock, self.clock))

    def test_one_long_sleep_then_wifi_back(self):
        p = self.bash(self._sleep_once() + 'wait_network; echo "rc=$?"', STUB_CURL_OK_AT=4)
        self.assertIn("rc=0", p.stdout, p.stderr)
        self.assertEqual(self.read("curl.count").strip(), "4")     # t0, wake, +5 s, +10 s

    def test_one_long_sleep_and_no_network_after_the_wake(self):
        p = self.bash(self._sleep_once() + 'wait_network; echo "rc=$?"')
        self.assertIn("rc=1", p.stdout, p.stderr)
        self.assertEqual(self.read("curl.count").strip(), "8")     # t0, then wake +0, +5 ... +30

    def test_awake_wait_lasts_about_120_seconds(self):
        with open(self.clock, "w") as f:
            f.write("1000000\n")
        p = self.bash('now_s() { cat "%s"; }\nnap() { echo $(( $(cat "%s") + 5 )) > "%s"; }\n'
                      'wait_network; echo "rc=$?"' % (self.clock, self.clock, self.clock))
        self.assertIn("rc=1", p.stdout, p.stderr)
        self.assertEqual(self.read("curl.count").strip(), "25")             # tries at t = 0, 5, ..., 120

    def test_network_up(self):
        p = self.bash('wait_network; echo "rc=$?"', STUB_CURL_OK_AT=3)
        self.assertIn("rc=0", p.stdout)
        self.assertEqual(self.read("curl.count").strip(), "3")

    def test_no_network_slot_records_missed_and_notifies_once(self):
        p = self.bash('NET_WAIT_S=0\n( cmd_run --force ); echo "rc=$?"\n( cmd_run --force ); echo "rc=$?"')
        self.assertEqual(p.stdout.count("rc=1"), 2, p.stdout + p.stderr)
        m = ST.read_json(ST.spath("MISSED"))
        self.assertEqual(m["reason"], "no network after 0 s")
        self.assertEqual(m["date"], ST.today_local())
        calls = [c for c in self.read("osa.calls").splitlines() if c]
        self.assertEqual(len(calls), 1, calls)                              # once a day per reason
        self.assertIn("display notification (item 1 of argv)", calls[0])
        import datetime as _dt
        from zoneinfo import ZoneInfo
        # gave_up reads profile.json tz and says "no slot left" from 30 min before the 14:00 cutoff.
        hm = int(_dt.datetime.now(ZoneInfo(T.load_config("profile.json")["tz"])).strftime("%H%M"))
        self.assertIn("Scheduled run did not finish: no network", calls[0]) if hm < 1330 \
            else self.assertIn("No digest yet today: no network", calls[0])
        self.assertFalse(os.path.exists(os.path.join(self.state, "run.lock")))
        self.assertIn("no-network", open(os.path.join(self.state, "logs", "scheduler.last")).read())

    def test_missing_osascript_is_silent(self):
        p = self.bash('OSASCRIPT=/nonexistent/osascript; notify "hello"; echo "rc=$?"')
        self.assertIn("rc=0", p.stdout)


class TestRunShSlots(RunShBase):
    def test_done_stamp_makes_a_slot_a_no_op_before_lock_wait_and_claude(self):
        os.makedirs(os.path.join(self.state, "done"))
        open(os.path.join(self.state, "done", ST.today_local() + ".stamp"), "w").close()
        p = self.bash('( cmd_run --force ); echo "rc=$?"', mode="id")
        self.assertIn("rc=0", p.stdout)
        self.assertIn("skip: done/", self.log_text())
        self.assertEqual(self.read("curl.count"), "")                        # no network wait
        self.assertEqual(self.read("claude.calls"), "")                      # no claude
        self.assertFalse(os.path.exists(os.path.join(self.state, "run.lock")))

    def test_three_attempts_cap(self):
        os.makedirs(os.path.join(self.state, "logs"), exist_ok=True)
        with open(os.path.join(self.state, "logs", "attempts-" + ST.today_local()), "w") as f:
            f.write("1\n2\n3\n")
        p = self.bash('( cmd_run --force ); echo "rc=$?"', mode="id")
        self.assertIn("rc=0", p.stdout)
        self.assertIn("skip: 3 attempts already today", self.log_text())
        self.assertEqual(self.read("claude.calls"), "")

    def test_live_flag_found_right_before_launch(self):
        self.manual_run()                                                    # started during the waits
        p = self.bash('one_attempt 1; echo "rc=$? last=$LAST_RESULT"', mode="id")
        self.assertIn("rc=2 last=live", p.stdout)
        self.assertEqual(self.read("claude.calls"), "")
        self.assertFalse(os.path.exists(os.path.join(self.state, "logs", "attempts-" + ST.today_local())))

    def test_last_attempt_of_the_day_always_notifies(self):
        os.makedirs(os.path.join(self.state, "logs"), exist_ok=True)
        with open(os.path.join(self.state, "logs", "attempts-" + ST.today_local()), "w") as f:
            f.write("1\n2\n3\n")
        p = self.bash('gave_up "the session timed out"; gave_up "the session timed out"')
        calls = [c for c in self.read("osa.calls").splitlines() if c]
        self.assertEqual(len(calls), 2, p.stderr)
        self.assertIn("No digest today: 3 attempts failed (last: the session timed out)", calls[0])


class TestRunShTimeZone(RunShBase):
    """The 14:00 cutoff and the "no slot left today" notice read profile.json tz (Asia/Jerusalem in
    the test config), like the window check and TODAY, whatever the Mac's own zone (TZ) says."""

    def _plan(self):
        import datetime as _dt
        from zoneinfo import ZoneInfo
        now = _dt.datetime.now(ZoneInfo(T.load_config("profile.json")["tz"]))
        off = int(now.utcoffset().total_seconds() // 3600)
        late = now.hour >= 12
        mac = off - 10 if late else off + 10            # the Mac 10 hours behind / ahead
        return now.hour, late, "Etc/GMT%+d" % -mac       # POSIX signs: Etc/GMT-12 is UTC+12

    def test_retry_cutoff_uses_the_profile_time_zone(self):
        hour, late, mac_tz = self._plan()
        cutoff = hour if late else hour + 1             # local: reached when late, not yet otherwise
        p = self.bash('CUTOFF_HOUR=%d; if past_cutoff; then echo past; else echo before; fi' % cutoff, TZ=mac_tz)
        if self._plan()[0] != hour:
            self.skipTest("the hour turned during the test")
        self.assertEqual(p.stdout.strip(), "past" if late else "before", p.stderr)

    def test_no_slot_left_notice_uses_the_profile_time_zone(self):
        hour, late, mac_tz = self._plan()
        cutoff = hour if late else hour + 2             # local: past 13:30-equivalent when late only
        p = self.bash('CUTOFF_HOUR=%d; gave_up "the session timed out"' % cutoff, TZ=mac_tz)
        if self._plan()[0] != hour:
            self.skipTest("the hour turned during the test")
        calls = [c for c in self.read("osa.calls").splitlines() if c]
        self.assertEqual(len(calls), 1, p.stderr)
        self.assertIn("No digest yet today" if late else "Scheduled run did not finish", calls[0])


class TestRunShCleanup(RunShBase):
    def test_launch_failure_leaves_a_manual_run_alone(self):
        p = self.bash('one_attempt 1; echo "rc=$?"', mode="noid_manual")
        self.assertIn("rc=1", p.stdout, p.stderr)
        flag = ST.read_json(ST.flag_path())
        self.assertEqual((flag["mode"], flag["session_id"]), ("manual", "dddddddd-0000-4000-8000-0000000000d1"))
        self.assertEqual(self.run_status(flag["run_id"]), "active")
        self.assertFalse(os.path.exists(ST.spath("LAST_FAILURE")))
        self.assertTrue(ST.read_json(ST.spath("MISSED"))["reason"].startswith("launch failed: no session id"))
        self.assertIn("left alone", self.log_text())

    def test_timeout_leaves_a_manual_run_alone(self):
        p = self.bash('one_attempt 1; echo "rc=$? last=$LAST_RESULT"', mode="id_manual")
        self.assertIn("rc=1 last=timeout", p.stdout, p.stderr)
        flag = ST.read_json(ST.flag_path())
        self.assertEqual(flag["mode"], "manual")
        self.assertEqual(self.run_status(flag["run_id"]), "active")
        self.assertFalse(os.path.exists(ST.spath("LAST_FAILURE")))
        self.assertFalse(os.path.exists(ST.spath("MISSED")))     # the live manual run reports for itself

    def test_timeout_fails_this_attempts_own_scheduled_run(self):
        p = self.bash('one_attempt 1; echo "rc=$? last=$LAST_RESULT"', mode="id_sched")
        self.assertIn("rc=1 last=timeout", p.stdout, p.stderr)
        self.assertFalse(os.path.exists(ST.flag_path()))
        lf = ST.read_json(ST.spath("LAST_FAILURE"))
        self.assertIn("scheduler timeout", lf["error"])
        self.assertEqual(lf["mode"], "scheduled")
        self.assertFalse(os.path.exists(ST.spath("MISSED")))

    def test_timeout_without_any_run_records_missed(self):
        p = self.bash('one_attempt 1; echo "rc=$? last=$LAST_RESULT"', mode="id")
        self.assertIn("rc=1 last=timeout", p.stdout, p.stderr)
        self.assertEqual(ST.read_json(ST.spath("MISSED"))["reason"],
                         "the session timed out without starting a run (attempt 1)")
        self.assertFalse(os.path.exists(ST.spath("LAST_FAILURE")))

    def test_signal_during_an_attempt_spares_a_manual_run(self):
        r = self.manual_run()
        p = self.bash('ATTEMPT_LIVE=1; ATTEMPT_START=$(date +%%s); CURRENT_ID=abcd1234\n'
                      '( on_signal ); echo "rc=$?"')
        self.assertIn("rc=1", p.stdout, p.stderr)
        self.assertEqual(ST.read_json(ST.flag_path())["run_id"], r["run_id"])
        self.assertEqual(self.run_status(r["run_id"]), "active")
        self.assertFalse(os.path.exists(ST.spath("MISSED")))      # the live manual run reports for itself
        self.cli("run-fail", "--error", "aborted")                 # that run ends; a signal with no run at all:
        os.remove(ST.spath("LAST_FAILURE"))
        p = self.bash('ATTEMPT_LIVE=1; ATTEMPT_START=$(date +%s); ( on_signal ); echo "rc=$?"')
        self.assertIn("rc=1", p.stdout, p.stderr)
        self.assertEqual(ST.read_json(ST.spath("MISSED"))["reason"], "launcher terminated before the run started")
        self.assertFalse(os.path.exists(ST.spath("LAST_FAILURE")))

    def test_flag_is_ours(self):
        def write_flag(**f):
            ST.write_json(ST.flag_path(), dict({"run_id": "r1", "expires_at": "2099-01-01T00:00:00Z"}, **f))
        cases = [({"mode": "scheduled", "started_at": "2037-10-20T05:00:10Z", "session_id": None}, "", 0),
                 ({"mode": "scheduled", "started_at": "2037-10-20T04:59:59Z", "session_id": None}, "", 1),
                 ({"mode": "scheduled", "started_at": "2037-10-20T04:00:00Z", "session_id": "abcd1234-9f"}, "abcd1234", 0),
                 ({"mode": "scheduled", "started_at": "2037-10-20T04:00:00Z", "session_id": "abcd12345"}, "abcd1234", 1),
                 ({"mode": "manual", "started_at": "2037-10-20T06:00:00Z", "session_id": "abcd1234-9f"}, "abcd1234", 1)]
        start = 2139627600            # 2037-10-20T05:00:00Z
        for flag, cur, want in cases:
            write_flag(**flag)
            p = self.bash('ATTEMPT_START=%d; flag_is_ours "%s"; echo "rc=$?"' % (start, cur))
            self.assertIn("rc=%d" % want, p.stdout, (flag, cur, p.stderr))


class TestPlistAndScript(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(PLIST_TEMPLATE) and os.path.exists("/usr/bin/plutil"),
                         "needs contrib/macos and macOS plutil")
    def test_plist_template_renders_and_lints(self):
        with open(PLIST_TEMPLATE, encoding="utf-8") as f:
            src = f.read()
        for k, v in (("__LABEL__", "com.example.job-scan"), ("__SKILL_DIR__", "/opt/job-scan"),
                     ("__CONFIG_DIR__", "/opt/job-scan-config"), ("__STATE_DIR__", "/opt/job-scan-state"),
                     ("__HOUR__", "7"), ("__MINUTE__", "30")):
            src = src.replace(k, v)
        self.assertNotIn("__", src.replace("<!--", "").split("-->")[-1])
        p = plistlib.loads(src.encode("utf-8"))
        self.assertEqual(p["ProgramArguments"][-2:], ["/opt/job-scan/scripts/run.sh", "run"])
        self.assertTrue(p["StartCalendarInterval"])
        tmpdir = tempfile.mkdtemp(prefix="jobscan-plist-")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        rendered = os.path.join(tmpdir, "t.plist")
        with open(rendered, "w", encoding="utf-8") as f:
            f.write(src)
        lint = subprocess.run(["/usr/bin/plutil", "-lint", rendered], stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(lint.returncode, 0, lint.stdout)

    @unittest.skipUnless(os.path.exists(PLIST_TEMPLATE) and os.path.exists("/usr/bin/plutil"),
                         "needs contrib/macos and macOS plutil")
    def test_plist_render_leaves_no_temp_dir(self):
        import glob
        pattern = os.path.join(tempfile.gettempdir(), "jobscan-plist-*")
        before = set(glob.glob(pattern))
        res = unittest.TestResult()
        TestPlistAndScript("test_plist_template_renders_and_lints").run(res)
        self.assertTrue(res.wasSuccessful(), res.failures + res.errors)
        self.assertEqual(set(glob.glob(pattern)) - before, set())

    def test_run_sh_is_generic(self):
        with open(RUNSH) as f:
            src = f.read()
        for word in ("/" "Users/", "Library/Application Support", "--chrome", "launchctl"):
            self.assertNotIn(word, src)

    def test_bash_32_syntax_and_no_pass_counted_network_wait(self):
        self.assertEqual(subprocess.run(["/bin/bash", "-n", RUNSH]).returncode, 0)
        with open(RUNSH) as f:
            src = f.read()
        self.assertFalse("NET_TRIES" in src)
        self.assertFalse("caffeinate -s" in src)
        self.assertTrue('deadline=$(( t + NET_WAIT_S ))' in src)


if __name__ == "__main__":
    unittest.main()
