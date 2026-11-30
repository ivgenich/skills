"""Strict-check fixes (contract v1.10): capability bans vs wording rules, alternatives, section 2's
negative tables, offer lines in job ads, and the requeue-verify / reaudit maintenance commands.

Capability cases run against the test config's capability bans (the sample's plus tests/testenv.py
TEST_BANS, all invented); the CLI flows run against a temporary STATE and the small fake ledger in
tests/fixtures/core_ledger.md.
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

FIXTURE_LEDGER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "core_ledger.md")


def _item(req, quote, verdict="confirmed", short=None, hard_gate=False):
    return {"req": req, "req_short": short or req[:40], "verdict": verdict, "quote": quote, "hard_gate": hard_gate}


# ---------------------------------------------------------------------------------------------
# 1 · Capability bans, not wording rules (F1)
# ---------------------------------------------------------------------------------------------

class TestCapabilityBans(unittest.TestCase):
    def test_profile_lists_capabilities_only(self):
        terms = {t.lower() for t in S.profile()["capability_bans"]}
        for t in ("elixir", "haskell", "unity", "unreal engine", "sap", "abap", "embedded c", "firmware",
                  "cassandra", "neo4j", "smart contracts", "computer vision", "flutter", "cobol",
                  "device drivers"):
            self.assertIn(t, terms)
        for wording in ("world-class", "best-in-class", "passionate", "fast-paced", "self-starter",
                        "results-driven", "detail-oriented", "thought leader", "game-changing"):
            self.assertNotIn(wording, terms)

    def test_wording_rules_never_decide(self):
        caps = S.load_capability_bans()
        for text in ("Build world-class, best-in-class products in a fast-paced environment",
                     "A passionate, results-driven self-starter and thought leader",
                     "Lead and mentor a team, and support them", "Run weekly planning"):
            self.assertEqual(S.capability_verdict(text, "", caps)[0], [], text)

    def test_slash_in_ci_cd_is_not_an_alternative(self):
        caps = S.load_capability_bans()
        hits, keep, alt = S.capability_verdict("Experience with Perl and CI/CD pipelines", "CI/CD pipelines", caps)
        self.assertEqual((hits, keep, alt), (["Perl"], False, False))



# ---------------------------------------------------------------------------------------------
# 2 · Section 2's negative tables are not quotable (F10)
# ---------------------------------------------------------------------------------------------

NEG_LEDGER = """# fixture

## 2. Confirmed facts

- Runs **MySQL replication end to end** with named tools.
  **Deliberately NOT taken from that table**:
  | Rejected | Why |
  |---|---|
  | **Galera Cluster** | Section 3 bans multi-master setups outright. |
  | **Vitess** | Not the sharding layer this ledger confirms. |
  **OVERRIDDEN later.** Read replicas are confirmed from a side project. Still NOT confirmed, and still
  not writable: Cassandra, Neo4j, HBase, or "sharding" as an architecture it runs.
  The broader sharding question stays open.
  | **Multi-region** | An availability-architecture claim. |
- Led the move to Vue 3 in the customer web app.

### The booking widget

| Permitted today | Banned until it actually runs |
|---|---|
| built a prototype booking widget | launched to all customers |
| load-test harness with nightly runs in CI | serving traffic in production |

Text after the table stays quotable.

## 3. Prohibitions

| Never write | Why |
|---|---|
| **Apex** | None. |
"""


class TestNegativeTables(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-neg-")
        self.path = os.path.join(self.tmp, "ledger.md")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(NEG_LEDGER)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_negative_text_is_dropped_and_positive_kept(self):
        s2 = S.section2_norm(self.path)
        for gone in ("Galera Cluster", "Vitess", "Multi-region", "Section 3 bans multi-master setups",
                     "launched to all customers", "serving traffic in production", "Still NOT confirmed",
                     "Cassandra, Neo4j, HBase"):
            self.assertNotIn(gone, s2)
        for kept in ("Runs MySQL replication end to end", "Read replicas are confirmed from a side project.",
                     "The broader sharding question stays open.", "built a prototype booking widget",
                     "load-test harness with nightly runs in CI", "Text after the table stays quotable.",
                     "Led the move to Vue 3 in the customer web app"):
            self.assertIn(kept, s2)

    def test_audit_rejects_negative_quotes(self):
        s2 = S.section2_norm(self.path)
        res = S.audit_items([_item("Customer launch", "launched to all customers"),
                             _item("Multi-master", "Galera Cluster | Section 3 bans multi-master setups outright."),
                             _item("Graph databases", "Cassandra, Neo4j, HBase"),
                             _item("Booking widget", "built a prototype booking widget")], s2, [])
        self.assertEqual([i["verdict"] for i in res["items"]], ["absent", "absent", "absent", "confirmed"])


# ---------------------------------------------------------------------------------------------
# 3 · Offer and company-blurb lines are not requirements (F4)
# ---------------------------------------------------------------------------------------------

def _long_ad(n=24):
    return "\n".join(
        ["About Acme", "Acme builds things.", "", "Why join us?",
         "- Competitive compensation package with equity and stock options",
         "- Health insurance for the whole family", "- Hybrid work from a lovely office",
         "- Perks: happy hours and team events", "- Career development and growth opportunities", "",
         "Requirements:"]
        + ["- Requirement %02d: experience with technology number %02d in production" % (i, i)
           for i in range(1, n + 1)]
        + ["- Competitive salary", "- Experience with private equity or venture capital funds",
           "", "Follow us on social media:", "- LinkedIn Life Page", "- More might come soon"])


class TestOfferLines(unittest.TestCase):
    def test_offer_lines_dropped_before_the_cut(self):
        reqs = S.requirements_from_jd(_long_ad(24))
        self.assertEqual(len(reqs), 25)                                   # 24 + the private-equity line
        self.assertIn("Requirement 24: experience with technology number 24 in production", reqs)
        self.assertIn("Requirement 21: experience with technology number 21 in production", reqs)
        self.assertIn("Experience with private equity or venture capital funds", reqs)
        for junk in ("equity and stock options", "Health insurance", "Hybrid work", "happy hours",
                     "Career development", "Competitive salary", "LinkedIn", "More might come"):
            self.assertFalse([r for r in reqs if junk.lower() in r.lower()], junk)
        self.assertEqual(S.profile()["limits"]["requirements_per_job"], 30)
        self.assertEqual(len(S.requirements_from_jd(_long_ad(40), 30)), 30)

    def test_role_headings_are_kept(self):
        ad = "About the Role:\n- Lead a team of six backend engineers\nAbout You:\n- 5+ years of Node.js experience"
        self.assertEqual(S.requirements_from_jd(ad), ["Lead a team of six backend engineers",
                                                      "5+ years of Node.js experience"])
        kept, dropped = S.drop_offer_text("Compensation and Benefits:\n- Equity\nRequirements:\n- Python in production")
        self.assertIn("- Python in production", kept)
        self.assertEqual(dropped, ["Compensation and Benefits:", "- Equity"])


# ---------------------------------------------------------------------------------------------
# 4 · requeue-verify / pending-verify / apply-verify, and reaudit (CLI, temp STATE, fake ledger)
# ---------------------------------------------------------------------------------------------

class CliEnv(unittest.TestCase):
    KEYS = ("JOBSCAN_STATE_DIR", "JOBSCAN_LEDGER", "JOBSCAN_NOW")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-strict-")
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        os.environ["JOBSCAN_STATE_DIR"] = os.path.join(self.tmp, "state")
        os.environ["JOBSCAN_LEDGER"] = os.path.join(FIX, "core_ledger.md")
        os.environ.pop("JOBSCAN_NOW", None)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *argv, stdin=None):
        return J.dispatch([str(a) for a in argv], stdin_text=stdin)

    def job(self, k):
        conn = ST.connect()
        try:
            return ST.one(conn, "SELECT * FROM jobs WHERE job_key=?", (k,))
        finally:
            conn.close()

    def checked_job(self):
        """One labeled, strictly checked job (fit0 100, share 2/5) inside a finished run."""
        self.cli("run-start", "--mode", "manual")
        self.cli("run-finish")
        self.cli("run-start", "--mode", "manual")
        with open(os.path.join(FIX, "core_postings.json"), encoding="utf-8") as f:
            post = json.load(f)[0]
        self.cli("ingest", "--source", "greenhouse", "--stdin", stdin=json.dumps([post]))
        k = T.sha16(T.norm_company(post["company"]) + "|" + T.norm_title(post["title"]))
        self.cli("apply-labels", "--stdin", stdin=json.dumps([{
            "job_key": k, "role": "TL", "level": "lead", "function": "backend", "stack_match": 1.0,
            "domain_match": 1.0, "blockers": [], "title_en": None, "why": "test"}]))
        pv = self.cli("pending-verify")
        self.assertEqual([x["job_key"] for x in pv], [k])
        self.assertFalse(pv[0]["recheck"])
        reqs = pv[0]["requirements"]
        items = [_item(reqs[0], "First team-lead title in 2016", hard_gate=True),
                 _item(reqs[1], "Java and Python services on Kubernetes")]
        j = self.cli("apply-verify", "--stdin", stdin=json.dumps([{"job_key": k, "items": items}]))["jobs"][0]
        self.assertEqual((j["share_confirmed"], j["fit"]), (0.4, 70))
        self.cli("run-finish")
        return k, reqs

    def test_requeue_keeps_old_score_until_replaced(self):
        k, reqs = self.checked_job()
        before = self.job(k)
        self.assertEqual(before["reverify"], 0)
        with self.assertRaises(J.CliError):
            self.cli("requeue-verify")
        with self.assertRaises(J.CliError):
            self.cli("requeue-verify", "--all", "--job-keys", k)
        out = self.cli("requeue-verify", "--job-keys", "%s,%s" % (k, "0" * 16))
        self.assertEqual((out["requeued"], out["eligible_for_pending_verify"]), (1, 1))
        self.assertEqual(out["skipped"], [{"job_key": "0" * 16, "reason": "unknown job_key"}])
        mid = self.job(k)
        self.assertEqual(mid["reverify"], 1)
        for col in ("verify_json", "fit", "bucket", "share_confirmed", "match", "gap"):
            self.assertEqual(mid[col], before[col], col)
        self.cli("run-start", "--mode", "manual")
        pv = self.cli("pending-verify")
        self.assertEqual([(x["job_key"], x["recheck"]) for x in pv], [(k, True)])
        self.assertEqual(self.job(k)["fit"], before["fit"])               # handing it out changes nothing
        items = [_item(r, "First team-lead title in 2016") for r in reqs[:1]] + \
                [_item(r, "Java and Python services on Kubernetes") for r in reqs[1:3]]
        j = self.cli("apply-verify", "--stdin", stdin=json.dumps([{"job_key": k, "items": items}]))["jobs"][0]
        self.assertEqual((j["share_confirmed"], j["fit"]), (0.6, 80))
        after = self.job(k)
        self.assertEqual((after["reverify"], after["fit"], after["bucket"]), (0, 80, "strong"))
        self.assertEqual(self.cli("pending-verify"), [])
        self.cli("run-finish")
        self.assertEqual(self.cli("requeue-verify", "--all")["requeued"], 1)

    def _make_pre_v110(self, k, reqs):
        """Rewrite the stored check into the pre-v1.10 shape: the second item was claimed confirmed
        and downgraded by a wording ban, so its quote was blanked and no quote_in exists; the claim
        survives only in the kept payload under runs/."""
        conn = ST.connect()
        v = json.loads(ST.one(conn, "SELECT verify_json FROM jobs WHERE job_key=?", (k,))["verify_json"])
        for it in v["items"]:
            it.pop("quote_in", None)
        it = v["items"][1]
        it.update(verdict="absent", reason="requirement names a banned term: support", quote="")
        v["share_confirmed"] = 0.2
        conn.execute("UPDATE jobs SET verify_json=?, share_confirmed=0.2 WHERE job_key=?", (json.dumps(v), k))
        ST.refresh_fit(conn, k)
        conn.commit()
        conn.close()
        ST.write_json(os.path.join(ST.run_dir("20371011-120000", "extract"), "verify-001.json"), [{
            "job_key": k, "items": [_item(reqs[0], "First team-lead title in 2016", hard_gate=True),
                                    _item(reqs[1], "Java and Python services on Kubernetes")]}])
        self.assertEqual(self.job(k)["fit"], 60)

    def test_reaudit_recovers_and_is_idempotent(self):
        k, reqs = self.checked_job()
        self._make_pre_v110(k, reqs)
        dry = self.cli("reaudit", "--dry-run")
        self.assertEqual((dry["jobs_changed"], dry["items_changed"], dry["quotes_recovered"]), (1, 1, 1))
        self.assertEqual((dry["changes"][0]["fit_before"], dry["changes"][0]["fit_after"]), (60, 70))
        self.assertEqual(self.job(k)["fit"], 60)                          # a dry run writes nothing
        out = self.cli("reaudit")
        self.assertEqual((out["jobs_checked"], out["jobs_changed"], out["jobs_rescored"]), (1, 1, 1))
        ch = out["changes"][0]
        self.assertEqual((ch["share_before"], ch["share_after"], ch["fit_after"], ch["bucket_after"]),
                         (0.2, 0.4, 70, "look"))
        self.assertEqual(ch["items"][0]["after"], "confirmed")
        job = self.job(k)
        v = json.loads(job["verify_json"])
        self.assertEqual(len(v["items"]), 5)                              # the requirement set is unchanged
        self.assertEqual([i["req"] for i in v["items"]], [T.ws_norm(r) for r in reqs])
        self.assertEqual(v["items"][1]["quote_in"], "Java and Python services on Kubernetes")
        self.assertEqual((job["fit"], job["share_confirmed"]), (70, 0.4))
        again = self.cli("reaudit")
        self.assertEqual((again["jobs_changed"], again["items_changed"]), (0, 0))
        self.assertEqual(self.job(k)["verify_json"], job["verify_json"])

    def test_reaudit_applies_current_bans_to_stored_items(self):
        k, reqs = self.checked_job()
        conn = ST.connect()
        v = json.loads(ST.one(conn, "SELECT verify_json FROM jobs WHERE job_key=?", (k,))["verify_json"])
        # a confirmed item whose requirement names a capability ban now (as if the list had grown)
        v["items"][1]["req"] = "Strong experience with Node.js and Python microservices and Haskell"
        conn.execute("UPDATE jobs SET verify_json=? WHERE job_key=?", (json.dumps(v), k))
        conn.commit()
        conn.close()
        out = self.cli("reaudit")
        self.assertEqual(out["changes"][0]["items"][0]["after"], "absent")
        self.assertIn("Haskell", out["changes"][0]["items"][0]["reason"])
        self.assertEqual(self.job(k)["share_confirmed"], 0.2)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------------------------
# v1.10.1 · Validator findings: scoped alternatives, ad text only, open5 kept, new capability terms
# ---------------------------------------------------------------------------------------------

class TestScopedAlternatives(unittest.TestCase):
    """Only the list the banned term itself belongs to can rescue it."""
    Q_NODE = "Java and Python services on Kubernetes"
    Q_AWS = "Platform: GCP, Docker, Kubernetes, PostgreSQL, Redis, Kafka"

    @classmethod
    def setUpClass(cls):
        cls.caps = S.load_capability_bans()

    def keep(self, req, quote):
        return S.capability_verdict(req, quote, self.caps)[1]

    def test_an_or_elsewhere_never_rescues(self):
        for req, quote in (
                ("Strong proficiency in Haskell; familiarity with Docker or Kubernetes is a plus", "on Kubernetes"),
                ("Expert in Apex and SAP, building REST APIs or GraphQL services", "REST APIs"),
                ("Deep Cassandra experience, plus Node.js or Python", self.Q_NODE),
                ("Experience with Elixir and microservices, e.g. Kubernetes", "Kubernetes"),
                ("Strong proficiency in Apex and ABAP, plus experience with Node.js or Python", self.Q_NODE),
                ("Experience with SAP or ABAP", self.Q_NODE),
                ("Experience with Elixir or Erlang", self.Q_NODE),
                ("Experience with Cassandra, PostgreSQL", self.Q_AWS),
                ("Good command of languages such as Python, Haskell, etc",
                 "11+ years building production software")):
            self.assertFalse(self.keep(req, quote), req)

    def test_a_real_alternative_list_rescues(self):
        for req, quote in (
                ("Experience with PostgreSQL, Cassandra or Neo4j", self.Q_AWS),
                ("PostgreSQL, Cassandra or Neo4j experience", self.Q_AWS),
                ("Experience with databases (PostgreSQL, Cassandra, Neo4j) and Kubernetes", self.Q_AWS),
                ("PostgreSQL/Neo4j/Cassandra experience", self.Q_AWS),
                ("Python / Apex / Java / Grails or any other OO language", "Backend: Java, Python, REST services"),
                ("Good command of languages such as Python, Haskell, etc", "Backend: Java, Python"),
                ("Node, Cassandra or Postgres, Kubernetes, AWS", self.Q_AWS)):        # Postgres ~ PostgreSQL
            self.assertTrue(self.keep(req, quote), req)
        self.assertFalse(self.keep("Experience with PostgreSQL, Cassandra or Neo4j", self.Q_NODE))

    def test_new_capability_terms_and_false_hits(self):
        self.assertFalse(self.keep("Hands-on experience with Flutter or Dart", "no Flutter, no Dart"))
        self.assertFalse(self.keep("Write PostgreSQL queries and smart contracts", "PostgreSQL"))
        self.assertFalse(self.keep("Owning computer vision models and automated test suites", self.Q_AWS))
        self.assertFalse(self.keep("Experience with Magento and Shopify", self.Q_AWS))
        self.assertTrue(self.keep("Experience with Docker and Kubernetes", self.Q_AWS))

    def test_go_the_language_is_not_go_to_market(self):
        # scoring.py's own rule for a ban spelled "Go" (a one-term list, not a profile's).
        caps = S.load_capability_bans({"capability_bans": ["Go"]})
        self.assertTrue(S.capability_verdict("Go-to-market experience with B2B products", "anything at all", caps)[1])
        self.assertTrue(S.capability_verdict("Own the go-live of each release", "anything at all", caps)[1])
        self.assertFalse(S.capability_verdict("Write backend services in Go", "x", caps)[1])


class TestAuditKeepsClaimsHonest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.caps = S.load_capability_bans()
        cls.s2 = S.section2_norm(FIXTURE_LEDGER)

    def test_req_short_cannot_inject_alternatives(self):
        r = S.audit_items([_item("Strong proficiency in Haskell", "Java and Python services on Kubernetes",
                                 short="Haskell or Python"),
                           _item("Experience with Apex backends", "Java and Python services on Kubernetes",
                                 short="Apex or Node.js")], self.s2, self.caps)
        self.assertEqual([i["verdict"] for i in r["items"]], ["absent", "absent"])

    def test_open5_and_absent_claims_keep_their_verdict(self):
        r = S.audit_items([_item("Experience with SAP/ABAP", "", verdict="open5"),
                           _item("Neo4j or Cassandra experience", "", verdict="absent")], self.s2 or "x", self.caps)
        self.assertEqual([i["verdict"] for i in r["items"]], ["open5", "absent"])
        self.assertTrue(all("capability the user lacks" in (i["reason"] or "") for i in r["items"]))


class TestOfferLinesKeepRequirements(unittest.TestCase):
    def test_requirement_lines_that_mention_benefits_or_equity_stay(self):
        jd = ("About Acme\nAcme makes software for payroll teams.\nWe are hiring a Team Lead to own the payroll engine.\n"
              "Requirements:\n- Deep payroll knowledge, including pay runs, benefits, deductions\n"
              "- 3+ years of hands-on work with equity plans\n"
              "What we offer:\n- Competitive salary and equity\n- Health insurance\n")
        kept, dropped = S.drop_offer_text(jd)
        self.assertIn("3+ years of hands-on work with equity plans", kept)
        self.assertIn("payroll knowledge, including pay runs, benefits", kept)
        self.assertIn("We are hiring a Team Lead to own the payroll engine.", kept)
        self.assertIn("- Competitive salary and equity", dropped)
        self.assertIn("Acme makes software for payroll teams.", dropped)


class TestOptionalAndQualifiers(unittest.TestCase):
    """A banned term in an optional part ("... is a plus") does not block; "(required)" is a qualifier."""
    Q = "Designs and runs Java and Python services on Kubernetes, backed by PostgreSQL and Redis"

    @classmethod
    def setUpClass(cls):
        cls.caps = S.load_capability_bans()

    def keep(self, req):
        return S.capability_verdict(req, self.Q, self.caps)[1]

    def test_optional_part_does_not_block(self):
        self.assertTrue(self.keep("Hands-on backend work in Python (required); Elixir experience is a plus"))
        self.assertTrue(self.keep("Experience with Python, Haskell is an advantage"))
        self.assertTrue(self.keep("Build and run server code using Python (required) and/or Erlang"))

    def test_required_part_still_blocks(self):
        self.assertFalse(self.keep("Experience with Haskell"))
        self.assertFalse(self.keep("Strong Haskell skills; Python is a plus"))
        self.assertFalse(self.keep("Experience with Elixir and Python, Haskell is an advantage"))


class TestFalseHitsInAdWording(unittest.TestCase):
    Q_DB = "Designs and runs Java and Python services on Kubernetes, backed by PostgreSQL and Redis"

    @classmethod
    def setUpClass(cls):
        cls.caps = S.load_capability_bans()

    def test_a_multi_word_ban_needs_the_whole_phrase(self):
        hit, keep, _ = S.capability_verdict("Negotiate vendor contracts and make smart pricing calls",
                                            "anything", self.caps)
        self.assertEqual((hit, keep), ([], True))
        self.assertFalse(S.capability_verdict("Write and audit smart contracts on a public chain", "x", self.caps)[1])

    def test_hebrew_or_offers_alternatives(self):
        req = "דרישה: היכרות עם אחד ממסדי הנתונים PostgreSQL, Neo4j, Cassandra, Redis או Elasticsearch"
        self.assertTrue(S.capability_verdict(req, self.Q_DB, self.caps)[1])
        self.assertFalse(S.capability_verdict("ניסיון עם Cassandra", self.Q_DB, self.caps)[1])


class TestPreferablyIsOptional(unittest.TestCase):
    def test_preferably_marks_its_part_optional(self):
        caps = S.load_capability_bans()
        q = "Runs AWS infrastructure end to end"
        self.assertTrue(S.capability_verdict("Experience with graph databases (preferably Neo4j)", q, caps)[1])
        self.assertFalse(S.capability_verdict("Strong Apex skills, preferably with SAP", q, caps)[1])


class TestAliasesAndBrackets(unittest.TestCase):
    def test_amazon_web_services_is_aws_and_preferred_is_optional(self):
        caps = S.load_capability_bans()
        self.assertTrue(S.capability_verdict(
            "Knowledge of platforms such as Amazon Web Services / SAP / Unreal Engine",
            "Runs AWS infrastructure end to end", caps)[1])
        self.assertTrue(S.capability_verdict(
            "6+ years writing server software (experience with [Java/Haskell/Python/Node.js] preferred)",
            "Designs and runs Java and Python services", caps)[1])
        self.assertFalse(S.capability_verdict("5+ years of backend development in Haskell",
                                              "Designs and runs Java and Python services", caps)[1])


class TestCompanyHiringAndOneOf(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.caps = S.load_capability_bans()

    def test_were_recruiting_is_not_a_recruiting_duty(self):
        # scoring.py's own rule for a recruiting ban (a one-term list, not a profile's).
        caps = S.load_capability_bans({"capability_bans": ["recruiting"]})
        hit, keep, _ = S.capability_verdict("We're recruiting a Payments Team Lead to grow the group", "x", caps)
        self.assertEqual((hit, keep), ([], True))
        self.assertTrue(S.capability_verdict("Experience in mentoring new recruits and interns", "x", caps)[1])
        self.assertFalse(S.capability_verdict("Own structure, mentorship, recruiting and delivery", "x", caps)[1])

    def test_one_or_more_of_the_following_offers_alternatives(self):
        req = ("You bring hands-on work in one or more of the following areas: ranking quality, "
               "recommendation models, prompt engineering, computer vision")
        q = "Data: Elasticsearch relevance tuning, prompt engineering, recommendation models"
        self.assertTrue(S.capability_verdict(req, q, self.caps)[1])
        self.assertFalse(S.capability_verdict("Experience with recommendation models, prompt engineering, computer vision",
                                              q, self.caps)[1])
