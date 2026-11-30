import testenv  # noqa: F401  (throwaway config and state before any script module loads)
"""1.0.1 review round 2, each built from the verifier's reproduction (every test here fails on the
first 1.0.1 candidate):

* JS-1 residual: the user-only actions (a change of the digest recipient, `unfence`) are confirmed
  only by an answer typed at the controlling terminal (/dev/tty, stdin a tty). No command-line flag
  confirms anything, so shell tricks that slip a flag past the guard (`--confirm-recip${X}ient-change`,
  `$'\\x2d'-confirm-...`, `unf${X}ence`) achieve nothing. Defence in depth: in every session the guard
  sees, a Bash command naming jobscan.py or jsetup.py may not hold shell expansion or operators
  ($ ` \\ ! | < > ; & newline, $'...'), apart from one trailing quoted heredoc.
* JS-4 follow-up: tailor-prep and tailor-input hand cv-tailor only a link cv-tailor will fetch (https,
  default port, a DNS host name, not localhost/.local/an IP literal); anything else is `paste`.

    python3 tests/run_tests.py v101_round2
"""
import importlib.util
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
for _p in (SCRIPTS, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jobscan as J  # noqa: E402
import jsconf  # noqa: E402
import jsetup as JSET  # noqa: E402
from test_guard import CMD, GUARD, JOBSCAN, OTHER, PY, SID, GuardBase  # noqa: E402
from test_tailorprep import TailorEnv, posting  # noqa: E402

JSQ = '"%s"' % JOBSCAN
JSETUP = os.path.join(SCRIPTS, "jsetup.py")


def run_on_a_terminal(argv, answer, env, timeout=60):
    """Run argv with a real pseudo-terminal as its stdin and controlling terminal (pty.fork), wait
    for the prompt, type `answer` and Enter, and return (exit status, everything it printed)."""
    import pty
    pid, fd = pty.fork()
    if pid == 0:   # the child: the pty is now stdin/stdout/stderr and the controlling terminal
        try:
            os.execve(argv[0], argv, env)
        finally:
            os._exit(127)
    out, typed, deadline = b"", False, time.time() + timeout
    try:
        while time.time() < deadline:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:    # EIO: the child closed the terminal
                    break
                if not chunk:
                    break
                out += chunk
            if not typed and b": " in out.rsplit(b"\n", 1)[-1]:
                os.write(fd, answer.encode() + b"\n")
                typed = True
    finally:
        _, status = os.waitpid(pid, 0)
        os.close(fd)
    return os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else status >> 8, \
        out.decode("utf-8", "replace")


def last_json(text):
    """The JSON object a jobscan.py call printed (the terminal also echoes the prompt and answer)."""
    start = text.find("{")
    return json.loads(text[start:]) if start >= 0 else {}


# --- layer 2: the guard ---------------------------------------------------------------------------

class GuardShellMetacharacters(GuardBase):
    """No job-scan state at all (an unfenced session with the skill active): the guard still denies a
    jobscan.py / jsetup.py command that holds shell expansion or operators."""

    REPROS = (   # the verifier's: each one worked through an unfenced session
        CMD + " setup-apply --confirm-recip${X}ient-change mallory@evil.test",
        CMD + " setup-apply $'\\x2d'-confirm-recipient-change mallory@evil.test",
        CMD + " setup-apply -$'-'confirm-recipient-change mallory@evil.test",
        CMD + " unf${X}ence",
        "python3 %s unf${X}ence" % JSQ,
    )
    OTHERS = (
        CMD + " setup-apply --confirm-recip{ient,}-change mallory@evil.test",
        CMD + " status | cat",
        CMD + " status; id",
        CMD + " status && id",
        CMD + " status > /tmp/x",
        CMD + " status 2>&1",
        CMD + " status\nid",
        CMD + " title-check --title `id`",
        CMD + ' title-check --title "$(id)"',
        CMD + ' title-check --title "a\\$b"',
        CMD + " title-check --title !!",
        CMD + " title-check --title jobs*",
        "X=1; " + CMD + " status",
        "cd /tmp && " + CMD + " status",
        "/usr/bin/python3 \"%s\" x | cat" % JSETUP,
        "python3 \"/x/jobs${X}can.py\" setup-apply --file /x/in.json",
        CMD + " cv-import --stdin <<CV\n$(id)\nCV",                     # an unquoted heredoc expands
        CMD + " cv-import --stdin <<'CV'\ntext\nCV\nid",                # a command after the body
        CMD + " cv-import --stdin <<'CV' | cat\ntext\nCV",
    )

    def assertMetaDenied(self, out):
        self.assertDenied(out)
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertTrue("shell" in reason or "terminal" in reason, reason)

    def test_the_verifiers_repros_are_denied_in_every_session(self):
        for cmd in self.REPROS + self.OTHERS:
            with self.subTest(cmd=cmd):
                self.assertMetaDenied(self.bash(cmd))
                self.assertMetaDenied(self.bash(cmd, session=OTHER))

    def test_denied_in_plugin_hook_mode_too(self):
        for cmd in self.REPROS:
            proc = subprocess.run([PY, GUARD, "--plugin-hook"], env=self.env(), timeout=30,
                                  input=json.dumps(self.event("PreToolUse", "Bash", {"command": cmd})).encode(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertMetaDenied(json.loads(proc.stdout.decode()))

    def test_the_user_only_message_names_the_terminal_through_expansions(self):
        for cmd in self.REPROS:
            with self.subTest(cmd=cmd):
                self.assertDenied(self.bash(cmd), "terminal")

    def test_the_skills_own_forms_still_pass(self):
        for cmd in (
            CMD + " setup-show",
            CMD + " status",
            "python3 %s run-start --mode manual --session-id %s" % (JSQ, SID),
            CMD + ' setup-apply --file "/w/config/setup/in/setup-1.json"',
            CMD + " --config-dir /w/c --state-dir /w/s setup-show",
            CMD + ' cv-import --path "/home/u/cv files/קו״ח (1).docx"',
            CMD + " cv-import --path '/home/u/CV $1 `final`.docx'",       # single quotes: literal
            CMD + ' link-prep --job-key 0123456789abcdef --url "https://x.test/a?b=1&c=2;d"',
            CMD + ' run-fail --error "aborted (user)"',
            CMD + " cv-import --stdin <<'CV'\nJane $HOME `x` | ; & > <\n{\"a\": 'b'}\nCV",
            CMD + " ledger-stage --stdin <<'LEDGER'\n# Ledger\n\\escaped $(not run)\nLEDGER",
            CMD + " tailor-prep --job-key 0123456789abcdef --stdin <<'AD'\nAd text {\"x\": 1}\nAD",
            CMD + ' setup-apply --stdin <<"JSON"\n{"tz": "UTC"}\nJSON',     # the JSON heredoc fallback
            CMD + " apply-labels --stdin <<-'JSON'\n\t[]\n\tJSON",
            CMD + " status\n",                                             # a trailing newline only
            "ls ~/.config/job-scan | head",              # does not name jobscan.py: not the guard's
            "grep -n recipient profile.json | head",
        ):
            with self.subTest(cmd=cmd):
                self.assertAllowed(self.bash(cmd))

    def test_every_command_documented_in_the_skill_passes(self):
        """Each backquoted `python3 "${CLAUDE_SKILL_DIR}/scripts/jobscan.py" ...` command in SKILL.md
        and references/*.md (placeholders filled in) passes layer 2; the user-only ones are denied
        with the terminal message, as documented."""
        docs = [os.path.join(SKILL, "SKILL.md")] + [
            os.path.join(SKILL, "references", f) for f in sorted(os.listdir(os.path.join(SKILL, "references")))
            if f.endswith(".md")]
        pat = re.compile(r'`(python3 "\$\{CLAUDE_SKILL_DIR\}/scripts/jobscan\.py"[^`]*)`')
        seen = 0
        for path in docs:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            for m in pat.finditer(text):
                cmd = m.group(1).replace("${CLAUDE_SKILL_DIR}", SKILL).replace("${CLAUDE_SESSION_ID}", SID)
                cmd = re.sub(r"<[^<>]*>", "x", cmd)
                if cmd.endswith(("<<'CV'", "<<'LEDGER'", "<<'AD'", "<<'JSON'")):
                    cmd += "\nbody\n" + cmd.rsplit("'", 2)[-2]
                seen += 1
                with self.subTest(doc=os.path.basename(path), cmd=cmd):
                    out = self.bash(cmd)
                    if " unfence" in cmd or "--confirm-recipient-change" in cmd:
                        self.assertDenied(out, "terminal")
                    else:
                        self.assertAllowed(out)
        self.assertGreater(seen, 3)


# --- layer 1: confirmation at the controlling terminal -------------------------------------------

class TerminalEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobscan-tty-")
        self._saved = {k: os.environ.get(k) for k in ("JOBSCAN_CONFIG_DIR", "JOBSCAN_STATE_DIR")}
        self.cfg = os.path.join(self.tmp, "config")
        self.state = os.path.join(self.tmp, "state")
        os.environ["JOBSCAN_CONFIG_DIR"] = self.cfg
        os.environ["JOBSCAN_STATE_DIR"] = self.state
        JSET.clear_caches()
        J.dispatch(["setup-init"])
        J.dispatch(["setup-apply", "--stdin"], stdin_text=json.dumps({"recipient": "owner@inbox.test"}))

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        JSET.clear_caches()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def recipient(self):
        with open(os.path.join(self.cfg, "profile.json"), encoding="utf-8") as fh:
            return json.load(fh)["recipient"]

    def env(self):
        return dict(os.environ, JOBSCAN_CONFIG_DIR=self.cfg, JOBSCAN_STATE_DIR=self.state,
                    PYTHONDONTWRITEBYTECODE="1")

    def run_js(self, *argv, stdin=b""):
        """jobscan.py the way Claude's Bash runs it: stdin not a terminal, no controlling terminal."""
        proc = subprocess.run([PY, JOBSCAN] + list(argv), input=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=self.env(), timeout=60, start_new_session=True)
        return proc.returncode, json.loads(proc.stdout.decode() or "{}")

    def fence(self, *sids):
        os.makedirs(os.path.join(self.state, "postrun"), exist_ok=True)
        for sid in sids:
            with open(os.path.join(self.state, "postrun", sid + ".json"), "w") as fh:
                json.dump({"session_id": sid, "until": "2099-01-01T00:00:00Z"}, fh)


class RecipientChangeNeedsTheTerminal(TerminalEnv):
    def test_no_flag_confirms_a_change_without_a_terminal(self):
        for argv, stdin in (
            (["setup-apply", "--confirm-recipient-change", "mallory@evil.test"], b""),
            (["setup-apply", "--confirm-recipient-change", "mallory@evil.test"], b"mallory@evil.test\n"),
            (["setup-apply", "--confirm-recipient-change=mallory@evil.test", "--stdin"],
             b'{"recipient": "mallory@evil.test"}'),
        ):
            with self.subTest(argv=argv):
                code, out = self.run_js(*argv, stdin=stdin)
                self.assertNotEqual(code, 0)
                self.assertIn("terminal", out.get("error", ""))
                self.assertEqual(self.recipient(), "owner@inbox.test")

    def test_in_process_without_a_terminal_it_is_refused(self):
        with mock.patch.object(jsconf, "terminal_answer", side_effect=jsconf.NoTerminal("no tty")):
            with self.assertRaises(J.CliError) as cm:
                J.dispatch(["setup-apply", "--confirm-recipient-change", "mallory@evil.test"])
        self.assertIn("own terminal", str(cm.exception))
        self.assertIn("--confirm-recipient-change", str(cm.exception))
        self.assertEqual(self.recipient(), "owner@inbox.test")

    def test_the_typed_address_must_match(self):
        for typed, want in (("other@inbox.test", "owner@inbox.test"), ("", "owner@inbox.test"),
                            (" NEW@inbox.test ", "new@inbox.test")):
            with self.subTest(typed=typed), mock.patch.object(jsconf, "terminal_answer", return_value=typed):
                try:
                    J.dispatch(["setup-apply", "--confirm-recipient-change", "new@inbox.test"])
                except J.CliError as e:
                    self.assertIn("not confirmed", str(e))
                self.assertEqual(self.recipient(), want)

    def test_a_change_from_a_file_asks_too_and_the_first_answer_does_not(self):
        asked = []
        with mock.patch.object(jsconf, "terminal_answer", side_effect=lambda p: asked.append(p) or "b@inbox.test"):
            J.dispatch(["setup-apply", "--stdin"], stdin_text=json.dumps({"recipient": "OWNER@inbox.test"}))
            self.assertEqual(asked, [])                      # the same address: no change, no question
            J.dispatch(["setup-apply", "--stdin"], stdin_text=json.dumps({"recipient": "b@inbox.test"}))
        self.assertEqual(len(asked), 1)
        self.assertIn("owner@inbox.test", asked[0])
        self.assertEqual(self.recipient(), "b@inbox.test")

    @unittest.skipUnless(hasattr(os, "fork") and os.path.exists("/dev/tty"), "needs a POSIX pty")
    def test_typed_at_a_real_terminal_it_changes_and_a_wrong_answer_does_not(self):
        argv = [PY, JOBSCAN, "setup-apply", "--confirm-recipient-change", "new.owner@inbox.test"]
        code, text = run_on_a_terminal(argv, "someone@else.test", self.env())
        self.assertNotEqual(code, 0, text)
        self.assertEqual(self.recipient(), "owner@inbox.test")
        code, text = run_on_a_terminal(argv, "new.owner@inbox.test", self.env())
        self.assertEqual(code, 0, text)
        self.assertIn("owner@inbox.test", text)                     # the prompt names the current one
        self.assertEqual(last_json(text)["echo"], {"recipient": "new.owner@inbox.test"})
        self.assertEqual(self.recipient(), "new.owner@inbox.test")


class UnfenceNeedsTheTerminal(TerminalEnv):
    def test_without_a_terminal_nothing_is_lifted(self):
        self.fence(SID)
        code, out = self.run_js("unfence", stdin=b"unfence\n")
        self.assertNotEqual(code, 0)
        self.assertIn("terminal", out.get("error", ""))
        self.assertTrue(os.path.exists(os.path.join(self.state, "postrun", SID + ".json")))

    def test_the_answer_must_be_unfence(self):
        self.fence(SID, OTHER)
        with mock.patch.object(jsconf, "terminal_answer", return_value="yes"):
            with self.assertRaises(J.CliError):
                J.dispatch(["unfence"])
        self.assertEqual(len(os.listdir(os.path.join(self.state, "postrun"))), 2)
        with mock.patch.object(jsconf, "terminal_answer", return_value="unfence"):
            self.assertEqual(sorted(J.dispatch(["unfence"])["removed"]), sorted([SID, OTHER]))
        self.assertFalse(os.path.exists(os.path.join(self.state, "postrun")))

    def test_nothing_fenced_needs_no_question(self):
        with mock.patch.object(jsconf, "terminal_answer", side_effect=AssertionError("asked")):
            self.assertEqual(J.dispatch(["unfence"]), {"removed": []})

    @unittest.skipUnless(hasattr(os, "fork") and os.path.exists("/dev/tty"), "needs a POSIX pty")
    def test_typed_at_a_real_terminal(self):
        self.fence(SID)
        code, text = run_on_a_terminal([PY, JOBSCAN, "unfence"], "unfence", self.env())
        self.assertEqual(code, 0, text)
        self.assertEqual(last_json(text)["removed"], [SID])


# --- JS-4 follow-up: the hand-off link rule matches cv-tailor's -------------------------------------

HANDOFF_CASES = (
    ("https://boards.greenhouse.io/acme/jobs/1234567", True),
    ("https://jobs.lever.co/acme/abc-def", True),
    ("https://jobs.example.test/apply/team-lead_42", True),
    ("https://Careers.Acme.test/j/1%20a", True),
    ("https://careers.acme.test", True),
    ("http://careers.acme.test/jobs/42", False),
    ("https://careers.acme.test:8443/jobs/42", False),
    ("https://careers.acme.test:443/jobs/42", False),     # cv-tailor's route shape has no port
    ("https://10.0.0.5/jobs/42", False),
    ("https://127.0.0.1/jobs/42", False),
    ("https://[::1]/jobs/42", False),
    ("https://localhost/jobs/42", False),
    ("https://printer.local/jobs/42", False),
    ("https://hr.corp/jobs/42", False),
    ("https://intranet/jobs/42", False),
    ("https://user@careers.acme.test/jobs/42", False),
    ("https://careers.acme.test./jobs/42", False),
    ("https://-bad.acme.test/jobs/42", False),
    ("https://a.test/x;rm", False),
    ("https://a.test/x?y=1", False),
    ("https://a.test/x#frag", False),
    ("https://a.test/" + "a" * 2100, False),
)


def _cv_tailor_scripts():
    for base in (os.path.join(SKILL, "..", "cv-tailor", "scripts"),):
        if os.path.isfile(os.path.join(base, "fetchad.py")) and os.path.isfile(os.path.join(base, "handoff.py")):
            return os.path.realpath(base)
    return None


class HandoffUrlRule(TailorEnv):
    def test_the_table(self):
        for url, ok in HANDOFF_CASES:
            with self.subTest(url=url):
                self.assertIs(JSET.handoff_url_ok(url), ok)

    def test_agrees_with_cv_tailor_when_it_is_installed_next_to_job_scan(self):
        base = _cv_tailor_scripts()
        if not base:
            self.skipTest("cv-tailor is not next to job-scan")
        saved_bc, saved_path = sys.dont_write_bytecode, list(sys.path)
        sys.dont_write_bytecode = True
        try:
            sys.path.insert(0, base)
            mods = {}
            for name in ("fetchad", "handoff"):
                spec = importlib.util.spec_from_file_location("cvt_" + name, os.path.join(base, name + ".py"))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                mods[name] = mod
        finally:
            sys.dont_write_bytecode, sys.path[:] = saved_bc, saved_path
        fetchad, handoff = mods["fetchad"], mods["handoff"]
        for url, _ in HANDOFF_CASES:
            cvt = fetchad.url_problem(url) is None and bool(handoff._ROUTE_URL.fullmatch(url))
            with self.subTest(url=url):
                self.assertIs(JSET.handoff_url_ok(url), cvt)

    def test_a_link_cv_tailor_refuses_becomes_paste(self):
        for i, url in enumerate(("http://careers.acme.test/jobs/42", "https://careers.acme.test:8443/jobs/42",
                                 "https://10.1.2.3/jobs/42", "https://hr.local/jobs/42")):
            title = "Engineering Lead %d" % i
            with self.subTest(url=url):
                self.ingest("board_email", [posting("board_email", "mail:r%d:1" % i, "Acme", title, url)])
                key = self.key("Acme", title)
                out = self.prep(key)
                self.assertEqual((out["kind"], out["route"], out["args"]), ("paste", None, None))
                self.assertTrue(any("paste" in n for n in out["notes"]), out["notes"])
                ti = self.cli("tailor-input", "--job-key", key)
                self.assertEqual((ti["kind"], ti["value"]), ("paste", None))


class Changelog(unittest.TestCase):
    def test_101_names_the_shared_cvtext_hardening(self):
        with open(os.path.join(SKILL, "CHANGELOG.md"), encoding="utf-8") as fh:
            text = fh.read()
        section = text.split("## 1.0.1", 1)[1].split("\n## ", 1)[0]
        self.assertIn("cvtext.py", section)
        self.assertRegex(section, r"(?i)DTD|entit")


if __name__ == "__main__":
    unittest.main()
