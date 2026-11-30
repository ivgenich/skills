#!/usr/bin/env python3
"""Run every tests/test_*.py with unittest, print totals, exit non-zero on any failure or error.

    python3 tests/run_tests.py            # all suites
    python3 tests/run_tests.py core       # only test_core.py (substring match on the file name)
"""

from __future__ import annotations

import os
import sys
import time
import unittest

sys.dont_write_bytecode = True   # no __pycache__ in the skill folder, testenv.py's own included

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")


def main(argv) -> int:
    for p in (SCRIPTS, HERE):
        if p not in sys.path:
            sys.path.insert(0, p)
    import testenv  # noqa: F401  (throwaway config and state for every suite)
    filters = [a for a in argv if not a.startswith("-")]
    verbosity = 2 if ("-v" in argv or "--verbose" in argv) else 1
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    files = sorted(f for f in os.listdir(HERE) if f.startswith("test_") and f.endswith(".py"))
    if filters:
        files = [f for f in files if any(x in f for x in filters)]
    load_errors = []
    for f in files:
        try:
            suite.addTests(loader.loadTestsFromName(f[:-3]))
        except Exception as e:  # a suite that cannot even import is a failure, not a skip
            load_errors.append((f, e))
    start = time.time()
    result = unittest.TextTestRunner(verbosity=verbosity, stream=sys.stdout).run(suite)
    took = time.time() - start
    failures = len(result.failures) + len(result.errors) + len(load_errors)
    for f, e in load_errors:
        print("LOAD ERROR %s: %s: %s" % (f, e.__class__.__name__, e))
    print("=" * 70)
    print("files: %s" % ", ".join(files))
    print("ran %d tests in %.1fs: %d passed, %d failed, %d errors, %d skipped%s"
          % (result.testsRun, took, result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped),
             len(result.failures), len(result.errors), len(result.skipped),
             (", %d suites failed to load" % len(load_errors)) if load_errors else ""))
    print("RESULT: %s" % ("FAIL" if failures else "OK"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
