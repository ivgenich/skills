"""Offline tests for the v1.14 collectors in scripts/feeds.py: Workday and SmartRecruiters.

Run from the skill dir:  python3 tests/run_tests.py v114_feeds
Nothing here touches the network: urlopen is replaced by a fake server (FakeNet).

Fixtures: invented payloads in the shapes the live APIs return (fictional companies, made-up ids):
  src_workday_facets.json          Hooli's first page: nested facets; the country facet is locationHierarchy1
  src_workday_facets_sites.json    Vandelay Industries: no country facet, Israeli `locations` values only
  src_workday_facets_country.json  Soylent: a top-level "Country" facet; a state facet reads Israeli
  src_workday_page.json            a Hooli Israel page, 6 jobs ("total" set to the jobs listed)
  src_workday_detail.json          Hooli detail: two Israeli sites
  src_workday_detail_abroad.json   Tyrell detail: first site Antwerp (BE), then Haifa
  src_smartrecruiters_list.json    Massive Dynamic country=il list, 3 postings ("totalFound" 3)
  src_smartrecruiters_detail.json  Massive Dynamic detail of its first posting
"""
from __future__ import annotations

import copy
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

import feeds  # noqa: E402

POSTING_KEYS = {"source", "source_key", "company", "title", "location", "workplace", "url",
                "posted_at", "description", "li_job_id", "apply_url", "extra"}
WD_SK = r"^wd:[^:\s]+:\S+$"            # store.SK_RX["workday"] (common.md v1.14)
SR_SK = r"^sr:[^:\s]+:\S+$"            # store.SK_RX["smartrecruiters"]
WD_BOARD = {"company": "Hooli", "ats": "workday", "slug": "hooli/wd5/HooliCareers"}
WD_SITES = {"company": "Vandelay Industries", "ats": "workday", "slug": "vandelay/wd5/VandelayCareers"}
SR_BOARD = {"company": "Massive Dynamic", "ats": "smartrecruiters", "slug": "MassiveDynamic"}
IL_COUNTRY = ("locationHierarchy1", ["f2e7df2a0d8e3d49b4a3bff5d6513f1f"])     # Hooli's Israel value


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class FakeResp:
    def __init__(self, body, status=200):
        self._b = body.encode("utf-8")
        self.status = status
        self.headers = email.message.Message()
        self.headers["Content-Type"] = "application/json; charset=utf-8"

    def read(self, n=-1):
        return self._b

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeNet:
    """Fake urlopen. handler(method, url, body_json) -> (status, payload) or an exception;
    payload is JSON-encoded unless it is a str. Records (method, url, body) in calls."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.headers = []
        self.mu = threading.Lock()

    def __call__(self, req, timeout=None):
        url = req.full_url
        body = json.loads(req.data.decode("utf-8")) if req.data else None
        with self.mu:
            self.calls.append((req.get_method(), url, body))
            self.headers.append(dict(req.header_items()))
        res = self.handler(req.get_method(), url, body)
        if isinstance(res, Exception):
            raise res
        status, payload = res
        text = payload if isinstance(payload, str) else json.dumps(payload)
        if status != 200:
            hdrs = email.message.Message()
            raise urllib.error.HTTPError(url, status, "err", hdrs, io.BytesIO(text.encode("utf-8")))
        return FakeResp(text)

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]

    def gets(self):
        return [c for c in self.calls if c[0] == "GET"]


def wd_items(n, start=0):
    """n distinct Israel-list items cloned from the recorded page, each with its own requisition id."""
    base = load("src_workday_page.json")["jobPostings"]
    out = []
    for i in range(start, start + n):
        b = copy.deepcopy(base[i % len(base)])
        old, new = b["bulletFields"][0], "JR%07d" % (3000000 + i)
        b["externalPath"] = b["externalPath"].replace(old, new)
        b["bulletFields"] = [new]
        out.append(b)
    return out


def workday_site(items, total=None, facets=None, fail=None, detail=None, later_total=0, ignore_offset=False):
    """Handler for one Workday tenant. A POST without facets answers the facet payload; a POST with
    facets answers the slice of `items` at its offset, with `total` on offset 0 only (later pages
    say `later_total`, as Workday does); a GET answers detail(url) (default: the Hooli detail).
    fail: {offset: (status, payload) | exception} for the list pages."""
    facets = load("src_workday_facets.json") if facets is None else facets
    total = len(items) if total is None else total
    fail = fail or {}

    def handler(method, url, body):
        if method == "POST":
            if not body.get("appliedFacets"):
                return 200, facets
            off = body["offset"]
            if off in fail:
                return fail[off]
            page = items[0 if ignore_offset else off:][:body["limit"]]
            return 200, {"total": total if off == 0 else later_total, "jobPostings": page, "facets": []}
        if detail is not None:
            return detail(url)
        return 200, load("src_workday_detail.json")
    return handler


def sr_site(items, total=None, fail=None, detail=None):
    total = len(items) if total is None else total
    fail = fail or {}

    def handler(method, url, body):
        if "/postings?" in url:
            off = int(re.search(r"offset=(\d+)", url).group(1))
            if off in fail:
                return fail[off]
            lim = int(re.search(r"limit=(\d+)", url).group(1))
            return 200, {"offset": off, "limit": lim, "totalFound": total, "content": items[off:off + lim]}
        if detail is not None:
            return detail(url)
        return 200, load("src_smartrecruiters_detail.json")
    return handler


def sr_items(n):
    base = load("src_smartrecruiters_list.json")["content"]
    out = []
    for i in range(n):
        b = copy.deepcopy(base[i % len(base)])
        b["id"] = str(744000100000000 + i)
        out.append(b)
    return out


class GapZero(unittest.TestCase):
    """No pacing in tests; the detail constants restored after each test."""

    def setUp(self):
        self._saved = {k: getattr(feeds, k) for k in ("HOST_GAP_S", "DETAIL_CAP", "DETAIL_BUDGET_S",
                                                     "DETAIL_STOP_AFTER", "WORKDAY_MAX_PAGES", "MAX_PARALLEL")}
        feeds.HOST_GAP_S = 0

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(feeds, k, v)

    def fetch(self, board, handler, want_detail=None, **kw):
        net = FakeNet(handler)
        with mock.patch.object(feeds.urllib.request, "urlopen", net):
            ps, h = feeds.fetch_board(board, 20, want_detail, **kw)
        return ps, h, net


NO = (lambda p: False)   # want_detail that never asks for an ad


# =============================================================== Workday facets

class TestWorkdayFacets(unittest.TestCase):
    def test_nested_country_facet_wins(self):
        sel = feeds.workday_region_facet(load("src_workday_facets.json")["facets"])
        self.assertEqual((sel["param"], sel["ids"], sel["kind"], sel["values"]),
                         (IL_COUNTRY[0], IL_COUNTRY[1], "country", ["Israel"]))

    def test_top_level_country_facet_beats_a_state_and_the_sites(self):
        sel = feeds.workday_region_facet(load("src_workday_facets_country.json")["facets"])
        self.assertEqual((sel["param"], sel["ids"], sel["kind"]), ("Country", ["433c78dde842052668ecf4efa4b843f0"], "country"))

    def test_israeli_sites_together_when_there_is_no_country_facet(self):
        sel = feeds.workday_region_facet(load("src_workday_facets_sites.json")["facets"])
        self.assertEqual((sel["param"], sel["kind"]), ("locations", "location"))
        self.assertEqual(sel["values"], ["Office - Israel - Haifa", "Office - Israel - Herzliya",
                                         "Office - Israel - Tel Aviv", "Remote - Israel", "Ramat Gan, Israel"])
        self.assertEqual(len(sel["ids"]), 5)

    def test_country_facet_without_israel_falls_back_to_the_sites(self):
        data = load("src_workday_facets.json")
        for f in data["facets"]:
            for sub in f.get("values") or []:
                if sub.get("facetParameter") == "locationHierarchy1":
                    sub["values"] = [v for v in sub["values"] if v["descriptor"] != "Israel"]
        sel = feeds.workday_region_facet(data["facets"])
        self.assertEqual((sel["param"], sel["kind"], len(sel["ids"])), ("locations", "location", 5))

    def test_no_israel_value_or_only_a_non_place_facet_is_none(self):
        data = load("src_workday_facets.json")
        drop = re.compile("Israel")
        for f in data["facets"]:
            for sub in f.get("values") or []:
                if sub.get("values"):
                    sub["values"] = [v for v in sub["values"] if not drop.search(v["descriptor"])]
        self.assertIsNone(feeds.workday_region_facet(data["facets"]))
        data["facets"][0]["values"].append({"descriptor": "Israel R&D", "id": "x1", "count": 9})   # jobFamilyGroup
        self.assertIsNone(feeds.workday_region_facet(data["facets"]))
        for bad in (None, [], {}, "x", [1, None, "y"]):
            self.assertIsNone(feeds.workday_region_facet(bad))

    def test_values_nested_deeper_are_walked(self):
        facets = [{"facetParameter": "locationMainGroup", "values": [
            {"facetParameter": "regions", "descriptor": "Regions", "values": [
                {"facetParameter": "locationCountry", "descriptor": "Country", "values": [
                    {"descriptor": "Germany", "id": "de", "count": 4},
                    {"descriptor": "Israel", "id": "il", "count": 7}]}]}]}]
        sel = feeds.workday_region_facet(facets)
        self.assertEqual((sel["param"], sel["ids"], sel["kind"]), ("locationCountry", ["il"], "country"))


# =============================================================== Workday ids, dates

class TestWorkdayIdsAndDates(unittest.TestCase):
    def test_job_id_rule(self):
        cases = [
            ({"externalPath": "/job/Israel-Haifa/QA-Automation-Engineer--Payments_JR1000108",
              "bulletFields": ["JR1000108"]}, "JR1000108"),
            ({"externalPath": "/job/Office---Israel---Tel-Aviv/Principal-DevOps-Engineer_JR-000101",
              "bulletFields": ["JR-000101"]}, "JR-000101"),
            ({"externalPath": "/job/Haifa/Quality-Program-Lead_400123-1", "bulletFields": ["400123"]}, "400123"),
            # a re-posted copy without bulletFields: the tail without its "-N"
            ({"externalPath": "/job/Israel-Tel-Aviv/Embedded-Engineer_JR1000106-1"}, "JR1000106"),
            ({"externalPath": "/job/LyonFRA/Field-Service-Technician_R1000101", "bulletFields": []}, "R1000101"),
            # a date or a place in bulletFields is never the id; the path's tail is
            ({"externalPath": "/job/Tel-Aviv/Team-Lead_R55501", "bulletFields": ["2037-11-01", "Israel, Tel Aviv"]},
             "R55501"),
            ({"externalPath": "/job/Tel-Aviv/Team-Lead_R55501", "bulletFields": ["2037"]}, "R55501"),
            # no "_<id>" anywhere: the last segment
            ({"externalPath": "/job/Tel-Aviv/Engineering-Manager"}, "Engineering-Manager"),
        ]
        for item, want in cases:
            self.assertEqual(feeds.workday_job_id(item), want, item)

    def test_posted_on(self):
        today = dt.date(2037, 11, 3)
        for text, want in (("Posted Today", "2037-11-03"), ("Posted Yesterday", "2037-11-02"),
                           ("Posted 2 Days Ago", "2037-11-01"), ("Posted 1 Day Ago", "2037-11-02"),
                           ("posted 29 days ago", "2037-10-05"), ("Posted 30+ Days Ago", None),
                           ("", None), (None, None), ("Today", None), ("Posted last week", None)):
            self.assertEqual(feeds.workday_posted_on(text, today), want, text)
        self.assertEqual(feeds.workday_posted_on("Posted Today"), dt.datetime.now(dt.timezone.utc).date().isoformat())


# =============================================================== Workday parse + detail

class TestWorkdayParse(unittest.TestCase):
    def setUp(self):
        self.items = load("src_workday_page.json")["jobPostings"]
        self.ps, self.n = feeds.parse_workday(self.items, WD_BOARD, today=dt.date(2031, 3, 12))
        self.by = {p["source_key"].split(":")[-1]: p for p in self.ps}

    def test_page_postings(self):
        self.assertEqual((len(self.ps), self.n), (6, 6))
        for p in self.ps:
            self.assertEqual(set(p), POSTING_KEYS)
            self.assertEqual((p["source"], p["company"], p["description"], p["extra"]["region"]), ("workday", "Hooli", "", "in"))
            self.assertRegex(p["source_key"], WD_SK)
            self.assertTrue(p["source_key"].startswith("wd:hooli/wd5/HooliCareers:"))
            self.assertRegex(p["url"], r"^https://hooli\.wd5\.myworkdayjobs\.com/HooliCareers/job/[^?#\s]+$")
            self.assertIsNone(p["li_job_id"])
            self.assertTrue(p["location"])
        self.assertEqual(sorted(self.by), ["JR1000101", "JR1000102", "JR1000104", "JR1000105", "JR1000106", "JR1000108"])
        self.assertEqual(self.by["JR1000106"]["url"], "https://hooli.wd5.myworkdayjobs.com/HooliCareers"
                                                      "/job/Israel-Tel-Aviv/Payment-Terminal-Firmware-Engineer_JR1000106-1")

    def test_locations(self):
        self.assertEqual(self.by["JR1000101"]["location"], "Israel, Tel Aviv")
        self.assertNotIn("locations", self.by["JR1000101"]["extra"])
        two = self.by["JR1000108"]                                        # "2 Locations"
        self.assertEqual((two["location"], two["extra"]["locations"]), ("Israel", ["2 Locations"]))
        abroad = dict(self.items[0], locationsText="US, CA, Santa Clara")   # a place abroad listed first
        p = feeds.parse_workday([abroad], WD_BOARD)[0][0]
        self.assertEqual((p["location"], p["extra"]["locations"], p["extra"]["region"]),
                         ("Israel", ["US, CA, Santa Clara"], "in"))
        bare = {k: v for k, v in self.items[0].items() if k != "locationsText"}
        p = feeds.parse_workday([bare], WD_BOARD)[0][0]
        self.assertEqual(p["location"], "Israel")
        self.assertNotIn("locations", p["extra"])

    def test_dates_from_the_list(self):
        self.assertEqual((self.by["JR1000101"]["posted_at"], self.by["JR1000101"]["extra"]["date_source"]),
                         ("2031-03-12", "card_age"))
        y = [p for p in self.ps if p["extra"]["posted_on"] == "Posted Yesterday"][0]
        self.assertEqual(y["posted_at"], "2031-03-11")
        old = dict(self.items[0], postedOn="Posted 30+ Days Ago")
        p = feeds.parse_workday([old], WD_BOARD)[0][0]
        self.assertIsNone(p["posted_at"])
        self.assertNotIn("date_source", p["extra"])

    def test_duplicates_and_junk(self):
        copy_ = dict(self.items[0], externalPath=self.items[0]["externalPath"] + "-1")   # a re-posted copy
        ps, n = feeds.parse_workday([self.items[0], copy_, {"title": "x"}, {"externalPath": "/job/a_R123456"}, "junk",
                                     dict(self.items[1], title="  ")], WD_BOARD)
        self.assertEqual((len(ps), n), (1, 6))
        with self.assertRaises(ValueError):
            feeds.parse_workday({"jobPostings": []}, WD_BOARD)
        with self.assertRaises(ValueError):
            feeds.parse_workday(self.items, {"company": "X", "slug": "hooli"})

    def test_detail_two_israeli_sites(self):
        info = load("src_workday_detail.json")["jobPostingInfo"]
        q = feeds.workday_with_detail(self.by["JR1000108"], info)
        self.assertEqual(set(q), POSTING_KEYS)
        # both Israeli sites are named: the scan's filter takes the best place (Tel Aviv), not Haifa
        self.assertEqual(q["location"], "Israel, Haifa; Israel, Tel Aviv")
        self.assertNotIn("locations", q["extra"])
        self.assertEqual((q["posted_at"], q["extra"]["date_source"]), ("2031-03-12", "published"))
        self.assertEqual((q["extra"]["req_id"], q["extra"]["time_type"], q["extra"]["region"]), ("JR1000108", "Full time", "in"))
        self.assertGreater(len(q["description"]), 1500)
        self.assertNotRegex(q["description"], r"<\s*/?\s*(p|div|li|ul|span|br|b)\b")
        # each requirement keeps its own line (Hooli wraps them as <li><p>, which loses the "- ")
        self.assertIn("\nWhat you bring:\n", q["description"])
        self.assertIn("\n\nStrong test automation skills in Python\n\n", q["description"])
        self.assertEqual((q["source_key"], q["url"], q["title"]),
                         (self.by["JR1000108"]["source_key"], self.by["JR1000108"]["url"], self.by["JR1000108"]["title"]))

    def test_detail_first_site_abroad(self):
        info = load("src_workday_detail_abroad.json")["jobPostingInfo"]       # Tyrell: Antwerp (BE), then Haifa
        q = feeds.workday_with_detail(self.by["JR1000108"], info)
        self.assertEqual((q["location"], q["extra"]["locations"]), ("Haifa", ["Antwerp"]))
        self.assertEqual(q["posted_at"], "2031-03-06")
        none_il = dict(info, location="Antwerp", additionalLocations=["Ghent"])
        q = feeds.workday_with_detail(self.by["JR1000108"], none_il)
        self.assertEqual((q["location"], q["extra"]["locations"], q["extra"]["region"]), ("Israel", ["Antwerp", "Ghent"], "in"))

    def test_detail_israeli_sites_joined_within_cap(self):
        info = load("src_workday_detail.json")["jobPostingInfo"]
        p = self.by["JR1000108"]
        mixed = dict(info, location="Caesarea, Israel", additionalLocations=["Berlin, Germany", "Tel Aviv-Yafo, Israel",
                                                                             "Caesarea, Israel"])
        q = feeds.workday_with_detail(p, mixed)
        self.assertEqual((q["location"], q["extra"]["locations"]),
                         ("Caesarea, Israel; Tel Aviv-Yafo, Israel", ["Berlin, Germany"]))
        sites = ["Israel, Site Number %02d" % i for i in range(12)]          # 22 chars each
        q = feeds.workday_with_detail(p, dict(info, location=sites[0], additionalLocations=sites[1:]))
        self.assertLessEqual(len(q["location"]), feeds.MAX_LOCATION)
        self.assertEqual(q["location"], "; ".join(sites[:8]))                 # 8 * 22 + 7 * 2 = 190
        self.assertEqual(q["extra"]["locations"], sites[8:])

    def test_detail_workplace_and_missing_parts(self):
        info = load("src_workday_detail.json")["jobPostingInfo"]
        p = self.by["JR1000108"]
        for rt, want in (("Hybrid", "hybrid"), ("Fully Remote", "remote"), ("On-site", "onsite"), ("No", "unknown")):
            self.assertEqual(feeds.workday_with_detail(p, dict(info, remoteType=rt))["workplace"], want, rt)
        self.assertEqual(feeds.workday_with_detail(dict(p, workplace="hybrid"), dict(info, remoteType="No"))["workplace"],
                         "hybrid")                                       # no word for it: the list's stays
        q = feeds.workday_with_detail(p, {k: v for k, v in info.items() if k != "startDate"})
        self.assertEqual((q["posted_at"], q["extra"]["date_source"]), ("2031-03-12", "card_age"))
        for bad in (None, {}, dict(info, jobDescription="<p> </p>")):
            with self.assertRaises(ValueError):
                feeds.workday_with_detail(p, bad)


# =============================================================== Workday fetch (list)

class TestWorkdayFetch(GapZero):
    def test_paging_reads_the_first_page_total(self):
        items = wd_items(45)
        ps, h, net = self.fetch(WD_BOARD, workday_site(items), NO)
        self.assertTrue(h["ok"], h)
        self.assertEqual((h["http"], h["error"], h["total"], h["count"], len(ps)), (200, None, 45, 45, 45))
        posts = net.posts()
        self.assertEqual([b["offset"] for _, _, b in posts], [0, 0, 20, 40])       # facets, then 3 pages
        self.assertEqual(posts[0][2]["appliedFacets"], {})
        self.assertTrue(all(b["appliedFacets"] == {IL_COUNTRY[0]: IL_COUNTRY[1]} and b["limit"] == 20
                            and b["searchText"] == "" for _, _, b in posts[1:]))
        self.assertTrue(all(u == "https://hooli.wd5.myworkdayjobs.com/wday/cxs/hooli/HooliCareers/jobs"
                            for _, u, _ in posts))
        self.assertEqual(net.gets(), [])
        self.assertEqual(h["facet"], {"param": "locationHierarchy1", "kind": "country", "values": ["Israel"]})
        self.assertEqual(h["details"], {"wanted": 0, "fetched": 0, "failed": 0, "skipped": 0})
        self.assertEqual(len({p["source_key"] for p in ps}), 45)
        hdr = {k.lower(): v for k, v in net.headers[1].items()}
        self.assertEqual((hdr["content-type"], hdr["user-agent"]), ("application/json", feeds.UA))

    def test_exact_multiple_of_the_page_size_stops_without_an_extra_page(self):
        ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(40)), NO)
        self.assertEqual((h["ok"], len(ps), len(net.posts())), (True, 40, 3))

    def test_a_failed_or_unparseable_page_fails_the_board(self):
        for bad, err in (((500, "oops"), "http 500"), ((429, "slow down"), "http 429"),
                         ((200, "<html>maintenance</html>"), "parser"), ((200, {"jobPostings": "x"}), "parser"),
                         (urllib.error.URLError("reset"), "network")):
            ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(45), fail={20: bad}), NO)
            self.assertEqual((ps, h["ok"], h["count"]), ([], False, 0), bad)
            self.assertTrue(h["error"].startswith(err), (bad, h))
        ps, h, _ = self.fetch(WD_BOARD, workday_site(wd_items(45), fail={20: (429, "")}), NO)
        self.assertEqual(h["http"], 429)

    def test_facet_request_failure_fails_the_board(self):
        ps, h, net = self.fetch(WD_BOARD, lambda m, u, b: (503, "down"), NO)
        self.assertEqual((ps, h["ok"], h["error"], h["http"], len(net.calls)), ([], False, "http 503", 503, 1))

    def test_no_israel_facet_fails_never_an_empty_success(self):
        facets = load("src_workday_facets_sites.json")
        for f in facets["facets"]:
            for sub in f.get("values") or []:
                if sub.get("values"):
                    sub["values"] = [v for v in sub["values"] if "Israel" not in v["descriptor"]]
        ps, h, net = self.fetch(WD_SITES, workday_site([], facets=facets), NO)
        self.assertEqual((ps, h["ok"], h["error"], len(net.calls)), ([], False, "no region facet", 1))
        ps, h, net = self.fetch(WD_SITES, workday_site([], facets={"total": 5, "jobPostings": []}), NO)
        self.assertEqual((h["ok"], h["error"]), (False, "no region facet"))

    def test_a_board_whose_region_value_disappeared_is_an_empty_success(self):
        # Workday lists only facet values that have jobs: when the facet of the last good read is
        # still there without a region value, the board has no region jobs (mark_missing closes them).
        facets = load("src_workday_facets.json")
        for f in facets["facets"]:
            for sub in f.get("values") or []:
                if sub.get("values"):
                    sub["values"] = [v for v in sub["values"] if "Israel" not in v["descriptor"]]
        ps, h, net = self.fetch(dict(WD_BOARD, _last_region_facet=IL_COUNTRY[0]), workday_site([], facets=facets), NO)
        self.assertEqual((ps, h["ok"], h["error"], h["count"], len(net.calls)), ([], True, None, 0, 1))
        self.assertEqual(h["facet"], {"param": IL_COUNTRY[0], "kind": "empty", "values": []})
        # A facet the board no longer has (a changed layout) still fails, as does no earlier facet.
        for board in (dict(WD_BOARD, _last_region_facet="locationCountry"), WD_BOARD):
            ps, h, net = self.fetch(board, workday_site([], facets=facets), NO)
            self.assertEqual((ps, h["ok"], h["error"]), ([], False, "no region facet"))

    def test_places_facet_board(self):
        ps, h, net = self.fetch(WD_SITES, workday_site(wd_items(3), facets=load("src_workday_facets_sites.json")), NO)
        self.assertTrue(h["ok"], h)
        applied = net.posts()[1][2]["appliedFacets"]
        self.assertEqual(list(applied), ["locations"])
        self.assertEqual(len(applied["locations"]), 5)
        self.assertTrue(all(p["url"].startswith("https://vandelay.wd5.myworkdayjobs.com/VandelayCareers/job/")
                            for p in ps))

    def test_api_total_zero_is_an_empty_success_only_when_stated(self):
        ps, h, net = self.fetch(WD_BOARD, workday_site([], total=0), NO)
        self.assertEqual((ps, h["ok"], h["count"], h["error"], len(net.posts())), ([], True, 0, None, 2))
        # total 0 next to listed jobs, a missing or odd total: not a usable list
        for total in (0, None, -1, "12", True):
            items = wd_items(3)

            def handler(m, u, b, items=items, total=total):
                if not b.get("appliedFacets"):
                    return 200, load("src_workday_facets.json")
                return 200, {"total": total, "jobPostings": items}
            ps, h, _ = self.fetch(WD_BOARD, handler, NO)
            self.assertEqual((ps, h["ok"], h["error"]), ([], False, "parser"), total)

    def test_page_cap(self):
        ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(20), total=60 * 20 + 1), NO)
        self.assertEqual((ps, h["ok"], h["error"], len(net.posts())), ([], False, "too many pages", 2))
        feeds.WORKDAY_MAX_PAGES = 2                                         # pages shorter than asked for
        items = wd_items(40)

        def short_pages(m, u, b):
            if not b.get("appliedFacets"):
                return 200, load("src_workday_facets.json")
            return 200, {"total": 40 if b["offset"] == 0 else 0, "jobPostings": items[b["offset"]:b["offset"] + 10]}
        ps, h, net = self.fetch(WD_BOARD, short_pages, NO)
        self.assertEqual((ps, h["ok"], h["error"]), ([], False, "too many pages"))
        self.assertEqual([b["offset"] for _, _, b in net.posts()], [0, 0, 10])   # facets + the 2 pages allowed

    def test_a_list_cut_short_fails_but_a_job_gone_mid_read_does_not(self):
        items = wd_items(45)
        ps, h, _ = self.fetch(WD_BOARD, workday_site(items[:20], total=45), NO)   # pages after 20 come back empty
        self.assertEqual((ps, h["ok"], h["error"]), ([], False, "incomplete"))
        self.assertIn("20 of the 45", h["detail"])
        ps, h, _ = self.fetch(WD_BOARD, workday_site(items[:43], total=45), NO)   # 2 closed while paging
        self.assertEqual((h["ok"], len(ps)), (True, 43))
        ps, h, _ = self.fetch(WD_BOARD, workday_site(items, ignore_offset=True), NO)   # offset ignored: page 1 again
        self.assertEqual((ps, h["ok"], h["error"]), ([], False, "incomplete"))

    def test_bad_slug_is_a_config_error_without_requests(self):
        for slug in ("hooli", "hooli/wd5", "hooli/x5/Site", "hoo li/wd5/Site", "a/wd5/b/c", "", None):
            ps, h, net = self.fetch(dict(WD_BOARD, slug=slug), workday_site([]), NO)
            self.assertEqual((ps, h["ok"], h["error"], net.calls), ([], False, "config", []), slug)
            self.assertIn("details", h)


# =============================================================== detail requests

class TestDetails(GapZero):
    def test_want_detail_none_asks_for_every_posting(self):
        ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(6)))
        self.assertTrue(h["ok"], h)
        self.assertEqual(h["details"], {"wanted": 6, "fetched": 6, "failed": 0, "skipped": 0})
        self.assertTrue(all(len(p["description"]) > 500 for p in ps))
        for _, url, body in net.gets():
            self.assertIsNone(body)
            self.assertRegex(url, r"^https://hooli\.wd5\.myworkdayjobs\.com/wday/cxs/hooli/HooliCareers"
                                  r"/job/[^/]+/[^?]+_JR3\d{6}(-1)?$")

    def test_a_rejecting_or_raising_want_detail_fetches_nothing(self):
        def boom(p):
            raise RuntimeError("no db here")
        for want in (NO, boom, lambda p: None):
            ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(6)), want)
            self.assertTrue(h["ok"], h)
            self.assertEqual(h["details"], {"wanted": 0, "fetched": 0, "failed": 0, "skipped": 0})
            self.assertEqual((net.gets(), {p["description"] for p in ps}), ([], {""}))

    def test_want_detail_sees_each_listed_posting_before_its_request(self):
        seen = []

        def want(p):
            seen.append(p)
            p["extra"]["mutated"] = True                     # a copy: the posting itself is untouched
            return p["source_key"].endswith(("0000", "0002"))
        ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(4)), want)
        self.assertEqual(len(seen), 4)
        for p in seen:
            self.assertEqual(set(p), POSTING_KEYS)
            self.assertEqual(p["description"], "")
        self.assertEqual(h["details"], {"wanted": 2, "fetched": 2, "failed": 0, "skipped": 0})
        self.assertEqual(len(net.gets()), 2)
        self.assertTrue(all("mutated" not in p["extra"] for p in ps))
        done = {p["source_key"][-7:] for p in ps if p["description"]}
        self.assertEqual(done, {"3000000", "3000002"})

    def test_cap_takes_the_newest_postings(self):
        feeds.DETAIL_CAP = 2
        items = wd_items(5)
        ages = ["Posted 5 Days Ago", "Posted Today", "Posted 30+ Days Ago", "Posted Yesterday", "Posted Today"]
        for it, age in zip(items, ages):
            it["postedOn"] = age
        ps, h, net = self.fetch(WD_BOARD, workday_site(items, detail=lambda u: (
            200, dict(load("src_workday_detail.json"), jobPostingInfo={
                k: v for k, v in load("src_workday_detail.json")["jobPostingInfo"].items() if k != "startDate"}))))
        self.assertEqual(h["details"], {"wanted": 5, "fetched": 2, "failed": 0, "skipped": 3})
        got = sorted(p["source_key"][-7:] for p in ps if p["description"])
        self.assertEqual(got, ["3000001", "3000004"])                  # the two posted today

    def test_budget_spent_means_description_empty_and_skipped(self):
        feeds.DETAIL_BUDGET_S = 0
        ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(6)))
        self.assertTrue(h["ok"], h)
        self.assertEqual(h["details"], {"wanted": 6, "fetched": 0, "failed": 0, "skipped": 6})
        self.assertEqual((net.gets(), {p["description"] for p in ps}, len(ps)), ([], {""}, 6))
        # a deadline already passed (fetch_all's shared one) does the same
        feeds.DETAIL_BUDGET_S = 150
        ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(6)), None, _deadline=time.monotonic() - 1)
        self.assertEqual((h["details"]["skipped"], net.gets()), (6, []))

    def test_a_failed_detail_keeps_the_board_ok(self):
        calls = []

        def detail(url):
            calls.append(url)
            return (500, "x") if len(calls) == 1 else (200, load("src_workday_detail.json"))
        ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(4), detail=detail))
        self.assertEqual((h["ok"], h["error"], h["http"], h["count"]), (True, None, 200, 4))
        self.assertEqual(h["details"], {"wanted": 4, "fetched": 3, "failed": 1, "skipped": 0})
        self.assertEqual(h["details_error"], "http 500")
        self.assertEqual(sum(1 for p in ps if p["description"]), 3)
        for bad in ((200, "{}"), (200, "not json"), (200, {"jobPostingInfo": {"jobDescription": ""}}),
                    urllib.error.URLError("down")):
            ps, h, _ = self.fetch(WD_BOARD, workday_site(wd_items(2), detail=lambda u, bad=bad: bad))
            self.assertEqual((h["ok"], h["details"]["failed"], h["details"]["fetched"]), (True, 2, 0), bad)

    def test_failures_in_a_row_and_429_stop_the_board_details(self):
        ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(6), detail=lambda u: (502, "")))
        self.assertEqual(h["details"], {"wanted": 6, "fetched": 0, "failed": 3, "skipped": 3})
        self.assertTrue(h["ok"])
        ps, h, net = self.fetch(WD_BOARD, workday_site(wd_items(6), detail=lambda u: (429, "")))
        self.assertEqual(h["details"], {"wanted": 6, "fetched": 0, "failed": 1, "skipped": 5})
        self.assertEqual(len(net.gets()), 1)

    def test_fetch_all_shares_one_deadline(self):
        feeds.MAX_PARALLEL = 1                                    # boards run one after the other
        clock = [1000.0]

        def detail(url):
            clock[0] += 60                                        # every detail takes a minute
            return 200, load("src_workday_detail.json")
        b2 = dict(WD_SITES)
        net = FakeNet(lambda m, u, b: workday_site(wd_items(6), detail=detail)(m, u, b) if "hooli" in u
                      else workday_site(wd_items(6, 100), facets=load("src_workday_facets_sites.json"),
                                        detail=detail)(m, u, b))
        with mock.patch.object(feeds.urllib.request, "urlopen", net), \
                mock.patch.object(feeds, "_GATE", feeds._HostGate()), \
                mock.patch.object(feeds.time, "monotonic", lambda: clock[0]):
            ps, health = feeds.fetch_all([WD_BOARD, b2])
        first, second = health["Hooli"], health["Vandelay Industries"]
        self.assertEqual(first["details"], {"wanted": 6, "fetched": 3, "failed": 0, "skipped": 3})
        self.assertEqual(second["details"], {"wanted": 6, "fetched": 0, "failed": 0, "skipped": 6})
        self.assertTrue(first["ok"] and second["ok"])
        self.assertEqual(len(ps), 12)

    def test_want_detail_calls_never_overlap(self):
        lock, active, peak = threading.Lock(), [0], [0]

        def want(p):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.002)
            with lock:
                active[0] -= 1
            return False
        boards = [dict(WD_BOARD, company="N%d" % i, slug="hooli%d/wd5/Site" % i) for i in range(4)]
        net = FakeNet(workday_site(wd_items(10)))
        with mock.patch.object(feeds.urllib.request, "urlopen", net):
            ps, health = feeds.fetch_all(boards, want_detail=want)
        self.assertTrue(all(h["ok"] for h in health.values()), health)
        self.assertEqual(len(ps), 40)
        self.assertEqual(peak[0], 1)


# =============================================================== SmartRecruiters

class TestSmartRecruiters(GapZero):
    def test_parse_list(self):
        data = load("src_smartrecruiters_list.json")
        ps, n = feeds.parse_smartrecruiters(data["content"], SR_BOARD)
        self.assertEqual((len(ps), n), (3, 3))
        by = {p["source_key"].split(":")[-1]: p for p in ps}
        for p in ps:
            self.assertEqual(set(p), POSTING_KEYS)
            self.assertRegex(p["source_key"], SR_SK)
            self.assertEqual((p["source"], p["company"], p["description"], p["extra"]["region"]),
                             ("smartrecruiters", "Massive Dynamic", "", "in"))
            self.assertEqual(p["url"], "https://jobs.smartrecruiters.com/MassiveDynamic/" + p["source_key"].split(":")[-1])
            self.assertEqual(p["extra"]["date_source"], "published")
        a = by["744000000000103"]
        self.assertEqual((a["title"], a["location"], a["workplace"], a["posted_at"]),
                         ("Principal Storage Engineer", "Herzliya, Israel", "hybrid", "2031-03-12T07:41:18.274Z"))
        self.assertEqual((a["extra"]["ref_number"], a["extra"]["company_published"], a["extra"]["employment_type"]),
                         ("JB0000101", "Massive Dynamic", "Full-time"))
        self.assertEqual(by["744000000000102"]["workplace"], "unknown")       # neither flag: not said
        self.assertEqual(by["744000000000101"]["location"], "Tel Aviv-Yafo, Tel Aviv District, Israel")
        item = dict(data["content"][1], location={"city": "Tel Aviv", "country": "il", "remote": True})
        p = feeds.parse_smartrecruiters([item], SR_BOARD)[0][0]
        self.assertEqual((p["location"], p["workplace"]), ("Tel Aviv, IL", "remote"))
        p = feeds.parse_smartrecruiters([dict(data["content"][1], name="Team Lead (Hybrid)")], SR_BOARD)[0][0]
        self.assertEqual(p["workplace"], "hybrid")
        p = feeds.parse_smartrecruiters([data["content"][0]], {"slug": "MassiveDynamic"})[0][0]
        self.assertEqual(p["company"], "Massive Dynamic")                       # from the payload when the board has none

    def test_junk_items(self):
        good = load("src_smartrecruiters_list.json")["content"][0]
        ps, n = feeds.parse_smartrecruiters([good, dict(good), {"name": "x"}, dict(good, id="1 2"),
                                             dict(good, id="9", name=""), None], SR_BOARD)
        self.assertEqual((len(ps), n), (1, 6))
        with self.assertRaises(ValueError):
            feeds.parse_smartrecruiters({"content": []}, SR_BOARD)

    def test_foreign_posting_dropped_and_never_detailed(self):
        items = copy.deepcopy(load("src_smartrecruiters_list.json")["content"])
        items[2]["location"] = {"city": "Austin", "region": "TX", "country": "us", "remote": False,
                                "fullLocation": "Austin, TX, United States"}
        asked = []
        ps, h, net = self.fetch(SR_BOARD, sr_site(items), lambda p: asked.append(p["source_key"]) or True)
        self.assertEqual((h["ok"], h["total"], h["count"], len(ps)), (True, 3, 2, 2))
        self.assertNotIn("sr:MassiveDynamic:" + items[2]["id"], [p["source_key"] for p in ps])
        self.assertEqual(len(asked), 2)
        self.assertEqual(h["details"], {"wanted": 2, "fetched": 2, "failed": 0, "skipped": 0})

    def test_list_and_detail_requests(self):
        ps, h, net = self.fetch(SR_BOARD, sr_site(load("src_smartrecruiters_list.json")["content"]))
        self.assertTrue(h["ok"], h)
        self.assertEqual((h["http"], h["total"], h["count"]), (200, 3, 3))
        urls = [u for _, u, _ in net.calls]
        self.assertEqual(urls[0], "https://api.smartrecruiters.com/v1/companies/MassiveDynamic/postings"
                                  "?limit=100&offset=0&country=il")
        self.assertEqual(sorted(urls[1:]), sorted("https://api.smartrecruiters.com/v1/companies/MassiveDynamic/postings/" + i
                                                  for i in ("744000000000103", "744000000000102", "744000000000101")))
        self.assertTrue(all(m == "GET" for m, _, _ in net.calls))
        self.assertEqual(h["details"], {"wanted": 3, "fetched": 3, "failed": 0, "skipped": 0})
        self.assertTrue(all(p["description"] and "?" not in p["url"] for p in ps))

    def test_paging_and_a_failed_page(self):
        items = sr_items(150)
        ps, h, net = self.fetch(SR_BOARD, sr_site(items), NO)
        self.assertEqual((h["ok"], len(ps), h["total"]), (True, 150, 150))
        self.assertEqual([re.search(r"offset=(\d+)", u).group(1) for _, u, _ in net.calls], ["0", "100"])
        for bad, err in (((503, ""), "http 503"), ((200, "<html/>"), "parser"), ((200, {"content": []}), "parser")):
            ps, h, _ = self.fetch(SR_BOARD, sr_site(items, fail={100: bad}), NO)
            self.assertEqual((ps, h["ok"], h["error"]), ([], False, err), bad)
        ps, h, _ = self.fetch(SR_BOARD, sr_site(items[:100], total=150), NO)          # page 2 empty: cut short
        self.assertEqual((ps, h["ok"], h["error"]), ([], False, "incomplete"))
        ps, h, _ = self.fetch(SR_BOARD, sr_site([], total=0), NO)
        self.assertEqual((ps, h["ok"], h["count"], h["error"]), ([], True, 0, None))
        ps, h, _ = self.fetch(SR_BOARD, sr_site(items, total=20 * 100 + 1), NO)
        self.assertEqual((h["ok"], h["error"]), (False, "too many pages"))

    def test_sections_in_order_with_titles(self):
        p = feeds.parse_smartrecruiters(load("src_smartrecruiters_list.json")["content"], SR_BOARD)[0][0]
        d = load("src_smartrecruiters_detail.json")
        q = feeds.smartrecruiters_with_detail(p, d)
        heads = [ln for ln in q["description"].split("\n") if ln in ("Company Description", "Job Description",
                                                                     "Qualifications", "Additional Information")]
        self.assertEqual(heads, ["Company Description", "Job Description", "Qualifications", "Additional Information"])
        self.assertTrue(q["description"].startswith("Company Description\n"))
        self.assertNotRegex(q["description"], r"<\s*/?\s*(p|div|li|ul|span|br|strong)\b")
        self.assertEqual(q["apply_url"], "https://jobs.smartrecruiters.com/MassiveDynamic/744000000000103-principal-storage-engineer-")
        self.assertEqual({k: q[k] for k in ("source_key", "url", "location", "posted_at")},
                         {k: p[k] for k in ("source_key", "url", "location", "posted_at")})
        d["jobAd"]["sections"]["companyDescription"]["text"] = ""
        d["jobAd"]["sections"]["additionalInformation"] = {"title": "Additional Information", "text": "<p></p>"}
        q = feeds.smartrecruiters_with_detail(p, d)
        self.assertTrue(q["description"].startswith("Job Description\n"))
        self.assertNotIn("Additional Information", q["description"])
        for bad in (None, {}, {"jobAd": {}}, {"jobAd": {"sections": {"jobDescription": {"text": " "}}}}):
            with self.assertRaises(ValueError):
                feeds.smartrecruiters_with_detail(p, bad)

    def test_config_errors(self):
        for slug in ("", None, "Massive Dynamic", "a:b", "/x"):
            ps, h, net = self.fetch(dict(SR_BOARD, slug=slug), sr_site([]), NO)
            self.assertEqual((ps, h["ok"], h["error"], net.calls), ([], False, "config", []), slug)


# =============================================================== integration

class TestIntegration(GapZero):
    def test_host_of(self):
        self.assertEqual(feeds._host_of(WD_BOARD), "hooli.wd5.myworkdayjobs.com")
        self.assertEqual(feeds._host_of(dict(WD_BOARD, slug="Tyrell/WD3/careers")), "workday")   # wd is lower case
        self.assertEqual(feeds._host_of(dict(WD_BOARD, slug="Tyrell/wd3/careers")), "tyrell.wd3.myworkdayjobs.com")
        self.assertEqual(feeds._host_of(dict(WD_BOARD, slug="hooli")), "workday")
        self.assertEqual(feeds._host_of(SR_BOARD), "api.smartrecruiters.com")
        self.assertEqual(feeds._host_of({"ats": "greenhouse"}), "boards-api.greenhouse.io")
        self.assertEqual(feeds._host_of({"ats": "lever", "eu": True}), "api.eu.lever.co")

    def test_fetch_all_mixes_old_and_new_boards(self):
        gh = (FIX / "src_greenhouse.json").read_text(encoding="utf-8")

        def handler(m, u, b):
            if "greenhouse" in u:
                return 200, gh
            if "smartrecruiters" in u:
                return sr_site(load("src_smartrecruiters_list.json")["content"])(m, u, b)
            return workday_site(wd_items(5))(m, u, b)
        boards = [{"company": "Globex", "ats": "greenhouse", "slug": "globex"}, WD_BOARD, SR_BOARD]
        net = FakeNet(handler)
        with mock.patch.object(feeds.urllib.request, "urlopen", net):
            ps, health = feeds.fetch_all(boards, 20, lambda p: "Engineer" in p["title"])
        self.assertEqual(set(health), {"Globex", "Hooli", "Massive Dynamic"})
        self.assertTrue(all(h["ok"] for h in health.values()), health)
        self.assertNotIn("details", health["Globex"])
        self.assertEqual(health["Massive Dynamic"]["details"]["wanted"], 1)      # one "Engineer" of the three
        self.assertEqual(health["Hooli"]["details"], {"wanted": 4, "fetched": 4, "failed": 0, "skipped": 0})
        self.assertEqual({p["source"] for p in ps}, {"greenhouse", "workday", "smartrecruiters"})
        for p in ps:
            if p["source"] == "workday":
                self.assertRegex(p["source_key"], WD_SK)
            if p["source"] == "smartrecruiters":
                self.assertRegex(p["source_key"], SR_SK)

    def test_old_call_forms_still_work(self):
        net = FakeNet(workday_site(wd_items(2)))
        with mock.patch.object(feeds.urllib.request, "urlopen", net):
            ps, h = feeds.fetch_board(WD_BOARD)                       # no want_detail: every posting
            self.assertEqual((h["ok"], h["details"]["fetched"]), (True, 2))
            ps, h = feeds.fetch_board(WD_BOARD, 5)
            self.assertTrue(h["ok"])
            ps, health = feeds.fetch_all([SR_BOARD], 10)                # ops.probe passes the timeout positionally
        self.assertFalse(health["Massive Dynamic"]["ok"])                # this fake only speaks Workday
        self.assertEqual(health["Massive Dynamic"]["error"], "parser")

    def test_http_post_json(self):
        net = FakeNet(lambda m, u, b: (200, {"echo": b}))
        with mock.patch.object(feeds.urllib.request, "urlopen", net):
            st, text, err = feeds.http_post_json("https://x.wd1.myworkdayjobs.com/wday/cxs/x/S/jobs", {"a": [1]}, 5)
        self.assertEqual((st, json.loads(text), err), (200, {"echo": {"a": [1]}}, None))
        self.assertEqual(net.calls[0][0], "POST")
        with mock.patch.object(feeds.urllib.request, "urlopen", FakeNet(lambda m, u, b: (429, "slow"))):
            self.assertEqual(feeds.http_post_json("https://x.example/jobs", {}), (429, "slow", "http 429"))
        with mock.patch.object(feeds.urllib.request, "urlopen", FakeNet(lambda m, u, b: TimeoutError("t"))):
            st, text, err = feeds.http_post_json("https://x.example/jobs", {})
        self.assertEqual((st, text), (None, ""))
        self.assertTrue(err.startswith("network"))
        st, text, err = feeds.http_post_json("https://x.example/jobs", {"bad": {1, 2}})
        self.assertEqual((st, text), (None, ""))
        self.assertTrue(err.startswith("network: bad payload"))


if __name__ == "__main__":
    unittest.main()
