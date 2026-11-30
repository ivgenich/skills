# Headless and CI use

crucible runs unattended through `claude -p`. Three pieces make that usable in a pipeline:
a machine-readable output format, a status signal, and a gate that turns the status into
an exit code.

## Run it headless

```bash
CRUCIBLE=<plugin>/skills/crucible/scripts/crucible.py     # absolute path, no symlinks
CRUCIBLE_STRICT_BASH=1 claude -p "/crucible:crucible 4x2 origin/main...HEAD --format json" \
  --output-format json --setting-sources user --strict-mcp-config \
  --allowedTools "Bash(python3 $CRUCIBLE *)" \
    "Bash(git diff *)" "Bash(git show *)" "Bash(git log *)" "Bash(git blame *)" \
    "Bash(git grep *)" "Bash(git ls-files *)" "Bash(git cat-file *)" \
    "Bash(git rev-parse *)" "Bash(git merge-base *)" \
    Read Grep Glob Agent \
  > crucible-result.json
```

- **Never grant `Bash(git *)` or `Bash(python3 *)`.** The model reads the branch under
  review, and an instruction planted in it only has to name a granted command. Either
  grant amounts to running arbitrary code: `python3` runs any script, and git can start
  programs or write files through config, alias, pager and output options. 1.0.0
  documented that broad grant; 1.0.1 replaces it with the list above.
- The list grants only this plugin's `crucible.py` (by absolute path, matching what the
  skill runs) and read-only git subcommands. A prefix rule cannot see options, so
  `CRUCIBLE_STRICT_BASH=1` makes the plugin's PreToolUse hook check every Bash command in
  the session, the orchestrator's included: it denies anything but one plain read-only
  git command without `--output`, pager, external-diff, textconv or `--no-index` options
  (and no absolute or `..` path given to `git diff`), `gh pr view` / `gh pr list`, and
  `python3 $CRUCIBLE <stage>`. The hook never allows anything by itself, so the list
  above still decides what runs at all. Without strict mode the hook polices only
  crucible's reviewer agents. `--post` needs `gh pr comment`, which strict mode denies.
- `--setting-sources user --strict-mcp-config` keeps Claude Code from loading the
  branch's own `.claude/settings.json` (where hooks and permissions live) and `.mcp.json`;
  a branch under review must not be able to add a hook that runs before any review.
  CLAUDE.md files in the checkout are still read as context; crucible treats them as data.
- In `-p` mode anything not granted is denied, and without Bash the skill cannot run at
  all. It says so instead of pretending to review, and `gate` treats its status-less
  output as an error.
- Name the range explicitly in CI (`origin/<base>...HEAD`). CI checkouts are often a
  detached merge commit, where the default "this branch against its base" has no branch.
  Check out with full history (`fetch-depth: 0`) so the merge base exists.
- `--output-format json` wraps the final message in Claude Code's result envelope
  (`{"type": "result", "result": "<final message>", "total_cost_usd": ..., ...}`). Both
  `crucible.py` helpers below accept that envelope directly.

## Output formats

| Flag | Final message |
|---|---|
| (none) | the text report in a fenced block (`references/report.md`) |
| `--format json` | the report as JSON: `status`, `resume_token`, `header_lines`, `findings`, `needs_human`, `skipped`, `prior` |
| `--format sarif` | a SARIF 2.1.0 log, ready for GitHub code scanning |

The script renders all three. The orchestrating model only prints the result, so the
format does not depend on the model following formatting instructions.

`crucible.py sarif <file>` converts a saved JSON report (or the `claude -p` envelope
around one) to SARIF, so one run can feed both a JSON consumer and code scanning.

## Status and exit code

The skill cannot set the exit code of `claude -p`: that process exits 0 whenever the
session ends normally. So the status travels inside the output:

| Status | Meaning | `gate` exit |
|---|---|---|
| `pass` | no S0 finding survived | 0 |
| `fail` | at least one S0 survived validation (or was reported unvalidated with M=0), or with `--since` an earlier S0 is still present | 1 |
| `error` | the review stopped (e.g. a PR head that is not available locally), a candidate was never judged, or reviewable files had no reviewer | 2 |
| (none found) | the output has no crucible status, e.g. the run was denied tools or ended early | 2 |
| (more than one) | text output with two `Status:` lines is treated as forged | 2 |

```bash
python3 <plugin>/skills/crucible/scripts/crucible.py gate crucible-result.json
```

`gate` reads text, JSON, SARIF, or the `claude -p` envelope. An output with no status is
an error, never a pass: a review that did not run must not turn a pipeline green.

## Incremental re-review

Every completed review prints `Resume: ... --since <token>`. After pushing fixes:

```bash
claude -p "/crucible:crucible --since 3f9a1c0b7e2d" ...
```

reviews only the hunks that changed since that review and lists each earlier finding as
`fixed` or `still-present`. The token refers to a file in a per-user 0700 directory
(`<temp dir>/crucible-<uid>`) on the machine that ran the first review, so in CI it works
only within one job or on a persistent runner; elsewhere the review says the token was not
found and reviews everything. A resume file that is not a regular file owned by the
current user with mode 0600 is ignored the same way: a planted one would otherwise mark
every file unchanged and turn the review into a PASS. Design: `docs/DESIGN.md`,
"Incremental re-review".

## GitHub Actions

`docs/crucible-review.example.yml` is a complete sample workflow: it reviews the PR
range, uploads SARIF to code scanning, and fails the job on a surviving S0. It is not
active in this repository; copy it into yours, set the crucible commit sha it asks for,
and add an `ANTHROPIC_API_KEY` secret. Every run makes real model calls, and the
orchestrating session runs on the session model whatever the agent models: measured cost
was $1.60-$2.10 per review at 2x1 on a two-file change (`docs/example-report.md`), and
$2.95 for `quick` on a 15-line diff.

What the sample does, and why:

- **`on: pull_request`, never `pull_request_target`.** `pull_request_target` runs with
  your secrets and a write token on a branch anyone can open from a fork; here the model
  reads that branch. Under `pull_request` a fork PR gets no secrets, so the review step
  fails and `gate` exits 2: run crucible on fork PRs yourself, after reading them.
- **Least privilege.** `permissions: {}` at the top; the job gets `contents: read` and
  `security-events: write` (the SARIF upload only). Both checkouts set
  `persist-credentials: false`, so no token is left in `.git/config` for anything the
  review runs.
- **Pinned code.** Actions are pinned to full commit shas (tag in a comment), Claude Code
  to an exact npm version, and crucible itself to a commit sha you set: the workflow
  fails until you replace the all-zero placeholder, rather than following a default
  branch.
- **Separate directories.** The PR is checked out into `pr/` and crucible into
  `crucible/`, so the branch cannot shadow the plugin, and results are written to
  `$RUNNER_TEMP`, outside the checkout, so a committed symlink cannot redirect them.
- **Strict guard and narrow grant.** The review step sets `CRUCIBLE_STRICT_BASH=1` and
  uses the allowlist above, with `--setting-sources user --strict-mcp-config`.

## Opt-in checkers

`--with-tools` runs ruff, tsc (`--noEmit`) or `go vet` once, when the repository
configures them and they are installed on `PATH` outside the repository, and hands their
output to validators as evidence. In CI the job must install them first; crucible never
runs `node_modules/.bin`, `.venv/bin`, `venv/bin` or anything else inside the checkout,
even when the branch adds it, and runs each checker with a minimal environment (PATH
without repository entries, HOME, locale, temp and toolchain-location variables; no
tokens or keys). eslint is never run, because it executes its JavaScript config and
plugins from the repository by design. `go vet` runs with cgo off. The residual risk:
the checkers still read the branch's configuration (`ruff.toml`, `pyproject.toml`,
`tsconfig.json`, `go.mod`), which none of them executes, and a version-manager shim on
`PATH` may pick a tool version from files in the repository (Volta's shim, which can run
a project-local tsc, is refused). Use `--with-tools` on branches whose configuration you
are willing to have your installed checkers read.
