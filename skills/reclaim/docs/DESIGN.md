# Design notes

`reclaim` deletes files, so most of this document is about what it refuses to delete and why.
Each rule below came from either the official Claude Code documentation or a failure found while
building and reviewing the tool. The tests that prove each gate are in [`../tests/run.sh`](../tests/run.sh).

## Scope: what Claude Code already cleans

Claude Code runs its own retention sweep. Files older than `cleanupPeriodDays` (default 30) are
deleted from `~/.claude`: transcripts, `subagents/`, `tool-results/`, `debug/`, `paste-cache/`,
`shell-snapshots/`, `backups/` (newest five kept), plans, and the legacy `todos/`, `statsig/` and
`logs/`. `claude purge <project>` deletes one project's transcripts, memory, history lines and
config entry on request. See the official
[`.claude` directory reference](https://code.claude.com/docs/en/claude-directory).

`reclaim` therefore stays out of transcript retention and covers what the sweep does not reach:

| Target | Why the built-in sweep misses it |
|---|---|
| `~/.local/share/claude/versions/<old>` | CLI builds live outside `~/.claude` |
| Claude Desktop caches, crash reports, bundled CLI/VM builds | Desktop app directory, not `~/.claude` |
| Desktop agent VM image | Large, outside `~/.claude` |
| Scratchpads of dead sessions | Removed only with the transcript, and not by `claude purge` |
| Git worktrees under the scratch root or `<repo>/.claude/worktrees/` | Orphan-worktree cleanup is age-based only |
| `debug/` logs of finished sessions | Swept only after the retention period. Debug logs can grow very large: one public bug report described hundreds of GB |
| Idle sidecars (`tool-results/`, `workflows/`) of sessions whose transcript is gone | Orphans the sweep no longer links to a transcript |
| MCP log directories in the CLI cache | Outside `~/.claude` |

Removed after review: deleting `paste-cache/` and `shell-snapshots/` files older than 7 days (the
sweep already handles them, and doing it without a liveness check could break a long-running
session), pruning `backups/` (the sweep keeps five), and deleting payloads inside `jobs/` (the
docs list `jobs/` and `daemon/` as state to keep).

## Safety model

```
scan ──► plan.tsv (header: version, timestamp, roots signature)
                     │ user approves tiers
apply TIER... ──► tier whitelist ──► plan age + roots check ──► fresh live set + worktree census
                     │ for each row
                     ├─ valid_target   group-specific path shape, allowed tier for that group
                     ├─ is_protected   bare state dirs, transcripts, memory, dirs containing *.jsonl
                     ├─ recheck        liveness, open files, Desktop running, still quiet
                     └─ safe_rm        physical path strictly inside the group's root, no symlink,
                                       test-mode guard, then rm -rf (or nothing in --dry-run)
```

| Gate | Rule | Test |
|---|---|---|
| Tier whitelist | Only `SAFE`, `CONFIRM`, `WORKTREE`, `VM`, case-insensitive. `SPARED` and unknown words exit 2 before anything runs | `test_spared_tier_refused`, `test_unknown_tier_refused_and_case_insensitive` |
| Plan freshness | Plan older than `RECLAIM_PLAN_MAX_AGE` (30 min), malformed, or made with other roots: exit 3 | `test_no_plan_and_stale_plan_refused` |
| Target shape | Each group has a whitelisted shape: a version-named file in the versions dir, `projects/<p>/<uuid>/{tool-results,workflows}`, `<scratch>/<-project>/<uuid>`, named Desktop cache dirs, named VM image files. A hand-edited or hostile row that does not fit is refused (exit 4) | `test_paths_outside_roots_and_protected_dirs_refused` |
| Protection backstop | Bare `projects`, `agent-memory`, `skills`, `plugins`, `jobs`, `daemon`, `sessions`, `file-history`, `todos` and more; Desktop `Local Storage`, `IndexedDB`, `Session Storage`, cookies; any `*.jsonl`; any directory that contains one | `test_transcripts_never_deleted` |
| Containment | The physical path, parent symlinks resolved, must be strictly inside the group's root. Symlink targets are refused | `test_paths_outside_roots_and_protected_dirs_refused` |
| Liveness | Sessions from the PID registry (`sessions/<pid>.json` joined against `ps`), plus `$CLAUDE_CODE_SESSION_ID`, plus transcripts written in the last 2 h, plus any process's working directory (`lsof -d cwd`). Re-derived at apply time, per row | `test_live_session_spared` |
| Builds in use | Current version, the `~/.local/bin/claude` symlink target, and every build `lsof` shows open. Re-checked per row | `test_superseded_builds_and_lsof_held_build_kept` |
| Desktop | Desktop rows only while the app is closed, re-checked at apply time. Bundled builds: only version-shaped names, newest kept | `test_desktop_running_and_bundled_builds` |
| Worktrees | Only Claude-owned locations. SAFE requires unlocked, not owned by a live session (scratchpad path; `agent-<id>` / `wf_<x>-<n>` via `projects/*/<sid>/subagents/`; unknown owner held while a session in that repo is active), not in use, quiet for 2 h, `git status --porcelain -z --ignored=matching -uall` clean except regenerable dirs, and HEAD on a remote ref. Regenerable names match whole directory names, never the file name: unambiguous tool caches (`node_modules`, `__pycache__`...) at any depth; generic names (`build`, `dist`, `out`, `target`, `coverage`, `.cache`) only as the ignored directory itself, directly under the worktree root or a package root. Apply removes only approved rows that are still SAFE at the same HEAD. No `--force` | `test_worktrees_locked_dirty_ignored_unpushed_held`, `test_unapproved_or_changed_worktree_not_removed`, `test_worktree_in_live_session_scratchpad_held`, `test_agent_and_workflow_worktrees_owned_by_live_session_held`, `test_ignored_user_files_hold_whatever_their_names` |
| Repository config | Before any git command runs in a repository, its config files (common `config`, `config.worktree`) are read with `git config --file` from `/`, includes not followed; `.git` files and `commondir` are resolved without git. A key that can run a program (fsmonitor hook, `filter.*`, `*.textconv`, `*.driver`, `*command`, `*.program`, `core.hooksPath`, pager, editor, credential helper, `include*`, promisor remote, unknown extension) or an unparsable file holds every worktree of that repository, and git is never run in it. Every git call runs with `GIT_CONFIG_NOSYSTEM=1`, `-c core.fsmonitor=false -c core.hooksPath=/dev/null -c core.untrackedCache=false`, no pager, no lazy fetch, stdin closed; status does not enter submodules, and a worktree holding a populated submodule or nested clone is held (`git worktree remove` would enter it) | `test_repo_config_that_runs_programs_is_never_run`, `test_apply_never_runs_repo_hooks` |
| Stale registrations | `git worktree prune` is repo-wide, so it runs only when every prunable entry in the repo is Claude-owned, at most once per repo, after a backup ref for each entry. Requires git 2.31+ (the porcelain `prunable` line) and the row's own entry in the prunable list | `test_prune_never_drops_foreign_registrations`, `test_prune_skipped_on_old_git` |
| Newest build | The newest version-shaped CLI or Desktop-bundled build is refused even from a hand-edited row. Without `sort -V` no version row is produced or applied | `test_newest_bundled_build_refused`, `test_missing_sort_v_skips_version_rows` |
| Partial removal | A target that is still present after `rm -rf` is FAILED and the run exits 4 | `test_partial_removal_exits_4` |
| Reversibility | Before removal, `refs/reclaimed/<stamp>/<name>-<sha8>` is written in the owning repo, with a numeric suffix when one already exists | `test_backup_ref_written_and_unique` |
| Test mode | With `RECLAIM_TEST_ROOT` set, any root outside it aborts the run (exit 5), and `safe_rm` checks every target again | `test_test_mode_guard_blocks_outside_roots` |
| Read-only scan | `scan` writes only its plan; git runs with `--no-optional-locks` so not even the index is refreshed, and runs no program a repository's config names | `test_scan_is_read_only`, `test_repo_config_that_runs_programs_is_never_run` |
| Idempotence | A second apply finds everything already gone and exits 0 | `test_idempotent_second_run` |

## Lessons that shaped the rules

- **`pgrep -x claude` misses sessions.** In one check it found three of four running sessions. Liveness
  comes from the session registry, and the bias is toward false-live: a spared directory costs disk,
  a deleted live one costs work.
- **The process command line cannot identify the CLI build in use.** A running session's argv is just
  `claude`. An early draft matched build paths against `ps` output, found nothing, and queued a build
  two live sessions were executing. `lsof` on the versions directory showed the truth, and it is now
  the keep signal, re-checked per row.
- **A scratchpad directory's own mtime is not an activity signal.** Writes land in children; the
  directory's mtime stays at creation time. Quietness is "no file beneath changed in N days".
- **Worktree verdicts change daily.** A frozen table of verdicts was wrong in both directions within a
  week. Verdicts are always derived at runtime, at scan and again at apply.
- **Detached HEADs are the trap.** A detached worktree's commits belong to no branch and are invisible
  to `git branch --merged`. The check is `git branch -r --contains <sha>`; an empty result is HOLDS.
- **The default branch is not always `main`.** Comparing against a hardcoded branch would report
  "nothing to lose". Reachability from any remote ref avoids the question.
- **A stash does not block worktree removal.** Stashes live in the owning repo, so they survive. They
  are not a reason to hold a worktree.
- **`git worktree remove` deletes ignored files without `--force`.** A `.env` or a local database in a
  worktree would be lost. Any ignored file outside a known-regenerable directory makes the worktree HOLDS.
- **Split paths on NUL, not on whitespace.** 1.0.0 word-split quoted `git status` lines, so an ignored
  `Q3 target accounts.xlsx` looked like a `target/` build directory and its worktree was rated SAFE.
  Status is read with `-z`, and a generic build name counts only as the ignored directory itself.
- **A read-only git command can still run programs.** `git status` honours a repository's
  `core.fsmonitor` and filter drivers, and `git update-ref` runs its hooks. A repository under a dev
  root may have come from an archive, so its config is read before git runs there (1.0.1).
- **Locked worktrees are deliberate.** `git worktree lock` means "keep this"; they are HOLDS and do not
  count toward the reclaimable total.
- **The VM bundle must be deleted by filename.** Only the image files carry `.origin` content hashes.
  `sessiondata.img`, `efivars.fd` and the machine identifier files are local identity and not
  regenerable.
- **`head -n -1` is not portable.** It fails on macOS; the script uses `sed '$d'`. It runs on the
  macOS system bash 3.2.

## Not verified

- **Whether Claude Desktop re-downloads the VM image automatically, from where, and how large.** No
  manifest or source URL is on disk. The VM tier is never pre-selected, and the skill says so at the
  point of confirmation.
- **`disallowed-tools` with argument patterns.** The skills docs say `disallowed-tools` removes tools
  from the pool, but do not say whether a pattern such as `Bash(rm *)` is honoured, so the skill does
  not rely on it. Its protection is that only `scan` is pre-approved, so `apply` always prompts.
- **Linux.** CLI-side paths follow the documented layout (`$TMPDIR/claude-<uid>`, `~/.cache`). CI runs
  the suite on Ubuntu, but it has not been run on a real Linux machine with live sessions. Without
  `lsof`, open files and working directories come from `/proc/<pid>/{exe,fd,cwd}`. Claude Desktop
  handling is macOS-only and is skipped elsewhere.
