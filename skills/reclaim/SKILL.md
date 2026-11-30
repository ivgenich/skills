---
name: reclaim
description: >
  Finds and safely deletes the disk space Claude Code and Claude Desktop leave behind that
  their built-in cleanup does not cover: superseded CLI builds, idle session sidecars, debug
  logs, dead scratchpads, Claude Desktop caches and bundled builds, the Desktop agent VM image,
  and leftover git worktrees Claude created. Use when the user says Claude is using too much
  disk, asks why ~/.claude is so big, wants to clean up Claude storage or caches, free disk
  space taken by Claude, or remove old Claude worktrees (also the Hebrew "לנקות מקום" /
  "קלוד תופס יותר מדי מקום"). Always scans and reports before deleting; every deletion needs
  one explicit batched confirmation. Not for general Mac cleanup (Xcode, Docker, Downloads,
  node_modules outside Claude worktrees).
argument-hint: "[scan | dry-run | safe | confirm | worktree | vm]"
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/scripts/reclaim.sh scan *), Read
---

# reclaim

Requested: `$ARGUMENTS` (empty means `scan`).

All measurement and all deletion go through `${CLAUDE_SKILL_DIR}/scripts/reclaim.sh`. Never
hand-roll `rm`, `find -delete`, `git worktree remove` or `git worktree prune` for this task:
every safety gate lives in the script, and ad-hoc commands bypass all of them.

## 1. Scan (read-only, always first)

Run exactly:

```bash
${CLAUDE_SKILL_DIR}/scripts/reclaim.sh scan
```

Show the report to the user before asking anything, including the SPARED block: it proves each
protected path was considered. Do not quote sizes from anywhere but this run.

## 2. Ask once

Use `AskUserQuestion` with `multiSelect: true`. Offer only tiers the scan found, with the sizes
from this report in the labels. If the user named tiers in `$ARGUMENTS`, pre-select those, but
still ask.

- **SAFE**: superseded CLI builds, idle sidecars of sessions with no transcript, old installers,
  debug logs of sessions that are not running, idle MCP logs.
- **CONFIRM**: Desktop caches and crash reports, superseded Desktop-bundled builds, dead
  scratchpads, sidecars of still-resumable sessions, gitignored build output in clean worktrees.
- **WORKTREE**: list each worktree path and branch from the report in the option description,
  with the ignored build directories the report says are removed with it.
- **VM**: never pre-select. Say in the description that whether Claude Desktop re-downloads the
  image automatically is unverified, and that Desktop should be quit first.

If `$ARGUMENTS` is `dry-run`, skip the question and run step 3 with `--dry-run` for every tier
except VM.

## 3. Apply the approved tiers

```bash
${CLAUDE_SKILL_DIR}/scripts/reclaim.sh apply SAFE CONFIRM
```

Pass only the tiers the user picked. This command is deliberately not pre-approved, so the user
sees a permission prompt for it. The script rejects a plan older than 30 minutes (exit 3): scan
again and re-confirm. It re-checks every row (live sessions, open files, Desktop running,
worktree state) and applies only worktrees from the approved plan that are still safe.

## 4. Report

Give the measured total, every SKIPPED or REFUSED row with its reason, and the backup refs for
removed worktrees (`git -C <repo> worktree add <path> <ref>` restores one). Then stop.

## Rules

- A worktree is reclaimable only when the script says so. Never second-guess HOLDS and never
  pass `--force`.
- A worktree held because "repository config can run commands" may come from an untrusted
  archive. Do not run git (not even `git status`) in that repository to investigate. Tell the user
  which repository it is and let them decide.
- If Claude Desktop is running, its rows are SPARED: offer to rescan after the user quits it.
- If the real complaint is transcript growth, point to `cleanupPeriodDays` in `settings.json`
  (default 30 days) or `claude purge <project>`. This skill never deletes transcripts.
- Exit 4 means the plan contained rows the script refused. Report them; do not work around them.

`docs/DESIGN.md` explains each gate; `README.md` lists the environment overrides.
