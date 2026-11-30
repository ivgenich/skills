"""Tests for scripts/cloud/vendor_skill.sh (needs bash and git).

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

import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts", "cloud", "vendor_skill.sh")


@unittest.skipUnless(shutil.which("bash") and shutil.which("git"), "bash and git required")
class VendorSkill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src = os.path.join(self.tmp, "skills", "job-scan")
        for d in ("scripts/cloud", "tests", "evals", "config", "scripts/__pycache__"):
            os.makedirs(os.path.join(self.src, d))
        files = {"SKILL.md": "---\nname: job-scan\n---\n", "scripts/jobscan.py": "print(1)\n",
                 "scripts/cloud/state_sync.py": "x\n", "tests/test_x.py": "", "evals/e.json": "{}",
                 "config/profile.json": '{"recipient": "me@example.invalid"}', "scripts/__pycache__/a.pyc": ""}
        for rel, text in files.items():
            with open(os.path.join(self.src, rel), "w") as fh:
                fh.write(text)
        self.repo = os.path.join(self.tmp, "data")
        os.makedirs(self.repo)
        subprocess.run(["git", "init", "-q", self.repo], check=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, *args):
        return subprocess.run(["bash", SCRIPT] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True)

    def test_copies_the_skill_without_tests_config_or_caches(self):
        p = self.run_script(self.src, self.repo)
        self.assertEqual(p.returncode, 0, p.stderr)
        dest = os.path.join(self.repo, ".claude", "skills", "job-scan")
        self.assertTrue(os.path.isfile(os.path.join(dest, "SKILL.md")))
        self.assertTrue(os.path.isfile(os.path.join(dest, "scripts", "cloud", "state_sync.py")))
        self.assertTrue(os.path.isfile(os.path.join(dest, "VENDORED.txt")))
        for gone in ("tests", "evals", "config", "scripts/__pycache__"):
            self.assertFalse(os.path.exists(os.path.join(dest, gone)), gone)
        leftovers = [n for n in os.listdir(os.path.join(self.repo, ".claude", "skills")) if n != "job-scan"]
        self.assertEqual(leftovers, [])

    def test_replaces_an_older_copy(self):
        self.assertEqual(self.run_script(self.src, self.repo).returncode, 0)
        stale = os.path.join(self.repo, ".claude", "skills", "job-scan", "old.py")
        with open(stale, "w") as fh:
            fh.write("")
        self.assertEqual(self.run_script(self.src, self.repo).returncode, 0)
        self.assertFalse(os.path.exists(stale))

    def test_refuses_another_skill(self):
        with open(os.path.join(self.src, "SKILL.md"), "w") as fh:
            fh.write("---\nname: other\n---\n")
        p = self.run_script(self.src, self.repo)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("not the job-scan skill", p.stderr)

    def test_vendored_txt_never_carries_remote_credentials(self):
        # 1.0.1 (JS-2): a checkout cloned with a token in its https remote must not commit the token.
        git = ["git", "-C", self.src, "-c", "user.name=t", "-c", "user.email=t@users.noreply.github.com"]
        subprocess.run(["git", "init", "-q", self.src], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "x"], check=True)
        cases = {
            "https://dana:ghp_FAKEexampleTOKEN0000000000000000000000@github.test/dana/skills.git":
                "https://github.test/dana/skills.git",
            "HTTPS://user:p@ss:w0rd@Host.test:8443/o/r.git?access_token=SECRET#frag": "HTTPS://Host.test:8443/o/r.git",
            "git+ssh://git@github.test/o/r.git": "git+ssh://github.test/o/r.git",
            "git@github.test:o/r.git": "git@github.test:o/r.git",
        }
        for remote, want in cases.items():
            with self.subTest(remote=remote):
                subprocess.run(["git", "-C", self.src, "remote", "remove", "origin"], stderr=subprocess.DEVNULL)
                subprocess.run(["git", "-C", self.src, "remote", "add", "origin", remote], check=True)
                p = self.run_script(self.src, self.repo)
                self.assertEqual(p.returncode, 0, p.stderr)
                with open(os.path.join(self.repo, ".claude", "skills", "job-scan", "VENDORED.txt")) as fh:
                    text = fh.read()
                self.assertIn("source:   %s\n" % want, text)
                for secret in ("ghp_", "p@ss", "w0rd", "SECRET", "frag"):
                    self.assertNotIn(secret, text)

    def test_refuses_a_non_repository(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.assertNotEqual(self.run_script(self.src, plain).returncode, 0)


if __name__ == "__main__":
    unittest.main()
