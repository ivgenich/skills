"""v1.15 JSON payload route (JS-D1): Claude Code's Bash check refuses a heredoc holding braces and
quotes, so JSON reaches ingest, apply-labels and apply-verify as a file the Write tool creates
directly inside <RUN_DIR>/in/, passed with --file. The guard allows exactly that and nothing wider.

Run: python3 tests/run_tests.py payload_route
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import stat

from test_core import Env  # noqa: E402  (tests/ is on sys.path under run_tests.py)
from test_setup import SetupEnv  # noqa: E402
from test_v113_ops import RunShBase  # noqa: E402
from test_guard import CMD, OTHER, RUN_ID, GuardBase  # noqa: E402
import jobscan as J  # noqa: E402



class PayloadGuard(GuardBase):
    def setUp(self):
        super().setUp()
        self.write_flag()
        self.in_dir = os.path.join(self.run_dir, "in")
        os.makedirs(self.in_dir)

    def write(self, path, content='[{"job_key": "k"}]', **extra):
        return self.pre("Write", dict({"file_path": path, "content": content}, **extra))

    def test_write_only_a_json_file_directly_in_the_run_in_folder(self):
        self.assertAllowed(self.write(os.path.join(self.in_dir, "labels-1.json")))
        self.assertAllowed(self.write(os.path.join(self.in_dir, "ingest_board_email-2.json")))
        other_in = os.path.join(self.state, "runs", "20371010-0800", "in")
        for path in (os.path.join(self.run_dir, "labels-1.json"),          # the run folder itself
                     os.path.join(self.in_dir, "sub", "labels-1.json"),    # a sub-folder
                     os.path.join(self.in_dir, "..", "in", "labels-1.json"),
                     os.path.join(other_in, "labels-1.json"),               # another run's folder
                     os.path.join(self.in_dir, "labels-1.txt"), os.path.join(self.in_dir, ".json"),
                     os.path.join(self.in_dir, "a b.json"), os.path.join(self.in_dir, ".hidden.json"),
                     "labels-1.json", "in/labels-1.json",                   # relative paths
                     os.path.join(self.state, "profile.json"), "/etc/passwd", "~/.zshrc"):
            with self.subTest(path=path):
                self.assertDenied(self.write(path), "in folder")
        self.assertDenied(self.write(os.path.join(self.in_dir, "x.json"), extra="y"), "only file_path")
        self.assertDenied(self.write(os.path.join(self.in_dir, "x.json"), content=None))
        self.assertDenied(self.write(os.path.join(self.in_dir, "x.json"), content="x" * 2_000_001))

    def test_symlinks_lead_nowhere(self):
        os.symlink("/etc/hosts", os.path.join(self.in_dir, "link.json"))
        self.assertDenied(self.write(os.path.join(self.in_dir, "link.json")))
        self.assertDenied(self.bash(CMD + ' apply-labels --file "%s/link.json"' % self.in_dir))
        os.remove(os.path.join(self.in_dir, "link.json"))
        os.rmdir(self.in_dir)
        os.symlink(self.tmp, self.in_dir)        # in/ itself replaced by a link
        self.assertDenied(self.write(os.path.join(self.in_dir, "labels-1.json")))
        self.assertDenied(self.bash(CMD + ' apply-labels --file "%s/labels-1.json"' % self.in_dir))

    def test_edit_stays_denied(self):
        self.assertDenied(self.pre("Edit", {"file_path": os.path.join(self.in_dir, "labels-1.json"),
                                            "old_string": "a", "new_string": "b"}))

    def test_file_flag_on_the_three_payload_subcommands(self):
        f = os.path.join(self.in_dir, "p-1.json")
        for args in ('ingest --source board_email --file "%s"' % f, 'ingest --source recruiter_email --file="%s"' % f,
                     'apply-labels --file "%s"' % f, "apply-verify --file '%s'" % f):
            with self.subTest(args=args):
                self.assertAllowed(self.bash(CMD + " " + args))

    def test_file_flag_denied_everywhere_else(self):
        f = os.path.join(self.in_dir, "p-1.json")
        g = os.path.join(self.in_dir, "p-2.json")
        other = os.path.join(self.state, "runs", "20371010-0800", "in", "p-1.json")
        for args in ('status --file "%s"' % f, 'ledger --file "%s"' % f, 'ingest-capture --file "%s"' % f,
                     'digest --file "%s"' % f, 'run-finish --file "%s"' % f,
                     'apply-labels --file "%s" --file "%s"' % (f, g), 'apply-labels --fi "%s"' % f,
                     'apply-labels --file "%s/../p-1.json"' % self.in_dir, 'apply-labels --file "%s"' % other,
                     'apply-labels --file "%s/p-1.txt"' % self.in_dir, 'apply-labels --file p-1.json',
                     'apply-labels --file', 'apply-labels --file "%s" --dir /tmp' % f,
                     'apply-verify --file "%s" --run-id %s' % (f, RUN_ID), 'apply-verify --file=/tmp/v.json'):
            with self.subTest(args=args):
                self.assertDenied(self.bash(CMD + " " + args))

    def test_deny_message_names_the_route(self):
        self.assertDenied(self.bash(CMD + " apply-labels --file /tmp/l.json"), self.in_dir)
        self.assertDenied(self.bash(CMD + " status --file /tmp/l.json"), "Write it to")

    def test_corrupt_flag_allows_neither(self):
        self.write_flag(raw="{not json")
        self.assertDenied(self.write(os.path.join(self.in_dir, "labels-1.json")))
        self.assertDenied(self.bash(CMD + ' apply-labels --file "%s/labels-1.json"' % self.in_dir))

    def test_other_sessions_unaffected(self):
        self.pre("Read", {"file_path": "/etc/hosts"})            # binds SID
        self.assertAllowed(self.pre("Write", {"file_path": "/tmp/x", "content": "y"}, session=OTHER))
        self.assertAllowed(self.bash(CMD + " apply-labels --file /tmp/l.json", session=OTHER))

    def test_text_heredocs_still_allowed(self):
        self.assertAllowed(self.bash(CMD + " ingest --source board_email --stdin <<'JSON'\n[]\nJSON"))

    def test_json_heredoc_fallback_stays_allowed(self):
        # A session whose permissions refuse the payload Write (older scheduler settings) falls back
        # to the quoted heredoc; the guard must keep accepting it on the three payload subcommands.
        body = '[{"job_key": "k", "role": "EM", "blockers": [], "extra": {}}]'
        for sub in ("ingest --source board_email", "ingest --source recruiter_email", "apply-labels",
                    "apply-verify"):
            with self.subTest(sub=sub):
                self.assertAllowed(self.bash(CMD + " %s --stdin <<'JSON'\n%s\nJSON" % (sub, body)))
        self.assertDenied(self.bash(CMD + " apply-labels --stdin <<'JSON'\n%s\nJSON\nrm -rf /" % body))


class PayloadJobscan(Env):
    def setUp(self):
        super().setUp()
        self.finish_baseline()
        self.out = self.cli("run-start", "--mode", "manual")

    def test_run_start_returns_a_private_in_dir(self):
        in_dir = self.out["in_dir"]
        self.assertEqual(in_dir, os.path.join(os.path.dirname(self.out["capture_dir"]), "in"))
        self.assertTrue(os.path.isdir(in_dir))
        self.assertEqual(stat.S_IMODE(os.stat(in_dir).st_mode), 0o700)

    def test_payloads_round_trip_through_files(self):
        in_dir = self.out["in_dir"]
        post = {"source": "board_email", "source_key": "mail:m1:1", "company": "Initech", "title": "Engineering Manager",
                "location": "Tel Aviv", "workplace": "unknown", "url": "", "posted_at": None,
                "description": "", "li_job_id": None, "apply_url": None, "extra": {}}
        path = os.path.join(in_dir, "ingest_board_email-1.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump([post], fh)
        res = self.cli("ingest", "--source", "board_email", "--file", path)
        self.assertNotIn("error", res)
        self.assertEqual(self.count("postings"), 1)
        lab = os.path.join(in_dir, "labels-1.json")
        with open(lab, "w", encoding="utf-8") as fh:
            fh.write("[]")
        self.assertNotIn("error", self.cli("apply-labels", "--file", lab))

    TOKEN_URL = "https://www.linkedin.com/comm/jobs/view/4790000009/?trackingId=abc&otpToken=SECRETOTP123&midToken=MIDTOK"

    def state_files_with(self, needle):
        hits = []
        for root, _, files in os.walk(self.state):
            for f in files:
                p = os.path.join(root, f)
                with open(p, "rb") as fh:
                    if needle.encode() in fh.read():
                        hits.append(os.path.relpath(p, self.state))
        return hits

    def write_in(self, name, obj):
        path = os.path.join(self.out["in_dir"], name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(obj, fh)
        return path

    def test_a_payload_file_is_deleted_once_read_and_no_token_stays_on_disk(self):
        # JS-F3: the Write tool's copy is unscrubbed; only extract/'s scrubbed copy may stay.
        post = {"source": "linkedin_alert", "source_key": "li:4790000009", "company": "Gamma",
                "title": "Backend Team Lead", "location": "Tel Aviv, Israel", "workplace": "unknown",
                "url": self.TOKEN_URL, "posted_at": None, "description": "", "li_job_id": "4790000009",
                "apply_url": None, "extra": {}}
        path = self.write_in("ingest-linkedin_alert-1.json", [post])
        self.assertEqual(self.cli("ingest", "--source", "linkedin_alert", "--file", path)["ingested"], 1)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.state_files_with("SECRETOTP123"), [])
        lab = self.write_in("labels-1.json", [])
        self.cli("apply-labels", "--file", lab)
        self.assertFalse(os.path.exists(lab))
        ver = self.write_in("verify-1.json", [])
        self.cli("apply-verify", "--file", ver)
        self.assertFalse(os.path.exists(ver))

    def test_a_bad_payload_file_is_deleted_too(self):
        path = os.path.join(self.out["in_dir"], "labels-2.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"url": "%s", ' % self.TOKEN_URL)
        with self.assertRaises(J.CliError):
            self.cli("apply-labels", "--file", path)
        self.assertFalse(os.path.exists(path))

    def test_a_file_outside_the_in_folders_is_left_alone(self):
        path = os.path.join(self.tmp, "labels.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[]")
        self.cli("apply-labels", "--file", path)
        self.assertTrue(os.path.exists(path))

    def test_no_in_file_outlives_the_run(self):
        for end in (("run-fail", "--error", "test"), ("run-finish",)):
            with self.subTest(end=end[0]):
                out = self.cli("run-start", "--mode", "manual") if end[0] == "run-finish" else self.out
                self.out = out
                left = self.write_in("ingest-linkedin_alert-9.json", [{"url": self.TOKEN_URL}])
                self.cli(*end)
                self.assertFalse(os.path.exists(left))
                self.assertEqual(glob.glob(os.path.join(self.state, "runs", "*", "in")), [])
                self.assertEqual(self.state_files_with("SECRETOTP123"), [])

    def test_run_end_cleanup_never_follows_a_symlinked_run_folder(self):
        outside = os.path.join(self.tmp, "outside")
        for sub in ("in", "capture", "bodies"):
            os.makedirs(os.path.join(outside, sub))
            with open(os.path.join(outside, sub, "keep.txt"), "w") as fh:
                fh.write("user data")
        os.symlink(outside, os.path.join(self.state, "runs", "linked"))
        self.cli("run-fail", "--error", "test")
        for sub in ("in", "capture", "bodies"):
            self.assertTrue(os.path.exists(os.path.join(outside, sub, "keep.txt")), sub)

    def test_run_fail_never_follows_the_live_runs_symlinked_folder(self):
        # JS-R3: run-fail's capture removal used the flag's run_id directly, so a live run folder
        # that is a symlink had <target>/capture deleted outside STATE.
        run_id = self.out["run_id"]
        run_dir = os.path.join(self.state, "runs", run_id)
        shutil.rmtree(run_dir)
        outside = os.path.join(self.tmp, "outside-live")
        for sub in ("in", "capture"):
            os.makedirs(os.path.join(outside, sub))
            with open(os.path.join(outside, sub, "keep.txt"), "w") as fh:
                fh.write("user data")
        os.symlink(outside, run_dir)
        out = self.cli("run-fail", "--error", "test")
        self.assertFalse(out["capture_removed"])
        for sub in ("in", "capture"):
            self.assertTrue(os.path.exists(os.path.join(outside, sub, "keep.txt")), sub)

    def test_run_fail_still_removes_the_live_runs_own_capture(self):
        cap = os.path.join(self.state, "runs", self.out["run_id"], "capture")
        os.makedirs(cap, exist_ok=True)
        with open(os.path.join(cap, "m.json"), "w") as fh:
            fh.write("{}")
        self.assertTrue(self.cli("run-fail", "--error", "test")["capture_removed"])
        self.assertFalse(os.path.exists(cap))

    def test_a_skipped_start_has_no_in_dir(self):
        self.cli("run-finish")
        self.cli("pause", "--until", "2099-01-01")
        out = self.cli("run-start", "--mode", "scheduled")
        self.assertTrue(out["skip"], out)
        self.assertIsNone(out["in_dir"])


class SchedulerSettings(RunShBase):
    """run.sh's dontAsk settings let Write create payload files in runs/<run>/in/ and nothing wider
    (an Edit(...) path rule is what grants the Write tool; probe under Claude Code 2.1.332)."""

    def test_write_settings_grants_only_the_payload_folder(self):
        p = self.bash("write_settings")
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(os.path.join(self.state, "claude-settings.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
        allow = cfg["permissions"]["allow"]
        self.assertEqual(cfg["permissions"]["defaultMode"], "dontAsk")
        edits = [r for r in allow if r.startswith(("Edit(", "Write("))]
        self.assertEqual(edits, ["Edit(/%s/runs/*/in/*.json)" % self.state])
        for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            self.assertIn("guard.py", cfg["hooks"][event][0]["hooks"][0]["command"])


class SetupPayloadFolder(SetupEnv):
    def test_setup_in_dir_is_private_and_setup_apply_reads_from_it(self):
        self.assertEqual(self.cli("setup-show")["in_dir"], os.path.join(self.cfg, "setup", "in"))
        init = self.cli("setup-init")
        in_dir = init["in_dir"]
        self.assertEqual(in_dir, os.path.join(self.cfg, "setup", "in"))
        self.assertEqual(stat.S_IMODE(os.stat(in_dir).st_mode), 0o700)
        path = os.path.join(in_dir, "setup-mail.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"exclude_sender_domains": ["corp.example"]}, fh)
        out = self.cli("setup-apply", "--file", path)
        self.assertIn("mail", out["saved"])
        self.assertFalse(os.path.exists(path))                       # JS-F3: deleted once read
        self.assertEqual(self.cli("setup-init")["in_dir"], in_dir)   # a re-run keeps it

    def test_ledger_stage_deletes_its_setup_in_file_but_never_the_users(self):
        in_dir = self.cli("setup-init")["in_dir"]
        draft = os.path.join(in_dir, "ledger-1.json")
        mine = os.path.join(self.tmp, "my-ledger.md")
        for p in (draft, mine):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("## 2. Confirmed facts\n")
            try:
                self.cli("ledger-stage", "--file", p)
            except J.CliError:
                pass       # no CV imported: refused, but the file was read
        self.assertFalse(os.path.exists(draft))
        self.assertTrue(os.path.exists(mine))


    def test_a_dotdot_through_a_link_in_the_in_folder_never_deletes_a_users_file(self):
        # JS-R1: the ownership check collapsed `in/<link>/..` lexically while unlink resolved it
        # through the link, so `in/sub/../notes.md` deleted a file outside in/.
        in_dir = self.cli("setup-init")["in_dir"]
        docs = os.path.join(self.tmp, "userdocs")
        os.makedirs(os.path.join(docs, "deep"))
        notes = os.path.join(docs, "notes.md")
        with open(notes, "w", encoding="utf-8") as fh:
            fh.write("## my ledger notes\n")
        os.symlink(os.path.join(docs, "deep"), os.path.join(in_dir, "sub"))
        try:
            self.cli("ledger-stage", "--file", os.path.join(in_dir, "sub", "..", "notes.md"))
        except J.CliError:
            pass
        self.assertTrue(os.path.exists(notes))
        self.assertIsNone(J._owned_in_file(os.path.join(in_dir, "sub", "..", "notes.md")))
        # a plain file in in/ is still owned, and a linked file loses only its link
        self.assertEqual(J._owned_in_file(os.path.join(in_dir, "x.json")),
                         os.path.join(os.path.realpath(in_dir), "x.json"))
        link = os.path.join(in_dir, "link.json")
        os.symlink(notes, link)
        try:
            self.cli("ledger-stage", "--file", link)
        except J.CliError:
            pass
        self.assertFalse(os.path.lexists(link))
        self.assertTrue(os.path.exists(notes))


class SkillWriteRules(GuardBase):
    """JS-F4: the skill's own Edit rules (which grant Write) name job-scan's default folders only, never
    a `//**/` wildcard that would match a `runs/*/in/` or `setup/in/` folder in any other project."""

    def test_allowed_tools_edit_rules_are_anchored(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "SKILL.md"),
                  encoding="utf-8") as fh:
            front = fh.read().split("\n---\n", 1)[0]
        rules = [ln.strip()[2:] for ln in front.splitlines() if ln.strip().startswith(("- Edit(", "- Write("))]
        self.assertEqual(rules, ["Edit(~/.local/state/job-scan/runs/*/in/*.json)",
                                 "Edit(~/.config/job-scan/setup/in/*.json)"])
