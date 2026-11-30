"""v1.15 plugin-level guard hooks (JS-D2): the skill's frontmatter hooks register only in the process
that invoked the skill, so a `claude --resume`d run session had no guard. hooks/hooks.json runs the
guard in every session with --plugin-hook: it fences only a session the live run already holds and
is a no-op everywhere else.

Run: python3 tests/run_tests.py plugin_hooks
"""
from __future__ import annotations

import json
import os
import stat
import subprocess

from test_guard import CMD, GUARD, OTHER, PY, SID, SKILL_DIR, GuardBase  # noqa: E402

HOOKS = os.path.join(SKILL_DIR, "hooks", "hooks.json")
EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
with open(HOOKS, encoding="utf-8") as _fh:
    PLUGIN_CMD = json.load(_fh)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
FAKE_PY = '#!/bin/sh\necho started >> "$MARK"\ncat >/dev/null\nexit 0\n'


class PluginHooksFile(GuardBase):
    def test_hooks_json_runs_the_guard_in_plugin_mode_on_every_event(self):
        with open(HOOKS, encoding="utf-8") as fh:
            cfg = json.load(fh)
        self.assertEqual(sorted(cfg["hooks"]), sorted(EVENTS))
        for event in EVENTS:
            (entry,) = cfg["hooks"][event]
            self.assertEqual(entry["matcher"], "*")
            (hook,) = entry["hooks"]
            self.assertEqual(hook["command"], PLUGIN_CMD)
            self.assertIn('exec python3 "$G" --plugin-hook', hook["command"])
            # A plugin hook runs in every session: a crash there must not block unrelated work.
            self.assertNotIn("onFailure", hook)

    def test_the_command_runs_as_written(self):
        cmd = json.load(open(HOOKS, encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.write_flag()      # bound to SID
        ev = self.event("PreToolUse", "Bash", {"command": CMD + " tailor-prep --job-key 0123456789abcdef"})
        proc = subprocess.run(["/bin/sh", "-c", cmd], input=json.dumps(ev).encode(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=dict(self.env(), CLAUDE_PLUGIN_ROOT=SKILL_DIR), timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")


class PluginMode(GuardBase):
    def call(self, payload, raw=None, plugin=True):
        args = [PY, GUARD] + (["--plugin-hook"] if plugin else [])
        proc = subprocess.run(args, input=(raw if raw is not None else json.dumps(payload)).encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env(), timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        out = proc.stdout.decode().strip()
        return json.loads(out) if out else None

    def frontmatter_pre(self, tool, tin, session=SID):
        return self.call(self.event("PreToolUse", tool, tin, session=session), plugin=False)

    def test_no_run_is_a_no_op(self):
        self.assertAllowed(self.bash(CMD + " tailor-prep --job-key 0123456789abcdef"))
        self.assertAllowed(self.pre("WebFetch", {"url": "https://x.y"}))

    def test_a_resumed_run_session_stays_fenced(self):
        # run-start --session-id SID bound the run; the resumed process has no frontmatter hooks.
        self.write_flag(session=SID, mode="manual")
        self.assertDenied(self.bash(CMD + " tailor-prep --job-key 0123456789abcdef"), "not available")
        self.assertDenied(self.bash(CMD + " setup-show"), "not available")
        self.assertDenied(self.pre("Skill", {"skill": "cv-tailor"}))
        self.assertAllowed(self.bash(CMD + " status"))
        self.assertAllowed(self.pre("Read", {"file_path": "/etc/hosts"}))

    def test_other_sessions_are_never_touched_or_bound(self):
        self.write_flag(session=None, mode="manual")          # a run whose session id is unknown
        self.assertAllowed(self.pre("WebFetch", {"url": "https://x.y"}, session=OTHER))
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, "guard", "session")))
        # the frontmatter hook of the session that runs the skill still binds it and fences it
        self.assertDenied(self.frontmatter_pre("WebFetch", {"url": "https://x.y"}, session=SID))
        self.assertDenied(self.pre("WebFetch", {"url": "https://x.y"}, session=SID))
        self.assertAllowed(self.pre("WebFetch", {"url": "https://x.y"}, session=OTHER))

    def test_members_are_fenced(self):
        self.write_flag(session=SID, mode="manual")
        os.makedirs(os.path.join(self.run_dir, "guard"), exist_ok=True)
        with open(os.path.join(self.run_dir, "guard", "member_" + OTHER), "w") as fh:
            fh.write("x")
        self.assertDenied(self.pre("WebFetch", {"url": "https://x.y"}, session=OTHER))

    def test_unreadable_flag_is_left_to_the_fail_closed_hooks(self):
        self.write_flag(raw="{not json")
        self.assertAllowed(self.pre("WebFetch", {"url": "https://x.y"}, session=OTHER))
        self.assertDenied(self.frontmatter_pre("WebFetch", {"url": "https://x.y"}, session=OTHER))

    def test_fence(self):
        self.write_fence(session=SID)
        self.assertDenied(self.pre("Read", {"file_path": "/etc/hosts"}, session=SID), "fenced")
        self.assertAllowed(self.pre("Read", {"file_path": "/etc/hosts"}, session=OTHER))
        self.write_fence(raw="{broken")                       # names no session
        self.assertAllowed(self.pre("Read", {"file_path": "/etc/hosts"}, session=OTHER))
        self.assertDenied(self.frontmatter_pre("Read", {"file_path": "/etc/hosts"}, session=OTHER))

    def test_unreadable_hook_input_is_ignored(self):
        self.write_flag(session=SID)
        self.assertIsNone(self.call(None, raw="not json"))


class PluginHookPrecheck(GuardBase):
    """JS-F2: the hooks.json command starts python only when there is job-scan state to guard, exits
    0 (never 2) when guard.py or python3 is missing, and resolves STATE exactly as jsconf.state_dir."""

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "fakebin")
        os.makedirs(self.bin)
        with open(os.path.join(self.bin, "python3"), "w") as fh:
            fh.write(FAKE_PY)
        os.chmod(os.path.join(self.bin, "python3"), 0o755)
        self.mark = os.path.join(self.tmp, "python-started")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)

    def base_env(self, path=None, **extra):
        env = {"PATH": path or (self.bin + ":/usr/bin:/bin"), "HOME": self.home, "MARK": self.mark,
               "CLAUDE_PLUGIN_ROOT": SKILL_DIR, "PYTHONDONTWRITEBYTECODE": "1"}
        env.update(extra)
        return env

    def run_cmd(self, env, event=None):
        ev = event or self.event("PreToolUse", "WebFetch", {"url": "https://x.y"})
        proc = subprocess.run(["/bin/sh", "-c", PLUGIN_CMD], input=json.dumps(ev).encode(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, timeout=30)
        return proc.returncode, proc.stdout.decode(), proc.stderr.decode()

    def started(self):
        return os.path.exists(self.mark)

    def flag_in(self, state):
        os.makedirs(state, exist_ok=True)
        with open(os.path.join(state, "run.flag"), "w") as fh:
            fh.write(json.dumps({"run_id": "20371011-0800-a1b2", "mode": "manual", "session_id": SID}))

    def jsconf_state(self, env):
        code = "import sys; sys.path.insert(0, %r); import jsconf; print(jsconf.state_dir())" % os.path.join(SKILL_DIR, "scripts")
        env = {k: v for k, v in env.items() if k != "PATH"}
        return subprocess.run([PY, "-B", "-c", code], stdout=subprocess.PIPE, env=env, check=True,
                              timeout=30).stdout.decode().strip()

    def test_no_state_never_starts_python(self):
        self.assertEqual(self.run_cmd(self.base_env(JOBSCAN_STATE_DIR=self.state)), (0, "", ""))
        self.assertFalse(self.started())
        self.assertEqual(self.run_cmd(self.base_env()), (0, "", ""))    # the XDG default, which is empty
        self.assertFalse(self.started())

    def test_missing_guard_exits_0_even_during_a_live_run(self):
        self.write_flag()
        for env in (self.base_env(JOBSCAN_STATE_DIR=self.state, CLAUDE_PLUGIN_ROOT=os.path.join(self.tmp, "gone dir")),
                    dict(os.environ, JOBSCAN_STATE_DIR=self.state, CLAUDE_PLUGIN_ROOT=os.path.join(self.tmp, "gone dir"))):
            self.assertEqual(self.run_cmd(env), (0, "", ""))
        self.assertFalse(self.started())

    def test_no_python_on_path_exits_0(self):
        self.write_flag()
        empty = os.path.join(self.tmp, "emptybin")
        os.makedirs(empty)
        self.assertEqual(self.run_cmd(self.base_env(path=empty, JOBSCAN_STATE_DIR=self.state)), (0, "", ""))

    def test_a_live_run_or_fence_starts_python(self):
        self.write_flag()
        self.assertEqual(self.run_cmd(self.base_env(JOBSCAN_STATE_DIR=self.state))[0], 0)
        self.assertTrue(self.started())
        os.remove(self.mark)
        self.remove_flag()
        self.write_fence(session=SID)
        self.run_cmd(self.base_env(JOBSCAN_STATE_DIR=self.state))
        self.assertTrue(self.started())

    def test_state_dir_resolution_matches_jsconf(self):
        xdg = os.path.join(self.tmp, "xdg state")
        cases = [
            (self.base_env(XDG_STATE_HOME=xdg), os.path.join(xdg, "job-scan")),
            (self.base_env(), os.path.join(self.home, ".local", "state", "job-scan")),
            (self.base_env(JOBSCAN_STATE_DIR="~/st dir", XDG_STATE_HOME=xdg), os.path.join(self.home, "st dir")),
            (self.base_env(JOBSCAN_STATE_DIR="", XDG_STATE_HOME=""), os.path.join(self.home, ".local", "state", "job-scan")),
        ]
        for env, want in cases:
            with self.subTest(want=want):
                self.assertEqual(self.jsconf_state(env), want)
                if os.path.exists(self.mark):
                    os.remove(self.mark)
                self.run_cmd(env)
                self.assertFalse(self.started(), "started python with no state at %s" % want)
                self.flag_in(want)
                self.run_cmd(env)
                self.assertTrue(self.started(), "did not see the run.flag at %s" % want)
                os.remove(os.path.join(want, "run.flag"))

    def test_a_dotdot_after_a_symlink_in_jobscan_state_dir_still_starts_python(self):
        # JS-R2: jsconf collapses `lnk/..` lexically, the shell resolves it through the link, so the
        # pre-check looked in another folder and never started the guard (fail-open).
        real = os.path.join(self.tmp, "real", "sub")
        os.makedirs(real)
        os.symlink(real, os.path.join(self.tmp, "lnk"))
        env = self.base_env(JOBSCAN_STATE_DIR=os.path.join(self.tmp, "lnk", "..", "st5"))
        want = self.jsconf_state(env)
        self.assertEqual(want, os.path.join(self.tmp, "st5"))
        self.flag_in(want)
        self.assertEqual(self.run_cmd(env)[0], 0)
        self.assertTrue(self.started(), "missed the run.flag at %s" % want)

    def test_a_live_run_is_still_fenced_through_the_real_command(self):
        self.write_flag(session=SID, mode="manual")
        env = dict(os.environ, JOBSCAN_STATE_DIR=self.state, CLAUDE_PLUGIN_ROOT=SKILL_DIR)
        rc, out, err = self.run_cmd(env, self.event("PreToolUse", "WebFetch", {"url": "https://x.y"}))
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
        rc, out, err = self.run_cmd(env, self.event("PreToolUse", "WebFetch", {"url": "https://x.y"}, session=OTHER))
        self.assertEqual((rc, out), (0, ""), err)


class NoFcntl(GuardBase):
    """JS-F2: without fcntl (Windows) the guard's no-op path still exits 0 quietly."""

    def run_without_fcntl(self, args, payload):
        code = ("import runpy, sys; sys.modules['fcntl'] = None; sys.argv = [%r] + %r; "
                "runpy.run_path(%r, run_name='__main__')" % (GUARD, args, GUARD))
        return subprocess.run([PY, "-B", "-c", code], input=json.dumps(payload).encode(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=self.env(), timeout=30)

    def test_no_op_without_fcntl(self):
        ev = self.event("PreToolUse", "Read", {"file_path": "/etc/hosts"})
        for args in (["--plugin-hook"], []):
            proc = self.run_without_fcntl(args, ev)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""), args)
        self.write_flag(session=SID)
        proc = self.run_without_fcntl(["--plugin-hook"], self.event("PreToolUse", "Read", {"file_path": "/x"}, session=OTHER))
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""))


class PluginModeDamage(GuardBase):
    """JS-F1: in --plugin-hook mode a session not shown to be the run's is never denied, whatever
    state the run's folder is in; the run's own session still is."""

    WEB = ("WebFetch", {"url": "https://x.y"})
    call = PluginMode.call

    def setUp(self):
        super().setUp()
        self.write_flag(session=SID, mode="manual")
        self.gdir = os.path.join(self.run_dir, "guard")
        os.makedirs(self.gdir)
        self._chmod = []

    def tearDown(self):
        for p, mode in reversed(self._chmod):
            os.chmod(p, mode)
        super().tearDown()

    def lock(self, path):
        self._chmod.append((path, stat.S_IMODE(os.stat(path).st_mode)))
        os.chmod(path, 0)

    def check(self, bound_denied=True):
        self.assertAllowed(self.pre(*self.WEB, session=OTHER))
        self.assertIsNone(self.call(self.event("PostToolUse", "Read", {"file_path": "/x"}, session=OTHER,
                                               tool_response="x")))
        if bound_denied:
            self.assertDenied(self.pre(*self.WEB, session=SID))

    def test_session_file_not_utf8(self):
        with open(os.path.join(self.gdir, "session"), "wb") as fh:
            fh.write(b"\xff\xfe\x00junk")
        self.check()

    def test_session_is_a_directory(self):
        os.makedirs(os.path.join(self.gdir, "session"))
        self.check()

    def test_guard_dir_unreadable(self):
        self.lock(self.gdir)
        self.check()

    def test_guard_path_is_a_file(self):
        os.rmdir(self.gdir)
        with open(self.gdir, "w") as fh:
            fh.write("x")
        self.check()

    def test_unreadable_run_flag(self):
        self.lock(os.path.join(self.state, "run.flag"))
        self.check(bound_denied=False)     # names no session: left to the frontmatter hooks

    def test_unreadable_fence(self):
        self.write_fence(session=SID)
        self.lock(os.path.join(self.state, "fence.json"))
        self.check()

    def test_unreadable_state_dir(self):
        self.write_fence(session=SID)
        self.lock(self.state)
        self.check(bound_denied=False)

    def test_malformed_stdin(self):
        for raw in ("not json", "[1, 2]", '{"session_id": 5, "hook_event_name": "PreToolUse"}', "\xff"):
            with self.subTest(raw=raw):
                self.assertIsNone(self.call(None, raw=raw))

    def test_an_expired_flag_never_fences_another_session(self):
        self.write_flag(session=SID, minutes=-24 * 60, mode="manual")   # abandoned a day ago
        self.check()   # the run's own session stays guarded until run-fail (v1.13); nobody else is
