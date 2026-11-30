"""v1.13 mail, LinkedIn and tracker-page tests (Builder 4).

- ingest-capture keeps the captures of a message it cannot process yet (no text, classify error)
  and returns the threads to fetch once more in `needs_body`; recruiter mail R3 left unfetched is
  never asked for;
- seen-messages takes threadId:messageId pairs, so a new alert in a processed thread is unseen;
- an alert's name is one short line; _migrate_v22 cleans names stored as the whole email body;
- the digest marks jobs without an ad, shows the posting age daily and says "Now checked";
- ingest --source linkedin_live takes page counts (health) and keeps only the currentJobId ad;
- tracker-pull imports an ad pasted on the tracker (a status doc may hold an ad and no status);
- the page sorts checked jobs first and renders has_ad, prep, mail follow-up and the paste box.

    python3 tests/run_tests.py v113_mail
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jobscan as J  # noqa: E402
import render as R  # noqa: E402
import store as ST  # noqa: E402
import textnorm as T  # noqa: E402
from test_core import Env, _have, capture, li  # noqa: E402

GT = "mcp__claude_ai_Gmail__get_thread"
SEARCH = "mcp__claude_ai_Gmail__search_threads"
ALERT_SENDER = "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>"
# An alert with the header line: "Manage your job alerts" sits only in the footer, after the name.
FOOTER_ALERT = (
    "Your job alert for payments lead in Israel\n"
    "New jobs match your preferences.\n\n"
    "Payments Team Lead\nHooli\nHaifa\nTop applicant\n"
    "View job: https://www.linkedin.com/comm/jobs/view/4430000112/?trackingId=x&otpToken=SECRET1\n\n"
    "---------------------------------------------------------\n\n"
    "Ledger Team Leader (Node.js.)\nContoso\nJerusalem\n"
    "View job: https://www.linkedin.com/comm/jobs/view/4430000113/?trackingId=y\n\n"
    "---------------------------------------------------------\n\n"
    "See all jobs on LinkedIn: https://www.linkedin.com/comm/jobs/search-results/?otpToken=SECRET2\n\n"
    "----------------------------------------\n\n"
    "This email was intended for dana example (Backend Team Lead at Northwind Labs)\n"
    "Learn why we included this: https://www.linkedin.com/help/linkedin/answer/4788\n"
    "You are receiving Job Alert emails.\n"
    "Manage your job alerts: https://www.linkedin.com/comm/jobs/alerts?savedSearchId=9000000002&otpToken=SECRET3\n")
AD = ("About the role\nWe are hiring a Backend Team Lead who will manage five engineers.\n"
      "Requirements:\n- 5+ years of backend development with Node.js\n- 2+ years leading engineering teams\n"
      "- Experience with AWS and Kubernetes\n- Strong communication skills\n"
      "Apply here: https://x.example/apply?token=SECRETAD\n")


def alert_msg(mid, tid, body, date="2037-10-11T06:00:00Z", subject="Payments Team Lead at Hooli"):
    return {"id": mid, "threadId": tid, "date": date, "sender": ALERT_SENDER, "subject": subject,
            "snippet": "Hooli Payments Team Lead", "plaintextBody": body}


def search_capture(tuid, threads):
    return {"tool_name": SEARCH, "tool_input": {"query": "x"}, "tool_use_id": tuid,
            "captured_at": "2037-10-11T08:00:00Z", "response": {"threads": threads}}


def write(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def walk_blobs(root):
    for base, _, files in os.walk(root):
        for f in files:
            with open(os.path.join(base, f), "rb") as fh:
                yield os.path.join(base, f), fh.read()


# ---------------------------------------------------------------------------------------------
# 1. Captures are kept for a message that cannot be processed yet
# ---------------------------------------------------------------------------------------------

@unittest.skipUnless(_have("alerts"), "alerts.py is not available")
class TestCapturesKept(Env):
    def test_search_only_alert_keeps_its_capture_and_asks_for_the_thread_once(self):
        r = self.cli("run-start", "--mode", "manual")
        cap = r["capture_dir"]
        meta = {"id": "m2", "threadId": "t1", "date": "2037-10-11T08:00:00Z", "sender": ALERT_SENDER,
                "subject": "Backend Team Lead at Acme", "snippet": "see https://x.example/?otpToken=SECRETS"}
        write(os.path.join(cap, "search_threads_s1.json"), search_capture("s1", [{"id": "t1", "messages": [meta]}]))
        out = self.cli("ingest-capture")
        self.assertEqual(out["needs_body"], ["t1"])          # thread ids, for get_thread
        self.assertEqual((out["deleted"], out["kept_scrubbed"]), (0, 1))
        self.assertEqual(os.listdir(cap), ["search_threads_s1.json"])
        for path, blob in walk_blobs(cap):
            self.assertNotIn(b"otpToken", blob, path)
            self.assertNotIn(b"SECRETS", blob, path)
        conn = self.db()
        self.assertIsNone(ST.one(conn, "SELECT * FROM messages WHERE msg_id='m2' AND processed_at IS NOT NULL"))
        conn.close()
        # R4: get_thread once, then ingest-capture again: the alert is read and both captures go.
        write(os.path.join(cap, "get_thread_t1.json"),
              capture("get_thread", "t1", {"id": "t1", "messages": [alert_msg("m2", "t1", FOOTER_ALERT)]}))
        again = self.cli("ingest-capture")
        self.assertEqual(again["needs_body"], [])
        self.assertEqual(again["alerts"]["emails"], 1)
        self.assertEqual(again["kept_scrubbed"], 0)
        self.assertEqual(os.listdir(cap), [])

    def test_a_fetched_thread_without_text_is_not_asked_for_again(self):
        r = self.cli("run-start", "--mode", "manual")
        cap = r["capture_dir"]
        write(os.path.join(cap, "get_thread_t5.json"),
              capture("get_thread", "t5", {"id": "t5", "messages": [alert_msg("m5", "t5", "")]}))
        out = self.cli("ingest-capture")
        self.assertEqual(out["needs_body"], [])
        self.assertIn({"msg_id": "m5", "reason": "no text in the fetched thread"}, out["skipped"])
        self.assertEqual(out["kept_scrubbed"], 1)             # kept for a later look, scrubbed

    def test_board_alert_without_text_is_asked_for_but_recruiter_mail_never(self):
        r = self.cli("run-start", "--mode", "manual")
        cap = r["capture_dir"]
        board = {"id": "b1", "threadId": "tb", "date": "2037-10-11T07:00:00Z", "sender": "alerts@alljobs.co.il",
                 "subject": "משרות חדשות עבורך", "snippet": "ראש צוות"}
        rec = {"id": "r1", "threadId": "tr", "date": "2037-10-11T07:00:00Z", "sender": "Dana <dana@talentco.io>",
               "subject": "Team Lead opportunity", "snippet": "a role for you"}
        write(os.path.join(cap, "search_threads_b.json"), search_capture("b", [{"id": "tb", "messages": [board]}]))
        write(os.path.join(cap, "search_threads_r.json"), search_capture("r", [{"id": "tr", "messages": [rec]}]))
        out = self.cli("ingest-capture")
        self.assertEqual(out["needs_body"], ["tb"])
        self.assertEqual(out["unfetched"], 1)                 # R3 skipped it on purpose: never fetched from R4
        self.assertEqual(os.listdir(cap), ["search_threads_b.json"])
        conn = self.db()
        self.assertEqual(ST.rows(conn, "SELECT msg_id FROM messages WHERE msg_id IN ('b1','r1')"), [])
        conn.close()

    def test_classify_error_keeps_the_capture(self):
        import alerts
        r = self.cli("run-start", "--mode", "manual")
        cap = r["capture_dir"]
        write(os.path.join(cap, "get_thread_te.json"),
              capture("get_thread", "te", {"id": "te", "messages": [alert_msg("e1", "te", FOOTER_ALERT)]}))
        orig = alerts.classify

        def boom(m):
            if m.get("id") == "e1":
                raise RuntimeError("boom")
            return orig(m)
        alerts.classify = boom
        try:
            out = self.cli("ingest-capture")
        finally:
            alerts.classify = orig
        self.assertEqual(out["kept_scrubbed"], 1)
        self.assertTrue(any(s.get("msg_id") == "e1" and "classify" in s["reason"] for s in out["skipped"]))
        for path, blob in walk_blobs(cap):
            self.assertNotIn(b"otpToken", blob, path)
        self.assertEqual(self.cli("ingest-capture")["alerts"]["emails"], 1)   # the retry reads it


# ---------------------------------------------------------------------------------------------
# 2. seen-messages by message id
# ---------------------------------------------------------------------------------------------

@unittest.skipUnless(_have("alerts"), "alerts.py is not available")
class TestSeenMessages(Env):
    def test_a_new_message_in_a_processed_thread_is_unseen(self):
        r = self.cli("run-start", "--mode", "manual")
        write(os.path.join(r["capture_dir"], "get_thread_t1.json"),
              capture("get_thread", "t1", {"id": "t1", "messages": [alert_msg("m1", "t1", FOOTER_ALERT)]}))
        self.cli("ingest-capture")
        seen = lambda ids: self.cli("seen-messages", "--ids", ids)["unseen"]
        self.assertEqual(seen("t1:m1"), [])
        self.assertEqual(seen("t1:m1,t1:m2"), ["t1"])         # the 08:00 alert in the 06:00 thread
        self.assertEqual(seen("t1:m1,t2:m9,t3:m1"), ["t2"])   # a message id counts wherever it is listed
        # The older form still works: a bare id matches a message or a thread.
        self.assertEqual(seen("t1"), [])
        self.assertEqual(seen("m1"), [])
        self.assertEqual(seen("zz,t1"), ["zz"])
        self.assertEqual(seen("t1:m2,t1"), ["t1"])            # a pair beats a bare id for the same thread
        self.assertEqual(self.cli("seen-messages", "--ids", "t1:m1,t1:m2")["seen"], 0)

    def test_the_guard_allows_100_pairs(self):
        import guard as G
        pairs = ",".join("%016x:%016x" % (0x18c2a0000000 + i, 0x18c2b0000000 + i) for i in range(100))
        cmd = '/usr/bin/python3 "%s" seen-messages --ids %s' % (os.path.join(SCRIPTS, "jobscan.py"), pairs)
        reason, tokens = G._parse_bash(cmd, "manual")
        self.assertIsNone(reason)
        self.assertEqual(tokens[:2], ["seen-messages", "--ids"])


# ---------------------------------------------------------------------------------------------
# 3. Alert names
# ---------------------------------------------------------------------------------------------

@unittest.skipUnless(_have("alerts"), "alerts.py is not available")
class TestAlertName(Env):
    def test_the_name_stops_before_the_jobs_and_the_footer(self):
        import alerts
        r = alerts.parse_linkedin_alert(FOOTER_ALERT, msg_date="2037-10-11T06:00:00Z")
        self.assertEqual(r["alert_name"], "payments lead in Israel")
        self.assertEqual(r["saved_search_id"], "9000000002")
        self.assertEqual([j["title"] for j in r["jobs"]], ["Payments Team Lead", "Ledger Team Leader (Node.js.)"])
        self.assertTrue(all(j["extra"]["alert_name"] == "payments lead in Israel" for j in r["jobs"]))
        blob = json.dumps(r)
        for bad in ("intended for", "dana", "Northwind", "SECRET"):
            self.assertNotIn(bad, blob)
        glued = "Your job alert for robotics lead in IsraelManage your job alerts: https://www.linkedin.com/comm/jobs/alerts?x=1\n\n"
        self.assertEqual(alerts.parse_linkedin_alert(glued)["alert_name"], "robotics lead in Israel")

    def test_clean_alert_name(self):
        import alerts
        c = alerts.clean_alert_name
        self.assertEqual(c("Israel New jobs match your preferences. Payments Team Lead Hooli"), "Israel")
        self.assertEqual(c("  data engineer in Denver  "), "data engineer in Denver")
        self.assertIsNone(c("This email was intended for dana example (Backend Team Lead at Northwind Labs)"))
        self.assertIsNone(c("https://www.linkedin.com/comm/jobs/alerts"))
        self.assertIsNone(c("x" * 121))
        self.assertIsNone(c(""))
        self.assertIsNone(c(None))

    def _bad_postings(self):
        conn = ST.connect()
        body = ("payments lead in Israel New jobs match your preferences. Payments Team Lead Hooli "
                "View job: https://www.linkedin.com/jobs/view/4430000112/ ---- This email was intended for dana "
                "example (Backend Team Lead at Northwind Labs)")
        rows = [("li:4400000101", {"alert": body, "alert_name": body, "saved_search_id": "111"}),
                ("li:4400000102", {"alert": "payments lead in Israel", "alert_name": "payments lead in Israel",
                                   "saved_search_id": "111"}),
                ("li:4400000103", {"alert": "Israel New jobs match your preferences. Team Lead X View job: "
                                            "https://www.linkedin.com/jobs/view/4400000103/ This email was intended for "
                                            "dana example", "saved_search_id": None}),
                ("li:4400000104", {"alert_name": "Team Lead X Tel Aviv View job: https://www.linkedin.com/jobs/view/1/ "
                                                 "This email was intended for dana example", "badges": ["Top applicant"]}),
                ("li:4400000105", {"alert": "robotics lead in Israel", "alert_name": "robotics lead in Israel"})]
        for sk, ex in rows:
            conn.execute("INSERT INTO postings(source_key, job_key, source, title, extra_json) VALUES(?,?,?,?,?)",
                         (sk, "j" + sk[-3:], "linkedin_alert", "Team Lead", json.dumps(ex)))
        ST.set_meta(conn, "alerts_v22", None)
        conn.commit()
        conn.close()

    def extras(self):
        conn = ST.connect()
        try:
            return {r["source_key"]: json.loads(r["extra_json"]) for r in
                    ST.rows(conn, "SELECT source_key, extra_json FROM postings ORDER BY source_key")}
        finally:
            conn.close()

    def test_migrate_v22_cleans_body_text_names(self):
        self._bad_postings()
        ex = self.extras()                  # connect() ran _migrate_v22
        self.assertEqual((ex["li:4400000101"]["alert"], ex["li:4400000101"]["alert_name"]),
                         ("payments lead in Israel", "payments lead in Israel"))     # from its saved search
        self.assertEqual(ex["li:4400000103"]["alert"], "Israel")                     # before the header line
        self.assertEqual(ex["li:4400000104"]["alert_name"], "")                      # not derivable
        self.assertEqual(ex["li:4400000104"]["badges"], ["Top applicant"])           # nothing else changes
        self.assertEqual(ex["li:4400000105"]["alert_name"], "robotics lead in Israel")
        self.assertNotIn("intended for", json.dumps(ex))
        conn = ST.connect()
        self.assertIsNotNone(ST.get_meta(conn, "alerts_v22"))
        conn.close()
        self.assertEqual(self.extras(), ex)  # once

    def test_no_body_text_reaches_the_tracker_or_the_digest(self):
        self.finish_baseline()
        r = self.cli("run-start", "--mode", "manual")
        write(os.path.join(r["capture_dir"], "get_thread_t1.json"),
              capture("get_thread", "t1", {"id": "t1", "messages": [alert_msg("m1", "t1", FOOTER_ALERT)]}))
        self.cli("ingest-capture")
        conn = self.db()
        keys = [x["job_key"] for x in ST.rows(conn, "SELECT job_key FROM jobs WHERE passes=1")]
        conn.close()
        self.assertTrue(keys)
        for k in keys:
            self.label(k)
        texts = [self.cli("digest")["body"]]
        for d in self.cli("tracker-export")["docs"]:
            with open(d["file_path"], encoding="utf-8") as f:
                texts.append(f.read())
        for t in texts:
            for bad in ("intended for", "dana", "Northwind Labs", "otpToken", "SECRET"):
                self.assertNotIn(bad, t)


# ---------------------------------------------------------------------------------------------
# 4. Digest additions
# ---------------------------------------------------------------------------------------------

class TestDigestLines(Env):
    def test_no_ad_marker_and_age(self):
        base = {"fit": 66, "title": "Backend Team Lead", "company": "Acme", "links": []}
        self.assertIn(" · no ad", R.look_line(dict(base, flags=["no_jd"])))
        self.assertIn(" · no ad", R.look_line(dict(base, has_ad=False)))
        self.assertNotIn("no ad", R.look_line(dict(base, has_ad=True, flags=["no_jd"])))   # has_ad wins
        self.assertNotIn("no ad", R.look_line(dict(base, flags=[])))
        self.assertIn(" · no ad", R.strong_lines(dict(base, fit=80, has_ad=False))[0])
        data = {"date": dt.datetime(2037, 10, 20, 7, 30), "strong": [], "sent": None, "sources": {},
                "look": [dict(base, age_days=2, flags=["no_jd"])],
                "checked": {"count": 3, "title": "Platform Lead", "company": "Beta", "fit": 78}}
        body = R.render_digest(data)["body"]
        self.assertIn("66 · Backend Team Lead — Acme · location n/a · no ad · 2d", body)   # the daily digest has the age
        self.assertIn("Now checked: 3 you saw before — Platform Lead @ Beta, 78", body)

    def test_now_checked_line_fits_the_budget(self):
        look = [{"fit": 60 + i, "title": "T%d" % i, "company": "C", "links": []} for i in range(5)]
        strong = [{"fit": 80 + i, "title": "S%d" % i, "company": "C", "links": []} for i in range(8)]
        data = {"date": dt.datetime(2037, 10, 20, 7, 30), "strong": strong, "look": look, "sent": None, "sources": {},
                "checked": {"count": 1, "title": "X", "company": "Y", "fit": 70}, "tracker_url": "https://claude.ai/x"}
        out = R.render_digest(data)
        self.assertLessEqual(out["counts"]["lines"], 25)
        self.assertLessEqual(len(out["body"].splitlines()), 25)


    def test_now_checked_through_the_cli_reported_once(self):
        self.finish_baseline()
        post = {"source": "greenhouse", "source_key": "gh:acme:9", "company": "Acme", "title": "Backend Team Lead",
                "location": "Tel Aviv", "workplace": "hybrid", "url": "https://job-boards.greenhouse.io/acme/jobs/9",
                "posted_at": None, "description": AD}
        k = self.key("Acme", "Backend Team Lead")
        os.environ["JOBSCAN_NOW"] = "2037-10-18T05:00:00Z"
        self.cli("run-start", "--mode", "manual")
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps([post]))
        self.label(k, stack_match=1.0, domain_match=1.0)
        self.assertIn("Backend Team Lead", self.cli("digest")["body"])
        self.cli("run-finish", "--digest-sent", "1")
        os.environ["JOBSCAN_NOW"] = "2037-10-19T05:00:00Z"
        self.cli("run-start", "--mode", "manual")
        pv = [x for x in self.cli("pending-verify") if x["job_key"] == k]
        self.assertTrue(pv)
        items = [{"req": q, "req_short": "r", "verdict": "absent", "heading": "", "quote": ""} for q in pv[0]["requirements"]]
        items[0].update(verdict="confirmed", quote="First team-lead title in 2016")
        self.cli("apply-verify", "--stdin", stdin=json.dumps([{"job_key": k, "items": items}]))
        fit = self.job(k)["fit"]
        body = self.cli("digest")["body"]
        self.assertIn("Now checked: 1 you saw before — Backend Team Lead @ Acme, %s" % fit, body)
        self.cli("run-finish", "--digest-sent", "1")
        os.environ["JOBSCAN_NOW"] = "2037-10-20T05:00:00Z"
        self.cli("run-start", "--mode", "manual")
        self.assertNotIn("Now checked", self.cli("digest")["body"])     # reported once


# ---------------------------------------------------------------------------------------------
# 5-6. LinkedIn live: page counts, health, the currentJobId ad
# ---------------------------------------------------------------------------------------------


# ---------------------------------------------------------------------------------------------
# 7. An ad pasted on the tracker
# ---------------------------------------------------------------------------------------------

class TestPastedAd(Env):
    def setUp(self):
        super().setUp()
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        self.cli("ingest", "--source", "linkedin_alert", "--stdin",
                 stdin=json.dumps([li(4400000011, "Acme", "Backend Team Lead"), li(4400000012, "Beta", "Team Lead")]))
        self.k1, self.k2 = self.key("Acme", "Backend Team Lead"), self.key("Beta", "Team Lead")
        self.label(self.k1)
        self.pull = os.path.join(self.state, "runs", "r1", "pull", "status")
        os.makedirs(self.pull)

    def pull_docs(self, docs):
        for k, d in docs.items():
            write(os.path.join(self.pull, k + ".json"), d)
        return self.cli("tracker-pull", "--dir", os.path.dirname(self.pull))

    def test_an_ad_without_a_status_is_stored_once(self):
        self.assertEqual(self.job(self.k1)["has_jd"], 0)
        out = self.pull_docs({self.k1: {"ad": AD, "ad_at": "2037-10-20T06:00:00Z", "updated_at": "2037-10-20T06:00:00Z"}})
        self.assertEqual(out["ads"]["stored"], [self.k1])
        self.assertEqual((out["invalid"], out["updated"]), (0, 0))      # a valid doc; no status to store
        j = self.job(self.k1)
        self.assertEqual((j["has_jd"], j["status_manual"]), (1, None))
        jd = ST.read_jd(self.k1)
        self.assertIn("Backend Team Lead", jd)
        self.assertNotIn("SECRETAD", jd)
        if hasattr(ST, "queue_relabel"):     # Builder 3's hook: the job is labelled again this run
            self.assertIn(self.k1, [x["job_key"] for x in self.cli("pending-labels", "--limit", "40")])
        again = self.pull_docs({})
        self.assertEqual((again["ads"]["stored"], again["ads"]["unchanged"]), ([], 1))   # never imported twice

    def test_an_ad_next_to_a_status_and_a_short_paste(self):
        out = self.pull_docs({self.k1: {"status": "shortlist", "note": "", "updated_at": "2037-10-20T06:00:00Z", "ad": AD},
                              self.k2: {"ad": "see the link", "updated_at": "2037-10-20T06:00:00Z"}})
        self.assertEqual(out["ads"]["stored"], [self.k1])
        self.assertEqual(out["ads"]["too_short"], 1)
        self.assertEqual(self.job(self.k1)["status_manual"], "shortlist")
        self.assertEqual(self.job(self.k2)["has_jd"], 0)


# ---------------------------------------------------------------------------------------------
# SKILL.md: R7b holds the tracker pull, R10 the export
# ---------------------------------------------------------------------------------------------

class TestSkillSteps(unittest.TestCase):
    def test_tracker_pull_comes_before_labels(self):
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as f:
            src = f.read()
        r6, r7, r8, r10, r11 = (src.index(h) for h in ("**R6 · Ledger", "**R7 ·", "**R8 ·", "**R10 ·", "**R11 ·"))
        self.assertLess(r6, r7)
        self.assertLess(r7, r8)
        self.assertIn("tracker-pull", src[r7:r8])
        self.assertNotIn("tracker-pull", src[r10:r11])
        self.assertIn("tracker-export", src[r10:r11])
        self.assertIn("seen-messages --ids <threadId:messageId", src)
        self.assertIn("needs_body", src[src.index("**R4 ·"):src.index("**R5 ·")])

    def test_no_linkedin_page_reads_and_no_owner_paths(self):
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as f:
            src = f.read()
        for gone in ("claude-in-chrome", "li-check", "linkedin_live", "navigate", "/" "Users/", "Library/"):
            self.assertNotIn(gone, src)
        self.assertIn('exec python3 "$d/scripts/guard.py"', src)
        self.assertIn("--config-dir", src)


# ---------------------------------------------------------------------------------------------
# 8. The page
# ---------------------------------------------------------------------------------------------

class TestTrackerPage(unittest.TestCase):
    PAGE = os.path.join(SKILL, "page", "tracker.html")

    def run_page(self, runs, status, check):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        from test_guard import PAGE_SHIM
        shim = PAGE_SHIM.replace("doc: () => ({ set: async () => {} })",
                                 "doc: (p) => ({ set: async (b) => { WRITES.push([p, JSON.parse(JSON.stringify(b))]); } })")
        self.assertNotEqual(shim, PAGE_SHIM)
        with open(self.PAGE, encoding="utf-8") as f:
            src = f.read()
        script = src[src.index("<script>") + len("<script>"):src.rindex("</script>")]
        js = "const WRITES = [];\n" + shim.replace("__DATA__", json.dumps({"runs": runs, "status": status})) + script + check
        proc = subprocess.run([node, "-e", js], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        return json.loads(proc.stdout.decode().strip().splitlines()[-1])

    def test_the_stale_notice_follows_the_run_docs_schedule(self):
        # The page knows no time zone or work week of its own: the newest run doc's `schedule` sets
        # both. A run 3 days old with a schedule of every day is stale; an unknown zone falls back
        # to the browser's and the page still renders.
        old = (dt.datetime.utcnow() - dt.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        check = r"""
setTimeout(() => {
  console.log(JSON.stringify({ stale: reg.stale.hidden === false && reg.stale.textContent.startsWith("No scan since"),
                               meta: reg.meta.textContent.startsWith("Last scan ") }));
}, 30);
"""
        every = {"tz": "Pacific/Auckland", "work_days": ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], "time": "06:00"}
        for sched in (every, dict(every, tz="Not/AZone"), None):
            doc = {"id": "r1-1", "seq": 1, "created_at": old, "baseline": False, "jobs": [], "closed": [], "health": {}}
            if sched:
                doc["schedule"] = sched
            out = self.run_page([doc], [], check)
            self.assertEqual(out["meta"], True, sched)
            if sched:
                self.assertEqual(out["stale"], True, sched)

    def test_fields_render_and_the_paste_box_writes_the_status_doc(self):
        now = time.time() * 1000
        ago = lambda n: dt.datetime.utcfromtimestamp((now - n * 864e5) / 1000).strftime("%Y-%m-%dT%H:%M:%SZ")
        jobs = [
            {"job_key": "a1", "title": "Backend Team Lead", "company": "A", "bucket": "look", "fit": 72, "flags": [],
             "checked": False, "has_ad": True, "first_seen": ago(1)},
            {"job_key": "a2", "title": "Platform Team Lead", "company": "B", "bucket": "look", "fit": 64, "flags": [],
             "checked": True, "has_ad": True, "first_seen": ago(1),
             "prep": {"cv": "/home/x/cvs/b_platform_cv.pdf",
                      "urls": ["https://claude.ai/artifact/abc", "http://claude.ai/artifact/x", "https://evil.example/y",
                               "javascript:alert(1)"]}},
            {"job_key": "a3", "title": "Team Lead", "company": "C", "bucket": "look", "fit": 70, "flags": ["no_jd"],
             "checked": False, "has_ad": False, "first_seen": ago(1)},
            {"job_key": "a4", "title": "Old Team Lead", "company": "D", "bucket": "strong", "fit": 80, "flags": ["no_jd"],
             "first_seen": ago(1)},                                  # an older row: no has_ad, the flag decides
            {"job_key": "a5", "title": "Sent Lead", "company": "E", "bucket": "look", "fit": 66, "flags": ["sent"],
             "sent_at": ago(20), "app_status": "applied", "last_mail_at": ago(12.2), "interview_mails": 2, "has_ad": True},
            {"job_key": "app_ffffffffffffffff", "title": "(role not stated)", "company": "F", "fit": None, "flags": ["sent"],
             "sent_at": ago(9), "app_status": "applied", "days_since_mail": 5, "interview_mails": 1},
        ]
        runs = [{"id": "r1-1", "seq": 1, "created_at": ago(0.1), "baseline": False, "jobs": jobs, "closed": [], "health": {}}]
        status = [{"id": "a4", "status": "shortlist", "note": "keep", "updated_at": ago(1)}]
        check = r"""
setTimeout(async () => {
  const out = {};
  const rows = () => reg.list.childNodes.filter((a) => a.attrs && a.attrs["data-key"]);
  const byKey = (k) => rows().find((a) => a.attrs["data-key"] === k);
  const tab = (v) => reg.tabs.childNodes.find((b) => b.id === "tab-" + v).on.click[0]();
  out.newKeys = rows().map((a) => a.attrs["data-key"]);
  out.chips = Object.fromEntries(rows().map((a) => [a.attrs["data-key"], cls(a, "chip").map((c) => c.textContent)]));
  out.prep = cls(byKey("a2"), "prep").map((p) => p.textContent)[0] || null;
  out.prepLinks = all(byKey("a2"), (x) => x.tagName === "a" && cls(x, "x").length === 0 && x.textContent.startsWith("Prep")).map((x) => x.attrs.href);
  out.adBoxes = rows().filter((a) => all(a, (x) => x.id === "ad-" + a.attrs["data-key"]).length).map((a) => a.attrs["data-key"]);
  // Paste an ad on a3 (no status doc yet), then mark it shortlisted: the ad rides along.
  const ta = all(byKey("a3"), (x) => x.id === "ad-a3")[0];
  ta.on.input[0]({ target: { value: "  Requirements:\r\n- lead a team  " } });
  all(byKey("a3"), (x) => x.id === "ad-save-a3")[0].on.click[0]();
  await new Promise((r) => setTimeout(r, 20));
  out.summary = all(byKey("a3"), (x) => x.tagName === "summary").map((s) => s.textContent);
  all(byKey("a3"), (x) => x.id === "st-shortlist-a3")[0].on.click[0]();
  await new Promise((r) => setTimeout(r, 20));
  tab("shortlist");
  out.shortKeys = rows().map((a) => a.attrs["data-key"]);
  // a4 already has a status and a note: the pasted ad keeps both.
  const ta4 = all(byKey("a4"), (x) => x.id === "ad-a4")[0];
  ta4.on.input[0]({ target: { value: "x".repeat(25000) } });
  all(byKey("a4"), (x) => x.id === "ad-save-a4")[0].on.click[0]();
  await new Promise((r) => setTimeout(r, 20));
  tab("sent");
  out.sent = Object.fromEntries(rows().map((a) => [a.attrs["data-key"], cls(a, "sent").map((s) => s.textContent)[0]]));
  out.sentAdBoxes = rows().filter((a) => all(a, (x) => x.id === "ad-" + a.attrs["data-key"]).length).length;
  out.writes = WRITES.map(([p, b]) => [p, Object.assign({}, b, { updated_at: typeof b.updated_at, ad_at: typeof b.ad_at,
    ad: typeof b.ad === "string" ? (b.ad.length > 100 ? "len:" + b.ad.length : b.ad) : null })]);
  out.html = JSON.stringify(reg.list).includes("<");
  console.log(JSON.stringify(out));
}, 200);
"""
        got = self.run_page(runs, status, check)
        self.assertEqual(got["newKeys"], ["a2", "a1", "a3"])            # look: checked first (64), then by fit
        self.assertIn("No job ad", got["chips"]["a3"])
        self.assertNotIn("No job ad", got["chips"]["a1"])
        self.assertEqual(got["prep"], "Prepb_platform_cv.pdfPrep page ↗")   # basename only, one safe link
        self.assertEqual(got["prepLinks"], ["https://claude.ai/artifact/abc"])
        self.assertEqual(got["adBoxes"], ["a3"])                         # only a job without an ad
        self.assertEqual(got["summary"][-1], "Ad pasted · the next scan reads it")
        self.assertEqual(got["shortKeys"], ["a4", "a3"])
        w = got["writes"]
        self.assertEqual(w[0], ["status/a3", {"updated_at": "string", "ad": "Requirements:\n- lead a team",
                                              "ad_at": "string"}])        # no status: a doc may hold only an ad
        self.assertEqual(w[1], ["status/a3", {"status": "shortlist", "note": "", "updated_at": "string",
                                              "ad": "Requirements:\n- lead a team", "ad_at": "string"}])
        self.assertEqual(w[2], ["status/a4", {"status": "shortlist", "note": "keep", "updated_at": "string",
                                              "ad": "len:20000", "ad_at": "string"}])
        self.assertIn("No mail since · 12 d", got["sent"]["a5"])
        self.assertIn("2 interview mails", got["sent"]["a5"])
        self.assertIn("No mail since · 5 d", got["sent"]["app_ffffffffffffffff"])
        self.assertIn("1 interview mail", got["sent"]["app_ffffffffffffffff"])
        for text in got["sent"].values():
            self.assertNotIn("no reply", text.lower())
        self.assertEqual(got["sentAdBoxes"], 0)
        self.assertFalse(got["html"])

    def test_page_without_the_new_fields_is_unchanged(self):
        now = time.time() * 1000
        ago = lambda n: dt.datetime.utcfromtimestamp((now - n * 864e5) / 1000).strftime("%Y-%m-%dT%H:%M:%SZ")
        jobs = [{"job_key": "o1", "title": "Team Lead", "company": "A", "bucket": "look", "fit": 70, "flags": [],
                 "first_seen": ago(1)},
                {"job_key": "o2", "title": "Team Lead 2", "company": "B", "bucket": "look", "fit": 65, "flags": [],
                 "first_seen": ago(1)}]
        runs = [{"id": "r1-1", "seq": 1, "created_at": ago(0.1), "baseline": False, "jobs": jobs, "closed": [], "health": {}}]
        check = r"""
setTimeout(() => {
  const rows = reg.list.childNodes.filter((a) => a.attrs && a.attrs["data-key"]);
  console.log(JSON.stringify({ keys: rows.map((a) => a.attrs["data-key"]),
    boxes: rows.map((a) => all(a, (x) => x.id === "ad-" + a.attrs["data-key"]).length),
    prep: rows.map((a) => cls(a, "prep").length) }));
}, 200);
"""
        got = self.run_page(runs, [], check)
        self.assertEqual(got, {"keys": ["o1", "o2"], "boxes": [0, 0], "prep": [0, 0]})

    def test_vb_application_rows_carry_no_job_ad_chip(self):
        # store.app_row sends checked: false, has_ad: false (an application with no job has no ad to
        # paste): the page shows neither the "No job ad" chip nor the paste box on it.
        now = time.time() * 1000
        ago = lambda n: dt.datetime.utcfromtimestamp((now - n * 864e5) / 1000).strftime("%Y-%m-%dT%H:%M:%SZ")
        jobs = [{"job_key": "app_eeeeeeeeeeeeeeee", "title": "(role not stated)", "company": "F", "fit": None,
                 "bucket": None, "flags": ["sent"], "sent_at": ago(9), "app_status": "applied",
                 "checked": False, "has_ad": False, "last_mail_at": ago(3), "interview_mails": 0},
                {"job_key": "j1", "title": "Team Lead", "company": "G", "bucket": "look", "fit": 70, "flags": ["sent"],
                 "sent_at": ago(9), "app_status": "applied", "checked": False, "has_ad": False}]
        runs = [{"id": "r1-1", "seq": 1, "created_at": ago(0.1), "baseline": False, "jobs": jobs, "closed": [], "health": {}}]
        check = r"""
setTimeout(() => {
  reg.tabs.childNodes.find((b) => b.id === "tab-sent").on.click[0]();
  const rows = reg.list.childNodes.filter((a) => a.attrs && a.attrs["data-key"]);
  console.log(JSON.stringify(Object.fromEntries(rows.map((a) => [a.attrs["data-key"],
    { chips: cls(a, "chip").map((c) => c.textContent),
      box: all(a, (x) => x.id === "ad-" + a.attrs["data-key"]).length }]))));
}, 200);
"""
        got = self.run_page(runs, [], check)
        self.assertNotIn("No job ad", got["app_eeeeeeeeeeeeeeee"]["chips"])
        self.assertEqual(got["app_eeeeeeeeeeeeeeee"]["box"], 0)
        self.assertIn("No job ad", got["j1"]["chips"])          # a job row without an ad still says so


if __name__ == "__main__":
    unittest.main(verbosity=2)
