"""Tests for v1.13 scoring (Builder 3): labels redone when an ad arrives (jobs.relabel), stack_match 0
without an ad, checked jobs before unchecked ones in a bucket, headings and boilerplate kept out of
the requirements, reaudit's new passes, and a closed job that never reopened for good.

Fixtures: tests/fixtures/ads_v113/*.txt are job ads written from scratch for fictional companies, laid
out the way ads usually are: Acme, Globex, Initech, Hooli and Umbrella show the lines that must go;
Contoso and Northwind hold lines that must stay.
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
ADS = os.path.join(HERE, "fixtures", "ads_v113")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import shutil  # noqa: E402
import tempfile  # noqa: E402

import jobscan as J  # noqa: E402
import scoring as S  # noqa: E402
import store as ST  # noqa: E402
import textnorm as T  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
MON = "2037-10-12T05:00:00Z"


def li(jid, company, title, location="Tel Aviv-Yafo", source="linkedin_alert"):
    """A LinkedIn job as a LinkedIn alert email lists it (the url is rebuilt from the id by store)."""
    return {"source": source, "source_key": "li:%s" % jid, "company": company, "title": title,
            "location": location, "workplace": "unknown", "url": "",
            "posted_at": None, "description": "", "li_job_id": str(jid), "apply_url": None, "extra": {}}


class _JobsBase(unittest.TestCase):
    """A temporary STATE, the fake ledger and a fixed clock (Mon 12 Oct 2037, 08:00 local)."""
    KEYS = ("JOBSCAN_STATE_DIR", "JOBSCAN_LEDGER", "JOBSCAN_NOW", "JOBSCAN_DOC_BYTES")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-scoring-")
        self.state = os.path.join(self.tmp, "state")
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        os.environ["JOBSCAN_STATE_DIR"] = self.state
        os.environ["JOBSCAN_LEDGER"] = os.path.join(FIX, "core_ledger.md")
        os.environ["JOBSCAN_NOW"] = MON
        os.environ.pop("JOBSCAN_DOC_BYTES", None)
        S._BANS_CACHE.clear()

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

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

    def key(self, company, title):
        return T.sha16(T.norm_company(company) + "|" + T.norm_title(title))

    def finish_baseline(self):
        self.cli("run-start", "--mode", "manual")
        self.cli("run-finish")

    def seed(self, posts, source="linkedin_alert"):
        """Ingest postings after a finished baseline and label every passing job (bucket look)."""
        self.finish_baseline()
        self.cli("ingest", "--source", source, "--stdin", stdin=json.dumps(posts))
        conn = self.db()
        keys = [r["job_key"] for r in ST.rows(conn, "SELECT job_key FROM jobs WHERE passes=1 AND labels_json IS NULL")]
        conn.close()
        if keys:
            self.cli("apply-labels", "--stdin", stdin=json.dumps([
                {"job_key": k, "role": "TL", "level": "lead", "stack_match": 0.8, "domain_match": 0.5, "blockers": []}
                for k in keys]))
        return keys


def ad(name: str) -> str:
    for fn in os.listdir(ADS):
        if fn.startswith(name + "_"):
            with open(os.path.join(ADS, fn), encoding="utf-8") as f:
                return f.read()
    raise FileNotFoundError(name)


def split(jd: str):
    kept, dropped = S.requirement_split(jd)
    return kept, {t: why for t, why in dropped}


def starts(texts, prefix):
    return [t for t in texts if t.startswith(prefix)]


# ---------------------------------------------------------------------------------------------
# 3 · Headings and boilerplate are not requirements (stored ads)
# ---------------------------------------------------------------------------------------------

class TestExtractionStoredAds(unittest.TestCase):
    def test_acme_heading_lines_and_checklist_paragraph(self):
        kept, dropped = split(ad("acme"))
        self.assertEqual(dropped.get("Nice to have"), "section heading")
        self.assertEqual(dropped.get("Working with AI"), "heading")
        enc = starts(dropped, "At Acme, we're not about checklists")
        self.assertEqual(len(enc), 1)
        self.assertEqual(dropped[enc[0]], "encouragement to apply")
        self.assertEqual(len(kept), 14)
        for t in ("Nice to have", "Working with AI"):
            self.assertNotIn(t, kept)
        self.assertEqual(len(starts(kept, "Experience working with data science teams")), 1)
        self.assertEqual(S.requirements_from_jd(ad("acme"), 30), kept)

    def test_globex_perks_offer_lines_and_company_years(self):
        kept, dropped = split(ad("globex"))
        for t in ("The perks:", "- Hybrid work with flexible core hours",
                  "- Private health and dental insurance for the whole family"):
            self.assertIn(t, dropped)
        hist = starts(dropped, "12 years since our first release")
        self.assertEqual([dropped[h] for h in hist], ["company history, not a years requirement"])
        self.assertEqual(len(starts(kept, "7+ years building backend services")), 1)
        self.assertEqual(len(starts(kept, "B.Sc. in Computer Science")), 1)
        self.assertFalse([t for t in kept if "insurance" in t or "Hybrid" in t or "hybrid" in t])

    def test_initech_headings_benefit_list_and_impostor_paragraph(self):
        kept, dropped = split(ad("initech"))
        self.assertEqual(dropped.get("Working At Initech"), "heading")
        self.assertEqual(dropped.get("What skills do I need?"), "section heading")
        self.assertEqual([dropped[t] for t in starts(dropped, "Impostor syndrome is real")],
                         ["encouragement to apply"])
        for t in ("- Stock options for every employee", "- Flexible hours and generous paid time off"):
            self.assertIn(t, dropped)
        self.assertEqual(len(starts(kept, "4-6+ years of building web products in a SaaS company")), 1)
        self.assertEqual(len(starts(kept, "3+ years managing engineers directly")), 1)
        self.assertFalse([t for t in kept if "LunchPass" in t])

    def test_hooli_and_umbrella_section_headings(self):
        kept, dropped = split(ad("hooli"))
        self.assertEqual(dropped.get("About the Role"), "section heading")
        self.assertEqual(dropped.get("Team Ownership & People Leadership"), "heading")
        self.assertIn("Lead two to four product engineering teams that build our data pipeline", kept)
        self.assertIn("Developer Experience (DevEx)", kept)         # holds a requirement word: kept (conservative)
        kept, dropped = split(ad("umbrella"))
        self.assertEqual(dropped.get("Key Differences in Focus"), "heading")
        self.assertEqual(len(starts(kept, "Experience: 4+ years leading support, operations or reliability")), 1)

    def test_must_keep_lines(self):
        kept, dropped = split(ad("contoso"))
        self.assertIn("Query and model data using SQL, Python and dbt across our warehouse", kept)
        self.assertIn("Happy to be in the Tel Aviv office at least three days a week", kept)
        kept, dropped = split(ad("northwind"))
        self.assertIn("3+ years administering equity plans at a listed company", kept)
        self.assertIn("Hands-on use of AI assistants for equity reporting and reconciliations", kept)
        # nothing here falls to a v1.13 rule; the offer filter's region rule is v1.10's
        self.assertEqual(set(dropped.values()), {"offer or company text"})

    def test_invariants_on_every_fixture(self):
        for fn in sorted(os.listdir(ADS)):
            with open(os.path.join(ADS, fn), encoding="utf-8") as f:
                jd = f.read()
            kept, dropped = S.requirement_split(jd)
            keys = {S._req_key(t) for t in kept}
            for t, why in dropped:
                self.assertNotIn(S._req_key(t), keys, (fn, t))
                if why == "heading":            # a heading never asks for anything
                    self.assertIsNone(S._REQ_TERMS.search(t), (fn, t))
                    self.assertIsNone(S._YEARS_FIG.search(t), (fn, t))
            self.assertEqual(S.requirements_from_jd(jd, 30), kept[:30], fn)


class TestExtractionRules(unittest.TestCase):
    REQ = "Requirements:\n- 5+ years of backend development experience\n- Experience leading engineering teams\n" \
          "- Strong Node.js skills\n"

    def test_working_with_ai_is_decided_by_position(self):
        para = "We use AI tools across the company every day and we expect every engineer on the team to bring " \
               "real curiosity about them.\n"
        duties = "What you'll do:\n- Lead a team of backend engineers\n- Own delivery of the core platform\n" \
                 "- Mentor engineers through code review\n\n"
        kept, dropped = split(duties + "Working with AI\n\n" + para)
        self.assertEqual(dropped, {"Working with AI": "heading"})               # between a list and prose
        for tail in ("\nNice to have:\nWorking with AI\nKafka in production\n",
                     "\nNice to have:\n- Working with AI\n- Kafka in production\n"):
            kept, dropped = split(self.REQ + tail)
            self.assertIn("Working with AI", kept, tail)                        # an item: a requirement
            self.assertEqual(dropped, {})
        kept, dropped = split(duties + "Node.js and AWS\n\n" + para)            # a technology: never a heading
        self.assertIn("Node.js and AWS", kept)

    def test_years_need_requirement_context(self):
        kept, dropped = split("Requirements:\n- At least 5 years of experience with Node.js\n"
                              "- 5+ years of experience in Python\n"
                              "- 15+ years since starting the company, we keep growing\n"
                              "- 7 years of history in payments and still growing fast\n")
        self.assertEqual(kept, ["At least 5 years of experience with Node.js", "5+ years of experience in Python"])
        self.assertEqual(set(dropped.values()), {"company history, not a years requirement"})

    def test_eeo_encouragement_and_offer_lines(self):
        kept, dropped = split("Requirements:\n- Experience leading engineering teams\n"
                              "- Experience with health insurance claims systems\n- Hands-on with Kubernetes\n"
                              "- Hybrid, flexible work\n- Private health (and dental) insurance for the family\n"
                              "- We are an equal opportunity employer and value diversity at our company\n"
                              "- You don't have all the answers, but you know how to find them\n"
                              "- If the job sounds right but you don't tick every box, please apply anyway\n")
        self.assertEqual(dropped, {
            "Hybrid, flexible work": "offer text",
            "Private health (and dental) insurance for the family": "offer text",
            "We are an equal opportunity employer and value diversity at our company": "equal-opportunity statement",
            "If the job sounds right but you don't tick every box, please apply anyway":
                "encouragement to apply"})
        self.assertIn("Experience with health insurance claims systems", kept)   # a requirement word wins
        self.assertIn("You don't have all the answers, but you know how to find them", kept)

    def test_rejected_requirement_never_rejects_a_kept_line(self):
        jd = self.REQ + "\nNice to have\n- Kafka in production\n"
        kept, dropped = S.requirement_split(jd)
        keys = {S._req_key(t) for t in kept}
        self.assertEqual(S.rejected_requirement("Nice to have", keys, dropped), "section heading")
        self.assertIsNone(S.rejected_requirement("Strong Node.js skills", keys, dropped))
        self.assertIsNone(S.rejected_requirement("Some line this ad never had", keys, dropped))


# ---------------------------------------------------------------------------------------------
# Shared environment (core ledger, fixed clock)
# ---------------------------------------------------------------------------------------------

AD = ("About the role\nOur platform group needs a Backend Team Lead. You will own delivery and "
      "mentor a team of engineers building our core services.\n\nRequirements:\n"
      "- 5+ years of experience leading engineering teams\n"
      "- Strong experience with Node.js and Python microservices\n"
      "- Hands-on with Kubernetes in production\n"
      "- Experience with Kafka at high-scale\n\nNice to have\n"
      "- Experience with Apex triggers and approval flows\n\nWorking with AI\n\n"
      "We use AI tools across the company every day and we expect every engineer on the team to bring real "
      "curiosity about them.\n\nThe perks:\n- Two office days a week, the rest from home\n"
      "- Private health (and dental) insurance for the family\n")


def gh(n, company, title, desc=""):
    return {"source": "greenhouse", "source_key": "gh:%s:%d" % (company.lower(), n), "company": company,
            "title": title, "location": "Tel Aviv-Yafo, Israel", "workplace": "hybrid",
            "url": "https://boards.greenhouse.io/%s/jobs/%d" % (company.lower(), n), "posted_at": None,
            "li_job_id": None, "apply_url": None, "extra": {}, "description": desc}


def lab(k, stack=0.8, **kw):
    return dict({"job_key": k, "role": "TL", "level": "lead", "function": "backend", "stack_match": stack,
                 "domain_match": 0.5, "blockers": [], "title_en": None, "why": "test"}, **kw)


class Base(_JobsBase):
    def ingest(self, posts, source="linkedin_alert"):
        return self.cli("ingest", "--source", source, "--stdin", stdin=json.dumps(posts))

    def label(self, *items):
        return self.cli("apply-labels", "--stdin", stdin=json.dumps(list(items)))

    def sql(self, q, args=()):
        conn = self.db()
        try:
            conn.execute(q, args)
            conn.commit()
        finally:
            conn.close()

    def labels(self, k):
        return json.loads(self.job(k)["labels_json"])


# ---------------------------------------------------------------------------------------------
# 1 · stack_match 0 without an ad; relabel when the first ad arrives
# ---------------------------------------------------------------------------------------------

class TestRelabel(Base):
    def test_apply_labels_zeroes_stack_without_an_ad(self):
        self.finish_baseline()
        self.ingest([li(4310000001, "Noadco", "Backend Team Lead")])
        self.ingest([gh(1, "Adco", "Backend Team Lead", AD)], source="greenhouse")
        na, wa = self.key("Noadco", "Backend Team Lead"), self.key("Adco", "Backend Team Lead")
        r = self.label(lab(na), lab(wa))
        self.assertEqual((r["labeled"], r["stack_zeroed_no_ad"]), (2, 1))
        self.assertEqual((self.labels(na)["stack_match"], self.labels(na)["had_jd"]), (0.0, False))
        self.assertEqual((self.labels(wa)["stack_match"], self.labels(wa)["had_jd"]), (0.8, True))
        self.assertEqual(self.job(na)["fit0"], round(100 * 60 / 90, 2))

    def test_a_later_ad_queues_relabel_first_and_strict_check_waits(self):
        keys = self.seed([li(4430000116, "Bagelco", "Full Stack Team Leader"),
                          li(4430000108, "Monarch", "Backend Team Lead")])
        self.assertEqual(len(keys), 2)
        k = {"bagel": self.key("Bagelco", "Full Stack Team Leader"),
             "mentor": self.key("Monarch", "Backend Team Lead")}
        before = self.job(k["bagel"])
        # The same jobs turn up on the companies' boards, with their ads (alert emails carry none).
        r = self.ingest([gh(11, "Bagelco", "Full Stack Team Leader", AD), gh(12, "Monarch", "Backend Team Lead", AD)],
                        source="greenhouse")
        self.assertEqual(r["merged"], 2)
        self.ingest([li(4310000009, "Laterco", "Backend Team Lead")])        # unlabeled
        later = self.key("Laterco", "Backend Team Lead")
        mid = self.job(k["bagel"])
        self.assertEqual((mid["has_jd"], mid["relabel"]), (1, 1))
        self.assertEqual(mid["labels_json"], before["labels_json"])           # old labels stand until replaced
        self.assertEqual(mid["bucket"], before["bucket"])
        self.assertEqual(self.job(later)["relabel"], 0)                       # no labels: nothing to redo
        pl = self.cli("pending-labels")
        self.assertEqual({x["job_key"] for x in pl[:2]}, {k["bagel"], k["mentor"]})
        self.assertEqual([x["relabel"] for x in pl], [True, True, False])
        self.assertEqual(pl[2]["job_key"], later)
        self.assertTrue(pl[0]["jd_excerpt"])
        self.assertEqual(self.cli("pending-verify"), [])                      # blind labels: not checked yet
        r = self.label(lab(k["bagel"], stack=0.9))
        self.assertEqual(r["stack_zeroed_no_ad"], 0)
        after = self.job(k["bagel"])
        self.assertEqual((after["relabel"], self.labels(k["bagel"])["stack_match"],
                          self.labels(k["bagel"])["had_jd"]), (0, 0.9, True))
        self.assertEqual([x["job_key"] for x in self.cli("pending-verify")], [k["bagel"]])   # same run
        self.assertEqual([x["job_key"] for x in self.cli("pending-labels")], [k["mentor"], later])

    def test_every_ad_path_goes_through_store_jd(self):
        self.finish_baseline()
        self.ingest([li(4310000002, "Feedco", "Backend Team Lead")])
        k = self.key("Feedco", "Backend Team Lead")
        self.label(lab(k))
        again = dict(li(4310000002, "Feedco", "Backend Team Lead"), source="recruiter_email",
                     source_key="mail:m1:1", li_job_id=None, description=AD)   # a recruiter mails the ad
        self.cli("ingest", "--source", "recruiter_email", "--stdin", stdin=json.dumps([again]))
        self.assertEqual((self.job(k)["has_jd"], self.job(k)["relabel"]), (1, 1))
        conn = self.db()
        self.assertFalse(ST.queue_relabel(conn, k))                           # already queued
        self.assertTrue(ST._store_jd(conn, self.job(k), AD + "\nMore text."))  # a longer ad: no new relabel
        conn.commit()
        conn.close()
        self.label(lab(k))
        self.assertEqual(self.job(k)["relabel"], 0)
        conn = self.db()
        ST._store_jd(conn, self.job(k), AD + "\nMore text, longer again.")
        conn.commit()
        conn.close()
        self.assertEqual(self.job(k)["relabel"], 0)                           # only the FIRST ad relabels

    def test_migration_v21_is_idempotent(self):
        conn = self.db()
        self.assertIsNotNone(ST.get_meta(conn, "relabel_v21"))
        self.assertIn("relabel", {r[1] for r in conn.execute("PRAGMA table_info(jobs)")})
        stamp = ST.get_meta(conn, "relabel_v21")
        conn.close()
        self.finish_baseline()
        self.ingest([li(4310000003, "Migco", "Backend Team Lead")])
        k = self.key("Migco", "Backend Team Lead")
        self.label(lab(k))
        self.sql("UPDATE jobs SET relabel=1 WHERE job_key=?", (k,))
        conn = self.db()
        self.assertEqual(ST.get_meta(conn, "relabel_v21"), stamp)             # second connect: no-op
        conn.execute("DELETE FROM meta WHERE key='relabel_v21'")
        conn.commit()
        conn.close()
        conn = self.db()                                                      # runs again, harmlessly
        self.assertIsNotNone(ST.get_meta(conn, "relabel_v21"))
        conn.close()
        self.assertEqual(self.job(k)["relabel"], 1)


# ---------------------------------------------------------------------------------------------
# 2 · Checked before unchecked inside a bucket
# ---------------------------------------------------------------------------------------------

class TestCheckedFirst(Base):
    def test_digest_and_rows(self):
        self.finish_baseline()
        self.cli("run-start", "--mode", "manual")
        self.ingest([li(4320000001, "Checkedco", "Backend Team Lead"), li(4320000002, "Blindco", "Backend Team Lead")])
        c, b = self.key("Checkedco", "Backend Team Lead"), self.key("Blindco", "Backend Team Lead")
        self.label(lab(c), lab(b))
        conn = self.db()
        ST._store_jd(conn, self.job(c), AD)
        conn.commit()
        conn.close()
        self.label(lab(c))                                                    # relabeled from the ad
        verify = {"items": [{}] * 5, "share_confirmed": 0.4, "hard_gate_missing": False}
        self.sql("UPDATE jobs SET verify_json=? WHERE job_key=?", (json.dumps(verify), c))
        conn = self.db()
        ST.refresh_fit(conn, c)
        conn.commit()
        conn.close()
        jc, jb = self.job(c), self.job(b)
        self.assertEqual((jc["bucket"], jb["bucket"]), ("look", "look"))
        self.assertLess(jc["fit"], jb["fit"])                                 # 62 checked < 67 unchecked
        body = self.cli("digest")["body"]
        self.assertLess(body.index("Checkedco"), body.index("Blindco"))
        conn = self.db()
        rc, rb = ST.job_row(conn, jc), ST.job_row(conn, jb)
        conn.close()
        self.assertEqual((rc["checked"], rc["has_ad"], rb["checked"], rb["has_ad"]), (True, True, False, False))
        self.cli("run-finish")


# ---------------------------------------------------------------------------------------------
# 4 · reaudit: drop rejected items, zero stack without an ad, queue relabels
# ---------------------------------------------------------------------------------------------

class TestReaudit(Base):
    Q_LEAD, Q_NODE = "First team-lead title in 2016", "Java and Python services on Kubernetes"

    def legacy_check(self, k, extra):
        """Store a check as v1.12's apply-verify would have, over the new requirements plus `extra`
        lines the old extraction also handed out."""
        reqs = S.requirements_from_jd(ST.read_jd(k), 30)
        full = reqs + extra
        items = [{"req": r, "req_short": r[:40], "verdict": "absent", "quote": "", "hard_gate": False} for r in full]
        items[0].update(verdict="confirmed", quote=self.Q_LEAD)
        items[1].update(verdict="confirmed", quote=self.Q_NODE)
        res = S.audit_items(items, S.section2_norm(), S.load_capability_bans(), 12, full_reqs=full)
        v = {"items": res["items"], "share_confirmed": res["share_confirmed"],
             "hard_gate_missing": res["hard_gate_missing"], "requirements": len(res["items"]), "not_submitted": 0}
        conn = self.db()
        conn.execute("UPDATE jobs SET verify_json=?, share_confirmed=?, hard_gate_missing=0, match=?, gap=? "
                     "WHERE job_key=?", (json.dumps(v), res["share_confirmed"], res["match"], res["gap"], k))
        ST.refresh_fit(conn, k)
        conn.commit()
        conn.close()
        return reqs, v

    def checked(self, n=1, company="Auditco"):
        self.ingest([gh(n, company, "Backend Team Lead", AD)], source="greenhouse")
        k = self.key(company, "Backend Team Lead")
        self.label(lab(k, stack=1.0, domain_match=1.0))
        return k

    def test_drops_rejected_items_only_and_is_idempotent(self):
        self.finish_baseline()
        k = self.checked()
        reqs, old = self.legacy_check(k, ["Nice to have", "Working with AI", "The perks:"])
        before = self.job(k)
        dry = self.cli("reaudit", "--dry-run")
        self.assertEqual((dry["items_dropped"], dry["jobs_with_items_dropped"]), (3, 1))
        self.assertEqual(self.job(k)["verify_json"], before["verify_json"])   # a dry run writes nothing
        out = self.cli("reaudit")
        self.assertEqual(out["items_dropped"], 3)
        self.assertEqual(out["drop_reasons"], {"section heading": 1, "heading": 1, "offer or company text": 1})
        self.assertEqual(out["items_changed"], 0)                             # no verdict moved
        ch = out["changes"][0]
        self.assertGreater(ch["share_after"], ch["share_before"])
        self.assertEqual((ch["fit_after"], dry["changes"][0]["fit_after"]), (self.job(k)["fit"],) * 2)
        v = json.loads(self.job(k)["verify_json"])
        self.assertEqual([i["req"] for i in v["items"]], reqs)                # nothing added
        was = {i["req"]: i["verdict"] for i in old["items"]}
        self.assertEqual({i["req"]: i["verdict"] for i in v["items"]}, {r: was[r] for r in reqs})
        self.assertEqual([x["req"] for x in v["non_requirements"]], ["Nice to have", "Working with AI", "The perks:"])
        self.assertEqual(v["requirements"], len(reqs))
        again = self.cli("reaudit")
        self.assertEqual((again["jobs_changed"], again["items_dropped"], again["stack_zeroed"],
                          again["relabel_queued"]), (0, 0, 0, 0))

    def test_never_empties_a_check_and_never_adds(self):
        self.finish_baseline()
        whole = self.checked(1, "Wholeco")
        part = self.checked(2, "Partco")
        conn = self.db()
        heads = ["Nice to have", "Working with AI"]
        items = [{"req": h, "req_short": h, "verdict": "absent", "verdict_in": "absent", "quote": "",
                  "hard_gate": False, "heading": "", "reason": None} for h in heads]
        conn.execute("UPDATE jobs SET verify_json=? WHERE job_key=?",
                     (json.dumps({"items": items, "share_confirmed": 0.0, "hard_gate_missing": False}), whole))
        conn.commit()
        conn.close()
        reqs, _ = self.legacy_check(part, [])
        conn = self.db()
        v = json.loads(ST.one(conn, "SELECT verify_json FROM jobs WHERE job_key=?", (part,))["verify_json"])
        v["items"] = v["items"][:2]                                           # an old, shorter check
        conn.execute("UPDATE jobs SET verify_json=? WHERE job_key=?", (json.dumps(v), part))
        conn.commit()
        conn.close()
        out = self.cli("reaudit")
        self.assertEqual(out["checks_kept_whole"], [whole])
        self.assertEqual([i["req"] for i in json.loads(self.job(whole)["verify_json"])["items"]], heads)
        self.assertEqual(len(json.loads(self.job(part)["verify_json"])["items"]), 2)

    def test_zeroes_blind_stack_and_queues_relabels(self):
        self.finish_baseline()
        self.ingest([li(4330000001, "Blindco", "Backend Team Lead"), li(4330000002, "Lateco", "Backend Team Lead"),
                     li(4330000003, "Newco", "Backend Team Lead")])
        blind, late, new = (self.key(c, "Backend Team Lead") for c in ("Blindco", "Lateco", "Newco"))
        self.label(lab(blind), lab(late), lab(new))
        # as v1.12 stored them: a stack_match with no ad, and no had_jd; labeled long before the ad file's
        # real mtime (the time check reads the file system clock, not JOBSCAN_NOW)
        for k in (blind, late):
            old = dict(self.labels(k), stack_match=0.8)
            old.pop("had_jd")
            self.sql("UPDATE jobs SET labels_json=?, labeled_at='2000-01-01T00:00:00Z' WHERE job_key=?",
                     (json.dumps(old), k))
            conn = self.db()
            ST.refresh_fit(conn, k)
            conn.commit()
            conn.close()
        # Lateco's ad came after its labels, before v1.13 (so nothing queued it)
        ST.write_file(ST.jd_path(late), AD)
        self.sql("UPDATE jobs SET has_jd=1, jd_len=? WHERE job_key=?", (len(AD), late))
        # Newco: labeled (v1.13, had_jd false), then its ad came through _store_jd, which queued it
        conn = self.db()
        ST._store_jd(conn, self.job(new), AD)
        conn.commit()
        conn.close()
        fit_blind = self.job(blind)["fit"]
        dry = self.cli("reaudit", "--dry-run")
        self.assertEqual((dry["stack_zeroed"], dry["relabel_job_keys"]), (1, [late]))
        self.assertEqual(self.labels(blind)["stack_match"], 0.8)
        out = self.cli("reaudit")
        self.assertEqual((out["stack_zeroed"], out["relabel_queued"]), (1, 1))
        self.assertEqual(out["label_changes"][0]["fit_after"], dry["label_changes"][0]["fit_after"])
        self.assertEqual((self.labels(blind)["stack_match"], self.labels(blind)["had_jd"]), (0.0, False))
        self.assertLess(self.job(blind)["fit"], fit_blind)
        self.assertEqual((self.job(late)["relabel"], self.labels(late)["stack_match"]), (1, 0.8))   # labels kept
        again = self.cli("reaudit")
        self.assertEqual((again["stack_zeroed"], again["relabel_queued"]), (0, 0))


# ---------------------------------------------------------------------------------------------
# 5 · A closed job reopens only when its closure no longer holds
# ---------------------------------------------------------------------------------------------

class TestReopen(Base):
    def test_ats_closed_job_stays_closed_on_a_linkedin_sighting(self):
        self.finish_baseline()
        self.ingest([gh(5, "Reopenco", "Backend Team Lead")], source="greenhouse")
        self.ingest([li(4340000001, "Reopenco", "Backend Team Lead")])
        k = self.key("Reopenco", "Backend Team Lead")
        self.sql("UPDATE postings SET status='closed', closed_at=? WHERE source='greenhouse'", (MON,))
        self.sql("UPDATE jobs SET status='closed', closed_at=? WHERE job_key=?", (MON, k))
        self.ingest([li(4340000001, "Reopenco", "Backend Team Lead")])
        self.ingest([li(4340000002, "Reopenco", "Backend Team Lead", source="linkedin_alert")],
                    source="linkedin_alert")
        self.assertEqual(self.job(k)["status"], "closed")
        self.ingest([gh(5, "Reopenco", "Backend Team Lead")], source="greenhouse")   # the board lists it again
        self.assertEqual((self.job(k)["status"], self.job(k)["closed_at"]), ("open", None))

    def test_linkedin_only_job_reopens_and_can_close_again(self):
        self.finish_baseline()
        self.ingest([li(4340000003, "Pollos Hermanos", "Backend Team Lead")])
        k = self.key("Pollos Hermanos", "Backend Team Lead")
        self.sql("UPDATE postings SET status='closed', closed_at=? WHERE job_key=?", (MON, k))
        self.sql("UPDATE jobs SET status='closed', closed_at=? WHERE job_key=?", (MON, k))
        self.ingest([li(4340000003, "Pollos Hermanos", "Backend Team Lead")])
        self.assertEqual(self.job(k)["status"], "open")
        conn = self.db()
        self.assertTrue(ST.reopens(conn, k))
        conn.close()


# ---------------------------------------------------------------------------------------------

class TestValidatorBRequirementsStay(unittest.TestCase):
    def test_vb_offer_intro_never_takes_requirement_bullets(self):
        jd = ("We offer a hybrid work model and great perks. What you'll need:\n"
              "- 5+ years of experience in Python\n- B.Sc. in Computer Science\n")
        kept, _ = split(jd)
        self.assertEqual(kept, ["5+ years of experience in Python", "B.Sc. in Computer Science"])
        jd = ("Hybrid work, great benefits, and you'll get to:\n- Coach a squad of seven developers\n"
              "- Own the architecture of our platform\n")
        kept, _ = split(jd)
        self.assertEqual(kept, ["Coach a squad of seven developers", "Own the architecture of our platform"])
        # a real perks intro still takes its list
        kept, dropped = split("Benefits of joining us include\n- Flexible hours and paid time off\n"
                              "- Team events every quarter\n\nRequirements:\n- 5+ years of experience with Go\n")
        self.assertEqual(kept, ["5+ years of experience with Go"])
        self.assertIn("- Team events every quarter", dropped)

    def test_vb_years_of_operations_success_growth_are_requirements(self):
        kept, dropped = split("Requirements:\n- 5+ years of operations management in a SaaS company\n"
                              "- 3+ years of success selling enterprise SaaS\n- 4+ years of growth marketing\n")
        self.assertEqual(len(kept), 3, dropped)
        _, dropped = split("Acme leads in payments. With 20 years of growth, we serve 500 customers worldwide.\n\n"
                           "Requirements:\n- Python and Go services\n")
        self.assertEqual(dropped.get("With 20 years of growth, we serve 500 customers worldwide"),
                         "company history, not a years requirement")

    def test_vb_years_addressed_to_the_candidate_stay(self):
        jd = ("About you\nYou are a strong engineer. You've spent 5+ years shipping React apps to millions of "
              "users. You love clean code and mentor others.\n- Kubernetes and Terraform in production\n")
        kept, _ = split(jd)
        self.assertIn("You've spent 5+ years shipping React apps to millions of users", kept)

    def test_vb_eeo_words_in_a_requirement_line(self):
        kept, _ = split("Requirements:\n- Experience with affirmative action plans and EEO reporting\n"
                        "- Knowledge of reasonable accommodations processes\n- 5 years HR experience\n")
        self.assertEqual(len(kept), 3)

    def test_vb_first_line_under_a_qualifications_heading_stays(self):
        kept, _ = split("Requirements:\n\nFluent Hebrew and English\n\nStrong knowledge of Python and at least "
                        "3 years building backend services at scale\n")
        self.assertIn("Fluent Hebrew and English", kept)
        kept, _ = split("Nice to have:\n\nWorking with AI\n\n- Kafka Streams in production\n")
        self.assertIn("Working with AI", kept)
        # a sub-heading under a duty heading still goes
        _, dropped = split("What You'll Do:\n\nGrow the Region\n\n- Win new enterprise customers across Europe\n")
        self.assertEqual(dropped.get("Grow the Region"), "heading")

    def test_vb_languages_degrees_and_name_lists_are_never_headings(self):
        for line in ("Fluent Hebrew and English", "Kafka, Redis and Postgres", "Python or Go or Rust",
                     "Go and C++ systems work", "Master's degree preferred"):
            # "Your role:" opens a region, so coverage parses the unbulleted line (it must reach the rules)
            jd = "Your role:\n- Strong debugging in production systems\n\n%s\n\n- Experience with distributed systems\n" % line
            kept, dropped = split(jd)
            self.assertNotIn(line, dropped, line)
            self.assertIn(line, kept, line)
        _, dropped = split("Your role:\n- Strong debugging in production systems\n\nMentoring and leadership\n\n"
                           "- Act as a technical mentor for senior engineers\n")
        self.assertEqual(dropped.get("Mentoring and leadership"), "heading")


if __name__ == "__main__":
    unittest.main()
