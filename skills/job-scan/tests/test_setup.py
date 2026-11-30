import testenv  # noqa: F401  (throwaway config and state before any script module loads)
"""Guided setup: setup-show, setup-init, setup-apply, title-check, board-probe (scripts/jsetup.py),
and the guard proof that every new subcommand is denied during a run and free outside one.

Every test gets its own empty config directory and state directory; nothing touches a real
profile. No network: board-probe runs against an in-memory `feeds` module.

    python3 tests/run_tests.py setup
"""

import datetime as dt
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
FIX = os.path.join(HERE, "fixtures")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jobscan as J  # noqa: E402
import jsconf  # noqa: E402
import jsetup as JSET  # noqa: E402
import textnorm as T  # noqa: E402

RECIPIENT = "dana.setup@inbox.test"
GUARD = os.path.join(SCRIPTS, "guard.py")
JOBSCAN = os.path.join(SCRIPTS, "jobscan.py")
CMD = 'python3 "%s"' % JOBSCAN
SID = "5e7a1c2b-0d4f-4c6a-9b8e-112233445566"


class SetupEnv(unittest.TestCase):
    """An empty config directory and state directory per test (environment restored after)."""

    KEYS = ("JOBSCAN_CONFIG_DIR", "JOBSCAN_STATE_DIR", "JOBSCAN_LEDGER", "JOBSCAN_CVS", "JOBSCAN_NOW")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-setup-")
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        self.cfg = os.path.join(self.tmp, "config")
        self.state = os.path.join(self.tmp, "state")
        os.environ["JOBSCAN_CONFIG_DIR"] = self.cfg
        os.environ["JOBSCAN_STATE_DIR"] = self.state
        for k in ("JOBSCAN_LEDGER", "JOBSCAN_CVS", "JOBSCAN_NOW"):
            os.environ.pop(k, None)
        JSET.clear_caches()

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        JSET.clear_caches()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *argv, stdin=None):
        return J.dispatch([str(a) for a in argv], stdin_text=stdin)

    def apply(self, obj):
        return self.cli("setup-apply", "--stdin", stdin=json.dumps(obj))

    def refused(self, obj, contains):
        with self.assertRaises(J.CliError) as cm:
            self.apply(obj)
        self.assertIn(contains, str(cm.exception))

    def read(self, name):
        with open(os.path.join(self.cfg, name), encoding="utf-8") as fh:
            return json.load(fh)

    def digest(self):
        out = {}
        for root, _, files in os.walk(self.cfg):
            for f in files:
                p = os.path.join(root, f)
                with open(p, "rb") as fh:
                    out[os.path.relpath(p, self.cfg)] = hashlib.sha256(fh.read()).hexdigest()
        return out

    def mode(self, path):
        return stat.S_IMODE(os.stat(path).st_mode)

    def full_setup(self, recipient=True):
        self.cli("setup-init")
        if recipient:
            self.apply({"recipient": RECIPIENT})
        self.apply({"region": {"preset": "united-states"}, "cities": {"core": ["Austin"], "edge": ["Georgetown"]}})
        self.apply({"tz": "America/Chicago", "work_week": ["mon", "tue", "wed", "thu", "fri"],
                    "schedule_time": "07:30"})
        self.apply({"families": ["em", "tl"], "seniority": ["manager", "lead"]})
        self.apply({"exclude_sender_domains": ["acme-robotics.example"]})
        self.apply({"watchlist_add": []})


class TestShowAndInit(SetupEnv):
    def test_show_reads_only(self):
        out = self.cli("setup-show")
        self.assertFalse(out["exists"])
        self.assertEqual(out["missing"], list(JSET.GROUPS))
        self.assertIsNone(out["recipient"])
        self.assertFalse(os.path.exists(self.cfg), "setup-show must not create the config directory")

    def test_init_twice_creates_then_keeps_and_never_writes_a_ledger(self):
        first = self.cli("setup-init")
        self.assertEqual(sorted(f for f in first["created"] if f.endswith(".json") and "/" not in f),
                         ["applied_seed.json", "profile.json", "titles.json", "watchlist.json"])
        before = self.digest()
        second = self.cli("setup-init")
        self.assertEqual(second["created"], [])
        self.assertEqual(sorted(second["kept"]), ["applied_seed.json", "profile.json", "titles.json",
                                                  "watchlist.json"])
        self.assertEqual(self.digest(), before)
        for name in ("ledger.md", "locations.json"):
            self.assertFalse(os.path.exists(os.path.join(self.cfg, name)), name)
        self.assertEqual(self.mode(self.cfg), 0o700)

    def test_the_skeleton_holds_none_of_the_sample_candidate(self):
        self.cli("setup-init")
        p = self.read("profile.json")
        self.assertEqual((p["recipient"], p["name"], p["capability_bans"]), ("", "", []))
        self.assertEqual(p["mail"]["exclude_sender_domains"], ["medium.com"])
        self.assertNotIn("tz", p)
        self.assertEqual(self.read("watchlist.json")["boards"], [])
        self.assertEqual(self.read("titles.json")["company"]["aliases"], {})
        self.assertEqual(self.read("applied_seed.json")["companies"], [])
        sample = json.dumps(self.read("profile.json"))
        self.assertNotIn("Dana", sample)
        self.assertNotIn(jsconf.sample_recipient(), sample)

    def test_the_default_cv_folder_is_private_and_git_ignored(self):
        self.cli("setup-init")
        cvs = os.path.join(self.cfg, "cvs")
        self.assertEqual(self.mode(cvs), 0o700)
        with open(os.path.join(cvs, ".gitignore")) as fh:
            self.assertEqual(fh.read(), "*\n")

    def test_refuses_the_shipped_sample_as_config(self):
        os.environ["JOBSCAN_CONFIG_DIR"] = jsconf.EXAMPLE_CONFIG_DIR
        for argv in (("setup-init",), ("setup-apply", "--stdin")):
            with self.assertRaises(J.CliError) as cm:
                self.cli(*argv, stdin=json.dumps({"tz": "UTC"}))
            self.assertIn("config.example", str(cm.exception))

    def test_apply_before_init_says_so(self):
        self.refused({"tz": "UTC"}, "setup-init")


class TestInitAfterCvTailor(SetupEnv):
    def test_init_with_only_a_cv_dir_profile_still_asks_titles(self):
        os.makedirs(self.cfg)
        with open(os.path.join(self.cfg, "profile.json"), "w", encoding="utf-8") as fh:
            json.dump({"cv_dir": os.path.join(self.tmp, "My CVs")}, fh)
        out = self.cli("setup-init")
        self.assertIn("setup/progress.json", out["created"])
        self.assertIn("titles", out["missing"])
        self.assertIn("titles", self.cli("setup-show")["missing"])

    def test_init_fills_a_cv_dir_only_profile_so_runs_do_not_crash(self):
        os.makedirs(self.cfg)
        cvs = os.path.join(self.tmp, "My CVs")
        with open(os.path.join(self.cfg, "profile.json"), "w", encoding="utf-8") as fh:
            json.dump({"cv_dir": cvs, "recipient": "kept.value@sandbox.invalid"}, fh)
        self.cli("setup-init")
        p = self.read("profile.json")
        self.assertEqual(p["cv_dir"], cvs)                                  # the user's value kept
        self.assertEqual(p["recipient"], "kept.value@sandbox.invalid")      # never overwritten
        self.assertIsInstance(p.get("lifecycle"), dict)                     # run-start indexes these
        self.assertIsInstance(p.get("limits"), dict)
        before = self.digest()
        self.cli("setup-init")                                              # idempotent
        self.assertEqual(self.digest(), before)

    def test_init_on_a_hand_made_config_does_not_reask_answered_groups(self):
        self.cli("setup-init")
        self.apply({"tz": "America/Chicago", "work_week": ["mon", "tue"]})
        os.remove(os.path.join(self.cfg, "setup", "progress.json"))   # as if written by hand
        out = self.cli("setup-init")
        self.assertIn("setup/progress.json", out["created"])
        self.assertNotIn("schedule", out["missing"])
        self.assertNotIn("titles", out["missing"])


class TestRecipient(SetupEnv):
    def setUp(self):
        super().setUp()
        self.cli("setup-init")

    def test_rejects_the_sample_and_non_addresses(self):
        self.refused({"recipient": jsconf.sample_recipient()}, "sample")
        for bad in ("not an email", "a@b", "two@example.org three@example.org", "", 7):
            with self.assertRaises(J.CliError, msg=repr(bad)):
                self.apply({"recipient": bad})
        self.assertEqual(self.read("profile.json")["recipient"], "")

    def test_rejects_placeholder_addresses(self):
        for bad in ("you@example.com", "dana@example.org", "dana@example.net", "name@domain.com",
                    "your.name@acme.io"):
            self.refused({"recipient": bad}, "placeholder")
        self.assertEqual(self.read("profile.json")["recipient"], "")
        self.assertIn("recipient", self.cli("setup-show")["missing"])

    def test_the_typed_address_is_written_and_echoed(self):
        out = self.apply({"recipient": "  " + RECIPIENT + " "})
        self.assertEqual(out["echo"], {"recipient": RECIPIENT})
        self.assertEqual(self.read("profile.json")["recipient"], RECIPIENT)
        self.assertNotIn("recipient", self.cli("setup-show")["missing"])

    def test_no_other_answer_ever_writes_a_recipient(self):
        self.full_setup(recipient=False)
        self.apply({"name": "Dana Example", "capability_bans": ["Elixir"], "cv_dir": "cvs"})
        self.assertEqual(self.read("profile.json")["recipient"], "")
        self.assertEqual(self.cli("setup-show")["missing"], ["recipient", "ledger"])


class TestApply(SetupEnv):
    def setUp(self):
        super().setUp()
        self.cli("setup-init")

    def test_rejects_bad_values_and_unknown_keys(self):
        self.refused({"tz": "Mars/Base"}, "time zone")
        self.refused({"work_week": []}, "work_week")
        self.refused({"work_week": ["mon", "funday"]}, "funday")
        self.refused({"schedule_time": "7:30pm"}, "HH:MM")
        self.refused({"families": ["cto"]}, "families")
        self.refused({"surprise": 1}, "unknown key(s) surprise")
        self.refused({"watchlist_add": [{"company": "X", "ats": "myspace", "slug": "x"}]}, "ats must be")
        self.refused({"watchlist_add": [{"company": "V", "ats": "comeet", "slug": "v"}]}, "uid and token")
        self.refused({"watchlist_add": [{"company": "W", "ats": "workday", "slug": "w"}]}, "<tenant>/<wdN>/<site>")
        self.refused({"cities": {"core": ["Austin"]}}, "region first")
        self.refused({"exclude_sender_domains": ["not a domain"]}, "mail domain")
        self.assertEqual(self.cli("setup-show")["missing"], list(JSET.GROUPS))

    def test_a_refused_payload_writes_nothing(self):
        before = self.digest()
        self.refused({"tz": "America/Chicago", "work_week": ["mon"], "recipient": "nope"}, "recipient")
        self.assertEqual(self.digest(), before)

    def test_reapplying_the_same_answers_changes_nothing(self):
        self.full_setup()
        answers = [{"recipient": RECIPIENT},
                   {"region": {"preset": "united-states"}, "cities": {"core": ["Austin"], "edge": ["Georgetown"]}},
                   {"tz": "America/Chicago", "work_week": ["mon", "tue", "wed", "thu", "fri"],
                    "schedule_time": "07:30"},
                   {"families": ["em", "tl"], "seniority": ["manager", "lead"]},
                   {"exclude_sender_domains": ["acme-robotics.example"]}, {"watchlist_add": []}]
        before = self.digest()
        for a in answers:
            self.assertEqual(self.apply(a)["changed"], [], a)
        self.assertEqual(self.digest(), before)

    def test_writes_are_atomic_files_with_a_backup(self):
        self.apply({"tz": "America/Chicago"})
        self.apply({"tz": "America/Denver"})
        with open(os.path.join(self.cfg, "profile.json.bak"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["tz"], "America/Chicago")
        self.assertEqual(self.mode(os.path.join(self.cfg, "profile.json")), 0o600)
        self.assertEqual([f for f in os.listdir(self.cfg) if f.startswith(".tmp-")], [])

    def test_work_week_takes_day_names_and_keeps_the_first_day(self):
        self.apply({"work_week": ["Sunday", "mon", "TUE", "wed", "thu", "mon"]})
        self.assertEqual(self.read("profile.json")["work_week"], ["sun", "mon", "tue", "wed", "thu"])

    def test_families_and_seniority_set_weights_honestly(self):
        out = self.apply({"families": ["em"], "seniority": ["manager", "director"]})
        w = self.read("profile.json")["weights"]
        self.assertEqual(w["role"], dict(w["role"], EM=40, TL=0, AI=0, ARCH=0, IC=0))
        self.assertEqual(w["level"], {"director": 15, "manager": 15, "lead": 0, "principal": 0, "staff": 0,
                                      "senior": 0})
        self.assertTrue(any("not excluded" in n for n in out["notes"]))
        self.assertEqual(self.cli("setup-show")["families"], ["em"])

    def test_added_title_patterns_are_literal_and_title_check_sees_them(self):
        before = self.cli("title-check", "--title", "Head of Delivery")["titles"][0]
        self.assertNotEqual(before["family"], "em")
        self.apply({"add_title_patterns": {"em": ["Head of  Delivery", "lead (c++)"]}})
        fam = next(f for f in self.read("titles.json")["families"] if f["family"] == "em")
        self.assertIn(r"(?<!\w)head of delivery(?!\w)", fam["patterns"])
        self.assertIn(r"(?<!\w)lead \(c\+\+\)(?!\w)", fam["patterns"])
        JSET.clear_caches()
        r = self.cli("title-check", "--title", "Head of Delivery", "--title", "Product Manager")["titles"]
        self.assertEqual(r[0]["family"], "em")
        self.assertEqual((r[1]["family"], r[1]["passes"]), ("excluded", False))

    def test_watchlist_add_dedupes_by_board(self):
        b = {"company": "Examplecorp", "ats": "greenhouse", "slug": "examplecorp"}
        self.apply({"watchlist_add": [b, b]})
        self.assertEqual(self.apply({"watchlist_add": [b]})["changed"], [])
        boards = self.read("watchlist.json")["boards"]
        self.assertEqual([(x["company"], x["ats"], x["slug"]) for x in boards],
                         [("Examplecorp", "greenhouse", "examplecorp")])

    def test_capability_bans_only_grow_from_confirmed_answers(self):
        self.full_setup()
        self.assertEqual(self.read("profile.json")["capability_bans"], [])
        self.apply({"capability_bans": ["Elixir", "Erlang"]})
        self.apply({"capability_bans": ["Erlang", "Haskell"]})
        self.assertEqual(self.read("profile.json")["capability_bans"], ["Elixir", "Erlang", "Haskell"])

    def test_us_preset_starts_without_the_sample_commute(self):
        out = self.apply({"region": {"preset": "united-states"}})
        loc = self.read("locations.json")
        self.assertEqual(loc["region"]["name"], "United States")
        self.assertEqual((loc["core"], loc["edge"], loc["out"]), ([], [], []))
        self.assertTrue(any("no commute tiers" in n for n in out["notes"]))
        self.apply({"cities": {"core": ["Denver", {"city": "Boulder", "aliases": ["Boulder, CO"]}]}})
        loc = self.read("locations.json")
        self.assertEqual(loc["core"], [{"city": "Denver", "aliases": []},
                                       {"city": "Boulder", "aliases": ["boulder, co"]}])
        JSET.clear_caches()
        self.assertEqual(T.region()["name"], "United States")

    def test_reanswering_the_same_region_keeps_the_commute_cities(self):
        self.apply({"region": {"preset": "united-states"},
                    "cities": {"core": ["Austin", "Round Rock"], "edge": ["San Marcos"], "out": ["Waco"]}})
        before = self.read("locations.json")
        out = self.apply({"region": {"preset": "united-states"}})
        self.assertEqual(out["changed"], [])
        self.assertFalse(any("no commute tiers" in n for n in out["notes"]))
        self.assertEqual(self.read("locations.json"), before)
        tiers = self.cli("setup-show")["tiers"]
        self.assertEqual(tiers, {"core": ["Austin", "Round Rock"], "edge": ["San Marcos"], "out": ["Waco"]})
        # A custom region described again with new mail domains keeps its tiers too.
        spec = {"preset": "custom", "name": "Germany", "country_code": "DE", "country_names": ["Germany"]}
        self.apply({"region": spec, "cities": {"core": ["Berlin"]}})
        self.apply({"region": dict(spec, board_mail_domains=["stepstone.de"])})
        loc = self.read("locations.json")
        self.assertEqual([c["city"] for c in loc["core"]], ["Berlin"])
        self.assertEqual(loc["region"]["board_mail_domains"], ["stepstone.de"])
        # A different region starts its tiers afresh.
        self.apply({"region": {"preset": "united-states"}})
        self.assertEqual(self.read("locations.json")["core"], [])

    def test_custom_region(self):
        self.apply({"region": {"preset": "custom", "name": "Germany", "country_code": "de",
                               "country_names": ["Germany", "Deutschland"], "board_mail_domains": ["stepstone.de"]},
                    "cities": {"core": ["Berlin"]}})
        loc = self.read("locations.json")
        self.assertEqual(loc["region"]["countries"], ["DE", "Germany", "Deutschland"])
        self.assertNotIn("germany", loc["abroad_markers"])
        JSET.clear_caches()
        self.assertEqual(T.location_tier("Berlin, Germany")["tier"], "core")
        self.assertEqual(T.region()["name"], "Germany")

    def test_config_ok_only_after_recipient_region_and_ledger(self):
        self.full_setup(recipient=False)
        self.assertFalse(self.cli("status")["config"]["ok"])
        self.apply({"recipient": RECIPIENT})
        err = self.cli("status")["config"]["error"]
        self.assertIn("no ledger", err)
        self.assertIn("the default place", err)          # no ledger_path set: never blame that key
        self.assertNotIn("ledger_path", err)
        shutil.copy(os.path.join(FIX, "setup_ledger.md"), os.path.join(self.cfg, "ledger.md"))
        out = self.apply({"recipient": RECIPIENT})
        self.assertEqual(out["changed"], [])
        self.assertTrue(out["config"]["ok"], out["config"])
        self.assertEqual(out["missing"], [])


class TestIsraelPreset(SetupEnv):
    def setUp(self):
        super().setUp()
        self.cli("setup-init")

    def test_preset_through_setup_apply(self):
        self.apply({"region": {"preset": "israel"}})
        p, t = self.read("profile.json"), self.read("titles.json")
        self.assertEqual((p["tz"], p["work_week"]), ("Asia/Jerusalem", ["sun", "mon", "tue", "wed", "thu"]))
        self.assertIn("israel", t["company"]["trailing_words"])
        self.assertIn("ethosia", t["company"]["agencies"])
        self.assertIn("schedule", self.cli("setup-show")["missing"])   # still to confirm with the user
        self.assertEqual(self.apply({"region": {"preset": "israel"}})["changed"], [])

    def test_preset_equals_the_documented_merge(self):
        apply_ref = getattr(testenv, "apply_israel_preset", None)
        if apply_ref is None:
            self.skipTest("tests/testenv.py has no apply_israel_preset")
        ref = os.path.join(self.tmp, "ref")
        shutil.copytree(self.cfg, ref)
        apply_ref(ref)
        self.apply({"region": {"preset": "israel"}})
        for name in ("profile.json", "titles.json", "locations.json"):
            with open(os.path.join(ref, name), encoding="utf-8") as fh:
                self.assertEqual(self.read(name), json.load(fh), name)

    def test_apply_preset_function_matches_setup_apply(self):
        ref = os.path.join(self.tmp, "ref")
        shutil.copytree(self.cfg, ref)
        JSET.apply_preset(ref)
        self.apply({"region": {"preset": "israel"}})
        for name in ("profile.json", "titles.json", "locations.json"):
            with open(os.path.join(ref, name), encoding="utf-8") as fh:
                self.assertEqual(self.read(name), json.load(fh), name)

    def test_an_answered_schedule_survives_the_preset(self):
        self.apply({"tz": "Europe/London", "work_week": ["mon", "tue"]})
        out = self.apply({"region": {"preset": "israel"}})
        p = self.read("profile.json")
        self.assertEqual((p["tz"], p["work_week"]), ("Europe/London", ["mon", "tue"]))
        self.assertTrue(any("kept your time zone" in n for n in out["notes"]))


class FakeFeeds:
    """board-probe's only network call is feeds.fetch_all; this one answers for one Greenhouse board."""

    def __init__(self, live):
        self.live, self.calls = live, []
        self.mod = types.ModuleType("feeds")
        self.mod.BOARD_DEFAULTS = {"company": "", "ats": "", "slug": "", "uid": None, "token": None,
                                   "eu": False, "domain": "", "verified": "", "note": ""}
        self.mod.fetch_all = self.fetch_all

    def fetch_all(self, boards, timeout=20, want_detail=None):
        self.calls.append([dict(b) for b in boards])
        posts, health = [], {}
        for b in boards:
            if (b["ats"], b["slug"]) in self.live:
                posts.append({"source_key": "gh:%s:1" % b["slug"], "title": "Engineering Manager"})
                health[b["company"]] = {"ok": True, "total": 3, "count": 2}
            else:
                health[b["company"]] = {"ok": False, "total": 0, "count": 0}
        return posts, health


class TestTitleCheckAndBoardProbe(SetupEnv):
    def setUp(self):
        super().setUp()
        self.full_setup()
        self._feeds = sys.modules.get("feeds")

    def tearDown(self):
        if self._feeds is None:
            sys.modules.pop("feeds", None)
        else:
            sys.modules["feeds"] = self._feeds
        super().tearDown()

    def test_title_check_reports_family_and_points(self):
        r = self.cli("title-check", "--title", "Engineering Manager", "--title", "Senior Software Engineer")
        em, ic = r["titles"]
        self.assertEqual((em["family"], em["role"], em["role_points"], em["passes"]), ("em", "EM", 40, True))
        self.assertEqual((ic["family"], ic["role_points"]), ("senior_ic", 0))

    def test_board_probe_suggests_and_writes_nothing(self):
        fake = FakeFeeds({("greenhouse", "examplecorp")})
        sys.modules["feeds"] = fake.mod
        before = self.digest()
        r = self.cli("board-probe", "--company", "Examplecorp", "--company", "Nowhere Labs")
        self.assertEqual(self.digest(), before)
        found = {c["company"]: c["found"] for c in r["companies"]}
        self.assertEqual(found["Examplecorp"], [{"ats": "greenhouse", "slug": "examplecorp", "jobs": 3,
                                                 "in_region": 2, "title_hits": 0}])
        self.assertEqual(found["Nowhere Labs"], [])
        self.assertIn("nothing was written", r["note"])

    def test_board_probe_caps_the_number_of_companies(self):
        sys.modules["feeds"] = FakeFeeds(set()).mod
        with self.assertRaises(J.CliError):
            self.cli("board-probe", *sum((["--company", "C%d" % i] for i in range(21)), []))


# ---------------------------------------------------------------------------------------------
# The guard: every new subcommand is denied during a run and passes untouched outside one.
# (A local helper, so this file does not depend on tests/test_guard.py.)
# ---------------------------------------------------------------------------------------------

NEW_COMMANDS = (
    "setup-show",
    "setup-init",
    "setup-apply --stdin <<'JSON'\n{\"tz\": \"UTC\"}\nJSON",
    'title-check --title "Engineering Manager"',
    "board-probe --company Examplecorp",
    "cv-import --path /tmp/cv.docx",
    "cv-import --stdin <<'CV'\nDana Example\nCV",
    "ledger-stage --stdin <<'LEDGER'\n## 2. Confirmed facts\nLEDGER",
    "ledger-lint",
    "ledger-save --approve 0123456789ab",
    "ledger-save --approve 0123456789ab --replace",
    "tailor-prep --job-key 0123456789abcdef",
    "tailor-prep --job-key 0123456789abcdef --stdin <<'AD'\nan ad\nAD",
)


def iso(minutes: float) -> str:
    return (dt.datetime.now().astimezone() + dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")


class TestGuardFencesTheNewSubcommands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-setup-guard-")
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state)
        self.n = 0

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def flag(self):
        with open(os.path.join(self.state, "run.flag"), "w") as fh:
            json.dump({"run_id": "20310312-0905-k7q2", "mode": "manual", "started_at": iso(-1),
                       "expires_at": iso(45), "session_id": SID}, fh)

    def pre(self, command):
        self.n += 1
        event = {"session_id": SID, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                 "tool_input": {"command": command, "description": "test"},
                 "tool_use_id": "toolu_setup_%03d" % self.n, "cwd": self.state, "permission_mode": "dontAsk"}
        proc = subprocess.run([sys.executable, GUARD], input=json.dumps(event).encode(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30,
                              env=dict(os.environ, JOBSCAN_STATE_DIR=self.state, PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        out = proc.stdout.decode().strip()
        return json.loads(out) if out else None

    def test_none_is_a_run_subcommand(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("jobscan_guard_for_setup_tests", GUARD)
        g = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(g)
        names = {c.split()[0] for c in NEW_COMMANDS}
        self.assertEqual(names & set(g.RUN_SUBCOMMANDS), set())

    def test_denied_during_a_run(self):
        self.flag()
        for c in NEW_COMMANDS:
            out = self.pre(CMD + " " + c)
            self.assertIsNotNone(out, c)
            hso = out["hookSpecificOutput"]
            self.assertEqual(hso["permissionDecision"], "deny", c)
            self.assertIn("not available during a run", hso["permissionDecisionReason"], c)

    def test_allowed_outside_a_run(self):
        for c in NEW_COMMANDS:
            self.assertIsNone(self.pre(CMD + " " + c), c)


if __name__ == "__main__":
    unittest.main()
