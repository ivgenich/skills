# Output

`crucible.py finalize` renders the final message (`output`) from everything below; the
orchestrator prints it verbatim. This file is the specification that rendering follows
and the checklist for reading a report. Nothing here is formatted by hand.

## Contents

- Re-verify the scope (runs first)
- The absence-claim rule
- Ranking and caps
- Header block: fixed order
- Finding shape
- Banned in finding text · Banned sections
- Needs human judgment · Zero findings
- Structured output (if the host offers it)
- Machine-readable output, status, resume token
- gh pr comment: opt-in only
- SHIP IT checklist

## Re-verify the scope: runs FIRST, before ranking

`crucible.py finalize` does this. A working-tree review races the author by construction:
thirty minutes of fan-out is thirty minutes the author kept typing. Re-verification acts
before anything is ranked, because a dropped finding changes the ranking, the caps and the
coverage line. Commit targets read from git (`content_source` is a sha) skip it: a commit
cannot change.

`HEAD moved` is a whole-run fact, evaluated first; it changes none of the per-path cases.
The per-path cases are keyed on disk and content hash, never on diff membership, so they
are exhaustive and disjoint:

| Path state | Case |
|---|---|
| fingerprinted, now absent from disk | **Vanished** |
| fingerprinted, on disk, hash differs | **Changed** |
| fingerprinted, on disk, hash identical | nothing to do |
| in the target's file set now, not fingerprinted, on disk | **Appeared** |

**The "file set now" is the target's own file-set command with HEAD and base pinned to the
frozen shas** (for `worktree`, `git diff <frozen head>` plus untracked; for `branch`,
`git diff <frozen base>` plus untracked; for `staged`, `git diff --cached <frozen head>`).
Re-deriving it from the live HEAD after the author commits would make a worktree diff read
empty and score every path as gone: a false-staleness storm.

- **HEAD moved**: `Note: HEAD moved <old>→<new> during the review; re-verified findings
  against the working tree.` Committing bytes already fingerprinted leaves every hash
  identical, so nothing goes stale on that account.
- **Changed**: never blanket-drop the file's findings; a one-line edit elsewhere in a
  400-line file invalidates nothing. Each finding in that file is re-anchored from its
  evidence (it may have moved lines) and its absence search re-run. Only failures drop:
  `Stale: <n> findings dropped — <paths> changed during the review.`
- **Appeared**, no finding anchored there: `NOT REVIEWED: <path> — appeared during the review`
- **Appeared or outside the scope**, a finding IS anchored there (an agent read a file it
  was not given): ship it if its evidence still matches, and print
  `NOT REVIEWED: <path> — outside the frozen scope; reviewed only by the agent that read it
  unprompted`. Never print a bare `NOT REVIEWED:` for a path a finding ships about.
- **Vanished**: `NOT REVIEWED: <path> — vanished during the review`

If dropping stale findings empties the report, that is not a zero-finding review: the
`Stale:` line says the code moved, not that it is clean.

## The absence-claim rule

A finding asserting an ABSENCE ("nothing reads X", "X is not wired up", "no test covers X")
is never re-verified by its own anchor. The anchor sits in the originating file and keeps
matching while the fix lands in a different file. Observed: four agents filed "nothing reads
the dropped-points counter" while the author was wiring it up in another file; the anchor
still matched, the evidence gate passed, and only a render quota kept the stale finding out
(`docs/DESIGN.md`, "The finding that was already fixed").

So `finalize` re-runs `git grep -n -F <absence_term>` repo-wide and returns every hit not in
the finder's recorded `absence_hits` and not the finding's own anchor. **The pass condition
is a diff against the recorded hit set, never "empty"**: the declaration itself always
matches, and "no test covers X" can never come back empty once X exists.

The orchestrator adjudicates each new hit (then calls `finalize` again with
`absence_checked` and the ids to `drop`), discounting the declaration or definition itself, test files
(unless the claim is "no test covers X"), and the anchor line. If a surviving hit satisfies
exactly what the finding says is absent (a reader, a caller, the wiring, a test), the
finding is dropped: not downgraded, gone. A finding with no `absence_term` that you judge
to be an absence claim: build the search from its symbol and apply the discount list to the
entire hit set. When in doubt, treat it as an absence claim; the cost is one grep.

## Ranking and caps

`finalize` applies these; they are listed so the rendered report can be checked.

- Sort by severity, then verdict (`CONFIRMED` before `PLAUSIBLE`), then number of
  independent finders. *If the most serious finding is not first, the report is wrong even
  if every finding is right.*
- **Render cap 7.** With M=0 (unvalidated) the cap drops to **5**: unrefuted claims earn less
  space, not more. More survive ⇒ `+N lower-severity findings suppressed.`
- **Tail quota:** a report with any S0 or S1 carries at most 2 S2 and 0 S3.
- **S3 cap:** 3 per review, 0 when any S0 exists.

## Header block: fixed order

Everything before finding #1, in exactly this order, each line only if true. `finalize`
returns it as `header_lines`; print it verbatim.

```
Scope: branch (committed + uncommitted vs base) | 6 reviewers × 2 validators
Args: / Clamped: / Target: / Note: lines from parsing and scoping
Reviewed 6/8 files at a3f21c9 + uncommitted changes | 6 reviewers × 2 validators | skipped: 2 (binary, lockfile)
Secret material in diff: config/dev.env:3 — key-or-env-file-added. Do not push. ...
Partial review: 40 of 213 files reviewed, selected by risk. NOT REVIEWED: <list>.
Intent mismatch: branch claims "rate limiting"; no hunk implements it (the cache change is a lock swap).
Stale: 2 findings dropped — internal/metrics/server.go changed during the review.
NOT REVIEWED: cmd/worker/retry_test.go — appeared during the review
Note: HEAD moved a3f21c9→7d10b4e during the review; re-verified findings against the working tree.
Degraded: 6/8 reviewers returned; lenses missing: concurrency, docs-truth.
UNVALIDATED — no verifier ran (validators=0). Findings are unrefuted reviewer claims.
Dropped: 3 unvalidated candidate locations — a.py:10, b.go:44, c.ts:7
Tools: ruff (exit 1, 2 lines on reviewed files), tsc (exit 0, 0 lines on reviewed files)
NOT REVIEWED AS REQUESTED: Agent tool unavailable — ran 3 lenses inline, no independent validation. ...
Stale: 1 absence finding(s) dropped — the missing piece now exists (flush now called at sync.go:40).
Status: FAIL — 1 S0 finding(s) survived.
Resume: re-review only what changes next with --since 3f9a1c0b7e2d
```

`Status:` is always present, exactly once: `PASS`, `FAIL` (an S0 survived validation, was
reported unvalidated with M=0, or with `--since` an earlier S0 is still present) or `ERROR`
(the review stopped, a candidate was never judged, or a reviewable file had no reviewer).
`Resume:` is present whenever a review ran and the status is not ERROR. File names are
printed with control characters escaped, so no path can add a line to the report.

The coverage line (`Reviewed ...`) is always present unless a `Nothing to review:` or stop
line replaces it. "No issues found" and "nothing was reviewed" are different statements
and are never rendered as the same sentence.

## Finding shape: 5 lines, no more

```
S0  auth-bypass  CONFIRMED (2-vote: 2 cannot-refute / 0 refuted)
    src/api/orders.py:84
    Evidence:  order = Order.objects.get(id=order_id)
    Mechanism: the lookup filters by id only; no tenant or owner predicate binds the
               order to the requesting principal (CWE-639).
    Repro:     GET /orders/1041 with any authenticated session returns another tenant's
               order.
    Fix:       add .filter(tenant=request.user.tenant) to the lookup.
```

A deleted-guard finding adds `Removed:` with the deleted line under `Evidence:`. `Fix` is
one concrete sentence naming what to change: not a code block, not an essay, never the word
"consider". *If the fix needs a paragraph, it is a design discussion, not a review comment.*
With M=0 the label is `UNVALIDATED` instead of a verdict.

## Banned in finding text

**Words:** probably, likely, should, could, might, potentially, may lead to, consider,
it would be better, best practice, in some cases.

Every finding above S3 carries a `Repro:` naming a concrete input, state, or call
sequence. `Repro: under concurrent load` is not a repro.

## Banned sections, named so they cannot creep back

`Summary of Changes` · `Overall Assessment` · `Strengths` · `What Went Well` ·
`Positive Observations` · `Methodology` · `Agents Dispatched` · `Confidence Scores` ·
`Next Steps` · `Conclusion`

No process narration ("I dispatched N agents", "let me now validate"). No emojis. No
"Generated with" footer. *The report's only job is to change what the author does next.*

## Needs human judgment

Findings routed here by the vote tally get their own section after the findings, capped at
S2, each carrying the exact command, credential, or document that would settle it.

```
Needs human judgment
  S2  src/sync.py:31 — depends on whether upstream returns 204 or 200 with an empty body.
      Settled by: curl -sv "$UPSTREAM/v1/items" | head -1
```

## Zero findings

Valid, common, and respected. Never a bare "LGTM", never a manufactured finding:

```
No findings. Reviewed with lenses: L0, L1, L2, L3, L4, L5.
Checked and clean: tenant filter present at orders.py:84; timeout set at client.py:22
Not checked: concurrency (no shared state in the diff)
```

The `Checked and clean` list is mandatory in a zero-finding report: it distinguishes a
review that ran from a review that gave up. Then one `Skipped:` line listing skipped paths
with reasons, so "never looked at" is distinguishable from "clean".

## Structured output (if the host offers it)

If the session exposes a structured findings tool, call it once, most severe first, with:
path, grep-derived line, one-sentence summary with the tally, the repro, a tier-prefixed
category (`s1-lost-update`), and the verdict (omitted when M=0). Otherwise print the text
report above. Same caps, same order, same bans either way.

## Machine-readable output, status, resume token

`--format json` makes `output` the full report as JSON: `status` (`pass` / `fail` /
`error` with a reason), `resume_token`, `target`, `base_sha`, `subject_sha`, `lenses`,
`header_lines`, `findings` (path, line, severity, category, verdict, tally, evidence,
removed, mechanism, failure_scenario, fix), `needs_human`, `skipped`, `prior`.
`--format sarif` makes it a SARIF 2.1.0 log: one result per finding, `level` error for
S0/S1, warning for S2, note for S3 and needs-human, the evidence line as the region
snippet, and `runs[0].properties.status`. `crucible.py sarif` converts a saved JSON
report; `crucible.py gate` turns any of the three outputs into an exit code (0 pass,
1 fail, 2 error or no status found). Recipes: `docs/ci.md`.

With `--since <token>`, after the findings:

```
Since 3f9a1c0b7e2d
  fixed         S1  off-by-one  shop/billing.py:12
  still-present S2  missing-test  tests/test_billing.py:10
```

`fixed` means the finding's evidence line no longer exists in the file; `still-present`
means it does (at `line_now`). A still-present finding the new review did not re-report
lies outside the changed lines, which is by design: only changed hunks are re-reviewed.

## gh pr comment: opt-in only

Default output is the terminal, always. `gh pr comment` / `gh pr review` runs only when the
invocation carried `--post`. **Being handed a PR URL is consent to READ it, not to post to
it**: seven findings published where a team, or on open source the world, can read them
cannot be undone. When posting would help but was not requested, say so in one line.

**A detected secret is never posted**, regardless of `--post`.

Permalinks in a posted comment use the full 40-character sha:
`https://github.com/<owner>/<repo>/blob/<sha>/<path>#L<start>-L<end>`, with at least one
line of context either side. A `$(git rev-parse HEAD)` inside the comment text does not
expand.

## SHIP IT: run silently before emitting

Print only items that FAIL; all pass ⇒ print nothing. An item whose subject does not exist
in this run counts as passed.

- [ ] `finalize` ran after the last validation, and its `output` is the whole final message.
- [ ] Every `absence_review` hit was adjudicated before the last `finalize`.
- [ ] No finding's evidence is a `-` line; deleted lines appear only as `Removed:`.
- [ ] No finding on an untouched line without a quoted ADDED line explaining why now.
- [ ] Every CLAUDE.md citation quotes the rule verbatim with its `path:line`.
- [ ] Every finding above S3 has a `Repro:` with a literal value; no banned word.
- [ ] No secret value appears anywhere in the output.
- [ ] Nothing was posted without `--post`.
- [ ] A zero-finding report carries `Checked and clean:`.
