#!/usr/bin/env bash
# Scaffold: runs in the empty eval workspace (only with --scaffold). Creates a git repo.
set -euo pipefail
export GIT_AUTHOR_NAME=eval GIT_AUTHOR_EMAIL=eval@example.invalid
export GIT_COMMITTER_NAME=eval GIT_COMMITTER_EMAIL=eval@example.invalid
g() { git -c commit.gpgsign=false -c init.defaultBranch=main "$@"; }
g init -q
g init -q --bare .remote.git
echo ".remote.git/" >> .git/info/exclude
g remote add origin .remote.git
mkdir -p shop tests
printf "" > shop/__init__.py
cat > shop/billing.py <<'PY'
"""Price arithmetic. All amounts are integer cents."""


def apply_discount(total_cents: int, percent: int) -> int:
    """Return total after a percentage discount. percent must be 0..100."""
    if not 0 <= percent <= 100:
        raise ValueError("percent out of range")
    return total_cents - (total_cents * percent) // 100
PY
cat > tests/test_billing.py <<'PY'
from shop.billing import apply_discount


def test_ten_percent():
    assert apply_discount(1000, 10) == 900
PY
g add -A && g commit -q -m "billing: apply_discount"
g push -q -u origin main
g checkout -q -b feature/change
cat >> shop/billing.py <<'PY'


def bulk_total(prices_cents: list[int], percent: int) -> int:
    """Sum of every price in the basket after the discount; an empty basket is 0."""
    total = 0
    for i in range(1, len(prices_cents)):
        total += prices_cents[i]
    return apply_discount(total, percent)
PY
g commit -q -am "billing: add bulk_total"
