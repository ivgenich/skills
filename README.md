# skills

Claude Code skills by Ivgeni Chertok. Each one is packaged as a Claude Code plugin, comes with
tests and CI, and documents why each of its rules exists.

| Skill | What it does |
|---|---|
| [**crucible**](skills/crucible/) | Adversarial multi-agent code review: finder agents each take one lens over the diff, validator agents try to refute every finding, and only what survives is reported, each with a quoted evidence line and a concrete repro. Read-only. JSON/SARIF output and a CI gate, incremental re-review with `--since`, opt-in `--with-tools`. |
| [**reclaim**](skills/reclaim/) | Finds the disk space Claude Code and Claude Desktop leave behind (superseded CLI builds, debug logs, dead scratchpads, Desktop caches, the agent VM image, leftover worktrees) and deletes it safely. Scans first, asks once, re-checks every target before deleting, never deletes a transcript. Also a standalone CLI. |
| [**job-scan**](skills/job-scan/) | Daily job scan: reads company job boards through their public APIs (Greenhouse, Lever, Ashby, Workable, Comeet, Workday, SmartRecruiters) and the LinkedIn job-alert emails in your inbox, scores each role against your own fact ledger with code-checked verbatim quotes, keeps a private tracker page and emails you one short digest. Runs locally or on a cloud schedule. |
| [**cv-tailor**](skills/cv-tailor/) | Tailors your CV to one job ad and ships a two-page PDF in which every sentence traces to your fact ledger. Independent drafting and refuting agents, then deterministic gates for the ATS text extractor, the AI screener and a human's quick scan. Needs Node 22.13+ and Chrome or Chromium to measure the PDF. |

## Install

Add this repository as a plugin marketplace, then install the skill you want:

```text
/plugin marketplace add ivgenich/skills
/plugin install crucible@ivgenich-skills
/plugin install reclaim@ivgenich-skills
/plugin install job-scan@ivgenich-skills
/plugin install cv-tailor@ivgenich-skills
```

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
