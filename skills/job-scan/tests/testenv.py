"""Test environment, imported first by conftest.py (pytest) and run_tests.py (unittest).

Every test runs against a throwaway copy of config.example/ (the fictional sample profile) with a
test recipient, and a throwaway state directory: nothing reads or writes a real profile or state,
whatever JOBSCAN_* variables the calling shell has set.

The fixtures are postings and mail from a search in Israel, so the default test config is the
sample with the Israel preset applied exactly as presets/israel/locations.json says to apply it
(apply_israel_preset). make_config("us") builds the plain sample (Austin, United States) for the
tests of the other region.
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
TEST_RECIPIENT = "candidate@inbox.test"

# The fixtures are about fictional companies; these test-only additions to the sample profile give
# them the spellings and the seeded applications the tests expect: a longer form of a name that an
# alias folds into the short one, and two applications added to the sample's applied_seed.json.
TEST_ALIASES = {
    "sterling cooper holdings": "sterling cooper", "sterling cooper ltd": "sterling cooper",
    "dunder mifflin paper": "dunder mifflin", "dunder-mifflin": "dunder mifflin",
    "stark industries": "stark", "stark industries inc": "stark",
}
TEST_SEED = [{"company": "Dunder Mifflin", "status": "interviewing"}, {"company": "Kramerica", "status": "applied"}]
# Test-only capability bans, added to the sample's list: invented terms the capability-ban tests
# exercise (a multi-word ban, alternatives, optional parts, short case-sensitive names ...).
TEST_BANS = ["Solidity", "smart contracts", "Flutter", "Dart", "Xamarin", "Magento", "Shopify", "Drupal",
             "computer vision", "OpenCV", "Fortran", "COBOL", "mainframe", "Delphi", "Perl", "Tableau",
             "device drivers"]

def _rw(path, fn):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    fn(data)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def apply_israel_preset(cfg: str) -> None:
    """The steps the Israel preset's _doc gives: its locations.json, then additions.json merged into
    profile.json and titles.json exactly as additions.json's _doc says."""
    preset = os.path.join(SKILL, "config.example", "presets", "israel")
    shutil.copy(os.path.join(preset, "locations.json"), os.path.join(cfg, "locations.json"))
    with open(os.path.join(preset, "additions.json"), encoding="utf-8") as f:
        add = json.load(f)

    def profile(p):
        p.update(add["profile"])
        p.setdefault("mail", {}).update(add["profile_mail"])

    def titles(t):
        t["company"].update(add["titles_company_replace"])
        for k, v in add["titles_company_append"].items():
            t["company"][k] = list(t["company"].get(k, [])) + [x for x in v if x not in t["company"].get(k, [])]

    _rw(os.path.join(cfg, "profile.json"), profile)
    _rw(os.path.join(cfg, "titles.json"), titles)


def make_config(preset: str = "israel", root: str = None) -> str:
    """A fresh test config directory: config.example/ with the test recipient, aliases and seed,
    and the Israel preset unless preset is "us"."""
    cfg = tempfile.mkdtemp(prefix="cfg-", dir=root or os.environ.get("JOBSCAN_TESTENV") or None)
    shutil.rmtree(cfg)
    shutil.copytree(os.path.join(SKILL, "config.example"), cfg)
    _rw(os.path.join(cfg, "profile.json"),
        lambda p: p.update(recipient=TEST_RECIPIENT, capability_bans=p["capability_bans"] + TEST_BANS))
    _rw(os.path.join(cfg, "titles.json"), lambda t: t["company"]["aliases"].update(TEST_ALIASES))
    _rw(os.path.join(cfg, "applied_seed.json"), lambda s: s.update(companies=s["companies"] + TEST_SEED))
    if preset == "israel":
        apply_israel_preset(cfg)
    elif preset != "us":
        raise ValueError(preset)
    return cfg


# Never write __pycache__ into the skill folder, whoever imports this (pytest, run_tests.py, a
# single test file, or a child process that inherited JOBSCAN_TESTENV).
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

if not os.environ.get("JOBSCAN_TESTENV"):
    _root = tempfile.mkdtemp(prefix="jobscan-tests-")
    atexit.register(shutil.rmtree, _root, True)
    _cfg = make_config("israel", _root)
    for _k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "JOBSCAN_LEDGER", "JOBSCAN_CVS", "JOBSCAN_NOW"):
        os.environ.pop(_k, None)
    os.environ["JOBSCAN_CONFIG_DIR"] = _cfg
    os.environ["JOBSCAN_STATE_DIR"] = os.path.join(_root, "state")
    os.environ["JOBSCAN_TESTENV"] = _root

# 1.0.1: a recipient change and `unfence` ask the user at the controlling terminal. A test run from an
# interactive shell has one, so in-process tests never reach it: the question fails as it does under
# Claude's Bash (no terminal), unless a test patches jsconf.terminal_answer itself. The real terminal
# path is exercised through a pseudo-terminal in tests/test_v101_round2.py.
import jsconf as _jsconf  # noqa: E402


def _no_terminal(prompt):
    raise _jsconf.NoTerminal("tests: no terminal")


_jsconf.terminal_answer = _no_terminal
