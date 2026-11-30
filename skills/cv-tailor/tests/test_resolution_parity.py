"""Resolution parity: cv-tailor finds the same ledger and the same CV folder as job-scan.

Under each combination of settings below, job-scan's scoring.ledger_path() and jobscan.cvs_dir()
must return exactly the paths cv-tailor's cvconfig.ledger_path() and cvconfig.cv_dir() return.
Each side runs in its own child process (python -I -B) with a scratch HOME and only the
variables of that case, so nothing reads the real home folder or the calling shell's settings.

It needs job-scan beside cv-tailor (../job-scan, as in the published skills repo and in a work
folder holding both); it skips when job-scan is absent.

    python3 -m unittest tests/test_resolution_parity.py        (from the skill folder)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CVT_SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
JS_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(HERE)), "job-scan", "scripts")
HAVE_JS = all(os.path.exists(os.path.join(JS_SCRIPTS, f)) for f in ("scoring.py", "jobscan.py", "jsconf.py"))

PROBE = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
out = {}
try:
    if sys.argv[2] == "job-scan":
        import scoring, jobscan
        out = {"ledger": scoring.ledger_path(), "cvs": jobscan.cvs_dir()}
    else:
        import cvconfig
        out = {"ledger": cvconfig.ledger_path(), "cvs": cvconfig.cv_dir()}
except Exception as e:
    out = {"error": "%s: %s" % (type(e).__name__, e)}
print(json.dumps(out))
"""


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


@unittest.skipUnless(HAVE_JS, "job-scan is not beside cv-tailor (../job-scan/scripts)")
class ResolutionParity(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="cvt-parity-"))
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def probe(self, side: str, env: dict, cwd: str) -> dict:
        base = {"HOME": self.home, "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "LANG": "C.UTF-8"}
        base.update(env)
        scripts = JS_SCRIPTS if side == "job-scan" else CVT_SCRIPTS
        p = subprocess.run([sys.executable, "-I", "-B", "-c", PROBE, scripts, side],
                           capture_output=True, text=True, env=base, cwd=cwd)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def both(self, env: dict, cwd: str | None = None):
        cwd = cwd or self.root
        return self.probe("job-scan", env, cwd), self.probe("cv-tailor", env, cwd)

    def assertSame(self, env: dict, want: dict, cwd: str | None = None):
        js, cvt = self.both(env, cwd)
        self.assertNotIn("error", js, js)
        self.assertEqual(js, cvt, "job-scan %s != cv-tailor %s under %s" % (js, cvt, env))
        self.assertEqual(cvt, want)

    # The default config dir needs a profile.json for job-scan (it refuses to run without one).
    def default_cfg(self, profile=None) -> str:
        cfg = os.path.join(self.home, ".config", "job-scan")
        write_json(os.path.join(cfg, "profile.json"), profile or {})
        return cfg

    def test_defaults(self):
        cfg = self.default_cfg()
        self.assertSame({}, {"ledger": os.path.join(cfg, "ledger.md"), "cvs": os.path.join(cfg, "cvs")})

    def test_jobscan_config_dir(self):
        cfg = os.path.join(self.root, "cfg")
        write_json(os.path.join(cfg, "profile.json"), {})
        self.assertSame({"JOBSCAN_CONFIG_DIR": cfg},
                        {"ledger": os.path.join(cfg, "ledger.md"), "cvs": os.path.join(cfg, "cvs")})

    def test_jobscan_config_dir_relative(self):
        write_json(os.path.join(self.root, "rel", "profile.json"), {})
        cfg = os.path.join(self.root, "rel")
        self.assertSame({"JOBSCAN_CONFIG_DIR": "rel"},
                        {"ledger": os.path.join(cfg, "ledger.md"), "cvs": os.path.join(cfg, "cvs")},
                        cwd=self.root)

    def test_jobscan_config_dir_tilde(self):
        cfg = os.path.join(self.home, "jobs")
        write_json(os.path.join(cfg, "profile.json"), {})
        self.assertSame({"JOBSCAN_CONFIG_DIR": "~/jobs"},
                        {"ledger": os.path.join(cfg, "ledger.md"), "cvs": os.path.join(cfg, "cvs")})

    def test_xdg_config_home(self):
        cfg = os.path.join(self.root, "xdg", "job-scan")
        write_json(os.path.join(cfg, "profile.json"), {})
        self.assertSame({"XDG_CONFIG_HOME": os.path.join(self.root, "xdg")},
                        {"ledger": os.path.join(cfg, "ledger.md"), "cvs": os.path.join(cfg, "cvs")})

    def test_config_dir_beats_xdg(self):
        cfg = os.path.join(self.root, "cfg")
        write_json(os.path.join(cfg, "profile.json"), {})
        write_json(os.path.join(self.root, "xdg", "job-scan", "profile.json"), {})
        self.assertSame({"JOBSCAN_CONFIG_DIR": cfg, "XDG_CONFIG_HOME": os.path.join(self.root, "xdg")},
                        {"ledger": os.path.join(cfg, "ledger.md"), "cvs": os.path.join(cfg, "cvs")})

    def test_jobscan_ledger_env(self):
        cfg = self.default_cfg({"ledger_path": "facts/ledger.md"})
        led = os.path.join(self.root, "elsewhere", "facts.md")
        self.assertSame({"JOBSCAN_LEDGER": led}, {"ledger": led, "cvs": os.path.join(cfg, "cvs")})

    def test_jobscan_ledger_env_tilde(self):
        cfg = self.default_cfg()
        self.assertSame({"JOBSCAN_LEDGER": "~/facts.md"},
                        {"ledger": os.path.join(self.home, "facts.md"), "cvs": os.path.join(cfg, "cvs")})

    def test_profile_ledger_path_relative(self):
        cfg = self.default_cfg({"ledger_path": "facts/ledger.md"})
        self.assertSame({}, {"ledger": os.path.join(cfg, "facts", "ledger.md"), "cvs": os.path.join(cfg, "cvs")})

    def test_profile_ledger_path_absolute(self):
        led = os.path.join(self.root, "abs", "ledger.md")
        cfg = self.default_cfg({"ledger_path": led})
        self.assertSame({}, {"ledger": led, "cvs": os.path.join(cfg, "cvs")})

    def test_profile_ledger_path_tilde(self):
        cfg = self.default_cfg({"ledger_path": "~/notes/ledger.md"})
        self.assertSame({}, {"ledger": os.path.join(self.home, "notes", "ledger.md"),
                             "cvs": os.path.join(cfg, "cvs")})

    def test_jobscan_cvs_env(self):
        cfg = self.default_cfg({"cv_dir": "my-cvs"})
        cvs = os.path.join(self.root, "CVs")
        self.assertSame({"JOBSCAN_CVS": cvs}, {"ledger": os.path.join(cfg, "ledger.md"), "cvs": cvs})

    def test_profile_cv_dir_relative(self):
        cfg = self.default_cfg({"cv_dir": "my-cvs"})
        self.assertSame({}, {"ledger": os.path.join(cfg, "ledger.md"), "cvs": os.path.join(cfg, "my-cvs")})

    def test_profile_cv_dir_absolute(self):
        cvs = os.path.join(self.root, "Visible CVs")
        cfg = self.default_cfg({"cv_dir": cvs})
        self.assertSame({}, {"ledger": os.path.join(cfg, "ledger.md"), "cvs": cvs})

    def test_everything_set(self):
        cfg = os.path.join(self.root, "cfg")
        write_json(os.path.join(cfg, "profile.json"), {"ledger_path": "x.md", "cv_dir": "y"})
        led, cvs = os.path.join(self.root, "L.md"), os.path.join(self.root, "C")
        self.assertSame({"JOBSCAN_CONFIG_DIR": cfg, "XDG_CONFIG_HOME": os.path.join(self.root, "xdg"),
                         "JOBSCAN_LEDGER": led, "JOBSCAN_CVS": cvs}, {"ledger": led, "cvs": cvs})

    def test_profile_paths_under_config_dir_env(self):
        cfg = os.path.join(self.root, "cfg")
        write_json(os.path.join(cfg, "profile.json"), {"ledger_path": "x.md", "cv_dir": "y"})
        self.assertSame({"JOBSCAN_CONFIG_DIR": cfg},
                        {"ledger": os.path.join(cfg, "x.md"), "cvs": os.path.join(cfg, "y")})

    def test_no_profile_json(self):
        # job-scan refuses to run without a profile.json (its setup writes one); cv-tailor then
        # falls back to <config>/ledger.md. When job-scan does answer, it must agree.
        cfg = os.path.join(self.root, "empty-cfg")
        os.makedirs(cfg)
        js, cvt = self.both({"JOBSCAN_CONFIG_DIR": cfg})
        self.assertEqual(cvt, {"ledger": os.path.join(cfg, "ledger.md"), "cvs": os.path.join(cfg, "cvs")})
        if "error" not in js:
            self.assertEqual(js, cvt)

    def test_never_the_documents_folder(self):
        self.default_cfg()
        _, cvt = self.both({})
        for v in cvt.values():
            self.assertNotIn("Documents", v)


if __name__ == "__main__":
    unittest.main()
