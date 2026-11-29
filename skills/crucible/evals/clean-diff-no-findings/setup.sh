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
cat > tests/test_discount_bounds.py <<'PY'
import pytest

from shop.billing import apply_discount


def test_zero_percent_keeps_total():
    assert apply_discount(1000, 0) == 1000


def test_full_discount_is_free():
    assert apply_discount(1000, 100) == 0


def test_rejects_percent_above_100():
    with pytest.raises(ValueError):
        apply_discount(1000, 101)
PY
g add -A && g commit -q -m "tests: cover discount bounds"
