"""Core tests for job-scan (B2): normalisation, filters, store, scoring, audit, digest, tracker, runs.

Every test runs against a temporary STATE (JOBSCAN_STATE_DIR) and a small fake ledger
(JOBSCAN_LEDGER=tests/fixtures/core_ledger.md). Tests that need B1's alerts.py skip when it is
missing; collect-ats is tested against an in-memory fake `feeds` module, so it never needs B1.
"""

from __future__ import annotations

import json
import os
import glob
import inspect
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
FIX = os.path.join(HERE, "fixtures")
PY = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import jobscan as J  # noqa: E402
import render as R  # noqa: E402
import scoring as S  # noqa: E402
import store as ST  # noqa: E402
import textnorm as T  # noqa: E402


def _have(mod: str) -> bool:
    try:
        __import__(mod)
        return True
    except Exception:
        return False


def fixture(name: str):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return json.load(f)


def _ad_labels(conn, job_key, stack=0.8):
    """v1.13: a test that pretends a job got its ad by setting has_jd directly also stands in for the
    relabel that ad brings: labels from the ad carry a stack_match again (without one it is 0)."""
    lab = json.loads(ST.one(conn, "SELECT labels_json FROM jobs WHERE job_key=?", (job_key,))["labels_json"])
    lab.update(stack_match=stack, had_jd=True)
    conn.execute("UPDATE jobs SET labels_json=?, relabel=0 WHERE job_key=?", (json.dumps(lab), job_key))


class Env(unittest.TestCase):
    """A fresh STATE and the fake ledger for every test."""

    KEYS = ("JOBSCAN_STATE_DIR", "JOBSCAN_LEDGER", "JOBSCAN_NOW", "JOBSCAN_DOC_BYTES", "JOBSCAN_CVT")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-core-")
        self.state = os.path.join(self.tmp, "state")
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        os.environ["JOBSCAN_STATE_DIR"] = self.state
        os.environ["JOBSCAN_LEDGER"] = os.path.join(FIX, "core_ledger.md")
        os.environ.pop("JOBSCAN_NOW", None)
        os.environ.pop("JOBSCAN_DOC_BYTES", None)
        S._BANS_CACHE.clear()
        self._mods = dict(sys.modules)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for name in ("feeds", "alerts"):
            if sys.modules.get(name) is not self._mods.get(name):
                if self._mods.get(name) is None:
                    del sys.modules[name]
                else:
                    sys.modules[name] = self._mods[name]
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *argv, stdin=None):
        return J.dispatch([str(a) for a in argv], stdin_text=stdin)

    def db(self):
        return ST.connect()

    def count(self, table: str) -> int:
        conn = self.db()
        try:
            return conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        finally:
            conn.close()

    def job(self, job_key: str) -> dict:
        conn = self.db()
        try:
            return ST.one(conn, "SELECT * FROM jobs WHERE job_key=?", (job_key,))
        finally:
            conn.close()

    def key(self, company, title):
        return T.sha16(T.norm_company(company) + "|" + T.norm_title(title))

    def finish_baseline(self):
        """Run 1 is the baseline; finish it so later ingests are not backlog."""
        self.cli("run-start", "--mode", "manual")
        self.cli("run-finish")

    def label(self, job_key, **kw):
        item = dict({"job_key": job_key, "role": "TL", "level": "lead", "function": "backend",
                     "stack_match": 0.8, "domain_match": 0.5, "blockers": [], "title_en": None,
                     "why": "test"}, **kw)
        return self.cli("apply-labels", "--stdin", stdin=json.dumps([item]))


# ---------------------------------------------------------------------------------------------
# Title families: at least 40 invented titles in common shapes, English and Hebrew
# ---------------------------------------------------------------------------------------------

TITLES = [
    # (title, expected family)  - IN
    ("Software Developer Team Leader", "tl"),
    ("Apps Development Team Lead", "tl"),
    ("Full Stack Team Lead, Kiosks", "tl"),
    ("Ticketing Team Leader (48213)", "tl"),
    ("Ticketing Team Lead - Position No. 5521", "tl"),
    ("Warehouse Platform Tech Lead", "tl"),
    ("Team Lead Software Engineering - Route Planner", "tl"),
    ("Front-End Team lead", "tl"),
    ("Engineering Team Lead (Loyalty)", "tl"),
    ("Software Architect", "architect"),
    ("Senior Developer- Voice Assistants", "senior_ic"),
    ("AI Team Lead", "ai_lead"),
    ("Engineering Manager", "em"),
    ("R&D Group Manager", "em"),
    ("ראש צוות פיתוח", "tl"),
    ("ראש/ת צוות Full Stack", "tl"),
    ("מוביל/ה טכנולוגי/ת", "tl"),
    ("מנהל/ת פיתוח", "em"),
    ("ארכיטקט/ית תוכנה", "architect"),
    ("Kiosk & Web Team Lead", "tl"),
    ("Development web and kiosk Team Lead", "tl"),
    ("Sr. Backend Engineer", "senior_ic"),
    ("Senior Full Stack Developer", "senior_ic"),
    ("Principal Software Engineer", "architect"),
    ("Staff Platform Engineer", "architect"),
    ("Head of R&D", "em"),
    ("VP Engineering", "em"),
    ("Lead Software Engineer", "tl"),
    ("Tech Lead, Vending", "tl"),
    ("ר\"צ פיתוח Backend", "tl"),
    ("מפתח/ת Full Stack בכיר/ה", "senior_ic"),
    ("מנהל/ת מו\"פ", "em"),
    ("Backend Team Lead, Parking Platform", "tl"),
    # OUT
    ("Technical Project Manager (Smart Parking)", "excluded"),
    ("Senior Software Engineer (Frontend Kiosks)", "excluded"),
    ("Senior Frontend Engineer", "excluded"),
    ("Senior Mobile Full Stack Developer", "excluded"),
    ("Mobile Apps Developer", "excluded"),
    ("Senior Product Manager", "excluded"),
    ("Country Sales Manager- Israel", "excluded"),
    ("Product Marketing Manager", "excluded"),
    ("QA Engineer", "excluded"),
    ("Junior Developer", "excluded"),
    ("מנהל/ת מוצר", "excluded"),
    ("Solutions Architect", "excluded"),
    ("Customer Success Manager - Enterprise", "excluded"),
    ("Product Designer", "excluded"),
    ("Hardware Engineer", "excluded"),
    ("Software Engineering Intern", "excluded"),
    ("Research Scientist, Speech", "excluded"),
    ("Senior Android Developer", "excluded"),
    ("Talent Acquisition Partner", "excluded"),
    ("Accountant", "excluded"),
    ("בודק/ת תוכנה", "excluded"),
    ("סטודנט/ית למדעי המחשב", "excluded"),
    # v1.1 fix round: validator repros (company prefix as the validator wrote them, too)
    ("Data Lakehouse Tech Lead", "tl"),
    ("CTO Office Operations Engineer", "unknown"),
    ("Platform Technical Architect, Office of the CTO", "architect"),
    ("IT Helpdesk Team Leader", "excluded"),
    ("Initech · IT Helpdesk Team Leader", "excluded"),
    ("Team Manager, Card Chargebacks", "excluded"),
    ("Globex · Team Manager, Card Chargebacks", "excluded"),
    ("Technical Customer Success Manager", "excluded"),
    ("Umbrella · Technical Customer Success Manager", "excluded"),
    ("CTO", "em"),
    ("Chief Technology Officer", "em"),
    ("Depot Operations Manager", "excluded"),
    ("Technical Support Team Lead", "excluded"),
    ("Solutions Engineer", "excluded"),
    ("Customer Success Team Lead", "excluded"),
    ("Operations Team Manager", "excluded"),
    ("ראש צוות פיתוח מחסן נתונים", "tl"),
    ("Fleet Routing Platform Team Lead", "tl"),
    ("DevOps Team Manager", "tl"),
    ("Backend Team Lead, Ticketing Solutions", "tl"),
]


class TestTitleFamilies(unittest.TestCase):
    def test_table_has_40_titles(self):
        self.assertGreaterEqual(len(TITLES), 40)

    def test_families(self):
        bad = []
        for title, want in TITLES:
            got = T.title_family(title)
            if got["family"] != want:
                bad.append((title, want, got))
        self.assertEqual(bad, [], "\n".join("%r: want %s, got %s" % b for b in bad))

    def test_result_shape_and_reason(self):
        f = T.title_family("Senior Product Manager")
        self.assertEqual(set(f), {"family", "level", "function", "reason"})
        self.assertIn("product", f["reason"])
        self.assertEqual(T.title_family("Front-End Team lead")["function"], "frontend")
        self.assertEqual(T.title_family("Front-End Team lead")["level"], "lead")
        self.assertEqual(T.title_family("Senior Frontend Engineer")["reason"], "frontend-only role below lead level")

    def test_levels(self):
        self.assertEqual(T.title_family("Engineering Manager")["level"], "manager")
        self.assertEqual(T.title_family("Software Architect")["level"], "principal")
        self.assertEqual(T.title_family("Senior Developer- Voice Assistants")["level"], "senior")
        self.assertEqual(T.title_family("Staff Platform Engineer")["level"], "staff")


# ---------------------------------------------------------------------------------------------
# Locations
# ---------------------------------------------------------------------------------------------

# The test config is the sample with the Israel preset (config.example/presets/israel/locations.json):
# core Tel Aviv and the cities around it, edge the larger centers, out the rest of the country.
LOCS = [
    ("Tel Aviv-Yafo", "core"), ("Tel Aviv District, Israel", "core"), ("Gush Dan", "core"),
    ("Herzliya, Tel Aviv District, Israel", "core"), ("Ramat Gan, Israel", "core"), ("Givatayim", "core"),
    ("Bnei Brak", "core"), ("Holon", "core"), ("Bat Yam", "core"), ("TLV", "core"),
    ("תל אביב", "core"), ("תל אביב-יפו", "core"), ("הרצליה", "core"), ("רמת גן", "core"), ("גבעתיים", "core"),
    ("בני ברק", "core"), ("חולון", "core"), ("בת ים", "core"),
    ("בתל אביב", "core"), ("מרמת גן", "core"),                       # a Hebrew prefix on the alias
    ("Center District, Israel", "edge"), ("Petah Tikva", "edge"), ("Petach Tikva, Israel", "edge"),
    ("Rishon LeZion", "edge"), ("Ra'anana", "edge"), ("Kfar Saba", "edge"), ("Netanya", "edge"),
    ("Modi'in", "edge"), ("Rehovot", "edge"), ("Haifa, Israel", "edge"), ("Jerusalem", "edge"),
    ("Netanya, Center District, Israel", "edge"),                     # a named city beats its district
    ("פתח תקווה", "edge"), ("פתח תקוה", "edge"), ("ראשון לציון", "edge"), ("רעננה", "edge"), ("כפר סבא", "edge"),
    ("נתניה", "edge"), ("מודיעין", "edge"), ("רחובות", "edge"), ("חיפה", "edge"), ("ירושלים", "edge"),
    ("Haifa, Israel; Tel Aviv, Israel", "core"),                      # the best tier among the cities named
    ("Be'er Sheva", "out"), ("Eilat, Israel", "out"), ("Ashdod", "out"), ("Southern District, Israel", "out"),
    ("באר שבע", "out"), ("אילת", "out"),
    ("London, England, United Kingdom", "out"), ("New York, NY", "out"), ("Raleigh, NC", "out"),
    ("Austin, TX", "out"), ("Berlin, Germany", "out"),
    ("Israel", "unknown"), ("", "unknown"), ("ישראל", "unknown"),
    # v1.9: a foreign place named alone is out, never 'unknown'
    ("Bengaluru", "out"), ("Tokyo", "out"), ("Krakow", "out"), ("Dubai", "out"), ("Sydney", "out"),
]


class TestLocations(unittest.TestCase):
    def test_tiers(self):
        bad = [(loc, want, T.location_tier(loc)) for loc, want in LOCS if T.location_tier(loc)["tier"] != want]
        self.assertEqual(bad, [], "\n".join("%r: want %s, got %s" % b for b in bad))

    def test_every_preset_alias_lands_in_its_tier(self):
        path = os.path.join(SKILL, "config.example", "presets", "israel", "locations.json")
        with open(path, encoding="utf-8") as f:
            preset = json.load(f)
        bad = []
        for tier in ("core", "edge", "out"):
            for e in preset[tier]:
                for alias in [e["city"]] + e["aliases"]:
                    got = T.location_tier(alias)
                    # a district alias may name its city ("tel aviv district"): the city wins, same tier
                    want = (tier, got["city"] if e.get("region") else e["city"])
                    if (got["tier"], got["city"]) != want:
                        bad.append((alias, tier, got))
        self.assertEqual(bad, [], "\n".join("%r: want %s, got %s" % b for b in bad))

    def test_remote(self):
        self.assertEqual(T.location_tier("Israel", "remote")["tier"], "remote_local")
        self.assertEqual(T.location_tier("Israel (Remote)")["tier"], "remote_local")
        self.assertEqual(T.location_tier("Remote - US", "remote")["tier"], "out")
        self.assertEqual(T.location_tier("Eilat, Israel", "remote")["tier"], "remote_local")

    def test_city(self):
        self.assertEqual(T.location_tier("Tel Aviv-Yafo")["city"], "Tel Aviv")
        self.assertEqual(T.location_tier("ראשון לציון")["city"], "Rishon LeZion")
        self.assertIsNone(T.location_tier("Israel")["city"])


# ---------------------------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------------------------

class TestNormalisation(unittest.TestCase):
    def test_norm_text(self):
        self.assertEqual(T.norm_text("מנהל/ת"), "מנהל")
        self.assertEqual(T.norm_text("מוביל/ה"), "מוביל")
        self.assertEqual(T.norm_text("מְנַהֵל/ת  פיתוח"), "מנהל פיתוח")  # niqqud + gender + spaces
        self.assertEqual(T.norm_text("ＴＥＡＭ   Lead"), "team lead")       # NFKC + lower-case
        self.assertEqual(T.norm_text("מנהל/מנהלת"), "מנהל")
        self.assertEqual(T.norm_text("מפתח(ת)"), "מפתח")
        self.assertEqual(T.norm_text("QA/BI"), "qa/bi")                   # Latin slashes stay

    def test_norm_company(self):
        self.assertEqual(T.norm_company("גלובקס | Globex – מקבוצת אקמה"), "globex")
        self.assertEqual(T.norm_company("Globex Corporation"), "globex")
        self.assertEqual(T.norm_company("Globex Labs"), "globex")
        self.assertEqual(T.norm_company("examplecorp.io"), "examplecorp")
        self.assertEqual(T.norm_company("Initech Software"), "initech")
        self.assertEqual(T.norm_company("Initech Ltd."), "initech")
        self.assertEqual(T.norm_company("Acme Cloud Ltd."), "acme cloud")
        self.assertEqual(T.norm_company("Acme Cloud, Inc."), "acme cloud")
        self.assertEqual(T.norm_company('טרה בע"מ'), "טרה")
        self.assertEqual(T.norm_company("Bank of Israel"), "bank of israel")

    def test_norm_title(self):
        self.assertEqual(T.norm_title("Integration Team Leader (51920)"), "integration team lead")
        self.assertEqual(T.norm_title("Integration Team Lead - Position No. 3307"), "integration team lead")
        self.assertEqual(T.norm_title("Sr. Backend Engineer"), "senior backend engineer")
        self.assertEqual(T.norm_title("ראש/ת צוות Full-Stack"), "ראש צוות full stack")
        self.assertEqual(T.norm_title("Backend Engineer (m/f/d)"), "backend engineer")
        self.assertEqual(T.norm_title("Integration Team Leader (51920)"), T.norm_title("Integration Team Lead"))

    def test_job_key_and_agency(self):
        k, agency = T.job_key_for("Initech Software", "Integration Team Lead - Position No. 3307", "li:1")
        self.assertFalse(agency)
        self.assertEqual(k, T.sha16("initech|integration team lead"))
        self.assertEqual(len(k), 16)
        k2, agency2 = T.job_key_for("Confidential", "Team Lead", "mail:abc:1")
        self.assertTrue(agency2)
        self.assertEqual(k2, T.sha16("mail:abc:1"))
        self.assertTrue(T.job_key_for("Wolfram & Hart Staffing", "Team Lead", "mail:x:1")[1])
        self.assertTrue(T.job_key_for("", "Team Lead", "mail:x:2")[1])

    def test_url_hygiene(self):
        self.assertEqual(T.sanitize_url("https://www.linkedin.com/comm/jobs/view/4430000111/?trk=a&otpToken=SECRET"),
                         "https://www.linkedin.com/jobs/view/4430000111/")
        self.assertEqual(T.sanitize_url("https://boards.greenhouse.io/acme/jobs/1?gh_src=x#apply"),
                         "https://boards.greenhouse.io/acme/jobs/1")
        self.assertEqual(T.sanitize_url("https://acme.com/careers?gh_jid=123&utm_source=li"),
                         "https://acme.com/careers")              # v1.1: no query string, ever
        self.assertNotIn("SECRET", T.scrub_text("see https://x.com/a?otpToken=SECRET&b=1 now"))
        self.assertIsNone(T.sanitize_url("javascript:alert(1)"))


# ---------------------------------------------------------------------------------------------
# Ingest, dedup, baseline
# ---------------------------------------------------------------------------------------------

def li(jid, company, title, location="Tel Aviv-Yafo", **kw):
    return dict({"source": "linkedin_alert", "source_key": "li:%s" % jid, "company": company, "title": title,
                 "location": location, "workplace": "unknown", "url": "https://www.linkedin.com/jobs/view/%s/" % jid,
                 "posted_at": None, "description": "", "li_job_id": str(jid), "apply_url": None, "extra": {}}, **kw)


class TestIngest(Env):
    def test_idempotent_reingest_adds_zero(self):
        posts = fixture("core_postings.json")
        r1 = self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps(posts[:2]))
        self.assertEqual((r1["ingested"], r1["merged"], r1["seen"]), (2, 0, 0))
        n_jobs, n_posts = self.count("jobs"), self.count("postings")
        r2 = self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps(posts[:2]))
        self.assertEqual((r2["ingested"], r2["merged"], r2["seen"]), (0, 0, 2))
        self.assertEqual((self.count("jobs"), self.count("postings")), (n_jobs, n_posts))

    def test_merge_on_company_and_title(self):
        gh = fixture("core_postings.json")[0]   # "Acme Cloud Ltd." / "Backend Team Leader"
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps([gh]))
        r = self.cli("ingest", "--source", "linkedin_alert", "--stdin",
                     stdin=json.dumps([li(4400000001, "Acme Cloud", "Backend Team Lead")]))
        self.assertEqual((r["ingested"], r["merged"]), (1, 1))
        self.assertEqual(self.count("jobs"), 1)
        self.assertEqual(self.count("postings"), 2)
        k = self.key("Acme Cloud", "Backend Team Lead")
        self.assertEqual(len(ST.job_links(self.db(), k)), 2)

    def test_li_job_id_merge(self):
        # Same LinkedIn job id, different company spelling and title: must merge.
        self.cli("ingest", "--source", "linkedin_alert", "--stdin",
                 stdin=json.dumps([li(4430000111, "Initech Labs", "Payments Squad Leader")]))
        mail = {"source": "recruiter_email", "source_key": "mail:m123:1", "company": "Initrode",
                "title": "Squad Lead, Payments", "location": "", "li_job_id": "4430000111",
                "url": "https://www.linkedin.com/comm/jobs/view/4430000111/?otpToken=SECRET"}
        r = self.cli("ingest", "--source", "recruiter_email", "--stdin", stdin=json.dumps([mail]))
        self.assertEqual((r["ingested"], r["merged"]), (1, 1))
        self.assertEqual(self.count("jobs"), 1)

    def test_agency_never_merged_by_name(self):
        a = {"source": "board_email", "source_key": "mail:aa:1", "company": "Confidential", "title": "Team Lead",
             "location": "Tel Aviv"}
        b = dict(a, source_key="mail:bb:1")
        r = self.cli("ingest", "--source", "board_email", "--stdin", stdin=json.dumps([a, b]))
        self.assertEqual((r["ingested"], r["merged"]), (2, 0))
        self.assertEqual(self.count("jobs"), 2)
        j = self.job(T.sha16("mail:aa:1"))
        self.assertEqual(j["agency"], 1)

    def test_rejects_and_scrubs(self):
        bad = [{"source": "linkedin_alert", "title": "Team Lead", "company": "X"},          # no job id
               {"source": "greenhouse", "source_key": "nope", "title": "T", "company": "X"},  # source mismatch
               {"source": "board_email", "source_key": "mail:x:1", "title": "", "company": "X"},
               li(4400000009, "Y", "Team Lead", url="https://www.linkedin.com/jobs/view/4400000009/?otpToken=SECRET",
                  description="Apply: https://x.example/apply?token=SECRET\n- 5 years")]
        r = self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(bad))
        self.assertEqual(r["ingested"], 1)
        self.assertEqual(len(r["rejected"]), 3)
        for root, _, files in os.walk(self.state):
            for f in files:
                with open(os.path.join(root, f), "rb") as fh:
                    self.assertNotIn(b"SECRET", fh.read(), os.path.join(root, f))

    def test_filters_keep_reasons(self):
        posts = fixture("core_postings.json")
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps(posts[:2]))
        far = dict(posts[2], location="Eilat, Israel")             # a city in the preset's out tier
        self.cli("ingest", "--source", "lever", "--stdin", stdin=json.dumps([far]))
        fe = self.job(self.key("Acme Cloud", "Senior Frontend Engineer"))
        self.assertEqual(fe["passes"], 0)
        self.assertIn("frontend", fe["drop_reason"])
        em = self.job(self.key("Globex", "Engineering Manager"))
        self.assertEqual(em["passes"], 0)
        self.assertIn("Eilat", em["drop_reason"])
        labels = self.cli("pending-labels")
        self.assertEqual([x["title"] for x in labels], ["Backend Team Leader"])
        self.assertEqual(set(labels[0]), {"job_key", "title", "company", "location", "tier", "family", "jd_excerpt",
                                          "applied_before", "level", "function", "workplace", "backlog",
                                          "relabel"})   # v1.13
        self.assertLessEqual(len(labels[0]["jd_excerpt"]), 1500)

    def test_baseline_flag_on_first_run(self):
        r = self.cli("run-start", "--mode", "manual")
        self.assertTrue(r["first_run"])
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps([li(4400000001, "A", "Team Lead")]))
        self.assertEqual(self.job(self.key("A", "Team Lead"))["backlog"], 1)
        self.cli("run-finish")
        r2 = self.cli("run-start", "--mode", "manual")
        self.assertFalse(r2["first_run"])
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps([li(4400000002, "B", "Team Lead")]))
        self.assertEqual(self.job(self.key("B", "Team Lead"))["backlog"], 0)
        self.assertEqual(self.job(self.key("A", "Team Lead"))["backlog"], 1)

    def test_applied_before_is_a_flag(self):
        self.finish_baseline()
        self.cli("ingest", "--source", "linkedin_alert", "--stdin",
                 stdin=json.dumps([li(4400000003, "Hooli XYZ", "Engineering Team Lead")]))
        labels = self.cli("pending-labels")
        self.assertEqual(len(labels), 1)              # never hidden
        self.assertTrue(labels[0]["applied_before"])  # Hooli is in the sample applied seed


# ---------------------------------------------------------------------------------------------
# Fit math and caps
# ---------------------------------------------------------------------------------------------

class TestFit(Env):
    LABELS = {"role": "TL", "level": "lead", "stack_match": 0.8, "domain_match": 0.5, "blockers": []}

    def test_fit0_formula(self):
        # v1.8: fit0 = 100 * (role + 25*stack + level + 10*domain) / P - 15*blockers, P = 40+25+15+10 = 90
        self.assertEqual(S.positive_max(), 90)
        self.assertEqual(S.fit0(self.LABELS), round(100 * (40 + 20 + 15 + 5) / 90, 2))                  # 88.89
        self.assertEqual(S.fit0(dict(self.LABELS, role="ARCH", level="principal")),
                         round(100 * (30 + 20 + 12 + 5) / 90, 2))                                          # 74.44
        self.assertEqual(S.fit0(dict(self.LABELS, role="IC", level="senior")), round(100 * (20 + 20 + 8 + 5) / 90, 2))
        self.assertEqual(S.fit0(dict(self.LABELS, blockers=["Haskell", "travel"])), round(100 * 80 / 90 - 30, 2))  # 58.89
        self.assertEqual(S.fit0({"role": "TL", "level": "lead", "stack_match": 1, "domain_match": 1}), 100)
        self.assertEqual(S.fit0({"role": "OTHER", "blockers": ["a", "b", "c"]}), 0)
        self.assertEqual(S.fit0({"role": "EM", "level": "manager", "stack_match": 0, "domain_match": 0}),
                         round(100 * (40 + 15) / 90, 2))                                                   # 61.11

    def test_fit0_has_no_location_input(self):
        self.assertNotIn("location", S.profile()["weights"])
        self.assertNotIn("tier", inspect.signature(S.fit0).parameters)

    def test_perfect_lead_role_is_still_100(self):
        for role, level in (("TL", "lead"), ("EM", "manager"), ("AI", "director"), ("TL", "Team Lead")):
            self.assertEqual(S.fit0({"role": role, "level": level, "stack_match": 1, "domain_match": 1}), 100,
                             (role, level))
        self.assertEqual(S.fit0({"role": "TL", "level": "lead", "stack_match": 1, "domain_match": 1,
                                 "blockers": ["Haskell"]}), 85)

    def test_level_falls_back_to_the_title(self):
        """v1.9: a label level worth no points gives way to the title's level ('Head of AI' is a director)."""
        em_other = {"role": "EM", "level": "other", "stack_match": 0, "domain_match": 0}
        self.assertEqual(S.fit0(em_other), round(100 * 40 / 90, 2))                                       # 44.44
        self.assertEqual(S.fit0(em_other, {"family": "em", "level": "director", "title": "Head of Engineering"}),
                         round(100 * (40 + 15) / 90, 2))                                                   # 61.11
        # a weighted label level is never overridden by the title
        self.assertEqual(S.fit0(dict(em_other, level="senior"), {"family": "em", "level": "director"}),
                         round(100 * (40 + 8) / 90, 2))

    def test_ai_weight_only_for_ai_leadership(self):
        """v1.9: role AI gets the AI weight only for a leadership role; an AI engineer is weighted as IC."""
        base = {"stack_match": 0, "domain_match": 0}
        self.assertEqual(S.fit0(dict(base, role="AI", level="senior", title_en="AI Engineer")),
                         round(100 * (20 + 8) / 90, 2))                                                    # IC weight
        self.assertEqual(S.fit0(dict(base, role="AI", level="senior", title_en="AI Team Lead")),
                         round(100 * (40 + 8) / 90, 2))                                                    # lead word
        self.assertEqual(S.fit0(dict(base, role="AI", level="lead", title_en="Generative AI Engineer")),
                         round(100 * (40 + 15) / 90, 2))                                                   # lead level
        self.assertEqual(S.fit0(dict(base, role="AI", level="other", title_en="Head of AI"),
                                {"family": "ai_lead", "level": "director"}),
                         round(100 * (40 + 15) / 90, 2))                                                   # director

    def test_level_key_synonyms(self):
        for raw, want in (("Team Leader", "lead"), ("leader", "lead"), ("SVP", "director"), ("EVP", "director"),
                          ("ראש צוות", "lead"), ("מנהל פיתוח", "manager"), ("ארכיטקט", "principal"),
                          ("מפתח בכיר", "senior"), ("Engineering Manager", "manager"), ("Head of", "director")):
            self.assertEqual(S.level_key(raw), want, raw)
        for raw in ("ahead", "system", "item"):
            self.assertEqual(S.level_key(raw), raw)

    def test_tiers_score_the_same(self):
        """Location filters jobs but adds no points: core, edge, remote_local and unknown score alike."""
        self.finish_baseline()
        places = (("Tel Aviv-Yafo", "unknown", "core"), ("Netanya", "unknown", "edge"),
                  ("Israel", "remote", "remote_local"), ("Israel", "unknown", "unknown"))
        posts = [li(4400000100 + i, "Tierco%d" % i, "Team Lead", location=loc, workplace=wp)
                 for i, (loc, wp, _) in enumerate(places)]
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(posts))
        got = []
        for i, (_, _, tier) in enumerate(places):
            k = self.key("Tierco%d" % i, "Team Lead")
            self.label(k)
            j = self.job(k)
            got.append((j["tier"], j["passes"], j["fit0"], j["fit"], j["bucket"]))
        self.assertEqual([g[0] for g in got], [p[2] for p in places])
        self.assertEqual({g[1:] for g in got}, {(1, round(100 * 60 / 90, 2), 67, "look")})   # v1.13: no ad, stack 0

    def test_caps_and_share(self):
        f0 = 90
        self.assertEqual(S.final_fit(f0, True, None), 74)                       # not strictly checked yet
        v = {"items": [{}] * 4, "share_confirmed": 0.75, "hard_gate_missing": False}
        self.assertEqual(S.final_fit(f0, True, v), round(90 * 0.875))           # 79
        self.assertEqual(S.final_fit(f0, True, dict(v, hard_gate_missing=True)), 59)
        self.assertEqual(S.final_fit(f0, False, v), 74)                          # no job ad caps at 74
        self.assertEqual(S.final_fit(f0, True, dict(v, share_confirmed=0.0)), 45)
        self.assertEqual(S.final_fit(f0, True, dict(v, share_confirmed=1.0)), 90)
        self.assertIsNone(S.final_fit(None, True, v))

    def test_buckets(self):
        self.assertEqual([S.bucket(x) for x in (100, 75, 74, 60, 59, 45, 44, None)],
                         ["strong", "strong", "look", "look", "stretch", "stretch", None, None])

    def test_labels_drive_fit_in_store(self):
        self.finish_baseline()
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps([li(4400000004, "A", "Team Lead")]))
        k = self.key("A", "Team Lead")
        r = self.label(k)
        self.assertEqual(r["labeled"], 1)
        j = self.job(k)
        # v1.13: no JD -> code stores stack_match 0 (the 0.8 sent is ignored): (40 + 15 + 5) / 90
        self.assertEqual((j["fit0"], j["fit"], j["bucket"]), (66.67, 67, "look"))
        self.assertEqual(json.loads(j["labels_json"])["stack_match"], 0.0)
        bad = self.cli("apply-labels", "--stdin", stdin=json.dumps([{"job_key": k, "role": "CEO"},
                                                                     {"job_key": "0" * 16, "role": "TL"},
                                                                     {"job_key": k, "role": "TL", "stack_match": 7}]))
        self.assertEqual((bad["labeled"], len(bad["rejected"])), (0, 3))


# ---------------------------------------------------------------------------------------------
# Quote audit
# ---------------------------------------------------------------------------------------------

class TestAudit(Env):
    def s2(self):
        return S.section2_norm()

    def test_ledger_sections(self):
        secs = S.ledger_sections()
        self.assertEqual(sorted(secs), ["0", "1", "2", "3", "4", "5", "6"])
        self.assertTrue(secs["2"].startswith("## 2."))
        self.assertNotIn("## 3.", secs["2"].replace("```\n## 3. Prohibitions (a decoy", ""))
        self.assertIn("Prohibitions", S.ledger_text(["3"]))
        out = self.cli("ledger", "--sections", "2,5")
        self.assertIn("eight engineers", out["text"])
        self.assertIn("Foo Labs", out["text"])
        self.assertNotIn("nine hundred", out["text"])

    def test_verbatim_passes_paraphrase_fails(self):
        bans = S.load_capability_bans()      # v1.10: only capability bans decide in code
        items = [
            {"req": "Leadership of an engineering team", "req_short": "team leadership", "verdict": "confirmed",
             # bold markers and a line break differ from the ledger; the words are verbatim
             "quote": "Leads a product team of eight engineers across web, services and data",
             "hard_gate": True},
            {"req": "Node.js microservices", "req_short": "Node.js", "verdict": "confirmed",
             "quote": "Designs and runs **Java and Python services on Kubernetes**, backed by PostgreSQL"},
            {"req": "Kubernetes in production", "req_short": "Kubernetes", "verdict": "confirmed",
             "quote": "Runs large Kubernetes clusters in production"},                     # paraphrase
            {"req": "Team of nine hundred", "req_short": "huge team", "verdict": "confirmed",
             "quote": "Leads a team of nine hundred engineers on Mars."},                  # outside section 2
            {"req": "Experience with Haskell at high-scale", "req_short": "Haskell", "verdict": "confirmed",
             "quote": "Runs AWS infrastructure end to end"},                               # capability ban
            {"req": "Apex triggers", "req_short": "Apex", "verdict": "absent", "quote": ""},
            {"req": "Exact years at Initech", "req_short": "Initech years", "verdict": "open5", "quote": ""},
            {"req": "AWS", "req_short": "AWS", "verdict": "confirmed", "quote": "AWS"},     # too short to prove
        ]
        res = S.audit_items(items, self.s2(), bans)
        got = [i["verdict"] for i in res["items"]]
        self.assertEqual(got, ["confirmed", "confirmed", "absent", "absent", "absent", "absent", "open5", "absent"])
        self.assertIn("not verbatim", res["items"][2]["reason"])
        self.assertIn("capability the user lacks: Haskell", res["items"][4]["reason"])
        self.assertEqual(res["share_confirmed"], round(2 / 8, 4))
        self.assertFalse(res["hard_gate_missing"])
        self.assertEqual(res["downgraded"], 4)
        self.assertEqual(res["match"], "team leadership; Node.js")
        for word in ("Kubernetes", "huge team", "Haskell"):
            self.assertNotIn(word, res["match"])
        self.assertIn("Kubernetes", res["gap"])

    def test_banned_term_forces_absent_even_with_verbatim_quote(self):
        res = S.audit_items([{"req": "Experience with Apex", "req_short": "Apex", "verdict": "confirmed",
                              "quote": "Runs AWS infrastructure end to end", "hard_gate": True}],
                            self.s2(), S.load_capability_bans())
        self.assertEqual(res["items"][0]["verdict"], "absent")
        self.assertTrue(res["hard_gate_missing"])
        self.assertEqual(res["match"], "")

    def test_apply_verify_end_to_end(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        posts = fixture("core_postings.json")
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps([posts[0]]))
        k = self.key("Acme Cloud", "Backend Team Leader")
        self.label(k, stack_match=1.0, domain_match=1.0)        # fit0 = 100*(40+25+15+10)/90 = 100
        pv = self.cli("pending-verify")
        self.assertEqual([x["job_key"] for x in pv], [k])
        self.assertGreaterEqual(len(pv[0]["requirements"]), 4)
        items = [
            {"req": pv[0]["requirements"][0], "req_short": "leading teams", "verdict": "confirmed",
             "quote": "First team-lead title in 2016", "hard_gate": True, "heading": "Identity"},
            {"req": pv[0]["requirements"][1], "req_short": "Node.js/Python", "verdict": "confirmed",
             "quote": "Java and Python services on Kubernetes"},
            {"req": pv[0]["requirements"][2], "req_short": "Kubernetes", "verdict": "confirmed",
             "quote": "runs Java and Python services on Kubernetes"},
            # v1.10: "high-scale" is a wording rule, not a capability, so the Apex line is the banned one
            {"req": "Hands-on Apex development for CRM workflows", "req_short": "Apex", "verdict": "confirmed",
             "quote": "Runs AWS infrastructure end to end"},
        ]
        out = self.cli("apply-verify", "--stdin", stdin=json.dumps([{"job_key": k, "items": items}]))
        j = out["jobs"][0]
        # The ad has 5 requirements; 4 were submitted (one is banned), the 5th counts as absent.
        self.assertEqual(len(j["items"]), 5)
        self.assertEqual(j["not_submitted"], 1)
        self.assertEqual(j["share_confirmed"], 0.6)
        self.assertEqual(j["fit"], round(100 * 0.8))     # 80
        self.assertEqual(j["bucket"], "strong")
        self.assertEqual(self.cli("pending-verify"), [])  # verified jobs leave the queue


# ---------------------------------------------------------------------------------------------
# Digest
# ---------------------------------------------------------------------------------------------

class TestDigest(Env):
    def _jobs(self, n, base=4500000000, prefix="Co"):
        return [li(base + i, "%s%02d" % (prefix, i), "Team Lead %02d" % i) for i in range(n)]

    def test_empty_day_renders(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        d = self.cli("digest")
        self.assertRegex(d["subject"], r"^Daily digest · (Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d{1,2} [A-Z][a-z]{2} · 0 \+ 0$")
        self.assertIn("No new strong or worth-a-look roles today.", d["body"])
        self.assertIn("Sources:", d["body"])
        self.assertLessEqual(len(d["body"].splitlines()), 25)
        self.assertEqual(d["to"], "candidate@inbox.test")

    def test_subject_is_neutral_and_dated(self):
        import datetime as dt
        local = dt.datetime(2037, 10, 12, 8, 0)
        self.assertEqual(R.subject(local, 2, 4), "Daily digest · Mon 12 Oct · 2 + 4")

    def test_line_budget_and_backlog_excluded(self):
        self.cli("run-start", "--mode", "manual")
        self.cli("ingest", "--source", "linkedin_alert", "--stdin",
                 stdin=json.dumps(self._jobs(3, 4600000000, prefix="Old")))
        self.cli("run-finish")                                   # those 3 are backlog
        self.cli("run-start", "--mode", "manual")
        self.cli("set-tracker", "--url", "https://claude.ai/artifact/abc")
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(self._jobs(30)))
        conn = self.db()
        keys = [r["job_key"] for r in ST.rows(conn, "SELECT job_key FROM jobs")]
        conn.close()
        labels = [{"job_key": k, "role": "TL", "level": "lead", "stack_match": 0.8, "domain_match": 0.5,
                   "blockers": []} for k in keys]
        self.cli("apply-labels", "--stdin", stdin=json.dumps(labels))
        # Make 12 of them strong by pretending they were strictly checked with a job ad.
        conn = self.db()
        strong = [self.key("Co%02d" % i, "Team Lead %02d" % i) for i in range(12)]
        for k in strong:
            conn.execute("UPDATE jobs SET has_jd=1, verify_json=? WHERE job_key=?",
                         (json.dumps({"items": [{}], "share_confirmed": 1.0, "hard_gate_missing": False}), k))
            _ad_labels(conn, k)
            ST.refresh_fit(conn, k)
        ST.record_event(conn, {"company": "Gringotts", "role": "Vault Software Team Lead", "status": "applied"}, "m1", None)
        ST.record_event(conn, {"company": "Planet Express", "role": None, "status": "viewed"}, "m2", None)
        conn.commit()
        conn.close()
        d = self.cli("digest")
        lines = d["body"].splitlines()
        self.assertLessEqual(len(lines), 25)
        self.assertEqual(d["counts"]["strong"], 12)
        self.assertEqual(d["counts"]["look"], 18)
        self.assertTrue(d["subject"].endswith("· 12 + 18"))
        self.assertTrue(any(l.startswith("Tracker: https://claude.ai/artifact/abc") for l in lines))
        self.assertTrue(any(l.startswith("ALREADY SENT") for l in lines))     # v1.3: replaces "Pipeline"
        self.assertFalse(any("Old0" in l or "460000000" in l for l in lines))   # backlog never appears
        conn = self.db()
        self.assertEqual(ST.one(conn, "SELECT COUNT(*) AS n FROM jobs WHERE backlog=1 AND bucket IS NOT NULL")["n"], 3)
        conn.close()
        # digest-sent marks what was listed; the next digest no longer lists it
        self.cli("run-finish", "--digest-sent", "1")
        self.cli("run-start", "--mode", "manual")
        d2 = self.cli("digest")
        self.assertEqual((d2["counts"]["strong"], d2["counts"]["look"]), (0, 0))

    def test_manual_status_wins_in_digest(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        self.cli("ingest", "--source", "linkedin_alert", "--stdin",
                 stdin=json.dumps([li(4500009001, "Zeta", "Backend Team Lead"),
                                   li(4500009002, "Omega", "Platform Team Lead")]))
        conn = self.db()
        conn.execute("UPDATE jobs SET status_manual='interviewing' WHERE company_norm='zeta'")
        ST.record_event(conn, {"company": "Zeta", "role": "Backend Team Lead", "status": "rejected"}, "z1", None)
        ST.record_event(conn, {"company": "Omega", "role": "Platform Team Lead", "status": "rejected"}, "o1", None)
        conn.commit()
        conn.close()
        body = self.cli("digest")["body"]
        self.assertRegex(body, r"\nOmega — Platform Team Lead · \d{1,2} [A-Z][a-z]{2} · rejected\n")   # v1.3 format
        self.assertNotIn("Zeta", body)

    def test_render_budget_pure(self):
        import datetime as dt
        job = {"job_key": "k", "fit": 80, "title": "T" * 200, "company": "C", "city": "Tel Aviv",
               "workplace": "hybrid", "match": "m", "gap": "g", "links": [{"source": "x", "url": "https://u"}],
               "applied_before": True}
        data = {"date": dt.datetime(2037, 10, 11), "strong": [job] * 20, "look": [job] * 20,
                "pipeline": [{"company": "A", "role": "R", "status": "applied"}] * 20,
                "notes": ["Baseline run: 3 jobs"], "sources": {"boards_total": 30, "boards_ok": 28,
                                                                "failed": [{"company": "X", "error": "parser",
                                                                            "streak": 3}]},
                "tracker_url": "https://t"}
        for budget in (25, 12, 6):
            res = R.render_digest(data, budget)
            self.assertLessEqual(len(res["body"].splitlines()), budget)
        res = R.render_digest(data)
        self.assertIn("applied before", res["body"])
        self.assertIn("X (parser, 3 runs)", res["body"])


# ---------------------------------------------------------------------------------------------
# Tracker export and pull
# ---------------------------------------------------------------------------------------------

JOBROW_KEYS = {"job_key", "title", "title_orig", "company", "location", "city", "tier", "workplace", "fit", "bucket",
               "match", "gap", "why", "links", "first_seen", "posted_at", "applied_before", "pipeline", "flags",
               "role_group", "checked", "has_ad"}   # v1.13: checked = a strict check is stored; has_ad


class TestTracker(Env):
    def _prep(self, n=12):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        posts = [li(4700000000 + i, "Firm%02d" % i, "ראש/ת צוות פיתוח %d" % i, location="פתח תקווה") for i in range(n)]
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(posts))
        conn = self.db()
        keys = [r["job_key"] for r in ST.rows(conn, "SELECT job_key FROM jobs ORDER BY job_key")]
        conn.close()
        self.cli("apply-labels", "--stdin", stdin=json.dumps(
            [{"job_key": k, "role": "TL", "level": "lead", "stack_match": 0.6, "domain_match": 0.5, "blockers": [],
              "title_en": "Apps Development Team Lead", "why": "x" * 250} for k in keys]))
        return keys

    def test_doc_shape(self):
        keys = self._prep(3)
        out = self.cli("tracker-export")
        self.assertEqual(len(out["docs"]), 1)
        d = out["docs"][0]
        self.assertEqual(d["collection"], "runs")
        with open(d["file_path"], encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(set(doc) - {"counts"}, {"run_id", "seq", "created_at", "baseline", "jobs", "closed",
                                                 "health", "schedule"})
        self.assertEqual(doc["schedule"], {"tz": "Asia/Jerusalem", "work_days": ["Sun", "Mon", "Tue", "Wed", "Thu"],
                                           "time": "07:30"})                 # from the sample profile
        self.assertIsInstance(doc["seq"], int)
        self.assertFalse(doc["baseline"])
        self.assertEqual(len(doc["jobs"]), 3)
        row = doc["jobs"][0]
        self.assertEqual(set(row), JOBROW_KEYS)
        self.assertEqual(row["title"], "Apps Development Team Lead")
        self.assertTrue(row["title_orig"].startswith("ראש/ת צוות"))
        self.assertIn(row["bucket"], ("strong", "look", "stretch"))
        self.assertIn("no_jd", row["flags"])
        self.assertTrue(row["links"][0]["url"].startswith("https://www.linkedin.com/jobs/view/"))
        self.assertLessEqual(os.path.getsize(d["file_path"]), 400 * 1024)
        self.assertEqual(sorted(r["job_key"] for r in doc["jobs"]), sorted(keys))

    def test_chunking_and_only_changed_rows(self):
        self._prep(12)
        os.environ["JOBSCAN_DOC_BYTES"] = "3000"
        out = self.cli("tracker-export")
        self.assertGreater(len(out["docs"]), 1)
        seqs, total = [], 0
        for d in out["docs"]:
            self.assertLessEqual(os.path.getsize(d["file_path"]), 3000)
            with open(d["file_path"], encoding="utf-8") as f:
                doc = json.load(f)
            seqs.append(doc["seq"])
            total += len(doc["jobs"])
        self.assertEqual(total, 12)
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(set(seqs)), len(seqs))
        again = self.cli("tracker-export")            # idempotent within the run
        self.assertEqual(again["docs"], out["docs"])
        self.assertEqual(again["rows"], 0)
        self.cli("run-finish", "--tracker", "1")
        self.cli("run-start", "--mode", "manual")
        conn = self.db()
        one = ST.rows(conn, "SELECT job_key FROM jobs LIMIT 1")[0]["job_key"]
        conn.close()
        self.label(one, why="changed")
        nxt = self.cli("tracker-export")
        self.assertEqual(nxt["rows"], 1)
        with open(nxt["docs"][0]["file_path"], encoding="utf-8") as f:
            doc = json.load(f)
        self.assertGreater(doc["seq"], max(seqs))
        self.assertEqual([r["job_key"] for r in doc["jobs"]], [one])

    def test_failed_tracker_write_is_re_exported(self):
        self._prep(2)
        self.cli("tracker-export")
        self.cli("run-finish", "--tracker", "0")
        self.cli("run-start", "--mode", "manual")
        self.assertEqual(self.cli("tracker-export")["rows"], 2)

    def test_closed_list(self):
        keys = self._prep(2)
        self.cli("tracker-export")
        conn = self.db()
        conn.execute("UPDATE jobs SET status='closed' WHERE job_key=?", (keys[0],))
        conn.commit()
        conn.close()
        out = self.cli("tracker-export")
        with open(out["docs"][-1]["file_path"], encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc["closed"], [keys[0]])

    def test_tracker_pull_shapes(self):
        keys = self._prep(3)
        d = os.path.join(self.state, "runs", "r1", "pull")   # v1.13: --dir lives inside STATE/runs
        os.makedirs(d)
        with open(os.path.join(d, "list.json"), "w") as f:
            json.dump({"documents": [{"id": keys[0], "data": {"status": "shortlist", "note": "nice",
                                                               "updated_at": "2037-10-11T10:00:00Z"}},
                                     {"id": "status/" + keys[1], "data": {"status": "bogus"}}]}, f)
        with open(os.path.join(d, keys[2] + ".json"), "w") as f:
            json.dump({"status": "applied", "note": "", "updated_at": "2037-10-11T11:00:00Z"}, f)
        out = self.cli("tracker-pull", "--dir", d)
        self.assertEqual((out["updated"], out["invalid"]), (2, 1))
        self.assertEqual(self.job(keys[0])["status_manual"], "shortlist")
        self.assertEqual(self.job(keys[2])["status_manual"], "applied")
        self.assertEqual(self.cli("tracker-pull", "--dir", d)["updated"], 0)   # idempotent


# ---------------------------------------------------------------------------------------------
# Run lifecycle
# ---------------------------------------------------------------------------------------------

class TestRuns(Env):
    def test_start_finish(self):
        r = self.cli("run-start", "--mode", "manual", "--session-id", "eeeeeeee-0000-4000-8000-0000000000e1")
        for k in ("skip", "reason", "run_id", "since", "first_run", "gmail_queries", "capture_dir",
                  "tracker_url", "ledger_path", "recipient"):
            self.assertIn(k, r)
        self.assertNotIn("linkedin", r)                  # LinkedIn is read only through alert emails
        self.assertEqual(r["recipient"], "candidate@inbox.test")
        flag = ST.read_json(os.path.join(self.state, "run.flag"))
        self.assertEqual(set(flag), {"run_id", "mode", "started_at", "expires_at", "session_id"})
        self.assertEqual((flag["run_id"], flag["session_id"]), (r["run_id"], "eeeeeeee-0000-4000-8000-0000000000e1"))
        self.assertTrue(os.path.isdir(r["capture_dir"]))
        self.assertEqual(oct(os.stat(self.state).st_mode & 0o777), "0o700")
        self.assertEqual(oct(os.stat(os.path.join(self.state, "run.flag")).st_mode & 0o777), "0o600")
        again = self.cli("run-start", "--mode", "manual", "--session-id", "eeeeeeee-0000-4000-8000-0000000000e1")
        self.assertEqual((again["skip"], again["run_id"]), (False, r["run_id"]))
        fin = self.cli("run-finish", "--digest-sent", "1", "--tracker", "1")
        self.assertFalse(os.path.exists(os.path.join(self.state, "run.flag")))
        self.assertTrue(os.path.exists(fin["done_stamp"]))
        self.assertTrue(fin["done_stamp"].endswith(ST.today_local() + ".stamp"))
        self.assertTrue(self.cli("run-finish")["already_finished"])
        sched = self.cli("run-start", "--mode", "scheduled")
        self.assertTrue(sched["skip"])
        self.assertIn("done", sched["reason"])
        self.assertFalse(os.path.exists(os.path.join(self.state, "run.flag")))
        self.assertFalse(self.cli("run-start", "--mode", "manual")["skip"])   # manual runs anyway

    def test_fail(self):
        r = self.cli("run-start", "--mode", "scheduled")
        out = self.cli("run-fail", "--error", "Gmail tools missing")
        self.assertFalse(os.path.exists(os.path.join(self.state, "run.flag")))
        lf = ST.read_json(os.path.join(self.state, "LAST_FAILURE"))
        self.assertEqual((lf["run_id"], lf["error"]), (r["run_id"], "Gmail tools missing"))
        self.assertEqual(out["run_id"], r["run_id"])
        st = self.cli("status")
        self.assertEqual(st["last_run"]["status"], "failed")
        self.assertEqual(st["last_failure"]["error"], "Gmail tools missing")
        self.assertIsNone(st["last_success"])
        nxt = self.cli("run-start", "--mode", "scheduled")
        self.assertFalse(nxt["skip"])
        self.assertTrue(nxt["first_run"])      # a failed first run does not end the baseline
        d = self.cli("digest")
        self.assertIn("Previous run failed: Gmail tools missing", d["body"])

    def test_pause_and_expiry(self):
        self.cli("pause", "--until", "2099-01-01")
        sk = self.cli("run-start", "--mode", "scheduled")
        self.assertTrue(sk["skip"])
        self.assertIn("paused", sk["reason"])
        self.cli("resume")
        r1 = self.cli("run-start", "--mode", "scheduled")
        self.assertFalse(r1["skip"])
        flag = ST.read_json(os.path.join(self.state, "run.flag"))
        flag["expires_at"] = "2000-01-01T00:00:00Z"
        ST.write_json(os.path.join(self.state, "run.flag"), flag)
        r2 = self.cli("run-start", "--mode", "manual")
        self.assertNotEqual(r2["run_id"], r1["run_id"])
        self.assertEqual(self.cli("status")["counts"]["jobs"], 0)

    def test_switches(self):
        for gone in (("linkedin", "off"), ("li-check",), ("wait", "--min", "0", "--max", "0")):
            with self.assertRaises(J.CliError):                  # no LinkedIn page reads, no pacing waits
                self.cli(*gone)
        self.assertEqual(self.cli("set-tracker", "--url", "https://claude.ai/artifact/x")["tracker_url"],
                         "https://claude.ai/artifact/x")
        self.assertEqual(self.cli("status")["tracker_url"], "https://claude.ai/artifact/x")
        with self.assertRaises(J.CliError):
            self.cli("set-tracker", "--url", "http://insecure")


    def test_seen_messages_and_tailor_input(self):
        conn = self.db()
        ST.mark_message(conn, {"id": "m1", "thread_id": "t1", "sender": "a", "subject": "s", "date": None},
                        "other", None, "ignored")
        conn.commit()
        conn.close()
        self.assertEqual(self.cli("seen-messages", "--ids", "m1,m2,t1,m2")["unseen"], ["m2"])
        posts = fixture("core_postings.json")
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps([posts[0]]))
        self.cli("ingest", "--source", "comeet", "--stdin", stdin=json.dumps([posts[3]]))
        gh = self.cli("tailor-input", "--job-key", self.key("Acme Cloud", "Backend Team Leader"))
        self.assertEqual(gh, {"kind": "url", "value": "https://job-boards.greenhouse.io/acme/jobs/1001",
                              "job_key": self.key("Acme Cloud", "Backend Team Leader")})
        cm = self.cli("tailor-input", "--job-key", self.key("Initech", "ראש/ת צוות פיתוח"))
        self.assertEqual(cm["kind"], "text")
        self.assertIn("Node.js", cm["value"])


# ---------------------------------------------------------------------------------------------
# collect-ats against a fake feeds module (independent of B1)
# ---------------------------------------------------------------------------------------------

def gh_post(slug, jid, company, title, loc="Tel Aviv, Israel"):
    return {"source": "greenhouse", "source_key": "gh:%s:%s" % (slug, jid), "company": company, "title": title,
            "location": loc, "workplace": "unknown", "url": "https://boards.greenhouse.io/%s/jobs/%s" % (slug, jid),
            "posted_at": None, "description": "Requirements:\n- 5+ years leading teams\n", "li_job_id": None,
            "apply_url": None, "extra": {}}


class TestCollectATS(Env):
    def fake(self, postings, health):
        mod = types.ModuleType("feeds")
        mod.load_watchlist = lambda path=None: [
            {"company": "Acme", "ats": "greenhouse", "slug": "acme", "uid": None, "token": None, "eu": False},
            {"company": "Down", "ats": "lever", "slug": "down", "uid": None, "token": None, "eu": False}]
        mod.fetch_all = lambda boards, timeout=20: (list(postings), dict(health))
        sys.modules["feeds"] = mod

    def test_idempotent_close_and_streak(self):
        ok = {"ok": True, "http": 200, "count": 2, "error": None}
        bad = {"ok": False, "http": 500, "count": 0, "error": "http 500"}
        two = [gh_post("acme", 1, "Acme", "Team Lead"), gh_post("acme", 2, "Acme", "Engineering Manager")]
        self.cli("run-start", "--mode", "manual")
        self.fake(two, {"Acme": ok, "Down": bad})
        r1 = self.cli("collect-ats")
        self.assertEqual((r1["boards"], r1["ok"], r1["new"]), (2, 1, 2))
        self.assertEqual(r1["failed"], [{"company": "Down", "error": "http 500"}])
        r2 = self.cli("collect-ats")                       # same run: nothing new, streak unchanged
        self.assertEqual((r2["new"], r2["seen"]), (0, 2))
        self.assertEqual(ST.health_map(self.db())["Down"]["streak"], 1)
        self.cli("run-finish")
        # Run 2 and 3: posting 2 disappears from successful fetches -> closed after two misses.
        for n in (2, 3):
            self.cli("run-start", "--mode", "manual")
            self.fake(two[:1], {"Acme": ok, "Down": bad})
            res = self.cli("collect-ats")
            self.cli("collect-ats")                        # a repeat in one run must not add a miss
            self.cli("run-finish")
        self.assertEqual(res["closed"], 1)
        self.assertEqual(self.job(self.key("Acme", "Engineering Manager"))["status"], "closed")
        self.assertEqual(self.job(self.key("Acme", "Team Lead"))["status"], "open")
        self.assertEqual(ST.health_map(self.db())["Down"]["streak"], 3)

    def test_failed_board_never_closes(self):
        ok = {"ok": True, "http": 200, "count": 1, "error": None}
        self.fake([gh_post("acme", 1, "Acme", "Team Lead")], {"Acme": ok, "Down": ok})
        self.cli("collect-ats")
        for day in ("2037-10-12T06:00:00Z", "2037-10-13T06:00:00Z", "2037-10-14T06:00:00Z"):
            os.environ["JOBSCAN_NOW"] = day
            self.fake([], {"Acme": {"ok": False, "http": 200, "count": 0, "error": "parser"}, "Down": ok})
            self.cli("collect-ats")
        self.assertEqual(self.job(self.key("Acme", "Team Lead"))["status"], "open")


# ---------------------------------------------------------------------------------------------
# ingest-capture with the shared fixtures (needs B1's alerts.py)
# ---------------------------------------------------------------------------------------------

def capture(tool, tuid, response):
    return {"tool_name": "mcp__claude_ai_Gmail__%s" % tool, "tool_input": {"threadId": tuid},
            "tool_use_id": tuid, "captured_at": "2031-03-17T06:00:00Z", "response": response}


# The mail fixtures are dated March 2031; the tests that read them run on a clock just after.
FIXTURE_NOW = "2031-03-17T06:00:00Z"      # Monday 17 Mar 2031, 08:00 in Israel (UTC+2)


@unittest.skipUnless(_have("alerts"), "alerts.py (B1) is not available")
class TestCapture(Env):
    def write(self, capdir, name, obj):
        with open(os.path.join(capdir, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)

    def test_alerts_and_status(self):
        os.environ["JOBSCAN_NOW"] = FIXTURE_NOW
        r = self.cli("run-start", "--mode", "manual")
        cap = r["capture_dir"]
        self.write(cap, "get_thread_a.json", capture("get_thread", "a", fixture("linkedin_alert_1.json")))
        # The second alert as a JSON *string* response, as the hook may store it.
        self.write(cap, "get_thread_b.json", capture("get_thread", "b", json.dumps(fixture("linkedin_alert_2.json"))))
        msgs = []
        for m in fixture("status_emails.json"):
            msgs.append({"id": m["id"], "threadId": m["id"], "date": m["date"], "sender": m["sender"],
                         "subject": m["subject"], "snippet": m["snippet"], "plaintextBody": m["snippet"]})
        for m in msgs:
            self.write(cap, "get_thread_%s.json" % m["id"],
                       capture("get_thread", m["id"], {"id": m["id"], "messages": [m]}))
        out = self.cli("ingest-capture")
        self.assertEqual(out["alerts"]["emails"], 2)
        self.assertEqual(out["alerts"]["jobs"], 7)
        conn = self.db()
        jobs = ST.rows(conn, "SELECT * FROM jobs")
        self.assertEqual(len(jobs), 7)
        passing = {j["title"] for j in jobs if j["passes"]}
        self.assertNotIn("Senior Clinical Trials Manager (Diagnostics)", passing)
        self.assertEqual(len(passing), 6)
        wayne = [j for j in jobs if j["company_norm"] == "wayne logistics"]     # the Latin part of a mixed name
        self.assertEqual(len(wayne), 1)
        sterling = [j for j in jobs if j["company_norm"] == "sterling cooper"][0]  # a test alias folds the name
        self.assertEqual(sterling["title_norm"], "warehouse systems team lead")      # "- Position No. ..." goes
        urls = [p["url"] for p in ST.rows(conn, "SELECT url FROM postings")]
        self.assertTrue(all(re.match(r"^https://www\.linkedin\.com/jobs/view/\d+/$", u) for u in urls), urls)
        # status events: every non-null expect is recorded as an event, and the company's application
        # is at least that far along (forward-only: Dunder Mifflin is seeded 'interviewing', so 'viewed'
        # does not move it back). A null expect records no event.
        for m in fixture("status_emails.json"):
            exp = m["expect"]
            evs = [e["status"] for e in ST.rows(conn, "SELECT status FROM events WHERE msg_id=?", (m["id"],))]
            if not exp:
                self.assertEqual(evs, [], m["id"])
                continue
            self.assertEqual(evs, [exp["status"]], m["id"])
            cn = T.norm_company(exp["company"])
            ranks = [a["rank"] for a in ST.rows(conn, "SELECT rank FROM applications WHERE company_norm=?", (cn,))]
            self.assertTrue(ranks, exp)
            self.assertGreaterEqual(max(ranks), ST.RANK[exp["status"]], exp)
        seeded = ST.one(conn, "SELECT status FROM applications WHERE company_norm='dunder mifflin' AND role_norm=''")
        self.assertEqual(seeded["status"], "interviewing")
        conn.close()
        again = self.cli("ingest-capture")
        self.assertEqual(again["processed"], 0)
        self.assertEqual(self.count("jobs"), 7)
        for root, _, files in os.walk(self.state):
            for f in files:
                with open(os.path.join(root, f), "rb") as fh:
                    blob = fh.read()
                self.assertNotIn(b"otpToken", blob, f)
                self.assertNotIn(b"midToken", blob, f)

    def test_no_capture_file_keeps_tokens(self):
        os.environ["JOBSCAN_NOW"] = FIXTURE_NOW
        r = self.cli("run-start", "--mode", "manual")
        cap = r["capture_dir"]
        self.write(cap, "get_thread_a.json", capture("get_thread", "a", fixture("linkedin_alert_1.json")))
        self.write(cap, "get_thread_b.json", capture("get_thread", "b", json.dumps(fixture("linkedin_alert_2.json"))))
        with open(os.path.join(cap, "get_thread_broken.json"), "w", encoding="utf-8") as f:
            f.write('{"tool_name": "mcp__claude_ai_Gmail__get_thread", "response": "View job: '
                    'https://www.linkedin.com/comm/jobs/view/4031000111/?otpToken=SECRET_OTP&midToken=M" BROKEN')
        out = self.cli("ingest-capture")
        self.assertEqual((out["deleted"], out["kept_scrubbed"]), (2, 1))
        self.assertEqual(sorted(os.listdir(cap)), ["get_thread_broken.json"])   # parsed captures are gone
        for name in os.listdir(cap):
            with open(os.path.join(cap, name), encoding="utf-8") as f:
                blob = f.read()
            self.assertNotIn("otpToken", blob)
            self.assertNotIn("SECRET_OTP", blob)
            self.assertNotIn("midToken", blob)
        self.assertEqual(self.count("jobs"), 7)

    def test_board_mail_needs_extraction(self):
        r = self.cli("run-start", "--mode", "manual")
        cap = r["capture_dir"]
        msg = {"id": "bm1", "threadId": "bm1", "date": "2037-10-10T07:00:00Z", "sender": "alerts@alljobs.co.il",
               "subject": "משרות חדשות עבורך", "snippet": "ראש צוות פיתוח",
               "plaintextBody": "ראש/ת צוות פיתוח - חברה מובילה, פתח תקווה\n"
                                "https://www.alljobs.co.il/Search/UploadSingle.aspx?JobID=777&otpToken=SECRET\n"}
        self.write(cap, "get_thread_bm1.json", capture("get_thread", "bm1", {"id": "bm1", "messages": [msg]}))
        out = self.cli("ingest-capture")
        self.assertEqual(len(out["needs_extraction"]), 1)
        ne = out["needs_extraction"][0]
        self.assertEqual((ne["msg_id"], ne["kind"]), ("bm1", "board_alert"))
        with open(ne["body_path"], encoding="utf-8") as f:
            body = f.read()
        self.assertIn("JobID=777", body)
        self.assertNotIn("SECRET", body)
        self.assertEqual(oct(os.stat(ne["body_path"]).st_mode & 0o777), "0o600")
        # Still pending on a repeat call in the same run, until Claude ingests what it extracted.
        self.assertEqual(len(self.cli("ingest-capture")["needs_extraction"]), 1)
        job = {"source_key": "mail:bm1:1", "company": "", "title": "ראש/ת צוות פיתוח", "location": "פתח תקווה",
               "url": "https://www.alljobs.co.il/Search/UploadSingle.aspx?JobID=777&otpToken=SECRET"}
        res = self.cli("ingest", "--source", "board_email", "--stdin", stdin=json.dumps([job]))
        self.assertEqual(res["ingested"], 1)
        self.assertEqual(self.cli("ingest-capture")["needs_extraction"], [])
        k = T.sha16("mail:bm1:1")                     # hidden company -> keyed by source_key
        self.assertEqual(self.job(k)["agency"], 1)
        self.assertEqual(self.cli("seen-messages", "--ids", "bm1,zz")["unseen"], ["zz"])

    def test_forward_only(self):
        conn = self.db()
        ST.record_event(conn, {"company": "Acme", "role": "Team Lead", "status": "interviewing"}, "x1", None)
        r = ST.record_event(conn, {"company": "Acme", "role": "Team Lead", "status": "applied"}, "x2", None)
        self.assertFalse(r["advanced"])
        r = ST.record_event(conn, {"company": "Acme", "role": "Team Lead", "status": "rejected"}, "x3", None)
        self.assertTrue(r["advanced"])
        self.assertEqual(ST.one(conn, "SELECT status FROM applications WHERE company_norm='acme'")["status"],
                         "rejected")
        self.assertTrue(ST.record_event(conn, {"company": "Acme", "role": "Team Lead", "status": "rejected"},
                                        "x3", None)["duplicate"])
        conn.close()


# ---------------------------------------------------------------------------------------------
# v1.1 fix round: one regression test per fix
# ---------------------------------------------------------------------------------------------

def _urls_in(obj, acc=None):
    acc = [] if acc is None else acc
    if isinstance(obj, str):
        acc.extend(re.findall(r"https?://[^\s\"'<>|]+", obj))
    elif isinstance(obj, list):
        for x in obj:
            _urls_in(x, acc)
    elif isinstance(obj, dict):
        for x in obj.values():
            _urls_in(x, acc)
    return acc


class TestV11(Env):
    T0 = "2037-10-12T05:00:00Z"          # Monday 08:00 in Israel

    def flag(self):
        return ST.read_json(os.path.join(self.state, "run.flag"))

    def labels_for_all(self, **kw):
        conn = self.db()
        keys = [r["job_key"] for r in ST.rows(conn, "SELECT job_key FROM jobs WHERE passes=1 ORDER BY job_key")]
        conn.close()
        self.cli("apply-labels", "--stdin", stdin=json.dumps([dict(
            {"job_key": k, "role": "TL", "level": "lead", "stack_match": 0.8, "domain_match": 0.5, "blockers": []},
            **kw) for k in keys]))
        return keys

    # 1 -----------------------------------------------------------------------------------------
    def test_fix1_large_export_chunks_at_200k(self):
        self.assertEqual(T.load_config("profile.json")["limits"]["doc_bytes"], 200000)
        self.assertNotIn("JOBSCAN_DOC_BYTES", os.environ)
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        heb = "ראש צוות פיתוח מערכות " * 12
        posts = [li(4900000000 + i, "Company %04d %s" % (i, "x" * 120), "%s%04d" % (heb, i)) for i in range(400)]
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(posts))
        self.labels_for_all(why="w" * 290, blockers=["b" * 100])
        out = self.cli("tracker-export")
        self.assertGreater(len(out["docs"]), 1)
        rows = 0
        for d in out["docs"]:
            self.assertLessEqual(os.path.getsize(d["file_path"]), 200000, d["doc_id"])
            with open(d["file_path"], encoding="utf-8") as f:
                rows += len(json.load(f)["jobs"])
        self.assertEqual(rows, 400)

    # 2 -----------------------------------------------------------------------------------------
    def test_fix2_unsubmitted_requirements_count_absent(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        jd = "Requirements:\n" + "\n".join(
            "- Requirement %02d: experience with technology number %02d in production" % (i, i) for i in range(1, 21))
        post = dict(fixture("core_postings.json")[0], source_key="gh:bubbagump:77", company="Bubba Gump",
                    title="Engineering Team Lead", description=jd)
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps([post]))
        k = self.key("Bubba Gump", "Engineering Team Lead")
        self.label(k, stack_match=1.0, domain_match=1.0)            # fit0 100
        pv = self.cli("pending-verify")
        self.assertEqual(len(pv[0]["requirements"]), 20)
        two = [{"req": pv[0]["requirements"][0], "req_short": "r1", "verdict": "confirmed",
                "quote": "First team-lead title in 2016"},
               {"req": pv[0]["requirements"][1], "req_short": "r2", "verdict": "confirmed",
                "quote": "Java and Python services on Kubernetes"}]
        j = self.cli("apply-verify", "--stdin", stdin=json.dumps([{"job_key": k, "items": two}]))["jobs"][0]
        self.assertEqual((len(j["items"]), j["not_submitted"]), (20, 18))
        self.assertEqual(j["share_confirmed"], 0.1)
        self.assertEqual(j["fit"], round(100 * 0.55))               # 55, a stretch - never strong
        self.assertNotEqual(j["bucket"], "strong")
        self.assertTrue(all(i["reason"] == "not submitted (counts as absent)" for i in j["items"][2:]))
        # Re-worded or invented requirements cannot raise the share either.
        fake = [dict(two[0], req="Invented requirement that the ad never had at all", quote=two[0]["quote"])]
        j2 = self.cli("apply-verify", "--stdin", stdin=json.dumps([{"job_key": k, "items": fake}]))["jobs"][0]
        self.assertEqual((j2["share_confirmed"], len(j2["unmatched"])), (0.0, 1))

    # 3 -----------------------------------------------------------------------------------------
    def test_fix3_late_run_calls_work_and_extend(self):
        os.environ["JOBSCAN_NOW"] = self.T0
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual", "--session-id", "eeeeeeee-0000-4000-8000-00000000000e")
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps([li(4910000001, "Late", "Team Lead")]))
        self.labels_for_all()                                       # fit 74 (no job ad) -> look
        os.environ["JOBSCAN_NOW"] = "2037-10-12T05:50:00Z"          # +50 min, nothing in between
        self.assertIsNone(ST.active_flag())                         # the flag has expired ...
        d = self.cli("digest")                                      # ... but the run's own calls still work
        self.assertEqual(self.flag()["expires_at"], "2037-10-12T06:35:00Z")
        self.assertEqual(d["counts"]["look"], 1)
        self.cli("tracker-export")
        if _have("alerts"):
            self.assertEqual(self.cli("ingest-capture")["files"], 0)
        fin = self.cli("run-finish", "--digest-sent", "1")
        self.assertEqual(fin["digest_marked"], 1)
        os.environ["JOBSCAN_NOW"] = "2037-10-13T05:00:00Z"
        self.cli("run-start", "--mode", "manual", "--session-id", "eeeeeeee-0000-4000-8000-0000000000e2")
        self.assertEqual(self.cli("digest")["counts"]["look"], 0)   # not repeated

    def test_fix3_valid_flag_extends_but_dead_flag_is_not_revived_by_status(self):
        os.environ["JOBSCAN_NOW"] = self.T0
        self.cli("run-start", "--mode", "manual", "--session-id", "eeeeeeee-0000-4000-8000-00000000000e")
        os.environ["JOBSCAN_NOW"] = "2037-10-12T05:10:00Z"
        self.cli("status")
        self.assertEqual(self.flag()["expires_at"], "2037-10-12T05:55:00Z")
        os.environ["JOBSCAN_NOW"] = "2037-10-12T07:00:00Z"
        self.cli("status")
        self.assertEqual(self.flag()["expires_at"], "2037-10-12T05:55:00Z")
        self.cli("pending-labels")                                  # a run command keeps its run alive
        self.assertEqual(self.flag()["expires_at"], "2037-10-12T07:45:00Z")

    # 4 -----------------------------------------------------------------------------------------
    def test_fix4_run_start_with_an_active_run(self):
        os.environ["JOBSCAN_NOW"] = self.T0
        r = self.cli("run-start", "--mode", "manual", "--session-id", "aaaaaaaa-0000-4000-8000-00000000000a")
        same = self.cli("run-start", "--mode", "manual", "--session-id", "aaaaaaaa-0000-4000-8000-00000000000a")
        self.assertEqual((same["skip"], same["run_id"], same["reason"]), (False, r["run_id"], "active run resumed"))
        for argv in (("--session-id", "bbbbbbbb-0000-4000-8000-00000000000b"), ()):
            other = self.cli("run-start", "--mode", "manual", *argv)
            self.assertTrue(other["skip"])
            self.assertEqual(other["reason"], "another run is active since 08:00")
            self.assertIsNone(other["run_id"])
        stamp = os.path.join(self.state, "done", ST.today_local() + ".stamp")
        ST.write_json(stamp, {"run_id": "x"})
        sk = self.cli("run-start", "--mode", "scheduled", "--session-id", "aaaaaaaa-0000-4000-8000-00000000000a")
        self.assertEqual((sk["skip"], sk["reason"]), (True, "already done today"))
        os.remove(stamp)
        self.cli("pause", "--until", "2099-01-01")
        sk = self.cli("run-start", "--mode", "scheduled", "--session-id", "aaaaaaaa-0000-4000-8000-00000000000a")
        self.assertEqual((sk["skip"], sk["reason"]), (True, "paused until 2099-01-01"))
        self.assertEqual(self.flag()["run_id"], r["run_id"])        # the active run is untouched

    # 5 -----------------------------------------------------------------------------------------
    def test_fix5_fence_after_scheduled_runs_only(self):
        fence = os.path.join(self.state, "fence.json")
        os.environ["JOBSCAN_NOW"] = self.T0
        self.cli("run-start", "--mode", "manual", "--session-id", "dddddddd-0000-4000-8000-00000000000d")
        self.cli("run-finish")
        self.assertFalse(os.path.exists(fence))
        os.environ["JOBSCAN_NOW"] = "2037-10-13T05:00:00Z"
        self.cli("run-start", "--mode", "scheduled", "--session-id", "cccccccc-0000-4000-8000-00000000000c")
        out = self.cli("run-finish", "--digest-sent", "1", "--tracker", "1")
        self.assertEqual(out["fence"], fence)
        self.assertEqual(ST.read_json(fence), {"session_id": "cccccccc-0000-4000-8000-00000000000c", "run_id": "20371013-080000",
                                               "until": "2037-10-13T05:45:00Z"})
        self.assertEqual(oct(os.stat(fence).st_mode & 0o777), "0o600")
        os.remove(fence)
        os.environ["JOBSCAN_NOW"] = "2037-10-14T05:00:00Z"
        self.cli("run-start", "--mode", "scheduled", "--session-id", "eeeeeeee-0000-4000-8000-0000000000e2")
        self.cli("run-fail", "--error", "boom")
        self.assertEqual(ST.read_json(fence), {"session_id": "eeeeeeee-0000-4000-8000-0000000000e2", "run_id": "20371014-080000",
                                               "until": "2037-10-14T05:45:00Z"})
        os.remove(fence)
        self.cli("run-start", "--mode", "manual", "--session-id", "dddddddd-0000-4000-8000-0000000000d2")
        self.cli("run-fail", "--error", "interrupted")
        self.assertFalse(os.path.exists(fence))

    # 6 -----------------------------------------------------------------------------------------

    # 7 -----------------------------------------------------------------------------------------
    def test_fix7_run_fail_deletes_capture(self):
        r = self.cli("run-start", "--mode", "manual")
        with open(os.path.join(r["capture_dir"], "get_thread_x.json"), "w") as f:
            f.write('{"response": "otpToken=SECRET"}')
        out = self.cli("run-fail", "--error", "boom")
        self.assertTrue(out["capture_removed"])
        self.assertFalse(os.path.exists(r["capture_dir"]))

    # 8 -----------------------------------------------------------------------------------------
    def test_fix8_no_query_string_in_digest_or_tracker(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        gh = dict(fixture("core_postings.json")[0], apply_url="https://acme.example/apply?token=SECRET&x=1")
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps([gh]))
        mail = {"source_key": "mail:q1:1", "company": "Boardco", "title": "Backend Team Lead", "location": "Holon",
                "url": "https://www.alljobs.co.il/Search/UploadSingle.aspx?JobID=777&utm=x"}
        self.cli("ingest", "--source", "board_email", "--stdin", stdin=json.dumps([mail]))
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps([li(
            4920000001, "Lico", "Platform Team Lead",
            url="https://www.linkedin.com/comm/jobs/view/4920000001/?trk=a&otpToken=SECRET")]))
        self.labels_for_all()
        d = self.cli("digest")
        urls = _urls_in(d["body"])
        self.assertTrue(urls)
        out = self.cli("tracker-export")
        for doc in out["docs"]:
            with open(doc["file_path"], encoding="utf-8") as f:
                urls += _urls_in(json.load(f))
        self.assertGreaterEqual(len(urls), 6)
        self.assertEqual([u for u in urls if "?" in u], [])
        self.assertEqual([u for u in urls if "acme.example/apply" in u], [])   # apply_url is never exported

    # 9 -----------------------------------------------------------------------------------------
    def test_fix9_blockers_string_wrapped_other_types_rejected(self):
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps([li(4930000001, "Bco", "Team Lead")]))
        k = self.key("Bco", "Team Lead")
        r = self.label(k, blockers="needs Haskell")
        self.assertEqual(r["labeled"], 1)
        self.assertEqual(json.loads(self.job(k)["labels_json"])["blockers"], ["needs Haskell"])
        self.assertEqual(self.job(k)["fit0"], round(100 * 60 / 90 - 15, 2))   # 51.67 (v1.13: no ad, stack 0)
        for bad in ({"a": 1}, 5, True):
            r = self.label(k, blockers=bad)
            self.assertEqual((r["labeled"], len(r["rejected"])), (0, 1), bad)
            self.assertIn("blockers", r["rejected"][0]["reason"])

    # 11 ----------------------------------------------------------------------------------------
    def test_fix11_below_exported_once_closed_only_when_closed(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(
            [li(4940000001, "Aco", "Team Lead"), li(4940000002, "Bco", "Team Lead"),
             li(4940000003, "Cco", "Team Lead")]))
        self.labels_for_all()
        self.assertEqual(self.cli("tracker-export")["rows"], 3)
        a, b = self.key("Aco", "Team Lead"), self.key("Bco", "Team Lead")
        self.label(a, role="OTHER", stack_match=0, domain_match=0)  # fit 16.67: below the threshold
        conn = self.db()
        conn.execute("UPDATE jobs SET status='closed' WHERE job_key=?", (b,))
        conn.commit()
        conn.close()
        out = self.cli("tracker-export")
        self.assertEqual((out["below"], out["closed"]), (1, 1))
        with open(out["docs"][-1]["file_path"], encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc["closed"], [b])
        self.assertEqual([(r["job_key"], r["bucket"]) for r in doc["jobs"]], [(a, "below")])
        self.assertEqual(set(doc["jobs"][0]), JOBROW_KEYS)
        again = self.cli("tracker-export")
        self.assertEqual((again["rows"], again["below"], again["closed"]), (0, 0, 0))   # exported once

    def test_fix11_archived_job_goes_into_closed(self):
        os.environ["JOBSCAN_NOW"] = self.T0
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual", "--session-id", "aaaaaaaa-0000-4000-8000-00000000000a")
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps([li(4950000001, "Stale", "Team Lead")]))
        self.labels_for_all()
        self.assertEqual(self.cli("tracker-export")["rows"], 1)
        self.cli("run-finish")
        os.environ["JOBSCAN_NOW"] = "2037-11-12T05:00:00Z"          # 31 days unseen
        self.assertEqual(self.cli("run-start", "--mode", "manual", "--session-id", "bbbbbbbb-0000-4000-8000-00000000000b")["archived"], 1)
        k = self.key("Stale", "Team Lead")
        self.assertEqual(self.job(k)["status"], "archived")
        out = self.cli("tracker-export")
        with open(out["docs"][-1]["file_path"], encoding="utf-8") as f:
            self.assertEqual(json.load(f)["closed"], [k])
        self.assertEqual(self.cli("tracker-export")["closed"], 0)  # once

    # 12 ----------------------------------------------------------------------------------------
    def test_fix12_tracker_pull_missing_or_empty_dir(self):
        empty = os.path.join(self.state, "runs", "r1", "empty")   # v1.13: --dir lives inside STATE/runs
        os.makedirs(empty)
        for argv in (("--dir", os.path.join(self.state, "runs", "r1", "missing")), ("--dir", ""), (), ("--dir", empty)):
            out = self.cli("tracker-pull", *argv)
            self.assertEqual((out["docs"], out["updated"]), (0, 0), argv)


class TestRound2(Env):
    """Fix round 2: doc size worst case, scrubbed free text, HTML-escaped tokens, baseline wording."""

    def _all_state_bytes(self) -> bytes:
        out = b""
        for root, _, files in os.walk(self.state):
            for f in files:
                with open(os.path.join(root, f), "rb") as fh:
                    out += fh.read()
        return out

    def test_r2_doc_size_never_overshoots(self):
        import random
        rnd = random.Random(7)
        rows = [{"job_key": "%016x" % i, "title": "t" * rnd.randint(50, 400), "why": "w" * rnd.randint(0, 300)}
                for i in range(120)]
        base = {"run_id": "r", "seq": 0, "created_at": "2037-10-12T05:00:00Z", "baseline": False, "jobs": [],
                "closed": [], "health": {"Acme": {"ok": True, "count": 3, "streak": 0, "note": ""}},
                "counts": {"open": 120, "new": 120}}
        for limit in range(2000, 2400, 3):
            docs = R.chunk_docs(base, rows, ["%016x" % i for i in range(5)], limit)
            self.assertEqual(sum(len(d["jobs"]) for d in docs), 120)
            for i, d in enumerate(docs):
                d["seq"] = 10 ** 9 + i                 # the real seq is only filled in after chunking
                self.assertLessEqual(R.doc_size(d), limit, (limit, i))

    def test_r2_free_text_fields_are_scrubbed(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        evil = "https://evil.example/j?otpToken=SECRETZ&midToken=MIDZ"
        post = li(4960000001, "Evil Co &amp;otpToken=SECRETZ", "Team Lead " + evil,
                  location="Tel Aviv &otpToken=SECRETZ")
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps([post]))
        conn = self.db()
        k = ST.rows(conn, "SELECT job_key FROM jobs")[0]["job_key"]
        conn.close()
        self.label(k, title_en="Lead " + evil, why="see " + evil + " &amp;midToken=MIDZ", blockers=["x " + evil])
        self.cli("apply-verify", "--stdin", stdin=json.dumps([{"job_key": k, "items": [
            {"req": "Lead teams " + evil, "req_short": "lead " + evil, "verdict": "confirmed",
             "quote": "First team-lead title in 2016", "heading": "h " + evil}]}]))
        d = self.cli("digest")
        texts = [d["body"]]
        for doc in self.cli("tracker-export")["docs"]:
            with open(doc["file_path"], encoding="utf-8") as f:
                texts.append(f.read())
        row = json.loads(texts[1])["jobs"][0]
        self.assertTrue(row["title"].startswith("Lead https://evil.example/j"))
        self.assertIn("evil.example/j", row["match"])
        blob = "\n".join(texts)
        for bad in ("otpToken", "midToken", "SECRETZ", "MIDZ"):
            self.assertNotIn(bad, blob)
        self.assertEqual([u for u in _urls_in(blob) if "?" in u], [])
        state = self._all_state_bytes()
        for bad in (b"otpToken", b"midToken", b"SECRETZ", b"MIDZ"):
            self.assertNotIn(bad, state)

    def test_r2_html_escaped_and_plain_tokens(self):
        cases = ["a &amp;otpToken=SECRETA b", "a &otpToken=SECRETB b", "https://x.example/j?q=1&amp;otpToken=SECRETC",
                 "https://x.example/j?q=1&otpToken=SECRETD", "x amp%3BotpToken=SECRETE y", "&#38;midToken=SECRETF"]
        scrubbers = [T.scrub_text, T.strip_tokens]
        if _have("alerts"):
            import alerts
            scrubbers.append(J._scrubber(alerts))
        for fn in scrubbers:
            for raw in cases:
                out = fn(raw)
                self.assertNotIn("Token", out, (fn, raw, out))
                self.assertNotIn("SECRET", out, (fn, raw, out))
        self.assertEqual(T.scrub_text("myotpToken=keep"), "myotpToken=keep")  # not inside a word
        if _have("alerts"):
            r = self.cli("run-start", "--mode", "manual")
            msg = {"id": "he1", "threadId": "he1", "date": "2037-10-10T07:00:00Z", "sender": "alerts@alljobs.co.il",
                   "subject": "jobs", "snippet": "s",
                   "plaintextBody": "Team Lead https://www.alljobs.co.il/j?JobID=1&amp;otpToken=SECRETG\n"
                                    "loose &otpToken=SECRETH and &amp;midToken=SECRETI\n"}
            with open(os.path.join(r["capture_dir"], "get_thread_he1.json"), "w", encoding="utf-8") as f:
                json.dump(capture("get_thread", "he1", {"id": "he1", "messages": [msg]}), f)
            body_path = self.cli("ingest-capture")["needs_extraction"][0]["body_path"]
            with open(body_path, encoding="utf-8") as f:
                body = f.read()
            for bad in ("otpToken", "midToken", "SECRETG", "SECRETH", "SECRETI"):
                self.assertNotIn(bad, body)

    def test_r2_baseline_digest_counts_what_the_tracker_gets(self):
        self.cli("run-start", "--mode", "manual")                       # the baseline run
        self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(
            [li(4970000001, "Aco", "Team Lead"), li(4970000002, "Bco", "Team Lead"), li(4970000003, "Cco", "Team Lead")]))
        self.label(self.key("Aco", "Team Lead"))                        # fit 74: goes to the tracker
        self.label(self.key("Bco", "Team Lead"), role="OTHER", stack_match=0, domain_match=0)   # 25: below 45
        body = self.cli("digest")["body"]                               # Cco stays unlabeled
        self.assertIn("Baseline run: 3 matched filters · 1 added to the tracker backlog (not listed here).", body)


# ---------------------------------------------------------------------------------------------
# The real CLI process: JSON on stdout, exit codes
# ---------------------------------------------------------------------------------------------

class TestProcess(Env):
    def run_cli(self, *argv, stdin=None):
        p = subprocess.run([PY, os.path.join(SCRIPTS, "jobscan.py")] + list(argv), input=(stdin or "").encode(),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ), timeout=60)
        return p.returncode, p.stdout.decode("utf-8")

    def test_exit_codes(self):
        code, out = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("counts", json.loads(out))
        code, out = self.run_cli("no-such-command")
        self.assertEqual(code, 1)
        self.assertIn("error", json.loads(out))
        code, out = self.run_cli("tracker-export")
        self.assertEqual(code, 1)
        self.assertIn("no active run", json.loads(out)["error"])
        code, out = self.run_cli("ingest", "--source", "linkedin_alert", "--stdin", stdin="not json")
        self.assertEqual(code, 1)
        code, out = self.run_cli("ledger", "--sections", "5", "--raw")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("## 5."))
        code, out = self.run_cli("ingest", "--source", "linkedin_alert", "--stdin",
                                 stdin=json.dumps([li(4800000001, "A", "ראש צוות")]))
        self.assertEqual((code, json.loads(out)["ingested"]), (0, 1))

    def test_audit_needs_no_outside_tools(self):
        # The audit needs nothing outside the skill: the requirement parser and the ban list are built in.
        self.run_cli("ingest", "--source", "linkedin_alert", "--stdin",
                     stdin=json.dumps([li(4800000002, "A", "Team Lead")]))
        k = T.sha16("a|team lead")
        items = [{"job_key": k, "items": [
            {"req": "Experience with Apex", "req_short": "Apex", "verdict": "confirmed",
             "quote": "Runs AWS infrastructure end to end"},
            {"req": "Team leadership", "req_short": "lead", "verdict": "confirmed",
             "quote": "Runs AWS infrastructure end to end"}]}]
        p = subprocess.run([PY, os.path.join(SCRIPTS, "jobscan.py"), "apply-verify", "--stdin"],
                           input=json.dumps(items).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=dict(os.environ), timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        verdicts = [i["verdict"] for i in json.loads(p.stdout)["jobs"][0]["items"]]
        self.assertEqual(verdicts, ["absent", "confirmed"])


# ---------------------------------------------------------------------------------------------
# v1.2: lookback runs
# ---------------------------------------------------------------------------------------------

MON_0800 = "2037-10-12T05:00:00Z"        # Monday 12 Oct 2037, 08:00 in Israel (UTC+3)


class V12Base(Env):
    def setUp(self):
        super().setUp()
        os.environ["JOBSCAN_NOW"] = MON_0800

    def ingest_li(self, posts):
        return self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(posts))

    def aged(self, jid, company, title, ago, **kw):
        return li(jid, company, title, extra={"posted_ago": ago}, **kw)

    def make_strong(self, keys):
        conn = self.db()
        for k in keys:
            conn.execute("UPDATE jobs SET has_jd=1, verify_json=? WHERE job_key=?",
                         (json.dumps({"items": [{}], "share_confirmed": 1.0, "hard_gate_missing": False}), k))
            _ad_labels(conn, k)
            ST.refresh_fit(conn, k)
        conn.commit()
        conn.close()

    def label_all(self):
        conn = self.db()
        keys = [r["job_key"] for r in ST.rows(conn, "SELECT job_key FROM jobs WHERE passes=1 AND labels_json IS NULL")]
        conn.close()
        if keys:
            self.cli("apply-labels", "--stdin", stdin=json.dumps([
                {"job_key": k, "role": "TL", "level": "lead", "stack_match": 0.8, "domain_match": 0.5, "blockers": []}
                for k in keys]))
        return keys


class TestLookback(V12Base):
    def test_run_start_since_and_alert_window(self):
        for days, since in ((7, "2037-10-05"), (14, "2037-09-28"), (30, "2037-09-12")):
            r = self.cli("run-start", "--mode", "manual", "--session-id", "00000000-0000-4000-8000-%012d" % days, "--lookback-days", days)
            self.assertEqual((r["skip"], r["since"], r["lookback_days"]), (False, since, days))
            alerts_q = [q["q"] for q in r["gmail_queries"] if q["name"] == "linkedin_alerts"][0]
            self.assertTrue(alerts_q.endswith("after:" + since.replace("-", "/")), alerts_q)
            conn = self.db()
            self.assertEqual(ST.one(conn, "SELECT lookback_days FROM runs WHERE run_id=?", (r["run_id"],))
                             ["lookback_days"], days)
            conn.close()
            again = self.cli("run-start", "--mode", "manual", "--session-id", "00000000-0000-4000-8000-%012d" % days, "--lookback-days", 3)
            self.assertEqual((again["run_id"], again["since"]), (r["run_id"], since))   # a resume keeps the window
            self.cli("run-finish")
        plain = self.cli("run-start", "--mode", "manual")                      # no flag: unchanged
        self.assertIsNone(plain["lookback_days"])
        self.assertEqual(plain["since"], "2037-10-11")                         # last success minus one day
        self.cli("run-finish")
        for bad in ("0", "32", "-3", "x"):
            with self.assertRaises(J.CliError):
                self.cli("run-start", "--mode", "manual", "--lookback-days", bad)
        with self.assertRaises(J.CliError):
            self.cli("run-start", "--mode", "scheduled", "--lookback-days", "7")
        self.assertFalse(os.path.exists(os.path.join(self.state, "run.flag")))

    def test_posted_ago_parsing(self):
        ref = ST.parse_iso(MON_0800)
        day = 86400
        cases = {"Just now": 0, "4 minutes ago": 240, "1 minute ago": 60, "an hour ago": 3600, "1 hour ago": 3600,
                 "4 hours ago": 4 * 3600, "2 days ago": 2 * day, "1 day ago": day, "1 week ago": 7 * day,
                 "3 weeks ago": 21 * day, "1 month ago": 30 * day, "2 months ago": 60 * day,
                 "Reposted 3 days ago": 3 * day, "30+ days ago": 30 * day, "yesterday": day, "5 mins ago": 300,
                 "לפני 3 ימים": 3 * day, "לפני שבוע": 7 * day, "לפני שבועיים": 14 * day, "לפני חודש": 30 * day,
                 "לפני שעתיים": 7200, "הרגע": 0}
        for text, secs in cases.items():
            got = ST.parse_posted_ago(text, ref)
            self.assertIsNotNone(got, text)
            self.assertEqual(int((ref - got).total_seconds()), secs, text)
        for text in ("", None, "Promoted", "Be an early applicant", "Easy Apply", "3 applicants", "Actively recruiting",
                     "x" * 200):
            self.assertIsNone(ST.parse_posted_ago(text, ref), text)

    def test_card_age_mail_date_and_earliest(self):
        self.finish_baseline()
        self.ingest_li([self.aged(4610000001, "Ageco", "Backend Team Lead", "3 days ago"),
                        self.aged(4610000002, "Nodate", "Backend Team Lead", "Promoted")])
        conn = self.db()
        p = ST.one(conn, "SELECT posted_at, extra_json FROM postings WHERE source_key='li:4610000001'")
        self.assertEqual(p["posted_at"], "2037-10-09T05:00:00Z")
        self.assertEqual(json.loads(p["extra_json"])["date_source"], "card_age")
        self.assertEqual(self.job(self.key("Ageco", "Backend Team Lead"))["posted_at"], "2037-10-09T05:00:00Z")
        self.assertIsNone(self.job(self.key("Nodate", "Backend Team Lead"))["posted_at"])      # never guessed
        # A recruiter-mail posting takes its message's date.
        ST.mark_message(conn, {"id": "mm1", "thread_id": "mm1", "sender": "r@x.co", "subject": "s",
                               "date": "2037-10-08T09:00:00Z"}, "recruiter", None, "needs_extraction")
        conn.commit()
        conn.close()
        self.cli("ingest", "--source", "recruiter_email", "--stdin", stdin=json.dumps(
            [{"source_key": "mail:mm1:1", "company": "Mailco", "title": "Platform Team Lead", "location": "Holon"}]))
        conn = self.db()
        p = ST.one(conn, "SELECT posted_at, extra_json FROM postings WHERE source_key='mail:mm1:1'")
        conn.close()
        self.assertEqual((p["posted_at"], json.loads(p["extra_json"])["date_source"]),
                         ("2037-10-08T09:00:00Z", "mail_date"))
        # EARLIEST known date: an ATS date older than the card wins, and a later, earlier sighting too.
        gh = gh_post("ageco", 9, "Ageco", "Backend Team Lead")
        gh["posted_at"] = "2037-10-01T10:00:00Z"
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps([gh]))
        self.assertEqual(self.job(self.key("Ageco", "Backend Team Lead"))["posted_at"], "2037-10-01T10:00:00Z")
        self.ingest_li([self.aged(4610000001, "Ageco", "Backend Team Lead", "3 weeks ago")])
        conn = self.db()
        self.assertEqual(ST.one(conn, "SELECT posted_at FROM postings WHERE source_key='li:4610000001'")["posted_at"],
                         "2037-09-21T05:00:00Z")
        conn.close()
        self.assertEqual(self.job(self.key("Ageco", "Backend Team Lead"))["posted_at"], "2037-09-21T05:00:00Z")

    def test_recent_selection_clears_backlog_only_for_recent(self):
        r = self.cli("run-start", "--mode", "manual", "--lookback-days", "7")      # also the baseline run
        self.assertTrue(r["first_run"])
        self.ingest_li([self.aged(4620000001, "Aco", "Team Lead", "2 days ago"),
                        self.aged(4620000002, "Bco", "Team Lead", "3 weeks ago"),
                        li(4620000003, "Cco", "Team Lead"),                                   # no date
                        self.aged(4620000004, "Dco", "Senior Product Manager", "1 day ago"),  # filtered out
                        self.aged(4620000005, "Eco", "Team Lead", "1 day ago"),
                        self.aged(4620000006, "Fco", "Team Lead", "7 days ago"),             # 5 Oct 08:00: in
                        self.aged(4620000007, "Gco", "Team Lead", "8 days ago")])            # 4 Oct: out
        conn = self.db()
        conn.execute("UPDATE jobs SET status='closed' WHERE company_norm='eco'")
        conn.commit()
        conn.close()
        self.assertEqual(self.count("jobs"), 7)
        labels = self.cli("pending-labels")
        state = {c: (self.job(self.key(c, t))["backlog"], bool(self.job(self.key(c, t))["recent_at"]))
                 for c, t in (("Aco", "Team Lead"), ("Bco", "Team Lead"), ("Cco", "Team Lead"),
                              ("Dco", "Senior Product Manager"), ("Eco", "Team Lead"), ("Fco", "Team Lead"),
                              ("Gco", "Team Lead"))}
        self.assertEqual(state, {"Aco": (0, True), "Bco": (1, False), "Cco": (1, False), "Dco": (1, False),
                                 "Eco": (1, False), "Fco": (0, True), "Gco": (1, False)})
        self.assertEqual({x["company"] for x in labels[:2]}, {"Aco", "Fco"})      # recent ones are labelled first
        self.assertEqual(self.cli("status")["counts"]["recent"], 2)

    def test_label_order_recent_then_non_backlog_then_backlog(self):
        self.cli("run-start", "--mode", "manual")
        self.ingest_li([li(4630000001, "Xco", "Team Lead")])                     # baseline -> backlog
        self.cli("run-finish")
        self.cli("run-start", "--mode", "manual", "--lookback-days", "14")
        self.ingest_li([li(4630000002, "Yco", "Team Lead"),                       # new, undated
                        self.aged(4630000003, "Zco", "Team Lead", "1 day ago")])  # new, recent
        conn = self.db()
        conn.execute("UPDATE jobs SET first_seen='2037-10-01T00:00:00Z' WHERE company_norm='zco'")   # oldest
        conn.commit()
        conn.close()
        self.assertEqual([x["company"] for x in self.cli("pending-labels")], ["Zco", "Yco", "Xco"])

    def test_lookback_digest_and_tracker_rows(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        self.cli("set-tracker", "--url", "https://claude.ai/artifact/t")
        self.ingest_li([self.aged(4640000001, "Pco", "Backend Team Lead", "3 days ago")])
        self.make_strong(self.label_all())
        d0 = self.cli("digest")
        self.assertEqual(d0["counts"]["strong"], 1)
        self.cli("run-finish", "--digest-sent", "1")                            # Pco was digested before
        self.cli("run-start", "--mode", "manual", "--lookback-days", "7")
        self.ingest_li([self.aged(4640000002, "Qco", "Platform Team Lead", "1 day ago"),
                        self.aged(4640000003, "Rco", "Data Team Lead", "10 days ago"),     # too old
                        self.aged(4640000004, "Sco", "Backend Team Lead", "2 days ago"),   # the user applied
                        self.aged(4640000005, "Lco", "Team Lead", "Just now")])           # stays a look (74)
        keys = self.label_all()
        self.make_strong([k for k in keys if k != self.key("Lco", "Team Lead")])
        conn = self.db()
        ST.record_application(conn, {"company": "Sco", "role": "Backend Team Lead", "status": "applied",
                                     "date": "2037-10-11T09:00:00Z"}, {"id": "sco1", "sender": "x@sco.com"})
        ST.record_application(conn, {"company": "Oldco", "role": "Team Lead", "status": "rejected",
                                     "date": "2037-09-01T09:00:00Z"}, {"id": "old1", "sender": "x@oldco.com"})
        conn.commit()
        conn.close()
        self.ingest_li([self.aged(4640000006, "Uco", "Team Lead", "2 days ago")])     # recent, not scored yet
        d = self.cli("digest")
        lines = d["body"].splitlines()
        self.assertEqual(d["subject"], "Recent roles · last 7 days · 2 + 1")
        self.assertIn("3 roles posted in the last 7 days match your filters; top ones below, all on the tracker.",
                      lines)
        self.assertIn("Still to score: 1 more from those days (on the tracker after the next runs).", lines)
        self.assertLessEqual(len(lines), 25)
        heads = [l for l in lines if re.match(r"^\d+ · ", l)]
        self.assertEqual([re.search(r"— (\w+) ·", l).group(1) for l in heads], ["Qco", "Pco", "Lco"])
        for l in heads:
            self.assertRegex(l, r" · \d+d$")
        self.assertTrue(heads[0].endswith(" · 1d") and heads[1].endswith(" · 3d") and heads[2].endswith(" · 0d"))
        self.assertNotIn("Rco", d["body"])
        self.assertFalse(any(l.startswith(("90 · ", "74 · ")) and "Sco" in l for l in lines))   # sent: not a job line
        self.assertIn("ALREADY SENT · 1 sent in the last 7 days (2 tracked)", lines)
        self.assertIn("Sco — Backend Team Lead · 11 Oct · applied", lines)
        self.assertNotIn("Oldco", d["body"])                                     # sent before the window
        self.assertIn("Tracker: https://claude.ai/artifact/t", lines)
        out = self.cli("tracker-export")
        rows = {}
        for doc in out["docs"]:
            with open(doc["file_path"], encoding="utf-8") as f:
                for r in json.load(f)["jobs"]:
                    rows[r["company"]] = r
        for c in ("Qco", "Lco"):
            self.assertIn("recent", rows[c]["flags"])
            self.assertNotIn("backlog", rows[c]["flags"])
            self.assertTrue(rows[c]["posted_at"])
        self.assertNotIn("recent", rows["Rco"]["flags"])
        self.assertIn("sent", rows["Sco"]["flags"])
        fin = self.cli("run-finish", "--digest-sent", "1")
        self.assertEqual(fin["digest_marked"], 2)                                # Qco and Lco (Pco already)
        self.cli("run-start", "--mode", "manual")                                # a normal run: no repeats
        nxt = self.cli("digest")
        self.assertEqual((nxt["counts"]["strong"], nxt["counts"]["look"]), (1, 0))
        self.assertIn("— Rco ·", nxt["body"])                                    # found then, never shown yet
        for c in ("Qco", "Pco", "Lco", "Sco"):
            self.assertNotIn("— %s ·" % c, nxt["body"])


# ---------------------------------------------------------------------------------------------
# v1.3: applications ("Already sent")
# ---------------------------------------------------------------------------------------------

def apps_fixture():
    return fixture("apps_messages.json")


def app_msg(m):
    return {"id": m["id"], "thread_id": m["thread_id"], "sender": m["sender"], "subject": m["subject"],
            "date": m["date"], "snippet": m["snippet"], "body": m["body"]}


def expect_event(m):
    """The fixture's own `expect` as a parsed event (keeps these tests independent of alerts.py)."""
    e = dict(m["expect"])
    if e.get("kind") == "not_status":
        return None
    e.setdefault("date", m["date"])
    return e


_FORBIDDEN = ("[name", "names removed", "link removed", "Google Meet", "Interviewers", "dana", "Dana", "http://",
              "otpToken", "trackingId", "Hi ", "Regards")


class TestApplications(V12Base):
    def record_fixture(self, conn, ids=None, run_id=None, fresh=None):
        out = {}
        for m in apps_fixture():
            if ids and m["id"] not in ids:
                continue
            ev = expect_event(m)
            if ev:
                out[m["id"]] = ST.record_application(conn, ev, app_msg(m), run_id, False, fresh)
        return out

    def app(self, conn, company_norm, role_norm=None):
        if role_norm is None:
            return ST.one(conn, "SELECT * FROM applications WHERE company_norm=? AND source='mail'", (company_norm,))
        return ST.one(conn, "SELECT * FROM applications WHERE company_norm=? AND role_norm=?", (company_norm, role_norm))

    def test_fixture_events_match_jobs_by_li_and_title(self):
        os.environ["JOBSCAN_NOW"] = FIXTURE_NOW
        self.finish_baseline()
        self.ingest_li([li(4031000205, "Bluth & Sons R&D Lab", "Manager, Inventory Robotics Software",
                           "Haifa District, Israel"),
                        li(4031000301, "Mooby Foods", "Team Lead, Checkout Experience (Web)"),
                        li(4031000302, "Kramerica", "Backend Team Lead")])
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps(
            [gh_post("dundermifflin", 77, "Dunder Mifflin Paper", "Engineering Manager - Paper Analytics")]))
        conn = self.db()
        got = self.record_fixture(conn)
        self.assertEqual(sorted(got), ["a01", "a02", "a03", "a04", "a05", "a06"])       # a07 is a recommendation
        ST.relink_applications(conn)
        conn.commit()
        role = "Manager, Inventory Robotics Software"
        att = self.app(conn, "bluth & sons r&d lab", T.norm_title(role))
        self.assertEqual((att["li_job_id"], att["status"], att["first_sent_at"][:10]),
                         ("4031000205", "applied", "2031-03-03"))
        self.assertEqual(att["job_key"], self.key("Bluth & Sons R&D Lab", role))                 # by li_job_id
        self.assertEqual(json.loads(att["evidence_json"]),
                         [{"kind": "linkedin_apply", "date": "2031-03-03",
                           "subject_short": "LinkedIn Easy Apply: %s at Bluth & Sons R&D Lab" % role}])
        dunder = ST.one(conn, "SELECT * FROM applications WHERE company_norm='dunder mifflin' AND role_norm!=''")
        self.assertEqual(dunder["job_key"], self.key("Dunder Mifflin Paper", "Engineering Manager - Paper Analytics"))
        mooby = self.app(conn, "mooby foods")
        self.assertEqual(mooby["job_key"], self.key("Mooby Foods", "Team Lead, Checkout Experience (Web)"))  # contains
        seeded = ST.one(conn, "SELECT * FROM applications WHERE company_norm='kramerica'")       # the seed row, now mailed
        self.assertEqual((seeded["role_norm"], seeded["source"], seeded["job_key"]), ("", "mail", None))  # no title match
        stark = self.app(conn, "stark", T.norm_title("Lead Engineer - Test Rigs"))              # a test alias
        self.assertEqual((stark["status"], stark["job_key"]), ("rejected", None))
        j = self.job(self.key("Bluth & Sons R&D Lab", role))
        self.assertEqual((j["sent_at"][:10], j["app_status"], j["app_key"]), ("2031-03-03", "applied", att["app_key"]))
        self.assertEqual(att["app_key"], T.sha16("bluth & sons r&d lab|" + T.norm_title(role)))
        self.assertIsNone(self.job(self.key("Kramerica", "Backend Team Lead"))["app_key"])
        # Similar jobs in the confirmation are never applications.
        self.assertIsNone(ST.one(conn, "SELECT 1 AS x FROM applications WHERE li_job_id IN ('4031000201','4031000298')"))
        for row in ST.rows(conn, "SELECT company, role, evidence, evidence_json FROM applications"):
            blob = json.dumps(row, ensure_ascii=False)
            for bad in _FORBIDDEN:
                self.assertNotIn(bad, blob)
        conn.close()

    def test_company_level_forward_only_and_rejected_stays(self):
        conn = self.db()
        mk = lambda i, **e: ST.record_application(conn, dict({"company": "Acme"}, **e), {"id": i, "sender": "a@b.c",
                                                                                         "date": e.get("date")})
        mk("x1", role="Backend Team Lead", status="applied", date="2037-10-01T08:00:00Z")
        mk("x2", role="Data Team Lead", status="applied", date="2037-10-03T08:00:00Z")
        r = mk("x3", role=None, status="viewed", date="2037-10-05T08:00:00Z")      # company-level: the newest app
        self.assertTrue(r["advanced"])
        data = ST.one(conn, "SELECT * FROM applications WHERE role_norm='data team lead'")
        self.assertEqual(data["status"], "viewed")
        self.assertEqual(ST.one(conn, "SELECT status FROM applications WHERE role_norm='backend team lead'")["status"],
                         "applied")
        self.assertFalse(mk("x4", role="Data Team Lead", status="applied", date="2037-10-06T08:00:00Z")["advanced"])
        self.assertTrue(mk("x5", role="Data Team Lead (Platform)", status="interviewing",
                           date="2037-10-07T08:00:00Z")["advanced"])               # same application (contains)
        self.assertTrue(mk("x6", role="Data Team Lead", status="rejected", date="2037-10-09T08:00:00Z")["advanced"])
        self.assertFalse(mk("x7", role="Data Team Lead", status="interviewing", date="2037-10-10T08:00:00Z")["advanced"])
        data = ST.one(conn, "SELECT * FROM applications WHERE role_norm='data team lead'")
        self.assertEqual((data["status"], data["status_at"], data["first_sent_at"]),
                         ("rejected", "2037-10-09T08:00:00Z", "2037-10-03T08:00:00Z"))
        self.assertTrue(mk("x6", role="Data Team Lead", status="rejected")["duplicate"])
        conn.commit()
        conn.close()
        self.assertEqual(self.count("applications") - len(T.load_config("applied_seed.json")["companies"]), 2)
        apps = self.cli("applications")
        self.assertEqual([(x["role"], x["status"]) for x in apps],
                         [("Data Team Lead", "rejected"), ("Backend Team Lead", "applied")])   # rejected stays
        self.assertEqual(apps[0]["evidence_short"], "Interview mail · 7 Oct; Rejection mail · 9 Oct; Interview mail · 10 Oct")
        self.assertEqual(len(apps[0]["evidence"]), 6)
        self.assertEqual([x["role"] for x in self.cli("applications", "--days", "10")], ["Data Team Lead"])
        with self.assertRaises(J.CliError):
            self.cli("applications", "--days", "0")

    def test_apps_since_backfill_once(self):
        calls = []
        mod = types.ModuleType("alerts")

        def gmail_queries(since_date, apps_since=None, overlap_days=0):
            calls.append((str(since_date), str(apps_since) if apps_since else None))
            return [{"name": "linkedin_status", "q": "after:%s" % str(apps_since or since_date).replace("-", "/")}]
        mod.gmail_queries = gmail_queries
        sys.modules["alerts"] = mod
        r1 = self.cli("run-start", "--mode", "manual")
        self.assertEqual((r1["since"], r1["apps_since"], r1["backfill"]), ("2037-09-28", "2037-07-14", True))
        self.assertEqual(calls[-1], ("2037-09-28", "2037-07-14"))
        self.assertEqual(r1["gmail_queries"][0]["q"], "after:2037/07/14")
        self.cli("run-fail", "--error", "boom")                                      # not done: next run retries
        r2 = self.cli("run-start", "--mode", "manual")
        self.assertTrue(r2["backfill"])
        self.assertFalse(self.cli("run-finish")["apps_backfill_completed"])      # the first of two runs (v1.4)
        r3 = self.cli("run-start", "--mode", "manual")
        self.assertTrue(r3["backfill"])                                          # makes up a Gmail-capped first run
        self.assertEqual(calls[-1], (r3["since"], "2037-07-14"))
        self.assertTrue(self.cli("run-finish")["apps_backfill_completed"])
        r4 = self.cli("run-start", "--mode", "manual")
        self.assertEqual((r4["apps_since"], r4["backfill"]), (r4["since"], False))
        self.assertEqual(calls[-1], (r4["since"], None))
        self.cli("run-finish")
        self.assertIsNotNone(self.cli("status")["apps_backfill_done"])

    def test_lookback_first_run_uses_the_earlier_date_and_old_gmail_queries_are_widened(self):
        mod = types.ModuleType("alerts")
        mod.gmail_queries = lambda since_date, overlap_days=0: [          # a v1.1 alerts.py: no apps_since
            {"name": n, "q": "x after:%s" % str(since_date).replace("-", "/")}
            for n in ("linkedin_alerts", "linkedin_status", "ats_status", "recruiters")]
        sys.modules["alerts"] = mod
        r = self.cli("run-start", "--mode", "manual", "--lookback-days", "30")
        self.assertEqual((r["since"], r["apps_since"]), ("2037-09-12", "2037-07-14"))
        q = {x["name"]: x["q"] for x in r["gmail_queries"]}
        self.assertEqual(q["linkedin_alerts"], "x after:2037/09/12")
        self.assertEqual(q["recruiters"], "x after:2037/09/12")
        self.assertEqual((q["linkedin_status"], q["ats_status"]), ("x after:2037/07/14", "x after:2037/07/14"))
        self.assertEqual(q["interviews"],                 # same exclusions as alerts.py: never the user's own mail
                         "(subject:interview OR subject:ראיון) -from:linkedin.com -from:me "
                         "-from:calendar-notification@google.com -category:promotions after:2037/07/14")
        self.cli("run-finish")
        self.cli("run-start", "--mode", "manual", "--lookback-days", "30")      # the second backfill run
        self.cli("run-finish")
        r2 = self.cli("run-start", "--mode", "manual", "--lookback-days", "30")
        self.assertEqual(r2["apps_since"], r2["since"])

    def test_already_sent_digest_section_and_exclusion(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        self.ingest_li([li(4660000001, "Sentco", "Backend Team Lead"), li(4660000002, "Freshco", "Backend Team Lead")])
        self.make_strong(self.label_all())
        conn = self.db()
        ST.record_application(conn, {"company": "Sentco", "role": "Backend Team Lead", "status": "applied",
                                     "date": "2037-10-11T08:00:00Z"}, {"id": "s1", "sender": "x@sentco.com"})
        for i in range(5):
            ST.record_application(conn, {"company": "Co%d" % i, "role": "Team Lead", "status": "applied",
                                         "date": "2037-10-0%dT08:00:00Z" % (i + 1)}, {"id": "c%d" % i})
        conn.commit()
        conn.close()
        d = self.cli("digest")
        lines = d["body"].splitlines()
        self.assertLessEqual(len(lines), 25)
        self.assertEqual(d["counts"]["strong"], 1)                                 # Freshco only
        self.assertNotIn("Sentco", "\n".join(l for l in lines if re.match(r"^\d+ · ", l)))
        i = lines.index("ALREADY SENT · 6 changes since the last run — 4 shown, all on the tracker")
        self.assertEqual(lines[i + 1], "Sentco — Backend Team Lead · 11 Oct · applied")
        self.assertEqual(lines[i + 5], "6 applications tracked in total.")
        self.assertTrue(i > lines.index("Strong (1)"))
        self.cli("run-finish", "--digest-sent", "1")
        self.cli("run-start", "--mode", "manual")
        self.assertIn("ALREADY SENT · no changes since the last run · 6 applications tracked",
                      self.cli("digest")["body"].splitlines())
        conn = self.db()
        ST.record_application(conn, {"company": "Sentco", "role": "Backend Team Lead", "status": "interviewing",
                                     "date": "2037-10-12T04:00:00Z"}, {"id": "s2", "sender": "x@sentco.com"})
        conn.commit()
        conn.close()
        body = self.cli("digest")["body"]
        self.assertIn("ALREADY SENT · 1 change since the last run\nSentco — Backend Team Lead · 12 Oct · interviewing\n"
                      "6 applications tracked in total.\n", body)
        # A pure budget check with many of everything.
        job = {"job_key": "k", "fit": 80, "title": "T", "company": "C", "match": "m", "gap": "g", "age_days": 2}
        for mode, extra in (("daily", {}), ("lookback", {"mode": "lookback", "days": 7, "k": 40})):
            data = dict({"date": ST.local(), "strong": [job] * 20, "look": [job] * 20, "notes": ["n1", "n2"],
                         "sent": {"mode": "recent" if extra else "changes", "days": 7, "total": 50,
                                  "items": [{"company": "A", "role": "R", "status": "applied", "day": "1 Oct"}] * 30},
                         "sources": {}, "tracker_url": "https://t"}, **extra)
            res = R.render_digest(data)
            self.assertLessEqual(len(res["body"].splitlines()), 25, mode)
            self.assertIn("ALREADY SENT", res["body"])

    def test_tracker_rows_for_applications(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        self.ingest_li([li(4670000001, "Gamma", "Platform Team Lead")])
        self.label_all()
        self.ingest_li([li(4670000002, "Delta", "QA Engineer")])                    # filtered out, never labeled
        conn = self.db()
        for i, ev in enumerate([
                {"company": "Alpha", "role": "Team Lead", "li_job_id": "4670000099", "status": "applied",
                 "kind": "application_sent", "date": "2037-09-30"},
                {"company": "Beta", "role": None, "status": "applied", "date": "2037-10-02T10:00:00Z"},
                {"company": "Gamma", "role": "Platform Team Lead", "status": "interviewing",
                 "date": "2037-10-05T10:00:00Z"},
                {"company": "Delta", "role": "QA Engineer", "status": "rejected", "date": "2037-10-06T10:00:00Z"}]):
            ST.record_application(conn, ev, {"id": "t%d" % i, "sender": "Dana Cohen <dana.cohen@hr.example>"})
        conn.commit()
        alpha_key = ST.one(conn, "SELECT app_key FROM applications WHERE company_norm='alpha'")["app_key"]
        beta_key = ST.one(conn, "SELECT app_key FROM applications WHERE company_norm='beta'")["app_key"]
        conn.close()
        out = self.cli("tracker-export")
        rows = {}
        for doc in out["docs"]:
            with open(doc["file_path"], encoding="utf-8") as f:
                for r in json.load(f)["jobs"]:
                    rows[r["job_key"]] = r
        gamma = rows[self.key("Gamma", "Platform Team Lead")]
        self.assertIn("sent", gamma["flags"])
        self.assertEqual((gamma["app_status"], gamma["pipeline"], gamma["sent_at"]),
                         ("interviewing", "interviewing", "2037-10-05T10:00:00Z"))
        self.assertEqual(gamma["evidence_short"], "Interview mail · 5 Oct")
        delta = rows[self.key("Delta", "QA Engineer")]                              # not exportable, but sent
        self.assertEqual((delta["bucket"], delta["app_status"]), (None, "rejected"))
        alpha, beta = rows["app_" + alpha_key], rows["app_" + beta_key]
        self.assertEqual(set(alpha), JOBROW_KEYS | {"sent_at", "app_status", "evidence_short",
                                                    "last_mail_at", "days_since_mail", "interview_mails"})   # v1.13
        self.assertEqual((alpha["title"], alpha["company"], alpha["fit"], alpha["flags"], alpha["app_status"]),
                         ("Team Lead", "Alpha", None, ["sent"], "applied"))
        self.assertEqual(alpha["evidence_short"], "LinkedIn Easy Apply · 30 Sep")
        self.assertEqual(alpha["links"], [{"source": "linkedin", "url": "https://www.linkedin.com/jobs/view/4670000099/"}])
        self.assertEqual((beta["title"], beta["links"], beta["sent_at"]),
                         ("(role not stated)", [], "2037-10-02T10:00:00Z"))
        blob = json.dumps([alpha, beta, gamma, delta], ensure_ascii=False)
        for bad in _FORBIDDEN + ("Dana", "dana", "@"):
            self.assertNotIn(bad, blob)
        for u in _urls_in([alpha, beta]):
            self.assertRegex(u, r"^https://www\.linkedin\.com/jobs/view/\d+/$")
        self.assertEqual(self.cli("tracker-export")["rows"], 0)                     # idempotent
        # The job Alpha applied to shows up later: its job row is flagged sent, the app row merged.
        self.ingest_li([li(4670000099, "Alpha", "Team Lead")])
        nxt = self.cli("tracker-export")
        with open(nxt["docs"][-1]["file_path"], encoding="utf-8") as f:
            got = {r["job_key"]: r for r in json.load(f)["jobs"]}
        self.assertEqual(got["app_" + alpha_key]["flags"], ["sent", "merged"])
        self.assertEqual(got["app_" + alpha_key]["merged_into"], self.key("Alpha", "Team Lead"))
        self.assertIn("sent", got[self.key("Alpha", "Team Lead")]["flags"])
        self.assertEqual(self.cli("tracker-export")["rows"], 0)

    def test_many_app_rows_stay_under_the_doc_cap(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        conn = self.db()
        for i in range(300):
            ST.record_application(conn, {"company": "Company %03d %s" % (i, "x" * 60), "role": "Role %03d %s" % (i, "y" * 80),
                                         "status": "applied", "li_job_id": str(4680000000 + i),
                                         "date": "2037-10-01T08:00:00Z"}, {"id": "m%d" % i})
        conn.commit()
        conn.close()
        os.environ["JOBSCAN_DOC_BYTES"] = "6000"
        out = self.cli("tracker-export")
        n = 0
        for d in out["docs"]:
            self.assertLessEqual(os.path.getsize(d["file_path"]), 6000)
            with open(d["file_path"], encoding="utf-8") as f:
                n += len(json.load(f)["jobs"])
        self.assertEqual(n, 300)
        os.environ["JOBSCAN_DOC_BYTES"] = "200000"
        self.cli("run-finish", "--tracker", "0")                                     # failed write: re-exported
        self.cli("run-start", "--mode", "manual")
        again = self.cli("tracker-export")
        self.assertEqual(again["rows"], 300)
        for d in again["docs"]:
            self.assertLessEqual(os.path.getsize(d["file_path"]), 200000)


def _capture_msgs(cap, msgs):
    for m in msgs:
        tid = m["id"]
        obj = {"tool_name": "mcp__claude_ai_Gmail__get_thread", "tool_input": {"threadId": tid}, "tool_use_id": tid,
               "captured_at": "2037-10-11T08:00:00Z",
               "response": {"id": tid, "messages": [dict({"threadId": tid}, **m)]}}
        with open(os.path.join(cap, "get_thread_%s.json" % tid), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)


class TestCaptureApplications(V12Base):
    def fake_alerts(self):
        """A v1.1-shaped alerts.py: parse_linkedin_alert without msg_date, gmail_queries without
        apps_since, and parsers that answer with the fixture's own `expect`."""
        by_id = {m["id"]: m for m in apps_fixture()}
        mod = types.ModuleType("alerts")
        mod.parse_gmail_thread = lambda obj: list(((obj or {}).get("response") or {}).get("messages") or [])
        mod.scrub_urls = T.scrub_text

        def classify(m):
            if m["id"].startswith("al"):
                return "linkedin_alert"
            exp = (by_id.get(m["id"]) or {}).get("expect") or {}
            return {"application_sent": "application_sent", "status": "ats_status"}.get(exp.get("kind"), "recruiter")
        mod.classify = classify
        mod.parse_application = lambda m: expect_event(by_id[m["id"]]) if classify(m) == "application_sent" else None
        mod.parse_status = lambda m: expect_event(by_id[m["id"]]) if m["id"] in by_id else None
        mod.parse_linkedin_alert = lambda text: {"alert_name": "x", "saved_search_id": None, "jobs": [
            {"source": "linkedin_alert", "source_key": "li:4031000205", "company": "Bluth & Sons R&D Lab",
             "title": "Manager, Inventory Robotics Software", "location": "Haifa District, Israel", "url": None,
             "posted_at": None, "li_job_id": "4031000205", "extra": {}}]}
        mod.gmail_queries = lambda since_date, overlap_days=0: []
        sys.modules["alerts"] = mod

    def test_ingest_capture_with_a_fake_alerts_module(self):
        os.environ["JOBSCAN_NOW"] = FIXTURE_NOW
        self.fake_alerts()
        r = self.cli("run-start", "--mode", "manual")
        msgs = [app_msg(m) for m in apps_fixture()]
        msgs.append({"id": "al1", "thread_id": "al1", "sender": "jobalerts-noreply@linkedin.com",
                     "subject": "Inventory Robotics", "date": "2031-03-12T06:00:00Z", "snippet": "", "body": "alert"})
        _capture_msgs(r["capture_dir"], msgs)
        out = self.cli("ingest-capture")
        self.assertEqual(out["alerts"]["jobs"], 1)
        self.assertEqual(out["applications"]["recorded"], 6)
        self.assertEqual(out["applications"]["matched_jobs"], 1)                   # a01 by its LinkedIn id
        self.assertEqual([x["msg_id"] for x in out["needs_extraction"]], ["a07"])  # a recommendation: a posting
        conn = self.db()
        p = ST.one(conn, "SELECT posted_at, extra_json FROM postings WHERE source_key='li:4031000205'")
        self.assertEqual((p["posted_at"], json.loads(p["extra_json"])["date_source"]),
                         ("2031-03-12T06:00:00Z", "alert_email"))
        j = self.job(self.key("Bluth & Sons R&D Lab", "Manager, Inventory Robotics Software"))
        self.assertEqual((j["app_status"], j["sent_at"][:10]), ("applied", "2031-03-03"))
        for mid in ("a01", "a03", "a05"):
            row = ST.one(conn, "SELECT sender, subject FROM messages WHERE msg_id=?", (mid,))
            self.assertTrue(row["sender"].startswith("@"), row)
            self.assertNotIn("dana", row["subject"].lower())
        blob = json.dumps(ST.rows(conn, "SELECT company, role, evidence, evidence_json FROM applications") +
                          ST.rows(conn, "SELECT company, role, evidence FROM events"), ensure_ascii=False)
        for bad in _FORBIDDEN:
            self.assertNotIn(bad, blob)
        conn.close()
        self.assertEqual(self.cli("ingest-capture")["processed"], 0)

    @unittest.skipUnless(_have("alerts") and hasattr(__import__("alerts"), "parse_application"),
                         "alerts.py (B1) has no v1.3 parse_application yet")
    def test_ingest_capture_with_the_real_parsers(self):
        os.environ["JOBSCAN_NOW"] = FIXTURE_NOW
        r = self.cli("run-start", "--mode", "manual")
        self.ingest_li([li(4031000205, "Bluth & Sons R&D Lab", "Manager, Inventory Robotics Software",
                           "Haifa District, Israel")])
        _capture_msgs(r["capture_dir"], [app_msg(m) for m in apps_fixture()])
        out = self.cli("ingest-capture")
        conn = self.db()
        apps = {a["company_norm"]: a for a in ST.visible_applications(conn)}
        for m in apps_fixture():
            exp = m["expect"]
            if exp.get("kind") == "not_status":
                self.assertFalse(any(a["msg_ids"] and m["id"] in a["msg_ids"] for a in apps.values()), m["id"])
                continue
            a = apps.get(T.norm_company(exp["company"]))
            self.assertIsNotNone(a, m["id"])
            self.assertEqual(a["status"], exp["status"], m["id"])
            if exp.get("role"):
                self.assertEqual(a["role_norm"], T.norm_title(exp["role"]), m["id"])
            if exp.get("li_job_id"):
                self.assertEqual(a["li_job_id"], exp["li_job_id"])
        self.assertEqual(len(apps), 6)
        self.assertEqual(apps["bluth & sons r&d lab"]["job_key"],
                         self.key("Bluth & Sons R&D Lab", "Manager, Inventory Robotics Software"))
        self.assertIsNone(ST.one(conn, "SELECT 1 AS x FROM applications WHERE li_job_id IN ('4031000201','4031000298') "
                                       "OR company_norm IN ('cyberdyne', 'cyberdyne careers')"))
        blob = json.dumps(ST.rows(conn, "SELECT company, role, evidence, evidence_json FROM applications") +
                          ST.rows(conn, "SELECT company, role, evidence FROM events"), ensure_ascii=False)
        for bad in _FORBIDDEN:
            self.assertNotIn(bad, blob)
        conn.close()
        self.assertEqual(out["applications"]["recorded"], 6)


class TestMigrationAndCompat(V12Base):
    def test_v11_database_upgrades_in_place(self):
        os.environ["JOBSCAN_NOW"] = FIXTURE_NOW
        os.makedirs(self.state)
        path = os.path.join(self.state, "state.db")
        import sqlite3
        old = sqlite3.connect(path)
        old.executescript(ST.SCHEMA)                       # the v1.1 tables, none of the new columns
        old.executescript("""
            INSERT INTO meta VALUES('schema','1'); INSERT INTO meta VALUES('baseline_done','r0');
            INSERT INTO runs(run_id,mode,status,started_at,finished_at,since,first_run,local_date)
              VALUES('r0','manual','success','2031-03-16T06:00:00Z','2031-03-16T07:00:00Z','2031-03-02',1,'2031-03-16');
            INSERT INTO applications(company,company_norm,role,role_norm,status,rank,source,evidence,date,digested)
              VALUES('Kramerica','kramerica','','','applied',1,'mail','Your application was sent to Kramerica','2031-03-13',1);
            INSERT INTO events(msg_id,status,company,company_norm,app_id) VALUES('m1','applied','Kramerica','kramerica',1);
            INSERT INTO messages(msg_id,thread_id,kind,sender,subject,date,processed_at,result)
              VALUES('m1','t1','linkedin_status','jobs-noreply@linkedin.com','dana, your application was sent to Kramerica',
                     '2031-03-13T08:10:00Z','2031-03-16T06:10:00Z','status: applied');
            INSERT INTO messages(msg_id,thread_id,kind,sender,subject,date,processed_at,result)
              VALUES('m2','t2','linkedin_alert','jobalerts-noreply@linkedin.com','alert','2031-03-14T09:30:00Z',
                     '2031-03-16T06:10:00Z','alert: 6 jobs');
            INSERT INTO messages(msg_id,thread_id,kind,sender,subject,date,processed_at,result)
              VALUES('m3','t3','recruiter','recruiter@ollivander.example','Ollivander Systems | Phone Interview Availability',
                     '2031-03-03T10:20:00Z','2031-03-16T06:10:00Z','needs_extraction');
            INSERT INTO messages(msg_id,thread_id,kind,sender,subject,date,processed_at,result)
              VALUES('m4','t4','recruiter','r@x.co','A Team Lead role','2031-03-14T09:00:00Z','2031-03-16T06:10:00Z',
                     'needs_extraction');
            INSERT INTO messages(msg_id,thread_id,kind,sender,subject,date,processed_at,result)
              VALUES('m5','t5','recruiter','Stark Industries Recruiting <talent@recruiting.stark.example>',
                     'Stark Industries Recruiting Update: Status of your application','2031-03-12T11:45:00Z',
                     '2031-03-16T06:10:00Z','needs_extraction');
            INSERT INTO messages(msg_id,thread_id,kind,sender,subject,date,processed_at,result)
              VALUES('m6','t6','other','Google Calendar <calendar-notification@google.com>',
                     'Invitation: Interview Dana Example / Dana Levi @ Mon Mar 17 (candidate@inbox.test)',
                     '2031-03-10T07:00:00Z','2031-03-16T06:10:00Z','ignored');
        """)
        old.commit()
        old.close()
        conn = self.db()
        cols = {r[1] for r in conn.execute("PRAGMA table_info(applications)").fetchall()}
        self.assertTrue({"app_key", "li_job_id", "job_key", "first_sent_at", "status_at", "evidence_json",
                         "msg_ids"} <= cols)
        self.assertEqual(self.count("events"), 0)                  # v1.1 mail rows are rebuilt by the backfill
        self.assertEqual(ST.rows(conn, "SELECT source FROM applications WHERE company_norm='kramerica'"),
                         [{"source": "seed"}])
        self.assertTrue(all(r["app_key"] for r in ST.rows(conn, "SELECT app_key FROM applications")))
        # v1.4: ignored mail keeps only the sender's domain and a fixed subject (no names, no address)
        self.assertEqual(ST.one(conn, "SELECT sender, subject FROM messages WHERE msg_id='m6'"),
                         {"sender": "@google.com", "subject": "Other mail"})
        conn.close()
        self.db().close()                                          # a second connect changes nothing
        self.assertEqual(self.count("events"), 0)
        r = self.cli("run-start", "--mode", "manual")              # the backfill run re-reads v1.1 status mail
        self.assertTrue(r["backfill"])
        # t5: v1.1 filed this rejection as recruiter mail; the current classifier calls it status mail
        self.assertEqual(self.cli("seen-messages", "--ids", "t1,t2,t3,t4,t5,m1")["unseen"], ["t1", "t3", "t5", "m1"])
        self.cli("run-finish")
        self.cli("run-start", "--mode", "manual")                                  # the second backfill run
        self.cli("run-finish")
        self.assertEqual(self.cli("seen-messages", "--ids", "t1,t2,t3,t5")["unseen"], [])  # never outside it
        self.cli("run-start", "--mode", "manual", "--lookback-days", "7")                  # alerts in the window
        self.assertEqual(self.cli("seen-messages", "--ids", "t1,t2,t3,t4")["unseen"], ["t2"])

    def test_python39_compatibility(self):
        import ast
        self.assertGreaterEqual(sys.version_info[:2], (3, 9))
        for name in ("textnorm.py", "store.py", "scoring.py", "render.py", "jobscan.py"):
            with open(os.path.join(SCRIPTS, name), encoding="utf-8") as f:
                src = f.read()
            self.assertIn("from __future__ import annotations", src, name)
            ast.parse(src, filename=name, feature_version=(3, 9))
        if PY == "/usr/bin/python3":
            p = subprocess.run([PY, "-c", "import sys; print(sys.version_info[:2] >= (3, 9))"],
                               stdout=subprocess.PIPE, timeout=30)
            self.assertEqual(p.stdout.strip(), b"True")



# ---------------------------------------------------------------------------------------------
# v1.4 fix round: validator findings on v1.2/v1.3
# ---------------------------------------------------------------------------------------------

class TestV14Fixes(V12Base):
    def capture_thread(self, cap, tid, msgs):
        obj = {"tool_name": "mcp__claude_ai_Gmail__get_thread", "tool_input": {"threadId": tid}, "tool_use_id": tid,
               "captured_at": "2037-10-11T08:00:00Z",
               "response": {"id": tid, "messages": [dict({"threadId": tid}, **m) for m in msgs]}}
        with open(os.path.join(cap, "get_thread_%s.json" % tid), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)

    @unittest.skipUnless(_have("alerts"), "alerts.py (B1) is not available")
    def test_his_own_replies_in_a_thread_are_never_read(self):
        r = self.cli("run-start", "--mode", "manual")
        self.capture_thread(r["capture_dir"], "tacme", [
            {"id": "c1", "date": "2037-10-05T07:00:00Z", "sender": "Acme Robotics <no-reply@us.greenhouse-mail.io>",
             "subject": "Thank you for applying to Acme Robotics", "snippet": "",
             "plaintextBody": "Thanks for applying for the Engineering Team Lead position at Acme Robotics."},
            {"id": "own1", "date": "2037-10-06T08:00:00Z", "sender": "Dana Example <candidate@inbox.test>",
             "subject": "Re: Your application to Engineering Team Lead at Acme Robotics", "snippet": "",
             "plaintextBody": "Hi, after careful consideration I decided not to move forward with the process. "
                              "Call me at 054-0000000."},
            {"id": "own2", "date": "2037-10-06T09:00:00Z", "sender": "dana <dana@other.example>",
             "labelIds": ["SENT"], "subject": "Re: Thank you for applying to Acme Robotics", "snippet": "",
             "plaintextBody": "Happy to talk about the team lead role. 054-0000000"}])
        out = self.cli("ingest-capture")
        self.assertEqual(out["own_skipped"], 2)
        self.assertEqual(out["needs_extraction"], [])
        conn = self.db()
        self.assertEqual([e["status"] for e in ST.rows(conn, "SELECT status FROM events ORDER BY msg_id")], ["applied"])
        acme = ST.rows(conn, "SELECT status, source FROM applications WHERE company_norm=?",
                       (T.norm_company("Acme Robotics"),))
        self.assertEqual(acme, [{"status": "applied", "source": "mail"}])     # never "rejected" by the user's own words
        own = ST.rows(conn, "SELECT msg_id, kind, sender, subject FROM messages WHERE msg_id LIKE 'own%' ORDER BY msg_id")
        self.assertEqual(own, [{"msg_id": "own1", "kind": "own", "sender": "@inbox.test", "subject": "Own message"},
                               {"msg_id": "own2", "kind": "own", "sender": "@other.example", "subject": "Own message"}])
        conn.close()
        for root, _, files in os.walk(self.state):
            for f in files:
                with open(os.path.join(root, f), "rb") as fh:
                    self.assertNotIn(b"054-0000000", fh.read(), f)

    def test_an_update_time_is_never_a_posting_date(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        cm = {"source": "comeet", "source_key": "cm:OMNI1:p1", "company": "OMNICORP", "title": "Signal Processing Team Lead",
              "location": "Tel Aviv", "workplace": "hybrid", "url": None, "posted_at": "2037-10-12T04:00:00Z",
              "description": "", "li_job_id": None, "apply_url": None, "extra": {"date_source": "updated"}}
        gh = dict(cm, source="greenhouse", source_key="gh:acme:1", company="Acme", title="Backend Team Lead",
                  posted_at="2037-10-10T04:00:00Z", extra={"date_source": "published"})
        conn = self.db()
        ST.ingest(conn, [cm, gh])
        ST.ingest(conn, [dict(cm, extra={"date_source": "updated"})])          # seen again: still no date
        conn.commit()
        p = ST.one(conn, "SELECT posted_at, extra_json FROM postings WHERE source_key='cm:OMNI1:p1'")
        self.assertIsNone(p["posted_at"])
        self.assertEqual(json.loads(p["extra_json"]).get("updated_at"), "2037-10-12T04:00:00Z")
        self.assertIsNone(self.job(self.key("OMNICORP", "Signal Processing Team Lead"))["posted_at"])
        self.assertEqual(self.job(self.key("Acme", "Backend Team Lead"))["posted_at"], "2037-10-10T04:00:00Z")
        conn.close()
        self.cli("run-finish")
        self.cli("run-start", "--mode", "manual", "--lookback-days", "7")
        self.cli("pending-labels")
        self.assertIsNone(self.job(self.key("OMNICORP", "Signal Processing Team Lead"))["recent_at"])
        self.assertIsNotNone(self.job(self.key("Acme", "Backend Team Lead"))["recent_at"])

    def test_lookback_digest_never_offers_a_job_he_settled(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual", "--lookback-days", "7")
        self.ingest_li([self.aged(4650000001, "Tco", "Backend Team Lead", "1 day ago"),
                        self.aged(4650000002, "Vco", "Platform Team Lead", "2 days ago"),
                        self.aged(4650000003, "Wco", "Data Team Lead", "3 days ago")])
        self.make_strong(self.label_all())
        conn = self.db()
        conn.execute("UPDATE jobs SET status_manual='skipped' WHERE company_norm='tco'")
        conn.execute("UPDATE jobs SET status_manual='applied' WHERE company_norm='vco'")
        conn.commit()
        conn.close()
        d = self.cli("digest")
        self.assertEqual(d["subject"], "Recent roles · last 7 days · 1 + 0")
        self.assertIn("— Wco ·", d["body"])
        self.assertNotIn("Tco", d["body"])
        self.assertNotIn("Vco", d["body"])

    def test_applications_a_lookback_reported_are_not_repeated_tomorrow(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual", "--lookback-days", "7")
        conn = self.db()
        ST.record_application(conn, {"company": "Sco", "role": "Backend Team Lead", "status": "applied",
                                     "date": "2037-10-11T09:00:00Z"}, {"id": "sco1", "sender": "x@sco.com"})
        conn.commit()
        conn.close()
        self.assertIn("Sco — Backend Team Lead · 11 Oct · applied", self.cli("digest")["body"].splitlines())
        self.cli("run-finish", "--digest-sent", "1")
        self.cli("run-start", "--mode", "manual")
        body = self.cli("digest")["body"]
        self.assertNotIn("Sco —", body)
        self.assertIn("ALREADY SENT · no changes since the last run", body)

    def test_recent_flag_follows_the_latest_window(self):
        self.cli("run-start", "--mode", "manual", "--lookback-days", "30")
        self.ingest_li([self.aged(4660000001, "Mco", "Team Lead", "20 days ago"),
                        self.aged(4660000002, "Nco", "Team Lead", "2 days ago")])
        self.cli("pending-labels")
        self.assertTrue(self.job(self.key("Mco", "Team Lead"))["recent_at"])
        self.cli("run-finish")
        self.cli("run-start", "--mode", "manual", "--lookback-days", "7")
        self.cli("pending-labels")
        self.assertIsNone(self.job(self.key("Mco", "Team Lead"))["recent_at"])     # outside the 7 days now
        self.assertTrue(self.job(self.key("Nco", "Team Lead"))["recent_at"])

    def test_already_sent_keeps_four_lines_next_to_a_long_strong_list(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual", "--lookback-days", "7")
        self.cli("set-tracker", "--url", "https://claude.ai/artifact/t")
        names = ("Alder", "Birch", "Cedar", "Dogwood", "Elm", "Fir", "Ginkgo", "Hazel", "Juniper")
        looks = ("Kauri", "Larch", "Maple", "Nutmeg", "Olive")
        self.ingest_li([self.aged(4670000001 + i, n, "Backend Team Lead", "1 day ago")
                        for i, n in enumerate(names + looks)])
        keys = self.label_all()
        self.make_strong([k for k in keys if self.job(k)["company"] in names])   # the other five stay looks
        conn = self.db()
        for i, n in enumerate(("Oak", "Pine", "Quince", "Rowan", "Spruce", "Teak")):
            ST.record_application(conn, {"company": n, "role": "Team Lead", "status": "applied",
                                         "date": "2037-10-%02dT09:00:00Z" % (6 + i)}, {"id": "ap%d" % i, "sender": "x@y.com"})
        conn.commit()
        conn.close()
        lines = self.cli("digest")["body"].splitlines()
        self.assertLessEqual(len(lines), 25)
        sent = [l for l in lines if re.match(r"^(Oak|Pine|Quince|Rowan|Spruce|Teak) — Team Lead · ", l)]
        self.assertEqual(len(sent), 4, lines)

    @unittest.skipUnless(_have("alerts"), "alerts.py (B1) is not available")
    def test_backfill_reads_status_queries_first(self):
        r = self.cli("run-start", "--mode", "manual", "--lookback-days", "30")
        self.assertTrue(r["backfill"])
        names = [q["name"] for q in r["gmail_queries"]]
        self.assertEqual(names[:4], ["linkedin_status", "ats_status", "interviews", "rejections"])
        self.assertEqual(sorted(names[4:]), ["board_alerts", "linkedin_alerts", "recruiters"])
        with open(os.path.join(os.path.dirname(r["capture_dir"]), "gmail_queries.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), [q["q"] for q in r["gmail_queries"]])     # the guard's allow-list

    def test_still_to_score_follows_the_window_count(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual", "--lookback-days", "7")
        self.ingest_li([self.aged(4680000001, "Xylo", "Backend Team Lead", "1 day ago")])
        lines = self.cli("digest")["body"].splitlines()
        # Nothing scored yet: the headline must not promise roles "below" (R2-07), and "more" would
        # read as more than the zero listed.
        k = next(i for i, l in enumerate(lines) if " posted in the last 7 days match" in l)
        self.assertEqual(lines[k], "No scored role posted in the last 7 days matches your filters yet.")
        self.assertNotIn("below", lines[k])
        self.assertTrue(lines[k + 1].startswith("Still to score: 1 from those days"), lines[:3])

    @unittest.skipUnless(_have("alerts"), "alerts.py (B1) is not available")
    def test_meeting_links_never_reach_a_body_and_bodies_end_with_the_run(self):
        r = self.cli("run-start", "--mode", "manual")
        self.capture_thread(r["capture_dir"], "tpers", [
            {"id": "pers1", "date": "2037-10-08T07:00:00Z", "sender": "Dana Levi <dana.levi.hr@outlook.com>",
             "subject": "Team Lead position - next step", "snippet": "",
             "plaintextBody": "Hi Dana, a Team Lead position at Acme. Book a slot: "
                              "https://calendly.com/dana-levi-hr/interview?month=2037-03 or join "
                              "https://meet.google.com/abc-defg-hij. Role: https://acme.example/jobs/12"}])
        out = self.cli("ingest-capture")
        self.assertEqual(len(out["needs_extraction"]), 1)
        with open(out["needs_extraction"][0]["body_path"], encoding="utf-8") as f:
            body = f.read()
        self.assertNotIn("calendly", body)
        self.assertNotIn("meet.google", body)
        self.assertIn("[meeting link]", body)
        self.assertIn("https://acme.example/jobs/12", body)                          # a job link stays
        self.cli("run-finish")
        self.assertEqual(glob.glob(os.path.join(self.state, "runs", "*", "bodies")), [])


class TestV15Rebuild(V12Base):
    def test_a_rejection_under_a_shorter_company_name_joins_the_application(self):
        conn = self.db()
        ST.record_application(conn, {"company": "Wernham & Hogg Israel R&D Center", "role": "Paper Logistics Manager",
                                     "status": "applied", "date": "2037-03-02T09:00:00Z", "li_job_id": "4430000105"},
                              {"id": "li1", "sender": "jobs-noreply@linkedin.com"})
        ST.record_application(conn, {"company": "Wernham & Hogg Israel", "role": "Paper Logistics Manager", "status": "rejected",
                                     "date": "2037-03-09T10:30:00Z"}, {"id": "cm1", "sender": "x@wernhamhogg.example"})
        ST.record_application(conn, {"company": "Wernham & Hogg", "role": "Data Scientist", "status": "applied",
                                     "date": "2037-03-10T09:00:00Z"}, {"id": "cm2", "sender": "x@ab.example"})
        rows = ST.rows(conn, "SELECT company, role, status FROM applications WHERE source='mail' ORDER BY app_id")
        conn.close()
        self.assertEqual(rows, [{"company": "Wernham & Hogg Israel R&D Center", "role": "Paper Logistics Manager", "status": "rejected"},
                                {"company": "Wernham & Hogg", "role": "Data Scientist", "status": "applied"}])
        self.assertEqual(T.norm_company("Contoso"), "contoso")
        conn = self.db()
        ST.record_application(conn, {"company": "Contosonic", "role": "Team Lead", "status": "applied",
                                     "date": "2037-03-03T09:00:00Z"}, {"id": "v1", "sender": "x@contosonic.example"})
        ST.record_application(conn, {"company": "Contoso", "role": None, "status": "rejected",
                                     "date": "2037-03-04T09:00:00Z"}, {"id": "v2", "sender": "x@contoso.example"})
        contosonic = ST.one(conn, "SELECT status FROM applications WHERE company_norm='contosonic'")
        conn.close()
        self.assertEqual(contosonic["status"], "applied")         # "Contoso" is not a word-boundary prefix of it

    def test_v15_rebuilds_applications_and_retires_their_rows(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        self.cli("set-tracker", "--url", "https://claude.ai/artifact/t")
        conn = self.db()
        ST.record_application(conn, {"company": "Planet Express - Here's what to expect", "role": "Delivery Routing Manager",
                                     "status": "applied", "date": "2037-03-02T08:00:00Z"},
                              {"id": "g1", "sender": "no-reply@us.greenhouse-mail.io"})
        ST.record_application(conn, {"company": "Gringotts", "role": None, "status": "applied",
                                     "date": "2037-03-05T09:00:00Z"}, {"id": "n1", "sender": "jobs-noreply@linkedin.com"})
        ST.mark_message(conn, {"id": "g1", "thread_id": "g1", "sender": "x@greenhouse-mail.io", "date": "2037-03-02"},
                        "ats_status", None, "status: applied", redact_subject="Status mail")
        conn.commit()
        conn.close()
        out = self.cli("tracker-export")
        self.assertEqual(out["app_rows"], 2)
        keys = sorted("app_" + r["app_key"] for r in ST.rows(self.db(), "SELECT app_key FROM applications "
                                                                        "WHERE source='mail'"))
        self.cli("run-finish", "--tracker", "1")
        conn = self.db()
        conn.execute("DELETE FROM meta WHERE key='apps_v15'")          # as if this database predates v1.5
        conn.commit()
        conn.close()
        conn = self.db()                                               # the migration runs on connect
        self.assertEqual(ST.one(conn, "SELECT COUNT(*) AS n FROM applications WHERE source='mail'")["n"], 0)
        self.assertEqual(ST.retired_app_keys(conn), keys)
        self.assertIsNone(ST.one(conn, "SELECT gen FROM messages WHERE msg_id='g1'")["gen"])   # read again
        self.assertIsNone(ST.get_meta(conn, "apps_backfill_done"))
        conn.close()
        r = self.cli("run-start", "--mode", "manual")
        self.assertTrue(r["backfill"])
        conn = self.db()                                               # the backfill re-reads Gringotts' mail
        ST.record_application(conn, {"company": "Gringotts", "role": None, "status": "applied",
                                     "date": "2037-03-05T09:00:00Z"}, {"id": "n1", "sender": "jobs-noreply@linkedin.com"})
        conn.commit()
        conn.close()
        out = self.cli("tracker-export")
        closed = []
        for d in out["docs"]:
            with open(d["file_path"], encoding="utf-8") as f:
                closed += json.load(f)["closed"]
        gringotts = [k for k in keys if k != "app_" + ST.app_key_for(T.norm_company("Planet Express - Here's what to expect"),
                                                                    T.norm_title("Delivery Routing Manager"))]
        self.assertEqual(sorted(k for k in closed if k.startswith("app_")),
                         [k for k in keys if k not in gringotts])              # Gringotts is live again: not closed
        self.cli("run-finish", "--tracker", "1")
        self.assertEqual(ST.retired_app_keys(self.db()), [])


class TestRoleGroup(unittest.TestCase):
    """v1.6: the tracker's role filter (lead | manager | dev | architect | other)."""

    def test_titles(self):
        cases = {
            "Point of Sale Team Leader": "lead", "Team Lead Of Billing and Tooling": "lead",
            "Backend Team Lead": "lead", "Tech Lead - Route Platform": "lead", "AI Team Lead": "lead",
            "ראש/ת צוות פיתוח": "lead", "Engineering Manager": "manager", "Manager, Kiosk Firmware": "manager",
            "Head of Kiosk Engineering": "manager", "Software Architect": "architect",
            "Senior Developer- Voice Assistants": "dev", "Full Stack Engineer": "dev", "Backend Engineer": "dev",
            "Mobile Apps Developer": "dev", "DevOps Engineer": "dev", "": "other", None: "other", "Squad": "other",
        }
        for title, want in cases.items():
            self.assertEqual(ST.role_group_of_title(title), want, title)

    def test_jobs_title_first_then_label_then_words(self):
        tl = {"family": "tl", "labels_json": json.dumps({"role": "IC"}), "title": "Tech Lead"}
        self.assertEqual(ST.role_group(tl), "lead")                  # the title says lead: the label does not win
        unknown_em = {"family": "unknown", "labels_json": json.dumps({"role": "EM"}), "title": "Manager, Kiosk Firmware"}
        self.assertEqual(ST.role_group(unknown_em), "manager")
        unlabeled = {"family": "unknown", "labels_json": None, "title": "Full Stack Engineer"}
        self.assertEqual(ST.role_group(unlabeled), "dev")
        other = {"family": "unknown", "labels_json": json.dumps({"role": "OTHER"}), "title": "GTM Analyst"}
        self.assertEqual(ST.role_group(other), "other")
        hebrew = {"family": "unknown", "labels_json": "not json", "title": "מפתח/ת Full Stack", "title_en": None}
        self.assertEqual(ST.role_group(hebrew), "dev")

    def test_review_refinements(self):
        # Staff/Principal engineers are developers, not architects, unless the title says architect.
        self.assertEqual(ST.role_group({"family": "architect", "level": "principal", "title": "Staff Software Engineer"}), "dev")
        self.assertEqual(ST.role_group({"family": "architect", "level": "principal", "title": "Principal Engineer"}), "dev")
        self.assertEqual(ST.role_group({"family": "architect", "level": "principal", "title": "Software Architect"}),
                         "architect")
        # AI managers and directors are managers; an AI team lead leads; an AI developer develops.
        self.assertEqual(ST.role_group({"family": "ai_lead", "level": "director", "title": "Director of AI"}), "manager")
        self.assertEqual(ST.role_group({"family": "ai_lead", "level": "lead", "title": "AI Team Lead"}), "lead")
        self.assertEqual(ST.role_group({"family": "unknown", "labels_json": json.dumps({"role": "AI"}),
                                        "title": "AI Developer"}), "dev")
        # A senior engineer title that says Lead is a lead role.
        self.assertEqual(ST.role_group({"family": "senior_ic", "level": "senior", "title": "Senior Platform Engineer Lead"}),
                         "lead")
        self.assertEqual(ST.role_group_of_title("מתכנת/ת"), "dev")
        self.assertEqual(ST.role_group_of_title("Staff Software Engineer"), "dev")


class TestAlertHeaderRepair(V12Base):
    """v1.6: a header line ("New jobs match your preferences.") had shifted the first job of some
    alert emails; the parser skips it now, and existing jobs are repaired once."""

    def _garbled(self, conn, jid, title, company, loc_badge, exported=None):
        # the shift: title <- the header line, company <- the real title, location <- the real company
        p = li(jid, title, "New jobs match your preferences.", location=company)
        p.update(extra={"badges": [loc_badge, "Top applicant"]}, source="linkedin_alert")
        ST.ingest(conn, [p], "linkedin_alert")
        k = ST.one(conn, "SELECT job_key FROM postings WHERE source_key=?", ("li:%s" % jid,))["job_key"]
        if exported:
            conn.execute("UPDATE jobs SET exported_state=? WHERE job_key=?", (exported, k))
        return k

    def test_repair_in_place_and_merge_into_a_twin(self):
        conn = self.db()
        k1 = self._garbled(conn, 4430000109, "Point of Sale Team Leader", "Kettle and Crane", "Tel Aviv District, Israel")
        ST.ingest(conn, [li(4400000001, "Oceanic", "Ticketing Platform Team Lead")], "linkedin_alert")
        twin = ST.one(conn, "SELECT job_key FROM jobs WHERE company_norm='oceanic'")["job_key"]
        k2 = self._garbled(conn, 4400000002, "Ticketing Platform Team Lead", "Oceanic", "Tel Aviv-Yafo",
                           exported="abc")
        before = ST.one(conn, "SELECT passes, family FROM jobs WHERE job_key=?", (k1,))
        self.assertEqual(before["family"], "excluded")                   # what the shift did
        conn.execute("DELETE FROM meta WHERE key='alerts_v16'")
        conn.commit()
        conn.close()
        conn = self.db()                                                 # the repair runs on connect
        j1 = ST.one(conn, "SELECT title, company, location, family, passes FROM jobs WHERE job_key=?", (k1,))
        self.assertEqual((j1["title"], j1["company"], j1["location"], j1["family"], j1["passes"]),
                         ("Point of Sale Team Leader", "Kettle and Crane", "Tel Aviv District, Israel", "tl", 1))
        p1 = ST.one(conn, "SELECT title, company, location, extra_json FROM postings WHERE source_key='li:4430000109'")
        self.assertEqual((p1["title"], p1["company"]), ("Point of Sale Team Leader", "Kettle and Crane"))
        self.assertEqual(json.loads(p1["extra_json"])["badges"], ["Top applicant"])
        self.assertIsNone(ST.one(conn, "SELECT 1 AS x FROM jobs WHERE job_key=?", (k2,)))          # merged away
        self.assertEqual(ST.one(conn, "SELECT job_key FROM postings WHERE source_key='li:4400000002'")["job_key"], twin)
        self.assertEqual(ST.merged_job_keys(conn), {k2: twin})
        self.assertEqual(ST.one(conn, "SELECT COUNT(*) AS n FROM jobs WHERE title LIKE '%your preferences%'")["n"], 0)
        conn.close()
        self.cli("run-start", "--mode", "manual")
        out = self.cli("tracker-export")
        rows = []
        for d in out["docs"]:
            with open(d["file_path"], encoding="utf-8") as f:
                rows += json.load(f)["jobs"]
        merged = [r for r in rows if r["job_key"] == k2]
        self.assertEqual(merged, [{"job_key": k2, "title": "", "company": "", "flags": ["merged"], "merged_into": twin}])
        self.cli("run-finish", "--tracker", "1")
        self.assertEqual(ST.merged_job_keys(self.db()), {})


class TestFitV18Migration(V12Base):
    """v1.8: location left the fit score; every labeled job is rescored once, on connect."""

    def test_rescores_labeled_jobs_once(self):
        conn = self.db()
        ST.ingest(conn, [li(4480000001, "Labelco", "Team Lead"), li(4480000002, "Bareco", "Team Lead")],
                  "linkedin_alert")
        conn.commit()
        conn.close()
        lab, bare = self.key("Labelco", "Team Lead"), self.key("Bareco", "Team Lead")
        self.label(lab)
        conn = self.db()
        self.assertIsNotNone(ST.get_meta(conn, "fit_v18"))                 # a new database is stamped at once
        # the old (v1.7) score, which carried 10 location points, and an unlabeled job with a stray value
        conn.execute("UPDATE jobs SET fit0=90, fit=74, bucket='look' WHERE job_key=?", (lab,))
        conn.execute("UPDATE jobs SET fit0=33, fit=33, bucket=NULL WHERE job_key=?", (bare,))
        conn.execute("DELETE FROM meta WHERE key='fit_v18'")
        conn.commit()
        conn.close()
        conn = self.db()                                                   # the rescore runs on connect
        j = ST.one(conn, "SELECT fit0, fit, bucket FROM jobs WHERE job_key=?", (lab,))
        self.assertEqual((j["fit0"], j["fit"], j["bucket"]), (66.67, 67, "look"))   # v1.13: no ad, stack 0
        b = ST.one(conn, "SELECT labels_json, fit0, fit, bucket FROM jobs WHERE job_key=?", (bare,))
        self.assertEqual((b["labels_json"], b["fit0"], b["fit"], b["bucket"]), (None, 33, 33, None))  # untouched
        stamp = ST.get_meta(conn, "fit_v18")
        self.assertIsNotNone(stamp)
        conn.execute("UPDATE jobs SET fit0=1, fit=1, bucket=NULL WHERE job_key=?", (lab,))
        conn.commit()
        conn.close()
        conn = self.db()                                                   # second connect: a no-op
        j = ST.one(conn, "SELECT fit0, fit, bucket FROM jobs WHERE job_key=?", (lab,))
        self.assertEqual((j["fit0"], j["fit"], j["bucket"]), (1, 1, None))
        self.assertEqual(ST.get_meta(conn, "fit_v18"), stamp)
        conn.close()


if __name__ == "__main__":
    unittest.main()
