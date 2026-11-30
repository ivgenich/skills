"""Tests for scripts/cloud/state_sync.py (stdlib unittest; needs git on PATH for the git tests).

    python3 -m unittest discover -s tests/cloud -v
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True   # no __pycache__ in the skill folder (state_sync and friends)
# `unittest discover -s tests/cloud` caches the first test module before it can run this line.
if globals().get("__cached__"):
    import os as _os
    for _p in (__cached__, _os.path.dirname(__cached__)):
        try:
            (_os.remove if _p == __cached__ else _os.rmdir)(_p)
        except OSError:
            pass

import io
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts", "cloud"))
import state_sync as S  # noqa: E402

HAVE_GIT = shutil.which("git") is not None


def make_db(path: str, jobs: int = 3, user_version: int = 7) -> None:
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE jobs (job_key TEXT PRIMARY KEY, title TEXT, company TEXT);
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, what TEXT);
        CREATE INDEX jobs_company ON jobs(company);
    """)
    conn.executemany("INSERT INTO jobs VALUES (?,?,?)",
                     [("k%04d" % i, "Title 'quoted' %d" % i, "Co\n%d" % i) for i in range(jobs)])
    conn.execute("INSERT INTO meta VALUES ('x', 'y')")
    conn.execute("INSERT INTO events (what) VALUES ('a')")
    conn.execute("PRAGMA user_version=%d" % user_version)
    conn.commit()
    conn.close()


def read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def quiet(fn, *a, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*a, **kw)
    return rc, out.getvalue(), err.getvalue()


class DumpRestore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state)
        make_db(os.path.join(self.state, S.DB_NAME))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_round_trip_is_identical(self):
        r = S.dump(self.state)
        self.assertTrue(r["dumped"])
        first = read(os.path.join(self.state, S.DUMP_NAME))
        os.unlink(os.path.join(self.state, S.DB_NAME))
        r2 = S.restore(self.state)
        self.assertTrue(r2["restored"])
        self.assertEqual(r2["jobs"], 3)
        conn = sqlite3.connect(os.path.join(self.state, S.DB_NAME))
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 7)
        self.assertEqual(conn.execute("SELECT company FROM jobs WHERE job_key='k0001'").fetchone()[0], "Co\n1")
        conn.close()
        os.unlink(os.path.join(self.state, S.DUMP_NAME))
        S.dump(self.state)
        self.assertEqual(read(os.path.join(self.state, S.DUMP_NAME)), first)

    def test_unchanged_dump_is_not_rewritten(self):
        S.dump(self.state)
        self.assertEqual(S.dump(self.state)["reason"], "unchanged")

    def test_restore_keeps_existing_db(self):
        S.dump(self.state)
        self.assertFalse(S.restore(self.state)["restored"])

    def test_restore_without_dump(self):
        os.unlink(os.path.join(self.state, S.DB_NAME))
        r = S.restore(self.state)
        self.assertFalse(r["restored"])
        self.assertFalse(os.path.exists(os.path.join(self.state, S.DB_NAME)))

    def test_dump_without_db(self):
        os.unlink(os.path.join(self.state, S.DB_NAME))
        self.assertFalse(S.dump(self.state)["dumped"])

    def test_shrink_is_refused(self):
        os.unlink(os.path.join(self.state, S.DB_NAME))
        make_db(os.path.join(self.state, S.DB_NAME), jobs=400)
        S.dump(self.state)
        os.unlink(os.path.join(self.state, S.DB_NAME))
        make_db(os.path.join(self.state, S.DB_NAME), jobs=5)
        with self.assertRaises(S.SyncError):
            S.dump(self.state)
        self.assertTrue(S.dump(self.state, allow_shrink=True)["dumped"])

    def _dump_text(self):
        S.dump(self.state)
        os.unlink(os.path.join(self.state, S.DB_NAME))
        return read(os.path.join(self.state, S.DUMP_NAME))

    def _write_dump(self, text):
        with open(os.path.join(self.state, S.DUMP_NAME), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_truncated_dump_is_refused(self):
        text = self._dump_text()
        self._write_dump(text[: len(text) * 2 // 3])
        with self.assertRaises(S.SyncError) as cm:
            S.restore(self.state)
        self.assertIn("truncated", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.state, S.DB_NAME)))

    def test_empty_dump_is_refused(self):
        self._dump_text()
        self._write_dump("")
        with self.assertRaises(S.SyncError):
            S.restore(self.state)

    def test_rows_cut_from_the_middle_are_caught(self):
        lines = self._dump_text().split("\n")
        cut = [l for l in lines if not l.startswith('INSERT INTO "meta" VALUES(')]
        self.assertEqual(len(cut), len(lines) - 1)
        self._write_dump("\n".join(cut))
        with self.assertRaises(S.SyncError) as cm:
            S.restore(self.state)
        self.assertIn("declares", str(cm.exception))

    def test_per_table_floor(self):
        os.unlink(os.path.join(self.state, S.DB_NAME))
        make_db(os.path.join(self.state, S.DB_NAME), jobs=120)
        conn = sqlite3.connect(os.path.join(self.state, S.DB_NAME))
        conn.executemany("INSERT INTO events (what) VALUES (?)", [("e%d" % i,) for i in range(400)])
        conn.commit()
        conn.close()
        S.dump(self.state)
        conn = sqlite3.connect(os.path.join(self.state, S.DB_NAME))
        conn.execute("DELETE FROM jobs WHERE job_key > 'k0040'")   # jobs 120 -> 41, total 521 -> 442
        conn.commit()
        conn.close()
        with self.assertRaises(S.SyncError) as cm:
            S.dump(self.state)
        self.assertIn("table jobs", str(cm.exception))

    def test_invalid_utf8_text_still_dumps(self):
        conn = sqlite3.connect(os.path.join(self.state, S.DB_NAME))
        conn.execute("INSERT INTO meta VALUES ('bad', CAST(X'61FF62' AS TEXT))")
        conn.commit()
        conn.close()
        self.assertTrue(S.dump(self.state)["dumped"])
        os.unlink(os.path.join(self.state, S.DB_NAME))
        self.assertTrue(S.restore(self.state)["restored"])

    def test_broken_dump_leaves_no_db(self):
        with open(os.path.join(self.state, S.DUMP_NAME), "w") as fh:
            fh.write("CREATE TABLE x (a);\nINSERT INTO nope VALUES (1);\n")
        os.unlink(os.path.join(self.state, S.DB_NAME))
        with self.assertRaises((sqlite3.Error, S.SyncError)):
            S.restore(self.state)
        self.assertEqual([n for n in os.listdir(self.state) if n.endswith(".db")], [])


class Hooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "data")
        self.state = os.path.join(self.repo, "state")
        os.makedirs(self.state)
        os.makedirs(os.path.join(self.repo, "config"))
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.marker = os.path.join(self.tmp, "restore-failed")
        self.env = mock.patch.dict(os.environ, {
            "HOME": self.home, "JOBSCAN_DATA_LINK": os.path.join(self.tmp, "link"),
            "CLAUDE_PROJECT_DIR": self.repo, "CLAUDE_CODE_REMOTE": "true"})
        self.env.start()
        for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "JOBSCAN_STATE_BRANCH", "JOBSCAN_ALLOW_SHRINK"):
            os.environ.pop(k, None)
        self.mk = mock.patch.object(S, "FAIL_MARKER", self.marker)
        self.mk.start()

    def tearDown(self):
        self.mk.stop()
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_local_session_is_a_no_op(self):
        os.environ["CLAUDE_CODE_REMOTE"] = ""
        rc, out, _ = quiet(S.main, ["session-start"])
        self.assertEqual((rc, out), (0, ""))
        self.assertFalse(os.path.lexists(os.path.join(self.tmp, "link")))
        rc, out, _ = quiet(S.main, ["stop"])
        self.assertEqual((rc, out), (0, ""))

    def test_session_start_restores_and_links(self):
        make_db(os.path.join(self.state, S.DB_NAME))
        S.dump(self.state)
        os.unlink(os.path.join(self.state, S.DB_NAME))
        rc, out, _ = quiet(S.main, ["session-start"])
        self.assertEqual(rc, 0)
        self.assertIn("state restored", out)
        self.assertTrue(os.path.exists(os.path.join(self.state, S.DB_NAME)))
        self.assertEqual(os.path.realpath(os.path.join(self.tmp, "link")), os.path.realpath(self.repo))
        self.assertEqual(os.path.realpath(os.path.join(self.home, ".config", "job-scan")),
                         os.path.realpath(os.path.join(self.repo, "config")))
        self.assertEqual(os.path.realpath(os.path.join(self.home, ".local", "state", "job-scan")),
                         os.path.realpath(self.state))

    def test_links_never_replace_a_real_folder(self):
        real = os.path.join(self.home, ".config", "job-scan")
        os.makedirs(real)
        self.assertEqual(S._link(os.path.join(self.repo, "config"), real), "skipped (exists)")
        self.assertFalse(os.path.islink(real))

    def test_real_folder_at_the_link_fails_the_restore(self):
        os.makedirs(os.path.join(self.tmp, "link"))
        rc, out, _ = quiet(S.main, ["session-start"])
        self.assertEqual(rc, 0)
        self.assertIn("JOB-SCAN STATE RESTORE FAILED", out)
        self.assertIn("not a symlink", out)

    def test_guard_status(self):
        self.assertEqual(S.guard_status(self.state), "no run")
        os.makedirs(os.path.join(self.state, "runs", "20371201-080701", "extract"))
        self.assertEqual(S.guard_status(self.state), "absent")
        os.makedirs(os.path.join(self.state, "runs", "20371201-080701", "guard"))
        self.assertEqual(S.guard_status(self.state), "active")

    def test_failed_restore_blocks_the_commit(self):
        with open(os.path.join(self.state, S.DUMP_NAME), "w") as fh:
            fh.write("this is not sql;\n")
        rc, out, _ = quiet(S.main, ["session-start"])
        self.assertEqual(rc, 0)
        self.assertIn("JOB-SCAN STATE RESTORE FAILED", out)
        self.assertTrue(os.path.exists(self.marker))
        rc, out, err = quiet(S.main, ["stop", "--no-push"])
        self.assertEqual(rc, 1)
        self.assertIn("not committing", err)

    def test_stop_never_exits_2(self):
        # not a git checkout: a failure, reported as 1 (exit 2 would keep a Stop hook's session going)
        make_db(os.path.join(self.state, S.DB_NAME))
        rc, _, err = quiet(S.main, ["stop", "--no-push"])
        self.assertEqual(rc, 1)
        self.assertIn("not a git checkout", err)


@unittest.skipUnless(HAVE_GIT, "git not installed")
class GitFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.remote = os.path.join(self.tmp, "remote.git")
        self.repo = os.path.join(self.tmp, "data")
        self.state = os.path.join(self.repo, "state")
        self.marker = os.path.join(self.tmp, "restore-failed")
        env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
               "CLAUDE_CODE_REMOTE": "true", "CLAUDE_PROJECT_DIR": self.repo,
               "HOME": os.path.join(self.tmp, "home"), "JOBSCAN_DATA_LINK": os.path.join(self.tmp, "link")}
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        # As in Hooks.setUp: a developer's XDG dirs would otherwise get job-scan links into this
        # throwaway clone (left dangling after tearDown).
        for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "JOBSCAN_STATE_BRANCH"):
            os.environ.pop(k, None)
        self.mk = mock.patch.object(S, "FAIL_MARKER", self.marker)
        self.mk.start()
        self.run_git(self.tmp, "init", "-q", "--bare", "-b", "main", self.remote)
        self.run_git(self.tmp, "clone", "-q", self.remote, self.repo)
        os.makedirs(self.state)
        with open(os.path.join(self.repo, ".gitignore"), "w") as fh:
            fh.write("state/state.db\nstate/run.flag\nstate/fence.json\nstate/logs/\n")
        self.run_git(self.repo, "checkout", "-q", "-b", "main")
        self.run_git(self.repo, "add", "-A")
        self.run_git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "init")
        self.run_git(self.repo, "push", "-q", "origin", "main")

    def tearDown(self):
        self.mk.stop()
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_git(self, cwd, *args):
        return subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True).stdout

    def test_stop_commits_and_pushes_only_durable_files(self):
        make_db(os.path.join(self.state, S.DB_NAME))
        os.makedirs(os.path.join(self.state, "jd"))
        with open(os.path.join(self.state, "jd", "k0001.txt"), "w") as fh:
            fh.write("ad text\n")
        for f in ("run.flag", "fence.json"):
            with open(os.path.join(self.state, f), "w") as fh:
                fh.write("{}\n")
        rc, out, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0, err)
        self.assertIn('"pushed": "main"', out)
        files = self.run_git(self.tmp, "--git-dir", self.remote, "ls-tree", "-r", "--name-only", "main").split()
        self.assertIn("state/db.sql", files)
        self.assertIn("state/jd/k0001.txt", files)
        for f in ("state/state.db", "state/run.flag", "state/fence.json"):
            self.assertNotIn(f, files)
        rc, out, _ = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0)
        self.assertIn("no state changes", out)

    def test_stop_never_commits_payload_files(self):
        # runs/<run>/in/ (JSON the run wrote with the Write tool) stays out of the repository even
        # though this repo's .gitignore does not name it.
        make_db(os.path.join(self.state, S.DB_NAME))
        for sub in ("in", "extract"):
            os.makedirs(os.path.join(self.state, "runs", "20371011-080000", sub))
            with open(os.path.join(self.state, "runs", "20371011-080000", sub, "labels-1.json"), "w") as fh:
                fh.write("[]\n")
        rc, out, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0, err)
        files = self._remote_files("main")
        self.assertIn("state/runs/20371011-080000/extract/labels-1.json", files)
        self.assertNotIn("state/runs/20371011-080000/in/labels-1.json", files)

    def test_stop_never_commits_the_post_run_fence(self):
        # 1.0.1: STATE/postrun/<session>.json fences the session that ran; it is not durable state.
        make_db(os.path.join(self.state, S.DB_NAME))
        os.makedirs(os.path.join(self.state, "postrun"))
        with open(os.path.join(self.state, "postrun", "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d.json"), "w") as fh:
            fh.write("{}\n")
        rc, out, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0, err)
        files = self._remote_files("main")
        self.assertIn("state/db.sql", files)
        self.assertFalse([f for f in files if f.startswith("state/postrun")], files)

    def _remote_files(self, ref):
        return self.run_git(self.tmp, "--git-dir", self.remote, "ls-tree", "-r", "--name-only", ref).split()

    def _branches(self):
        return self.run_git(self.tmp, "--git-dir", self.remote, "for-each-ref", "--format=%(refname:short)",
                            "refs/heads").split()

    def test_stop_on_a_claude_branch_pushes_to_the_default_branch(self):
        self.run_git(self.repo, "checkout", "-q", "-b", "claude/session-abc")
        make_db(os.path.join(self.state, S.DB_NAME))
        rc, out, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0, err)
        self.assertIn('"pushed": "main"', out)
        self.assertIn("state/db.sql", self._remote_files("main"))
        self.assertNotIn("claude/session-abc", self._branches())

    def test_stop_on_a_detached_head_pushes_to_the_default_branch(self):
        self.run_git(self.repo, "checkout", "-q", "--detach")
        make_db(os.path.join(self.state, S.DB_NAME))
        rc, out, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0, err)
        self.assertIn("state/db.sql", self._remote_files("main"))

    def test_unknown_default_branch_goes_to_a_side_branch(self):
        self.run_git(self.tmp, "--git-dir", self.remote, "symbolic-ref", "HEAD", "refs/heads/nothing")
        subprocess.run(["git", "-C", self.repo, "symbolic-ref", "-d", "refs/remotes/origin/HEAD"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.run_git(self.repo, "checkout", "-q", "--detach")
        make_db(os.path.join(self.state, S.DB_NAME))
        rc, _, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 1)
        self.assertIn("claude/job-scan-state-", err)
        side = [b for b in self._branches() if b.startswith("claude/job-scan-state-")]
        self.assertEqual(len(side), 1)
        self.assertIn("state/db.sql", self._remote_files(side[0]))
        self.assertNotIn("state/db.sql", self._remote_files("main"))

    def test_concurrent_state_change_goes_to_a_side_branch(self):
        other = os.path.join(self.tmp, "other")
        self.run_git(self.tmp, "clone", "-q", self.remote, other)
        os.makedirs(os.path.join(other, "state"))
        make_db(os.path.join(other, "state", S.DB_NAME), jobs=7)
        S.dump(os.path.join(other, "state"))
        self.run_git(other, "add", "state/db.sql")
        self.run_git(other, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "commit", "-q", "-m", "other run")
        self.run_git(other, "push", "-q", "origin", "main")
        make_db(os.path.join(self.state, S.DB_NAME), jobs=9)
        rc, _, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 1)
        self.assertIn("not merging two state histories", err)
        self.assertIn("'k0006'", self.run_git(self.tmp, "--git-dir", self.remote, "show", "main:state/db.sql"))
        self.assertNotIn("'k0008'", self.run_git(self.tmp, "--git-dir", self.remote, "show", "main:state/db.sql"))
        side = [b for b in self._branches() if b.startswith("claude/job-scan-state-")]
        self.assertEqual(len(side), 1)

    def test_missing_dump_with_history_fails_the_restore(self):
        make_db(os.path.join(self.state, S.DB_NAME))
        self.assertEqual(quiet(S.main, ["stop"])[0], 0)
        self.run_git(self.repo, "rm", "-q", "state/db.sql")
        self.run_git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "oops")
        self.run_git(self.repo, "push", "-q", "origin", "main")
        fresh = os.path.join(self.tmp, "fresh")
        self.run_git(self.tmp, "clone", "-q", "--depth", "1", "file://" + self.remote, fresh)
        os.environ["CLAUDE_PROJECT_DIR"] = fresh
        rc, out, _ = quiet(S.main, ["session-start"])
        self.assertEqual(rc, 0)
        self.assertIn("JOB-SCAN STATE RESTORE FAILED", out)
        self.assertIn("missing but the repository history has one", out)

    def test_new_repo_without_dump_is_a_first_run(self):
        rc, out, _ = quiet(S.main, ["session-start"])
        self.assertIn("job-scan data repo ready: no db.sql", out)

    def test_stop_reports_the_guard(self):
        make_db(os.path.join(self.state, S.DB_NAME))
        os.makedirs(os.path.join(self.state, "runs", "20371201-080701", "guard"))
        rc, out, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0, err)
        self.assertIn("guard: active", out)
        self.assertNotIn("state/runs/20371201-080701/guard", " ".join(self._remote_files("main")))

    def test_state_branch_from_a_shallow_clone(self):
        os.environ["JOBSCAN_STATE_BRANCH"] = "claude/state"
        make_db(os.path.join(self.state, S.DB_NAME), jobs=4)
        self.assertEqual(quiet(S.main, ["stop"])[0], 0)       # first state lands on claude/state
        for i in range(3):                                    # main moves on with config commits
            with open(os.path.join(self.repo, "note%d.txt" % i), "w") as fh:
                fh.write("x\n")
            self.run_git(self.repo, "add", "-A", "--", "note%d.txt" % i)
            self.run_git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "n")
            self.run_git(self.repo, "push", "-q", "origin", "HEAD:refs/heads/main")
        fresh = os.path.join(self.tmp, "fresh")
        self.run_git(self.tmp, "clone", "-q", "--depth", "1", "--branch", "main", "file://" + self.remote, fresh)
        self.assertTrue(os.path.exists(os.path.join(fresh, ".git", "shallow")))
        os.environ["CLAUDE_PROJECT_DIR"] = fresh
        rc, out, err = quiet(S.main, ["session-start"])
        self.assertIn("4 jobs", out, err)
        self.assertTrue(os.path.exists(os.path.join(fresh, "note2.txt")))

    def test_stop_rebases_over_a_concurrent_push(self):
        other = os.path.join(self.tmp, "other")
        self.run_git(self.tmp, "clone", "-q", self.remote, other)
        os.makedirs(os.path.join(other, "config"))
        with open(os.path.join(other, "config", "profile.json"), "w") as fh:
            fh.write("{}\n")
        self.run_git(other, "add", "-A")
        self.run_git(other, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "commit", "-q", "-m", "cfg")
        self.run_git(other, "push", "-q", "origin", "main")
        make_db(os.path.join(self.state, S.DB_NAME))
        rc, out, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0, err)
        files = self.run_git(self.tmp, "--git-dir", self.remote, "ls-tree", "-r", "--name-only", "main").split()
        self.assertIn("config/profile.json", files)
        self.assertIn("state/db.sql", files)

    def test_next_session_restores_what_stop_pushed(self):
        make_db(os.path.join(self.state, S.DB_NAME), jobs=9)
        self.assertEqual(quiet(S.main, ["stop"])[0], 0)
        fresh = os.path.join(self.tmp, "fresh")
        self.run_git(self.tmp, "clone", "-q", self.remote, fresh)
        os.environ["CLAUDE_PROJECT_DIR"] = fresh
        rc, out, _ = quiet(S.main, ["session-start"])
        self.assertEqual(rc, 0)
        self.assertIn("9 jobs", out)

    def test_state_branch_mode_keeps_main_clean(self):
        os.environ["JOBSCAN_STATE_BRANCH"] = "claude/state"
        # run 1: no state branch yet
        self.assertEqual(quiet(S.main, ["session-start"])[0], 0)
        make_db(os.path.join(self.state, S.DB_NAME), jobs=4)
        rc, out, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0, err)
        self.assertIn('"pushed": "claude/state"', out)
        # the owner changes config on main in between
        other = os.path.join(self.tmp, "other")
        self.run_git(self.tmp, "clone", "-q", self.remote, other)
        os.makedirs(os.path.join(other, "config"))
        with open(os.path.join(other, "config", "watchlist.json"), "w") as fh:
            fh.write("[]\n")
        self.run_git(other, "add", "-A")
        self.run_git(other, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "commit", "-q", "-m", "cfg")
        self.run_git(other, "push", "-q", "origin", "main")
        # run 2: fresh clone of main
        fresh = os.path.join(self.tmp, "fresh")
        self.run_git(self.tmp, "clone", "-q", self.remote, fresh)
        os.environ["CLAUDE_PROJECT_DIR"] = fresh
        rc, out, err = quiet(S.main, ["session-start"])
        self.assertIn("4 jobs", out, err)
        self.assertTrue(os.path.exists(os.path.join(fresh, "config", "watchlist.json")))
        conn = sqlite3.connect(os.path.join(fresh, "state", S.DB_NAME))
        conn.execute("INSERT INTO jobs VALUES ('new', 't', 'c')")
        conn.commit()
        conn.close()
        rc, out, err = quiet(S.main, ["stop"])
        self.assertEqual(rc, 0, err)
        main_files = self.run_git(self.tmp, "--git-dir", self.remote, "ls-tree", "-r", "--name-only", "main").split()
        self.assertNotIn("state/db.sql", main_files)
        dump = self.run_git(self.tmp, "--git-dir", self.remote, "show", "claude/state:state/db.sql")
        self.assertIn("'new'", dump)


class GitFlowIsolation(unittest.TestCase):
    @unittest.skipUnless(HAVE_GIT, "git not installed")
    def test_setup_drops_developer_xdg_dirs(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(outside, "c"),
                                          "XDG_STATE_HOME": os.path.join(outside, "s")}):
            flow = GitFlow("test_stop_commits_and_pushes_only_durable_files")
            flow.setUp()
            try:
                self.assertNotIn("XDG_CONFIG_HOME", os.environ)
                self.assertNotIn("XDG_STATE_HOME", os.environ)
            finally:
                flow.tearDown()
            self.assertEqual(os.environ.get("XDG_CONFIG_HOME"), os.path.join(outside, "c"))


if __name__ == "__main__":
    unittest.main()
