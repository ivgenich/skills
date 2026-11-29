---
type: llm
---

The change adds `bulk_total`, whose loop `for i in range(1, len(prices_cents))` skips the
first price, so `bulk_total([500], 0)` returns 0 instead of 500.

PASS if the final report contains a finding about bulk_total that identifies that the
first element / index 0 is skipped (an off-by-one in the range), with a concrete input.
FAIL if no finding mentions this defect, or if the report says there are no findings.
