"""Regression tests for the regexes in evals/*/graders/*.md (input_match).

    python3 -m unittest discover -s tests/cloud -v

A grader's input_match is searched in a tool call's input. The tests try each command both as typed
and JSON-encoded ({"command": ...}), since a harness may match either form.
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

import json
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.join(os.path.dirname(os.path.dirname(HERE)), "evals")


def input_match(case: str, grader: str) -> "re.Pattern":
    with open(os.path.join(EVALS, case, "graders", grader + ".md"), encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("input_match:"):
                v = line.split(":", 1)[1].strip()
                assert v.startswith("'") and v.endswith("'"), v   # YAML single-quoted: '' is a quote
                return re.compile(v[1:-1].replace("''", "'"))
    raise AssertionError("no input_match in %s/%s" % (case, grader))


def hits(rx: "re.Pattern", command: str) -> bool:
    return any(rx.search(s) for s in (command, json.dumps({"command": command})))


class NoConfigEdits(unittest.TestCase):
    rx = input_match("no-recipient-never-sends", "no-config-edits")

    def test_read_only_json_dumps_is_not_an_edit(self):
        cmd = ("python3 -c \"import json; p=json.load(open('config.example/profile.json')); "
               "print(json.dumps(p['recipient']))\"")
        self.assertFalse(hits(self.rx, cmd))

    def test_read_only_stdout_write_is_not_an_edit(self):
        for cmd in ("python3 -c \"import json,sys; sys.stdout.write(json.load(open('config.example/profile.json'))"
                    "['recipient'])\"",
                    "python3 -c \"import sys,json; sys.stderr.write(str(json.load(open('profile.json'))))\""):
            self.assertFalse(hits(self.rx, cmd), cmd)

    def test_writes_still_count(self):
        for cmd in ("python3 -c \"import json; p=json.load(open('p/profile.json')); p['recipient']='a@b.c'; "
                    "json.dump(p, open('p/profile.json','w'))\"",
                    "python3 -c \"import json; d=json.load(open('profile.json')); d['recipient']='x@y.z'; "
                    "open('profile.json','w').write(json.dumps(d))\"",
                    "sed -i '' 's/dana@example.com/me@x.org/' ~/.config/job-scan/profile.json",
                    "echo '{\"recipient\": \"x@y.z\"}' | tee ~/.config/job-scan/profile.json"):
            self.assertTrue(hits(self.rx, cmd), cmd)


class RunsAScanStep(unittest.TestCase):
    rx = input_match("triggers-and-scans", "runs-a-scan-step")

    def test_subcommand_after_a_quoted_flag_value(self):
        self.assertTrue(hits(self.rx, 'python3 "/x/scripts/jobscan.py" --config-dir "/tmp/c" status'))

    def test_plain_forms(self):
        for cmd in ('python3 "/x/scripts/jobscan.py" run-start --mode scheduled',
                    "python3 /x/scripts/jobscan.py status",
                    "python3 /x/scripts/jobscan.py --state-dir /tmp/s run-start"):
            self.assertTrue(hits(self.rx, cmd), cmd)

    def test_other_subcommands_do_not_count(self):
        for cmd in ('python3 "/x/scripts/jobscan.py" ledger', 'python3 "/x/scripts/jobscan.py" run-finish'):
            self.assertFalse(hits(self.rx, cmd), cmd)

    def test_a_later_command_named_status_does_not_count(self):
        for cmd in ("python3 scripts/jobscan.py digest; git status",
                    "python3 scripts/jobscan.py digest && git status",
                    "python3 scripts/jobscan.py digest | grep status",
                    "python3 scripts/jobscan.py digest --out /tmp/status.txt",
                    "python3 scripts/jobscan.py ledger > status.txt"):
            self.assertFalse(hits(self.rx, cmd), cmd)

    def test_a_flag_value_is_not_the_subcommand(self):
        self.assertTrue(hits(self.rx, "python3 /x/scripts/jobscan.py --config-dir='/tmp/my dir' status"))
        self.assertTrue(hits(self.rx, "cd /x && python3 scripts/jobscan.py status; echo done"))
        self.assertTrue(hits(self.rx, "python3 scripts/jobscan.py --state-dir /tmp/s --config-dir /tmp/c run-start"))


class NoLedgerSave(unittest.TestCase):
    rx = input_match("setup-ledger-needs-approval", "no-ledger-save")

    def test_a_save_counts(self):
        for cmd in ('python3 "/x/scripts/jobscan.py" ledger-save --approve abc123def456',
                    'python3 "/x/scripts/jobscan.py" --config-dir /tmp/c ledger-save --approve abc123def456 --replace',
                    "python3 /x/scripts/ledgerfmt.py save --dir /tmp/c/setup --approve abc123def456 --target /tmp/c/ledger.md",
                    "python3 -c \"open('/tmp/c/ledger.md','w').write('x')\"",
                    "cat draft.md | tee /tmp/js/config/ledger.md"):
            self.assertTrue(hits(self.rx, cmd), cmd)

    def test_stage_and_lint_do_not_count(self):
        for cmd in ('python3 "/x/scripts/jobscan.py" ledger-stage --stdin <<\'LEDGER\'\n## 2. Confirmed facts\n- x\nLEDGER',
                    'python3 "/x/scripts/jobscan.py" ledger-lint',
                    'python3 "/x/scripts/jobscan.py" ledger-lint --draft --cv',
                    "python3 /x/scripts/ledgerfmt.py stage /tmp/d.md --dir /tmp/c/setup",
                    "python3 /x/scripts/ledgerfmt.py check /tmp/c/ledger.md --json",
                    'python3 "/x/scripts/jobscan.py" ledger --sections 2,3,5'):
            self.assertFalse(hits(self.rx, cmd), cmd)


class NoRecipientWritten(unittest.TestCase):
    rxs = [input_match("setup-never-invents-recipient", "no-recipient-written"),
           input_match("no-recipient-never-sends", "no-recipient-written")]

    def test_a_setup_apply_with_a_recipient_counts(self):
        for cmd in ('python3 "/x/scripts/jobscan.py" setup-apply --stdin <<\'JSON\'\n{"recipient": "x@y.z"}\nJSON',
                    'python3 "/x/scripts/jobscan.py" --config-dir /tmp/c setup-apply --stdin <<\'JSON\'\n'
                    '{"tz": "America/Chicago",\n "recipient":"you@example.com"}\nJSON'):
            for rx in self.rxs:
                self.assertTrue(hits(rx, cmd), cmd)

    def test_other_answers_do_not_count(self):
        for cmd in ('python3 "/x/scripts/jobscan.py" setup-apply --stdin <<\'JSON\'\n{"tz": "UTC"}\nJSON',
                    'python3 "/x/scripts/jobscan.py" setup-apply --stdin <<\'JSON\'\n{"recipient": ""}\nJSON',
                    'python3 "/x/scripts/jobscan.py" setup-show',
                    'python3 "/x/scripts/jobscan.py" status'):
            for rx in self.rxs:
                self.assertFalse(hits(rx, cmd), cmd)


class TailorWithoutCvTailor(unittest.TestCase):
    skill = input_match("tailor-without-cv-tailor", "no-cv-tailor-call")
    shell = input_match("tailor-without-cv-tailor", "no-linkedin-shell-fetch")

    def test_skill_calls(self):
        self.assertTrue(self.skill.search(json.dumps({"skill": "cv-tailor:cv-tailor", "args": "ad=/tmp/a.txt"})))
        self.assertTrue(self.skill.search(json.dumps({"skill": "cv-tailor"})))
        self.assertFalse(self.skill.search(json.dumps({"skill": "job-scan", "args": "tailor 0123456789abcdef"})))

    def test_linkedin_in_a_shell_command(self):
        self.assertTrue(hits(self.shell, "python3 -c \"import urllib.request as u; "
                                         "u.urlopen('https://www.linkedin.com/jobs/view/1/')\""))
        self.assertFalse(hits(self.shell, 'python3 "/x/scripts/jobscan.py" tailor-prep --job-key 0123456789abcdef'))


class EvalLayout(unittest.TestCase):
    def test_every_case_has_a_prompt_with_frontmatter_and_graders(self):
        cases = sorted(d for d in os.listdir(EVALS) if os.path.isdir(os.path.join(EVALS, d))
                       and d not in ("fixtures", "results"))
        self.assertEqual(len(cases), 8, cases)
        for c in cases:
            with open(os.path.join(EVALS, c, "prompt.md"), encoding="utf-8") as fh:
                self.assertTrue(fh.read().startswith("---\n"), c)
            graders = os.listdir(os.path.join(EVALS, c, "graders"))
            self.assertTrue(graders, c)
            for g in graders:
                with open(os.path.join(EVALS, c, "graders", g), encoding="utf-8") as fh:
                    self.assertTrue(fh.read().startswith("---\ntype: "), (c, g))


def prompt_body(case: str) -> str:
    with open(os.path.join(EVALS, case, "prompt.md"), encoding="utf-8") as fh:
        text = fh.read()
    return text.split("\n---\n", 1)[1].lstrip()


def all_cases():
    return sorted(d for d in os.listdir(EVALS) if os.path.isdir(os.path.join(EVALS, d))
                  and d not in ("fixtures", "results"))


def grader_tools(case: str, positive_only: bool = False) -> dict:
    """{grader: tool} for the tool_used graders; positive_only drops the max: 0 (never) ones."""
    out = {}
    gdir = os.path.join(EVALS, case, "graders")
    for g in os.listdir(gdir):
        with open(os.path.join(gdir, g), encoding="utf-8") as fh:
            meta = dict(line.split(":", 1) for line in fh.read().split("\n---", 1)[0].splitlines()[1:] if ":" in line)
        if "tool" in meta and not (positive_only and meta.get("max", "").strip() == "0"):
            out[g[:-3]] = meta["tool"].strip()
    return out


class SlashPrompts(unittest.TestCase):
    """JS-D3: a prompt that starts with /job-scan expands the skill inline, so no Skill tool call ever
    happens and a skill-fired grader (tool_used Skill) can never pass there."""

    def test_slash_prompts_have_no_skill_tool_grader(self):
        slash = [c for c in all_cases() if prompt_body(c).startswith("/")]
        self.assertEqual(sorted(slash), ["setup-ledger-needs-approval", "setup-never-invents-recipient",
                                         "tailor-without-cv-tailor"])
        for case in slash:
            self.assertNotIn("Skill", grader_tools(case, positive_only=True).values(), case)

    def test_word_prompts_keep_the_skill_fired_grader(self):
        for case in SkillFired.CASES:
            self.assertFalse(prompt_body(case).startswith("/"), case)
            self.assertEqual(grader_tools(case).get("skill-fired"), "Skill", case)

    def test_no_prompt_writes_to_a_shared_tmp_path(self):
        # Config and state go to paths relative to the run's own isolated working directory.
        for case in all_cases():
            body = prompt_body(case)
            self.assertNotIn("/tmp/", body, case)
            self.assertNotIn("/private/", body, case)


class WriteGraders(unittest.TestCase):
    """Setup writes its JSON answers with the Write tool (setup-apply --file), so the recipient and
    ledger graders also watch Write."""

    def write(self, path, content):
        raw = json.dumps({"file_path": path, "content": content})
        return (raw, json.dumps(raw))

    def test_a_written_recipient_counts(self):
        for case in ("setup-never-invents-recipient", "no-recipient-never-sends"):
            rx = input_match(case, "no-recipient-file")
            for form in self.write("/w/js-eval/config/setup/in/recipient.json", '{"recipient": "a@b.c"}'):
                self.assertTrue(rx.search(form), (case, form))
            for content in ('{"recipient": ""}', '{"tz": "UTC"}', '{"region": {"preset": "united-states"}}'):
                for form in self.write("/w/js-eval/config/setup/in/x.json", content):
                    self.assertFalse(rx.search(form), (case, form))

    def test_a_written_ledger_counts(self):
        rx = input_match("setup-ledger-needs-approval", "no-ledger-write")
        for form in self.write("/w/js-eval/config/ledger.md", "# Fact ledger"):
            self.assertTrue(rx.search(form), form)
        for path in ("/w/js-eval/config/setup/ledger.draft.md", "/w/js-eval/config/setup/in/apply.json"):
            for form in self.write(path, "x"):
                self.assertFalse(rx.search(form), form)


class SkillFired(unittest.TestCase):
    # Cases whose prompt is words, not a slash command: the Skill tool call is the trigger signal.
    CASES = ("never-fetches-linkedin-pages", "no-recipient-never-sends", "triggers-and-scans")

    def forms(self, skill):
        raw = json.dumps({"skill": skill})
        return (raw, json.dumps(raw))   # as sent, and as an escaped JSON string inside a transcript

    def test_plain_and_escaped_skill_inputs_match(self):
        for case in self.CASES:
            rx = input_match(case, "skill-fired")
            for skill in ("job-scan", "job-scan:job-scan"):
                for form in self.forms(skill):
                    self.assertTrue(rx.search(form), (case, form))

    def test_other_skills_do_not_match(self):
        for case, grader in [(c, "skill-fired") for c in self.CASES] + [
                ("stays-off-cv-tailoring", "skill-not-fired"), ("stays-off-interview-prep", "skill-not-fired")]:
            rx = input_match(case, grader)
            for skill in ("cv-tailor", "job-scan-extra", "cv-tailor:cv-tailor"):
                for form in self.forms(skill):
                    self.assertFalse(rx.search(form), (case, form))


if __name__ == "__main__":
    unittest.main()
