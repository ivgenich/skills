# Changelog

## 1.0.0 — 2026-11-29

First public release.

- `scan` (read-only) and `apply TIER...` with `--dry-run`, `--json`, `--help`, `--version` and
  documented exit codes.
- Tiers SAFE, CONFIRM, WORKTREE and VM; SPARED rows are reported and can never be applied.
- Targets: superseded CLI builds, old installers, debug logs of finished sessions, idle session
  sidecars, idle MCP logs, dead scratchpads, Claude Desktop caches, crash reports and bundled
  builds, the Desktop VM image, gitignored build output in clean worktrees, and clean, pushed,
  unlocked worktrees in Claude-owned locations.
- Safety gates: tier whitelist, plan age and roots signature, per-group target shapes, protected
  paths including any directory holding a transcript, physical-path containment, per-row liveness,
  open-file, Desktop-running and worktree re-checks at apply time, backup refs before worktree
  removal, and a test-mode root guard.
- Worktrees owned by a running session are held: scratchpad worktrees by path, `agent-<id>` and
  `wf_<x>-<n>` worktrees via their subagent transcripts, unknown owners while the repo has an
  active session. Pruning needs git 2.31+ and the row's own entry reported as prunable.
- Linux: `/proc` fallback when `lsof` is missing; pure-bash JSON escaping (no awk dialect issues).
- Worktrees inside a running session's scratchpad are held; repo-wide `git worktree prune` runs
  only when every prunable entry is Claude-owned, with a backup ref per pruned entry.
- The newest CLI or Desktop-bundled build is refused even from a hand-edited plan; partial
  removals exit 4; without `sort -V` (macOS 12 and older) version rows are skipped with a note.
- Never deletes transcripts (including `subagents/`), memory, `jobs/` or `daemon/` state.
- All roots overridable by environment; honours `CLAUDE_CONFIG_DIR` and `CLAUDE_CODE_TMPDIR`.
  CLI-side paths work on Linux; Claude Desktop handling is macOS-only.
- Plugin packaging, plain-bash test suite (27 tests), plugin evals, CI on macOS and Ubuntu.
- Paths containing any control character are never listed, so the TSV plan and JSON output stay valid.
