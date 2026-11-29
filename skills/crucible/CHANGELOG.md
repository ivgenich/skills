# Changelog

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
