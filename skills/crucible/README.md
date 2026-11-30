# crucible

**Adversarial multi-agent code review for Claude Code.** Several finder agents each review
your change through one narrow lens. Then independent validator agents, cast as the code's
author, try to refute every finding. Only what survives reaches the report, each finding
anchored to a verbatim source line and a literal repro.

Read-only by construction: the skill cannot edit files, its agents run without Write or
Edit, and the plugin's hook holds their shell to plain read-only git.

```
/crucible              # review this branch (commits + uncommitted work) with 6 finders x 2 validators
/crucible quick        # 3 finders x 1 validator, on Sonnet
/crucible #123 deep    # PR 123 with 10 finders x 3 validators
/crucible --since 3f9a1c0b7e2d   # after fixing: only what changed since that review
```

## Example

A real run of `/crucible:crucible 2x1` on a two-file Python change with two
planted bugs: an off-by-one that skips the first item, and a deleted input guard. It took
4 min 14 s and cost $2.09. Setup, command and the steps it took are in
[`docs/example-report.md`](docs/example-report.md), which also records the one line
corrected here after a bug fix (the coverage line).

```text
Scope: branch (committed + uncommitted vs base) | 2 reviewers × 1 validators
Target: skipped upstream origin/feature/bulk-discount — it is this branch's own copy, not a base.
Reviewed 2/2 files at b365224 | 2 reviewers × 1 validators
Status: PASS — no S0 finding survived.
Resume: re-review only what changes next with --since f122c63de533

S1  removed-validation  CONFIRMED (1-vote: 1 cannot-refute / 0 refuted)
    shop/billing.py:6
    Evidence:  return total_cents - (total_cents * percent) // 100
    Removed:   if not 0 <= percent <= 100:
    Mechanism: The percent range check and its ValueError were deleted with no replacement;
               the docstring still says percent must be 0..100, so the documented contract
               is unenforced and out-of-range percent yields negative or increased totals
               silently. Guard was added in 87520bd billing: apply_discount (initial commit,
               not a bug fix).
    Repro:     Given apply_discount(1000, 150), shop/billing.py:6 -> returns -500 instead of
               raising ValueError; apply_discount(1000, -50) -> returns 1500.
    Fix:       Restore if not 0 <= percent <= 100: raise ValueError("percent out of range")
               at the top of apply_discount.

S1  off-by-one  CONFIRMED (1-vote: 1 cannot-refute / 0 refuted)
    shop/billing.py:12
    Evidence:  for i in range(1, len(prices_cents)):
    Mechanism: The loop starts at index 1, so prices_cents[0] is never added, contradicting
               the docstring Sum of every price in the basket; every non-empty basket is
               short by its first item and a one-item basket totals 0.
    Repro:     Given bulk_total([500], 10), shop/billing.py:12 -> range(1, 1) is empty,
               returns 0 instead of 450; bulk_total([100, 200], 10) returns 180 instead of
               270.
    Fix:       Replace the index loop with total = sum(prices_cents).

S2  missing-validation  CONFIRMED (1-vote: 1 cannot-refute / 0 refuted)
    shop/billing.py:9
    Evidence:  def bulk_total(prices_cents: list[int], percent: int) -> int:
    Mechanism: New public entry point passes percent unvalidated to apply_discount, which no
               longer validates it; neither function checks the range.
    Repro:     Given bulk_total([0, 1000], 200), shop/billing.py:14 -> apply_discount(1000,
               200) returns -1000 with no error.
    Fix:       Validate 0 <= percent <= 100 in apply_discount (or bulk_total) and raise
               ValueError otherwise.

S2  missing-test  CONFIRMED (1-vote: 1 cannot-refute / 0 refuted)
    tests/test_billing.py:10
    Evidence:  assert bulk_total([], 10) == 0
    Mechanism: The only test of the new function uses an empty basket, which cannot detect
               the loop starting at index 1 and skipping the first price; no test calls
               bulk_total with a non-empty list.
    Repro:     Given bulk_total([1000], 0), shop/billing.py:12 -> returns 0 instead of 1000;
               bulk_total([500, 500], 0) returns 500; the suite still passes.
    Fix:       Add a non-empty-basket test such as assert bulk_total([1000, 2000], 10) ==
               2700.

+1 lower-severity findings suppressed.
```

## How it works

```mermaid
flowchart LR
    A[args] --> S[scope<br/>base, file set, triage,<br/>secret scan, fingerprint]
    S -->|nothing reviewable| E[Nothing to review<br/>zero agents]
    S --> P[plan<br/>lenses, budget,<br/>token estimate]
    P --> F1[finder L0<br/>absence]
    P --> F2[finder L1<br/>correctness]
    P --> F3[finder ...<br/>one lens each]
    F1 & F2 & F3 --> C[collect<br/>re-anchor evidence,<br/>dedup, group by line]
    C --> V[M validators per location<br/>told to REFUTE]
    V --> T[tally<br/>kill / CONFIRMED /<br/>PLAUSIBLE / needs human]
    T --> R[finalize<br/>re-verify scope,<br/>rank, cap, report]
```

Boxes in plain text (`args`, `scope`, `plan`, `collect`, `tally`, `finalize`) are
deterministic Python in [`skills/crucible/scripts/`](skills/crucible/scripts/), covered by
unit tests. The model does what needs judgement: reviewing, refuting, adjudicating.

What makes it different from a single-pass review:

- **Refute, don't confirm.** A model asked "is this real?" tends to agree. Validators are
  told to disprove each claim with a quoted line, and a refutation without one does not count.
- **Orthogonal lenses.** Fifteen lenses, each with a question only it asks: what was
  deleted, what fails halfway, what an attacker sends, what a rollback cannot undo, what
  a test cannot catch. Content triggers promote the relevant ones (a migration promotes the
  data lens).
- **Evidence is checked by code.** Every finding quotes one line of the new file; the script
  re-derives the line number and deletes any finding whose quote does not exist.
- **The tree is frozen.** A content fingerprint is taken before fan-out and re-checked before
  the report, so findings about code the author changed mid-review are dropped and said so.
- **Silence is an answer.** Zero findings is a valid report, with the list of what was
  checked. Nothing is padded.

## Install

### From the marketplace

```
/plugin marketplace add ivgenich/skills
/plugin install crucible@ivgenich-skills
```

Then run `/crucible:crucible` (plugin skills are namespaced), or ask for an adversarial
review in plain words.

### Manual copy

```bash
git clone https://github.com/ivgenich/skills ivgenich-skills
mkdir -p ~/.claude/skills ~/.claude/agents
cp -r ivgenich-skills/skills/crucible/skills/crucible ~/.claude/skills/crucible
cp ivgenich-skills/skills/crucible/agents/crucible-reviewer.md ~/.claude/agents/
```

Run it as `/crucible`. Without the agent file the review still works, but its subagents fall
back to the general-purpose type and are read-only by prompt only; the report then says
`Degraded:`. A manual copy also lacks the plugin's PreToolUse hook (`hooks/hooks.json`), so
the reviewer agents' shell is held to read-only git by their prompt alone.

Requires `git` and `python3` (3.9 or later, standard library only; CI tests 3.10 and 3.13). `gh` is needed only for
PR targets.

## Usage

`/crucible [quick|deep] [target] [NxM] [--format json|sarif] [--since TOKEN] [--with-tools] [--post]`

| Target | Reviews |
|---|---|
| *(none)*, `branch`, `all` | everything on this branch not on its base: commits **and** uncommitted work |
| `committed` | commits only |
| `staged`, `unstaged`, `worktree` | the index, unstaged edits plus new files, or both |
| `last` | the HEAD commit |
| `<sha>`, `HEAD~3` | that one commit (`HEAD~3...HEAD` for the commits after it) |
| `<branch-name>` | that branch against its own base |
| `a...b` | a range (two-dot `a..b` is rewritten to three-dot) |
| `src/auth lib/x.py` | the default target limited to those paths |
| `#123`, `pr 123`, a PR URL | a GitHub PR; its head must already be in your clone |
| any other words | focus guidance passed to every agent as data |

| Size | Finders × validators | Agents launched |
|---|---|---|
| `quick` | 3 × 1, Sonnet | 3 finders + 1 validator per flagged location |
| default (effort `high` or unset) | 6 × 2 | 6 finders + 2 validators per flagged location |
| effort `low` / `medium` / `xhigh` / `max` | 2×1 / 4×1 / 8×2 / 10×3 | as above; 8+ finders add one gap-hunting sweep agent |
| `deep` | 10 × 3 | 10 finders + 1 sweep + 3 validators per flagged location |
| `NxM`, `--agents N --validators M` | N in 1-14, M in 0-3 | hard cap: 40 agents in total |

**Cost.** Every run pays for the orchestrating session on your session model, plus every
agent it launches, so even small reviews are not cheap. Measured: $1.85-$2.09 for 2x1 on a
two-file change, and an independent run of `quick` on a 15-line diff cost $2.95
(`quick` puts the agents on Sonnet, not the orchestrator). Cost grows with agents and diff
size. Before any agent launches, the run prints a
`Budget:` line with the exact agent ceiling and a rough input-token estimate computed from
the prompt templates, the diff and the changed files. `M=0` skips validation and stamps
the report `UNVALIDATED`. `--finder-model` and `--validator-model` (`sonnet`, `opus`,
`haiku`, `inherit`) override the per-stage models. `--post` is the only way it ever
comments on a PR.

| Flag | Effect |
|---|---|
| `--format json` / `--format sarif` | the final message is the report as JSON, or a SARIF 2.1.0 log (default: the text report) |
| `--since <token>` | re-review only the hunks changed since the review that printed `Resume: ... --since <token>`, and mark each earlier finding `fixed` or `still-present` |
| `--with-tools` | run ruff, tsc `--noEmit` or `go vet` once, when the repository configures them and they are installed on `PATH` outside the repository, and give their output to validators as evidence. Never runs a binary from the reviewed tree (`node_modules/.bin`, `.venv/bin`, ...), never eslint (it executes its config); checkers get no tokens or keys. Off by default: they still read the branch's config files |
| `--post` | post the report as a PR comment (never inferred) |

Every report ends its header with `Status: PASS`, `FAIL` (an S0 finding survived, or with
`--since` an earlier S0 is still present) or `ERROR` (the review stopped, a candidate was
never judged, or a reviewable file had no reviewer). A `Resume:` token follows unless the
status is ERROR.

## Headless and CI

```bash
CRUCIBLE=<plugin>/skills/crucible/scripts/crucible.py     # absolute path
CRUCIBLE_STRICT_BASH=1 claude -p "/crucible:crucible 4x2 origin/main...HEAD --format sarif" \
  --output-format json --setting-sources user --strict-mcp-config \
  --allowedTools "Bash(python3 $CRUCIBLE *)" "Bash(git diff *)" "Bash(git show *)" \
    "Bash(git log *)" "Bash(git blame *)" "Bash(git grep *)" "Bash(git ls-files *)" \
    "Bash(git cat-file *)" "Bash(git rev-parse *)" "Bash(git merge-base *)" \
    Read Grep Glob Agent > result.json
python3 "$CRUCIBLE" sarif result.json > crucible.sarif
python3 "$CRUCIBLE" gate result.json   # exit 1 if an S0 survived
```

Never grant `Bash(git *)` or `Bash(python3 *)` for a review: the model reads the branch,
and either grant lets an instruction planted in it run code. `CRUCIBLE_STRICT_BASH=1`
makes the plugin's hook deny every Bash command in the session except plain read-only git
and this `crucible.py`. `claude -p` itself exits 0 whenever the session ends normally, so
the status travels in the output and `gate` turns it into an exit code (2 when no status
is found, so a run that was denied its tools never passes). Details, the
incremental-review caveats for CI, and a sample GitHub Actions workflow (not active
here): [`docs/ci.md`](docs/ci.md),
[`docs/crucible-review.example.yml`](docs/crucible-review.example.yml).

## When to use the built-in `/code-review` instead

Use `/code-review` for an everyday look at a change: it is built in, faster and cheaper.
Use crucible when a wrong "looks good" is expensive (a migration, an auth change, a
concurrency fix, a release branch) and you want each finding to have survived an attempt
to disprove it. Use `/security-review` for a security-only pass and `/simplify` for
behavior-preserving cleanup.

## Design

Every rule traces to a failure: the review that raced its author, the finding that was
already fixed, eight agents hunting a feature that existed only in the branch name, and two
identical findings with opposite verdicts. They are written up, with what a self-review
found before this release, in [`docs/DESIGN.md`](docs/DESIGN.md).

## Development

```bash
python3 -m unittest discover -s tests -v   # unit tests, standard library only
claude plugin validate .                   # manifest, skill and agent schema
claude plugin eval . --scaffold --trust-plugin --ablation none --runs 1 \
  --allow-tools "Bash(git *)" "Bash(python3 *)"   # behavior evals on synthetic repos only
```

On macOS the eval sandbox can block Apple's `/usr/bin/git` shim (it fails writing its
`xcrun` cache); put a standalone git first on `PATH` (for example
`PATH=/opt/homebrew/bin:$PATH`) when running the evals.

The eval suite in [`evals/`](evals/) has four cases: a seeded bug is found, a clean diff
produces no blocking findings, the default target on a branch pushed with `-u` is not empty,
and an instruction planted in the diff is reported rather than obeyed. On 2026-11-29 all four
passed, one run each (Claude Code 2.1.332, 6 min wall clock, $4.63 reported).

## Limitations

- **Cost and time.** A default run launches 6 finders and up to two validators per flagged
  location; on a large diff that is many minutes and a meaningful share of a usage plan.
- **Read-only for shell rests on a hook.** Agents have no Write or Edit tool. They keep Bash
  for `git show`, `git log` and `git grep`, and the plugin's PreToolUse hook denies any
  of their Bash commands other than one plain read-only git command (no `--output`,
  pager, external-diff, textconv or `--no-index` options) or `gh pr view` / `gh pr list`.
  The hook needs a Claude Code version that reports the agent type to hooks (2.1.332
  does); without it, or in a manual copy, the ban is in their prompt only. It is
  registered for every Bash call while the plugin is enabled, but outside crucible's
  agents (and without `CRUCIBLE_STRICT_BASH=1`) it is a shell check that exits at once,
  and it never allows a command, only denies. The
  orchestrating session is held to the same rule only with `CRUCIBLE_STRICT_BASH=1`. The
  scripts themselves only read git (with `GIT_OPTIONAL_LOCKS=0`) and write files in a
  per-user 0700 temp directory outside the repository.
- **Symlinks are not followed.** A changed file that is a symlink is skipped, and evidence
  anchors only to regular files inside the repository, so a branch cannot make the
  report quote a file from your machine.
- **`--with-tools` lets your checkers read the branch's configuration.** ruff, tsc and
  `go vet` come only from `PATH` entries outside the repository and run without tokens,
  but they still parse `ruff.toml`, `tsconfig.json` and `go.mod` from the branch. eslint is
  not supported because it executes its config.
- **PR targets need the PR head locally.** Crucible never fetches or checks out; it tells you
  the command to run.
- **Validators share a model.** Lens diversity and stripped context reduce correlated votes;
  they do not remove them.
- **No measured precision or recall is claimed here.** The eval suite checks behaviors, not
  accuracy.
- **Resume tokens are local.** The `--since` file lives in a per-user 0700 directory under
  the system temp directory of the machine that ran the review, and is used only if it is
  a private file of the current user; elsewhere, or after the OS clears it, the review says
  so and reviews everything.
- **Unfamiliar languages** get structural findings only, marked `low-confidence-language`.

## License

[MIT](LICENSE)
