# Headless and CI use

crucible runs unattended through `claude -p`. Three pieces make that usable in a pipeline:
a machine-readable output format, a status signal, and a gate that turns the status into
an exit code.

## Run it headless

```bash
claude -p "/crucible:crucible 4x2 origin/main...HEAD --format json" \
  --output-format json \
  --allowedTools "Bash(git *)" "Bash(python3 *)" Read Grep Glob Agent \
  > crucible-result.json
```

- `--allowedTools` must grant `Bash(git *)` and `Bash(python3 *)`. In `-p` mode anything
  not granted is denied, and without Bash the skill cannot run at all. It says so instead
  of pretending to review, and `gate` treats its status-less output as an error.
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
`fixed` or `still-present`. The token refers to a file in the system temp directory of
the machine that ran the first review, so in CI it works only within one job or on a
persistent runner; elsewhere the review says the token was not found and reviews
everything. Design: `docs/DESIGN.md`, "Incremental re-review".

## GitHub Actions

`docs/crucible-review.example.yml` is a complete sample workflow: it reviews the PR
range, uploads SARIF to code scanning, and fails the job on a surviving S0. It is not
active in this repository; copy it into yours and add an `ANTHROPIC_API_KEY` secret.
Every run makes real model calls, and the orchestrating session runs on the session model
whatever the agent models: measured cost was $1.60-$2.10 per review at 2x1 on a two-file
change (`docs/example-report.md`), and $2.95 for `quick` on a 15-line diff.

## Opt-in checkers

`--with-tools` runs the repository's own configured and installed checkers (tsc
`--noEmit`, `go vet`, `ruff check`, `eslint`) once, read-only, and hands their output
to validators as evidence. In CI that means the job must have installed the project's
dependencies first. eslint loads its JavaScript config from the repository, which is code
execution, so use `--with-tools` only on code you would run anyway.
