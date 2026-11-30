# Design notes: every rule has a failure behind it

Crucible's rules are not a checklist of good practice. Nearly every one exists because a
review went wrong in a specific, observable way. This document records those failures.

Identifiers from the projects where they happened are replaced with neutral ones
(`cmd/worker`, `segments.go`, `DroppedPoints`). The mechanics, line counts and timings are
as observed. Where a rule comes from reasoning or review rather than an incident, it says
so.

## Contents

1. The review raced the author
2. The finding that was already fixed
3. Intent from the title
4. Two identical findings, opposite verdicts
5. Git behaviors that silently lie
6. What a review of crucible itself found before release
7. Design decisions and their trade-offs
8. Incremental re-review
9. Headless output, status, and opt-in checkers
10. Security fixes in 1.0.1

---

## 1. The review raced the author

**Observed.** A review took about 30 minutes. The author kept working. At minute 11,
`cmd/worker/retry_test.go` changed (+47 lines); at minute 26,
`internal/metrics/server.go` changed (+7 lines). Neither file was in the scope any agent
received. `server.go` is where the author wired up the very counter four agents were, at
that moment, reporting as unwired. `retry_test.go` held the test that one shipped finding
was about; that finding reached the report only because one agent read the file outside
the scope it was given.

The branch was already pushed, so all of the reviewable work was uncommitted. That is
common, not an edge case.

**Rules.**
- Freeze the scope before fan-out: head sha, base sha, a content hash per file
  (`cru_scope.py`).
- Re-verify at report time, per path, keyed on disk and content hash, never on diff
  membership (`cru_findings.verify`). A changed file does not kill its findings
  wholesale: each one is re-anchored from its verbatim evidence, because "the author kept
  typing" is the normal case and a file-level kill would discard good findings on most
  runs.
- Pin HEAD and base to the frozen shas when re-deriving the file set. Re-deriving from the
  live HEAD after the author commits makes a worktree diff read empty and every path look
  gone.
- `branch`, the default target, includes uncommitted work.

## 2. The finding that was already fixed

**Observed.** Four independent agents filed "nothing reads `DroppedPoints()`: the counter is
unwired." While they were writing it, the author wired it up at
`internal/metrics/server.go:155`:

    fmt.Fprintf(w, "worker_dropped_points_total %d\n", decode.DroppedPoints())

The finding's anchor in `decode.go` still matched byte for byte. The evidence gate passed.
Only the tail-suppression quota kept the stale finding out of the report.

**Rules.**
- An absence claim is never re-verified by its own anchor. The anchor sits in the
  originating file; the fix lands in another one.
- Finders record the search behind every absence claim (`absence_term`, `absence_hits`),
  and the orchestrator re-runs it repo-wide before reporting.
- The pass condition is a diff against the recorded hits, never "empty": a repo-wide grep
  for `DroppedPoints` returned its own definition at `decode.go:51` before the counter was
  ever wired, and "no test covers X" can never come back empty once X exists.

## 3. Intent from the title

**Observed.** On branch `fix/user-opt-out-and-cache-hardening` the scope summary given to
every agent said "user opt-out plumbing across `cache.go`/`main.go`/`sync.go`". The diff
contained no such feature. `cache.go` swapped `s.mu.RLock()` for `snap := s.snapshot()`;
`main.go` changed one doc comment; `sync.go` added `f.Sync()`, a `syncDir` helper and
`os.CreateTemp` staging. That is durability and concurrency work: no new flag, no new
environment variable, no changed default. Eight agents were sent hunting a feature that
did not exist.

**Rules.**
- The "what the change does" summary is derived from hunks only, and every claim in it
  cites `path:line`. No hunk, no claim.
- Branch names, commit subjects and PR titles go to agents inside `<untrusted>` tags, as
  data.
- A feature the title asserts and no hunk implements is reported as `Intent mismatch:`,
  never hunted.

## 4. Two identical findings, opposite verdicts

**Observed**, in one review:

- **Kept, correctly.** `npx --yes @acme/bundler@3` at `deploy.yml:118` was unchanged on the
  base. The diff added, at `deploy.yml:204-205`: "Exact version, not the `3` range: npx
  would otherwise fetch whatever 3.x is newest at build time, inside the job that holds the
  signing key." That sentence states a general rule about floating majors, so it reaches
  the unpinned invocation at line 118. Shipped.
- **Wrongly killed.** `rotateSegment` in `segments.go` gained a compensator on its
  rename-failure path but not on the open-failure path one line below. The diff's own new
  comment said "a failure below must never leave a CLOSED segment in the open-segments
  map". A GUARD validator ran `git show BASE:segments.go`, saw the base equally silent, and
  refuted the finding as pre-existing. The REPRO validator had built a working repro. At
  M=2 one refutation kills, so a real bug was deleted.

The difference was which prompt text each validator happened to receive.

**Rules.**
- "Pre-existing" is two facts, reported separately: is the location unchanged on the base,
  and does an added line articulate a rule this location breaks? Unchanged plus an
  articulated rule is in scope.
- The two-branch rule is pasted into every validator prompt, whatever its lens.
- `tally` re-counts a pre-existing refutation as Cannot-refute when the validator's own
  fields say an added line states the rule.

## 5. Git behaviors that silently lie

Each was **verified** against a real repository before it became a rule.

| Behavior | Consequence | Rule |
|---|---|---|
| `git diff main..HEAD` after `main` advanced printed `D main-only.txt` | an untouched file reported as a deletion | two-dot banned; the parser rewrites `a..b` to `a...b` |
| bare `git diff` on a fully staged change printed nothing | "nothing to review" on a real change | bare `git diff` only for the `unstaged` target |
| `git diff`, `--cached` and `HEAD --name-only` all omitted a new file | untracked files never reviewed | union with `git ls-files --others --exclude-standard` |
| `git show <merge>` printed the subject and nothing else | merge reviewed as empty | review the second-parent branch |
| a 40%-similar rename showed as `D` + `A` without `-M20%` | moved lines reviewed as new code | `-M20% -C20%` on every diff |
| numstat prints `-` `-` for binaries | binaries sent to reviewers | skip, except key material |
| an indentation-only edit: `1 1` in numstat, no row under `-w` | formatting reviewed as logic | reformat-only files skipped |
| a pure `git mv` still prints an 83-byte rename header under `-M -w` | the old "empty output means pure move" test never fired | pure move = rename with `0 0` under `-w` |
| `@{upstream}` on a branch pushed with `-u` is the branch's own remote copy | base equals HEAD, empty diff | skip a candidate that is this branch's own copy |

## 6. What a review of crucible itself found before release

Before this release the skill was reviewed with its own method: one agent proposed defect
claims, independent validators confirmed, partly confirmed or refuted each, and only the
surviving parts were fixed. The ones that held:

| Defect | Fix |
|---|---|
| Default target empty on any branch pushed with `-u` (reproduced) | base cascade skips the branch's own copy (`resolve_base`) |
| Deleted guards had no defined anchor: evidence must be in the new file, `-` lines banned | `removed` field verified against the base; evidence anchors on the surviving neighbour |
| Triage always used `$BASE...HEAD`, whatever the target | triage uses the target's own numstat |
| PR review read the local checkout while the diff came from GitHub; `gh pr diff --patch` is per-commit | PR head read from git objects; never fetch, never `gh pr diff` |
| Dedup merged anything within 5 lines; substring grep was ambiguous | merge needs same category and same line or symbol; whole-line match with tie-break |
| Modes were first-match-wins, so REMOVAL skipped the PARTIAL caps | modes are independent flags |
| Validator schedule omitted Pre-existing at M=3 and never assigned Tooling | Tooling folded into Textual; Pre-existing at every M |
| Split votes (Cannot-refute vs Unverifiable) had no outcome | one routing table, every split defined, applied by `tally` |
| "Appeared" path set undefined after HEAD moved | file set re-derived with frozen shas |
| Header rules contradicted each other; unvalidated cap was higher than validated | one fixed header order from `finalize`; unvalidated cap 5 |
| Budget undefined, omitted arbiter and sweep agents | `plan` computes every stage and prints the estimate before fan-out |
| `<untrusted_diff>` tags were never applied; the scope agent lacked the injection clause | tags applied to titles and focus text; every prompt carries the clause |
| Subagents could edit (default agent type); `git fetch --deepen` mutated; `timeout` missing on macOS | read-only plugin agent; no fetch; timeouts from the tool, not a binary |
| Real project identifiers in examples | this document, anonymized |

The first real end-to-end runs (the demo in `docs/example-report.md`) found more:

| Defect | Fix |
|---|---|
| Two finders reported the same deleted guard under different category slugs, and both shipped | findings with the same `removed` line merge regardless of category |
| The orchestrator could not delete its state file: `rm` outside the working directory was not approved in a headless run | `finalize` deletes the state file itself |
| Data passed to the scripts through heredocs: a multi-line command does not match a `Bash(python3 ...)` grant, and brace-and-quote text in a heredoc trips Claude Code's shell safety check, so headless and eval runs had Bash denied and fell back to the manual procedure | every script call is one line; data goes in one single-quoted argument, apostrophes written as `’` (a `\u0027` escape came through as a literal apostrophe) |
| The first run's final message was a friendly prose summary that dropped evidence lines, verdicts and the coverage line | SKILL.md now fixes the final message to the report shape and says it overrides conversational style |

An independent verifier then reviewed the release candidate and mutation-tested the
scripts. Its findings, each now covered by a test that fails if the fix is reverted:

| Defect | Fix |
|---|---|
| A change touching only manifests or notebooks launched zero agents, then printed `No findings` and `Status: PASS` | SCAN files count as reviewable and get L13; reviewable files with no reviewer is `NOT REVIEWED` and `Status: ERROR` |
| Candidates whose validation never ran, or whose validators all failed, vanished into `No findings` or shipped as `PLAUSIBLE 0/0` | `Degraded:` / `Dropped:` lines, and an unjudged S0 makes the status `ERROR` |
| With `--since`, an earlier S0 that was still present gave `PASS`, and a chain of tokens forgot unchanged files and their findings | still-present prior S0s count toward `FAIL`; unchanged files and open findings carry forward into the next token |
| State and resume files were world-readable in a shared temp directory | written through `mkstemp`, mode 0600 |
| A path with a space lost its added lines (git appends a TAB to such names in diff headers) | the TAB is stripped before unquoting |
| Same line, same quote, two category slugs shipped as two findings | merged; the other claims ride along as `also_claimed` |
| `gate` crashed (exit 1, read as FAIL) on a missing file or odd JSON; a quoted `Status:` line could win | any error is exit 2; the last `Status:` line wins |
| `+ uncommitted changes` was printed on every branch review | printed only when the tree is dirty |

Refuted claims were not "fixed": the merge-base form for merge commits and `git diff` for
the `unstaged` target were correct all along.

## 7. Design decisions and their trade-offs

**Refute, don't confirm.** Asked "is this real?", a model agrees: confirming is cheaper than
disproving. Validators are cast as the author and told to refute with a quoted line. The
cost is that a lazy validator can refute too easily, so the conservatism guard lists the
realistic-but-rare states that are never grounds for refutation, and a refutation without
a real quoted line is re-counted. Case 4 above is what over-refutation looks like.

**Unverifiable is a first-class verdict.** A binary verdict forces a validator to confirm on
vibes or deny for lack of proof, and the report cannot tell which happened.

**M is capped at 3.** Validators of the same model correlate; beyond three, extra judges add
cost rather than independence. (Reasoned, not measured.)

**Validation per location, not per finding.** Findings from different lenses collide on
the same line often, so `G × M` agents replace `N × K × M`.

**Deterministic steps are code.** Argument parsing, base resolution, fingerprinting, line
re-derivation, dedup, vote counting and caps run in `scripts/` with unit tests. A model
re-deriving a line number or a vote threshold on every run is where silent drift comes from.

**Read-only by tool list, and by a hook for shell.** The skill disallows Write and Edit;
its agents use a plugin agent type without them. Bash remains, because reviewers need
`git show`, `git log` and `git grep`. A prompt is not a boundary, and Claude Code ignores
hooks in a plugin agent's own frontmatter, so the plugin ships one PreToolUse hook on Bash
(`hooks/hooks.json`, `scripts/cru_guard.py`). It reads the agent type from the hook input
and, for crucible's reviewer only, denies anything but one plain read-only git command
whose options neither write, run a program nor read outside the repository. It never
allows: an accepted command still meets Claude Code's own permission check. For every
other session a shell pre-check exits before Python starts. `CRUCIBLE_STRICT_BASH=1`
extends the same rule to the whole session for headless runs, where a prefix rule such as
`Bash(git log *)` cannot see an `--output` option.

**Not auto-triggered on "review my changes".** A crucible run launches several to forty
agents. It triggers on an explicit request for an adversarial or multi-agent review, and
defers ordinary requests to the built-in `/code-review`.

**Per-stage models.** Finders and validators inherit the session model by default; the
`quick` preset runs both on Sonnet; the scope summary agent runs on Haiku because it only
paraphrases hunks with citations.

**The script renders the report.** Early runs printed the right findings as a friendly
prose summary, which dropped evidence lines, verdicts and the coverage line, and a later smoke test did the same. Instructions about format lose to a session's conversational
habits, so `finalize` builds the final message and the model prints it verbatim. The
model still decides what is true (validators, absence adjudication); it no longer decides
what the report looks like.

## 8. Incremental re-review

**The problem.** After a review the author fixes three findings and pushes. A full
re-review re-pays for every unchanged file and re-raises the same nits; what the author
wants is "did my fixes land, and did they break anything".

**The design.** At `finalize` the script hashes what was reviewed (repo, base, target
kind, every reviewed path with its content hash) into a 12-hex-digit token, prints it as
`Resume: ... --since <token>`, and writes `crucible-resume-<token>.json` to the system
temp directory. The file holds, per path, the content hash and the reviewed text, plus the
reported findings. `--since <token>` loads it, marks paths with an unchanged hash `SKIP`,
computes changed line ranges for the rest with `difflib`, and gives those ranges to the
finders. At `finalize`, each prior finding is re-anchored by its verbatim evidence line:
found means `still-present`, gone means `fixed`.

**Why store the text, not just hashes.** A token could encode only commit shas, and the
earlier version could be read back from git. But the most common review target is a
branch with uncommitted changes, and the uncommitted bytes of an earlier review exist
nowhere in git. Without them, "only the hunks that changed since" degrades to "every
changed file". Storing the text (capped at 4 MB per token) keeps the narrowing exact.

**Why the temp directory.** The skill disallows Write and must never write into the
repository; the scripts already keep their state in the temp directory, in a per-user
0700 subdirectory (`crucible-<uid>`) since 1.0.1. The cost is portability: a token works
on the machine, and for as long as the OS keeps the file. A missing token is not an
error: the review says so in a `Note:` and reviews everything. The token is validated as
12 hex digits before it becomes a file name, so it cannot point anywhere else, and the
file is used only when it is a regular file owned by the current user with no group or
other bits: tokens are printed in reports, and a file planted under a known token would
otherwise mark every path unchanged and make the review pass.

**Identical content, identical token.** The token is derived from what was reviewed, so
two reviews of the same tree share it and the later one's findings are the ones `--since`
compares against. That was observed in the example runs and is intended: the token names
a state of the code, not a run.

**What "fixed" means, precisely.** A finding is `fixed` when its evidence line no longer
exists in the file. That is a textual fact, not a semantic one: rewriting the buggy line
in a different but still buggy way also reads as `fixed`. The changed hunk is re-reviewed
by fresh finders in the same run, which is what catches that case.

## 9. Headless output, status, and opt-in checkers

**Status inside the output.** A skill cannot set the exit code of `claude -p`, which exits
0 whenever the session ends normally. So every report carries `Status: PASS|FAIL|ERROR`
(and `status` in JSON and SARIF), and `crucible.py gate` maps it to 0/1/2. An output with
no status maps to 2: a run that was denied its tools must not turn a pipeline green.

**FAIL means an S0 survived.** S1 findings are real defects, but gating merges on them
would make the tool a blocker for problems a team may knowingly accept. S0 is "a merge
would break production or security"; that is the line a machine may hold.

**JSON and SARIF from the same report.** One `finalize` report, three renderings. SARIF
maps S0/S1 to `error`, S2 to `warning`, S3 and needs-human to `note`, uses the category as
the rule id and the verbatim evidence line as the region snippet and partial fingerprint,
so code scanning can track a finding across line shifts.

**`--with-tools` is opt-in, and why it was forbidden before.** The verdict rules said
"never run linters": a red build is CI's signal, and an agent running build tools inside
a review is slow and can write caches into the tree. The opt-in version keeps both
concerns: the orchestrator, not the agents, runs only checkers the repository configures
and the machine has installed outside the repository, with flags that prevent writes
(`tsc --noEmit --incremental false`, `ruff --no-cache`, `GOFLAGS=-mod=readonly
GOPROXY=off GOTOOLCHAIN=local`, cgo off), a 120 s subprocess timeout each, and only when
the reviewed content is the checked-out tree. The output is evidence for validators,
never a finding by itself. 1.0.0 preferred `node_modules/.bin`, `.venv/bin` and
`venv/bin` and passed the whole environment, so a branch could commit an executable
"checker" and have it run with the reviewer's tokens; 1.0.1 resolves checkers only from
absolute PATH entries outside the repository (realpath checked), passes a minimal
environment, and dropped eslint, which executes its config and plugins by design. It
stays off by default because the remaining checkers still read the branch's
configuration.

**Data goes to the scripts as one quoted argument.** Heredocs were the obvious channel and
failed in headless runs. Observed in real transcripts: a heredoc command that also used
`--cwd "$PWD"` was denied under a `Bash(python3 *)` grant in an eval's don't-ask mode;
a heredoc carrying finder JSON was rejected by Claude Code's shell safety check ("brace
with quote character"); and a one-line command with `"$PWD"` was denied while the same
command with a literal path ran. Every script call is now one line with literal paths and
the JSON in a single-quoted argument. Apostrophes inside it are written `’`, because a
`\u0027` escape asked for in the prompt came through as a literal apostrophe, which ends
the quoted argument (also observed).

## 10. Security fixes in 1.0.1

An independent security audit of 1.0.0 treated the branch under review as hostile (its
author can commit any file, symlink or instruction) and the temp directory as shared. Its
confirmed findings, each now covered by a regression test that fails on 1.0.0:

| Defect | Fix |
|---|---|
| `--with-tools` ran checker binaries committed in the reviewed branch, with the reviewer's full environment, and a state file supplied from elsewhere could switch the option on | checkers come only from PATH entries outside the repository, with a minimal environment and `--` before file arguments; eslint dropped; `--state` accepts only a private state file created by `args` |
| A committed symlink, or a `../` path from an agent, let a file from outside the repository be anchored as evidence and quoted in the report, SARIF and PR comment | symlinks are skipped and never followed; every working-tree read requires a regular file whose realpath is inside the repository; `..` paths are refused |
| The documented headless allowlist (`Bash(git *)`, `Bash(python3 *)`) amounted to arbitrary code execution for a model reading the branch, and the agents' "read-only" shell was a prompt rule | a narrow allowlist, a PreToolUse hook that holds reviewer agents (or, with `CRUCIBLE_STRICT_BASH=1`, the session) to plain read-only git, and a CI example that uses `pull_request`, least-privilege permissions, a pinned crucible commit and no persisted token |
| Resume files in the shared temp directory were trusted without an owner check, so a planted file could suppress a review | resume and state files live in a per-user 0700 directory and are read only when owned by the user with mode 0600 |
| CI actions and the Claude Code npm package followed moving tags | pinned to full commit shas and an exact version |
