# Validation: refute, don't confirm

## Contents

- The inversion · Stripped input · Three verdicts · REFUTED only when constructible
- PLAUSIBLE-by-default · Kill threshold and vote routing · Validator lenses
- Lens PRE-EXISTING: the two-branch rule
- Severity (S0-S3, tail quota)
- False positives: hard rules

## The inversion

A validator is never asked "is this finding real?" Given a claim and asked to judge it,
Claude's default is agreement: the finding arrives with implicit authority and confirming
is cheaper than disproving. Confidence scores then cluster at 75–100 and the validation
stage becomes an expensive rubber stamp.

So the question is inverted. The validator is cast as the author defending their own code:

> You are the AUTHOR of this code, defending it in review. A reviewer claims: <claim>.
> Your job is to REFUTE it. Find the guard, the caller contract, the type constraint, the
> test, the config, or the framework behavior that makes this claim wrong. Quote it.
> If you genuinely cannot refute it after looking, say so — but look first.

The word "confirm" does not appear in the validator vocabulary. The verdicts are
`Refuted:` / `Cannot-refute:` / `Unverifiable:`.

## Stripped input — anti-anchoring

The validator receives **only**:

- the file path
- the verbatim `Evidence:` line
- the claimed failure mechanism, restated neutrally
- the base sha, so it can diff against it
- the other claims at the SAME `(path, line)`, each judged independently by index

It receives **none** of: severity, confidence, reviewer identity, the lens that produced
it, how many finders reported it, or any claim at another location. Any severity or confidence
language in a claim is stripped by the orchestrator before dispatch.

Reason: reviewer-supplied severity anchors the validator, which then reverse-engineers a
justification. Multiple validators anchored identically produce correlated verdicts, and
M judges become one judge counted M times.

Validators are also independent of each other: validator *k* never sees validators
*1..k−1*'s votes, and every validator is a fresh agent that never acted as a finder.
(Finder lenses and validator lenses are disjoint sets, so "never validate with the
producing lens" is automatic and needs no rule.)

## Three verdicts

| Verdict | Meaning | Routing |
|---|---|---|
| `Refuted:` | Constructible disproof, with a quoted line | counts toward the kill |
| `Cannot-refute:` | Looked, found no disproof | report at claimed severity |
| `Unverifiable:` | Cannot be settled from the repo alone | see vote routing below |

**`Unverifiable:` is mandatory and first-class.** Forced into a binary, a validator either
confirms on vibes (a false positive survives) or denies for lack of proof (a true positive
dies). Both are wrong, and the report cannot distinguish them afterward. The verdict must
name what would settle it — the exact command, credential, or doc:

```
Unverifiable: depends on whether upstream returns 204 or 200 with an empty body.
              Settled by: curl -sv $UPSTREAM/v1/items | head -1
```

Unverifiable findings appear under **Needs human judgment**, capped at S2, never silently
dropped and never inflated to look decisive.

## REFUTED only when constructible

A refutation must be one of these five, each with a quoted line:

1. **Factually wrong** — the code does not say what the claim says. Quote the actual line.
2. **Provably impossible** — a type, constant, schema, DB constraint, or earlier validated
   guard makes the input unreachable. Show it.
3. **Already handled** — a guard, decorator, middleware, framework boundary, or caller
   contract covers it. Cite it.
4. **Pre-existing** — `git show BASE:<path>` shows the defect unchanged on the base AND no
   added line in the diff states a rule this location violates. Both halves are required;
   the command alone does not settle it. See the two-branch rule under "Validator lenses".
5. **Tooling** — a linter, typechecker, or compiler the repo runs catches it. CI owns that
   signal. With `--with-tools` the prompt carries a TOOL_EVIDENCE block of real checker
   output for this path: a quoted checker line counts as the quoted line a refutation or a
   Cannot-refute needs, but checker silence proves nothing (it does not model behavior).

**A REFUTE with no quoted line, or quoting a line that exists nowhere in the repository,
is discarded and re-counted as `Cannot-refute:`.** So is a REFUTE on pre-existing grounds
whose own fields say an added line states the rule the location breaks.
`crucible.py tally` applies all three mechanically.

## PLAUSIBLE-by-default — the anti-conservatism guard

A refutation is invisible in the output. A validator that over-refutes silently deletes
true positives and nobody ever learns; a finder that over-surfaces gets caught by the next
stage. So validator conservatism is the more dangerous failure, and this clause is carried
verbatim in every validator prompt:

> Do not refute a candidate for being "speculative" or "depends on runtime state" when the
> state is realistic. These are `Cannot-refute:`, not `Refuted:`
>   - concurrency races
>   - nil/undefined on a rare-but-reachable path — an error handler, a cold cache, a
>     missing optional field
>   - falsy-zero treated as missing
>   - off-by-one on a boundary the code does not exclude
>   - retry storms and partial failures
>   - a regex or allowlist that lost an anchor
>
> If you cannot name concrete inputs that trigger it, downgrade to `Cannot-refute:` with a
> note — do NOT refute. "I could not construct a repro" is not a disproof.

## Kill threshold and vote routing: one formula, every split defined

With R = valid refutations, C = cannot-refute, U = unverifiable, over M planned votes
(a validator that never returned contributes nothing):

| Condition, checked in order | Outcome |
|---|---|
| `R >= ceil(M/2)` | killed |
| `C >= ceil(M/2)` | reported, label `CONFIRMED` |
| `U > C` | **Needs human judgment**, capped S2, with the `settled_by` command |
| otherwise | reported, label `PLAUSIBLE` |

| M | ceil(M/2) | Behavior |
|---|---|---|
| 0 | — | No validation pass. `verdict` omitted, header stamped `UNVALIDATED`, render cap 5. |
| 1 | 1 | One REFUTE kills. One Unverifiable routes to Needs human judgment. |
| 2 | 1 | **Unanimity required to survive.** Two judges disagreeing IS the evidence the claim is not solid; a user wanting recall chooses M=1. |
| 3 | 2 | Survives 1 REFUTE, dies at 2. (R, C, U) is PLAUSIBLE; (R, U, U) needs a human. |

Append the raw tally: `(3-vote: 2 cannot-refute / 1 refuted)`. For M=0 the `verdict` field
is **omitted entirely**, not filled with a placeholder. No finding is ever re-validated:
the tally above is final.

## Validator lenses when M ≥ 2 — diversity beats redundancy

Three identical skeptics catch less than three differently-motivated ones.

| # | Lens | Question | Command |
|---|---|---|---|
| 1 | **Textual** | Does the code actually say that? Would a compiler or linter the repo runs catch it? | quote the line or refute |
| 2 | **Guard** | Is it already handled by a caller, decorator, middleware, or type? | cite the guard |
| 3 | **Repro** | Can you name concrete inputs and state that trigger it? | if not → `Cannot-refute:`, never refute |
| 4 | **Pre-existing** | Unchanged on the base — AND does any added line state a rule it violates? | `git show BASE:<path>` — **required command, not a suggestion** — then the two-branch rule below |
Tooling is folded into Textual: as a separate fifth lens it was never assigned at any M.
Schedule, so that Pre-existing (the largest false-positive class) runs at every M:

| M | validator 1 | validator 2 | validator 3 |
|---|---|---|---|
| 1 | 1 + 2 + 4 | | |
| 2 | 1 + 4 | 2 + 3 | |
| 3 | 1 | 2 + 4 | 3 |

The PRE-EXISTING block itself is pasted into every validator prompt regardless (see
`references/agent-prompts.md`), because the "unchanged on the base" ground is open to all.

### Lens PRE-EXISTING: the two-branch rule

Pre-existing is the highest-value validator lens and the reason it is a *command* rather than a
prose instruction: pre-existing issues are the single largest false-positive class, and
`git show BASE:<path>` settles the **first** half of the question mechanically. It does not
settle the second half, and a validator that stops at the command kills real findings.

Run `git show BASE:<path>` — required, not optional. Then establish two facts and **report
them separately**:

1. `unchanged_on_base` — is this location byte-identical on the base?
2. `diff_articulates_a_rule_about_it` — does any ADDED line in the diff state a rule,
   invariant, guarantee, or intent that this location fails to satisfy?

| unchanged_on_base | diff articulates a rule about it | Verdict |
|---|---|---|
| yes | **no** | `Refuted:` — genuinely out of scope, pre-existing |
| yes | **yes** | `Cannot-refute:` — and quote the added rule line verbatim |
| no | — | not pre-existing. Judge it on the other lenses. |

An inconsistently applied hardening is **IN SCOPE** for the change that introduces the rule.
The author wrote the invariant down in this diff; a location that violates it is a defect of
THIS change, and the age of the violating line is irrelevant.

**Never collapse the two facts into one verdict.** Collapsing them is exactly what produced
the split below: two structurally identical findings, opposite outcomes, decided by which
prompt text the validator happened to receive.

**The mechanical test.** Does any ADDED line **articulate** a rule, invariant, guarantee, or
intent whose own wording reaches this location and that this location fails to satisfy? If
yes, do not refute — the line's age is no longer relevant.

What counts: a new comment asserting an invariant; a step name, doc line, or rationale stating
a general condition. Both worked examples below are of this kind: the wording itself
("npx would otherwise fetch whatever 3.x is newest at build time", "must never leave a CLOSED
segment in the open-segments map") states a general condition that covers the location left
unfixed.

What does NOT count: a bare sibling hardening with no articulated rationale. A fix applied to
one call site does not put every other call site in scope: that reading would make an
added `f.Sync()` in one updater indict every write path in the repository. The
test is whether the added TEXT reaches this location, not whether a similar fix exists
nearby. No articulated rule ⇒ pre-existing ⇒ refute.

Scope of "reaches": the same function, job, file, or an explicitly named class of call sites.
Not the whole repo unless the added text says so. A clause naming why the author cared
("inside the job that holds the signing cert") is the STAKE, not the scope — it does not
shrink a generally worded rule to the one site that motivated writing it down.

Both cases below come from one real review; identifiers are replaced with neutral ones
(`docs/DESIGN.md`).

**KEPT, correctly.** `npx --yes @acme/bundler@3` at `deploy.yml:118` is byte-identical on
base. The diff adds, at `deploy.yml:204-205`:

    Exact version, not the `3` range: npx would otherwise fetch whatever 3.x is newest at
    build time, inside the job that holds the signing key.

The rule is the first clause: pin the exact version, because a `3` range resolves to
whatever is newest at build time. That is a general condition about `npx` and floating
majors, so it reaches every such invocation in this file, the `package-arm` job at line 118
included. The signing-key phrase is the stake, not the scope. Line 118 violates the rule.
Shipped.

**WRONGLY KILLED, same shape.** In `segments.go`, `rotateSegment` adds a map delete and a
`reopenForAppend` compensator on the rename-failure path, but not on the post-rename
open-failure path one line below. The GUARD validator ran `git show BASE:segments.go`,
found the base equally silent, and refuted as pre-existing. But the diff adds, at
`segments.go:211-213`:

    a failure below must never leave a CLOSED segment in the open-segments map, which
    appendRecord would keep writing to (silently discarding rows)

That is the invariant the unfixed path violates, so the correct verdict was
`Cannot-refute:`, which the REPRO co-validator independently reached with a Windows
sharing-violation repro. At M=2 one refute kills, so the split deleted a real finding.
That is why the PRE-EXISTING block now goes to every validator and why `tally` re-counts a
pre-existing refutation that contradicts its own `diff_articulates_a_rule_about_it` field.

# Severity

Severity answers **"what happens if this ships"**. It does not answer "how sure am I" —
that is the verdict, produced by a different agent. Never blend them.

### S0 — BLOCKER

Qualifies only if at least one is true **and you can name the concrete instance**:

- Data loss, corruption, or an irreversible write: unbounded DELETE/UPDATE, destructive
  migration, overwritten user content, double-charge, lost increment.
- Security boundary break: authn/authz bypass, cross-tenant read/write, secret exposure,
  injection, SSRF to internal network, unsafe deserialization, CI running untrusted code
  with secrets.
- Availability: unbounded growth on a user-controlled key space, deadlock, infinite loop,
  retry storm, an unguarded call that can hang forever on a hot path.
- Silent wrong results delivered to users or persisted: money, permissions, counts, dedup
  keys, balances.
- Breaks a published contract with live consumers: wire format, DB schema read by another
  service, public API, an incompatible single-deploy schema change.

Must carry a fix. Cannot be waived without a named alternative.

### S1 — MAJOR

A real defect with a reachable trigger, but bounded: recoverable, single-user,
degraded-not-broken, or behind a flag not yet enabled. Missing timeout off the hot path;
an error swallowed so the failure surfaces later and elsewhere; a test that cannot fail;
a bug fix whose tests pass on the unfixed code; a reversible migration that locks a large
table; an internal contract broken with in-repo call sites not updated; a deliberately
added guard removed with no replacement.

### S2 — MINOR

Correct today, fragile tomorrow: a duplicated invariant that will drift, an unhandled case
currently unreachable, a comment that no longer matches the code, an O(n²) over provably
bounded input. **Must still name a concrete future trigger** — "could be cleaner" is not
an S2, it is nothing.

### S3 — NIT

Rendered with the literal prefix `nit: `. Never blocks. **Cap 3 per review, and 0 when any
S0 exists.** Scope: public API identifiers and user-visible strings only.

### Tail-suppression quota

> A report containing an S0 or S1 may contain at most 2 S2 and 0 S3.

The tail dilutes the head. A real bug buried under nitpicks is a missed bug.

# False positives — hard rules

Each is a rule, not a heuristic. A finding matching any of these is deleted.

**Scope**
- Not on a line the diff added or modified. *Exception:* the diff makes that line newly
  reachable, newly concurrent, or newly hot, or an added line states a rule that line
  violates — and then the finding must QUOTE the diff line that causes it.
- Pre-existing on the base. `git show BASE:<path>` settles whether the location is unchanged,
  and that fact alone is **not** the whole test. *Exception:* an ADDED line in the diff
  ARTICULATES a rule, invariant, guarantee, or intent whose own wording reaches this location
  and that this location fails to satisfy — a new comment asserting an invariant, or a step
  name, doc line, or rationale stating a general condition. A bare sibling hardening with no
  articulated rationale does NOT qualify: one fixed call site does not put every other call
  site in scope. Then the finding stands at any age and must QUOTE the added rule line: an
  inconsistently applied hardening is in scope for the change that introduces the rule. Same
  two-branch rule as the PRE-EXISTING lens above, scope of "reaches" included; a validator reading
  either statement in isolation must reach the same verdict.
- Something the PR description, commit message, or an in-diff comment declares out of scope
  or deferred to a linked follow-up.
- A behavior change that IS the stated purpose of the change. If you believe the deliberate
  change is wrong, that is a design objection and needs a failure scenario like any other.

**Tooling owns it**
- Anything a compiler, typechecker, linter, or formatter catches: missing imports, type
  errors, unused variables, indentation, line length, quote style. Assume CI runs them.
- Agents never run builds, tests, typechecks, or linters themselves, and do not report
  their failures as findings. A red build is not a code review comment. The one exception
  is opt-in: with `--with-tools` the orchestrator runs the checkers the repository
  configures and this machine has installed outside it, once (`crucible.py tools`: tsc
  --noEmit, go vet, ruff check; never eslint; no builds, no tests, no installs) and hands
  their output to validators as evidence. A
  checker diagnostic still needs a behavioral failure scenario to become a finding.
- An issue the code explicitly silences (`# noqa`, `eslint-disable`, `@ts-ignore`,
  `// nolint`) unless the silencing itself conceals an S0.

**Unfalsifiable**
- No literal input. If `failure_scenario` cannot be filled with a literal value, the
  finding does not exist.
- A performance concern without either a complexity class change tied to a named input
  size, or a measured number. "Could be slow", "consider caching" — silent.
- Thread-safety, race, or re-entrancy in code not PROVEN concurrent. Spawn point + shared
  state + absence of protection. Two of three is not a finding.
- A claim about third-party, framework, or stdlib behavior not verified this session in
  its source, stubs, or docs.
- A hypothetical input the type system, a schema, a DB constraint, or an earlier guard
  makes impossible. Quote the code path that produces it.
- A dependency CVE with no reachable call path from this repo into the vulnerable
  function. *Exception:* a newly added package that is unmaintained, typosquatted, in the
  wrong namespace, or runs install scripts.

**Preference, not defect**
- Style, naming, formatting, import order, docstrings, type annotations, file organization,
  where a function sits within a file — unless written down in a CLAUDE.md or a lint config
  present in the repo, and then quote the exact sentence with its `path:line`.
- Architecture and design preferences: "should use dependency injection", "extract a
  service", "this belongs in the domain layer". Design becomes a finding only when the
  current design produces a named failure scenario with a literal input.
- Speculative generality: "what if we later add multi-region", "this won't scale to 100
  services".
- Missing i18n, accessibility, telemetry, docs, or license headers — unless a repo
  convention file requires them, and then quote it.
- Naming, spelling, or grammar in local variables, private methods, internal comments, or
  log messages. Public identifiers and user-visible strings are S3 at most.

**Tests**
- Production standards applied to test code. Duplication, magic numbers, long test
  functions, hardcoded fixtures, repetitive setup are NOT findings in tests. Tests that
  cannot fail, assert nothing, or assert the wrong thing ARE.
- "Missing test coverage" as a standalone finding. Coverage gaps attach to an existing
  S0/S1 as part of its fix. *Exception:* a changed security, authz, money, migration, or
  concurrency path with zero tests is a standalone S1.

**Generated & mechanical**
- Generated, vendored, minified, or machine-managed content. *Exception:* a directly added
  dependency line in a manifest, and a lockfile that disagrees with its manifest.
- Files whose diff is only whitespace, a rename, or a move. Triage skips them (a rename
  whose `-w` numstat is `0 0`; see `references/targets.md`).

**Already answered**
- A throw whose enclosing handler you found and quoted — unless the handler loses
  information the caller needs or leaves state half-mutated.
- An unhandled error path that is fatal by design: a startup assertion, a CLI parse
  failure, a `panic` in `main`, a config validation abort at boot.
- Something the author already acknowledged: a TODO/FIXME with an owner or issue link, or
  a comment explaining the tradeoff — unless it is S0.
- Backward-compatibility on internal symbols whose call sites you enumerated and confirmed
  updated. State the grep and its hit count.

**Meta**
- A finding that merely restates what the diff does. Test: delete the problem-framing
  words; if what remains is a neutral description of the change, it is not a finding.
- The same root cause reported twice under two lenses. Merge at the higher severity. Two
  agents finding the same bug is confirmation, not two bugs.
- A finding manufactured because the review has produced none. **Zero findings is a valid,
  frequent, and correct outcome.** A padded review destroys the signal value of every
  future review more than a missed nit ever will.
- A finding withdrawn because the author pushed back, expressed confidence, or said it was
  intentional. A finding is withdrawn ONLY by a quoted refutation — never by assertion,
  seniority, or tone.
