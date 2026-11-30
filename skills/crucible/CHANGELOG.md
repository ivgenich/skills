# Changelog

## 1.0.1 — 2026-11-30

Security release. Upgrade if you use `--with-tools`, `--since`, the headless command or the
sample GitHub Actions workflow.

- `--with-tools` no longer runs checker binaries from the repository under review
  (`node_modules/.bin`, `.venv/bin`, `venv/bin` or anything else inside it): ruff, tsc and
  `go vet` are taken only from `PATH` entries outside the repository and run with a minimal
  environment, without tokens or keys. eslint is no longer run, because it executes its
  configuration. File arguments follow `--`, and `go vet` runs with cgo off.
- `--state` accepts only a private state file created by `crucible.py args`, so the
  `--with-tools` opt-in cannot come from a file supplied by the reviewed branch.
- Evidence is never read through a symlink or from outside the repository: changed files
  that are symlinks are skipped, `..` paths are refused, and every working-tree read
  requires a regular file inside the repository root.
- The documented headless and CI allowlist no longer grants `Bash(git *)` or
  `Bash(python3 *)`; it names this plugin's `crucible.py` and read-only git subcommands.
  A new plugin PreToolUse hook holds the reviewer agents' shell to plain read-only git
  commands; `CRUCIBLE_STRICT_BASH=1` applies the same rule to a whole headless session.
- The sample workflow uses `pull_request` (with a warning against
  `pull_request_target`), least-privilege permissions, no persisted checkout token, a
  pinned crucible commit, pinned actions and an exact Claude Code version, and ignores the
  branch's own Claude Code settings and MCP configuration.
- State and resume files live in a per-user 0700 directory, and a resume file is ignored
  unless it is owned by the current user with mode 0600.
- This repository's CI pins its actions to commit shas and Claude Code to an exact
  version, and validates the plugin with `--strict`.

## 1.0.0 — 2026-11-29

First public release.

- Adversarial review pipeline: finder agents, each with one of 15 lenses (absence,
  correctness, failure paths, security, tests, data, contracts, concurrency, resources,
  repo conventions, history, performance, observability, supply chain, docs), then M
  validator agents per location that try to refute each finding. Only survivors are reported.
- Deterministic stages in `skills/crucible/scripts/crucible.py` (Python 3 standard library):
  argument parsing, base resolution, per-target file sets and triage, secret scan, scope
  fingerprint, lens assignment, agent budget and token estimate, evidence re-anchoring,
  dedup, vote tally, report-time re-verification, ranking and caps. Unit tests in `tests/`.
- Read-only plugin agent `crucible:crucible-reviewer` (no Write or Edit) for every subagent.
- Presets `quick` (3x1 on Sonnet) and `deep` (10x3); per-stage model flags
  `--finder-model` and `--validator-model`.
- Targets: branch (default, committed plus uncommitted), committed, staged, unstaged,
  worktree, last commit, any commit, branch name, `a...b` range, paths, GitHub PR.
- The final report is rendered by `finalize` and printed verbatim, so its shape does not
  depend on the model following formatting instructions.
- Headless and CI use: `--format json` and `--format sarif` (SARIF 2.1.0), a
  `Status: PASS|FAIL|ERROR` line in every report (FAIL when an S0 finding survived),
  `crucible.py gate` to turn any output into an exit code, `crucible.py sarif` to convert a
  JSON report, and a sample GitHub Actions workflow in `docs/` (`docs/ci.md`).
- Incremental re-review: every report prints a resume token; `--since <token>` re-reviews
  only the hunks changed since that review and marks each earlier finding `fixed` or
  `still-present`.
- Opt-in `--with-tools`: runs the repository's own configured and installed checkers (tsc
  `--noEmit`, `go vet`, `ruff check`, `eslint`) once, read-only, and gives their output to
  validators as evidence.
- Eval suite for `claude plugin eval` (`evals/`): seeded bug, clean diff, pushed-branch
  default target, prompt injection in the diff.
- Design notes with the failure behind each rule: `docs/DESIGN.md`.
