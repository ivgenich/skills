# skills

Four Claude Code skills by Ivgeni Chertok, each packaged as a plugin, tested in CI, and shipped
with the eval cases that check its behaviour.

[![crucible](https://github.com/ivgenich/skills/actions/workflows/crucible.yml/badge.svg)](https://github.com/ivgenich/skills/actions/workflows/crucible.yml)
[![reclaim](https://github.com/ivgenich/skills/actions/workflows/reclaim.yml/badge.svg)](https://github.com/ivgenich/skills/actions/workflows/reclaim.yml)
[![job-scan](https://github.com/ivgenich/skills/actions/workflows/job-scan.yml/badge.svg)](https://github.com/ivgenich/skills/actions/workflows/job-scan.yml)
[![cv-tailor](https://github.com/ivgenich/skills/actions/workflows/cv-tailor.yml/badge.svg)](https://github.com/ivgenich/skills/actions/workflows/cv-tailor.yml)

```text
/plugin marketplace add ivgenich/skills
/plugin install crucible@ivgenich-skills
```

The other three install the same way; see [Install](#install).

![Terminal animation: a git diff that deletes a range check and adds a loop starting at index 1, then the two S1 findings from crucible's report (trimmed), removed-validation at shop/billing.py:6 and off-by-one at shop/billing.py:12, each with an evidence line, a repro and a fix](docs/assets/demo.gif)

*The diff is a small Python change with two planted bugs, re-created from the documented setup.
The report is the final output of a real headless `/crucible:crucible 2x1` run of crucible 1.0.0 on
it (4 min 14 s; the wait is cut and the report is trimmed to the two planted bugs). Full report:
[`example-report.md`](skills/crucible/docs/example-report.md).*

| Skill | What it does | Measured |
|---|---|---|
| [**crucible**](skills/crucible/) | Adversarial multi-agent code review. Finder agents each take one lens over the diff, validator agents try to refute every finding, and only what survives is reported, with a quoted evidence line and a concrete repro. Read-only. | [4 of 4 behaviour evals passed](skills/crucible/evals/RESULTS.md), one run per case |
| [**reclaim**](skills/reclaim/) | Finds the disk space Claude Code and Claude Desktop leave behind and deletes it safely. Scans first, asks once, re-checks every target before deleting, never deletes a transcript. | [Eval score 1.00 with the skill, 0.52 without](skills/reclaim/evals/RESULTS.md), 3 cases × 3 runs per arm |
| [**job-scan**](skills/job-scan/) | Daily job scan. Reads company job boards through their public APIs and the LinkedIn job-alert emails in your inbox, scores each role against your own fact ledger, and emails you one short digest. | [840 tests pass in CI](https://github.com/ivgenich/skills/actions/workflows/job-scan.yml) on Python 3.10 and 3.13 |
| [**cv-tailor**](skills/cv-tailor/) | Tailors your CV to one job ad and ships a two-page PDF in which every sentence traces to your fact ledger. | [463 checks pass in CI](https://github.com/ivgenich/skills/actions/workflows/cv-tailor.yml), including the ones that render a PDF in Chrome |

For crucible and reclaim the figure is a small behaviour eval run on the 1.0.0 work tree shortly
before release. Files in both plugins were edited after the runs (crucible is now at 1.0.1, reclaim at 1.0.2),
and the evals have not been run again. The linked pages give the method, the per-case results, which
files changed, and the limits. For job-scan and cv-tailor it is the test count from the CI run on
the commit that released cv-tailor 1.0.1 (job-scan is at 1.0.0): no eval run of theirs is recorded
in this repository.

## Install

Add this repository as a plugin marketplace, then install the skill you want:

```text
/plugin marketplace add ivgenich/skills
/plugin install crucible@ivgenich-skills
/plugin install reclaim@ivgenich-skills
/plugin install job-scan@ivgenich-skills
/plugin install cv-tailor@ivgenich-skills
```

Or use the [`skills`](https://github.com/vercel-labs/skills) CLI, which copies skill folders into
your project (tested with Claude Code):

```bash
npx skills add ivgenich/skills --list             # show the four skills
npx skills add ivgenich/skills --skill reclaim    # install one
```

This route installs only each skill's own folder. crucible then runs without its reviewer agent
and its report says `Degraded:` until you copy `agents/crucible-reviewer.md` as in the lines below,
and cv-tailor still needs its one Node package (`scripts/install-deps.sh`).

Or copy a skill folder by hand:

```bash
git clone https://github.com/ivgenich/skills.git
mkdir -p ~/.claude/skills ~/.claude/agents     # a fresh machine has neither folder yet
cp -R skills/skills/reclaim ~/.claude/skills/reclaim
cp -R skills/skills/crucible/skills/crucible ~/.claude/skills/crucible
cp skills/skills/crucible/agents/crucible-reviewer.md ~/.claude/agents/
cp -R skills/skills/job-scan ~/.claude/skills/job-scan
cp -R skills/skills/cv-tailor ~/.claude/skills/cv-tailor
bash ~/.claude/skills/cv-tailor/scripts/install-deps.sh   # cv-tailor's one Node package
```

Each skill's README covers usage, configuration, its safety model and its limitations.

## job-scan and cv-tailor work together

job-scan finds and scores roles; cv-tailor writes the CV for the one you pick. They share:

- **One fact ledger.** A single Markdown file of facts about you, read by both skills
  ([format](skills/job-scan/references/ledger-format.md)). `/job-scan setup` or
  `/cv-tailor setup` drafts it from your current CV and saves it only after you approve the exact
  text. Both skills find it in the same place.
- **The tracker's "Copy tailor command" button.** It copies `/job-scan tailor <job_key>`; pasted
  into Claude Code, it hands that role's ad to cv-tailor, and the finished PDF is linked back to
  the role on the tracker. The plain `/job-scan` name works for the plugin and for a personal copy;
  if another skill answers to it, use `/job-scan:job-scan tailor <job_key>`.
- **One setup is enough to start.** After `/job-scan setup` you do not draft the ledger again.
  cv-tailor still needs a master CV page (the HTML each tailored CV starts from): if there is none,
  your first tailor run builds it from the ledger and asks you to approve it before tailoring.
  Running `/cv-tailor setup` once does the same up front and also checks the PDF renderer.
- **Local tailoring.** CVs are always tailored on your own computer, even when job-scan runs on a
  cloud schedule: the cloud task never runs cv-tailor, and your CVs stay out of its data
  repository.

Install both to use the button; each skill also works on its own.

## License

[MIT](LICENSE)
