# reclaim

A Claude Code skill, and a standalone CLI, that finds the disk space Claude Code and Claude Desktop
leave behind and deletes it safely. It always scans first and asks once. It never deletes a
transcript, and it re-checks every target right before deleting it.

```text
$ reclaim scan
CLAUDE DISK RECLAIM — …
live sessions: 7   worktrees checked: 61   desktop: RUNNING

── SAFE — 711 MB
      364 MB  cli/versions       ~/.local/share/claude/versions/<old build>
             superseded build (current <current build>)
…
TOTALS  safe 711 MB | confirm 11 MB | worktree 0 KB | vm 0 KB | spared 16.1 GB
```

These figures come from one scan on one machine with Claude Desktop running, so its caches and VM
image were spared, and every Claude worktree belonged to a running session or was locked. Your numbers will differ.

## Do you need this?

Claude Code already cleans up after itself. Check these first:

- **Transcripts and session data**: `cleanupPeriodDays` in `settings.json` (default 30 days) runs an
  automatic sweep of transcripts, `subagents/`, `tool-results/`, `debug/`, `paste-cache/`,
  `shell-snapshots/` and `backups/`. Lower it if transcripts are the problem.
- **One project's history**: `claude purge <path>` (`--dry-run` to preview).

`reclaim` covers what those don't reach:

| What | Where | Tier |
|---|---|---|
| Superseded CLI builds (not current, not the symlink target, not open) | `~/.local/share/claude/versions/` | SAFE |
| Old installer downloads | `~/.claude/downloads/` | SAFE |
| Debug logs of sessions that are not running | `~/.claude/debug/` | SAFE |
| Idle `tool-results/`, `workflows/` sidecars of sessions whose transcript is gone | `~/.claude/projects/<p>/<session>/` | SAFE |
| Same sidecars for sessions that are still resumable | same | CONFIRM |
| Idle MCP log dirs | `~/Library/Caches/claude-cli-nodejs/` | SAFE |
| Scratchpads of sessions that are not running | `/tmp/claude-<uid>/<project>/<session>/` | CONFIRM |
| Claude Desktop Chromium caches, crash reports | `~/Library/Application Support/Claude/` | CONFIRM |
| Superseded Desktop-bundled CLI and VM builds | `…/Claude/claude-code{,-vm}/<version>` | CONFIRM |
| Gitignored build output inside clean worktrees | `node_modules`, `dist`, `build`, `.next`, `target` | CONFIRM |
| Clean, pushed, unlocked git worktrees Claude created | scratch root, `<repo>/.claude/worktrees/` | WORKTREE |
| Desktop agent VM image (re-download unverified) | `…/Claude/vm_bundles/claudevm.bundle/` | VM |

It never touches transcripts (`*.jsonl`, including `subagents/`), auto memory, `agent-memory/`,
`jobs/`, `daemon/`, `sessions/`, `file-history/`, history, settings, credentials, skills, plugins,
Desktop `Local Storage`, `IndexedDB` or `Session Storage`, or worktrees outside Claude-owned
locations. Each scan lists these under SPARED, so you can see they were considered.

## Safety model

`scan` is read-only. `apply` deletes only rows from a plan less than 30 minutes old, in the tiers
you name. Before each delete it re-checks the row:

- **Tier whitelist**: only `SAFE`, `CONFIRM`, `WORKTREE` and `VM`. `SPARED` and unknown names exit 2.
- **Target shapes**: each kind of row must match a whitelisted path shape inside its root. Paths
  are resolved physically, so a symlink cannot point a delete outside the root.
- **Protected paths**: bare state directories, transcripts, memory, and any directory that
  contains a `*.jsonl` are refused, whatever the plan says.
- **Liveness**: the session registry is joined against `ps`. Recent transcript writes, process
  working directories (`lsof`) and open files also count. Desktop rows are skipped while Desktop
  runs.
- **Worktrees**: a worktree is removed only if the scan listed it as SAFE, you approved it, and
  it is still clean, pushed and unlocked at the same HEAD, and the session that owns it is not running. Ownership comes from the scratchpad path or, for
  `<repo>/.claude/worktrees/agent-<id>` and `wf_<x>-<n>`, from the matching subagent transcript.
  If the owner is unknown, the worktree is held while any session in that repo is active. It must have no untracked files and no
  ignored files beyond regenerable build dirs, so a `.env` means it is kept. Generic build names
  (`build`, `dist`, `out`, `target`) count only as the ignored directory itself, at the worktree
  root or a package root, and never as part of a file name. No `--force`. A
  backup ref `refs/reclaimed/<stamp>/<name>-<sha>` is written first, so you can restore it. Stale
  registrations are pruned only when every prunable entry in that repo is Claude-owned, since
  `git worktree prune` is repo-wide, and each one gets a backup ref first.
- **Untrusted repositories**: a repository under a dev root may have come from an archive. Before
  running any git command in a repository, reclaim reads its config files. If any key can make
  git run a program (fsmonitor, filter or diff drivers, `core.hooksPath`, includes and others),
  its worktrees are held and git is never run there. Every git command also runs with system
  config, fsmonitor and hooks switched off.

Each gate has a test in [`tests/run.sh`](tests/run.sh). [`docs/DESIGN.md`](docs/DESIGN.md) maps
gates to tests and explains where each rule came from.

## Install

**As a plugin** (recommended):

```text
/plugin marketplace add ivgenich/skills
/plugin install reclaim@ivgenich-skills
```

**As a personal skill**, copy this folder:

```bash
git clone https://github.com/ivgenich/skills.git
cp -R skills/skills/reclaim ~/.claude/skills/reclaim
```

**Standalone**: no Claude needed, just bash and git.

```bash
git clone https://github.com/ivgenich/skills.git
skills/skills/reclaim/scripts/reclaim.sh scan
```

## Usage

In Claude Code, say "Claude is using too much disk" or run `/reclaim`. Arguments: `scan` (the
default), `dry-run`, or tier names to pre-select (`safe`, `confirm`, `worktree`, `vm`). Claude
runs the scan, shows the report, and asks once which tiers to apply. Only `scan` is
pre-approved, so the `apply` command always shows a permission prompt.

From a shell:

```bash
reclaim.sh scan                          # report + plan (read-only)
reclaim.sh scan --json                   # machine-readable plan
reclaim.sh apply SAFE CONFIRM --dry-run  # run every gate, delete nothing
reclaim.sh apply SAFE CONFIRM WORKTREE   # delete approved tiers
reclaim.sh apply safe --json             # results as JSON
```

Exit codes: `0` success · `1` runtime error (no plan) · `2` usage error (bad tier, SPARED) ·
`3` plan stale, malformed or from other roots · `4` some plan rows refused by a safety gate or only partially removed ·
`5` test-mode guard violation.

## Configuration

All optional. Every root can be overridden, which is also how the tests run in a sandbox.

| Variable | Default |
|---|---|
| `RECLAIM_CLAUDE_HOME` | `$CLAUDE_CONFIG_DIR`, else `~/.claude` |
| `RECLAIM_SCRATCH_ROOT` | `${CLAUDE_CODE_TMPDIR:-/tmp}/claude-<uid>` (Linux: `$TMPDIR` or `/tmp`) |
| `RECLAIM_VERSIONS_DIR` | `~/.local/share/claude/versions` |
| `RECLAIM_BIN_LINK` | `~/.local/bin/claude` |
| `RECLAIM_CLI_CACHE` | `~/Library/Caches/claude-cli-nodejs` (Linux: `~/.cache/claude-cli-nodejs`) |
| `RECLAIM_DESKTOP_DIR` | `~/Library/Application Support/Claude` (macOS only; empty disables) |
| `RECLAIM_DEV_ROOT` | colon-separated; default the existing ones of `~/Dev ~/dev ~/src ~/code ~/projects ~/work ~/repos` |
| `RECLAIM_STATE` | `${XDG_STATE_HOME:-~/.local/state}/reclaim` (plan file lives here) |
| `RECLAIM_PLAN_MAX_AGE` | `1800` seconds |
| `RECLAIM_SIDECAR_DAYS` / `RECLAIM_SCRATCH_DAYS` / `RECLAIM_MCP_LOG_DAYS` | `14` / `3` / `14` |
| `RECLAIM_ACTIVE_MINUTES` | `120`: recent writes that mark a session or worktree active |
| `RECLAIM_TEST_ROOT` | test mode: refuse any root or target outside this directory |

Repositories are found as child repos of `RECLAIM_DEV_ROOT` entries, plus any repo that owns a
worktree under the scratch root.

## Development

```bash
shellcheck scripts/reclaim.sh tests/run.sh
tests/run.sh                    # 30 tests, fixtures under /private/tmp/claude-<uid>/reclaim-tests (Linux: /tmp/...)
claude plugin validate .claude-plugin/plugin.json
claude plugin eval . --runs 1 --ablation none   # triggering and safety evals (uses model calls)
```

## Limitations

- CI runs on macOS and Ubuntu. On Linux the CLI-side paths work and Claude Desktop is skipped.
  Without `lsof`, open files and working directories come from `/proc`. With neither, every
  build counts as in use.
- Pruning stale worktree registrations needs git 2.31 or newer. On older git it is skipped.
- Whether Claude Desktop re-downloads the VM image automatically is unverified. The VM tier is
  never pre-selected.
- Worktrees are found only in repositories under `RECLAIM_DEV_ROOT` or referenced from the
  scratch root.
- A repository whose own config can make git run a program is never touched. That includes
  `core.hooksPath` (set by husky, for example) and a filter driver kept in the repository's config
  (`git lfs install --local`), so its Claude worktrees stay HOLDS. Remove them by hand if you
  trust the repository.
- Liveness detection is deliberately conservative. A directory may be spared that could have
  gone. Run it again later.
- On macOS 12 and older `sort -V` is missing; the scan then skips CLI and Desktop build rows
  and says so.
- The size figures come from `du -sk` at scan time. `apply` reports what it actually freed.

## License

MIT, see [LICENSE](LICENSE).
