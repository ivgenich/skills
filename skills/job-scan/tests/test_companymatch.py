"""v1.12: a company name with a web-domain ending meets the same name without it.

LinkedIn and some boards name a company by its domain ("Vandelay9.com", "Big Kahuna Burger.com",
"spacely.io"); the mail names it plainly ("Vandelay9"). norm_company keeps the domain, so the
application "Vandelay9 / Import Logistics Team Lead" never linked to the job "Vandelay9.com /
Import Logistics Team Lead", and the tracker showed the role twice.

Applications are now compared with jobs, with status mail and with each other through
textnorm.company_match_key(company_norm): a leading "www." and ONE trailing web-domain ending
dropped. It is a comparison form only: norm_company, job_key, app_key, the stored company_norm
values and the job de-duplication stay exactly as they were, because tracker marks are keyed
by job_key and app_key.

Every test that touches a database runs against a temporary STATE (JOBSCAN_STATE_DIR) and the fake
ledger, the way test_core.py does; the module itself also points JOBSCAN_STATE_DIR at a temporary
folder, so nothing here can ever open the real state.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
FIX = os.path.join(HERE, "fixtures")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import jobscan as J  # noqa: E402
import scoring as S  # noqa: E402
import store as ST  # noqa: E402
import textnorm as T  # noqa: E402

NOW = "2037-10-12T05:00:00Z"            # Monday 12 Oct 2037, 08:00 in Israel (as in test_core)
SENT = "2037-10-08T09:00:00Z"
LATER = "2037-10-10T09:00:00Z"

ROLE = "Import Logistics Team Lead"
ROLE_NORM = "import logistics team lead"
# Two rows of the kind this fix was made for. Tracker marks are keyed by these values,
# so they must never change.
JOB_KEY = T.sha16("vandelay9.com|import logistics team lead")   # job "Vandelay9.com / ..."
APP_KEY = T.sha16("vandelay9|import logistics team lead")       # application "Vandelay9 / ..."
# The job "Vandelay9 / Import Logistics Team Lead" would hash the same string as that application.
BARE_JOB_KEY = APP_KEY

_MODULE_ENV = {}


def setUpModule():
    """A safety belt: even a test that forgot its own STATE never reaches the real one."""
    _MODULE_ENV["saved"] = os.environ.get("JOBSCAN_STATE_DIR")
    _MODULE_ENV["tmp"] = tempfile.mkdtemp(prefix="jobscan-companymatch-module-")
    os.environ["JOBSCAN_STATE_DIR"] = os.path.join(_MODULE_ENV["tmp"], "state")


def tearDownModule():
    if _MODULE_ENV.get("saved") is None:
        os.environ.pop("JOBSCAN_STATE_DIR", None)
    else:
        os.environ["JOBSCAN_STATE_DIR"] = _MODULE_ENV["saved"]
    shutil.rmtree(_MODULE_ENV.get("tmp") or "", ignore_errors=True)


def li(jid, company, title, location="Tel Aviv-Yafo", **kw):
    """A LinkedIn posting, the shape test_core.li() builds."""
    return dict({"source": "linkedin_alert", "source_key": "li:%s" % jid, "company": company, "title": title,
                 "location": location, "workplace": "unknown", "url": "https://www.linkedin.com/jobs/view/%s/" % jid,
                 "posted_at": None, "description": "", "li_job_id": str(jid), "apply_url": None, "extra": {}}, **kw)


def key(company, title):
    return T.sha16(T.norm_company(company) + "|" + T.norm_title(title))


class Base(unittest.TestCase):
    """A fresh STATE, the fake ledger and a fixed clock for every test (test_core's Env + V12Base)."""

    KEYS = ("JOBSCAN_STATE_DIR", "JOBSCAN_LEDGER", "JOBSCAN_NOW", "JOBSCAN_DOC_BYTES", "JOBSCAN_CVT")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-companymatch-")
        self.state = os.path.join(self.tmp, "state")
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        os.environ["JOBSCAN_STATE_DIR"] = self.state
        os.environ["JOBSCAN_LEDGER"] = os.path.join(FIX, "core_ledger.md")
        os.environ["JOBSCAN_NOW"] = NOW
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

    # -- helpers ---------------------------------------------------------------------------------

    def cli(self, *argv, stdin=None):
        return J.dispatch([str(a) for a in argv], stdin_text=stdin)

    def db(self):
        self.assertTrue(os.path.realpath(ST.state_dir()).startswith(os.path.realpath(self.tmp)))
        return ST.connect()

    def ingest_li(self, posts):
        return self.cli("ingest", "--source", "linkedin_alert", "--stdin", stdin=json.dumps(posts))

    def record(self, conn, company, role, status, msg_id, date=SENT):
        """One parsed status mail, the way ingest-capture hands it to record_application."""
        return ST.record_application(conn, {"company": company, "role": role, "status": status, "date": date},
                                     {"id": msg_id, "sender": "jobs@hr.example", "date": date})

    def mail_apps(self, conn, where="1", args=()):
        return ST.rows(conn, "SELECT * FROM applications WHERE source='mail' AND (%s) ORDER BY app_id" % where, args)

    def app(self, conn, app_key):
        return ST.one(conn, "SELECT * FROM applications WHERE app_key=?", (app_key,))

    def job(self, conn, job_key):
        return ST.one(conn, "SELECT * FROM jobs WHERE job_key=?", (job_key,))

    def label_all(self):
        conn = self.db()
        keys = [r["job_key"] for r in ST.rows(conn, "SELECT job_key FROM jobs WHERE passes=1 AND labels_json IS NULL")]
        conn.close()
        if keys:
            self.cli("apply-labels", "--stdin", stdin=json.dumps([
                {"job_key": k, "role": "TL", "level": "lead", "stack_match": 0.8, "domain_match": 0.5, "blockers": []}
                for k in keys]))
        return keys

    def export_rows(self) -> list:
        out = self.cli("tracker-export")
        rows = []
        for doc in out["docs"]:
            with open(doc["file_path"], encoding="utf-8") as f:
                rows += json.load(f)["jobs"]
        return rows


# ---------------------------------------------------------------------------------------------
# company_match_key: the comparison form
# ---------------------------------------------------------------------------------------------

class TestCompanyMatchKey(unittest.TestCase):
    def test_drops_a_leading_www_and_one_web_domain_ending(self):
        for given, want in (("vandelay9.com", "vandelay9"), ("vandelay9", "vandelay9"), ("spacely.io", "spacely"),
                            ("big kahuna burger.com", "big kahuna burger"), ("cogswell.com", "cogswell"),
                            ("foo.co.il", "foo"), ("www.oscorp.com", "oscorp"), ("www.oscorp", "oscorp"),
                            ("acme.ai", "acme"), ("acme.co", "acme"), ("acme.net", "acme"), ("acme.org", "acme"),
                            ("acme.app", "acme"), ("acme.dev", "acme"), ("acme.tech", "acme"),
                            ("ab.io", "ab"),                     # two characters are enough
                            ("acme.io.com", "acme.io")):         # ONE ending only
            self.assertEqual(T.company_match_key(given), want, given)

    def test_unchanged_when_too_little_would_remain(self):
        for name in (".com", "com", "x.com", "--.com", ".co.il", "www."):
            self.assertEqual(T.company_match_key(name), name, name)

    def test_a_name_without_a_domain_ending_is_its_own_key(self):
        for name in ("a.b consulting", "vandelay9", "vandelay9 capital", "spacely", "wernham & hogg israel r&d center",
                     "wernham & hogg", "bank of springfield", "acme cloud", "shelbyville", "skynet", "ubi", "אקמה", "telco", "radio",
                     "fintech", "chai", "node.js", "cyberdyne.com group", "k.on", "io", "co"):
            self.assertEqual(T.company_match_key(name), name, name)

    def test_empty_and_none(self):
        self.assertEqual(T.company_match_key(""), "")
        self.assertEqual(T.company_match_key(None), "")

    def test_norm_company_still_keeps_the_domain(self):
        # job_key and app_key hash norm_company's output, so norm_company itself must not change.
        for raw, cn in (("Vandelay9.com", "vandelay9.com"), ("Vandelay9", "vandelay9"),
                        ("Big Kahuna Burger.com", "big kahuna burger.com"), ("spacely.io", "spacely.io"),
                        ("Cogswell.com", "cogswell.com"), ("www.oscorp.com", "www.oscorp.com"),
                        ("Hooli.xyz", "hooli"), ("Examplecorp.io", "examplecorp")):          # config aliases stay
            self.assertEqual(T.norm_company(raw), cn, raw)


class TestKeysUnchanged(unittest.TestCase):
    def test_the_keys_of_the_bug_rows(self):
        self.assertEqual(T.job_key_for("Vandelay9.com", ROLE, "li:1"), (JOB_KEY, False))
        self.assertEqual(T.job_key_for("Vandelay9", ROLE, "li:2"), (BARE_JOB_KEY, False))
        self.assertEqual(ST.app_key_for("vandelay9", ROLE_NORM), APP_KEY)
        self.assertEqual(ST.app_key_for("vandelay9.com", ROLE_NORM), JOB_KEY)
        self.assertEqual(ST.app_key_for("vandelay9", ""), T.sha16("vandelay9|"))

    def test_other_domain_names_keep_their_keys(self):
        self.assertEqual(T.job_key_for("Big Kahuna Burger.com", "Kitchen Systems Engineering Manager", "li:3"),
                         (T.sha16("big kahuna burger.com|kitchen systems engineering manager"), False))
        self.assertEqual(T.job_key_for("spacely.io", "Backend Team Lead", "li:4"),
                         (T.sha16("spacely.io|backend team lead"), False))


# ---------------------------------------------------------------------------------------------
# relink_applications: application <-> job
# ---------------------------------------------------------------------------------------------

class TestRelink(Base):
    def test_vandelay9_application_links_to_the_vandelay9_com_job(self):
        self.ingest_li([li(4710000001, "Vandelay9.com", ROLE)])
        conn = self.db()
        self.record(conn, "Vandelay9", ROLE, "applied", "v9-1")
        r = ST.relink_applications(conn)
        conn.commit()
        self.assertEqual(r, {"linked": 1, "changed": 1})
        app = self.app(conn, APP_KEY)
        self.assertEqual((app["job_key"], app["company_norm"], app["role_norm"]), (JOB_KEY, "vandelay9", ROLE_NORM))
        job = self.job(conn, JOB_KEY)
        self.assertEqual((job["app_key"], job["app_status"], job["sent_at"]), (APP_KEY, "applied", SENT))
        self.assertEqual((job["company"], job["company_norm"]), ("Vandelay9.com", "vandelay9.com"))   # stored as before
        self.assertEqual(ST.job_pipeline(conn, job), "applied")
        self.assertEqual(ST.one(conn, "SELECT COUNT(*) AS n FROM jobs")["n"], 1)
        conn.close()

    def test_the_domain_may_be_on_either_side(self):
        # The domain on the application's side, and "www." plus a domain on the job's side. (A mail
        # company never starts with "www.": safe_text drops it as a link, so only a job can.)
        self.ingest_li([li(4710000011, "Big Kahuna Burger", "Kitchen Systems Engineering Manager"),
                        li(4710000012, "www.oscorp.com", "Backend Team Lead")])
        conn = self.db()
        self.record(conn, "Big Kahuna Burger.com", "Kitchen Systems Engineering Manager", "applied", "bk-1")
        self.record(conn, "Oscorp", "Backend Team Lead", "interviewing", "os-1", date=LATER)
        self.assertEqual(ST.relink_applications(conn), {"linked": 2, "changed": 2})
        conn.commit()
        got = {a["company_norm"]: a["job_key"] for a in self.mail_apps(conn)}
        self.assertEqual(got, {"big kahuna burger.com": key("Big Kahuna Burger", "Kitchen Systems Engineering Manager"),
                               "oscorp": key("www.oscorp.com", "Backend Team Lead")})
        bkb = self.job(conn, key("Big Kahuna Burger", "Kitchen Systems Engineering Manager"))
        osc = self.job(conn, key("www.oscorp.com", "Backend Team Lead"))
        self.assertEqual((bkb["app_status"], bkb["sent_at"], bkb["app_key"]),
                         ("applied", SENT, ST.app_key_for("big kahuna burger.com", "kitchen systems engineering manager")))
        self.assertEqual((osc["company_norm"], osc["app_status"], osc["sent_at"], osc["app_key"]),
                         ("www.oscorp.com", "interviewing", LATER, ST.app_key_for("oscorp", "backend team lead")))
        conn.close()

    def test_other_names_never_link(self):
        self.ingest_li([li(4710000021, "Other.com", ROLE),               # another company with a domain
                        li(4710000022, "Vandelay9 Capital", ROLE),         # a longer name is not this company here
                        li(4710000023, "Vandelay9 Capital.com", ROLE),
                        li(4710000024, "Fiverly.io", ROLE),
                        li(4710000025, "x.com", "Backend Team Lead")])  # "x" is too short to strip: stays "x.com"
        conn = self.db()
        self.record(conn, "Vandelay9", ROLE, "applied", "v9-1")
        self.record(conn, "X", "Backend Team Lead", "applied", "x-1")
        self.assertEqual(ST.relink_applications(conn), {"linked": 0, "changed": 0})
        conn.commit()
        self.assertEqual([(a["company_norm"], a["job_key"]) for a in self.mail_apps(conn)],
                         [("vandelay9", None), ("x", None)])
        self.assertEqual(ST.rows(conn, "SELECT job_key FROM jobs WHERE app_key IS NOT NULL OR sent_at IS NOT NULL"),
                         [])
        conn.close()

    def test_when_both_spellings_are_jobs_the_application_keeps_its_own(self):
        # Equal titles: the job under the application's own spelling wins, as it did in v1.11. Each title
        # is picked so that job_key order alone would choose the other spelling.
        plat, devops = "Platform Team Lead", "DevOps Team Lead"
        self.assertLess(key("Acme.io", plat), key("Acme", plat))
        self.assertLess(key("Rekall", devops), key("Rekall.io", devops))
        self.ingest_li([li(4710000081, "Acme", plat)])
        conn = self.db()
        self.record(conn, "Acme", plat, "applied", "ac-1")
        ST.relink_applications(conn)
        conn.commit()
        conn.close()
        self.ingest_li([li(4710000082, "Acme.io", plat),                  # the twin shows up later (ingest relinks)
                        li(4710000083, "Rekall", devops), li(4710000084, "Rekall.io", devops)])
        conn = self.db()
        self.record(conn, "Rekall.io", devops, "applied", "rk-1")
        ST.relink_applications(conn)
        conn.commit()
        self.assertEqual({a["company_norm"]: a["job_key"] for a in self.mail_apps(conn)},
                         {"acme": key("Acme", plat), "rekall.io": key("Rekall.io", devops)})
        self.assertEqual(sorted(j["job_key"] for j in ST.rows(conn, "SELECT job_key FROM jobs WHERE app_key IS NOT NULL")),
                         sorted([key("Acme", plat), key("Rekall.io", devops)]))
        self.assertEqual(ST.relink_applications(conn)["changed"], 0)      # the link does not move
        conn.close()

    def test_relink_twice_writes_nothing(self):
        self.ingest_li([li(4710000001, "Vandelay9.com", ROLE), li(4710000002, "Soylent", "Backend Team Lead")])
        conn = self.db()
        self.record(conn, "Vandelay9", ROLE, "applied", "v9-1")
        self.record(conn, "Soylent", "Backend Team Lead", "applied", "sy-1")       # an exact name, as before
        first = ST.relink_applications(conn)
        conn.commit()

        def snap():
            return (ST.rows(conn, "SELECT * FROM applications ORDER BY app_id"),
                    ST.rows(conn, "SELECT * FROM jobs ORDER BY job_key"))
        before, writes = snap(), conn.total_changes
        again = ST.relink_applications(conn)
        self.assertEqual(again, {"linked": first["linked"], "changed": 0})
        self.assertEqual(conn.total_changes, writes)                              # unchanged links write nothing
        self.assertEqual(snap(), before)
        conn.commit()
        conn.close()
        conn = self.db()                                                          # the next run, too
        writes = conn.total_changes
        self.assertEqual(ST.relink_applications(conn), {"linked": first["linked"], "changed": 0})
        self.assertEqual(conn.total_changes, writes)
        # Not vacuous: the domain pair is one of the links that stayed put.
        self.assertEqual((first["linked"], self.app(conn, APP_KEY)["job_key"]), (2, JOB_KEY))
        conn.close()


# ---------------------------------------------------------------------------------------------
# Status mail: record_application -> _find_app / _match_app
# ---------------------------------------------------------------------------------------------

class TestStatusMail(Base):
    def test_a_rejection_from_vandelay9_com_joins_the_vandelay9_application(self):
        conn = self.db()
        self.record(conn, "Vandelay9", ROLE, "applied", "v9-1")
        app = self.app(conn, APP_KEY)
        r = self.record(conn, "Vandelay9.com", ROLE, "rejected", "v9-2", date=LATER)
        self.assertTrue(r["advanced"])
        self.assertEqual(len(self.mail_apps(conn, "role_norm=?", (ROLE_NORM,))), 1)     # no second application
        self.assertIsNone(ST.one(conn, "SELECT 1 AS x FROM applications WHERE company_norm='vandelay9.com'"))
        got = self.app(conn, APP_KEY)
        self.assertEqual((got["app_id"], got["company_norm"], got["status"], got["status_at"], got["first_sent_at"]),
                         (app["app_id"], "vandelay9", "rejected", LATER, SENT))
        ev = ST.one(conn, "SELECT app_id, company_norm FROM events WHERE msg_id='v9-2'")
        self.assertEqual((ev["app_id"], ev["company_norm"]), (app["app_id"], "vandelay9.com"))  # the mail's own name
        conn.close()

    def test_mail_without_the_domain_joins_an_application_with_it(self):
        conn = self.db()
        self.record(conn, "spacely.io", "Backend Team Lead", "applied", "sp-1")
        self.assertTrue(self.record(conn, "Spacely", "Backend Team Lead", "interviewing", "sp-2", date=LATER)["advanced"])
        self.assertEqual([(a["company_norm"], a["status"]) for a in self.mail_apps(conn)],
                         [("spacely.io", "interviewing")])
        conn.close()

    def test_company_level_mail_under_the_domain_joins_the_newest_application(self):
        conn = self.db()
        self.record(conn, "Soylent", "Backend Team Lead", "applied", "sy-1", date="2037-10-01T08:00:00Z")
        self.record(conn, "Soylent", "Data Team Lead", "applied", "sy-2", date="2037-10-03T08:00:00Z")
        self.assertTrue(self.record(conn, "Soylent.io", None, "viewed", "sy-3", date=LATER)["advanced"])
        self.assertEqual([(a["company_norm"], a["role_norm"], a["status"]) for a in self.mail_apps(conn)],
                         [("soylent", "backend team lead", "applied"), ("soylent", "data team lead", "viewed")])
        conn.close()

    def test_the_prefix_rule_compares_match_keys(self):
        # "Wernham & Hogg" mail joins "Wernham & Hogg Israel R&D Center" (v1.5); "acme.io" mail joins "Acme Robotics" the same way.
        conn = self.db()
        self.record(conn, "Acme Robotics", "Backend Team Lead", "applied", "ac-1")
        self.assertTrue(self.record(conn, "acme.io", "Backend Team Lead", "interviewing", "ac-2", date=LATER)["advanced"])
        self.assertEqual([(a["company_norm"], a["status"]) for a in self.mail_apps(conn)],
                         [("acme robotics", "interviewing")])
        conn.close()

    def test_the_prefix_rule_still_reads_the_stored_names(self):
        for i, (first, later) in enumerate((("Cyberdyne.com", "Cyberdyne.com Israel R&D Center"),
                                            ("Cogswell.com Israel R&D Center", "Cogswell.com"))):
            conn = self.db()
            role = ("Backend Team Lead", "Data Platform Architect")[i]
            self.record(conn, first, role, "applied", "bk-%da" % i)
            self.assertTrue(self.record(conn, later, role, "interviewing", "bk-%db" % i, date=LATER)["advanced"])
            self.assertEqual([(a["company_norm"], a["status"]) for a in self.mail_apps(conn, "role_norm=?", (T.norm_title(role),))],
                             [(T.norm_company(first), "interviewing")])
            conn.close()

    def test_the_prefix_rule_still_needs_a_word_boundary(self):
        conn = self.db()
        self.record(conn, "Acmex", "Backend Team Lead", "applied", "ax-1")
        self.record(conn, "acme.io", "Backend Team Lead", "rejected", "ax-2", date=LATER)
        self.assertEqual([(a["company_norm"], a["status"]) for a in self.mail_apps(conn)],
                         [("acmex", "applied"), ("acme.io", "rejected")])
        conn.close()


# ---------------------------------------------------------------------------------------------
# applied_before and the digest's manual-status lookup
# ---------------------------------------------------------------------------------------------

class TestAppliedBefore(Base):
    def test_vandelay9_com_was_applied_to(self):
        conn = self.db()
        self.record(conn, "Vandelay9", ROLE, "applied", "v9-1")
        self.assertTrue(ST.applied_before(conn, "vandelay9.com"))
        self.assertTrue(ST.applied_before(conn, "vandelay9"))
        conn.close()

    def test_only_the_same_name_counts(self):
        conn = self.db()
        self.assertFalse(ST.applied_before(conn, "gekko.io"))
        self.record(conn, "Gekko", None, "applied", "gk-1")
        for cn in ("gekko", "gekko.io", "www.gekko.com", "gekko.co.il"):
            self.assertTrue(ST.applied_before(conn, cn), cn)
        for cn in ("gekko capital", "gekkoo.io", "gek.io", "", None):
            self.assertFalse(ST.applied_before(conn, cn), cn)
        self.record(conn, "Soylent.io", "Backend Team Lead", "applied", "sy-1")
        self.assertTrue(ST.applied_before(conn, "soylent"))
        conn.close()

    def test_pending_labels_flag_the_domain_job(self):
        conn = self.db()
        self.record(conn, "Gekko", None, "applied", "gk-1")
        conn.commit()
        conn.close()
        self.ingest_li([li(4710000031, "Gekko.io", "Backend Team Lead"),
                        li(4710000032, "Gekko Capital", "Backend Team Lead")])
        got = {x["company"]: x["applied_before"] for x in self.cli("pending-labels")}
        self.assertEqual(got, {"Gekko.io": True, "Gekko Capital": False})


class TestDigestManualStatus(Base):
    """jobscan._sent_changes: a change to an application with no job of its own is not reported when
    the tracker's manual status at the same company contradicts it."""

    def reported(self):
        conn = self.db()
        try:
            return [x["company"] for x in J._sent_changes(conn)]
        finally:
            conn.close()

    def setup_app_and_job(self, company):
        conn = self.db()
        self.record(conn, "Gekko", None, "applied", "gk-1")
        conn.commit()
        conn.close()
        self.ingest_li([li(4710000041, company, "Backend Team Lead")])
        self.assertEqual(self.reported(), ["Gekko"])
        conn = self.db()
        n = conn.execute("UPDATE jobs SET status_manual='rejected' WHERE company=?", (company,)).rowcount
        conn.commit()
        conn.close()
        self.assertEqual(n, 1)

    def test_manual_status_on_the_domain_job_wins(self):
        self.setup_app_and_job("Gekko.io")
        self.assertEqual(self.reported(), [])

    def test_a_longer_name_is_another_company(self):
        self.setup_app_and_job("Gekko Capital")
        self.assertEqual(self.reported(), ["Gekko"])

    def test_the_applications_own_spelling_decides_first(self):
        # As in v1.11, where only "gekko" jobs were read: its manual "applied" agrees, so the change is
        # reported. The domain job is the older row, so rowid order alone would let its "rejected" decide.
        conn = self.db()
        self.record(conn, "Gekko", None, "applied", "gk-1")
        conn.commit()
        conn.close()
        self.ingest_li([li(4710000043, "Gekko.io", "Backend Team Lead"), li(4710000044, "Gekko", "Data Team Lead")])
        conn = self.db()
        conn.execute("UPDATE jobs SET status_manual='rejected' WHERE company='Gekko.io'")
        conn.execute("UPDATE jobs SET status_manual='applied' WHERE company='Gekko'")
        order = [r["company"] for r in ST.rows(conn, "SELECT company FROM jobs ORDER BY rowid")]
        conn.commit()
        conn.close()
        self.assertEqual(order, ["Gekko.io", "Gekko"])
        self.assertEqual(self.reported(), ["Gekko"])


# ---------------------------------------------------------------------------------------------
# The tracker: the role shows once
# ---------------------------------------------------------------------------------------------

class TestTrackerShowsTheRoleOnce(Base):
    def test_the_app_row_merges_into_the_job_row(self):
        self.cli("run-start", "--mode", "manual")                  # the baseline run
        self.cli("run-finish")
        self.cli("run-start", "--mode", "manual")
        self.ingest_li([li(4710000051, "Vandelay9.com", ROLE)])
        self.label_all()
        conn = self.db()
        self.record(conn, "Vandelay9", ROLE, "applied", "v9-1")
        # v1.11 had already put the application on the tracker as a row of its own.
        conn.execute("UPDATE applications SET exported_state='v1.11' WHERE app_key=?", (APP_KEY,))
        conn.commit()
        conn.close()
        rows = self.export_rows()
        by_key = {r["job_key"]: r for r in rows}
        job = by_key[JOB_KEY]
        self.assertIn("sent", job["flags"])
        self.assertEqual((job["company"], job["app_status"], job["sent_at"]), ("Vandelay9.com", "applied", SENT))
        app = by_key["app_" + APP_KEY]
        self.assertEqual((app["flags"], app["merged_into"]), (["sent", "merged"], JOB_KEY))
        shown = [r["job_key"] for r in rows if r.get("title") == ROLE and "merged" not in (r.get("flags") or [])]
        self.assertEqual(shown, [JOB_KEY])                         # the role once
        self.assertEqual(self.cli("tracker-export")["rows"], 0)    # and nothing to send again


# ---------------------------------------------------------------------------------------------
# Job de-duplication is untouched: two spellings stay two jobs
# ---------------------------------------------------------------------------------------------

class TestJobDedupUnchanged(Base):
    def test_ingest_keeps_both_spellings_apart(self):
        self.ingest_li([li(4710000061, "Vandelay9.com", ROLE), li(4710000062, "Vandelay9", ROLE)])
        conn = self.db()
        self.assertEqual({j["job_key"]: j["company_norm"] for j in ST.rows(conn, "SELECT * FROM jobs")},
                         {JOB_KEY: "vandelay9.com", BARE_JOB_KEY: "vandelay9"})
        self.record(conn, "Vandelay9", ROLE, "applied", "v9-1")
        ST.relink_applications(conn)
        linked = [j["job_key"] for j in ST.rows(conn, "SELECT job_key FROM jobs WHERE app_key IS NOT NULL")]
        self.assertEqual(linked, [BARE_JOB_KEY])                   # one application, one job: its own spelling
        self.assertEqual(self.app(conn, APP_KEY)["job_key"], BARE_JOB_KEY)
        conn.close()

    def test_the_alert_repair_twin_still_needs_the_same_company_norm(self):
        conn = self.db()
        ST.ingest(conn, [li(4710000071, "Vandelay9", ROLE)], "linkedin_alert")
        # An alert whose header line shifted the fields (see test_core.TestAlertHeaderRepair).
        p = li(4710000072, ROLE, "New jobs match your preferences.", location="Vandelay9.com")
        p.update(extra={"badges": ["Tel Aviv-Yafo", "Top applicant"]}, source="linkedin_alert")
        ST.ingest(conn, [p], "linkedin_alert")
        garbled = ST.one(conn, "SELECT job_key FROM postings WHERE source_key='li:4710000072'")["job_key"]
        conn.execute("DELETE FROM meta WHERE key='alerts_v16'")
        conn.commit()
        conn.close()
        conn = self.db()                                           # the repair runs on connect
        j = self.job(conn, garbled)
        self.assertIsNotNone(j)                                    # repaired in place, not merged into "Vandelay9"
        self.assertEqual((j["company"], j["company_norm"], j["title"]), ("Vandelay9.com", "vandelay9.com", ROLE))
        self.assertEqual(ST.merged_job_keys(conn), {})
        self.assertEqual(ST.one(conn, "SELECT COUNT(*) AS n FROM jobs")["n"], 2)
        conn.close()


if __name__ == "__main__":
    unittest.main()
