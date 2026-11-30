"""Where the config and the state live (jsconf): the JOBSCAN_CONFIG_DIR / JOBSCAN_STATE_DIR variables,
the --config-dir / --state-dir flags, the XDG defaults, and the rule that a run never mails the sample
profile's recipient and never falls back to config.example/ on its own."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
sys.path.insert(0, SCRIPTS)

import jsconf  # noqa: E402

JOBSCAN = os.path.join(SCRIPTS, "jobscan.py")
EXAMPLE = os.path.join(SKILL, "config.example")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-config-")
        self._env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args, cwd=None, env=None):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("JOBSCAN_", "XDG_"))}
        e.update({"HOME": self.tmp, "PYTHONDONTWRITEBYTECODE": "1"})
        e.update(env or {})
        p = subprocess.run([sys.executable, JOBSCAN] + list(args), cwd=cwd or self.tmp, env=e,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        return p.returncode, json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1]), p.stderr

    def own_config(self, recipient="me@inbox.test"):
        cfg = os.path.join(self.tmp, "my-config")
        shutil.copytree(EXAMPLE, cfg)
        with open(os.path.join(cfg, "profile.json"), encoding="utf-8") as f:
            prof = json.load(f)
        prof["recipient"] = recipient
        with open(os.path.join(cfg, "profile.json"), "w", encoding="utf-8") as f:
            json.dump(prof, f)
        return cfg


class TestDirectories(Base):
    def test_env_variables_win(self):
        os.environ["JOBSCAN_CONFIG_DIR"] = os.path.join(self.tmp, "c")
        os.environ["JOBSCAN_STATE_DIR"] = os.path.join(self.tmp, "s")
        self.assertEqual(jsconf.config_dir(), os.path.join(self.tmp, "c"))
        self.assertEqual(jsconf.state_dir(), os.path.join(self.tmp, "s"))

    def test_xdg_defaults(self):
        for k in ("JOBSCAN_CONFIG_DIR", "JOBSCAN_STATE_DIR"):
            os.environ.pop(k, None)
        os.environ["XDG_CONFIG_HOME"] = os.path.join(self.tmp, "xc")
        os.environ["XDG_STATE_HOME"] = os.path.join(self.tmp, "xs")
        self.assertEqual(jsconf.config_dir(), os.path.join(self.tmp, "xc", "job-scan"))
        self.assertEqual(jsconf.state_dir(), os.path.join(self.tmp, "xs", "job-scan"))
        for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
            os.environ.pop(k, None)
        os.environ["HOME"] = self.tmp
        self.assertEqual(jsconf.config_dir(), os.path.join(self.tmp, ".config", "job-scan"))
        self.assertEqual(jsconf.state_dir(), os.path.join(self.tmp, ".local", "state", "job-scan"))

    def test_relative_profile_paths_resolve_against_the_config_dir(self):
        os.environ["JOBSCAN_CONFIG_DIR"] = os.path.join(self.tmp, "c")
        self.assertEqual(jsconf.config_path("ledger.md"), os.path.join(self.tmp, "c", "ledger.md"))
        self.assertEqual(jsconf.config_path("/abs/ledger.md"), "/abs/ledger.md")
        self.assertEqual(jsconf.config_path(None, "cvs"), os.path.join(self.tmp, "c", "cvs"))

    def test_cli_flags_anywhere_and_relative_to_cwd(self):
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            rest = jsconf.apply_cli_dirs(["status", "--config-dir", "./cfg", "--state-dir=st", "--json"])
        finally:
            os.chdir(cwd)
        self.assertEqual(rest, ["status", "--json"])
        self.assertEqual(os.environ["JOBSCAN_CONFIG_DIR"], os.path.realpath(os.path.join(self.tmp, "cfg")))
        self.assertEqual(os.environ["JOBSCAN_STATE_DIR"], os.path.realpath(os.path.join(self.tmp, "st")))
        with self.assertRaises(ValueError):
            jsconf.apply_cli_dirs(["status", "--config-dir"])


class TestRecipient(Base):
    def test_the_sample_recipient_is_never_a_recipient(self):
        sample = jsconf.sample_recipient()
        self.assertTrue(sample.endswith("@example.com"))
        os.environ["JOBSCAN_CONFIG_DIR"] = self.tmp
        self.assertEqual(jsconf.recipient({"recipient": sample}), "")
        self.assertEqual(jsconf.recipient({"recipient": sample.upper()}), "")
        self.assertEqual(jsconf.recipient({"recipient": "a@example.net, b@example.net"}), "")
        self.assertEqual(jsconf.recipient({}), "")
        self.assertEqual(jsconf.recipient({"recipient": " Me@Inbox.TEST "}), "me@inbox.test")

    def test_placeholder_addresses_are_never_a_recipient(self):
        os.environ["JOBSCAN_CONFIG_DIR"] = self.tmp
        for bad in ("you@example.com", "dana@example.org", "dana@example.net", "x@mail.example.com",
                    "name@domain.com", "Name@acme.io", "your.name@acme.io", "firstname.lastname@acme.io",
                    "first.last@acme.io", "you@acme.io", "email@acme.io"):
            self.assertEqual(jsconf.recipient({"recipient": bad}), "", bad)
            self.assertTrue(jsconf.placeholder_reason(bad), bad)
        for ok in ("me@inbox.test", "dana.levi@acme.io", "nameless@acme.io", "examples@acme.io"):
            self.assertEqual(jsconf.recipient({"recipient": ok}), ok, ok)

    def test_config_example_itself_never_has_a_recipient(self):
        os.environ["JOBSCAN_CONFIG_DIR"] = EXAMPLE
        self.assertEqual(jsconf.recipient({"recipient": "me@inbox.test"}), "")


class TestNoSilentFallback(Base):
    def test_status_reads_the_sample_profile_through_the_flags(self):
        rc, out, err = self.run_cli("status", "--config-dir", "./cfg", "--state-dir", "./state",
                                    cwd=self._with_cfg_link())
        self.assertEqual(rc, 0, (out, err))
        self.assertNotIn("error", out)

    def _with_cfg_link(self):
        work = os.path.join(self.tmp, "work")
        os.makedirs(work)
        shutil.copytree(EXAMPLE, os.path.join(work, "cfg"))
        return work

    def test_a_run_with_the_sample_profile_stops_with_no_config(self):
        rc, out, _ = self.run_cli("run-start", "--mode", "manual", "--config-dir", EXAMPLE,
                                  "--state-dir", os.path.join(self.tmp, "state"))
        self.assertEqual(rc, 1)
        self.assertTrue(out["error"].startswith("no config:"), out)
        self.assertIn("recipient", out["error"])

    def test_a_copy_that_keeps_the_sample_address_stops_too(self):
        cfg = self.own_config(recipient=jsconf.sample_recipient())
        rc, out, _ = self.run_cli("run-start", "--mode", "manual", "--config-dir", cfg,
                                  "--state-dir", os.path.join(self.tmp, "state"))
        self.assertEqual(rc, 1)
        self.assertTrue(out["error"].startswith("no config:"), out)

    def test_no_config_directory_at_all(self):
        rc, out, err = self.run_cli("run-start", "--mode", "manual")        # HOME is empty: XDG default
        self.assertEqual(rc, 1)
        self.assertTrue(out["error"].startswith("no config:"), out)
        self.assertIn("/job-scan setup", out["error"])     # never "copy config.example/"
        self.assertNotIn("copy config.example", out["error"])
        self.assertNotIn(b"Traceback", err)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, ".local", "state", "job-scan", "state.db")))

    def test_an_own_config_starts_a_run(self):
        cfg = self.own_config()
        st = os.path.join(self.tmp, "state")
        rc, out, err = self.run_cli("run-start", "--mode", "manual", "--config-dir", cfg, "--state-dir", st)
        self.assertEqual(rc, 0, (out, err))
        self.assertEqual(out.get("recipient"), "me@inbox.test")
        rc, out, err = self.run_cli("run-fail", "--error", "test", "--config-dir", cfg, "--state-dir", st)
        self.assertEqual(rc, 0, (out, err))

    def test_a_locations_file_with_no_region_is_refused(self):
        # Without `region` every posting with a country code and every non-tier place is 'out':
        # status reports it and run-start refuses instead of a scan that delivers nothing.
        cfg = self.own_config()
        path = os.path.join(cfg, "locations.json")
        with open(path, encoding="utf-8") as f:
            loc = json.load(f)
        del loc["region"]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(loc, f)
        st = os.path.join(self.tmp, "state")
        rc, out, err = self.run_cli("run-start", "--mode", "manual", "--config-dir", cfg, "--state-dir", st)
        self.assertEqual(rc, 1, (out, err))
        self.assertTrue(out["error"].startswith("no config:"), out)
        self.assertIn("no search region", out["error"])
        rc, out, err = self.run_cli("status", "--config-dir", cfg, "--state-dir", st)
        self.assertEqual(rc, 0, (out, err))
        self.assertIn("no search region", json.dumps(out))


class TestConfigWarnings(Base):
    """status lists the keys a run does without (defaults in use); config.ok stays true."""

    def status_config(self, edit_profile=None, edit_locations=None):
        cfg = self.own_config()
        for name, fn in (("profile.json", edit_profile), ("locations.json", edit_locations)):
            if fn:
                path = os.path.join(cfg, name)
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                fn(d)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(d, f)
        rc, out, err = self.run_cli("status", "--config-dir", cfg, "--state-dir", os.path.join(self.tmp, "state"))
        self.assertEqual(rc, 0, (out, err))
        self.assertTrue(out["config"]["ok"], out["config"])
        return out["config"]["warnings"]

    def test_the_full_sample_has_no_warnings(self):
        self.assertEqual(self.status_config(), [])

    def test_legacy_locations_without_region(self):
        def legacy(d):
            d["israel_markers"] = ["israel"]
            del d["region"]
        w = self.status_config(edit_locations=legacy)
        self.assertEqual(len(w), 1, w)
        self.assertIn('no "region" block', w[0])

    def test_missing_work_week(self):
        w = self.status_config(edit_profile=lambda p: p.pop("work_week"))
        self.assertEqual(w, ["profile.json has no work_week: Mon-Fri is in use"])

    def test_missing_exclude_sender_domains(self):
        w = self.status_config(edit_profile=lambda p: p["mail"].pop("exclude_sender_domains"))
        self.assertEqual(len(w), 1, w)
        self.assertIn("mail.exclude_sender_domains", w[0])
        self.assertIn("medium.com", w[0])

    def test_missing_recruiter_terms(self):
        w = self.status_config(edit_profile=lambda p: p["mail"].pop("recruiter_terms"))
        self.assertEqual(len(w), 1, w)
        self.assertIn("mail.recruiter_terms", w[0])
        self.assertIn("position, role", w[0])

    def test_no_mail_block_at_all(self):
        w = self.status_config(edit_profile=lambda p: p.pop("mail"))
        self.assertEqual(sorted(x.split(":")[0] for x in w),
                         ["profile.json has no mail.exclude_sender_domains", "profile.json has no mail.recruiter_terms"])


def hook_commands() -> list:
    """The `command: >-` folded scalars of SKILL.md's hooks (a tiny reader: no YAML library)."""
    with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as f:
        lines = f.read().split("---", 2)[1].splitlines()
    out, i = [], 0
    while i < len(lines):
        if lines[i].strip() == "command: >-":
            ind = len(lines[i]) - len(lines[i].lstrip())
            body, i = [], i + 1
            while i < len(lines) and lines[i].strip() and len(lines[i]) - len(lines[i].lstrip()) > ind:
                body.append(lines[i].strip())
                i += 1
            out.append(" ".join(body))
        else:
            i += 1
    return out


class TestHookFindsTheGuard(Base):
    """The hook finds scripts/guard.py whether the skill runs as a plugin (CLAUDE_PLUGIN_ROOT), a
    personal skill (~/.claude/skills/job-scan) or a project skill (CLAUDE_PROJECT_DIR), whether or
    not Claude Code substituted the variables; with no guard anywhere it fails closed (exit 2)."""

    def setUp(self):
        super().setUp()
        self.cmds = hook_commands()
        self.skill = os.path.join(self.tmp, "skill")
        os.makedirs(os.path.join(self.skill, "scripts"))
        with open(os.path.join(self.skill, "scripts", "guard.py"), "w") as f:
            f.write("import sys; sys.stdin.read(); print('GUARD ' + __file__)\n")

    def run_hook(self, cmd, **env):
        e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.join(self.tmp, "home"),
             "PYTHONDONTWRITEBYTECODE": "1"}
        e.update(env)
        return subprocess.run(["/bin/sh", "-c", cmd], input=b"{}", env=e, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30)

    def test_three_hooks_same_command(self):
        self.assertEqual(len(self.cmds), 3)
        self.assertEqual(len(set(self.cmds)), 1)

    def test_every_install_mode(self):
        cmd = self.cmds[0]
        guard = os.path.join(self.skill, "scripts", "guard.py")
        home_skill = os.path.join(self.tmp, "home2", ".claude", "skills")
        os.makedirs(home_skill)
        os.symlink(self.skill, os.path.join(home_skill, "job-scan"))
        proj = os.path.join(self.tmp, "proj", ".claude", "skills")
        os.makedirs(proj)
        os.symlink(self.skill, os.path.join(proj, "job-scan"))
        cases = [
            (cmd.replace("${CLAUDE_SKILL_DIR}", self.skill), {}),                  # substituted skill dir
            (cmd.replace("${CLAUDE_PLUGIN_ROOT}", self.skill), {}),                # substituted plugin root
            (cmd, {"CLAUDE_PLUGIN_ROOT": self.skill}),                             # plugin root in the env
            (cmd, {"HOME": os.path.join(self.tmp, "home2")}),                      # personal skill
            (cmd, {"CLAUDE_PROJECT_DIR": os.path.join(self.tmp, "proj")}),         # project skill
        ]
        for c, env in cases:
            p = self.run_hook(c, **env)
            self.assertEqual(p.returncode, 0, (env, p.stderr))
            self.assertTrue(p.stdout.decode().startswith("GUARD "), (env, p.stdout))
            self.assertEqual(os.path.realpath(p.stdout.decode().split(" ", 1)[1].strip()), os.path.realpath(guard))

    def test_no_guard_anywhere_fails_closed(self):
        p = self.run_hook(self.cmds[0])
        self.assertEqual(p.returncode, 2)
        self.assertIn(b"scripts/guard.py not found", p.stderr)


if __name__ == "__main__":
    unittest.main()
