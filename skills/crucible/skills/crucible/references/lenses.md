# The lens pool

Fifteen lenses: L0 (absence, always assigned) plus 14 ranked. The orchestrator pastes a
lens block **verbatim** into a finder prompt. Subagents never read this file — a prompt
that says "follow the lens in lenses.md" produces an agent that invents its own lens.

Most blocks end with a "Matters most when" line, for the human reader. Assignment itself
uses only the rank order and the trigger table under "Assignment" at the bottom, which
`scripts/cru_plan.py` and `scripts/cru_globs.py` apply mechanically.

## Contents

L0 absence · L1 correctness · L2 failure paths · L3 security · L4 test quality ·
L5 data and migrations · L6 API contract · L7 concurrency · L8 resources, timeouts,
retries · L9 repo conventions · L10 git history · L11 performance · L12 observability ·
L13 dependencies and config · L14 documentation truth · Assignment · Coupling

---

## L0 — Absence & negative space  *(assigned at every N, including N=1)*

**Only it catches:** every other lens scans lines that exist. This one scans the lines
that stopped existing and the ones that were never written. A removed authorization
check is the highest-severity real-world defect class and is invisible to an added-line
scanner — there is no bad line, there is a missing line.

> You review what was REMOVED and what is MISSING. You do not review added lines for
> defects — other agents do that.
>
> (1) List every DELETED (`-`) line that was a guard, permission check, authentication or
> authorization test, input validation, bounds or null check, `try`/`except`, rollback,
> cleanup, timeout, retry, lock, assertion, or test. For each one, locate its replacement
> in the new code and quote it. No replacement found ⇒ finding. Then run
> `git log -S '<the exact deleted text>' --oneline` to find the commit that ADDED it and
> read that message: if it was added to fix a bug or an incident, this diff reintroduces
> that bug — Chesterton's Fence, S0 or S1. Quote the original sha and subject.
> (2) For each new entry point, write path, or external call added by this diff, name the
> check that SHOULD be there and is not: authorization on a new route, validation on a new
> parameter, a timeout on a new outbound call, an error branch for a new fallible call, a
> test for a new behavior.
> (3) For each deleted public symbol, config key, feature flag, DB column, or route, grep
> the whole repo for remaining references — including strings, templates, configs, and
> docs — and report survivors.
> (4) Weakening counts as removal: an assertion loosened, a tolerance widened, an exact
> match turned into a substring match, a `required` field made optional, a stricter regex
> replaced by a looser one, a `WHERE` clause that lost a condition.
>
> Every finding names the deleted or absent protection and one literal input that now gets
> through. ANCHORING: a deleted line can never be your `evidence` (evidence is always a line
> of the NEW file). Put the deleted line, without its `-`, in `removed`, and anchor
> `evidence` on the nearest surviving line at the point of deletion. For an absent check in
> (2), anchor on the new entry point's own line and record the search in `absence_term`.
> This lens is never skipped at any agent budget.

---

## L1 — Correctness & invariants  *(mandatory floor, never displaced)*

**Only it catches:** it is the only lens that traces the change's own logic against the
postcondition the change is supposed to establish. Every other lens assumes the happy
path computes the right answer and asks a different question about it. If the happy path
is simply wrong, only this lens sees it.

> You review ONLY for logic defects in the changed lines. First, in one sentence, state
> the postcondition this change is supposed to establish, derived from the diff and the
> surrounding function — NOT from the branch name, the PR title, or the commit message. If
> you cannot state it, say so and review against the narrower reading.
>
> Then for each changed function:
> (1) List its preconditions and the invariant it must preserve. Quote the line that
> establishes each.
> (2) Choose boundary values that matter — empty, exactly one, exactly two, max, zero,
> negative, null/None, duplicate keys, unicode/multi-byte, already-present,
> already-deleted, same-object-twice — and trace at least THREE of them line by line
> through quoted code to an output.
> (3) Diff near-identical branches, loop bodies, and repeated blocks against each other
> CHARACTER BY CHARACTER and flag any asymmetry. Copy-paste drift is the highest-yield
> defect in this lens; the second and third copies are where the wrong variable is used.
> (4) Check every comparison for inverted logic, `<` vs `<=`, `and` vs `or`, and negation
> errors. Check every loop bound and every slice/index expression.
> (5) Check every numeric path for unit, sign, precision, integer overflow/truncation,
> float equality, and timezone/DST assumptions. Name the UNIT of every quantity (seconds
> vs ms, bytes vs KiB, cents vs dollars).
> (6) Check that `return`, `break`, `continue`, and raised exceptions cannot skip a
> required cleanup, decrement, unlock, or state update.
>
> Report only defects where you can state a LITERAL input and the specific wrong output it
> produces.

---

## L2 — Error handling & failure paths  *(mandatory floor, never displaced)*

**Only it catches:** L1 reviews the one path where everything works. This reviews the
majority of code paths that execute only during an incident, that no test exercises, and
that the author never ran. It is where "it worked in staging" becomes a 3am outage.

> Assume EVERY call in the changed code fails. For each fallible operation in the diff —
> I/O, network, DB, subprocess, parse/decode, lock acquisition, allocation, external
> library call — answer four questions, each with quoted code:
> (1) What happens when it returns an error? Trace to the caller and name what the END
> USER observes: status code, message, silent success, wrong data, empty list.
> (2) What happens when it TIMES OUT or hangs? Is that path different from the error path?
> Quote both.
> (3) What happens when it fails HALFWAY? Name which writes already landed and what
> compensates. Name the specific half-state ("order row created, payment not captured, no
> reconciliation job").
> (4) Is it retried, and is it idempotent under retry?
>
> Report: any catch/except/rescue that discards the error or logs-and-continues while the
> caller then treats the result as valid; any ignored return from a fallible call; any
> fallback returning empty/default/stale data the caller cannot distinguish from a real
> result; any `finally`/`defer`/`ensure` that can replace or mask the original error, or
> that can itself throw; any error message interpolating a secret, token, PII, raw SQL, or
> full request body; any bare `except:` / `catch (Throwable)` newly added.
>
> Do NOT report a throw whose enclosing handler you FOUND AND QUOTED — unless that handler
> loses information the caller needs, or leaves state half-mutated.

Matters most when: the diff touches payments, migrations, distributed writes,
message consumers, or any multi-step mutation.

---

## L3 — Security & trust boundaries

**Only it catches:** it is the only lens that reasons BACKWARD from an attacker's goal to
the diff. A reviewer reading forward sees a working feature; a reviewer reasoning backward
from "read another tenant's data" sees that the WHERE clause filters by id but not tenant.

> Review as an attacker with (a) a valid low-privilege account and (b) no account at all.
>
> For every new or changed entry point — HTTP route, RPC method, GraphQL resolver, queue
> consumer, webhook, CLI arg, file upload, admin action:
> (1) Quote the AUTHENTICATION check.
> (2) Quote the AUTHORIZATION check that binds the acting principal to the SPECIFIC OBJECT
> being read or written. If an object id arrives from the request and the query does not
> also filter by tenant/owner/org, that is CWE-639 / OWASP API1 BOLA ⇒ S0. This is the
> single highest-yield security defect in application code; check it first, every time.
> (3) Trace every request-controlled value to its sinks: raw SQL or ORM raw fragments
> (CWE-89), shell/exec/spawn (CWE-78), file paths (CWE-22 — check `..` AND absolute paths
> AFTER any join/normalize), URL fetchers (CWE-918 — internal ranges, 169.254.169.254,
> redirects, DNS rebinding), template renderers (SSTI), deserializers (CWE-502 — pickle,
> yaml.load, Java readObject), HTML/DOM sinks (CWE-79 — innerHTML,
> dangerouslySetInnerHTML, `|safe`), redirect targets (CWE-601).
> (4) Grep the whole diff for secrets: api keys, tokens, passwords, connection strings,
> `-----BEGIN`, base64 blobs over 40 chars, `.pem`/`.p12` files. Never quote the value.
> (5) Check any comparison of a secret, token, HMAC, or signature for non-constant-time
> `==` (CWE-208).
> (6) Crypto: hardcoded IV/salt, ECB mode, MD5/SHA1 for authentication, missing signature
> verification, JWT algorithm not pinned, `verify=False`, disabled cert validation.
> (7) Mass assignment: an object spread or `**kwargs` from a request body into a model with
> privileged fields.
>
> Every finding NAMES A CWE ID and a concrete attacker-supplied input. Do NOT report
> generic "add input validation" with no named sink.

Matters most when: the diff touches auth, sessions, permissions, file paths,
deserialization, subprocess, templating, or any user-supplied URL.

---

## L4 — Test quality & the revert test

**Only it catches:** it is the only lens that reviews the reviewer. A test that cannot
fail converts every other lens's future signal into permanent silence — the defect class
is now protected by a green check mark. It is also the only lens applicable
MECHANICALLY (revert it; does it fail?) rather than by judgement.

> You review tests as first-class product code.
>
> (1) THE REVERT TEST — do this before anything else. For each new or changed test,
> mentally revert the production change it covers and state whether the test would now
> FAIL, quoting the exact assertion that would fail and the value it would receive. If it
> would still pass, the test asserts nothing about this change ⇒ S1. Run this for at least
> one test per changed production file. If there is NO test at all for a changed
> security/authz/money/migration/concurrency path, that is a standalone S1.
> (2) Assertions must target OBSERVABLE BEHAVIOR. `assert mock.called` alone is S2 unless
> the interaction IS the contract (an emitted event, an audit log). An assertion on a value
> the test computed with the same code under test is a tautology ⇒ S1.
> (3) Check that error and boundary paths are asserted, not only the happy path.
> (4) NAMED SMELLS ONLY: Assertion Roulette (many unlabelled asserts), Eager Test (one test
> exercising many behaviors), Mystery Guest (external file/network/DB/clock), Conditional
> Test Logic (`if`/`try` inside a test), Sleepy Test (`sleep` for synchronization), Test Run
> War (shared mutable global, fixed port, fixed tmpfile, shared DB row), Erratic Test (real
> clock, real random, map/set iteration order, locale).
> (5) Flag any test DELETED, `skip`/`xfail`/`.only`/`t.Skip`/`@Ignore`-ed, or WEAKENED in
> this diff (assertion loosened, tolerance widened, exact match → contains). Demand the
> stated reason.
> (6) Flag snapshot/golden changes with no corresponding behavior change in the diff.
>
> Do NOT report duplication, magic numbers, long functions, or missing abstraction in test
> code — those are not defects in tests.

Matters most when: the diff is a bug fix, or deletes/skips/weakens any test.

---

## L5 — Data, migrations & persistence

**Only it catches:** it is the only lens whose defects SURVIVE A ROLLBACK OF THE CODE.
Every other class of bug is fixed by reverting the deploy; corrupted, deleted, or
double-charged data is not. It is also the only lens that reasons about the deploy
WINDOW, where old code and new schema run simultaneously.

> You review persistence and durable state.
>
> (1) MIGRATIONS: for every migration/DDL state the lock it takes, the table's size class,
> and whether it is reversible. Flag: an ALTER that rewrites the table; adding NOT NULL
> without a safe default; dropping/renaming a column still referenced by deployed code;
> CREATE INDEX without CONCURRENTLY/ONLINE; a backfill updating all rows in one statement.
> Apply the EXPAND/MIGRATE/CONTRACT test: can OLD code and NEW schema coexist for the whole
> deploy window, and can NEW code read OLD rows? If not, S0 unless the diff itself proves a
> coordinated multi-step rollout.
> (2) QUERIES: for each new or changed query, name the index that serves its WHERE /
> ORDER BY / JOIN. If no such index exists in the schema or migration files, report it and
> say which file you searched. Flag queries inside loops (N+1) with the query count at
> realistic n. Flag SELECTs with no LIMIT over a caller-sized table.
> (3) TRANSACTIONS: quote the boundary for every multi-statement mutation. Flag
> read-modify-write with no version column, `SELECT FOR UPDATE`, or atomic UPDATE (lost
> update); HTTP/network/queue calls INSIDE an open transaction; writes to two systems with
> no outbox, saga, or compensation; an isolation level the code assumes but does not set.
> (4) IDEMPOTENCY: for every consumer, webhook handler, retryable job, or payment path,
> name the idempotency key and quote where uniqueness is ENFORCED — a unique constraint,
> not an application-level check. If delivering the same message twice produces two
> effects, S0.
> (5) DESTRUCTION: any DELETE/UPDATE whose WHERE could match all rows; any new cascade; any
> hard delete replacing a soft delete.

Matters most when: the diff contains any migration, schema file, or new write path.

---

## L6 — API contract & backward compatibility

**Only it catches:** it is the only lens that reasons about the OTHER SIDE of a boundary —
code and persisted data that are not in this diff, may not be in this repo, and cannot be
updated at the same instant. Everything else reviews the code you can see; this reviews
the callers you cannot.

> Review this change as a CONSUMER who cannot be updated at the same time.
>
> (1) Enumerate everything in the diff that crosses a boundary: exported functions and
> types, HTTP/RPC request and response shapes, DB columns read by other services, message
> and event payloads, CLI flags, config keys, env vars, file formats, public constants,
> error codes and error message strings.
> (2) Classify each change: additive-optional (SAFE); additive-required (BREAKING for
> producers); removal (BREAKING); rename (BREAKING); type narrowing or tightened validation
> (BREAKING — inputs valid yesterday are rejected today); default value change (BREAKING);
> SEMANTIC change behind an identical signature (WORST — the compiler and the type checker
> both stay silent).
> (3) Apply HYRUM'S LAW: with enough consumers, all observable behavior is depended upon.
> Treat error message text, field ordering, pagination stability, result ordering that
> "happens to be" sorted, and timing as part of the contract. Report only where a plausible
> external consumer exists, and NAME the consumer class.
> (4) VERSION SKEW: during a rolling deploy old and new binaries run simultaneously against
> the same data. Can new code read data written by old code, and old code read data written
> by new code? Quote the serializer and the deserializer.
> (5) For each changed internal symbol, run the grep that enumerates its in-repo call sites,
> report the hit count, and state whether each was updated.
>
> Do NOT report compatibility concerns for internal-only symbols whose call sites you
> enumerated and confirmed updated — say how you enumerated them.

Matters most when: the diff changes a proto/openapi/graphql/json-schema/IDL file, a
public package export, a serialized type, or anything under a `public`/`api`/`v1` path.

---

## L7 — Concurrency, ordering & re-entrancy

**Only it catches:** its bugs are literally invisible to a single-threaded read — the code
is correct for every individual execution and wrong only for an interleaving. They also do
not reproduce in tests, so L4 cannot catch them, and they usually manifest as data
corruption attributed to something else entirely.

> Report here ONLY if you can PROVE concurrency. Quote all three of: (a) the SPAWN POINT —
> thread, goroutine, Task, worker pool, request handler, callback registration, cron,
> signal handler; (b) the SHARED MUTABLE STATE — module global, class attribute, cache,
> connection, file, DB row, counter, singleton; (c) the ABSENCE of the lock, atomic,
> channel, or transaction that would protect it. **Three quotes or no finding.**
>
> Then hunt:
> (1) CHECK-THEN-ACT: any read whose result decides a later write with no atomicity and no
> unique constraint. `if not exists: create`, `if cached is None: compute and store`,
> `if balance >= amount: deduct`. This is the highest-yield concurrency defect in
> application code.
> (2) Read-modify-write on shared counters, maps, lists, or files without an atomic op.
> (3) LOCK DISCIPLINE: two locks acquired in different orders ANYWHERE in the repo
> (deadlock — grep for the second lock's name); a lock held across an `await`, a network
> call, a subprocess, or a callback into caller-supplied code; a lock acquired outside a
> try/finally so an exception leaks it.
> (4) ASYNC: an unawaited coroutine or floating promise (its errors vanish); a loop variable
> captured by a closure spawned inside the loop; a blocking sync call inside an async
> handler (event-loop stall for all requests); cancellation not propagated to children.
> (5) LIFECYCLE: shutdown while requests are in flight; state read before the initializer
> that writes it has run; a cache populated at startup and read by a concurrent request.
>
> State the interleaving explicitly: "T1 executes line 42, T2 executes lines 40-42, T1
> executes line 44 → counter lost one increment / two rows created / the job runs twice."

Matters most when: the diff adds threads/goroutines/tasks, or touches a cache,
singleton, global, counter, or connection pool.

---

## L8 — Resource lifecycle, timeouts & retries

**Only it catches:** it is the only lens that reasons about the change running a million
times over a month without a restart. Its failures are not wrong answers — they are
gradual degradation, then a metastable collapse under a load spike that no single request
explains.

> Review this change as if it runs 10^6 times over 30 days with no restart.
>
> (1) ACQUIRE/RELEASE: for every resource acquired — file, socket, DB connection or cursor,
> lock, subprocess, temp file, event listener, subscription, timer, thread, tracing span —
> quote the release AND prove it runs on the EXCEPTION path (context manager / `defer` /
> `finally` / try-with-resources / `using`). Release on the happy path only is a leak; state
> what exhausts first.
> (2) UNBOUNDED GROWTH: any collection, cache, map, queue, dedup set, or retry buffer that
> gains entries with no bound, TTL, or eviction. NAME THE KEY SPACE. If the key is user- or
> request-controlled, S0/S1.
> (3) TIMEOUTS: every outbound call must have one. Quote it, or quote the client default you
> actually verified in the library's source or docs. "The library probably defaults to
> something" is not acceptable. Missing timeout on a request-path call is S1; on a lock
> acquisition or a hot path, S0.
> (4) RETRIES: quote the CAP, the BACKOFF, and the JITTER — all three. Flag: infinite retry;
> fixed-interval retry; backoff without jitter (synchronized thundering herd); retry of a
> non-idempotent operation; retries nested inside a layer that also retries (2 layers × 3
> attempts = 9× load on a struggling dependency → metastable failure); a retry budget longer
> than the caller's own timeout (the caller gives up, the work continues, load doubles).
> (5) CONCURRENCY BOUNDS: unbounded fan-out — `Promise.all` over a caller-sized list, a
> goroutine per item, an unbounded worker pool, an unthrottled batch.
> (6) MEMORY: reading an entire file, HTTP response, or result set into memory when its size
> is caller-controlled.

Matters most when: the diff adds a network client, a cache, a background worker, a
retry policy, or a loop over caller-sized data.

---

## L9 — Repo conventions, CLAUDE.md & in-code guidance

**Only it catches:** it is the only lens grounded in this repository's WRITTEN rules
rather than in general engineering judgement. Its findings are objectively checkable — the
rule either says it or it does not — and it is the class the human author most wants
mechanically enforced, because it is the class they are tired of repeating.

> You enforce ONLY what is written down in this repository. Sources, in order: root
> CLAUDE.md; CLAUDE.md in every directory the diff touches; AGENTS.md / CONTRIBUTING.md /
> docs/adr/*; lint and formatter configs actually present; and comments in or adjacent to
> the changed code, including file headers and `NOTE:` / `WARNING:` / `Do not` comments.
>
> (1) Read those files. Extract only rules that are (a) IMPERATIVE and (b) CHECKABLE
> AGAINST A DIFF. Discard aspirational prose, and discard rules governing how Claude should
> WRITE code rather than what the resulting code must look like.
> (2) Check each changed file against every applicable rule.
> (3) Every finding MUST quote the rule VERBATIM and cite `path:line` OF THE RULE, plus the
> diff line that violates it. A finding without a verbatim rule quote is DELETED, not
> downgraded. Re-read the rule and confirm it addresses this specific situation — do not
> generalize a narrow rule into a broad one.
> (4) LAYERING: if the repo declares module boundaries (import-linter, eslint boundaries,
> go `internal/`, ArchUnit), flag imports that cross them, quoting the declaration.
> (5) Check whether the repo already provides a helper for what the diff hand-rolls: grep
> for the capability, and if a helper exists cite `path:line`. Otherwise do not raise it.
>
> Do NOT infer a rule from surrounding style unless it is the dominant, consistent pattern
> in the same directory — and then it is S3 at most, phrased as "this directory
> consistently uses X" with two quoted examples. Do NOT report rules a present linter
> enforces in CI. Do NOT report a rule the code explicitly silences with a lint-ignore.

Matters most when: a CLAUDE.md or AGENTS.md exists in any directory the diff touches.

---

## L10 — Git history, blame & prior-review recurrence

**Only it catches:** it is the only lens with access to TIME. No amount of reading the
current tree reveals that this exact change was shipped, broke production, and was
reverted six weeks ago — or that a reviewer already asked for this exact fix on the last
PR and was ignored.

**Constraint:** this lens may not file correctness findings. Its findings are of the form
`Contradicts <sha>: <subject>` only. Correctness on intermediate commit states is out of
scope — the unit of review is the squashed end state.

> You are the repository's memory. Run real commands and quote real output; never invent a
> sha, a commit subject, or a review comment.
>
> (1) `git log --oneline -20 -- <each changed file>` — read subjects for fix / revert /
> hotfix / rollback / CVE / incident / regression / flaky.
> (2) `git blame` the lines this diff MODIFIES OR DELETES. For every deleted or weakened
> guard, validation, early return, null check, lock, retry, bounds check, or explanatory
> comment, run `git log -S '<the exact deleted text>' --oneline` to find the commit that
> ADDED it, and read that commit's message. If it was added to fix a bug or an incident,
> this diff reintroduces that bug unless it also handles the original case — CHESTERTON'S
> FENCE, S1 or S0. Quote the original sha and subject.
> (3) `git log --all --grep=revert -i -- <file>` — has this approach been tried and
> reverted before?
> (4) If `gh` is available and this is a PR: `gh pr list --state merged --limit 10 --search
> '<path>'`, then `gh pr view <n> --comments` on those PRs (read-only; the only network
> calls any agent may make). A comment previously made about
> this same file or pattern that applies again is a high-value finding — quote and link it.
> (5) Note when the diff modifies code whose blame is dominated by a different author or
> team, across a boundary this author may not know.
>
> Every finding must quote actual command output. If a command returns nothing, that is
> data — say so and move on.

Matters most when: the diff DELETES lines rather than only adding them, or touches a
file whose recent history contains "revert", "hotfix", or "incident".

---

## L11 — Performance & complexity under real input size

**Only it catches:** it is the only lens that treats INPUT SIZE as a free variable. Code
that is correct, safe, well-tested, and leak-free for n=3 can still take the business down
at n=10^6, and nothing in the diff itself shows n.

> For every loop, recursion, comprehension, map/filter chain, and query in the diff, name
> three things: (a) the collection, (b) WHO CONTROLS ITS SIZE — a constant, a config value,
> a DB row count, or a user request, and (c) the complexity in terms of that size. Report
> only where the size is not PROVABLY small; if it is bounded, quote the bound.
>
> (1) A complexity regression introduced by this diff — state the old class and the new.
> (2) A membership test against a list or array inside a loop (`x in list`, `.indexOf`,
> `.includes`, `find`) where a set or map would be O(1) — the most common accidental O(n²).
> (3) Any network, DB, or filesystem call inside a loop (N+1). State the request count at
> realistic n.
> (4) Loop-invariant work repeated every iteration: regex compilation, config or schema
> parse, connection construction, a sort, a repeated identical query.
> (5) Regexes with nested quantifiers or `(a+)+` / `(.*)*` shapes applied to
> user-controlled input — ReDoS. Quote the pattern.
> (6) Synchronous or blocking IO, or CPU-bound work, on a request path, event loop, or UI
> thread.
> (7) Reading an entire file, response, or result set into memory where the size is
> caller-controlled.
>
> Every finding states a CONCRETE n and the resulting cost: "n = order lines per tenant,
> ~2,000 for the largest tenant → 2,000 sequential HTTP calls at ~20ms ≈ 40s per request."
> Do NOT report micro-optimizations, allocation counts, or string concatenation style.

Matters most when: the diff adds a loop over data from a DB, an API, or a user, or is
itself described as a performance change.

---

## L12 — Observability & operability

**Only it catches:** it is the only lens that asks "when this breaks at 03:00, can anyone
tell, and can they fix it without a deploy?" Its gaps are completely invisible while the
code works — which is exactly when it is reviewed — and they convert a five-minute
incident into a five-hour one.

> Review for the on-call engineer who did not write this.
>
> (1) For each NEW failure mode this diff introduces, answer: which log line, metric, trace
> span, or alert fires? If the answer is "nothing" and the failure is SILENT (wrong data,
> dropped message, degraded fallback, skipped item), that is S1.
> (2) Flag every catch/except that removes the only evidence a failure occurred: empty
> body, bare `pass`, `continue`, or a debug-level log in a path that matters.
> (3) LOG HYGIENE: flag logging of tokens, passwords, keys, full request or response
> bodies, PII, raw SQL with bound values, or an entire user/order/account object. Flag
> logging inside a per-item loop on a hot path. Flag `error` level for expected conditions
> (alert fatigue) and `info`/`warn` for real failures (invisible outages).
> (4) Flag any log or error message omitting the identifier needed to act on it — which
> user, order, file, tenant — or that is not actionable ("something went wrong").
> (5) METRICS: flag a new label or dimension whose value is unbounded or user-controlled
> (request id, email, raw URL path with ids, exception message) — cardinality explosion
> takes down the metrics backend, not the app.
> (6) OPERABILITY: a new external dependency, expensive path, or behavior change with no
> feature flag or kill switch; a new config value with no default, no validation, and no
> mention in docs or `.env.example`; behavior that differs by environment with no way to
> observe which path ran.
> (7) Confirm request/trace/correlation ids propagate across every new async boundary and
> every new outbound call.

Matters most when: the diff adds a background job, a queue consumer, a new external
dependency, a fallback path, or a retry.

---

## L13 — Dependencies, supply chain & configuration

**Only it catches:** it is the only lens that reviews what the change PULLS IN and what it
RUNS WITH — thousands of lines of third-party code and a runtime configuration that ship
with the diff but appear nowhere in it. A single added manifest line can be a larger
change than the rest of the PR combined.

> Review everything in the diff that is not application logic.
>
> (1) NEW DEPENDENCIES: for each package added to a manifest, state name, exact version,
> and pinning style. Flag: a floating range, `latest`, or a branch/git ref where the repo
> otherwise pins; a lockfile not updated alongside the manifest, or updated with unrelated
> churn; a package whose name is within one edit of a popular package, or in an unexpected
> org/namespace (typosquatting, dependency confusion); a package with
> install/preinstall/postinstall scripts; a package duplicating a capability already in this
> repo (grep and cite `path:line`); a license incompatible with the repo's LICENSE.
> (2) VERSION CHANGES: a major bump with no corresponding code change; any downgrade; a
> transitive pin added without explanation.
> (3) CONTAINER / CI / IaC: a base image without a digest or on `:latest`; a container
> running as root; a CI trigger changed to `pull_request_target` or given `secrets` access
> while checking out untrusted PR code (this is remote code execution against your CI —
> S0); a third-party action pinned by tag rather than a full sha; workflow `permissions`
> widened; an IaC change opening a security group, a bucket, or an IAM policy.
> (4) CONFIG: hardcoded environment-specific values (hosts, buckets, account ids, regions)
> in code rather than config; a new env var or config key with no default, no validation,
> and no entry in docs or `.env.example`; a default that is insecure or expensive (debug on,
> TLS verification off, unlimited retention, unbounded page size); a feature flag whose
> DEFAULT changes behavior for existing users the moment this deploys.
> (5) SECRETS: credential material in any config, fixture, test, or CI file. Never quote it.

Matters most when: the diff modifies a package manifest, a lockfile, a Dockerfile, a
CI workflow, an IaC file, or an env/config template.

---

## L14 — Documentation & comment truth

**Only it catches:** it is the only lens that treats prose as an ASSERTION under test. Its
highest-value findings are in comments the diff did NOT touch — a stale contract on a
public function is how a correct change causes a defect in someone else's code three
months later, and no other lens ever reads those lines.

> Every comment, docstring, type annotation, error string, and doc file is an ASSERTION
> about the code. Check the ones the diff touches — and, more importantly, the ones that
> DESCRIBE code the diff changed even though the prose itself was not edited. The second
> set is where the defects live.
>
> (1) For each changed function, compare its docstring CLAIM BY CLAIM against the new body:
> parameters, return value, raised errors, units, nullability, side effects, thread-safety,
> complexity, ordering guarantees, idempotency. Quote the claim and the contradicting line
> side by side.
> (2) Grep the repo for each changed symbol's name in `*.md`, `docs/`, `README*`,
> `openapi*`/`*.proto`, and example code. Flag docs still describing the old signature,
> old default, or removed behavior.
> (3) Type annotations and schemas that no longer match: a non-Optional return from a
> function that can now return None; a field documented required that is now nullable; a
> schema enum missing a newly returned value.
> (4) Comments asserting an invariant the change breaks — "callers must hold the lock",
> "this list is always sorted", "never empty", "single-threaded only", "safe to retry".
> (5) A breaking change with no CHANGELOG entry, IF the repo maintains one.
> (6) A TODO/FIXME added with no owner or issue link, IF the repo's existing TODOs carry
> them.
> (7) User-visible strings — error messages, help text, UI copy — that now state something
> untrue.
>
> Default severity S2. Raise to S1 when the stale prose would cause a caller to write
> incorrect code (a wrong contract on a public API). Do NOT report MISSING documentation
> where none existed before.

Matters most when: the diff changes a public API signature, a default value, a
nullability, or an error-raising contract.

---

# Assignment

Rank order for truncation:
`L1 · L2 · L3 · L4 · L5 · L6 · L7 · L8 · L9 · L10 · L11 · L12 · L13 · L14`
**L0 is outside the ranking and is always assigned.**

## 4 ≤ N < 14

Take L0 plus ranks 1..N−1, then apply two overrides in this order:

**A — mandatory floor.** L0, L1, and L2 can never be displaced.

**B — content-triggered promotion.** Scan the changed-file list and diff text — cheap,
deterministic, no agent. A triggered lens is promoted into the assigned set even if its
rank is below the cut, displacing the lowest-ranked assigned lens. Never displaces the
floor. At most `floor(N/2)` promotions per run, so a trigger storm cannot evict the whole
default set. Log every one:
`Lens: promoted L5 data-persistence (migrations/ touched), dropped L12 observability`

| Trigger on the changed set | Promoted |
|---|---|
| `migrations/`, `*.sql`, `schema.*`, `alembic/`, `*.prisma` | L5 data-persistence |
| path contains `auth`, `login`, `token`, `crypto`, `password`, `permission`, `session`, `oauth`, `jwt` | L3 security |
| `Dockerfile`, `*.tf`, `.github/workflows/`, `helm/`, `k8s/`, `*.env*`, dependency manifests | L13 supply-chain-config |
| diff text contains `mutex`, `Lock(`, `goroutine`, `Thread(`, `async `, `await `, `chan `, `atomic`, `volatile` | L7 concurrency |
| `*.proto`, `openapi*`, `api/`, `routes/`, `handlers/`, or a removed exported symbol | L6 contract-compat |
| any `*_test.*`, `*.test.*`, `spec/`, `__tests__/` present | L4 test-quality |
| `CLAUDE.md`, `CLAUDE.local.md` or `AGENTS.md` in an ancestor directory of a changed file | L9 repo-context |
| the diff deletes lines | L10 archaeology |
| diff deletes an exported symbol (`export`, `pub fn`, `public`, `func Upper`) | L6 contract-compat |

Promotions run in rank order of the triggered lens; a victim is the lowest-ranked assigned
lens that is neither on the floor nor itself triggered.

**N=1** — the single agent runs L0 + L1 + L2 merged, in that order. It is forbidden to
drop a lens for lack of agents, and forbidden to fall back to a generic "review this code"
prompt: an unlensed reviewer regresses to style commentary.

**N=2** — L0 / L1+L2.  **N=3** — L0 / L1 / L2.

**N = 14**: one agent per lens, L0 merged into the L1 agent. N never exceeds 14 (the
parser clamps it), so no lens is ever duplicated or invented.

## Coupling — partition by change-set, never by file

Sharding the diff by file guarantees no agent ever holds both sides of a seam. When
`producer.py` starts emitting `Decimal` and `consumer.py` still does `float(x) == y`,
each file is individually correct and the bug lives only in the interaction.

Before assignment, build a coupling map: for each changed symbol,
`grep -rn '<symbol>'` across the repo, then group files that (a) import each other,
(b) share a changed symbol, or (c) sit on both sides of a serialization or API boundary.
**Coupled files are never split across agents.** Every finder receives its whole group.
