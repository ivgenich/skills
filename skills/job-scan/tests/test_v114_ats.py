"""v1.14 tests: Workday and SmartRecruiters wired into the scan (store, collect-ats, li-check,
suggest-boards, tracker export, tailor-input, SKILL R2).

No test touches the network. collect-ats and suggest-boards run against an in-memory `feeds` module
shaped like v1.14's (fetch_all(boards, timeout=20, want_detail=None)); like the real fetchers it asks
want_detail before each Workday/SmartRecruiters detail request, from worker threads, and attaches the
ad only on a yes. tests/test_v114_feeds.py tests the real fetchers.

    python3 tests/run_tests.py v114
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
FIX = os.path.join(HERE, "fixtures")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jobscan as J  # noqa: E402
import ops as OPS  # noqa: E402
import scoring as S  # noqa: E402
import store as ST  # noqa: E402
import textnorm as T  # noqa: E402
from test_guard import CMD, GuardBase  # noqa: E402

DETAIL_ATS = ("workday", "smartrecruiters")
ZERO = {"wanted": 0, "fetched": 0, "failed": 0, "skipped": 0}
BOARD_DEFAULTS = {"company": "", "ats": "", "slug": "", "uid": None, "token": None, "eu": False,
                  "domain": "", "verified": "", "note": ""}
WD_SLUG, SR_SLUG = "acme/wd5/AcmeCareers", "Betaco1"
WD = dict(BOARD_DEFAULTS, company="Acme", ats="workday", slug=WD_SLUG, domain="acme.com", verified="2037-11-03")
SR = dict(BOARD_DEFAULTS, company="Betaco", ats="smartrecruiters", slug=SR_SLUG, domain="betaco.com",
          verified="2037-11-03")
GH = dict(BOARD_DEFAULTS, company="Gamma", ats="greenhouse", slug="gamma", domain="gamma.io", verified="2037-11-03")
AD = ("About the role\nLead a team of six backend engineers on our payments platform.\n\nRequirements:\n"
      "- 5+ years building Node.js and TypeScript services\n- 2+ years leading engineers\n")


def wd(jid, title, loc="Tel Aviv, Israel", company="Acme", slug=WD_SLUG, desc=""):
    host, site = "%s.%s.myworkdayjobs.com" % tuple(slug.split("/")[:2]), slug.split("/")[2]
    return {"source": "workday", "source_key": "wd:%s:%s" % (slug, jid), "company": company, "title": title,
            "location": loc, "workplace": "unknown",
            "url": "https://%s/%s/job/Tel-Aviv/%s_%s" % (host, site, re.sub(r"\W+", "-", title), jid),
            "posted_at": None, "description": desc, "li_job_id": None, "apply_url": None,
            "extra": {"region": "in", "date_source": "card_age"}}


def sr(pid, title, loc="Tel Aviv, Israel", company="Betaco", slug=SR_SLUG, desc=""):
    return {"source": "smartrecruiters", "source_key": "sr:%s:%s" % (slug, pid), "company": company, "title": title,
            "location": loc, "workplace": "unknown", "url": "https://jobs.smartrecruiters.com/%s/%s" % (slug, pid),
            "posted_at": None, "description": desc, "li_job_id": None, "apply_url": None, "extra": {"region": "in"}}


def gh(jid, title, company="Gamma", slug="gamma"):
    return {"source": "greenhouse", "source_key": "gh:%s:%s" % (slug, jid), "company": company, "title": title,
            "location": "Tel Aviv, Israel", "workplace": "unknown",
            "url": "https://job-boards.greenhouse.io/%s/jobs/%s" % (slug, jid), "posted_at": None,
            "description": AD, "li_job_id": None, "apply_url": None, "extra": {}}


def li(jid, company, title, location="Tel Aviv-Yafo"):
    # A LinkedIn alert posting: the store treats both LinkedIn sources alike (LI_SOURCES), and the
    # alert ingest has no page rules (a linkedin_live ingest keeps a description only for the job its
    # search page showed, and its health and page handling are the LinkedIn builder's part).
    return {"source": "linkedin_alert", "source_key": "li:%s" % jid, "company": company, "title": title,
            "location": location, "workplace": "unknown", "url": "https://www.linkedin.com/jobs/view/%s/" % jid,
            "posted_at": None, "description": "", "li_job_id": str(jid), "apply_url": None, "extra": {}}


class FakeFeeds:
    """feeds.py as v1.14 shapes it, in memory. fetch_all asks want_detail for every Workday or
    SmartRecruiters posting of the boards it was given, from a thread pool as the real fetch_all
    does, and attaches the ad in `ads` only on a yes (a yes with no ad there is a failed detail).
    A board whose health says not ok returns none of its postings (the completeness rule)."""

    def __init__(self, boards):
        self.boards = [dict(b) for b in boards]
        self.postings, self.ads, self.health = [], {}, {}
        self.asked, self.calls = {}, []

    def install(self):
        mod = types.ModuleType("feeds")
        mod.BOARD_DEFAULTS = dict(BOARD_DEFAULTS)
        mod.load_watchlist = lambda path=None: [dict(b) for b in self.boards]
        mod.fetch_all = self.fetch_all
        sys.modules["feeds"] = mod
        return self

    def set(self, postings, ads=None, health=None):
        self.postings = [dict(p) for p in postings]
        self.ads = dict(ads or {})
        self.health = dict(health or {})
        return self

    def fetch_all(self, boards, timeout=20, want_detail=None):
        self.calls.append({"boards": [dict(b) for b in boards], "want_detail": want_detail})
        names = {b.get("company") for b in boards}
        posts = [dict(p) for p in self.postings if p["company"] in names]
        detail = [p for p in posts if p["source"] in DETAIL_ATS]

        def ask(p):
            return True if want_detail is None else bool(want_detail(dict(p)))
        with ThreadPoolExecutor(max_workers=2) as ex:
            answers = list(ex.map(ask, detail))
        self.asked = {p["source_key"]: yes for p, yes in zip(detail, answers)}
        det = {}
        for p, yes in zip(detail, answers):
            d = det.setdefault(p["company"], dict(ZERO))
            if yes:
                d["wanted"] += 1
                if p["source_key"] in self.ads:
                    p["description"] = self.ads[p["source_key"]]
                    d["fetched"] += 1
                else:
                    d["failed"] += 1
        out, health = [], {}
        for b in boards:
            mine = [p for p in posts if p["company"] == b["company"]]
            h = dict(self.health.get(b["company"]) or {"ok": True, "http": 200, "error": None, "count": len(mine),
                                                       "total": len(mine)})
            if b.get("ats") in DETAIL_ATS:
                h["details"] = det.get(b["company"], dict(ZERO))
            health[b["company"]] = h
            if h.get("ok"):
                out.extend(mine)
        return out, health


class Env(unittest.TestCase):
    """A fresh STATE and the fake ledger for every test; the real `feeds` module comes back after."""

    KEYS = ("JOBSCAN_STATE_DIR", "JOBSCAN_LEDGER", "JOBSCAN_NOW", "JOBSCAN_DOC_BYTES")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-v114-")
        self.state = os.path.join(self.tmp, "state")
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        os.environ["JOBSCAN_STATE_DIR"] = self.state
        os.environ["JOBSCAN_LEDGER"] = os.path.join(FIX, "core_ledger.md")
        os.environ.pop("JOBSCAN_NOW", None)
        os.environ.pop("JOBSCAN_DOC_BYTES", None)
        if hasattr(S, "_BANS_CACHE"):
            S._BANS_CACHE.clear()
        self._feeds = sys.modules.get("feeds")

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if sys.modules.get("feeds") is not self._feeds:
            if self._feeds is None:
                sys.modules.pop("feeds", None)
            else:
                sys.modules["feeds"] = self._feeds
        shutil.rmtree(self.tmp, ignore_errors=True)

    def now(self, iso):
        os.environ["JOBSCAN_NOW"] = iso

    def cli(self, *argv, stdin=None):
        return J.dispatch([str(a) for a in argv], stdin_text=stdin)

    def db(self):
        return ST.connect()

    def job(self, job_key):
        conn = self.db()
        try:
            return ST.one(conn, "SELECT * FROM jobs WHERE job_key=?", (job_key,))
        finally:
            conn.close()

    def posting(self, source_key):
        conn = self.db()
        try:
            return ST.one(conn, "SELECT * FROM postings WHERE source_key=?", (source_key,))
        finally:
            conn.close()

    def key(self, company, title):
        return T.sha16(T.norm_company(company) + "|" + T.norm_title(title))

    def finish_baseline(self):
        self.cli("run-start", "--mode", "manual")
        self.cli("run-finish")

    def ingest(self, source, posts):
        return self.cli("ingest", "--source", source, "--stdin", stdin=json.dumps(posts))

    def label(self, job_key, **kw):
        item = dict({"job_key": job_key, "role": "TL", "level": "lead", "function": "backend",
                     "stack_match": 0.8, "domain_match": 0.5, "blockers": [], "title_en": None, "why": "test"}, **kw)
        return self.cli("apply-labels", "--stdin", stdin=json.dumps([item]))

    def label_all(self):
        conn = self.db()
        keys = [r["job_key"] for r in ST.rows(conn, "SELECT job_key FROM jobs WHERE passes=1 AND labels_json IS NULL")]
        conn.close()
        for k in keys:
            self.label(k)
        return keys

    def collect_run(self, feeds, postings, ads=None, health=None):
        """One manual run around collect-ats (collected twice: a repeat in one run adds no miss)."""
        self.cli("run-start", "--mode", "manual")
        feeds.set(postings, ads, health)
        res = self.cli("collect-ats")
        self.cli("collect-ats")
        self.cli("run-finish")
        return res


# ---------------------------------------------------------------------------------------------
# Keys, prefixes and every list of sources
# ---------------------------------------------------------------------------------------------

class TestKeysAndLists(unittest.TestCase):
    def test_validate_posting_accepts_both_key_forms(self):
        for p in (wd("JR2001234", "Backend Team Lead"), sr("744000012345678", "Backend Team Lead")):
            for source in (None, p["source"]):
                q, why = ST.validate_posting(p, source)
                self.assertIsNone(why, p["source_key"])
                self.assertEqual((q["source"], q["source_key"], q["url"]), (p["source"], p["source_key"], p["url"]))

    def test_validate_posting_rejects_malformed_keys(self):
        bad = (("workday", "wd:%s:" % WD_SLUG), ("workday", "wd::JR1"), ("workday", "wd:acme wd5:JR1"),
               ("workday", "wd:%s:JR 1" % WD_SLUG), ("workday", "%s:JR1" % WD_SLUG), ("workday", ""),
               ("workday", "sr:%s:1" % SR_SLUG), ("smartrecruiters", "sr:%s" % SR_SLUG), ("smartrecruiters", "sr::1"),
               ("smartrecruiters", "sr:Beta co:1"), ("smartrecruiters", "wd:%s:JR1" % WD_SLUG))
        for source, key in bad:
            q, why = ST.validate_posting(dict(wd("x", "Team Lead"), source=source, source_key=key))
            self.assertIsNone(q, key)
            self.assertIn("does not fit %s" % source, why)

    def test_board_prefix_keys_both_on_the_slug(self):
        self.assertEqual(J.board_prefix(WD), "wd:acme/wd5/AcmeCareers:")
        self.assertEqual(J.board_prefix(SR), "sr:Betaco1:")
        self.assertEqual(J.board_prefix(dict(WD, ats="Workday")), "wd:acme/wd5/AcmeCareers:")
        self.assertIsNone(J.board_prefix(dict(WD, slug="")))
        self.assertIsNone(J.board_prefix(dict(WD, ats="taleo")))
        self.assertEqual(J.board_prefix(dict(BOARD_DEFAULTS, ats="comeet", slug="omnicorp", uid="AB.123")), "cm:AB.123:")
        self.assertEqual(J.board_prefix(GH), "gh:gamma:")
        for b, p in ((WD, wd("JR1", "Team Lead")), (SR, sr("744", "Team Lead"))):
            self.assertTrue(p["source_key"].startswith(J.board_prefix(b)))
        # Two sites of one tenant never claim each other's postings (the prefix ends with ':').
        other = dict(WD, slug="acme/wd5/AcmeCareersIL")
        self.assertFalse(wd("JR1", "Team Lead")["source_key"].startswith(J.board_prefix(other)))
        self.assertFalse(wd("JR1", "Team Lead", slug=other["slug"])["source_key"].startswith(J.board_prefix(WD)))

    def test_every_list_of_sources_names_both(self):
        for name in DETAIL_ATS:
            for where in (ST.SOURCES, ST.ATS_SOURCES, ST.SK_RX, J.PREFIX, OPS._PREFIX):
                self.assertIn(name, where)
            self.assertNotIn(name, OPS.PROBE_ATS)                       # never guessed from a name
        self.assertEqual((J.PREFIX["workday"], J.PREFIX["smartrecruiters"]), ("wd", "sr"))
        self.assertEqual(J.PREFIX, OPS._PREFIX)
        self.assertEqual(OPS.PROBE_ATS, ("greenhouse", "lever", "ashby", "workable"))
        for src in ST.ATS_SOURCES:                                       # every board type has a key form
            self.assertTrue(ST.SK_RX[src].startswith("^%s:" % J.PREFIX[src]), src)

    def test_tracker_page_labels_every_source(self):
        with open(os.path.join(SKILL, "page", "tracker.html"), encoding="utf-8") as f:
            html = f.read()
        m = re.search(r"const SOURCE_LABELS = dict\(\{(.*?)\}\);", html, re.S)
        self.assertIsNotNone(m)
        labels = dict(re.findall(r"(\w+): \"([^\"]+)\"", m.group(1)))
        self.assertEqual((labels.get("workday"), labels.get("smartrecruiters")), ("Workday", "SmartRecruiters"))
        for src in ST.SOURCES:
            self.assertIn(src, labels, src)

    def test_skill_md_lists_the_sources_and_r2_sets_the_bash_timeout(self):
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as f:
            text = f.read()
        front = text.split("\n---\n", 1)[0]
        for name in ("Workday", "SmartRecruiters"):
            self.assertIn(name, front)
        r2 = re.search(r"\*\*R2 · Company boards\.\*\*(.*?)\n\n", text, re.S)
        self.assertIsNotNone(r2)
        self.assertIn("`timeout`", r2.group(1))
        self.assertIn("600000", r2.group(1))


# ---------------------------------------------------------------------------------------------
# collect-ats: want_detail, details, took_s
# ---------------------------------------------------------------------------------------------

class TestCollectWantDetail(Env):
    def test_yes_only_for_passing_postings_whose_ad_is_not_stored(self):
        self.finish_baseline()
        f = FakeFeeds([WD, SR, GH]).install()
        lead, pm = wd("JR1", "Backend Team Lead"), wd("JR2", "Senior Product Manager")
        far, failed = wd("JR3", "Platform Team Lead", "Eilat, Israel"), sr("744001", "Data Team Lead")
        self.cli("run-start", "--mode", "manual")
        f.set([lead, pm, far, failed, gh(11, "Engineering Manager")], {lead["source_key"]: AD})
        r1 = self.cli("collect-ats")
        self.assertEqual(f.asked, {lead["source_key"]: True, pm["source_key"]: False, far["source_key"]: False,
                                   failed["source_key"]: True})
        self.assertTrue(callable(f.calls[-1]["want_detail"]))
        self.assertEqual(r1["details"], {"wanted": 2, "fetched": 1, "failed": 1, "skipped": 0})
        self.assertIsInstance(r1["took_s"], float)
        self.assertGreaterEqual(r1["took_s"], 0.0)
        for k in ("boards", "ok", "failed", "new", "seen", "merged", "new_jobs", "closed", "rejected", "baseline_boards"):
            self.assertIn(k, r1)                                         # every v1.13 key is kept
        self.assertEqual((r1["boards"], r1["ok"], r1["new"], r1["failed"]), (3, 3, 5, []))
        self.assertEqual(self.job(self.key("Acme", "Backend Team Lead"))["has_jd"], 1)
        self.assertEqual(self.job(self.key("Betaco", "Data Team Lead"))["has_jd"], 0)
        self.assertEqual(self.job(self.key("Acme", "Platform Team Lead"))["passes"], 0)
        # Next collect: the stored ad is never asked for again; the failed one and a new posting are.
        new = sr("744002", "Engineering Manager")
        f.set([lead, pm, far, failed, new, gh(11, "Engineering Manager")], {failed["source_key"]: AD})
        r2 = self.cli("collect-ats")
        self.assertEqual(f.asked, {lead["source_key"]: False, pm["source_key"]: False, far["source_key"]: False,
                                   failed["source_key"]: True, new["source_key"]: True})
        self.assertEqual(r2["details"], {"wanted": 2, "fetched": 1, "failed": 1, "skipped": 0})
        self.assertEqual(self.job(self.key("Betaco", "Data Team Lead"))["has_jd"], 1)

    def test_an_ad_from_linkedin_does_not_stop_the_boards_own_ad(self):
        # want_detail asks about the posting's own ad: a job whose ad came from LinkedIn still gets
        # its board's text once, and _store_jd keeps the longer of the two.
        self.finish_baseline()
        self.ingest("linkedin_alert", [dict(li(4790000001, "Acme", "Backend Team Lead"), description="Short LinkedIn ad.")])
        jk = self.key("Acme", "Backend Team Lead")
        self.assertEqual(self.job(jk)["has_jd"], 1)
        f = FakeFeeds([WD]).install()
        p = wd("JR1", "Backend Team Lead")
        self.cli("run-start", "--mode", "manual")
        f.set([p], {p["source_key"]: AD})
        self.cli("collect-ats")
        self.assertEqual(f.asked, {p["source_key"]: True})
        self.assertEqual(ST.read_jd(jk), AD.strip())

    def test_want_detail_never_raises_and_reads_only_its_set(self):
        w = J._want_detail(frozenset({"wd:%s:JR9" % WD_SLUG}))
        self.assertTrue(w(wd("JR1", "Backend Team Lead")))
        self.assertTrue(w(sr("744001", "Engineering Manager", "Israel")))   # a bare "Israel" passes (flagged)
        self.assertFalse(w(wd("JR9", "Backend Team Lead")))                 # its ad is stored
        self.assertFalse(w(wd("JR2", "Senior Product Manager")))
        self.assertFalse(w(wd("JR3", "Backend Team Lead", "Eilat, Israel")))
        for junk in (None, "x", 7, {}, {"source": "workday"}, dict(wd("JR4", "Backend Team Lead"), source_key="bad"),
                     dict(wd("JR5", "Backend Team Lead"), title=None), dict(wd("JR6", "Backend Team Lead"), source="taleo")):
            self.assertFalse(w(junk), junk)

    def test_ads_stored_reads_desc_len(self):
        self.finish_baseline()
        self.ingest("workday", [wd("JR1", "Backend Team Lead", desc=AD), wd("JR2", "Data Team Lead")])
        conn = self.db()
        try:
            self.assertEqual(J._ads_stored(conn), frozenset({"wd:%s:JR1" % WD_SLUG}))
        finally:
            conn.close()

    def test_a_fetch_all_without_want_detail_is_called_as_before(self):
        got = []

        def new(boards, timeout=20, want_detail=None):
            got.append(want_detail)
            return [], {}

        def kw(boards, **k):
            got.append(k.get("want_detail"))
            return [], {}

        def old(boards, timeout=20):
            got.append("old")
            return [], {}
        w = J._want_detail(frozenset())
        for fn in (new, kw, old):
            J._fetch_all(types.SimpleNamespace(fetch_all=fn), [], w)
        self.assertEqual(got, [w, w, "old"])
        # End to end with a v1.13-shaped fake (tests/test_core.py's): nothing breaks, details are zero.
        mod = types.ModuleType("feeds")
        mod.load_watchlist = lambda path=None: [dict(GH)]
        mod.fetch_all = lambda boards, timeout=20: ([gh(1, "Backend Team Lead")],
                                                    {"Gamma": {"ok": True, "http": 200, "count": 1, "error": None}})
        sys.modules["feeds"] = mod
        r = self.cli("collect-ats")
        self.assertEqual((r["boards"], r["ok"], r["new"], r["details"]), (1, 1, 1, ZERO))

    def test_details_sum_ignores_boards_without_them_and_bad_values(self):
        self.assertEqual(J._sum_details([{"details": {"wanted": 3, "fetched": 2, "failed": 0, "skipped": 1}},
                                         {"details": {"wanted": "x", "fetched": None, "skipped": -4, "failed": "2"}},
                                         {"ok": True}, None, "junk", {"details": [1, 2]}]),
                         {"wanted": 3, "fetched": 2, "failed": 2, "skipped": 1})
        self.assertEqual(J._sum_details([]), ZERO)


# ---------------------------------------------------------------------------------------------
# An ad that arrives later
# ---------------------------------------------------------------------------------------------

class TestAdArrivesLater(Env):
    def test_the_first_ad_is_stored_and_a_labeled_job_is_relabeled(self):
        self.finish_baseline()
        f = FakeFeeds([WD]).install()
        p = wd("JR1", "Backend Team Lead")
        jk = self.key("Acme", "Backend Team Lead")
        self.cli("run-start", "--mode", "manual")
        f.set([p])                                         # no ad this time (declined, capped or failed)
        self.cli("collect-ats")
        self.assertEqual((self.job(jk)["has_jd"], ST.read_jd(jk)), (0, ""))
        self.label(jk)                                     # labeled without an ad: stack_match forced to 0
        job = self.job(jk)
        self.assertEqual(json.loads(job["labels_json"])["stack_match"], 0.0)
        self.assertEqual(job["relabel"] or 0, 0)
        f.set([p], {p["source_key"]: AD})                  # a later collect reads the detail
        self.cli("collect-ats")
        job = self.job(jk)
        self.assertEqual((job["has_jd"], job["relabel"], job["jd_len"]), (1, 1, len(AD.strip())))
        self.assertEqual(ST.read_jd(jk), AD.strip())
        self.assertGreater(self.posting(p["source_key"])["desc_len"], 0)
        pend = self.cli("pending-labels", "--limit", "5")
        self.assertEqual([(x["job_key"], x["relabel"]) for x in pend], [(jk, True)])
        self.assertIn("leading engineers", pend[0]["jd_excerpt"])
        # Once stored, the ad is not asked for again and nothing is queued twice.
        self.label(jk)
        f.set([p], {p["source_key"]: AD})
        self.cli("collect-ats")
        self.assertEqual(f.asked, {p["source_key"]: False})
        self.assertEqual(self.job(jk)["relabel"] or 0, 0)


# ---------------------------------------------------------------------------------------------
# Backlog for new boards; a posting that joins an existing job
# ---------------------------------------------------------------------------------------------

class TestBacklogAndMerge(Env):
    def test_a_new_board_of_either_ats_goes_to_the_backlog_once(self):
        self.finish_baseline()
        f = FakeFeeds([GH]).install()
        self.collect_run(f, [gh(1, "Backend Team Lead")])                    # Gamma has had its first good fetch
        f.boards = [dict(GH), dict(WD), dict(SR)]                           # the watchlist grows by two boards
        r = self.collect_run(f, [gh(1, "Backend Team Lead"), gh(2, "Data Team Lead"),
                                 wd("JR1", "Platform Team Lead"), sr("744001", "Engineering Manager")])
        self.assertEqual(r["baseline_boards"], ["Acme", "Betaco"])
        self.assertEqual(self.job(self.key("Acme", "Platform Team Lead"))["backlog"], 1)
        self.assertEqual(self.job(self.key("Betaco", "Engineering Manager"))["backlog"], 1)
        self.assertEqual(self.job(self.key("Gamma", "Data Team Lead"))["backlog"], 0)
        r = self.collect_run(f, [gh(1, "Backend Team Lead"), wd("JR1", "Platform Team Lead"),
                                 wd("JR2", "Backend Team Lead"), sr("744001", "Engineering Manager"),
                                 sr("744002", "Data Team Lead")])
        self.assertEqual(r["baseline_boards"], [])
        self.assertEqual(self.job(self.key("Acme", "Backend Team Lead"))["backlog"], 0)
        self.assertEqual(self.job(self.key("Betaco", "Data Team Lead"))["backlog"], 0)
        self.assertEqual(self.job(self.key("Acme", "Platform Team Lead"))["backlog"], 1)  # stays where it was

    def test_a_board_whose_first_fetch_fails_stays_new(self):
        self.finish_baseline()
        f = FakeFeeds([WD]).install()
        no_facet = {"Acme": {"ok": False, "http": 200, "count": 0, "error": "no region facet"}}
        r = self.collect_run(f, [wd("JR1", "Backend Team Lead")], health=no_facet)
        self.assertEqual((r["new"], r["failed"]), (0, [{"company": "Acme", "error": "no region facet"}]))
        r = self.collect_run(f, [wd("JR1", "Backend Team Lead")])
        self.assertEqual(r["baseline_boards"], ["Acme"])
        self.assertEqual(self.job(self.key("Acme", "Backend Team Lead"))["backlog"], 1)

    def test_a_posting_that_joins_a_linkedin_job_keeps_it_out_of_the_backlog(self):
        self.now("2037-11-01T06:00:00Z")
        self.finish_baseline()
        self.ingest("linkedin_alert", [li(4790000001, "Acme", "Backend Team Lead"),
                                      li(4790000002, "Betaco", "Engineering Manager")])
        acme, beta = self.key("Acme", "Backend Team Lead"), self.key("Betaco", "Engineering Manager")
        before = {k: self.job(k) for k in (acme, beta)}
        self.assertEqual([before[k]["backlog"] for k in (acme, beta)], [0, 0])
        self.now("2037-11-03T06:00:00Z")
        f = FakeFeeds([WD, SR]).install()
        r = self.collect_run(f, [wd("JR1", "Backend Team Lead"), wd("JR2", "Data Team Lead"),
                                 sr("744001", "Engineering Manager")])
        self.assertEqual(r["baseline_boards"], ["Acme", "Betaco"])          # new boards: their NEW jobs are backlog
        self.assertEqual((r["new"], r["merged"], r["new_jobs"]), (3, 2, 1))
        for k in (acme, beta):
            after = self.job(k)
            self.assertEqual((after["backlog"], after["first_seen"]), (0, before[k]["first_seen"]))
            self.assertEqual(after["last_seen"], "2037-11-03T06:00:00Z")
        self.assertEqual(self.job(self.key("Acme", "Data Team Lead"))["backlog"], 1)
        conn = self.db()
        try:
            srcs = sorted(x["source"] for x in ST.rows(conn, "SELECT source FROM postings WHERE job_key=?", (acme,)))
        finally:
            conn.close()
        self.assertEqual(srcs, ["linkedin_alert", "workday"])


# ---------------------------------------------------------------------------------------------
# Closure: two misses close, a failed board closes nothing, archive/reopen/li-check treat them as ATS
# ---------------------------------------------------------------------------------------------

class TestClosure(Env):
    def test_two_misses_on_successful_fetches_close_and_only_the_board_reopens(self):
        self.finish_baseline()
        self.ingest("linkedin_alert", [li(4790000001, "Acme", "Backend Team Lead")])
        f = FakeFeeds([WD, SR]).install()
        a, b, c = wd("JR1", "Backend Team Lead"), wd("JR2", "Data Team Lead"), sr("744001", "Engineering Manager")
        ka, kb, kc = (self.key("Acme", "Backend Team Lead"), self.key("Acme", "Data Team Lead"),
                      self.key("Betaco", "Engineering Manager"))
        self.collect_run(f, [a, b, c])
        r = self.collect_run(f, [b])                                         # first miss for a and c
        self.assertEqual(r["closed"], 0)
        self.assertEqual(self.posting(a["source_key"])["miss_count"], 1)
        r = self.collect_run(f, [b])                                         # second miss: closed
        self.assertEqual(r["closed"], 2)
        # Job a also has an open LinkedIn posting: its board's closure still closes it (an ATS job).
        self.assertEqual([self.job(k)["status"] for k in (ka, kb, kc)], ["closed", "open", "closed"])
        self.assertEqual(self.posting("li:4790000001")["status"], "open")
        # A LinkedIn sighting does not reopen it; the board's own posting coming back does.
        self.ingest("linkedin_alert", [li(4790000001, "Acme", "Backend Team Lead")])
        self.assertEqual(self.job(ka)["status"], "closed")
        r = self.collect_run(f, [a, b])
        self.assertEqual((self.job(ka)["status"], self.job(ka)["repost"]), ("open", 1))
        self.assertEqual(self.job(kc)["status"], "closed")

    def test_a_workday_board_with_no_region_jobs_left_closes_them(self):
        # The board's last region jobs close: its region facet value disappears (Workday lists only
        # values with jobs). The facet of the last good read is remembered, so the next reads are
        # empty successes and the two-miss rule closes the postings instead of failing forever.
        import feeds as F
        from test_v114_feeds import FakeNet, load, wd_items, workday_site
        board = dict(BOARD_DEFAULTS, company="Hooli", ats="workday", slug="hooli/wd5/HooliCareers")
        gone = load("src_workday_facets.json")
        for f in gone["facets"]:
            for sub in f.get("values") or []:
                if sub.get("values"):
                    sub["values"] = [v for v in sub["values"] if "Israel" not in v["descriptor"]]

        def run(handler):
            with mock.patch.object(F, "load_watchlist", lambda path=None: [dict(board)]), \
                    mock.patch.object(F, "HOST_GAP_S", 0), \
                    mock.patch.object(F.urllib.request, "urlopen", FakeNet(handler)):
                self.cli("run-start", "--mode", "manual")
                r = self.cli("collect-ats")
                self.cli("run-finish")
            return r

        self.finish_baseline()
        r = run(workday_site(wd_items(2)))
        self.assertEqual((r["ok"], r["failed"], r["new"]), (1, [], 2))
        r = run(workday_site([], facets=gone))
        self.assertEqual((r["ok"], r["failed"], r["closed"]), (1, [], 0))         # first miss
        r = run(workday_site([], facets=gone))
        self.assertEqual((r["ok"], r["failed"], r["closed"]), (1, [], 2))         # second miss: closed

    def test_a_failed_board_closes_nothing(self):
        self.finish_baseline()
        f = FakeFeeds([WD, SR]).install()
        a, c = wd("JR1", "Backend Team Lead"), sr("744001", "Engineering Manager")
        self.collect_run(f, [a, c])
        down = {"Acme": {"ok": False, "http": 200, "count": 0, "error": "no region facet"},
                "Betaco": {"ok": False, "http": 503, "count": 0, "error": "http 503"}}
        for _ in range(3):
            r = self.collect_run(f, [a, c], health=down)
            self.assertEqual(r["failed"], [{"company": "Acme", "error": "no region facet"},
                                           {"company": "Betaco", "error": "http 503"}])
            self.assertEqual((r["ok"], r["closed"]), (0, 0))
        for p, k in ((a, self.key("Acme", "Backend Team Lead")), (c, self.key("Betaco", "Engineering Manager"))):
            self.assertEqual((self.posting(p["source_key"])["miss_count"], self.job(k)["status"]), (0, "open"))
        health = ST.health_map(self.db())
        self.assertEqual((health["Acme"]["streak"], health["Betaco"]["streak"]), (3, 3))

    def test_the_30_day_archive_leaves_their_jobs_to_the_board(self):
        self.now("2037-09-01T06:00:00Z")
        self.finish_baseline()
        self.ingest("linkedin_alert", [li(4790000001, "Acme", "Backend Team Lead"),
                                      li(4790000002, "Betaco", "Engineering Manager"),
                                      li(4790000003, "Zeta", "Platform Team Lead")])
        self.ingest("workday", [wd("JR1", "Backend Team Lead")])
        self.ingest("smartrecruiters", [sr("744001", "Engineering Manager")])
        self.now("2037-10-15T06:00:00Z")                                     # 44 days, nothing seen again
        conn = self.db()
        try:
            archived = ST.archive_stale(conn)
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(archived, [self.key("Zeta", "Platform Team Lead")])

# ---------------------------------------------------------------------------------------------
# Tracker export, tailor-input, suggest-boards
# ---------------------------------------------------------------------------------------------

class TestExportTailorSuggest(Env):
    def test_tracker_export_links_carry_the_new_source_names(self):
        self.finish_baseline()
        self.ingest("workday", [wd("JR1", "Backend Team Lead", desc=AD)])
        self.ingest("smartrecruiters", [sr("744001", "Engineering Manager", desc=AD)])
        self.ingest("linkedin_alert", [li(4790000001, "Acme", "Backend Team Lead")])
        self.label_all()
        self.cli("run-start", "--mode", "manual")
        rows = {}
        for d in self.cli("tracker-export")["docs"]:
            with open(d["file_path"], encoding="utf-8") as fh:
                rows.update((r["job_key"], r) for r in json.load(fh)["jobs"])
        acme = rows[self.key("Acme", "Backend Team Lead")]
        self.assertEqual(sorted((x["source"], x["url"]) for x in acme["links"]),
                         [("linkedin_alert", "https://www.linkedin.com/jobs/view/4790000001/"),
                          ("workday", wd("JR1", "Backend Team Lead")["url"])])
        self.assertEqual(rows[self.key("Betaco", "Engineering Manager")]["links"],
                         [{"source": "smartrecruiters", "url": "https://jobs.smartrecruiters.com/Betaco1/744001"}])

    def test_tailor_input_uses_the_stored_ad_else_the_board_link(self):
        self.finish_baseline()
        self.ingest("workday", [wd("JR1", "Backend Team Lead", desc=AD)])
        self.ingest("smartrecruiters", [sr("744001", "Engineering Manager")])
        t = self.cli("tailor-input", "--job-key", self.key("Acme", "Backend Team Lead"))
        self.assertEqual(t["kind"], "text")
        self.assertIn("leading engineers", t["value"])
        t = self.cli("tailor-input", "--job-key", self.key("Betaco", "Engineering Manager"))
        self.assertEqual((t["kind"], t["value"]), ("url", "https://jobs.smartrecruiters.com/Betaco1/744001"))

    def test_suggest_boards_with_workday_and_smartrecruiters_boards_on_the_watchlist(self):
        self.finish_baseline()
        n = 4790000100
        for company in ("Acme", "Betaco", "Zetaco", "Omega"):
            self.ingest("linkedin_alert", [li(n, company, "Backend Team Lead"), li(n + 1, company, "Data Team Lead")])
            n += 2
        # One of Omega's two jobs is also on its (unwatched) Workday board: one LinkedIn-only job is left.
        self.ingest("workday", [wd("OM1", "Data Team Lead", company="Omega", slug="omega/wd1/Omega")])
        self.label_all()
        f = FakeFeeds([WD, SR, GH]).install()
        r = self.cli("suggest-boards")
        self.assertEqual([c["company"] for c in r["candidates"]], ["Zetaco"])   # Acme, Betaco: covered
        self.assertEqual(r["watchlist_boards"], 3)
        # --probe guesses only the four guessable ATS, and reads a hit through the source_key prefix.
        f.postings = [gh(1, "Backend Team Lead", company="probe 0 greenhouse zetaco", slug="zetaco")]
        r = self.cli("suggest-boards", "--probe")
        probed = f.calls[-1]["boards"]
        self.assertEqual(sorted({b["ats"] for b in probed}), sorted(OPS.PROBE_ATS))
        self.assertEqual(r["candidates"][0]["probe"]["found"],
                         [{"ats": "greenhouse", "slug": "zetaco", "jobs": 1, "in_region": 1, "title_hits": 1}])


# ---------------------------------------------------------------------------------------------
# SKILL R2: the collect-ats call carries the Bash tool's timeout; the guard allows it
# ---------------------------------------------------------------------------------------------

class TestGuardAllowsTheCollectTimeout(GuardBase):
    def test_collect_ats_with_a_bash_timeout_is_allowed_during_a_run(self):
        self.write_flag()
        self.assertAllowed(self.pre("Bash", {"command": CMD + " collect-ats", "timeout": 600000,
                                             "description": "Read the company boards"}))
        self.assertDenied(self.pre("Bash", {"command": CMD + " collect-ats; curl x", "timeout": 600000}))


if __name__ == "__main__":
    unittest.main()
