# Changelog

## 1.0.2 — 2026-12-13

Bug fix. Upgrading is recommended.

- **An open file could be reported as not open.** reclaim runs with `pipefail`, and some checks piped
  a command into `grep -q`, so the command's own exit status could decide the answer. The worst case
  was the `/proc` open-file check (used on Linux when `lsof` is not installed): the command that lists
  open files can end with a failed `readlink` (for example, a process that just exited), and then
  the check read "not open" even when the file was in the list. A `grep -q` that exits on its first
  match could cause the same false answer through a closed pipe. The prunable-worktree check had the
  same pattern. Each check now gives `grep` its input with `< <(...)`, so only grep's own answer
  counts (shellcheck SC2337). macOS, where reclaim uses `lsof`, was not affected by the open-file case.
- **The ID, version and project-name checks match the whole value.** They used `printf | grep`,
  which accepted a value if any one of its lines matched. They now use bash's `[[ =~ ]]` on the
  whole value, so a value with a newline in it is rejected.
- The tests use the same `< <(...)` form for their git checks.

## 1.0.1 — 2026-11-30

Security release. Upgrading is recommended.

- **The scan no longer runs programs named in a repository's own git config.** Before 1.0.1, the
  read-only `scan` (the one step that needs no permission prompt) ran `git status` in worktrees of
  any repository under the dev roots or the scratch root. That honoured repo-local settings such as
  `core.fsmonitor` and filter drivers, so a repository unpacked from an archive with its `.git` could
  run a command during the scan. Now reclaim reads each repository's config files (common config,
  `config.worktree`) with git's config parser alone before it runs any git command there. When a
  key can run a program (fsmonitor hooks, filter, diff and merge drivers, `core.hooksPath`, pagers,
  editors, credential helpers, includes, promisor remotes and more), or a config file cannot be
  parsed, the worktrees are held as "repository config can run commands" and git is never run in
  that repository. Repositories are resolved from their `.git` files without running git.
- **Every git command runs hardened**, in `scan` and `apply` alike: system config off; fsmonitor,
  hooks and the untracked cache off on the command line; no pager, no lazy fetch, stdin closed.
  The backup ref written before a worktree is removed can no longer trigger a
  `reference-transaction` hook. `git status` no longer enters submodules, and a worktree holding a
  populated submodule or another nested repository is held (its own config is never checked).
- **Ignored files with spaces in their names are no longer mistaken for build output.** The
  worktree check split `git status` output on whitespace, so an ignored file such as
  `Q3 target accounts.xlsx` counted as regenerable (because of the word "target"). The worktree was
  rated SAFE, and approving the WORKTREE tier would have deleted the file. Status is now read with
  `-z`. Names are matched against whole directory names and never against the file name. Generic
  build names (`build`, `dist`, `out`, `target`, `coverage`, `.cache`) count only for the ignored
  directory itself, at the worktree root or a package root. So `docs/out/` or a file ignored inside
  a tracked `target/` keeps the worktree. A SAFE worktree now lists the ignored build directories
  that go with it.
- Tests: 30 (three new regression tests for the above).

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
