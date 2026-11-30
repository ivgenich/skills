"""Unit tests for skills/crucible/scripts. Standard library only:

    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "crucible", "scripts")
sys.path.insert(0, SCRIPTS)

import cru_args      # noqa: E402
import cru_findings  # noqa: E402
import cru_git       # noqa: E402
import cru_globs     # noqa: E402
import cru_plan      # noqa: E402
import cru_report    # noqa: E402
import cru_resume    # noqa: E402
import cru_scope     # noqa: E402
import cru_tools     # noqa: E402

GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          env=GIT_ENV).stdout.decode()


def write(repo, path, text, mode="w"):
    full = os.path.join(repo, path)
    os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
    with open(full, mode) as fh:
        fh.write(text)


def private_dir(tmp):
    """Where the scripts keep state and resume files when TMPDIR is `tmp` (1.0.1+)."""
    return os.path.join(tmp, f"crucible-{os.getuid()}" if hasattr(os, "getuid") else "crucible")


def write_private(path, text):
    """A file as the scripts write them: mode 0600, owned by this user."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="crucible-test-")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        write(self.repo, "app.py", "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n"
                                   "    return a - b\n")
        write(self.repo, "README.md", "# demo\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scope(self, text=""):
        parsed = cru_args.parse(text, None, self.repo)
        return cru_scope.build(self.repo, parsed)


# ---------------------------------------------------------------------------
class TestArgs(unittest.TestCase):
    def p(self, text, effort=None):
        return cru_args.parse(text, effort, None)

    def test_canonical_nxm(self):
        r = self.p("8x3")
        self.assertEqual((r["n"], r["m"]), (8, 3))

    def test_pr_hash_always_wins_and_bare_counts(self):
        r = self.p("#1234 5 2")
        self.assertEqual((r["target"]["kind"], r["target"]["value"], r["n"], r["m"]),
                         ("pr", 1234, 5, 2))

    def test_bare_int_table(self):
        self.assertEqual(self.p("5")["n"], 5)
        self.assertEqual(self.p("20")["target"], {"kind": "pr", "value": 20, "paths": []})
        self.assertEqual((self.p("5 2")["n"], self.p("5 2")["m"]), (5, 2))
        r = self.p("20 5 2")
        self.assertEqual((r["target"]["value"], r["n"], r["m"]), (20, 5, 2))
        r = self.p("5 20")      # "any other arrangement": first is the PR
        self.assertEqual((r["target"]["value"], r["n"]), (5, 14))

    def test_negative_is_a_count_never_a_target(self):
        r = self.p("-3")
        self.assertEqual(r["n"], 1)
        self.assertEqual(r["target"]["kind"], "branch")
        self.assertTrue(any(n.startswith("Clamped: reviewers") for n in r["notes"]))

    def test_zero_reviewers_clamps_to_one(self):
        self.assertEqual(self.p("0")["n"], 1)

    def test_validators_zero_is_legal(self):
        self.assertEqual(self.p("validators=0")["m"], 0)

    def test_clamps_print(self):
        r = self.p("100x9")
        self.assertEqual((r["n"], r["m"]), (14, 3))
        self.assertEqual(len([n for n in r["notes"] if n.startswith("Clamped:")]), 2)

    def test_non_integer_floors(self):
        r = self.p("n=2.7")
        self.assertEqual(r["n"], 2)

    def test_duplicate_specs_last_wins(self):
        r = self.p("8x3 --agents 5")
        self.assertEqual((r["n"], r["m"]), (5, 3))
        self.assertTrue(any("last wins" in n for n in r["notes"]))

    def test_flags(self):
        r = self.p("--agents 9 --validators 2 --post")
        self.assertEqual((r["n"], r["m"], r["post"]), (9, 2, True))

    def test_effort_defaults_and_override(self):
        self.assertEqual((self.p("", "high")["n"], self.p("", "high")["m"]), (6, 2))
        self.assertEqual((self.p("", "low")["n"], self.p("", "low")["m"]), (2, 1))
        self.assertEqual(self.p("3x1", "max")["n"], 3)
        self.assertEqual((self.p("", "bogus")["n"], self.p("", None)["m"]), (6, 2))

    def test_presets(self):
        q = self.p("quick")
        self.assertEqual((q["n"], q["m"], q["models"]["finder"]), (3, 1, "sonnet"))
        d = self.p("deep 4x2")
        self.assertEqual((d["n"], d["m"], d["models"]["finder"]), (4, 2, "inherit"))

    def test_keywords(self):
        self.assertEqual(self.p("staged")["target"]["kind"], "staged")
        self.assertEqual(self.p("dirty")["target"]["kind"], "worktree")
        self.assertEqual(self.p("")["target"]["kind"], "branch")

    def test_two_dot_rewritten(self):
        r = self.p("main..HEAD")
        self.assertEqual(r["target"], {"kind": "range", "value": "main...HEAD", "paths": []})
        self.assertTrue(any("two-dot" in n for n in r["notes"]))

    def test_pr_url_and_pr_word(self):
        self.assertEqual(self.p("https://github.com/o/r/pull/77")["target"]["value"], 77)
        self.assertEqual(self.p("pr 78")["target"]["value"], 78)

    def test_free_text_is_focus(self):
        r = self.p("focus on races 6x2")
        self.assertEqual(r["focus"], "focus on races")
        self.assertEqual(r["n"], 6)

    def test_unparseable_never_aborts(self):
        r = self.p('"unbalanced 4x1')
        self.assertEqual(r["n"], 4)
        self.assertTrue(r["notes"])

    def test_scope_line_has_no_budget(self):
        self.assertTrue(self.p("2x1")["scope_line"].startswith("Scope: "))


# ---------------------------------------------------------------------------
class TestGlobs(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(cru_globs.classify("package-lock.json"), ("SKIP", "lockfile"))
        self.assertEqual(cru_globs.classify("web/package-lock.json"), ("SKIP", "lockfile"))
        self.assertEqual(cru_globs.classify("src/vendor/x/y.go")[1], "vendored")
        self.assertEqual(cru_globs.classify("api/foo_pb2.py")[1], "generated")
        self.assertEqual(cru_globs.classify("testdata/a/b/c.golden")[1], "snapshot")
        self.assertEqual(cru_globs.classify("package.json"), ("SCAN", "manifest"))
        self.assertEqual(cru_globs.classify("nb/x.ipynb"), ("SCAN", "notebook"))
        self.assertEqual(cru_globs.classify("src/app.py"), ("REVIEW", "code"))

    def test_star_does_not_cross_slash(self):
        self.assertFalse(cru_globs.matches("a/b.min.js/c.py", ["**/*.min.js"]))

    def test_generated_header(self):
        self.assertEqual(cru_globs.classify("x.go", "// Code generated by y. DO NOT EDIT.\n")[1],
                         "generated")

    def test_domain(self):
        self.assertEqual(cru_globs.domain(".github/workflows/ci.yml"), "ci")
        self.assertEqual(cru_globs.domain("pkg/a_test.go"), "tests")
        self.assertEqual(cru_globs.domain("src/x.py"), "app")

    def test_triggers(self):
        t = cru_globs.lens_triggers(["db/migrations/001.sql", "auth/login.py"],
                                    "await fetch()", ["export function gone() {"], True)
        for lens in ("L5", "L3", "L7", "L6", "L9", "L10"):
            self.assertIn(lens, t)


# ---------------------------------------------------------------------------
class TestScope(RepoCase):
    def test_pushed_branch_default_target_not_empty(self):
        """A1: upstream = origin/<same branch> must not become the base."""
        remote = os.path.join(self.tmp, "remote.git")
        git(self.tmp, "init", "-q", "--bare", remote)
        git(self.repo, "remote", "add", "origin", remote)
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n", "w")
        git(self.repo, "commit", "-q", "-am", "feat")
        git(self.repo, "push", "-q", "-u", "origin", "feature")
        st = self.scope("")
        self.assertIsNone(st["empty"])
        self.assertEqual([f["path"] for f in st["files"]], ["app.py"])
        self.assertNotEqual(st["base_sha"], st["head_sha"])
        self.assertTrue(any("own copy" in ln for ln in st["lines"]))

    def test_branch_includes_uncommitted_and_untracked(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a * b\n")
        write(self.repo, "new.py", "x = 1\n")
        st = self.scope("")
        paths = sorted(f["path"] for f in st["files"])
        self.assertEqual(paths, ["app.py", "new.py"])
        self.assertEqual(st["content_source"], "worktree")
        self.assertEqual(set(st["fingerprint"]), {"app.py", "new.py"})

    def test_staged_triage_uses_staged_numstat(self):
        """A3: triage follows the target, not $BASE...HEAD."""
        write(self.repo, "app.py", "changed\n")
        write(self.repo, "README.md", "# unstaged edit\n")
        git(self.repo, "add", "app.py")
        st = self.scope("staged")
        self.assertEqual([f["path"] for f in st["files"]], ["app.py"])
        st = self.scope("unstaged")
        self.assertEqual([f["path"] for f in st["files"]], ["README.md"])

    def test_pure_move_detected(self):
        """A14: `git mv` prints a rename header; a pure move must still be SKIP."""
        git(self.repo, "mv", "app.py", "moved.py")
        st = self.scope("worktree")
        f = st["files"][0]
        self.assertEqual((f["mode"], f["class"]), ("pure-move", "SKIP"))
        self.assertIn("Nothing to review", st["empty"])

    def test_reformat_only(self):
        write(self.repo, "app.py", "def add(a, b):\n        return a + b\n\n\ndef sub(a, b):\n"
                                   "    return a - b\n")
        st = self.scope("worktree")
        self.assertEqual(st["files"][0]["reason"], "reformat-only")
        self.assertIn("whitespace", st["empty"])

    def test_binary_untracked_skipped(self):
        write(self.repo, "img.bin", "\0\1\2", "w")
        write(self.repo, "lib.py", "y = 2\n")
        st = self.scope("worktree")
        cls = {f["path"]: f["class"] for f in st["files"]}
        self.assertEqual(cls, {"img.bin": "SKIP", "lib.py": "REVIEW"})

    def test_secret_scan_never_returns_value(self):
        fake = "AKIA" + "Q" * 16
        write(self.repo, "cfg.py", f"KEY = '{fake}'\n")
        st = self.scope("worktree")
        self.assertEqual(st["secrets"][0]["detector"], "aws-access-key-id")
        self.assertNotIn(fake, json.dumps(st["lines"]))

    def test_placeholder_assignment_not_flagged(self):
        write(self.repo, "cfg.py", "password = 'your-password-here'\n")
        self.assertEqual(self.scope("worktree")["secrets"], [])

    def test_commit_target_reads_from_git_when_tree_differs(self):
        """A4: a commit that is not what is on disk is read with git show."""
        write(self.repo, "app.py", "def add(a, b):\n    return 0\n")
        git(self.repo, "commit", "-q", "-am", "c2")
        first = git(self.repo, "rev-parse", "HEAD").strip()
        write(self.repo, "app.py", "def add(a, b):\n    return 1\n")
        git(self.repo, "commit", "-q", "-am", "c3")
        st = self.scope(first[:10])
        self.assertEqual(st["target"]["kind"], "commit")
        self.assertEqual(st["content_source"], first)
        self.assertEqual(st["fingerprint"], {})

    def test_last_commit_on_clean_tree_reads_worktree(self):
        write(self.repo, "app.py", "def add(a, b):\n    return 0\n")
        git(self.repo, "commit", "-q", "-am", "c2")
        st = self.scope("last")
        self.assertEqual(st["content_source"], "worktree")

    def test_modes_are_independent_flags(self):
        """A6: removal does not suppress partial."""
        lines = "".join(f"line{i}\n" for i in range(4000))
        write(self.repo, "big.py", lines)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "big")
        write(self.repo, "big.py", "line0\n")
        st = self.scope("worktree")
        self.assertTrue(st["modes"]["removal"])
        self.assertTrue(st["modes"]["partial"])

    def test_revert_mode(self):
        write(self.repo, "app.py", "x\n")
        git(self.repo, "commit", "-q", "-am", "bad")
        git(self.repo, "revert", "--no-edit", "HEAD")
        st = self.scope("last")
        self.assertTrue(st["modes"]["revert"])

    def test_unified0_parse(self):
        diff = ("diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -3,0 +4,2 @@\n+a\n+b\n"
                "@@ -10 +11,0 @@\n-gone\n")
        out = cru_scope.parse_unified0(diff)
        self.assertEqual(out["x.py"]["added"], [[4, "a"], [5, "b"]])
        self.assertEqual(out["x.py"]["removed"], ["gone"])


# ---------------------------------------------------------------------------
class TestAnchor(unittest.TestCase):
    SCOPE = ["src/api/orders.py", "src/web/orders.py", "lib/util.py"]

    def test_canonical_path_forms(self):
        cp = cru_findings.canonical_path
        self.assertEqual(cp("/r/lib/util.py", self.SCOPE, "/r"), "lib/util.py")
        self.assertEqual(cp("./lib/util.py", self.SCOPE), "lib/util.py")
        self.assertEqual(cp("lib\\util.py", self.SCOPE), "lib/util.py")
        self.assertEqual(cp("util.py", self.SCOPE), "lib/util.py")
        self.assertEqual(cp("api/orders.py", self.SCOPE), "src/api/orders.py")
        self.assertIsNone(cp("orders.py", self.SCOPE))   # ambiguous: two scope paths

    def test_find_line_exact_and_ambiguous_tiebreak(self):
        content = "a\n    return x\nb\n    return x\nc\n"
        self.assertEqual(cru_findings.find_line(content, "b")[:2], (3, "ok"))
        line, status, all_ = cru_findings.find_line(content, "return x", added_lines=[4])
        self.assertEqual((line, status, all_), (4, "ok", [2, 4]))
        line, status, _ = cru_findings.find_line(content, "return x", hint=3)
        self.assertEqual(status, "ambiguous")
        self.assertIn(line, (2, 4))

    def test_find_line_rejects_memory_and_pre_change(self):
        self.assertEqual(cru_findings.find_line("a\nb\n", "c")[1], "no-match")
        self.assertEqual(cru_findings.find_line("a\nb\n", "-old")[1], "pre-change")
        self.assertEqual(cru_findings.find_line("a\nb\n", "+b")[:2], (2, "ok"))
        self.assertEqual(cru_findings.find_line("- item\n", "- item")[:2], (1, "ok"))

    def test_typographic_apostrophe_matches_code(self):
        self.assertEqual(cru_findings.find_line("msg = 'hi'\n", "msg = \u2019hi\u2019")[:2],
                         (1, "ok"))

    def test_substring_is_not_a_match(self):
        self.assertEqual(cru_findings.find_line("return total\n", "return")[1], "no-match")


class TestAnchorRepo(RepoCase):
    def test_removed_guard_anchor(self):
        """A2: a deleted guard is anchored on a surviving neighbour."""
        write(self.repo, "app.py", "def add(a, b):\n    if a is None:\n        raise ValueError\n"
                                   "    return a + b\n")
        git(self.repo, "commit", "-q", "-am", "guard")
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a + b\n")
        st = self.scope("")
        kept, dropped = cru_findings.anchor(st, [
            {"path": "app.py", "evidence": "def add(a, b):", "removed": "if a is None:",
             "category": "removed-guard", "severity": "S1"},
            {"path": "app.py", "evidence": "def add(a, b):", "removed": "if never_existed:"},
        ])
        self.assertEqual([k["line"] for k in kept], [1])
        self.assertEqual(dropped[0]["drop"], "removed line not on base")


# ---------------------------------------------------------------------------
def cand(path, line, cat, sev="S2", symbol="", lens="L1"):
    return {"path": path, "line": line, "category": cat, "severity": sev, "symbol": symbol,
            "lens": lens, "evidence": f"e{line}", "mechanism": "m"}


class TestDedup(unittest.TestCase):
    def test_same_line_same_category_merges_at_higher_severity(self):
        out = cru_findings.dedup([cand("a.py", 10, "nil-deref", "S2"),
                                  cand("a.py", 10, "nil-deref", "S0", lens="L2")])
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["severity"], out[0]["sources"]), ("S0", 2))

    def test_nearby_different_bugs_stay_separate(self):
        """A5: within 5 lines is not enough."""
        out = cru_findings.dedup([cand("a.py", 10, "nil-deref"), cand("a.py", 12, "off-by-one")])
        self.assertEqual(len(out), 2)

    def test_same_removed_line_merges_across_categories(self):
        a = dict(cand("a.py", 6, "removed-input-validation", "S1"), removed="if x < 0:")
        b = dict(cand("a.py", 6, "removed-validation", "S1", lens="L2"), removed="if x < 0:")
        self.assertEqual(len(cru_findings.dedup([a, b])), 1)

    def test_same_line_same_evidence_merges_across_slugs(self):
        """Verifier #7: off-by-one vs silent-wrong-result on one quoted line is one defect."""
        a = dict(cand("cart.py", 12, "off-by-one", "S2"), evidence="for i in range(1, n):",
                 mechanism="skips index 0")
        b = dict(cand("cart.py", 12, "silent-wrong-result", "S1", lens="L2"),
                 evidence="for i in  range(1, n):", mechanism="total too low")
        out = cru_findings.dedup([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["severity"], "S1")
        self.assertEqual(out[0]["categories"], ["silent-wrong-result", "off-by-one"])
        self.assertEqual(out[0]["also_claimed"], ["off-by-one: skips index 0"])
        block = "\n".join(cru_report.finding_block(out[0], False))   # re-verify N3: shown
        self.assertIn("off-by-one: skips index 0", block)
        self.assertIn("off-by-one: skips index 0", cru_report._message(out[0]))

    def test_same_category_nearby_different_symbols_stay_separate(self):
        """Mutation guard: the symbol must match, not just the window."""
        out = cru_findings.dedup([cand("a.py", 10, "race", symbol="counter"),
                                  cand("a.py", 12, "race", symbol="cache")])
        self.assertEqual(len(out), 2)

    def test_same_symbol_nearby_merges(self):
        out = cru_findings.dedup([cand("a.py", 10, "race", symbol="counter"),
                                  cand("a.py", 13, "race", symbol="counter")])
        self.assertEqual(len(out), 1)
        out = cru_findings.dedup([cand("a.py", 10, "race", symbol="counter"),
                                  cand("a.py", 30, "race", symbol="counter")])
        self.assertEqual(len(out), 2)

    def test_group_budget_drops_lowest_severity_locations(self):
        f = cru_findings.dedup([cand("a.py", 1, "x", "S3"), cand("a.py", 2, "y", "S0"),
                                cand("b.py", 5, "z", "S1"),
                                dict(cand("b.py", 5, "w", "S2"), evidence="other quote")])
        groups, dropped = cru_findings.group(f, 2)
        self.assertEqual([(g["path"], g["line"]) for g in groups], [("a.py", 2), ("b.py", 5)])
        self.assertEqual(len(groups[1]["finding_ids"]), 2)
        self.assertEqual([(g["path"], g["line"]) for g in dropped], [("a.py", 1)])


# ---------------------------------------------------------------------------
class TestTally(RepoCase):
    def votes(self, *verdicts):
        out = []
        for v in verdicts:
            if v == "R":
                out.append({"verdict": "Refuted", "quoted_line": "return a + b"})
            elif v == "R0":
                out.append({"verdict": "Refuted", "quoted_line": ""})
            elif v == "Rx":
                out.append({"verdict": "Refuted", "quoted_line": "this line is nowhere"})
            elif v == "C":
                out.append({"verdict": "Cannot-refute"})
            elif v == "U":
                out.append({"verdict": "Unverifiable", "settled_by": "curl x"})
        return out

    def run_tally(self, m, *verdicts, sev="S1"):
        f = [{"id": "F1", "path": "app.py", "line": 2, "severity": sev}]
        return cru_findings.tally(f, {"F1": self.votes(*verdicts)}, m, self.repo, "worktree")[0]

    def test_m2_one_refute_kills(self):
        self.assertEqual(self.run_tally(2, "R", "C")["status"], "killed")

    def test_refute_without_quote_recounted(self):
        r = self.run_tally(2, "R0", "C")
        self.assertEqual((r["status"], r["verdict"]), ("report", "CONFIRMED"))

    def test_refute_quoting_nonexistent_line_recounted(self):
        self.assertEqual(self.run_tally(1, "Rx")["verdict"], "CONFIRMED")

    def test_m3_splits_are_all_routed(self):
        """A8: every vote split has a defined outcome."""
        self.assertEqual(self.run_tally(3, "R", "R", "C")["status"], "killed")
        self.assertEqual(self.run_tally(3, "R", "C", "C")["verdict"], "CONFIRMED")
        self.assertEqual(self.run_tally(3, "R", "C", "U")["verdict"], "PLAUSIBLE")
        r = self.run_tally(3, "R", "U", "U")
        self.assertEqual((r["status"], r["severity"], r["settled_by"]),
                         ("needs-human", "S2", "curl x"))
        self.assertEqual(self.run_tally(1, "U")["status"], "needs-human")

    def test_pre_existing_with_articulated_rule_cannot_be_refuted(self):
        f = [{"id": "F1", "path": "app.py", "line": 2, "severity": "S1"}]
        v = [{"verdict": "Refuted", "quoted_line": "return a + b", "unchanged_on_base": True,
              "diff_articulates_a_rule_about_it": True, "rule_line": "# must never"}]
        out = cru_findings.tally(f, {"F1": v}, 1, self.repo, "worktree")[0]
        self.assertEqual(out["verdict"], "CONFIRMED")

    def test_m0_unvalidated(self):
        f = [{"id": "F1", "path": "app.py", "line": 2, "severity": "S1"}]
        self.assertEqual(cru_findings.tally(f, {}, 0, self.repo, "worktree")[0]["status"],
                         "unvalidated")


# ---------------------------------------------------------------------------
class TestVerify(RepoCase):
    def test_changed_appeared_head_moved(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a * b\n")
        st = self.scope("")
        f = {"id": "F1", "path": "app.py", "line": 2, "evidence": "return a * b",
             "status": "report", "in_scope": True}
        # author keeps typing: the finding's line survives, a new file appears
        write(self.repo, "app.py", "# header\ndef add(a, b):\n    return a * b\n")
        write(self.repo, "later.py", "z = 3\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "wip")
        out = cru_findings.verify(st, [f])
        self.assertTrue(out["head_moved"])
        self.assertEqual(out["changed"], ["app.py"])
        self.assertEqual(out["appeared"], ["later.py"])
        self.assertEqual(out["findings"][0]["line"], 3)
        self.assertTrue(any(ln.startswith("NOT REVIEWED: later.py") for ln in out["lines"]))

    def test_stale_when_evidence_gone(self):
        write(self.repo, "app.py", "def add(a, b):\n    return a * b\n")
        st = self.scope("worktree")
        f = {"id": "F1", "path": "app.py", "line": 2, "evidence": "return a * b",
             "status": "report", "in_scope": True}
        write(self.repo, "app.py", "def add(a, b):\n    return a + b\n")
        out = cru_findings.verify(st, [f])
        self.assertEqual(out["findings"], [])
        self.assertTrue(out["lines"][0].startswith("Stale: 1 findings dropped"))

    def test_absence_new_hit_reported(self):
        write(self.repo, "app.py", "def counter():\n    return 0\n")
        st = self.scope("worktree")
        f = {"id": "F1", "path": "app.py", "line": 1, "evidence": "def counter():",
             "status": "report", "in_scope": True, "absence_term": "counter(",
             "absence_hits": ["app.py:1"]}
        write(self.repo, "wire.py", "print(counter())\n")
        out = cru_findings.verify(st, [f])
        self.assertEqual(out["absence_review"], [{"id": "F1", "new_hits": ["wire.py:1"]}])


# ---------------------------------------------------------------------------
class TestPlan(unittest.TestCase):
    def test_small_n_floor(self):
        self.assertEqual(cru_plan.assign_lenses(1, {})[0], [["L0", "L1", "L2"]])
        self.assertEqual(cru_plan.assign_lenses(2, {"L5": "x"})[0], [["L0"], ["L1", "L2"]])
        self.assertEqual(cru_plan.assign_lenses(3, {})[0], [["L0"], ["L1"], ["L2"]])

    def test_promotion_displaces_lowest_and_logs(self):
        lenses, log = cru_plan.assign_lenses(5, {"L5": "migrations/ touched"})
        flat = [x[0] for x in lenses]
        self.assertEqual(flat, ["L0", "L1", "L2", "L3", "L5"])
        self.assertIn("promoted L5", log[0])
        self.assertIn("dropped L4", log[0])

    def test_promotion_cap_floor_n_over_2(self):
        trig = {k: "t" for k in ("L9", "L10", "L11", "L12", "L13", "L14")}
        lenses, log = cru_plan.assign_lenses(6, trig)    # floor(6/2) = 3 promotions max
        self.assertEqual(len(log), 3)
        lenses, log = cru_plan.assign_lenses(4, trig)    # only one non-floor slot exists
        self.assertEqual(len(log), 1)
        self.assertTrue({"L0", "L1", "L2"} <= {x[0] for x in lenses})

    def test_n14_one_lens_each(self):
        lenses, _ = cru_plan.assign_lenses(14, {})
        self.assertEqual(len(lenses), 14)
        self.assertEqual(lenses[0], ["L0", "L1"])

    def test_effective_n_and_budget(self):
        self.assertEqual(cru_plan.effective_n(10, 2), 3)
        self.assertEqual(cru_plan.effective_n(2, 50), 2)
        self.assertEqual(cru_plan.effective_n(6, 0), 0)
        groups, sweep, reserve = cru_plan.max_groups(10, 3, 1)
        self.assertEqual(sweep, 1)
        self.assertLessEqual(1 + 10 + sweep + reserve + groups * 3, cru_plan.AGENT_CAP)
        self.assertEqual(cru_plan.finder_cap(2), 10)
        self.assertEqual(cru_plan.finder_cap(14), 4)


class TestRank(unittest.TestCase):
    def f(self, sev, i):
        return {"id": f"F{i}", "severity": sev, "status": "report", "verdict": "CONFIRMED",
                "path": "a.py", "line": i}

    def test_tail_quota_and_cap(self):
        fs = [self.f("S1", 1)] + [self.f("S2", i) for i in range(2, 6)] + [self.f("S3", 9)]
        out = cru_findings.rank(fs, 2)
        sevs = [x["severity"] for x in out["shown"]]
        self.assertEqual(sevs, ["S1", "S2", "S2"])
        self.assertEqual(out["suppressed"], 3)

    def test_render_cap_7_and_5_when_unvalidated(self):
        fs = [self.f("S1", i) for i in range(10)]
        self.assertEqual(len(cru_findings.rank(fs, 1)["shown"]), 7)
        for x in fs:
            x["status"] = "unvalidated"
        self.assertEqual(len(cru_findings.rank(fs, 0)["shown"]), 5)


# ---------------------------------------------------------------------------
class TestCli(RepoCase):
    def cli(self, *args, stdin=""):
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "crucible.py"), *args],
                           cwd=self.repo, input=stdin.encode(), capture_output=True,
                           env=dict(GIT_ENV, TMPDIR=self.tmp))   # resume files stay here
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        return json.loads(p.stdout.decode())

    def test_end_to_end(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n")
        a = self.cli("args", "--cwd", self.repo, stdin="2x1")
        state = a["state"]
        try:
            s = self.cli("scope", "--state", state)
            self.assertEqual(s["counts"]["review"], 1)
            p = self.cli("plan", "--state", state)
            self.assertEqual(p["n_eff"], 2)
            finder = {"lens": "L1", "candidates": [
                {"path": "app.py", "evidence": "return a - b", "category": "wrong-operator",
                 "severity": "S1", "mechanism": "subtracts", "failure_scenario": "add(2,2)->0",
                 "fix": "use +"},
                {"path": "app.py", "evidence": "return a / b", "category": "invented"}],
                "checked_and_clean": ["x"]}
            c = self.cli("collect", "--state", state, stdin=json.dumps([finder]))
            self.assertEqual(len(c["groups_to_validate"]), 1)
            self.assertEqual(c["anchor_dropped"][0]["why"], "no-match")
            g = c["groups_to_validate"][0]["group"]
            t = self.cli("tally", "--state", state,
                         stdin=json.dumps({g: [{"verdicts": [{"index": 0,
                                                             "verdict": "Cannot-refute"}]}]}))
            self.assertEqual(t["findings"][0]["verdict"], "CONFIRMED")
            fin = self.cli("finalize", "--state", state)
            self.assertTrue(fin["header_lines"][0].startswith("Scope:"))
            self.assertTrue(any(h.startswith("Reviewed 1/1") for h in fin["header_lines"]))
            self.assertEqual(fin["findings"][0]["line"], 2)
            self.assertFalse(os.path.exists(state))     # finalize cleans up
        finally:
            if os.path.exists(state):
                os.unlink(state)

    def test_single_quoted_argument_channel(self):
        """Data passes as one argument (heredocs fail Claude Code's permission matcher)."""
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a - b  # it's wrong\n")
        a = self.cli("args", "--cwd", self.repo, "--text", "1x1 don\u2019t skip")
        self.assertEqual((a["n"], a["m"], a["focus"]), (1, 1, "don't skip"))
        state = a["state"]
        try:
            self.cli("scope", "--state", state)
            self.cli("plan", "--state", state)
            payload = json.dumps([{"lens": "L1", "candidates": [{
                "path": "app.py", "evidence": "return a - b  # it\u2019s wrong",
                "category": "wrong-operator", "severity": "S1"}]}], ensure_ascii=False)
            c = self.cli("collect", "--state", state, "--json", payload)
            self.assertEqual(len(c["groups_to_validate"]), 1)
            g = c["groups_to_validate"][0]["group"]
            t = self.cli("tally", "--state", state, "--json",
                         json.dumps({g: [{"verdicts": [{"index": 0, "verdict": "Cannot-refute"}]}]}))
            self.assertEqual(t["findings"][0]["verdict"], "CONFIRMED")
            fin = self.cli("finalize", "--state", state, "--json", "{}")
            self.assertEqual(fin["findings"][0]["line"], 2)
        finally:
            if os.path.exists(state):
                os.unlink(state)

    def test_empty_target_zero_agents(self):
        a = self.cli("args", "--cwd", self.repo, stdin="staged")
        try:
            s = self.cli("scope", "--state", a["state"])
            self.assertIn("Nothing to review", s["empty"])
            self.assertEqual(self.cli("plan", "--state", a["state"])["n_eff"], 0)
        finally:
            os.unlink(a["state"])


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
class TestNewFlags(unittest.TestCase):
    def test_format_since_with_tools(self):
        p = cru_args.parse("2x1 --format sarif --since 0123456789ab --with-tools")
        self.assertEqual((p["format"], p["since"], p["with_tools"]), ("sarif", "0123456789ab", True))
        self.assertEqual((p["n"], p["m"]), (2, 1))

    def test_defaults_and_bad_values(self):
        p = cru_args.parse("")
        self.assertEqual((p["format"], p["since"], p["with_tools"]), ("text", None, False))
        p = cru_args.parse("--format=xml --since nope")
        self.assertEqual((p["format"], p["since"]), ("text", None))
        self.assertEqual(len([n for n in p["notes"] if n.startswith("Args:")]), 2)


S0 = {"severity": "S0", "category": "auth-bypass", "verdict": "CONFIRMED",
      "tally": "(2-vote: 2 cannot-refute / 0 refuted)", "path": "api/orders.py", "line": 84,
      "evidence": "order = Order.objects.get(id=order_id)", "mechanism": "no tenant filter",
      "failure_scenario": "GET /orders/1041 returns another tenant's order",
      "fix": "filter by tenant"}


class TestReport(unittest.TestCase):
    def test_status(self):
        self.assertEqual(cru_report.status([S0])["status"], "fail")
        self.assertEqual(cru_report.status([dict(S0, severity="S1")])["status"], "pass")
        self.assertEqual(cru_report.status([], "PR head not local")["status"], "error")

    def test_render_text_shape(self):
        rep = {"header_lines": ["Scope: x", "Status: FAIL — 1 S0 finding(s) survived."],
               "findings": [dict(S0, removed="if not ok:\n    raise")]}
        out = cru_report.render_text(rep, unvalidated=False)
        lines = out.split("\n")
        self.assertEqual(lines[0], "```text")
        self.assertEqual(lines[-1], "```")
        self.assertIn("S0  auth-bypass  CONFIRMED (2-vote: 2 cannot-refute / 0 refuted)", lines)
        self.assertIn("    api/orders.py:84", lines)
        self.assertIn("    Removed:   if not ok:", lines)
        self.assertIn("                   raise", lines)        # relative indent kept
        for label in ("Evidence:", "Mechanism:", "Repro:", "Fix:"):
            self.assertTrue(any(ln.startswith("    " + label) for ln in lines), label)

    def test_render_unvalidated_and_zero(self):
        out = cru_report.render_text({"header_lines": [], "findings": [S0]}, unvalidated=True)
        self.assertIn("S0  auth-bypass  UNVALIDATED", out)
        out = cru_report.render_text({"header_lines": ["h"], "findings": [],
                                      "checked_and_clean": ["tenant filter at a.py:3"],
                                      "lenses": ["L0", "L1+L2"]}, unvalidated=False)
        self.assertIn("No findings.", out)
        self.assertIn("Checked and clean: tenant filter at a.py:3", out)

    def test_sarif(self):
        log = cru_report.sarif({"findings": [S0], "needs_human": [dict(S0, severity="S2")],
                                "status": {"status": "fail"}, "header_lines": ["h"]})
        self.assertEqual(log["version"], "2.1.0")
        run = log["runs"][0]
        self.assertEqual(run["tool"]["driver"]["name"], "crucible")
        self.assertEqual([r["level"] for r in run["results"]], ["error", "note"])
        loc = run["results"][0]["locations"][0]["physicalLocation"]
        self.assertEqual((loc["artifactLocation"]["uri"], loc["region"]["startLine"]),
                         ("api/orders.py", 84))
        self.assertEqual(run["properties"]["status"], "fail")
        self.assertEqual({r["id"] for r in run["tool"]["driver"]["rules"]}, {"auth-bypass"})

    def test_gate(self):
        self.assertEqual(cru_report.gate("```text\nScope: x\nStatus: PASS — no S0\n```")[0], 0)
        self.assertEqual(cru_report.gate("Status: FAIL — 1 S0 finding(s) survived.")[0], 1)
        self.assertEqual(cru_report.gate(json.dumps({"status": {"status": "fail"}}))[0], 1)
        envelope = json.dumps({"type": "result", "result": "```text\nStatus: PASS — ok\n```"})
        self.assertEqual(cru_report.gate(envelope)[0], 0)
        sar = cru_report.sarif({"findings": [], "status": {"status": "pass"}})
        self.assertEqual(cru_report.gate(json.dumps(sar))[0], 0)
        self.assertEqual(cru_report.gate("Here is a friendly summary of the review.")[0], 2)
        self.assertEqual(cru_report.gate("Status: ERROR — the review did not run")[0], 2)


class TestResume(RepoCase):
    def setUp(self):
        super().setUp()
        self._dir = cru_resume._dir
        cru_resume._dir = lambda: self.tmp

    def tearDown(self):
        cru_resume._dir = self._dir
        super().tearDown()

    def test_changed_ranges(self):
        old = "a\nb\nc\nd\n"
        self.assertEqual(cru_resume.changed_ranges(old, "a\nB\nc\nd\n"), [[2, 2]])
        self.assertEqual(cru_resume.changed_ranges(old, "a\nb\nx\ny\nc\nd\n"), [[3, 4]])
        self.assertEqual(cru_resume.changed_ranges(old, "a\nc\nd\n"), [[2, 2]])  # deletion

    def test_token_rejects_paths(self):
        self.assertIsNone(cru_resume.path_for("../../etc/passwd"))
        self.assertIsNone(cru_resume.load("0123456789ab"))

    def test_round_trip_since(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n")
        write(self.repo, "util.py", "X = 1\n")
        st = self.scope()
        bug = {"path": "app.py", "line": 2, "severity": "S1", "category": "wrong-operator",
               "evidence": "return a - b"}
        nit = {"path": "util.py", "line": 1, "severity": "S3", "category": "naming",
               "evidence": "X = 1"}
        token = cru_resume.save(st, [bug, nit])
        self.assertRegex(token, r"^[0-9a-f]{12}$")
        # fix app.py only; util.py untouched
        write(self.repo, "app.py", "def add(a, b):\n    return a + b\n")
        st2 = self.scope()
        resume = cru_resume.load(token)
        lines = cru_resume.apply_since(st2, resume)
        self.assertIn("1 file(s) changed, 1 unchanged", lines[0])
        classes = {f["path"]: f["class"] for f in st2["files"]}
        self.assertEqual(classes["util.py"], "SKIP")
        self.assertEqual(st2["since"]["ranges"]["app.py"], [[2, 2]])
        prior = {p["path"]: p["status"] for p in cru_resume.prior_status(st2, resume, [])}
        self.assertEqual(prior, {"app.py": "fixed", "util.py": "still-present"})

    def test_nothing_changed_is_empty(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n")
        st = self.scope()
        token = cru_resume.save(st, [])
        st2 = self.scope()
        cru_resume.apply_since(st2, cru_resume.load(token))
        self.assertIn("no changes since", st2["empty"])


class TestTools(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="crucible-tools-")

    def tearDown(self):
        shutil.rmtree(self.repo, ignore_errors=True)

    def test_detect_requires_config_and_binary(self):
        none = lambda name: None                                    # noqa: E731
        self.assertEqual(cru_tools.detect(self.repo, ["a.py", "b.go", "c.ts"], none), [])
        write(self.repo, "go.mod", "module x\n")
        names = [t["name"] for t in cru_tools.detect(self.repo, ["b.go"], lambda n: "/x/" + n)]
        self.assertEqual(names, ["go vet"])
        # ruff installed but not configured: does not run
        self.assertEqual(cru_tools.detect(self.repo, ["a.py"], lambda n: "/x/" + n), [])
        write(self.repo, "pyproject.toml", "[tool.ruff]\nline-length = 100\n")
        names = [t["name"] for t in cru_tools.detect(self.repo, ["a.py"], lambda n: "/x/" + n)]
        self.assertEqual(names, ["ruff"])

    @unittest.skipIf(os.name == "nt", "shell script stub")
    def test_run_keeps_reviewed_paths_only(self):
        write(self.repo, "ruff.toml", "")
        bindir = tempfile.mkdtemp(prefix="crucible-bin-")       # outside the repository
        self.addCleanup(shutil.rmtree, bindir, True)
        stub = os.path.join(bindir, "ruff")
        write(bindir, "ruff",
              "#!/bin/sh\necho 'a.py:3:1: F401 os imported but unused'\n"
              "echo 'other.py:1:1: E501 too long'\nexit 1\n")
        os.chmod(stub, 0o755)
        found = cru_tools.detect(self.repo, ["a.py"], lambda n: stub if n == "ruff" else None)
        self.assertEqual([t["name"] for t in found], ["ruff"])
        res = cru_tools.run(self.repo, found, ["a.py"])
        self.assertEqual(res[0]["exit"], 1)
        self.assertEqual(res[0]["lines"], ["a.py:3:1: F401 os imported but unused"])
        self.assertEqual(cru_tools.by_path(res, ["a.py"]),
                         {"a.py": ["ruff: a.py:3:1: F401 os imported but unused"]})

    @unittest.skipIf(os.name == "nt", "shell script stub")
    def test_timeout_is_reported(self):
        bindir = tempfile.mkdtemp(prefix="crucible-bin-")       # outside the repository
        self.addCleanup(shutil.rmtree, bindir, True)
        write(bindir, "slow", "#!/bin/sh\nsleep 5\n")
        os.chmod(os.path.join(bindir, "slow"), 0o755)
        res = cru_tools.run(self.repo, [{"name": "slow",
                                         "argv": [os.path.join(bindir, "slow")]}],
                            ["a.py"], timeout=1)
        self.assertTrue(res[0]["timed_out"])


class TestCliFormats(RepoCase):
    def run_cli(self, *args, stdin=""):
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, "crucible.py"), *args],
                              cwd=self.repo, input=stdin.encode(), capture_output=True,
                              env=dict(GIT_ENV, TMPDIR=self.tmp))

    def cli(self, *args, stdin=""):
        p = self.run_cli(*args, stdin=stdin)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        return json.loads(p.stdout.decode())

    def review(self, text, finder_sev="S0"):
        a = self.cli("args", "--cwd", self.repo, "--text", text)
        st = a["state"]
        self.cli("scope", "--state", st)
        self.cli("plan", "--state", st)
        c = self.cli("collect", "--state", st, "--json", json.dumps([{"lens": "L1", "candidates": [{
            "path": "app.py", "evidence": "return a - b", "category": "wrong-operator",
            "severity": finder_sev, "mechanism": "subtracts", "failure_scenario": "add(2, 2) -> 0",
            "fix": "use +"}]}]))
        if c["groups_to_validate"]:
            g = c["groups_to_validate"][0]["group"]
            self.cli("tally", "--state", st, "--json", json.dumps(
                {g: [{"verdicts": [{"index": 0, "verdict": "Cannot-refute"}]}]}))
        return self.cli("finalize", "--state", st)

    def test_text_output_and_resume(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n")
        fin = self.review("1x1")
        self.assertEqual(fin["status"]["status"], "fail")
        out = fin["output"]
        self.assertTrue(out.startswith("```text\nScope: "))
        self.assertIn("\nStatus: FAIL — 1 S0 finding(s) survived.", out)
        self.assertIn("S0  wrong-operator  CONFIRMED", out)
        token = fin["resume_token"]
        self.assertIn(f"--since {token}", out)
        # gate on the text and on the claude -p envelope
        g = self.run_cli("gate", stdin=json.dumps({"result": out}))
        self.assertEqual(g.returncode, 1)
        # fix it and re-review incrementally
        write(self.repo, "app.py", "def add(a, b):\n    return a + b\n")
        a = self.cli("args", "--cwd", self.repo, "--text", f"1x1 --since {token}")
        s = self.cli("scope", "--state", a["state"])
        self.assertEqual(s["since_ranges"], {"app.py": [[2, 2]]})
        self.cli("plan", "--state", a["state"])
        self.cli("collect", "--state", a["state"], "--json", "[]")
        fin2 = self.cli("finalize", "--state", a["state"])
        self.assertEqual(fin2["status"]["status"], "pass")
        self.assertEqual([p["status"] for p in fin2["prior"]], ["fixed"])
        self.assertIn("fixed", fin2["output"])

    def test_json_and_sarif_formats(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n")
        fin = self.review("1x1 --format json", finder_sev="S1")
        doc = json.loads(fin["output"])
        self.assertEqual(doc["status"]["status"], "pass")
        self.assertEqual(doc["findings"][0]["line"], 2)
        report = os.path.join(self.tmp, "r.json")
        write(self.tmp, "r.json", fin["output"])
        sar = self.cli("sarif", report)
        self.assertEqual(sar["version"], "2.1.0")
        self.assertEqual(self.run_cli("gate", report).returncode, 0)
        fin = self.review("1x1 --format sarif")
        self.assertEqual(json.loads(fin["output"])["runs"][0]["properties"]["status"], "fail")

    def test_tools_skipped_without_flag(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n")
        a = self.cli("args", "--cwd", self.repo, "--text", "1x1")
        self.cli("scope", "--state", a["state"])
        t = self.cli("tools", "--state", a["state"])
        self.assertEqual(t["ran"], [])
        os.unlink(a["state"])


# ---------------------------------------------------------------------------
# Regression tests for the independent verifier's findings (#1-#14).
class TestVerifierFixes(RepoCase):
    def run_cli(self, *args, stdin=""):
        return subprocess.run([sys.executable, "-B", os.path.join(SCRIPTS, "crucible.py"), *args],
                              cwd=self.repo, input=stdin.encode(), capture_output=True,
                              env=dict(GIT_ENV, TMPDIR=self.tmp, PYTHONDONTWRITEBYTECODE="1"))

    def cli(self, *args, stdin=""):
        p = self.run_cli(*args, stdin=stdin)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        return json.loads(p.stdout.decode())

    def start(self, text="1x1", plan=True):
        st = self.cli("args", "--cwd", self.repo, "--text", text)["state"]
        self.cli("scope", "--state", st)
        if plan:
            self.cli("plan", "--state", st)
        return st

    def feature(self, body="def add(a, b):\n    return a - b\n", commit=False):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", body)
        if commit:
            git(self.repo, "commit", "-qam", "change")

    def bug(self, sev="S0", evidence="return a - b"):
        return json.dumps([{"lens": "L1", "candidates": [{
            "path": "app.py", "evidence": evidence, "category": "wrong-operator",
            "severity": sev, "mechanism": "subtracts", "failure_scenario": "add(2, 2) -> 0",
            "fix": "use +"}]}])

    # #1 ------------------------------------------------------------------
    def test_scan_only_change_is_reviewed_with_l13(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "requirements.txt", "requests==2.19.0\n")
        st = self.start("3x1", plan=False)
        p = self.cli("plan", "--state", st)
        self.assertGreaterEqual(p["n_eff"], 1)
        self.assertTrue(any("L13" in ls for ls in p["lenses"]), p["lenses"])
        os.unlink(st)

    def test_reviewable_files_with_no_reviewer_is_error_not_pass(self):
        self.feature()
        st = self.start("1x1", plan=False)            # plan never ran -> n_eff 0
        self.cli("collect", "--state", st, "--json", "[]")
        fin = self.cli("finalize", "--state", st)
        self.assertEqual(fin["status"]["status"], "error")
        self.assertIn("NOT REVIEWED:", fin["output"])

    # #2 ------------------------------------------------------------------
    def test_dash_only_arguments_via_equals_form(self):
        for raw, key, want in (("--with-tools", "with_tools", True), ("--post", "post", True),
                               ("--format=json", "format", "json")):
            a = self.cli("args", "--cwd", self.repo, f"--text={raw}")
            self.assertEqual(a[key], want, raw)
            os.unlink(a["state"])
        with open(os.path.join(ROOT, "skills", "crucible", "SKILL.md"), encoding="utf-8") as fh:
            self.assertIn("--text='$ARGUMENTS'", fh.read())

    # #3 ------------------------------------------------------------------
    def test_diff_header_with_tab_after_spaced_name(self):
        text = ("diff --git a/my dir/f.py b/my dir/f.py\n--- a/my dir/f.py\t\n"
                "+++ b/my dir/f.py\t\n@@ -1,0 +2,1 @@\n+x = 1\n")
        self.assertEqual(cru_scope.parse_unified0(text)["my dir/f.py"]["added"], [[2, "x = 1"]])

    def test_spaced_path_in_real_repo_has_added_lines(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "my dir/f.py", "x = 1\ny = 2\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "spaced")
        st = self.scope()
        self.assertEqual([t for _, t in st["added_lines"]["my dir/f.py"]], ["x = 1", "y = 2"])

    # #4 ------------------------------------------------------------------
    def test_tally_never_ran_with_s0_is_error(self):
        self.feature()
        st = self.start()
        self.cli("collect", "--state", st, "--json", self.bug("S0"))
        fin = self.cli("finalize", "--state", st)
        self.assertEqual(fin["status"]["status"], "error")
        self.assertIn("Degraded: validation never ran", fin["output"])
        self.assertIsNone(fin.get("resume_token"))           # re-verify N2: no token after ERROR
        self.assertNotIn("--since", fin["output"])

    def test_group_missing_from_tally_payload_is_reported(self):
        self.feature()
        st = self.start()
        self.cli("collect", "--state", st, "--json", self.bug("S1"))
        self.cli("tally", "--state", st, "--json", "{}")
        fin = self.cli("finalize", "--state", st)
        self.assertIn("Dropped: 1 location(s) never validated", fin["output"])

    def test_all_validators_failed_is_not_plausible(self):
        self.feature()
        st = self.start()
        c = self.cli("collect", "--state", st, "--json", self.bug("S0"))
        g = c["groups_to_validate"][0]["group"]
        self.cli("tally", "--state", st, "--json", json.dumps({g: []}))
        fin = self.cli("finalize", "--state", st)
        self.assertNotIn("PLAUSIBLE", fin["output"])
        self.assertIn("Degraded: every validator failed", fin["output"])
        self.assertEqual(fin["status"]["status"], "error")

    def test_m0_without_tally_ships_unvalidated(self):
        self.feature()
        st = self.start("1x0")
        self.cli("collect", "--state", st, "--json", self.bug("S0"))
        fin = self.cli("finalize", "--state", st)
        self.assertIn("UNVALIDATED", fin["output"])
        self.assertEqual(fin["status"]["status"], "fail")

    # #5 ------------------------------------------------------------------
    def review(self, text, payload, sev_ok=True):
        st = self.start(text)
        c = self.cli("collect", "--state", st, "--json", payload)
        if c["groups_to_validate"]:
            self.cli("tally", "--state", st, "--json", json.dumps(
                {g["group"]: [{"verdicts": [{"index": k, "verdict": "Cannot-refute"}
                                            for k in range(len(g["claims"]))]}]
                 for g in c["groups_to_validate"]}))
        return self.cli("finalize", "--state", st)

    def test_since_still_present_prior_s0_fails(self):
        self.feature()
        write(self.repo, "util.py", "X = 1\n")
        t1 = self.review("1x1", self.bug("S0"))["resume_token"]
        write(self.repo, "util.py", "X = 2\n")        # app.py (the S0) untouched
        fin = self.review(f"1x1 --since {t1}", "[]")
        self.assertEqual([p["status"] for p in fin["prior"]], ["still-present"])
        self.assertEqual(fin["status"]["status"], "fail")
        self.assertIn("earlier S0", fin["status"]["reason"])

    def test_since_chain_carries_unchanged_files_and_findings(self):
        self.feature()
        write(self.repo, "util.py", "X = 1\n")
        t1 = self.review("1x1", self.bug("S1"))["resume_token"]
        write(self.repo, "util.py", "X = 2\n")
        t2 = self.review(f"1x1 --since {t1}", "[]")["resume_token"]
        write(self.repo, "util.py", "X = 3\n")
        st = self.cli("args", "--cwd", self.repo, "--text", f"1x1 --since {t2}")["state"]
        s = self.cli("scope", "--state", st)
        skipped = {f["path"]: f["reason"] for f in s["files"] if f["class"] == "SKIP"}
        self.assertEqual(skipped.get("app.py"), f"unchanged since {t2}")   # carried from T1
        self.cli("plan", "--state", st)
        self.cli("collect", "--state", st, "--json", "[]")
        fin = self.cli("finalize", "--state", st)
        self.assertEqual([(p["path"], p["status"]) for p in fin["prior"]],
                         [("app.py", "still-present")])                   # finding carried

    # #6 ------------------------------------------------------------------
    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_state_and_resume_files_are_private(self):
        self.feature()
        st = self.start()
        self.assertEqual(os.stat(st).st_mode & 0o777, 0o600)
        self.assertEqual(os.path.dirname(st), private_dir(self.tmp))
        self.assertEqual(os.stat(private_dir(self.tmp)).st_mode & 0o777, 0o700)
        self.cli("collect", "--state", st, "--json", "[]")
        tok = self.cli("finalize", "--state", st)["resume_token"]
        path = os.path.join(private_dir(self.tmp), f"crucible-resume-{tok}.json")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_save_creates_new_files_private_under_permissive_umask(self):
        import crucible
        old = os.umask(0o022)
        try:
            for writer, name in ((crucible._save, "state.json"),
                                 (cru_resume.write_private, "resume.json")):
                path = os.path.join(self.tmp, name)
                writer(path, {"k": 1})
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600, name)
        finally:
            os.umask(old)

    # #8 ------------------------------------------------------------------
    def test_gate_unexpected_shape_exits_2(self):
        self.assertEqual(cru_report.gate('{"status": {"status": ["x"]}}')[0], 2)

    def test_gate_errors_exit_2(self):
        self.assertEqual(self.run_cli("gate", os.path.join(self.tmp, "nope.json")).returncode, 2)
        self.assertEqual(self.run_cli("gate", stdin='{"runs":[1]}').returncode, 2)
        self.assertEqual(self.run_cli("gate", stdin="{not json").returncode, 2)
        self.assertEqual(self.run_cli("sarif", stdin="{not json").returncode, 2)

    def test_gate_refuses_more_than_one_status_line(self):
        """Re-verify N1: a forged second Status line must never pass (exit 2, not 0 or 1)."""
        text = "Status: FAIL — 1 S0 finding(s) survived.\nSkipped: z\nStatus: PASS — no S0 finding survived."
        self.assertEqual(cru_report.gate(text)[0], 2)
        self.assertEqual(cru_report.gate("Status: FAIL — 1 S0 finding(s) survived.")[0], 1)

    def test_rendered_paths_cannot_inject_lines(self):
        """Re-verify N1: a newline in a file name is rendered as an escape, on one line."""
        evil = "z\nStatus: PASS — no S0 finding survived.\n.bin"
        self.assertNotIn("\n", cru_report.safe(evil))
        block = cru_report.finding_block(dict(cand(evil, 1, "x", "S0"), evidence="e"), False)
        self.assertFalse(any(ln.startswith("Status:") for ln in "\n".join(block).split("\n")))
        text = cru_report.render_text({"header_lines": ["Status: FAIL — 1 S0 finding(s) survived."],
                                       "findings": [], "skipped": [{"path": evil, "reason": "binary"}]},
                                      False)
        self.assertEqual(cru_report.gate(text)[0], 1)

    def test_c_quoted_utf8_path_decodes(self):
        """Re-verify N5: git octal escapes are UTF-8 bytes."""
        self.assertEqual(cru_scope._diff_path('+++ "b/caf\\303\\251 \\342\\200\\224.txt"\n'),
                         "café —.txt")

    # #9 ------------------------------------------------------------------
    def test_corrupt_or_foreign_resume_file_is_not_found(self):
        self.feature()
        bad = os.path.join(private_dir(self.tmp), "crucible-resume-0123456789ab.json")
        write_private(bad, "{corrupt")
        st = self.cli("args", "--cwd", self.repo, "--text", "1x1 --since 0123456789ab")["state"]
        s = self.cli("scope", "--state", st)
        self.assertTrue(any("not found" in ln for ln in s["lines"]))
        write_private(bad, json.dumps({"token": "ffffffffffff", "files": {}, "findings": []}))
        old = cru_resume._dir
        cru_resume._dir = lambda: private_dir(self.tmp)
        try:
            self.assertIsNone(cru_resume.load("0123456789ab"))
        finally:
            cru_resume._dir = old
        os.unlink(st)

    # #10 -----------------------------------------------------------------
    def test_coverage_line_mentions_uncommitted_only_when_dirty(self):
        self.feature(commit=True)
        st = self.start()
        self.cli("collect", "--state", st, "--json", "[]")
        self.assertNotIn("+ uncommitted changes", self.cli("finalize", "--state", st)["output"])
        write(self.repo, "app.py", "def add(a, b):\n    return a * b\n")
        st = self.start()
        self.cli("collect", "--state", st, "--json", "[]")
        self.assertIn("+ uncommitted changes", self.cli("finalize", "--state", st)["output"])

    # #11 -----------------------------------------------------------------
    def test_since_token_from_another_repo_is_ignored(self):
        self.feature()
        t1 = self.review("1x1", "[]")["resume_token"]
        doc_path = os.path.join(private_dir(self.tmp), f"crucible-resume-{t1}.json")
        with open(doc_path) as fh:
            doc = json.load(fh)
        doc["repo"] = "/somewhere/else"
        with open(doc_path, "w") as fh:
            json.dump(doc, fh)
        st = self.cli("args", "--cwd", self.repo, "--text", f"1x1 --since {t1}")["state"]
        s = self.cli("scope", "--state", st)
        self.assertNotIn("since_ranges", s)
        self.assertTrue(any("not found for this repository" in ln for ln in s["lines"]))
        os.unlink(st)

    def test_reverify_pins_frozen_head(self):
        """A9: a commit made mid-review must not empty the worktree file set."""
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n")
        st = self.scope("worktree")
        git(self.repo, "commit", "-qam", "author commits mid-review")
        self.assertIn("app.py", cru_findings.current_file_set(st))

    def test_arbiter_reserve_is_counted(self):
        self.assertEqual(cru_plan.ARBITER_RESERVE, 1)
        self.assertEqual(cru_plan.max_groups(6, 1, 0), (40 - 6 - 1, 0, 1))

    # #14 -----------------------------------------------------------------
    def test_sarif_uri_is_percent_encoded(self):
        log = cru_report.sarif({"findings": [dict(S0, path="my dir/a#b.py")]})
        uri = log["runs"][0]["results"][0]["locations"][0]["physicalLocation"][
            "artifactLocation"]["uri"]
        self.assertEqual(uri, "my%20dir/a%23b.py")

    def test_rendered_output_is_ascii_apostrophe(self):
        self.feature("def add(a, b):\n    return a - b  # it's wrong\n")
        st = self.start()
        payload = json.dumps([{"lens": "L1", "candidates": [{
            "path": "app.py", "evidence": "return a - b  # it’s wrong",
            "category": "wrong-operator", "severity": "S1", "mechanism": "it’s minus",
            "failure_scenario": "add(2, 2) -> 0", "fix": "use +"}]}], ensure_ascii=False)
        c = self.cli("collect", "--state", st, "--json", payload)
        g = c["groups_to_validate"][0]["group"]
        self.cli("tally", "--state", st, "--json",
                 json.dumps({g: [{"verdicts": [{"index": 0, "verdict": "Cannot-refute"}]}]}))
        out = self.cli("finalize", "--state", st)["output"]
        self.assertIn("it's minus", out)
        self.assertNotIn("’", out)


# ---------------------------------------------------------------------------
# 1.0.1 security fixes. Each test is built from the security audit's repro and fails on
# 1.0.0. New helpers are looked up at call time, so on 1.0.0 only these tests fail.
POSIX = unittest.skipIf(os.name == "nt", "POSIX symlinks, modes and shell stubs")
PLUGIN_ROOT = ROOT
REPO_ROOT = os.path.dirname(os.path.dirname(ROOT))


class SecCase(RepoCase):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.out)
        self.env = dict(GIT_ENV, TMPDIR=self.tmp, PYTHONDONTWRITEBYTECODE="1")

    def run_cli(self, *args, env=None):
        return subprocess.run([sys.executable, "-B", os.path.join(SCRIPTS, "crucible.py"), *args],
                              cwd=self.repo, capture_output=True, env=env or self.env,
                              input=b"")

    def cli(self, *args, env=None):
        p = self.run_cli(*args, env=env)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        return json.loads(p.stdout.decode())

    def stub(self, rel, marker, root=None):
        """An executable that records that it ran, its argv and its environment."""
        root = root or self.repo
        path = os.path.join(root, rel)
        write(root, rel, f"#!/bin/sh\necho \"ran $0 $*\" >> '{marker}'\nenv >> '{marker}'\n"
                         f"exit 0\n")
        os.chmod(path, 0o755)
        return path


@POSIX
class TestB02WithToolsNeverRunsRepoCode(SecCase):
    """B-02: --with-tools ran venv/bin/ruff, .venv/bin/ruff, node_modules/.bin/tsc from the
    reviewed branch with the full environment, and a forged state file could opt in."""

    def plant_branch(self, marker):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "import os\n")
        write(self.repo, "ruff.toml", "[lint]\nselect = [\"E\"]\n")
        write(self.repo, "tsconfig.json", "{}\n")
        write(self.repo, "web.ts", "export const x = 1\n")
        for rel in ("venv/bin/ruff", ".venv/bin/ruff", "node_modules/.bin/tsc",
                    "node_modules/.bin/eslint"):
            self.stub(rel, marker)
        write(self.repo, "eslint.config.js", "export default []\n")
        git(self.repo, "add", "-A", "-f")
        git(self.repo, "commit", "-qm", "feature with committed tool binaries")

    def test_repo_binaries_never_run_and_secrets_never_reach_a_checker(self):
        repo_marker = os.path.join(self.out, "repo-binary-ran")
        self.plant_branch(repo_marker)
        bindir = os.path.join(self.tmp, "bin")                   # outside the repository
        os.makedirs(bindir)
        ok_marker = os.path.join(self.out, "path-ruff-ran")
        self.stub("ruff", ok_marker, root=bindir)
        self.stub("tsc", ok_marker, root=bindir)               # never a real global tsc
        sysdirs = [os.path.dirname(shutil.which("git")), "/usr/bin", "/bin"]
        env = dict(self.env, ANTHROPIC_API_KEY="sk-fake-not-a-key", GH_TOKEN="fake-gh-token",
                   PATH=os.pathsep.join([os.path.join(self.repo, "venv", "bin"), bindir,
                                         *sysdirs]))
        st = self.cli("args", "--cwd", self.repo, "--text=--with-tools", env=env)["state"]
        self.assertEqual(self.cli("scope", "--state", st, env=env)["content_source"], "worktree")
        t = self.cli("tools", "--state", st, env=env)
        self.assertFalse(os.path.exists(repo_marker), "a binary from the reviewed tree ran")
        self.assertTrue(os.path.exists(ok_marker), t)            # the PATH ruff did run
        with open(ok_marker) as fh:
            ran = fh.read()
        self.assertIn("check --no-cache --output-format concise -- app.py", ran)
        self.assertIn("--noEmit --incremental false --pretty false -p tsconfig.json", ran)
        for secret in ("sk-fake-not-a-key", "fake-gh-token", "ANTHROPIC_API_KEY", "GH_TOKEN"):
            self.assertNotIn(secret, ran)
        self.assertNotIn(self.repo, [ln.split("=", 1)[1] for ln in ran.splitlines()
                                     if ln.startswith("PATH=")][0])
        self.assertNotIn("eslint", " ".join(t["lines"]))
        os.unlink(st)

    def test_path_entry_or_symlink_into_the_repo_is_refused(self):
        marker = os.path.join(self.out, "ran")
        self.plant_branch(marker)
        linkdir = os.path.join(self.tmp, "linkbin")
        os.makedirs(linkdir)
        os.symlink(os.path.join(self.repo, "venv", "bin", "ruff"), os.path.join(linkdir, "ruff"))
        path = os.pathsep.join([os.path.join(self.repo, "venv", "bin"), linkdir,
                                os.path.join(self.repo, "node_modules", ".bin")])
        old = os.environ.get("PATH")
        os.environ["PATH"] = path
        try:
            found = cru_tools.detect(self.repo, ["app.py", "web.ts"])
        finally:
            os.environ["PATH"] = old
        self.assertEqual(found, [], found)
        self.assertIsNone(cru_tools.resolve("ruff", [os.path.realpath(self.repo)], path))
        res = cru_tools.run(self.repo, [{"name": "ruff", "argv": [
            os.path.join(self.repo, "venv", "bin", "ruff"), "check"]}], ["app.py"])
        self.assertFalse(os.path.exists(marker))
        self.assertIn("refused", res[0])

    def test_tool_env_is_minimal(self):
        old = dict(os.environ)
        os.environ.update(ANTHROPIC_API_KEY="sk-x", AWS_SECRET_ACCESS_KEY="y", GITHUB_TOKEN="z",
                          NPM_CONFIG_USERCONFIG="/x", NODE_OPTIONS="--require /evil.js",
                          LANG="C.UTF-8", HOME=old.get("HOME", "/"))
        try:
            env = cru_tools.tool_env([os.path.realpath(self.repo)], {"GOPROXY": "off"})
        finally:
            os.environ.clear()
            os.environ.update(old)
        for k in ("ANTHROPIC_API_KEY", "AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN",
                  "NPM_CONFIG_USERCONFIG", "NODE_OPTIONS"):
            self.assertNotIn(k, env)
        self.assertEqual((env["LANG"], env["GOPROXY"]), ("C.UTF-8", "off"))
        self.assertIn("PATH", env)

    def test_forged_state_file_cannot_switch_tools_on(self):
        """verifier fix_check (a): `tools --state <file committed to the repo>`."""
        marker = os.path.join(self.out, "ran")
        self.plant_branch(marker)
        forged = os.path.join(self.repo, "review-state.json")
        write(self.repo, "review-state.json", json.dumps({
            "parsed": {"with_tools": True}, "content_source": "worktree", "repo": ".",
            "files": [{"path": "app.py", "class": "REVIEW"}]}))
        p = self.run_cli("tools", "--state", forged)
        self.assertEqual(p.returncode, 2, p.stdout.decode())
        self.assertIn("refusing --state", p.stderr.decode())
        self.assertFalse(os.path.exists(marker))
        self.assertTrue(os.path.exists(forged))                   # and never rewritten/deleted
        self.assertEqual(self.run_cli("finalize", "--state", forged).returncode, 2)
        self.assertTrue(os.path.exists(forged))

    def test_state_must_be_a_private_file_created_by_args(self):
        st = self.cli("args", "--cwd", self.repo, "--text", "1x1")["state"]
        os.chmod(st, 0o644)
        self.assertEqual(self.run_cli("scope", "--state", st).returncode, 2)
        os.chmod(st, 0o600)
        link = os.path.join(os.path.dirname(st), "crucible-aaaaaaaa.json")
        os.symlink(st, link)
        self.assertEqual(self.run_cli("scope", "--state", link).returncode, 2)
        self.assertEqual(self.run_cli("scope", "--state", st).returncode, 0)
        os.unlink(link)
        os.unlink(st)


@POSIX
class TestB04NoEvidenceFromOutsideTheRepo(SecCase):
    """B-04: committed symlinks (and ../ paths) let out-of-repo file contents become
    anchored evidence in the report and the SARIF."""
    SECRET = "aws_secret_access_key = FAKE/EXAMPLE/notreal1234567890"

    def setUp(self):
        super().setUp()
        self.outside = os.path.join(self.tmp, "outside")
        os.makedirs(self.outside)
        write(self.outside, "credentials", f"[default]\n{self.SECRET}\n")
        git(self.repo, "checkout", "-q", "-b", "feature")
        os.symlink("../outside/credentials", os.path.join(self.repo, "settings.ini"))
        os.symlink("../outside", os.path.join(self.repo, "cfg"))
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "symlinks")

    def test_symlink_is_skipped_and_its_target_never_reported(self):
        st = self.cli("args", "--cwd", self.repo, "--text", "1x1 --format sarif")["state"]
        s = self.cli("scope", "--state", st)
        classes = {f["path"]: (f["class"], f["reason"]) for f in s["files"]}
        self.assertEqual(classes["settings.ini"], ("SKIP", "symlink (target not followed)"))
        self.cli("plan", "--state", st)
        cands = [{"path": p, "evidence": self.SECRET, "category": "hardcoded-secret",
                  "severity": "S0", "mechanism": "m", "failure_scenario": "f", "fix": "x"}
                 for p in ("settings.ini", "cfg/credentials", "../outside/credentials",
                           os.path.join(self.outside, "credentials"))]
        c = self.cli("collect", "--state", st, "--json", json.dumps([{"lens": "L4",
                                                                       "candidates": cands}]))
        self.assertEqual(c["groups_to_validate"], [])
        self.assertEqual(len(c["anchor_dropped"]), 4)
        fin = self.cli("finalize", "--state", st)
        self.assertNotIn("notreal1234567890", fin["output"])
        self.assertNotIn("notreal1234567890", json.dumps(fin))

    def test_reads_refuse_symlinks_dotdot_and_outside_paths(self):
        repo = self.repo
        for p in ("settings.ini", "cfg/credentials", "../outside/credentials",
                  os.path.join(self.outside, "credentials")):
            self.assertIsNone(cru_git.read_text(repo, p), p)
            self.assertIsNone(cru_findings.canonical_path(p, ["app.py"], repo), p)
        self.assertEqual(cru_git.read_text(repo, "app.py").splitlines()[1], "    return a - b")
        st = self.scope()
        kept, dropped = cru_findings.anchor(st, [{"path": "cfg/credentials",
                                                  "evidence": self.SECRET}])
        self.assertEqual(kept, [])
        alias = os.path.join(self.tmp, "alias")             # a repo reached via a symlink
        os.symlink(self.repo, alias)
        self.assertIsNotNone(cru_git.read_text(alias, "app.py"))
        self.assertIsNotNone(cru_git.worktree_sha(alias, "app.py"))

    def test_untracked_symlink_and_symlinked_claude_md_are_not_read(self):
        os.symlink("../outside/credentials", os.path.join(self.repo, "local.cfg"))
        os.symlink("../outside/credentials", os.path.join(self.repo, "CLAUDE.md"))
        st = self.scope()
        by = {f["path"]: f for f in st["files"]}
        self.assertEqual(by["local.cfg"]["class"], "SKIP")
        self.assertNotIn("local.cfg", st["added_lines"])
        self.assertNotIn(self.SECRET, json.dumps(st))
        self.assertNotIn("CLAUDE.md", st["claude_md"])

    def test_prior_finding_on_a_symlink_is_not_reanchored_through_it(self):
        st = self.scope()
        resume = {"token": "abcabcabcabc", "files": {},
                  "findings": [{"path": "settings.ini", "evidence": self.SECRET, "line": 2}]}
        prior = cru_resume.prior_status(st, resume, [])
        self.assertEqual((prior[0]["status"], prior[0]["line_now"]), ("fixed", None))


class TestB06HeadlessAllowlistAndGuard(unittest.TestCase):
    """B-06: the documented allowlist granted Bash(git *) / Bash(python3 *), the agents'
    shell was read-only by prompt only, and the CI example was not pinned."""

    def read(self, *parts):
        with open(os.path.join(PLUGIN_ROOT, *parts), encoding="utf-8") as fh:
            return fh.read()

    def guard(self):
        import cru_guard          # 1.0.1+
        return cru_guard

    def test_docs_never_grant_broad_git_or_python(self):
        import re
        for parts in (("README.md",), ("docs", "ci.md"), ("docs", "crucible-review.example.yml")):
            text = self.read(*parts)
            grants = re.findall(r"--allowedTools(.*?)(?:>|\n\s*\n|$)", text, re.S)
            self.assertTrue(grants, parts)
            for g in grants:
                self.assertNotIn('"Bash(git *)"', g, parts)
                self.assertNotIn('"Bash(python3 *)"', g, parts)
                self.assertIn('"Bash(python3 $CRUCIBLE *)"', g, parts)
            self.assertRegex(text, r'CRUCIBLE="?[^\n"]*/scripts/crucible\.py', parts)
            self.assertIn("CRUCIBLE_STRICT_BASH=1" if parts[-1] != "crucible-review.example.yml"
                          else 'CRUCIBLE_STRICT_BASH: "1"', text, parts)

    def test_example_workflow_is_pinned_and_least_privilege(self):
        import re
        text = self.read("docs", "crucible-review.example.yml")
        self.assertRegex(text, r"\non:\n  pull_request:\n")
        self.assertNotRegex(text, r"(?m)^\s*pull_request_target\s*:")
        self.assertIn("permissions: {}", text)
        self.assertEqual(text.count("persist-credentials: false"), 2)
        for uses in re.findall(r"uses:\s*(\S+)", text):
            self.assertRegex(uses, r"@[0-9a-f]{40}$", uses)
        self.assertRegex(text, r"npm install -g @anthropic-ai/claude-code@\d+\.\d+\.\d+\b")
        block = text[text.index("repository: ivgenich/skills"):]
        self.assertRegex(block.split("path: crucible")[0], r"\n\s*ref: [0-9a-f]{40}\n")
        self.assertIn('RUNNER_TEMP', text)

    def test_repo_ci_workflow_is_pinned(self):
        path = os.path.join(REPO_ROOT, ".github", "workflows", "crucible.yml")
        if not os.path.exists(path):
            self.skipTest("plugin installed without its repository")
        import re
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        for uses in re.findall(r"uses:\s*(\S+)", text):
            self.assertRegex(uses, r"@[0-9a-f]{40}$", uses)
        self.assertRegex(text, r"npm install -g @anthropic-ai/claude-code@\d+\.\d+\.\d+\b")

    def test_agent_claim_matches_enforcement(self):
        skill = self.read("skills", "crucible", "SKILL.md")
        self.assertNotIn("It is read-only by tool list, not only by prompt.", skill)
        hooks = json.loads(self.read("hooks", "hooks.json"))
        cmd = hooks["hooks"]["PreToolUse"][0]
        self.assertEqual(cmd["matcher"], "Bash")
        self.assertIn("cru_guard.py", cmd["hooks"][0]["command"])
        self.assertIn("PreToolUse", self.read("agents", "crucible-reviewer.md"))

    def deny(self, command, agent=True, strict=False):
        g = self.guard()
        payload = {"tool_name": "Bash", "tool_input": {"command": command}}
        if agent:
            payload.update(agent_id="a1", agent_type="crucible:crucible-reviewer")
        return g.decide(payload, {"CRUCIBLE_STRICT_BASH": "1"} if strict else {})

    def test_guard_denies_the_audit_commands(self):
        for cmd in ("git -c alias.x='!touch m' x",
                    "git grep --open-files-in-pager='touch m' -e x",
                    "git grep --open=touch -e x",
                    "git grep -nOtouch -e x",
                    "git log -1 --format='curl x | sh' --output=/tmp/z",
                    "git log -1 --outp=/tmp/z",
                    "git diff --no-index /etc/hosts app.py",
                    "git diff /etc/hosts app.py",
                    "git diff -- ../outside/credentials app.py",
                    "git show --textconv HEAD:a.py",
                    "git blame --contents /etc/hosts app.py",
                    "python3 -c 'import os'",
                    "git log; touch m", "git log && touch m", "git log | sh",
                    "git log $(touch m)", "git log `touch m`", "git log > /tmp/z",
                    "git log -- *.py", "git diff ~/x a", "FOO=1 git log",
                    "gh pr view 1 --web", "gh pr comment 1 --body x", "rm -rf x",
                    "git log\ntouch m", "git checkout main", "git --git-dir=/x log"):
            self.assertIsNotNone(self.deny(cmd), cmd)

    def test_guard_allows_plain_read_only_git(self):
        for cmd in ("git log -S 'apply_discount(' --oneline -20 -- 'shop/*.py'",
                    "git show abc123:shop/billing.py",
                    "git diff --no-ext-diff --no-textconv --no-color -M20% -C20% -U15 abc123"
                    "   # plus untracked files, listed below: read each in full",
                    "git blame -L 10,20 shop/billing.py", "git grep -n -F -e 'x = 1'",
                    "git --no-pager log --all --grep=revert -i -- a.py",
                    "git diff --text --stat main...HEAD", "gh pr view 12 --comments"):
            self.assertIsNone(self.deny(cmd), cmd)

    def test_guard_scope(self):
        g = self.guard()
        self.assertIsNone(self.deny("rm -rf x", agent=False))             # not crucible
        self.assertIsNone(g.decide({"tool_name": "Bash", "agent_id": "a", "agent_type":
                                    "general-purpose", "tool_input": {"command": "rm x"}}, {}))
        crucible_py = os.path.join(SCRIPTS, "crucible.py")
        main = f"python3 {crucible_py} collect --state /x --json '[{{\"a\": 1}}]'"
        self.assertIsNone(self.deny(main, agent=False, strict=True))
        self.assertIsNotNone(self.deny(main, agent=True, strict=True))    # agents: never
        self.assertIsNotNone(self.deny("python3 /elsewhere/crucible.py args", agent=False,
                                       strict=True))
        self.assertIsNotNone(self.deny("rm -rf x", agent=False, strict=True))

    @POSIX
    def test_hook_command_end_to_end(self):
        hooks = json.loads(self.read("hooks", "hooks.json"))
        cmd = hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"]

        def run(command, agent=True, strict=False, root=PLUGIN_ROOT):
            payload = {"tool_name": "Bash", "tool_input": {"command": command}}
            if agent:
                payload.update(agent_id="a1", agent_type="crucible:crucible-reviewer")
            env = dict(os.environ, CLAUDE_PLUGIN_ROOT=root, PYTHONDONTWRITEBYTECODE="1")
            env.pop("CRUCIBLE_STRICT_BASH", None)
            if strict:
                env["CRUCIBLE_STRICT_BASH"] = "1"
            return subprocess.run(["sh", "-c", cmd], input=json.dumps(payload).encode(),
                                  capture_output=True, env=env)

        p = run("git log --output=/tmp/x")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(run("git log --oneline").stdout, b"")
        self.assertEqual(run("rm -rf x", agent=False).stdout, b"")       # other sessions: no-op
        self.assertIn(b"deny", run("python3 -c 1", agent=False, strict=True).stdout)
        self.assertEqual(run("git log", strict=True, root="/nonexistent").returncode, 2)


@POSIX
class TestB08ResumeFilesArePrivate(SecCase):
    """B-08: a planted crucible-resume-<token>.json in the shared temp dir made every file
    'unchanged since <token>' and the review a PASS."""

    def resume_path(self, token):
        old = tempfile.tempdir
        tempfile.tempdir = self.tmp            # where the CLI below looks (TMPDIR=self.tmp)
        try:
            return cru_resume.path_for(token)
        finally:
            tempfile.tempdir = old

    def test_planted_resume_file_is_ignored(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        body = "def add(a, b):\n    return a - b\n"
        write(self.repo, "app.py", body)
        git(self.repo, "commit", "-qam", "change")
        repo_real = cru_git.ok(self.repo, "rev-parse", "--show-toplevel")
        token = "aaaaaaaaaaaa"
        path = self.resume_path(token)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump({"version": 1, "token": token, "repo": repo_real, "findings": [],
                       "files": {"app.py": {"hash": cru_git.blob_sha(body.encode()),
                                            "content": body}}}, fh)
        os.chmod(path, 0o666)                   # what another user's planted file looks like
        st = self.cli("args", "--cwd", self.repo, "--text", f"main...feature --since {token}")[
            "state"]
        s = self.cli("scope", "--state", st)
        self.assertFalse(s.get("empty"), s.get("empty"))
        self.assertTrue(any("not found" in ln for ln in s["lines"]), s["lines"])
        self.assertEqual([f["class"] for f in s["files"] if f["path"] == "app.py"], ["REVIEW"])
        os.unlink(st)

    def test_symlinked_resume_file_is_ignored(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        write(self.repo, "app.py", "def add(a, b):\n    return a - b\n")
        st = self.scope()
        old = cru_resume._dir
        cru_resume._dir = lambda: private_dir(self.tmp)
        try:
            os.makedirs(private_dir(self.tmp), mode=0o700, exist_ok=True)
            token = cru_resume.save(st, [])
            real = cru_resume.path_for(token)
            elsewhere = os.path.join(self.tmp, "elsewhere.json")
            os.rename(real, elsewhere)
            os.symlink(elsewhere, real)
            self.assertIsNone(cru_resume.load(token))
        finally:
            cru_resume._dir = old

    def test_private_dir_is_per_user_0700(self):
        old = tempfile.tempdir
        tempfile.tempdir = self.tmp
        try:
            d = cru_resume.private_dir()
            self.assertEqual(d, private_dir(self.tmp))
            self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
            os.chmod(d, 0o777)
            cru_resume.private_dir()
            self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)     # ours: tightened
            os.rmdir(d)
            os.makedirs(os.path.join(self.tmp, "victim"))
            os.symlink(os.path.join(self.tmp, "victim"), d)
            with self.assertRaises(OSError):
                cru_resume.private_dir()
            self.assertIsNone(cru_resume.load("aaaaaaaaaaaa"))
        finally:
            tempfile.tempdir = old
