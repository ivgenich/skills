# skills

Claude Code skills by Ivgeni Chertok. Each one is packaged as a Claude Code plugin, comes with
tests and CI, and documents why each of its rules exists.

| Skill | What it does |
|---|---|
| [**reclaim**](skills/reclaim/) | Finds the disk space Claude Code and Claude Desktop leave behind (superseded CLI builds, debug logs, dead scratchpads, Desktop caches, the agent VM image, leftover worktrees) and deletes it safely. Scans first, asks once, re-checks every target before deleting, never deletes a transcript. Also a standalone CLI. |

## Install

Add this repository as a plugin marketplace, then install the skill you want:

```text
/plugin marketplace add ivgenich/skills
/plugin install reclaim@ivgenich-skills
```

Or copy a skill folder by hand:

```bash
git clone https://github.com/ivgenich/skills.git
cp -R skills/skills/reclaim ~/.claude/skills/reclaim
```

Each skill's README covers usage, configuration, its safety model and its limitations.

## License

[MIT](LICENSE)
