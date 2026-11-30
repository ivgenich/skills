"""The search region is config: locations.json `region` drives the company-board filter, the
Workday facet, the SmartRecruiters country, the job-board mail query and the remote tier.

The same fixtures run under two configs: the Israel preset (the default test config) and the plain
sample (Austin, United States). Each keeps its own country's postings and drops the other's.
"""
from __future__ import annotations

import json
import os
import shutil
import unittest
from unittest import mock

import testenv  # noqa: F401  (sets the test config before the scripts load)
import alerts  # noqa: E402
import feeds  # noqa: E402
import textnorm as T  # noqa: E402
from test_sources import FIX, GapZero, Router  # noqa: E402

GH = {"company": "Globex", "ats": "greenhouse", "slug": "globex"}
SR = {"company": "Massive Dynamic", "ats": "smartrecruiters", "slug": "MassiveDynamic"}


class RegionConfig(GapZero):
    """Runs each test against a fresh config built from config.example/ with PRESET."""
    PRESET = "israel"

    def setUp(self):
        super().setUp()
        self._old = os.environ["JOBSCAN_CONFIG_DIR"]
        self.cfg = testenv.make_config(self.PRESET)
        os.environ["JOBSCAN_CONFIG_DIR"] = self.cfg
        T.load_config.cache_clear()

    def tearDown(self):
        os.environ["JOBSCAN_CONFIG_DIR"] = self._old
        T.load_config.cache_clear()
        shutil.rmtree(self.cfg, True)
        super().tearDown()

    def greenhouse(self):
        r = Router([("boards-api.greenhouse.io/v1/boards/globex/jobs?content=true",
                     (FIX / "src_greenhouse.json").read_text(encoding="utf-8"))])
        with mock.patch.object(feeds.urllib.request, "urlopen", r):
            return feeds.fetch_board(GH)

    def sr_url(self):
        seen = []

        def fake(url, timeout=20, *a, **k):
            seen.append(url)
            return 200, json.dumps({"totalFound": 0, "content": []}).encode(), None

        with mock.patch.object(feeds, "http_get", fake):
            feeds.fetch_board(SR)
        return seen[0]

    def board_query(self):
        qs = {q["name"]: q["q"] for q in alerts.gmail_queries("2037-11-01")}
        return qs.get("board_alerts"), qs.get("recruiters")

    @staticmethod
    def country_facets():
        return [{"facetParameter": "locationCountry", "values": [
            {"descriptor": "Germany", "id": "de", "count": 4},
            {"descriptor": "Israel", "id": "il", "count": 7},
            {"descriptor": "United States of America", "id": "us", "count": 11}]}]


class TestIsraelPreset(RegionConfig):
    PRESET = "israel"

    def test_board_keeps_israel_drops_abroad(self):
        ps, h = self.greenhouse()
        self.assertEqual((h["ok"], h["total"], h["count"]), (True, 3, 2))
        self.assertTrue(all("Denver" not in p["location"] for p in ps))
        self.assertEqual({p["extra"]["region"] for p in ps}, {"in"})

    def test_region_status(self):
        self.assertEqual(feeds.region_status(["Tel Aviv-Yafo, Israel"]), "in")
        self.assertEqual(feeds.region_status(["Chicago, IL"]), "out")       # Illinois, not Israel
        self.assertEqual(feeds.region_status(["Austin, TX"]), "out")
        self.assertEqual(feeds.region_status(["Remote"], ["IL"]), "in")

    def test_workday_picks_the_israel_value(self):
        self.assertEqual(feeds.workday_region_facet(self.country_facets())["ids"], ["il"])

    def test_smartrecruiters_country(self):
        self.assertIn("&country=il", self.sr_url())

    def test_board_mail_query_reads_the_local_boards(self):
        boards, recruiters = self.board_query()
        self.assertIn("from:alljobs.co.il", boards)
        self.assertNotIn("dice.com", boards)
        self.assertIn("-from:alljobs.co.il", recruiters)
        self.assertIn('OR "קורות חיים")', recruiters)     # the preset's Hebrew recruiter terms

    def test_tiers(self):
        self.assertEqual(T.location_tier("Israel", "remote")["tier"], "remote_local")
        self.assertEqual(T.location_tier("Austin, TX")["tier"], "out")


class TestUnitedStatesSample(RegionConfig):
    PRESET = "us"

    def _profile_mail(self, **mail):
        path = os.path.join(self.cfg, "profile.json")
        with open(path, encoding="utf-8") as f:
            p = json.load(f)
        p["mail"].update(mail)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False)
        T.load_config.cache_clear()

    def test_recruiter_query_terms_are_config(self):
        _, q = self.board_query()
        self.assertIn('(position OR role OR opportunity OR hiring OR recruiter OR "team lead" OR '
                      '"engineering manager")', q)
        self.assertNotIn("משרה", q)
        self._profile_mail(recruiter_terms=["Data Science Lead", 'ml "engineer"', "(x)", 7])
        _, q = self.board_query()
        self.assertTrue(q.endswith('("Data Science Lead" OR "ml engineer" OR x)'), q)
        self.assertNotIn("engineering manager", q)
        self._profile_mail(recruiter_terms=None)
        _, q = self.board_query()
        self.assertTrue(q.endswith("(position OR role OR opportunity OR hiring OR recruiter)"), q)

    def test_board_keeps_us_drops_israel(self):
        ps, h = self.greenhouse()
        self.assertEqual((h["ok"], h["total"], h["count"]), (True, 3, 1))
        self.assertEqual(len(ps), 1)
        self.assertIn("Denver", ps[0]["location"])
        self.assertEqual(ps[0]["extra"]["region"], "in")

    def test_region_status(self):
        self.assertEqual(feeds.region_status(["Tel Aviv-Yafo, Israel"]), "out")
        self.assertEqual(feeds.region_status(["Boise, ID"]), "in")          # a state code
        self.assertEqual(feeds.region_status(["Chicago, IL"]), "in")        # a tier city (`out`)
        self.assertEqual(feeds.region_status(["Remote, US"]), "in")
        self.assertEqual(feeds.region_status(["Remote"], ["US"]), "in")
        self.assertEqual(feeds.region_status(["Remote"], ["IL"]), "out")
        self.assertEqual(feeds.region_status(["Remote"]), "unknown")

    def test_illinois_state_code_vs_israel_country_code(self):
        # IL is both Illinois and Israel's country code, and the sample lists "israel" abroad: the
        # town decides. A tier city is in; any other town is unknown (kept, flagged), never 'in'
        # on the code alone and never dropped; an IL or US country code decides outright.
        self.assertEqual(T.region()["name"], "United States")
        for loc in ("Naperville, IL", "Evanston, IL", "Remote - Springfield, IL",
                    "Netanya, IL", "Ra'anana, IL", "Kfar Saba, IL", "Herzliya, IL"):
            self.assertEqual(feeds.region_status([loc]), "unknown", loc)
        self.assertEqual(feeds.region_status(["Chicago, IL"]), "in")         # a tier city
        self.assertEqual(feeds.region_status(["Netanya, IL"], ["IL"]), "out")
        self.assertEqual(feeds.region_status(["Naperville, IL"], ["US"]), "in")
        self.assertEqual(T.location_tier("Netanya, IL")["tier"], "unknown")
        self.assertEqual(T.location_tier("Chicago, IL")["tier"], "out")      # the `out` tier, in the US

    def test_shared_code_with_a_foreign_marker_is_out(self):
        # CA, IN and DE are also Canada's, India's and Germany's codes, all listed abroad.
        for loc in ("Toronto, CA", "Bangalore, IN", "Delhi, IN", "Berlin, DE"):
            self.assertEqual(feeds.region_status([loc]), "out", loc)
            self.assertEqual(T.location_tier(loc)["tier"], "out", loc)

    def test_a_state_code_only_is_in_whatever_the_town_is_called(self):
        # These towns share a name with a foreign marker, but OH, VA, TX, GA, KY and NY are not the
        # code of any country the sample lists abroad (GA is Gabon, VA the Vatican, KY Cayman).
        for loc in ("Dublin, OH", "Vienna, VA", "Paris, TX", "Athens, GA", "London, KY", "Delhi, NY",
                    "Toronto, OH", "Remote - Dublin, OH"):
            self.assertEqual(feeds.region_status([loc]), "in", loc)
        self.assertEqual(T.location_tier("Remote - Dublin, OH")["tier"], "remote_local")
        # ... and the same names abroad stay out.
        for loc in ("Dublin, Ireland", "Vienna, Austria", "Paris, France", "Athens, Greece", "London, UK",
                    "Delhi, India", "Toronto, Ontario"):
            self.assertEqual(feeds.region_status([loc]), "out", loc)

    def test_shared_codes_follow_abroad_markers(self):
        c = T._loc_cfg()
        self.assertEqual(c["region_shared_codes"], frozenset({"IL", "IN", "CA", "DE"}))
        self.assertEqual(T._shared_codes(["GA", "VA", "TX", "US"], ["gabon"], {"US"}), frozenset({"GA"}))
        self.assertEqual(T._shared_codes(["CA"], ["toronto"], set()), frozenset())   # a city names no country

    def test_workday_picks_the_us_value(self):
        self.assertEqual(feeds.workday_region_facet(self.country_facets())["ids"], ["us"])

    def test_smartrecruiters_country(self):
        url = self.sr_url()
        self.assertIn("&country=us", url)
        self.assertNotIn("country=il", url)

    def test_board_mail_query_reads_the_local_boards(self):
        boards, _ = self.board_query()
        self.assertIn("from:dice.com", boards)
        self.assertNotIn(".co.il", boards)

    def test_tiers(self):
        self.assertEqual(T.location_tier("Austin, TX")["tier"], "core")
        self.assertEqual(T.location_tier("Georgetown, TX")["tier"], "edge")
        self.assertEqual(T.location_tier("Houston, TX")["tier"], "out")
        self.assertEqual(T.location_tier("Remote - United States")["tier"], "remote_local")
        self.assertEqual(T.location_tier("Tel Aviv, Israel")["tier"], "out")
        self.assertEqual(T.location_tier("London, UK")["tier"], "out")

    def test_region_reported(self):
        r = T.region()
        self.assertEqual((r["name"], r["smartrecruiters_country"]), ("United States", "us"))


class TestNoLocalBoards(RegionConfig):
    PRESET = "us"

    def test_no_board_domains_no_board_query(self):
        path = os.path.join(self.cfg, "locations.json")
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        d["region"]["board_mail_domains"] = []
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f)
        T.load_config.cache_clear()
        T._loc_cfg_for.cache_clear()
        names = [q["name"] for q in alerts.gmail_queries("2037-11-01")]
        self.assertNotIn("board_alerts", names)
        self.assertIn("recruiters", names)


class TestLegacyLocations(RegionConfig):
    """A locations.json from before `region` (israel_markers, us_state_codes) still loads as Israel."""
    PRESET = "israel"

    def test_legacy_file(self):
        path = os.path.join(self.cfg, "locations.json")
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        reg = d.pop("region")
        d["israel_markers"] = reg["markers"]
        d["us_state_codes"] = d.pop("abroad_state_codes")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        T.load_config.cache_clear()
        T._loc_cfg_for.cache_clear()
        self.assertEqual(T.region()["smartrecruiters_country"], "il")
        self.assertEqual(feeds.region_status(["Tel Aviv"]), "in")
        self.assertEqual(feeds.region_status(["Chicago, IL"]), "out")
        self.assertEqual(T.location_tier("Israel (Remote)")["tier"], "remote_local")


if __name__ == "__main__":
    unittest.main()
