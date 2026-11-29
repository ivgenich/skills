# skills

Claude Code skills by Ivgeni Chertok. Each one is packaged as a Claude Code plugin, comes with
tests and CI, and documents why each of its rules exists.

| Skill | What it does |
|---|---|
| [**crucible**](skills/crucible/) | Adversarial multi-agent code review: finder agents each take one lens over the diff, validator agents try to refute every finding, and only what survives is reported, each with a quoted evidence line and a concrete repro. Read-only. JSON/SARIF output and a CI gate, incremental re-review with `--since`, opt-in `--with-tools`. |
| [**reclaim**](skills/reclaim/) | Finds the disk space Claude Code and Claude Desktop leave behind (superseded CLI builds, debug logs, dead scratchpads, Desktop caches, the agent VM image, leftover worktrees) and deletes it safely. Scans first, asks once, re-checks every target before deleting, never deletes a transcript. Also a standalone CLI. |

## Install

Add this repository as a plugin marketplace, then install the skill you want:

```text
/plugin marketplace add ivgenich/skills
/plugin install crucible@ivgenich-skills
/plugin install reclaim@ivgenich-skills
```

Or copy a skill folder by hand:

```bash
git clone https://github.com/ivgenich/skills.git
cp -R skills/skills/reclaim ~/.claude/skills/reclaim
cp -R skills/skills/crucible/skills/crucible ~/.claude/skills/crucible
cp skills/skills/crucible/agents/crucible-reviewer.md ~/.claude/agents/
```

Each skill's README covers usage, configuration, its safety model and its limitations.

## License

[MIT](LICENSE)
