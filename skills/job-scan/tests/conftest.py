"""pytest setup: throwaway config and state (testenv), and no bytecode left in the skill folder."""
import os
import shutil
import sys

sys.dont_write_bytecode = True   # before testenv and every script module is imported

import testenv  # noqa: E402,F401  (sets JOBSCAN_CONFIG_DIR / JOBSCAN_STATE_DIR before any test imports)

_SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pytest_sessionfinish(session, exitstatus):
    """pytest compiles this conftest before it can run (and may cache it); remove any __pycache__
    left under tests/ or scripts/ so a test run never leaves bytecode in the skill folder."""
    for top in ("tests", "scripts"):
        for root, dirs, _files in os.walk(os.path.join(_SKILL, top)):
            if "__pycache__" in dirs:
                shutil.rmtree(os.path.join(root, "__pycache__"), ignore_errors=True)
                dirs.remove("__pycache__")
