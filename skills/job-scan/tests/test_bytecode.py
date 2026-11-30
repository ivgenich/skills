import testenv  # noqa: F401  (throwaway config and state before any script module loads)
"""No __pycache__ in the skill folder (JS-D4).

The model and the hooks run scripts/jobscan.py and scripts/guard.py straight from the installed
skill folder, without PYTHONDONTWRITEBYTECODE; a release tree once shipped the bytecode such a run
left behind. Each check runs a fresh interpreter on a copy of the folder with that variable unset.

    python3 tests/run_tests.py bytecode
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)


def pycache_dirs(root):
    return sorted(os.path.relpath(os.path.join(r, d), root)
                  for r, dirs, _ in os.walk(root) for d in dirs if d == "__pycache__")


class NoBytecode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-pyc-")
        self.skill = os.path.join(self.tmp, "job-scan")
        for sub in ("scripts", "tests"):
            shutil.copytree(os.path.join(SKILL, sub), os.path.join(self.skill, sub),
                            ignore=shutil.ignore_patterns("__pycache__"))
        self.env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
        self.env["JOBSCAN_CONFIG_DIR"] = os.path.join(self.tmp, "no-config")
        self.env["JOBSCAN_STATE_DIR"] = os.path.join(self.tmp, "state")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_py(self, args, stdin=b"", env=None, cwd=None):
        return subprocess.run([sys.executable] + args, input=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env or self.env, cwd=cwd or self.tmp, timeout=60)

    def run_script(self, script, *argv, stdin=b""):
        """Run a script as `python3 script` would, with bytecode going next to the sources (some
        Pythons, Apple's among them, set a pycache_prefix that would hide the problem)."""
        code = ("import runpy, sys; sys.pycache_prefix = None; sys.argv = sys.argv[1:]; "
                "runpy.run_path(sys.argv[0], run_name='__main__')")
        return self.run_py(["-c", code, script] + list(argv), stdin=stdin)

    def test_jobscan_cli_writes_no_bytecode(self):
        proc = self.run_script(os.path.join(self.skill, "scripts", "jobscan.py"), "status")
        self.assertIn(b"{", proc.stdout)   # it ran (status reports the missing config as JSON)
        self.assertEqual(pycache_dirs(self.skill), [])

    def test_guard_hook_writes_no_bytecode(self):
        proc = self.run_script(os.path.join(self.skill, "scripts", "guard.py"),
                               stdin=b'{"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {}}')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(pycache_dirs(self.skill), [])

    def test_testenv_stops_bytecode_even_when_inherited(self):
        # A child process that inherits JOBSCAN_TESTENV skipped testenv's setup block, which used to
        # be the only place that turned bytecode off.
        env = dict(self.env, JOBSCAN_TESTENV=self.tmp)
        code = ("import sys; sys.pycache_prefix = None; sys.path.insert(0, 'tests'); "
                "sys.dont_write_bytecode = True; import testenv; sys.dont_write_bytecode = False; "
                "import importlib; importlib.reload(testenv); import store, jsetup, scoring")
        proc = self.run_py(["-c", code], env=env, cwd=self.skill)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([d for d in pycache_dirs(self.skill) if d.startswith("scripts")], [])


if __name__ == "__main__":
    unittest.main()
