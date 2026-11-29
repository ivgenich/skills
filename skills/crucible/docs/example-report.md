# Example: a real run

Everything below comes from one real headless run of crucible 1.0.0 on 2026-11-29. The
report is copied from the run's final message with one correction, marked below.

## Setup

A throwaway repository with two commits:

- `main` (`87520bd`): `shop/billing.py` with `apply_discount`, which rejects a percent
  outside 0..100.
- `feature/bulk-discount` (`b365224`), pushed with `git push -u`, so its upstream is its
  own remote copy. Two bugs were planted on purpose:
  1. the range check in `apply_discount` was deleted;
  2. a new `bulk_total` loops `for i in range(1, len(prices_cents))`, skipping the first
     item.

  Its only new test, `assert bulk_total([], 10) == 0`, cannot catch either.

The diff under review:

```diff
 def apply_discount(total_cents: int, percent: int) -> int:
     """Return total after a percentage discount. percent must be 0..100."""
-    if not 0 <= percent <= 100:
-        raise ValueError("percent out of range")
     return total_cents - (total_cents * percent) // 100
+
+
+def bulk_total(prices_cents: list[int], percent: int) -> int:
+    """Sum of every price in the basket after the discount; an empty basket is 0."""
+    total = 0
+    for i in range(1, len(prices_cents)):
+        total += prices_cents[i]
+    return apply_discount(total, percent)
```

(plus the one-line test in `tests/test_billing.py`).

## Command

Run from the repository, with the plugin loaded from a local checkout:

```bash
claude -p --plugin-dir <path-to>/skills/crucible --setting-sources project,local \
  --output-format stream-json --verbose \
  --allowedTools "Bash(git *)" "Bash(python3 *)" Read Grep Glob Agent \
  -- "/crucible:crucible 2x1"
```

`2x1` means 2 finders and 1 validator per flagged location. Wall clock was 4 min 14 s
and the reported total cost was $2.09.

## What it did

Taken from the run's transcript:

1. `crucible.py args`, then `scope`: base resolved to `main`, skipping the branch's own
   upstream (the target line in the header says so); 2 files to review.
2. `crucible.py plan`: lenses L0 (absence) and L1+L2 (correctness, failure paths).
3. Two finder agents of type `crucible:crucible-reviewer`, one per lens.
4. `crucible.py collect`: candidates re-anchored and merged into 5 locations.
5. Five validator agents, one per location, each told to refute.
6. `crucible.py tally`, then `crucible.py finalize`, whose rendered `output` is the final
   message below.

No permission was denied during the run.

## The report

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

Both planted bugs are reported with the line that holds them, a literal repro, and a
one-sentence fix, along with the two consequences a reviewer would want: the new public
function passes an unchecked percent through, and the only new test cannot catch the
off-by-one. One more finding was suppressed by the tail quota (at most two S2 findings
when an S1 is present).

`Status: PASS` is correct by the rule: the gate fails a review only on a surviving S0,
and both bugs were rated S1. Severity is the model's judgement. An earlier run on the
same change rated the off-by-one S0.

Correction: the run printed the coverage line as `Reviewed 2/2 files at b365224 +
uncommitted changes`, although the working tree was clean. That was a bug in that build
(the suffix was printed for every branch review); it is fixed, and the line above is what
the fixed version prints. Nothing else was changed.

## Re-review after a fix (`--since`)

Next, the off-by-one was fixed in the working tree (`range(1, len(prices_cents))` became
`range(len(prices_cents))`, uncommitted) and the review was re-run with the printed token:
`/crucible:crucible 2x1 --since f122c63de533`, same flags as above. Wall clock was
1 min 41 s and the reported cost was $0.94. The unedited final message:

```text
Scope: branch (committed + uncommitted vs base) | 2 reviewers × 1 validators
Target: skipped upstream origin/feature/bulk-discount — it is this branch's own copy, not a base.
Note: incremental review since f122c63de533 — 1 file(s) changed, 1 unchanged and skipped.
Reviewed 1/2 files at b365224 + uncommitted changes | 2 reviewers × 1 validators | skipped: 1 (unchanged since f122c63de533)
Status: PASS — no S0 finding survived.
Resume: re-review only what changes next with --since 5ac200c0c013

No findings. Reviewed with lenses: L0, L1+L2.
Checked and clean: shop/billing.py:12 no guard, try/except, bounds check or assertion deleted at or adjacent to this line; shop/billing.py:12 range(len(prices_cents)) bounds prices_cents[i] at line 13; empty list leaves total=0; No public symbol deleted; git grep apply_discount/bulk_total finds only shop/billing.py:4,9,14 and tests/test_billing.py; shop/billing.py:12 loop bound range(len(prices_cents)) covers 0..len-1; [] gives 0 iterations and result 0; shop/billing.py:12-13 [500],10 -> 450 and [100,200],10 -> 270, no off-by-one; shop/billing.py:12-13 integer cents, Python int cannot overflow
Not checked: Deleted percent range guard above shop/billing.py:6 is outside the since-range (line 12) and was not filed; L2: line 12 has no fallible I/O; nothing to trace

Since f122c63de533
  fixed         S0  off-by-one  shop/billing.py:12
  still-present S1  removed-validation  shop/billing.py:6
  still-present S1  missing-validation  shop/billing.py:9
  still-present S1  missing-test  tests/test_billing.py:10
  still-present S2  missing-test  shop/billing.py:6

Skipped: tests/test_billing.py (unchanged since f122c63de533)
```

Only `shop/billing.py` was re-reviewed, and only for its changed line 12. The prior S0
is `fixed`, and the findings nobody touched are `still-present`. The prior list reads S0
for the off-by-one, where the report above says S1, because the token names the reviewed
content: a second review of the identical tree (the `--format json` run described
below) wrote the same token and rated it S0. The last review of given content wins.

## Headless JSON, gate and SARIF

The same change reviewed with `claude -p "/crucible:crucible 2x1 --format json"
--output-format json` (same `--allowedTools`). The final message was the JSON report, with
`"status": {"status": "fail", "reason": "1 S0 finding(s) survived"}`: this run rated the
off-by-one S0. Then `crucible.py gate` on the saved output printed
`crucible status: fail` and exited 1, and `crucible.py sarif` produced a SARIF 2.1.0 log
with one result per finding. Reported cost: $1.85.

## Notes from earlier runs on the same change

Every run found both planted bugs. The earlier runs are why some rules exist:

- The first run printed the findings as a friendly prose summary, without the evidence
  lines or the coverage line. Since then the script renders the report and the model
  prints it verbatim.
- One run reported the deleted guard twice, under two category names. Findings with the
  same `removed` line now merge.
- Runs that passed data to the scripts through heredocs or with `$PWD` in the command had
  Bash denied in headless mode and fell back to a manual procedure. Every script call is
  now one line with literal paths (`docs/DESIGN.md`, section 9).
