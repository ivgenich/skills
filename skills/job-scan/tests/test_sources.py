"""Offline tests for B1 sources: scripts/feeds.py, scripts/alerts.py, config/{watchlist,searches}.json.

Run from the skill dir:  python3 -m unittest tests.test_sources -v
Nothing here touches the network: HTTP is mocked; the one "unreachable host"
test points at an RFC 2606 .invalid name and also works offline.
CONTRACT v1.2 (substitute dates) and v1.3 ("Already sent": application
confirmations, ATS/interview/rejection mail, the interviews query) are covered
at the end, against tests/fixtures/apps_messages.json.
"""
from __future__ import annotations

import datetime as dt
import email.message
import io
import json
import re
import sys
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SKILL_DIR = Path(__file__).resolve().parent.parent
FIX = SKILL_DIR / "tests" / "fixtures"
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import alerts  # noqa: E402
import feeds  # noqa: E402

TOKEN_STRINGS = ("otpToken", "midToken", "midSig", "trk", "lipi", "REDACTED_OTP", "MIDTOKEN", "trackingId")
POSTING_KEYS = {"source", "source_key", "company", "title", "location", "workplace", "url",
                "posted_at", "description", "li_job_id", "apply_url", "extra"}


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class FakeResp:
    def __init__(self, body, status=200, ctype="application/json; charset=utf-8"):
        self._b = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status
        self.headers = email.message.Message()
        self.headers["Content-Type"] = ctype

    def read(self, n=-1):
        return self._b

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(url, code, body=""):
    hdrs = email.message.Message()
    hdrs["Content-Type"] = "application/json"
    return urllib.error.HTTPError(url, code, "err", hdrs, io.BytesIO(body.encode("utf-8")))


class Router:
    """Fake urlopen: maps a URL substring to a response, an HTTP status or an exception."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.calls.append(url)
        for key, val in self.routes:
            if key in url:
                if isinstance(val, Exception):
                    raise val
                if isinstance(val, int):
                    raise http_error(url, val, '{"status":%d,"message":"Account uid or token are not valid"}' % val)
                body, ctype = val if isinstance(val, tuple) else (val, "application/json; charset=utf-8")
                return FakeResp(body, 200, ctype)
        raise urllib.error.URLError("no route for %s" % url)


class GapZero(unittest.TestCase):
    def setUp(self):
        self._gap = feeds.HOST_GAP_S
        feeds.HOST_GAP_S = 0

    def tearDown(self):
        feeds.HOST_GAP_S = self._gap


# =============================================================== LinkedIn alerts

class TestLinkedInAlerts(unittest.TestCase):
    def setUp(self):
        self.t1 = load("linkedin_alert_1.json")
        self.t2 = load("linkedin_alert_2.json")

    def test_thread_parsing_dict_string_and_capture_wrapper(self):
        for obj in (self.t1, json.dumps(self.t1),
                    {"tool_name": "mcp__claude_ai_Gmail__get_thread", "tool_input": {"threadId": "x"},
                     "response": json.dumps(self.t1)},
                    {"tool_name": "mcp__claude_ai_Gmail__get_thread", "tool_input": {}, "response": self.t1},
                    [{"type": "text", "text": json.dumps(self.t1)}]):
            msgs = alerts.parse_gmail_thread(obj)
            self.assertEqual(len(msgs), 1)
            m = msgs[0]
            # "labels" only when the source has labelIds (SENT marks the user's own message)
            self.assertEqual(set(m) - {"labels"}, {"id", "thread_id", "sender", "subject", "date", "snippet", "body"})
            self.assertTrue(all(isinstance(x, str) for x in m.get("labels", [])))
            self.assertEqual(m["id"], "1b31000000000001")
            self.assertEqual(m["thread_id"], "1b31000000000001")
            self.assertEqual(m["sender"], "jobalerts-noreply@linkedin.com")
            self.assertIn("View job:", m["body"])

    def test_garbage_input_never_raises(self):
        for obj in (None, "", "not json", 42, {"foo": 1}, [1, 2], {"messages": [{"nope": 1}]}):
            self.assertEqual(alerts.parse_gmail_thread(obj), [])

    def test_alert1_six_jobs_exact(self):
        msg = alerts.parse_gmail_thread(self.t1)[0]
        self.assertEqual(alerts.classify(msg), "linkedin_alert")
        r = alerts.parse_linkedin_alert(msg["body"])
        ids = [j["li_job_id"] for j in r["jobs"]]
        self.assertEqual(ids, ["4031000111", "4031000110", "4031000115", "4031000106", "4031000114", "4031000104"])
        self.assertEqual(r["alert_name"], "logistics software lead in Haifa")
        self.assertEqual(r["saved_search_id"], "9031000003")
        self.assertEqual(r["search_url"],
                         "https://www.linkedin.com/jobs/search/?keywords=logistics+software+lead"
                         "&geoId=106000001&distance=25")
        by = {j["li_job_id"]: j for j in r["jobs"]}
        j = by["4031000111"]
        self.assertEqual((j["title"], j["company"], j["location"]),
                         ("Logistics Platform Team Leader", "Nakatomi Trading", "Haifa"))
        self.assertEqual(j["extra"]["badges"], ["Fast growing", "Apply with resume & profile"])
        self.assertEqual(by["4031000110"]["extra"]["badges"], [])
        self.assertEqual(by["4031000115"]["extra"]["badges"], ["This company is actively hiring", "Apply with resume & profile"])
        self.assertEqual(by["4031000115"]["company"], "wernhamhogg")
        self.assertEqual(by["4031000104"]["extra"]["badges"], ["3 company alumni", "Apply with resume & profile"])
        self.assertEqual(by["4031000114"]["company"], "וויין | Wayne Logistics – מקבוצת גלובקס")
        self.assertEqual(by["4031000114"]["title"], "Warehouse Systems Team Leader (60418)")
        self.assertEqual(by["4031000106"]["title"], "Warehouse Systems Team Lead - Position No. 5317")
        self.assertEqual(by["4031000106"]["location"], "Haifa District, Israel")
        for j in r["jobs"]:
            self.assertEqual(set(j), POSTING_KEYS)
            self.assertEqual(j["source"], "linkedin_alert")
            self.assertEqual(j["source_key"], "li:" + j["li_job_id"])
            self.assertEqual(j["url"], "https://www.linkedin.com/jobs/view/%s/" % j["li_job_id"])
            self.assertNotIn("?", j["url"])
            self.assertEqual(j["extra"]["alert_name"], r["alert_name"])
            self.assertEqual(j["extra"]["saved_search_id"], "9031000003")

    def test_alert1_raw_body_parses_identically(self):
        raw = self.t1["messages"][0]["plaintextBody"]
        a = alerts.parse_linkedin_alert(raw)
        b = alerts.parse_linkedin_alert(alerts.parse_gmail_thread(self.t1)[0]["body"])
        self.assertEqual(a, b)

    def test_alert2_one_job(self):
        msg = alerts.parse_gmail_thread(self.t2)[0]
        r = alerts.parse_linkedin_alert(msg["body"])
        self.assertEqual([j["li_job_id"] for j in r["jobs"]], ["4031000103"])
        j = r["jobs"][0]
        self.assertEqual((j["title"], j["company"], j["location"]),
                         ("Senior Clinical Trials Manager (Diagnostics)", "Weyland Diagnostics", "Jerusalem"))
        self.assertEqual(j["extra"]["badges"], ["This company is actively hiring"])
        self.assertEqual(r["alert_name"], "storage firmware lead in Israel")
        self.assertEqual(r["saved_search_id"], "9031000001")
        self.assertEqual(r["search_url"], "https://www.linkedin.com/jobs/search/?keywords=storage+firmware+lead"
                                          "&geoId=106000002")
        self.assertEqual(j["url"], "https://www.linkedin.com/jobs/view/4031000103/")

    def test_no_token_survives_anywhere(self):
        for t in (self.t1, self.t2):
            msgs = alerts.parse_gmail_thread(t)
            out = [msgs, alerts.parse_linkedin_alert(msgs[0]["body"]),
                   alerts.parse_linkedin_alert(t["messages"][0]["plaintextBody"])]
            blob = json.dumps(out, ensure_ascii=False)
            for tok in TOKEN_STRINGS:
                self.assertNotIn(tok, blob)
            for url in re.findall(r"https://www\.linkedin\.com/jobs/view/[^\s\"]*", blob):
                self.assertRegex(url, r"^https://www\.linkedin\.com/jobs/view/\d+/$")

    def test_scrub_urls(self):
        s = alerts.scrub_urls("x https://www.linkedin.com/comm/jobs/view/1234567/?trk=a&otpToken=b&midToken=c. "
                              "y https://ex.com/a?gh_jid=5&utm_source=z&auth_token=q")
        self.assertIn("https://www.linkedin.com/comm/jobs/view/1234567/.", s)
        self.assertIn("https://ex.com/a?gh_jid=5", s)
        for tok in ("trk", "otpToken", "midToken", "utm_source", "auth_token"):
            self.assertNotIn(tok, s)

    def test_canonical_helpers(self):
        self.assertEqual(alerts.canonical_li_job_url("https://www.linkedin.com/comm/jobs/view/4031000111/?trk=x"),
                         "https://www.linkedin.com/jobs/view/4031000111/")
        self.assertEqual(alerts.canonical_li_job_url("4031000111"), "https://www.linkedin.com/jobs/view/4031000111/")
        self.assertIsNone(alerts.canonical_li_job_url("https://www.linkedin.com/feed/"))


# =============================================================== status / classify

class TestStatus(unittest.TestCase):
    def test_every_status_fixture_matches_expect(self):
        for m in load("status_emails.json"):
            with self.subTest(id=m["id"]):
                r = alerts.parse_status(m)
                if m["expect"] is None:
                    self.assertIsNone(r)
                else:
                    self.assertIsNotNone(r)
                    for k, v in m["expect"].items():
                        self.assertEqual(r[k], v, "%s.%s" % (m["id"], k))
                    self.assertEqual(r["date"], m["date"])
                    self.assertTrue(r["evidence"])
                    self.assertIn(r["status"], ("applied", "viewed", "interviewing", "rejected"))

    def test_classify(self):
        by = {m["id"]: m for m in load("status_emails.json")}
        for i in ("m01", "m02", "m03", "m04", "m05", "m06", "m07", "m08", "m09", "m10"):
            self.assertEqual(alerts.classify(by[i]), "ats_status", i)
        self.assertEqual(alerts.classify(by["m11"]), "linkedin_status")
        self.assertEqual(alerts.classify(by["m12"]), "other")
        self.assertEqual(alerts.classify(by["m13"]), "board_alert")
        self.assertEqual(alerts.classify({"sender": "Drushim <alerts@drushim.co.il>", "subject": "משרות חדשות"}), "board_alert")
        self.assertEqual(alerts.classify({"sender": "Dana <dana@wolfram-hart-staffing.example>", "subject": "Team Lead opportunity",
                                          "snippet": "Hi, I saw your profile"}), "recruiter")
        self.assertEqual(alerts.classify({"sender": "news@shop.com", "subject": "Big sale"}), "other")

    def test_doubtful_mail_is_not_rejected(self):
        cases = [
            {"sender": "no-reply@x.comeet-notifications.com", "subject": "Your Application for Team Lead at X",
             "snippet": "After carefully reviewing your application we would like to invite you to an interview."},
            {"sender": "no-reply@x.comeet-notifications.com", "subject": "Update",
             "snippet": "We will be moving forward with your application"},
            {"sender": "no-reply@x.comeet-notifications.com", "subject": "Thank you for your interest in X",
             "snippet": "You were selected for the next stage."},
        ]
        cases.append({"sender": "no-reply@x.comeet-notifications.com", "subject": "Thank you for applying for Team Lead",
                      "snippet": "Should we not move forward with your application, we will keep your CV on file."})
        for c in cases:
            r = alerts.parse_status(c)
            self.assertTrue(r is None or r["status"] != "rejected", c)

    def test_conditional_invites_are_not_interviews(self):
        ack = {"sender": "no-reply@acme.comeet-notifications.com", "subject": "Thanks for applying for Team Lead",
               "snippet": "Thank you for applying for the Team Lead position at Acme. If your profile fits, we will "
                          "invite you to an interview and we'd like to schedule a call. Our process includes a home assignment."}
        r = alerts.parse_status(ack)
        self.assertEqual((r["status"], r["company"], r["role"]), ("applied", "Acme", "Team Lead"))
        heb = {"sender": "no-reply@acme.comeet-notifications.com", "subject": "תודה על הגשת המועמדות",
               "snippet": "במידה ונמצא התאמה נשמח לתאם איתך ראיון. Thank you for applying for a position at Acme."}
        self.assertEqual(alerts.parse_status(heb)["status"], "applied")
        rej = {"sender": "no-reply@acme.comeet-notifications.com", "subject": "Your application at Acme",
               "snippet": "When we reviewed your profile, we decided to move forward with other candidates."}
        self.assertEqual(alerts.parse_status(rej)["status"], "rejected")

    def test_gmail_queries(self):
        qs = alerts.gmail_queries("2037-10-10")
        names = [q["name"] for q in qs]
        self.assertEqual(names, ["linkedin_alerts", "linkedin_status", "ats_status", "interviews",
                                 "rejections", "board_alerts", "recruiters"])
        for q in qs:
            self.assertRegex(q["q"], r"after:\d{4}/\d{2}/\d{2}")
            self.assertIn("after:2037/10/10", q["q"])
        self.assertIn("after:2037/10/09", alerts.gmail_queries("2037-10-10", overlap_days=1)[0]["q"])
        import datetime as _d

        class SinceDate(str):            # the str subclass jobscan.py passes in
            pass
        for since in (SinceDate("2037-10-10"), "2037/10/10", "2037-10-10T08:00:00+03:00",
                      _d.date(2037, 10, 10), _d.datetime(2037, 10, 10, 8, 0)):
            self.assertIn("after:2037/10/10", alerts.gmail_queries(since)[0]["q"], since)
        d = {q["name"]: q["q"] for q in qs}
        self.assertIn("from:jobalerts-noreply@linkedin.com", d["linkedin_alerts"])
        self.assertIn("from:jobs-noreply@linkedin.com", d["linkedin_status"])
        self.assertIn("comeet-notifications.com", d["ats_status"])
        for dom in ("alljobs.co.il", "drushim.co.il", "secrettelaviv.com", "jobmaster.co.il"):
            self.assertIn("from:" + dom, d["board_alerts"])
        for neg in ("-from:linkedin.com", "-from:comeet-notifications.com", "-category:promotions"):
            self.assertIn(neg, d["recruiters"])


# =============================================================== ATS parsers

class TestAtsParsers(unittest.TestCase):
    def check(self, postings, source, prefix):
        self.assertTrue(postings)
        for p in postings:
            self.assertEqual(set(p), POSTING_KEYS)
            self.assertEqual(p["source"], source)
            self.assertTrue(p["source_key"].startswith(prefix), p["source_key"])
            self.assertTrue(p["title"])
            self.assertTrue(p["company"])
            self.assertTrue(p["location"])
            self.assertRegex(p["url"], r"^https://[^?#\s]+$")
            self.assertIn(p["workplace"], ("onsite", "hybrid", "remote", "unknown"))
            self.assertIsNone(p["li_job_id"])
            self.assertLessEqual(len(p["description"]), feeds.MAX_DESC)
            self.assertNotRegex(p["description"], r"<\s*/?\s*(p|div|li|ul|span|br)\b")
            self.assertIn(p["extra"]["region"], ("in", "out", "unknown"))

    def test_greenhouse(self):
        ps, n = feeds.parse_greenhouse(load("src_greenhouse.json"), {"company": "Globex", "slug": "globex"})
        self.assertEqual(n, 3)
        self.check(ps, "greenhouse", "gh:globex:")
        em = [p for p in ps if p["title"] == "Engineering Manager"][0]
        self.assertEqual(em["url"], "https://job-boards.greenhouse.io/globex/jobs/%s" % em["source_key"].split(":")[-1])
        self.assertEqual(em["extra"]["region"], "in")
        self.assertRegex(em["posted_at"], r"^\d{4}-\d{2}-\d{2}T")
        self.assertGreater(len(em["description"]), 200)
        self.assertEqual({p["extra"]["region"] for p in ps}, {"in", "out"})

    def test_lever(self):
        ps, n = feeds.parse_lever(load("src_lever.json"), {"company": "Initech", "slug": "initech"})
        self.assertEqual(n, 3)
        self.check(ps, "lever", "lv:initech:")
        for p in ps:
            self.assertTrue(p["url"].startswith("https://jobs.lever.co/initech/"))
            self.assertEqual(p["workplace"], "hybrid")
            self.assertRegex(p["posted_at"], r"^\d{4}-\d{2}-\d{2}T.*Z$")
        self.assertEqual([p["extra"]["region"] for p in ps], ["in", "in", "out"])
        eu, _ = feeds.parse_lever(load("src_lever.json")[:1], {"company": "X", "slug": "initech", "eu": True})
        self.assertTrue(eu[0]["url"].startswith("https://jobs.lever.co/"))  # hostedUrl wins when present

    def test_ashby(self):
        ps, n = feeds.parse_ashby(load("src_ashby.json"), {"company": "Umbrella", "slug": "umbrella"})
        self.assertEqual(n, 3)
        self.check(ps, "ashby", "ab:umbrella:")
        self.assertEqual([p["extra"]["region"] for p in ps], ["in", "in", "out"])
        self.assertTrue(all(p["url"].startswith("https://jobs.ashbyhq.com/umbrella/") for p in ps))

    def test_workable(self):
        ps, n = feeds.parse_workable(load("src_workable.json"), {"company": "", "slug": "northwindtraders"})
        self.assertEqual(n, 2)
        self.check(ps, "workable", "wk:northwindtraders:")
        self.assertEqual(ps[0]["company"], "Northwind Traders")       # falls back to the account name
        self.assertEqual(ps[0]["workplace"], "remote")             # telecommuting: true
        self.assertEqual(ps[0]["location"], "Paris, Île-de-France, France")

    def test_comeet_api(self):
        board = {"company": "Contoso", "slug": "contoso", "uid": "0A.00A"}
        ps, n = feeds.parse_comeet(load("src_comeet_api.json"), board)
        self.assertEqual(n, 3)
        self.check(ps, "comeet", "cm:0A.00A:")
        live = [p for p in ps if p["source_key"] == "cm:0A.00A:1A.00A"][0]
        self.assertEqual(live["title"], "Senior Backend Engineer, Payouts")
        self.assertEqual(live["url"], "https://www.comeet.com/jobs/contoso/0A.00A/senior-backend-engineer-payouts/1A.00A")
        self.assertIn("Requirements:", live["description"])
        self.assertEqual(live["workplace"], "onsite")
        self.assertNotIn("token", json.dumps(ps).lower())

    def test_html_to_text(self):
        s = "&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;ul&gt;&lt;li&gt;5+ years&lt;/li&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;"
        self.assertEqual(feeds.html_to_text(s), "Hello & welcome\n\n- 5+ years\n- Python")
        self.assertEqual(feeds.html_to_text("<p>a   b</p>\n\n\n<div>c</div>", keep_lines=False), "a b c")
        self.assertEqual(feeds.html_to_text(None), "")

    def test_region_status_israel(self):
        cases = {"Tel Aviv-Yafo, Tel Aviv District, Israel": "in", "TLV": "in", "Herzliya": "in",
                 "IL - Ramat Gan": "in", "פתח תקווה": "in", "Chicago, IL": "out", "London": "out",
                 "Remote, US": "out", "Remote": "unknown", "Remote - EMEA": "unknown", "": "unknown"}
        for loc, want in cases.items():
            self.assertEqual(feeds.region_status([loc]), want, loc)
        self.assertEqual(feeds.region_status(["Remote"], ["IL"]), "in")
        self.assertEqual(feeds.region_status(["Remote"], ["US"]), "out")


# =============================================================== fetch_board / fetch_all

class TestFetch(GapZero):
    GH = {"company": "Globex", "ats": "greenhouse", "slug": "globex"}

    def test_greenhouse_filters_abroad_and_reports_health(self):
        r = Router([("boards-api.greenhouse.io/v1/boards/globex/jobs?content=true",
                     (FIX / "src_greenhouse.json").read_text(encoding="utf-8"))])
        with mock.patch.object(feeds.urllib.request, "urlopen", r):
            ps, h = feeds.fetch_board(self.GH)
        self.assertEqual(h["ok"], True)
        self.assertEqual(h["http"], 200)
        self.assertIsNone(h["error"])
        self.assertEqual(h["total"], 3)
        self.assertEqual(h["count"], 2)                      # Denver dropped, two Tel Aviv kept
        self.assertEqual(len(ps), 2)
        self.assertFalse(h["token_refreshed"])

    def test_unreachable_host_returns_health(self):
        board = dict(self.GH, slug="nope")
        with mock.patch.object(feeds, "GREENHOUSE_API", "https://job-scan-test.invalid/{slug}"):
            ps, h = feeds.fetch_board(board, timeout=5)
        self.assertEqual(ps, [])
        self.assertFalse(h["ok"])
        self.assertTrue(h["error"].startswith("network"), h)
        self.assertIsNone(h["http"])

    def test_mocked_network_errors(self):
        for exc in (urllib.error.URLError("down"), TimeoutError("slow"), ConnectionResetError("rst"), ValueError("x")):
            with mock.patch.object(feeds.urllib.request, "urlopen", Router([("", exc)])):
                ps, h = feeds.fetch_board(self.GH)
            self.assertEqual((ps, h["ok"]), ([], False))
            self.assertTrue(h["error"].startswith("network"), h)

    def test_http_error_and_parser_errors(self):
        with mock.patch.object(feeds.urllib.request, "urlopen", Router([("", 404)])):
            ps, h = feeds.fetch_board(self.GH)
        self.assertEqual((h["ok"], h["http"], h["error"]), (False, 404, "http 404"))
        with mock.patch.object(feeds.urllib.request, "urlopen", Router([("", ("<html>maintenance</html>", "text/html"))])):
            ps, h = feeds.fetch_board(self.GH)
        self.assertEqual((h["ok"], h["http"], h["error"]), (False, 200, "parser"))
        bad = json.dumps({"jobs": [{"weird": 1}, {"also": 2}]})
        with mock.patch.object(feeds.urllib.request, "urlopen", Router([("", bad)])):
            ps, h = feeds.fetch_board(self.GH)
        self.assertEqual((h["ok"], h["error"], ps), (False, "parser", []))
        with mock.patch.object(feeds.urllib.request, "urlopen", Router([("", json.dumps({"jobs": [], "meta": {"total": 0}}))])):
            ps, h = feeds.fetch_board(self.GH)
        self.assertEqual((h["ok"], h["count"], h["error"]), (True, 0, None))   # empty board is not a parser error
        ps, h = feeds.fetch_board({"company": "X", "ats": "taleo", "slug": "x"})
        self.assertEqual((h["ok"], h["error"]), (False, "unsupported"))

    def test_comeet_without_token_is_a_config_error_and_reads_no_page(self):
        board = {"company": "Vandelay", "ats": "comeet", "slug": "vandelay", "uid": "0B.00B", "token": None}
        r = Router([])
        with mock.patch.object(feeds.urllib.request, "urlopen", r):
            ps, h = feeds.fetch_board(board)
        self.assertEqual((ps, h["ok"], h["error"], r.calls), ([], False, "config", []))

    def test_comeet_rejected_token_never_reads_the_careers_page(self):
        board = {"company": "Vandelay", "ats": "comeet", "slug": "vandelay", "uid": "0B.00B",
                 "token": "STALE0000000000000000"}
        r = Router([("careers-api", 401)])
        with mock.patch.object(feeds.urllib.request, "urlopen", r):
            ps, h = feeds.fetch_board(board)
        self.assertEqual((ps, h["ok"]), ([], False))
        self.assertIn("token", h.get("detail", ""))
        self.assertEqual(len(r.calls), 1)
        self.assertNotIn("comeet.com/jobs", r.calls[0])

    def test_comeet_dead_page_is_health_not_exception(self):
        board = {"company": "Vandelay", "ats": "comeet", "slug": "vandelay", "uid": "0B.00B", "token": "STALE0000000000000000"}
        with mock.patch.object(feeds.urllib.request, "urlopen", Router([("careers-api", 400), ("comeet.com", 404)])):
            ps, h = feeds.fetch_board(board)
        self.assertEqual((ps, h["ok"]), ([], False))
        self.assertTrue(h["error"])

    def test_fetch_all_concurrency_and_keys(self):
        lock = threading.Lock()
        active, peak, peak_host = {}, [0], {}

        def slow_urlopen(req, timeout=None):
            host = req.host if hasattr(req, "host") else ""
            with lock:
                active[host] = active.get(host, 0) + 1
                peak_host[host] = max(peak_host.get(host, 0), active[host])
                peak[0] = max(peak[0], sum(active.values()))
            time.sleep(0.03)
            with lock:
                active[host] -= 1
            if "greenhouse" in req.full_url:
                return FakeResp(json.dumps({"jobs": []}))
            if "lever" in req.full_url:
                return FakeResp("[]")
            if "ashby" in req.full_url:
                return FakeResp(json.dumps({"jobs": []}))
            if "workable" in req.full_url:
                return FakeResp(json.dumps({"name": "x", "jobs": []}))
            return FakeResp("[]")

        boards = ([{"company": "G%d" % i, "ats": "greenhouse", "slug": "g%d" % i} for i in range(6)]
                  + [{"company": "L%d" % i, "ats": "lever", "slug": "l%d" % i} for i in range(3)]
                  + [{"company": "A%d" % i, "ats": "ashby", "slug": "a%d" % i} for i in range(3)]
                  + [{"company": "W%d" % i, "ats": "workable", "slug": "w%d" % i} for i in range(3)]
                  + [{"company": "C%d" % i, "ats": "comeet", "slug": "c%d" % i, "uid": "AA.00%d" % i,
                      "token": "T" * 20} for i in range(3)])
        with mock.patch.object(feeds.urllib.request, "urlopen", slow_urlopen):
            ps, health = feeds.fetch_all(boards)
        self.assertEqual(set(health), {b["company"] for b in boards})
        self.assertTrue(all(h["ok"] for h in health.values()), health)
        self.assertLessEqual(peak[0], 4)
        self.assertEqual(max(peak_host.values()), 1, peak_host)

    def test_canonical_urls_have_no_query(self):
        for name, fn, board in (("src_greenhouse.json", feeds.parse_greenhouse, {"company": "G", "slug": "globex"}),
                                ("src_lever.json", feeds.parse_lever, {"company": "W", "slug": "initech"}),
                                ("src_ashby.json", feeds.parse_ashby, {"company": "L", "slug": "umbrella"}),
                                ("src_workable.json", feeds.parse_workable, {"company": "H", "slug": "northwindtraders"}),
                                ("src_comeet_api.json", feeds.parse_comeet, {"company": "R", "slug": "contoso", "uid": "0A.00A"})):
            ps, _ = fn(load(name), board)
            for p in ps:
                self.assertNotIn("?", p["url"], name)
                self.assertNotIn("#", p["url"], name)


# =============================================================== config files

class TestConfig(unittest.TestCase):
    def test_watchlist(self):
        boards = feeds.load_watchlist()
        raw = json.loads((SKILL_DIR / "config.example" / "watchlist.json").read_text(encoding="utf-8"))
        self.assertRegex(raw["generated"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual({b["ats"] for b in boards},          # the sample shows one board of every kind
                         {"greenhouse", "lever", "ashby", "workable", "comeet", "workday", "smartrecruiters"})
        self.assertEqual(len({b["company"] for b in boards}), len(boards), "company names must be unique")
        keys = {"company", "ats", "slug", "uid", "token", "eu", "domain", "verified", "note"}
        for b in boards:
            self.assertTrue(keys <= set(b), b)
            self.assertIn(b["ats"], ("greenhouse", "lever", "ashby", "workable", "comeet", "workday", "smartrecruiters"))
            if b["verified"] is not None:                    # the sample's placeholders are unverified
                self.assertRegex(b["verified"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertTrue(b["slug"] and b["domain"])
            self.assertIsInstance(b["eu"], bool)
            if b["ats"] == "comeet":
                self.assertRegex(b["uid"], r"^[0-9A-F]{2}\.[0-9A-F]{3}$")
            if b["ats"] == "workday":   # v1.14: <tenant>/<wdN>/<site>, else the board fails with "config"
                self.assertIsNotNone(feeds.workday_parts(b["slug"]), b)
            if b["ats"] == "smartrecruiters":   # the company identifier
                self.assertRegex(b["slug"], feeds._SR_SLUG_RE)
            if b["ats"] in ("workday", "smartrecruiters"):
                self.assertEqual((b["uid"], b["token"], b["eu"]), (None, None, False), b)
        for u in raw["unsupported"]:
            self.assertEqual(set(u), {"company", "ats_seen", "note"})
        for b in boards:
            self.assertNotIn(b["company"].lower(), {u["company"].lower() for u in raw["unsupported"]})


# =============================================================== v1.2 substitute dates

class TestDates(unittest.TestCase):
    def test_alert_jobs_carry_the_email_date(self):
        for name in ("linkedin_alert_1.json", "linkedin_alert_2.json"):
            msg = alerts.parse_gmail_thread(load(name))[0]
            self.assertEqual(msg["date"], load(name)["messages"][0]["date"])     # the thread path keeps it
            for r in (alerts.parse_linkedin_alert(msg["body"], msg["date"]),
                      alerts.parse_linkedin_alert(msg["body"], msg_date=msg["date"]),
                      alerts.parse_linkedin_alert(msg)):                         # a msg dict dates itself
                self.assertTrue(r["jobs"], name)
                for j in r["jobs"]:
                    self.assertEqual(set(j), POSTING_KEYS)
                    self.assertEqual(j["posted_at"], msg["date"])
                    self.assertEqual(j["extra"]["date_source"], "alert_email")
        bare = alerts.parse_linkedin_alert(alerts.parse_gmail_thread(load("linkedin_alert_1.json"))[0]["body"])
        for j in bare["jobs"]:                                                    # no date given: none guessed
            self.assertIsNone(j["posted_at"])
            self.assertNotIn("date_source", j["extra"])

    def test_message_dates_become_iso(self):
        raw = load("linkedin_alert_1.json")["messages"][0]["plaintextBody"]
        rfc = {"id": "r1", "threadId": "r1", "sender": "jobalerts-noreply@linkedin.com", "subject": "x",
               "payload": {"headers": [{"name": "Date", "value": "Tue, 11 Mar 2031 09:42:10 +0200"}]},
               "plaintextBody": raw}
        msg = alerts.parse_gmail_thread({"id": "r1", "messages": [rfc]})[0]
        self.assertEqual(msg["date"], "2031-03-11T07:42:10Z")
        r = alerts.parse_linkedin_alert(raw, "Tue, 11 Mar 2031 09:42:10 +0200")
        self.assertEqual({j["posted_at"] for j in r["jobs"]}, {"2031-03-11T07:42:10Z"})
        ms = alerts.parse_gmail_thread({"id": "r2", "messages": [{"id": "r2", "subject": "s",
                                                                  "internalDate": "1930900000000"}]})[0]
        self.assertRegex(ms["date"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertIsNone(alerts.parse_linkedin_alert(raw, "not a date")["jobs"][0]["posted_at"])

    def test_ats_postings_record_date_source(self):
        for name, fn, board, want in (
                ("src_greenhouse.json", feeds.parse_greenhouse, {"company": "G", "slug": "globex"}, "published"),
                ("src_lever.json", feeds.parse_lever, {"company": "W", "slug": "initech"}, "published"),
                ("src_ashby.json", feeds.parse_ashby, {"company": "L", "slug": "umbrella"}, "published"),
                ("src_workable.json", feeds.parse_workable, {"company": "H", "slug": "northwindtraders"}, "published"),
                ("src_comeet_api.json", feeds.parse_comeet,
                 {"company": "R", "slug": "contoso", "uid": "0A.00A"}, "updated")):
            ps, _ = fn(load(name), board)
            self.assertTrue(ps, name)
            for p in ps:
                self.assertRegex(p["posted_at"] or "", r"^\d{4}-\d{2}-\d{2}", name)
                self.assertEqual(p["extra"]["date_source"], want, name)

    def test_comeet_dates(self):
        board = {"company": "R", "slug": "contoso", "uid": "0A.00A"}
        raw = load("src_comeet_api.json")
        upd = {r["uid"]: r["time_updated"] for r in raw}
        ps, _ = feeds.parse_comeet(raw, board)
        for p in ps:                       # the careers API has no creation date: time_updated it is
            self.assertEqual(p["posted_at"], upd[p["source_key"].split(":")[-1]])
            self.assertEqual(p["extra"]["date_source"], "updated")
        ps, _ = feeds.parse_comeet([dict(r, time_created="2031-03-01T10:00:00Z") for r in raw], board)
        self.assertEqual({(p["posted_at"], p["extra"]["date_source"]) for p in ps},
                         {("2031-03-01T10:00:00Z", "published")})
        ps, _ = feeds.parse_comeet([{k: v for k, v in raw[0].items() if k != "time_updated"}], board)
        self.assertIsNone(ps[0]["posted_at"])
        self.assertNotIn("date_source", ps[0]["extra"])

    def test_greenhouse_without_first_published_uses_updated_at(self):
        data = load("src_greenhouse.json")
        for j in data["jobs"]:
            j.pop("first_published", None)
        ps, _ = feeds.parse_greenhouse(data, {"company": "G", "slug": "globex"})
        upd = {str(j["id"]): j["updated_at"] for j in data["jobs"]}
        for p in ps:
            self.assertEqual(p["posted_at"], upd[p["source_key"].split(":")[-1]])
            self.assertEqual(p["extra"]["date_source"], "updated")


# =============================================================== v1.3 "Already sent"

SENT_MAIL_TERMS = {"in:sent", "is:sent", "label:sent", "in:anywhere", "from:me", "from:candidate@inbox.test"}


def thread_msg(m):
    """A fixture message as parse_gmail_thread returns it from a get_thread response."""
    raw = {"id": m["id"], "threadId": m.get("thread_id") or m["id"], "date": m["date"], "sender": m["sender"],
           "subject": m["subject"], "snippet": m.get("snippet", ""), "plaintextBody": m.get("body", "")}
    return alerts.parse_gmail_thread({"id": m["id"], "messages": [raw]})[0]


class TestApplications(unittest.TestCase):
    APP_KEYS = {"kind", "company", "role", "li_job_id", "location", "date", "status", "evidence"}

    def setUp(self):
        self.apps = {m["id"]: m for m in load("apps_messages.json")}

    def test_every_apps_fixture_matches_expect(self):
        self.assertEqual(len(self.apps), 7)
        for m in self.apps.values():
            exp = m["expect"]
            for via, msg in (("raw", m), ("thread", thread_msg(m))):
                with self.subTest(id=m["id"], via=via):
                    kind, app, st = alerts.classify(msg), alerts.parse_application(msg), alerts.parse_status(msg)
                    if exp["kind"] == "application_sent":
                        self.assertEqual(kind, "application_sent")
                        self.assertEqual(set(app), self.APP_KEYS)
                        self.assertEqual(app["kind"], "application_sent")
                        for k in ("company", "role", "li_job_id", "status", "date"):
                            self.assertEqual(app[k], exp[k], k)
                        self.assertTrue(app["evidence"])
                        # parse_status answers the same mail the same way, so one status path also works
                        self.assertEqual((st["company"], st["role"], st["status"], st["date"], st["li_job_id"]),
                                         (app["company"], app["role"], "applied", app["date"], app["li_job_id"]))
                    elif exp["kind"] == "status":
                        self.assertIn(kind, ("ats_status", "linkedin_status"))
                        self.assertIsNone(app)
                        for k in ("company", "role", "status"):
                            self.assertEqual(st[k], exp[k], k)
                        self.assertEqual(st["date"], m["date"])
                        self.assertTrue(st["evidence"])
                    else:
                        self.assertEqual(exp["kind"], "not_status")
                        self.assertNotIn(kind, ("application_sent", "ats_status", "linkedin_status"))
                        self.assertIsNone(app)
                        self.assertIsNone(st)

    def test_first_block_location(self):
        app = alerts.parse_application(self.apps["a01"])
        self.assertEqual(app["location"], "Haifa District, Israel")
        self.assertEqual(alerts.parse_application(self.apps["a02"])["location"], "")

    def test_similar_jobs_are_never_applications(self):
        m = self.apps["a01"]
        self.assertIs(m["expect"]["similar_jobs_are_applications"], False)
        for msg in (m, thread_msg(m)):
            app = alerts.parse_application(msg)
            st = alerts.parse_status(msg)
            for r in (app, st):
                self.assertNotIn(r["company"], ("Initrode", "Prestige Worldwide"))
                self.assertNotIn(r["role"], ("Robotics Squad Lead", "R&D Lead, Picking Systems"))
                self.assertNotIn(r["li_job_id"], ("4031000201", "4031000298"))
            blob = json.dumps([app, st], ensure_ascii=False)
            for s in ("4031000201", "4031000298", "Robotics Squad Lead", "R&D Lead, Picking Systems", "Initrode",
                      "Prestige"):
                self.assertNotIn(s, blob)
        # The applied block unreadable: its job id stays, and a later (suggested) block is never taken.
        lines = "Manager, Inventory Robotics Software\nBluth & Sons R&D Lab\nHaifa District, Israel\n"
        self.assertIn(lines, m["body"])
        app = alerts.parse_application(dict(m, body=m["body"].replace(lines, "")))
        self.assertEqual((app["company"], app["role"], app["li_job_id"], app["date"]),
                         ("Bluth & Sons R&D Lab", None, "4031000205", "2031-03-03"))
        # Only suggestions in the body (no applied block): company-level, still no suggested job.
        cut = m["body"].index("View similar jobs")
        app = alerts.parse_application(dict(m, body="Your application was sent to Bluth & Sons R&D Lab\n\n"
                                                    + m["body"][cut:]))
        self.assertEqual((app["company"], app["role"], app["li_job_id"]), ("Bluth & Sons R&D Lab", None, None))
        self.assertEqual(app["date"], "2031-03-03")                        # dated by the email

    def test_dates(self):
        base = self.apps["a01"]
        for txt, want in (("Applied on Feb 5, 2031", "2031-02-05"), ("Applied on 5 September 2031", "2031-09-05"),
                          ("Applied on Sept 5, 2031", "2031-09-05")):
            msg = dict(base, body=base["body"].replace("Applied on March 3, 2031", txt))
            self.assertEqual(alerts.parse_application(msg)["date"], want, txt)
        late = dict(base, body=base["body"].replace("Applied on March 3, 2031", ""), date="2031-03-05T22:30:00Z")
        local = "2031-03-06" if alerts._local_tz() is not dt.timezone.utc else "2031-03-05"
        self.assertEqual(alerts.parse_application(late)["date"], local)      # the local (Asia/Jerusalem) day
        empty = dict(base, body="")
        self.assertEqual(alerts.parse_application(empty)["date"], "2031-03-03")

    def test_only_linkedin_confirmations_are_applications(self):
        a01 = self.apps["a01"]
        for sender in ("jobs-noreply@linkedin.com", "Dana via LinkedIn <jobs-noreply@linkedin.com>"):
            self.assertEqual(alerts.classify(dict(a01, sender=sender)), "application_sent")
        for other in (dict(a01, sender="someone@phish.example"), dict(a01, subject="Your application was viewed by Globex"),
                      {"sender": "no-reply@us.greenhouse-mail.io", "subject": "Thank you for applying to Acme"},
                      None, "text", {}):
            self.assertIsNone(alerts.parse_application(other))
        self.assertEqual(alerts.classify(dict(a01, subject="Your application was viewed by Globex")), "linkedin_status")

    def test_no_tokens_links_or_names_in_outputs(self):
        outs, parsed = [], []
        for m in self.apps.values():
            tm = thread_msg(m)
            outs.append(tm)                     # the message itself: sign-in tokens are gone from its body
            for msg in (m, tm):
                res = [alerts.parse_application(msg), alerts.parse_status(msg)]
                parsed.append(res)
                outs.append([alerts.classify(msg)] + res)
        blob = json.dumps(outs, ensure_ascii=False)
        for tok in TOKEN_STRINGS + ("trkEmail", "MIDSIG", "LIPI", "refId", "otp"):
            self.assertNotIn(tok, blob)
        pblob = json.dumps(parsed, ensure_ascii=False)
        for bad in ("http", "linkedin.com", "link removed", "name removed", "names removed", "Google Meet",
                    "Interviewers", "dana", "Dana", "availability now"):
            self.assertNotIn(bad, pblob)


class TestStatusV13(unittest.TestCase):
    def st(self, sender, subject, snippet="", body=""):
        return alerts.parse_status({"id": "x", "date": "2037-10-10T08:00:00Z", "sender": sender,
                                    "subject": subject, "snippet": snippet, "body": body})

    def check(self, cases):
        for sender, subject, snippet, want in cases:
            with self.subTest(subject=subject):
                r = self.st(sender, subject, snippet)
                self.assertIsNotNone(r)
                self.assertEqual((r["status"], r["company"], r["role"]), want)
                self.assertTrue(r["evidence"])
                self.assertEqual(r["date"], "2037-10-10T08:00:00Z")

    def test_ats_confirmations(self):
        self.check([
            ("no-reply@us.greenhouse-mail.io", "Thank you for applying to Acme",
             "Hi, Thank you for your interest in Acme! We wanted to let you know we received your application "
             "for Engineering Manager, and we are delighted that you would consider joining our team.",
             ("applied", "Acme", "Engineering Manager")),
            ("no-reply@hire.lever.co", "Thank you for your application to Acme",
             "Thank you for applying for the Staff Engineer position at Acme. We will review it.",
             ("applied", "Acme", "Staff Engineer")),
            ("no-reply@ashbyhq.com", "Thanks for applying to Acme!",
             "Thank you for applying to the Platform Team Lead role at Acme.", ("applied", "Acme", "Platform Team Lead")),
            ("noreply@candidates.workablemail.com", "Your application for Engineering Manager at Acme",
             "Thanks for applying to Acme. Your application has been received.",
             ("applied", "Acme", "Engineering Manager")),
            ("noreply@smartrecruiters.com", "Thank you for applying for Backend Team Lead at Acme",
             "We have received your application.", ("applied", "Acme", "Backend Team Lead")),
            ("lacuna@myworkday.com", "Thank you for applying!",
             "Thank you for applying to the JR1000777 Memory Mapping Engineer position. We will review it.",
             ("applied", "Lacuna", "Memory Mapping Engineer")),
            ("noreply@fa.em2.oraclecloud.com", "Thank you for applying for the Senior Software Engineer position",
             "Thank you for your interest in Oracle. We received your application for Senior Software Engineer.",
             ("applied", "Oracle", "Senior Software Engineer")),
            ("careers@acme.io", "Application received - Team Lead",
             "We have received your application for the Team Lead position at Acme.", ("applied", "Acme", "Team Lead")),
            ("no-reply@ashbyhq.com", "Thanks for applying to Acme!",
             "Thank you for applying to the Payroll Platform Squad Lead role at Acme.",
             ("applied", "Acme", "Payroll Platform Squad Lead")),
        ])

    def test_generic_rejections(self):
        self.check([
            ("talent@acme.io", "Update on your application",
             "Thank you for your interest in the Team Lead role. After careful consideration, we have decided "
             "not to move forward with your candidacy.", ("rejected", "Acme", "Team Lead")),
            ("no-reply@us.greenhouse-mail.io", "Thank you for applying to Acme",
             "Unfortunately, we have chosen to move forward with other candidates.", ("rejected", "Acme", None)),
            ("no-reply@us.greenhouse-mail.io", "Your application to Acme",
             "Unfortunately, we've selected another candidate for this role.", ("rejected", "Acme", None)),
        ])

    def test_doubtful_mail_is_never_a_rejection(self):
        for snippet in ("Thank you for applying. If we decide not to move forward, we will let you know.",
                        "Thank you for applying. We are also interviewing other candidates this month.",
                        "Thank you for applying. We hope to move forward with your application soon."):
            r = self.st("no-reply@us.greenhouse-mail.io", "Thank you for applying to Acme", snippet)
            self.assertEqual((r["status"], r["company"]), ("applied", "Acme"), snippet)

    def test_interview_mail(self):
        self.check([
            ("dana.cohen@acme.io", "Interview for the Team Lead position",
             "Hi, I'd like to invite you to an interview with Dana Cohen - our VP R&D. Pick a slot: "
             "https://calendly.com/dana-cohen/30min", ("interviewing", "Acme", "Team Lead")),
            ("scheduler@acme.io", "Your interview with Dana Cohen", "See you on Monday.",
             ("interviewing", "Acme", None)),
            ("scheduler@comeet-notifications.com", "Your phone interview with Virtucon",
             "Sent by Spark Hire Recruit on behalf of Virtucon Interview with Recruiter – Monday",
             ("interviewing", "Virtucon", None)),
            ("recruiter@soylent.example", "Your phone interview with Soylent Nutrition", "", ("interviewing", "Soylent Nutrition", None)),
        ])
        for sender, subject in (("dana.cohen@acme.io", "Interview for the Team Lead position"),
                                ("scheduler@acme.io", "Your interview with Dana Cohen")):
            blob = json.dumps(self.st(sender, subject, "https://calendly.com/dana-cohen/30min Dana Cohen"))
            for bad in ("Dana", "Cohen", "calendly", "http"):
                self.assertNotIn(bad, blob)

    def test_not_company_mail_and_not_status(self):
        cases = [
            ("dana.recruiter@outlook.com", "Interview", "Hi, are you free for an interview tomorrow?"),
            ("someone@outlook.com", "Thank you for applying", "Thank you for applying. We will be in touch."),
            ("hr@northwind.example", "Interview - Senior Developer candidate", "Please send your feedback."),
            ("calendar-notification@google.com", "Invitation: Interview with Acme @ Mon Oct 12, 2037 10am",
             "You have been invited"),
            ("careers@hiring.tyrell.example", "Dana, this job is a match!", "This job is a match"),
            ("noreply@smartrecruiters.com", "Jobs you may be interested in at Acme",
             "Thank you for your interest in Acme. Here are new jobs."),
            ("no-reply@us.greenhouse-mail.io", "Acme: this job is a match!", "Thank you for applying"),
        ]
        for sender, subject, snippet in cases:
            msg = {"id": "x", "sender": sender, "subject": subject, "snippet": snippet}
            self.assertIsNone(alerts.parse_status(msg), subject)
            self.assertIsNone(alerts.parse_application(msg), subject)
        # Interview mail counts only from a company's own domain (not a personal mailbox, the user's employer
        # or a calendar). A personal-domain "Thank you for applying" keeps its old ats_status class,
        # but no company is ever read from gmail.com, so it gives no status (asserted above).
        for sender, subject, snippet in (cases[0], cases[2], cases[3]):
            self.assertNotEqual(alerts.classify({"sender": sender, "subject": subject, "snippet": snippet}),
                                "ats_status", subject)

    def test_classify_kinds(self):
        by = {m["id"]: m for m in load("apps_messages.json")}
        self.assertEqual([alerts.classify(by[i]) for i in ("a01", "a02")], ["application_sent"] * 2)
        self.assertEqual([alerts.classify(by[i]) for i in ("a03", "a04", "a05", "a06")], ["ats_status"] * 4)
        self.assertNotIn(alerts.classify(by["a07"]), ("application_sent", "ats_status", "linkedin_status"))


class TestQueriesV13(unittest.TestCase):
    def test_interviews_query_and_apps_since(self):
        class SinceDate(str):            # the str subclass jobscan.py passes in
            pass
        for apps_since in ("2037-07-13", SinceDate("2037-07-13"), dt.date(2037, 7, 13)):
            d = {q["name"]: q["q"] for q in alerts.gmail_queries("2037-10-10", apps_since=apps_since)}
            self.assertEqual(list(d), ["linkedin_alerts", "linkedin_status", "ats_status", "interviews",
                                       "rejections", "board_alerts", "recruiters"])
            for n in alerts.STATUS_QUERIES:
                self.assertIn("after:2037/07/13", d[n], n)
                self.assertNotIn("after:2037/10/10", d[n], n)
            for n in ("linkedin_alerts", "board_alerts", "recruiters"):
                self.assertIn("after:2037/10/10", d[n], n)
                self.assertNotIn("after:2037/07/13", d[n], n)
        self.assertEqual(alerts.STATUS_QUERIES, ("linkedin_status", "ats_status", "interviews", "rejections"))
        iv = d["interviews"]
        for part in ("(subject:interview OR subject:ראיון)", "-from:linkedin.com", "-category:promotions"):
            self.assertIn(part, iv)
        self.assertEqual(alerts.gmail_queries("2037-10-10", None), alerts.gmail_queries("2037-10-10"))
        for q in alerts.gmail_queries("2037-10-10"):
            self.assertIn("after:2037/10/10", q["q"])
        late = {q["name"]: q["q"] for q in alerts.gmail_queries("2037-10-10", apps_since="2037-10-11")}
        self.assertIn("after:2037/10/10", late["ats_status"])            # never narrower than since
        ov = {q["name"]: q["q"] for q in alerts.gmail_queries("2037-10-10", "2037-07-13", overlap_days=1)}
        self.assertIn("after:2037/07/12", ov["interviews"])
        self.assertIn("after:2037/10/09", ov["recruiters"])

    def test_exclusions_and_no_sent_mail(self):
        d = {q["name"]: q["q"] for q in alerts.gmail_queries("2037-10-10", apps_since="2037-07-13")}
        for dom in alerts.QUERY_RECRUITER_EXCLUDE:
            self.assertIn("-from:" + dom, d["recruiters"])
            self.assertIn("-from:" + dom, d["interviews"])     # the user's employer's own interview mail stays out
        for name, q in d.items():                                # the guard's rule: no non-negated sent-mail term
            flat = q.lower()
            for ch in "\"'(){}[]":
                flat = flat.replace(ch, "")
            self.assertEqual([t for t in flat.split() if not t.startswith("-") and t in SENT_MAIL_TERMS], [], name)



class TestV14Parsing(unittest.TestCase):
    """Validator findings on v1.3: names never become a role or company; newsletters, calendar
    invitations and prep services never become interviews."""

    def st(self, sender, subject, body="", snippet=""):
        return alerts.parse_status({"id": "x", "sender": sender, "subject": subject, "snippet": snippet,
                                    "body": body, "date": "2037-10-10T09:00:00Z"})

    def test_a_name_in_an_interview_subject_is_never_the_role(self):
        r = self.st("no-reply@us.greenhouse-mail.io", "Interview confirmation: Dana Cohen at Acme Robotics")
        self.assertEqual((r["company"], r["role"], r["status"]), ("Acme Robotics", None, "interviewing"))
        r = self.st("no-reply@us.greenhouse-mail.io", "Interview scheduled: Team Lead at Beta Labs with Dana Cohen")
        self.assertEqual((r["company"], r["role"]), ("Beta Labs", "Team Lead"))
        r = self.st("no-reply@us.greenhouse-mail.io", "Interview reminder:  Solutions Architect -Tram Platform at Globex")
        self.assertEqual((r["company"], r["role"]), ("Globex", "Solutions Architect -Tram Platform"))

    def test_on_behalf_of_a_person_never_makes_the_person_the_company(self):
        r = self.st("Recruiting <jobs@oscorp.com>", "Phone interview invitation",
                    "I'm writing on behalf of Dana Levi, our VP Engineering. We'd like to schedule a phone "
                    "interview for the Engineering Manager position.")
        self.assertEqual((r["company"], r["role"], r["status"]), ("Oscorp", "Engineering Manager", "interviewing"))

    def test_newsletters_and_prep_services_are_not_interviews(self):
        for sender, subject in (("Lenny <lenny@substack.com>", "An interview with the CTO of Aperture"),
                                ("Alex <alex@tryexponent.com>", "Mock interview: system design for EMs"),
                                ("Editor <editor@geektime.co.il>", "ראיון עם מנכ\"ל החברה"),
                                ("News <news@acme.beehiiv.com>", "Interview: how we scaled"),
                                ("Google Calendar <calendar-notification@google.com>",
                                 "Invitation: Interview Dana Example / Dana Levi @ Mon Oct 12, 2037 12pm (IDT)")):
            m = {"id": "n", "sender": sender, "subject": subject, "snippet": "",
                 "body": "A conversation about engineering leadership.", "date": "2037-10-03T06:00:00Z"}
            self.assertNotIn(alerts.classify(m), ("ats_status", "linkedin_status", "application_sent"), subject)
            self.assertIsNone(alerts.parse_status(m), subject)

    def test_company_interview_mail_counts_with_an_invitation(self):
        r = self.st("Dana <dana@acme.io>", "Interview",
                    "Hi Dana, we'd like to schedule an interview for the Team Lead position.")
        self.assertEqual((r["company"], r["role"], r["status"]), ("Acme", "Team Lead", "interviewing"))
        self.assertIsNone(self.st("Dana <dana@acme.io>", "Interview",
                                  "If we decide to move on, we would like to schedule an interview."))

    def test_interviews_query_skips_calendar_and_his_own_mail(self):
        q = {x["name"]: x["q"] for x in alerts.gmail_queries("2037-10-10", apps_since="2037-07-13")}["interviews"]
        for term in ("-from:me", "-from:calendar-notification@google.com", "-from:example-employer.com"):
            self.assertIn(term, q)

    def test_gmail_labels_are_kept_when_present(self):
        msgs = alerts.parse_gmail_thread({"id": "t", "messages": [
            {"id": "m1", "threadId": "t", "labelIds": ["SENT"], "sender": "me <candidate@inbox.test>", "subject": "Re: x",
             "plaintextBody": "hi"},
            {"id": "m2", "threadId": "t", "sender": "a@b.com", "subject": "x", "plaintextBody": "hi"}]})
        self.assertEqual(msgs[0]["labels"], ["SENT"])
        self.assertNotIn("labels", msgs[1])


class TestLiveRunNames(unittest.TestCase):
    """Common ATS subject and wording shapes, with invented companies and roles: no
    tagline, wrapper word or glued "at" stays in a company or a role."""

    def st(self, sender, subject, body=""):
        r = alerts.parse_status({"id": "x", "sender": sender, "subject": subject, "snippet": "", "body": body,
                                 "date": "2037-09-01T09:00:00Z"}) or {}
        return r.get("company"), r.get("role"), r.get("status")

    def test_taglines_and_wrappers(self):
        cases = [
            (("no-reply@us.greenhouse-mail.io", "Thank you for applying to Globex - Here’s what to expect!",
              "We're excited about your interest in the Solutions Architect -Tram Platform position at Globex!"),
             ("Globex", "Solutions Architect -Tram Platform", "applied")),
            (("no-reply@hire.lever.co", "Kiosk Platform Lead at Duffco - Let's Chat, Dana!",
              "Thank you for your interest in the Kiosk Platform Lead position at Duffco! I'd love to set up "
              "a Video call with you to discuss this opportunity."),
             ("Duffco", "Kiosk Platform Lead", "interviewing")),
            (("workday@myworkday.com", "Thanks for applying for the role of Senior Software Engineer - Crop Analytics at Brawndo",
              "Thank you for taking the time to apply."),
             ("Brawndo", "Senior Software Engineer - Crop Analytics", "applied")),
            (("workday@myworkday.com", "Thank you from Brawndo",
              "Thank you for the effort you put into your application for the position of Senior Software Engineer - "
              "Crop Analytics at Brawndo. After careful consideration, the hiring team has decided to move forward with "
              "other candidates."),
             ("Brawndo", "Senior Software Engineer - Crop Analytics", "rejected")),
            (("no-reply@buynlarge.comeet-notifications.com",
              "Thank you for applying for a position of Pallet Routing Team Lead  at Buynlarge",
              "the hiring team has decided to pursue other candidates at this time"),
             ("Buynlarge", "Pallet Routing Team Lead", "rejected")),
            (("no-reply@gizmonic.comeet-notifications.com", "Thank you for applying",
              "Thank you for applying for the Checkout Squad Leaderat Gizmonic position."),
             ("Gizmonic", "Checkout Squad Leader", "applied")),
            (("hr@wonka.co.il", "Thank you for applying for a position at Wonka.", "we received your CV."),
             ("Wonka", None, "applied")),
            (("no-reply@joindclabs.comeet-notifications.com", "Ledger Platform Manager opportunity at D&C Labs",
              "After evaluating your experience, we have decided to move forward with other candidates."),
             ("D&C Labs", "Ledger Platform Manager", "rejected")),
            (("hr@honeydukes.com", "Thank you for speaking with us.",
              "After much consideration, we've made the decision to not proceed with your candidacy at this time."),
             ("Honeydukes", None, "rejected")),
            (("no-reply@aperture.com", "Update from Aperture",
              "Thank you for your interest in Aperture! After reviewing your application for Manager, Vending "
              "Engineering (Haifa, Israel), we've decided not to move forward with your candidacy at this time."),
             ("Aperture", None, "rejected")),
            (("recruiting@jobalerts.strickland-group.example", "Thank you for applying",
              "Thank you for applying for the position of Drone Telemetry Team Leader at Strickland Group.Best regards"),
             ("Strickland Group", "Drone Telemetry Team Leader", "applied")),
        ]
        for args, want in cases:
            self.assertEqual(self.st(*args), want, args[1])

    def test_application_confirmation_company_tagline_and_role_tail(self):
        app = alerts.parse_application({
            "id": "p", "sender": "jobs-noreply@linkedin.com", "date": "2037-09-01T09:00:00Z",
            "subject": "dana, your application was sent to Acme - Bikes & Boards for Every Trail", "body": ""})
        self.assertEqual(app["company"], "Acme")
        self.assertEqual(alerts._tidy("Kiosk Squad Lead & Release Coordinator | 5+ Years of Experience"),
                         "Kiosk Squad Lead & Release Coordinator")
        for junk in ("a", "position", "the role", "an opportunity"):
            self.assertIsNone(alerts._tidy(junk), junk)

    def test_abbreviated_domain_vouches_for_the_full_name(self):
        self.assertTrue(alerts._sender_vouches("Tyrell Systems", "talent", "contractor.tsys.com"))
        self.assertFalse(alerts._sender_vouches("Dana Levi", "jobs", "oscorp.com"))

    def test_rejections_query(self):
        q = {x["name"]: x["q"] for x in alerts.gmail_queries("2037-10-10", apps_since="2037-07-13")}["rejections"]
        for term in ('"not to move forward"', '"not proceed with your"', '"other candidates"', "(candidacy OR application",
                     "-from:me", "-from:linkedin.com", "-category:promotions", "after:2037/07/13"):
            self.assertIn(term, q)


class TestAlertHeaderLine(unittest.TestCase):
    def test_new_jobs_match_your_preferences_does_not_shift_the_first_job(self):
        text = ("Your job alert for data platform lead in Haifa\n"
                "New jobs match your preferences.\n\n"
                "Analytics Team Leader\nWidgetry\nHaifa District, Israel\nTop applicant\n"
                "View job: https://www.linkedin.com/comm/jobs/view/4430000109/?trackingId=x&otpToken=SECRET\n\n"
                "---------------------------------------------------------\n\n"
                "Analytics Team Leader\neCorp\nJerusalem\n"
                "View job: https://www.linkedin.com/comm/jobs/view/4430000107/?trackingId=y\n\n"
                "---------------------------------------------------------\n")
        r = alerts.parse_linkedin_alert(text, msg_date="2037-10-11T10:00:00Z")
        self.assertEqual(r["alert_name"], "data platform lead in Haifa")
        self.assertEqual([(j["title"], j["company"], j["location"]) for j in r["jobs"]],
                         [("Analytics Team Leader", "Widgetry", "Haifa District, Israel"),
                          ("Analytics Team Leader", "eCorp", "Jerusalem")])
        self.assertNotIn("SECRET", json.dumps(r))
        one = alerts.parse_linkedin_alert(text.replace("New jobs match your preferences.", "A new job matches your preferences."))
        self.assertEqual(one["jobs"][0]["title"], "Analytics Team Leader")

if __name__ == "__main__":
    unittest.main()
