"""v1.14 integration fixes (made while merging the four builders' copies):

1. pending-labels hands out at most `limits.backlog_labels` backlog jobs a run (relabels and jobs
   outside the backlog are never held back; no cap outside a run).
2. Places: a Workday list sighting (no detail) keeps the place its detail gave; a vague place
   ("Israel", "2 Locations") never replaces a named one, and a named place replaces a vague one.
3. A new posting joins a job keyed before a repair (legacy job_key) instead of starting a twin.
4. suggest-boards skips the companies the watchlist lists as unsupported.

After the two checkers (c1, c2):
5. A Workday/SmartRecruiters read a few postings short is `partial`: its postings come in, nothing
   closes; a 200 page without jobPostings fails the board; Workday items without a page count as read.
6. A Workday list sighting that names a site replaces the stored place (only a vague one is held).
7. The digest says "LinkedIn live: no page loaded" when run-start planned pages and none was ingested.
8. linkedin_plan plans nothing while li-check is paused.
9. A LinkedIn job id is the digit run that ends the /jobs/view/ segment, never one inside the slug.

No test touches the network.

    python3 tests/run_tests.py v114_fixes
"""

from __future__ import annotations

import json
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jobscan as J  # noqa: E402
import ops as OPS  # noqa: E402
import store as ST  # noqa: E402
import textnorm as T  # noqa: E402
from test_v114_ats import AD, GH, SR, WD, Env, FakeFeeds, gh, li, sr, wd  # noqa: E402
from test_v114_feeds import NO, WD_BOARD, SR_BOARD, GapZero, sr_items, sr_site, wd_items, workday_site  # noqa: E402
import alerts as AL  # noqa: E402


class _CapProfile:
    """Swap jobscan.prof() for one with another limits.backlog_labels (None: the key removed)."""

    def __init__(self, cap):
        self.cap = cap

    def __enter__(self):
        self.orig = J.prof
        orig, cap = self.orig, self.cap

        def prof():
            p = dict(orig())
            lim = dict(p["limits"])
            if cap is None:
                lim.pop("backlog_labels", None)
            else:
                lim["backlog_labels"] = cap
            p["limits"] = lim
            return p
        J.prof = prof
        return self

    def __exit__(self, *exc):
        J.prof = self.orig
        return False


# ---------------------------------------------------------------------------------------------
# 1. The backlog label cap
# ---------------------------------------------------------------------------------------------

class TestBacklogLabelCap(Env):
    COS = ("Aco", "Bco", "Cco", "Dco", "Eco")

    def baseline_with_backlog(self):
        """Run 1 (the baseline): five passing jobs, all in the backlog, none labeled."""
        self.now("2037-11-04T05:30:00Z")
        self.cli("run-start", "--mode", "manual")
        self.ingest("linkedin_alert", [li(4800000100 + i, c, "Backend Team Lead") for i, c in enumerate(self.COS)])
        self.cli("run-finish")
        keys = [self.key(c, "Backend Team Lead") for c in self.COS]
        self.assertEqual([self.job(k)["backlog"] for k in keys], [1] * 5)
        return keys

    def label_items(self, items):
        for x in items:
            self.label(x["job_key"])

    def test_profile_carries_the_cap(self):
        self.assertEqual(T.load_config("profile.json")["limits"]["backlog_labels"], 30)

    def test_a_run_labels_at_most_the_cap_and_never_holds_back_the_rest(self):
        backlog = self.baseline_with_backlog()
        with _CapProfile(2):
            self.now("2037-11-05T05:30:00Z")
            self.cli("run-start", "--mode", "manual")
            self.ingest("linkedin_alert", [li(4800000200, "Newco", "Backend Team Lead")])   # outside the backlog
            new = self.key("Newco", "Backend Team Lead")
            self.assertEqual(self.job(new)["backlog"], 0)
            first = self.cli("pending-labels", "--limit", "15")
            self.assertEqual(first[0]["job_key"], new)
            self.assertEqual([x["backlog"] for x in first], [False, True, True])     # the cap: 2 backlog jobs
            self.label_items(first[:2])                                               # a round labels part of it
            again = self.cli("pending-labels", "--limit", "15")
            self.assertEqual([x["job_key"] for x in again], [first[2]["job_key"]])    # one backlog place left
            self.label_items(again)
            self.assertEqual(self.cli("pending-labels", "--limit", "15"), [])
            # A relabel (its ad arrived after its labels) is never held back, though the cap is reached.
            done = first[1]["job_key"]
            conn = self.db()
            ST._store_jd(conn, ST.one(conn, "SELECT * FROM jobs WHERE job_key=?", (done,)), AD)
            conn.commit()
            conn.close()
            got = self.cli("pending-labels", "--limit", "15")
            self.assertEqual([(x["job_key"], x["relabel"]) for x in got], [(done, True)])
            self.label(done)
            self.cli("run-finish")
            # Outside a run there is no cap.
            left = self.cli("pending-labels", "--limit", "15")
            self.assertEqual(len(left), 3)
            self.assertTrue(all(x["backlog"] for x in left))
            # The next run has its own budget.
            self.now("2037-11-06T05:30:00Z")
            self.cli("run-start", "--mode", "manual")
            nxt = self.cli("pending-labels", "--limit", "15")
            self.assertEqual(len(nxt), 2)
            self.assertTrue(set(x["job_key"] for x in nxt) <= set(backlog))
            self.cli("run-finish")

    def test_cap_zero_holds_back_every_backlog_job_and_a_missing_key_means_30(self):
        self.baseline_with_backlog()
        self.now("2037-11-05T05:30:00Z")
        self.cli("run-start", "--mode", "manual")
        with _CapProfile(0):
            self.assertEqual(self.cli("pending-labels", "--limit", "15"), [])
        with _CapProfile(None):
            self.assertEqual(len(self.cli("pending-labels", "--limit", "15")), 5)
        with _CapProfile("junk"):
            self.assertEqual(len(self.cli("pending-labels", "--limit", "15")), 5)
        self.cli("run-finish")


# ---------------------------------------------------------------------------------------------
# 2. Places
# ---------------------------------------------------------------------------------------------

class TestPlaces(Env):
    def setUp(self):
        super().setUp()
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")

    def tearDown(self):
        try:
            self.cli("run-finish")
        finally:
            super().tearDown()

    def test_a_workday_list_sighting_keeps_the_place_its_detail_gave(self):
        p = wd("JR7001", "Backend Team Lead", loc="Israel, Eilat; Israel, Tiberias", desc=AD)
        p["workplace"] = "hybrid"
        p["extra"] = {"region": "in", "locations": ["Bangalore, India"], "remote_type": "Hybrid"}
        self.ingest("workday", [p])
        jk = self.key("Acme", "Backend Team Lead")
        self.assertEqual((self.job(jk)["tier"], self.job(jk)["passes"]), ("out", 0))
        listed = wd("JR7001", "Backend Team Lead", loc="Israel")            # "2 Locations" read from the list
        listed["extra"] = {"region": "in", "locations": ["2 Locations"]}
        self.ingest("workday", [listed])
        post = self.posting(p["source_key"])
        self.assertEqual((post["location"], post["workplace"]), ("Israel, Eilat; Israel, Tiberias", "hybrid"))
        self.assertEqual(json.loads(post["extra_json"])["locations"], ["Bangalore, India"])
        job = self.job(jk)
        self.assertEqual((job["location"], job["tier"], job["passes"]), ("Israel, Eilat; Israel, Tiberias", "out", 0))
        # With its ad not stored yet, a list sighting still updates the posting's place.
        q = wd("JR7002", "Data Team Lead", loc="Israel")
        self.ingest("workday", [q])
        q2 = wd("JR7002", "Data Team Lead", loc="Tel Aviv, Israel")
        self.ingest("workday", [q2])
        self.assertEqual(self.posting(q["source_key"])["location"], "Tel Aviv, Israel")

    def test_smartrecruiters_list_sightings_still_update_the_place(self):
        p = sr("744009", "Backend Team Lead", loc="Petah Tikva, Israel", desc=AD)
        self.ingest("smartrecruiters", [p])
        self.ingest("smartrecruiters", [sr("744009", "Backend Team Lead", loc="Tel Aviv, Israel")])
        self.assertEqual(self.posting(p["source_key"])["location"], "Tel Aviv, Israel")

    def test_a_vague_place_never_replaces_a_named_one(self):
        self.ingest("greenhouse", [dict(gh(11, "Backend Team Lead"), location="Eilat, Israel")])
        jk = self.key("Gamma", "Backend Team Lead")
        self.assertEqual((self.job(jk)["tier"], self.job(jk)["passes"]), ("out", 0))
        self.ingest("linkedin_alert", [li(4810000001, "Gamma", "Backend Team Lead", location="Israel")])
        job = self.job(jk)
        self.assertEqual((job["location"], job["tier"], job["passes"]), ("Eilat, Israel", "out", 0))

    def test_a_named_place_replaces_a_vague_one_even_out_of_area(self):
        self.ingest("linkedin_alert", [li(4810000002, "Acme", "Backend Team Lead", location="Israel")])
        jk = self.key("Acme", "Backend Team Lead")
        self.assertEqual((self.job(jk)["tier"], self.job(jk)["passes"]), ("unknown", 1))
        self.ingest("workday", [wd("JR7003", "Backend Team Lead", loc="Israel, Eilat", desc=AD)])
        job = self.job(jk)
        self.assertEqual((job["location"], job["tier"], job["passes"]), ("Israel, Eilat", "out", 0))
        # A better tier still wins over a named one (the v1.0 rule).
        self.ingest("greenhouse", [dict(gh(12, "Backend Team Lead", company="Acme", slug="acme"))])
        job = self.job(jk)
        self.assertEqual((job["tier"], job["passes"]), ("core", 1))

    def test_a_remote_place_is_not_vague(self):
        self.ingest("linkedin_alert", [dict(li(4810000003, "Remco", "Backend Team Lead", location="Remote"),
                                            workplace="remote")])
        jk = self.key("Remco", "Backend Team Lead")
        self.assertEqual(self.job(jk)["passes"], 1)
        self.ingest("greenhouse", [dict(gh(13, "Backend Team Lead", company="Remco", slug="remco"),
                                        location="Eilat, Israel")])
        job = self.job(jk)
        self.assertEqual((job["location"], job["passes"]), ("Remote", 1))

    def test_vague_place_rule(self):
        for loc, wp, vague in (("Israel", "unknown", True), ("Israel", "hybrid", True), ("IL", "unknown", True),
                               ("Remote", "remote", False), ("Israel", "remote", False),
                               ("Tel Aviv, Israel", "unknown", False), ("Eilat, Israel", "unknown", False)):
            t = T.location_tier(loc, wp)
            self.assertEqual(ST._vague_place(t["tier"], t["city"], t["workplace"]), vague, (loc, wp))


# ---------------------------------------------------------------------------------------------
# 3. Jobs keyed before a repair
# ---------------------------------------------------------------------------------------------

class TestLegacyKeys(Env):
    LEGACY = "6100000000000001"

    def setUp(self):
        super().setUp()
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")

    def tearDown(self):
        try:
            self.cli("run-finish")
        finally:
            super().tearDown()

    def rekey(self, old, new):
        conn = self.db()
        conn.execute("UPDATE jobs SET job_key=?, first_seen=? WHERE job_key=?", (new, "2037-10-11T13:00:00Z", old))
        conn.execute("UPDATE postings SET job_key=? WHERE job_key=?", (new, old))
        conn.commit()
        conn.close()

    def count_jobs(self, company):
        conn = self.db()
        try:
            return ST.one(conn, "SELECT COUNT(*) AS n FROM jobs WHERE company_norm=?", (T.norm_company(company),))["n"]
        finally:
            conn.close()

    def test_a_new_board_posting_joins_the_legacy_job(self):
        self.ingest("linkedin_alert", [li(4430000102, "Vehement", "Kiosk Software Team Lead")])
        self.rekey(self.key("Vehement", "Kiosk Software Team Lead"), self.LEGACY)   # as _migrate_v16 left it
        r = self.ingest("greenhouse", [gh(21, "Kiosk Software Team Lead", company="Vehement", slug="vehement")])
        self.assertEqual((r["merged"], r["new_jobs"]), (1, 0))
        self.assertEqual(self.count_jobs("Vehement"), 1)
        self.assertEqual(self.posting("gh:vehement:21")["job_key"], self.LEGACY)
        self.assertEqual(self.job(self.LEGACY)["has_jd"], 1)                   # the board's ad reached it

    def test_the_oldest_legacy_twin_wins_and_a_current_key_comes_first(self):
        self.ingest("linkedin_alert", [li(4820000001, "Blue Sun", "Signage Systems Tech Lead")])
        cur = self.key("Blue Sun", "Signage Systems Tech Lead")
        self.rekey(cur, "aaaaaaaaaaaaaaa1")
        self.ingest("linkedin_alert", [li(4820000002, "Blue Sun", "Signage Systems Tech Lead")])   # joins it
        self.assertEqual(self.count_jobs("Blue Sun"), 1)
        conn = self.db()
        conn.execute("INSERT INTO jobs(job_key, company, company_norm, title, title_norm, status, first_seen, passes) "
                     "VALUES('bbbbbbbbbbbbbbb2', 'Blue Sun', 'bluesun', 'Signage Systems Tech Lead', "
                     "'signage systems tech lead', 'open', '2037-10-01T00:00:00Z', 1)")
        conn.commit()
        conn.close()
        self.ingest("comeet", [{"source": "comeet", "source_key": "cm:bluesun:A1", "company": "Blue Sun",
                                "title": "Signage Systems Tech Lead", "location": "Tel Aviv, Israel",
                                "workplace": "unknown", "url": "https://www.comeet.com/jobs/bluesun/A1",
                                "posted_at": None, "description": "", "li_job_id": None, "apply_url": None,
                                "extra": {}}])
        self.assertEqual(self.posting("cm:bluesun:A1")["job_key"], "bbbbbbbbbbbbbbb2")   # the oldest
        # Once a job holds today's key, a posting goes straight to it.
        conn = self.db()
        conn.execute("INSERT INTO jobs(job_key, company, company_norm, title, title_norm, status, first_seen, passes) "
                     "VALUES(?, 'Blue Sun', 'bluesun', 'Signage Systems Tech Lead', 'signage systems tech lead', 'open', "
                     "'2037-11-01T00:00:00Z', 1)", (cur,))
        conn.commit()
        conn.close()
        self.ingest("linkedin_alert", [li(4820000003, "Blue Sun", "Signage Systems Tech Lead")])
        self.assertEqual(self.posting("li:4820000003")["job_key"], cur)

    def test_agency_postings_are_never_joined(self):
        self.ingest("linkedin_alert", [li(4830000001, "Wolfram & Hart Staffing", "Backend Team Lead")])
        self.ingest("linkedin_alert", [li(4830000002, "Wolfram & Hart Staffing", "Backend Team Lead")])
        self.assertEqual(self.count_jobs("Wolfram & Hart Staffing"), 2)


# ---------------------------------------------------------------------------------------------
# 4. suggest-boards and the unsupported list
# ---------------------------------------------------------------------------------------------

class TestSuggestSkipsUnsupported(Env):
    def write_watchlist(self, data):
        path = os.path.join(self.tmp, "watchlist.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return path

    def test_unsupported_companies_are_not_suggested(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        n = 4840000100
        for company in ("Zetaco", "Kappaco"):
            self.ingest("linkedin_alert", [li(n, company, "Backend Team Lead"), li(n + 1, company, "Data Team Lead")])
            n += 2
        self.label_all()
        self.cli("run-finish")
        f = FakeFeeds([WD, SR, GH]).install()
        self.assertEqual(sorted(c["company"] for c in self.cli("suggest-boards")["candidates"]),
                         ["Kappaco", "Zetaco"])           # a feeds without WATCHLIST_PATH skips nothing
        sys.modules["feeds"].WATCHLIST_PATH = self.write_watchlist(
            {"boards": [], "unsupported": [{"company": "Zetaco Ltd", "ats_seen": "comeet", "note": "uid hidden"},
                                           "Nobodyco", 7, {"note": "no company"}]})
        r = self.cli("suggest-boards")
        self.assertEqual([c["company"] for c in r["candidates"]], ["Kappaco"])
        self.assertIn("unsupported", r["note"])
        self.assertEqual(f.calls, [])                     # no fetch without --probe

    def test_unsupported_keys_never_raise(self):
        self.assertEqual(OPS.unsupported_keys(types.SimpleNamespace()), set())
        self.assertEqual(OPS.unsupported_keys(types.SimpleNamespace(WATCHLIST_PATH=os.path.join(self.tmp, "none"))),
                         set())
        bad = os.path.join(self.tmp, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(OPS.unsupported_keys(types.SimpleNamespace(WATCHLIST_PATH=bad)), set())
        lst = self.write_watchlist([{"company": "Acme"}])          # a bare list has no unsupported key
        self.assertEqual(OPS.unsupported_keys(types.SimpleNamespace(WATCHLIST_PATH=lst)), set())

    def test_the_configured_watchlist_unsupported_names_all_parse(self):
        import feeds  # the real module: it reads watchlist.json from the config directory
        keys = OPS.unsupported_keys(feeds)
        with open(feeds.watchlist_path(), encoding="utf-8") as f:
            listed = json.load(f).get("unsupported") or []
        self.assertEqual(len(keys), len({OPS._key(T.norm_company(u["company"])) for u in listed}))
        self.assertGreaterEqual(len(keys), 1)



# ---------------------------------------------------------------------------------------------
# 5. Short reads (checker c1)
# ---------------------------------------------------------------------------------------------

class TestShortReads(GapZero):
    def test_a_page_without_jobpostings_fails_the_board(self):
        items = wd_items(21)
        for bad in ({"errorCode": "S22"}, {"total": 21}, {}):
            ps, h, _ = self.fetch(WD_BOARD, workday_site(items, fail={20: (200, bad)}), NO)
            self.assertEqual((ps, h["ok"], h["error"]), ([], False, "parser"), bad)

    def test_exact_read_is_not_partial_and_a_stub_counts_as_read(self):
        items = wd_items(30)
        ps, h, _ = self.fetch(WD_BOARD, workday_site(items), NO)
        self.assertEqual((h["ok"], len(ps), h.get("partial")), (True, 30, None))
        stub = {"bulletFields": ["R1000999"]}                       # some boards list one such item
        ps, h, _ = self.fetch(WD_BOARD, workday_site(items[:20] + [stub] + items[20:]), NO)
        self.assertEqual((h["ok"], len(ps), h.get("partial")), (True, 30, None))
        many = [dict(stub) for _ in range(3)]                       # more than max(2, total//50): not a list
        ps, h, _ = self.fetch(WD_BOARD, workday_site(items[:20] + many), NO)
        self.assertEqual((ps, h["ok"], h["error"]), ([], False, "incomplete"))
        self.assertIn("without a page", h["detail"])

    def test_a_read_a_few_short_is_partial_and_far_short_fails(self):
        items = wd_items(45)
        ps, h, _ = self.fetch(WD_BOARD, workday_site(items[:43], total=45), NO)
        self.assertEqual((h["ok"], len(ps), h.get("partial"), h["error"]), (True, 43, True, None))
        self.assertIn("43 of the 45", h["detail"])
        ps, h, _ = self.fetch(WD_BOARD, workday_site(items[:42], total=45), NO)
        self.assertEqual((ps, h["ok"], h["error"]), ([], False, "incomplete"))
        items = sr_items(103)
        ps, h, _ = self.fetch(SR_BOARD, sr_site(items[:100], total=103), NO)    # 101-103: one empty page 2
        self.assertEqual((h["ok"], len(ps), h.get("partial")), (True, 100, True))
        ps, h, _ = self.fetch(SR_BOARD, sr_site(items), NO)
        self.assertEqual((h["ok"], len(ps), h.get("partial")), (True, 103, None))


class TestPartialClosesNothing(Env):
    def test_two_partial_reads_close_nothing_and_a_full_one_does(self):
        self.finish_baseline()
        f = FakeFeeds([WD]).install()
        a, b = wd("JR8001", "Backend Team Lead"), wd("JR8002", "Data Team Lead")
        self.collect_run(f, [a, b])
        part = {"Acme": {"ok": True, "http": 200, "error": None, "count": 1, "total": 1, "partial": True,
                         "detail": "read 1 of the 2 jobs the board listed: nothing closes this run"}}
        for day in (1, 2):
            res = self.collect_run(f, [a], health=part)
            self.assertEqual((res["closed"], res["failed"]), (0, []), day)
            self.assertEqual(res["partial"], [{"company": "Acme", "detail": part["Acme"]["detail"]}])
            self.assertEqual(self.posting(b["source_key"])["status"], "open")
        for _ in (1, 2):
            res = self.collect_run(f, [a])
        self.assertEqual(self.posting(b["source_key"])["status"], "closed")
        self.assertEqual(res["partial"], [])


# ---------------------------------------------------------------------------------------------
# 6. A Workday list that names a site (checker c1)
# ---------------------------------------------------------------------------------------------

class TestWorkdayNamedListPlace(Env):
    def test_a_named_list_site_replaces_the_detail_place(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        p = wd("JR8101", "Backend Team Lead", loc="Israel, Tiberias; Israel, Eilat", desc=AD)
        self.ingest("workday", [p])
        jk = self.key("Acme", "Backend Team Lead")
        self.assertEqual((self.job(jk)["tier"], self.job(jk)["passes"]), ("out", 0))
        self.ingest("workday", [wd("JR8101", "Backend Team Lead", loc="Israel, Tel Aviv")])   # the job moved
        self.assertEqual(self.posting(p["source_key"])["location"], "Israel, Tel Aviv")
        job = self.job(jk)
        self.assertEqual((job["location"], job["tier"], job["passes"]), ("Israel, Tel Aviv", "core", 1))
        self.ingest("workday", [wd("JR8101", "Backend Team Lead", loc="Israel")])            # "2 Locations"
        self.assertEqual(self.posting(p["source_key"])["location"], "Israel, Tel Aviv")
        self.cli("run-finish")


# ---------------------------------------------------------------------------------------------
# 9. LinkedIn job ids (checker c2)
# ---------------------------------------------------------------------------------------------

class TestLinkedInIds(unittest.TestCase):
    CASES = (
        ("https://il.linkedin.com/jobs/view/team-lead-at-2000000-labs-4430000117?position=1&pageNum=0",
         "4430000117"),
        ("https://www.linkedin.com/jobs/view/4430000117/", "4430000117"),
        ("https://www.linkedin.com/jobs/view/4430000117", "4430000117"),
        ("https://www.linkedin.com/comm/jobs/view/4471234567/?trackingId=x%3D&refId=y", "4471234567"),
        ("text https://www.linkedin.com/jobs/view/4471234567 more", "4471234567"),
        ("https://www.linkedin.com/jobs/view/senior-dev-2024-4471234567/", "4471234567"),
        ("https://www.linkedin.com/jobs/view/123456-team-lead-4471234567", "4471234567"),
        ("https://www.linkedin.com/jobs/view/4471234567/apply/?x=1", "4471234567"),
        ("https://www.linkedin.com/jobs/view/lead-4471234567).", "4471234567"),
        ("https://www.linkedin.com/jobs/search/?currentJobId=4471234567&keywords=x", "4471234567"),
    )

    def test_textnorm_takes_the_id_that_ends_the_segment(self):
        for url, want in self.CASES:
            self.assertEqual(T.linkedin_job_id(url), want, url)

    def test_alerts_regex_agrees(self):
        for url, want in self.CASES[:-1]:
            m = AL._JOBID_RE.search(url)
            self.assertEqual(m.group(1) if m else None, want, url)


if __name__ == "__main__":
    unittest.main()
