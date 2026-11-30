# Releasing job-scan and cv-tailor

job-scan and cv-tailor ship together as `skills/job-scan/` and `skills/cv-tailor/` in
`github.com/ivgenich/skills`. They share one fact ledger, its format and its tools, so they are
released together: the marketplace never lists one without the other, and a tag of one always
has the matching copy of the shared files in the other.

## Shared files

These files are byte-identical in both plugins. Change them in both, in the same commit:

- `references/ledger-format.md` (the ledger format)
- `references/ledger-from-cv.md` (the drafting rules setup follows)
- `scripts/ledgerfmt.py` (check, stage and save a ledger)
- `scripts/cvtext.py` (CV text extraction)
- `tests/test_ledgerfmt.py`, `tests/test_cvtext.py` and `tests/fixtures/ledger_format/`

`tests/fixtures/ledger_format/valid_minimal.md` is also a byte copy of job-scan's
`config.example/ledger.md`. The `spec-sync` job of `.github/workflows/cv-tailor.yml` fails the
build when any copy drifts.

## Steps

1. **Check both work copies first.** Run each plugin's tests (step 5) in its own folder and a
   privacy grep over both trees: no personal names, addresses, phone numbers, employers or home
   paths outside the fictional samples.
2. **Copy both folders** into a checkout of the skills repository:

   ```bash
   for p in job-scan cv-tailor; do
     rsync -a --delete --exclude .git --exclude .github --exclude 'evals/results' \
       --exclude __pycache__ --exclude '*.pyc' --exclude .pytest_cache --exclude node_modules \
       --exclude .DS_Store "<work copy>/$p/" "skills/$p/"
   done
   ```

3. **Workflows live at the repository root.** GitHub runs workflows only from the root's
   `.github/workflows/`. `job-scan.yml` there mirrors this plugin's `.github/workflows/job-scan.yml`;
   `cv-tailor.yml` holds cv-tailor's unit, render, plugin-validate and spec-sync jobs. A workflow
   left inside a plugin folder never runs.
4. **Marketplace and README.** The root `.claude-plugin/marketplace.json` (marketplace
   `ivgenich-skills`) lists both plugins with `source: ./skills/<name>`, and the root `README.md`
   has a row and an install line for each, plus the "job-scan and cv-tailor work together"
   section. Without the marketplace entry, `/plugin install <name>@ivgenich-skills` fails.
5. **Validate and test** from the repository root:

   ```bash
   claude plugin validate .claude-plugin/marketplace.json
   claude plugin validate skills/job-scan --strict
   claude plugin validate skills/cv-tailor --strict
   for f in references/ledger-format.md references/ledger-from-cv.md scripts/ledgerfmt.py \
            scripts/cvtext.py tests/test_ledgerfmt.py tests/test_cvtext.py; do
     cmp "skills/job-scan/$f" "skills/cv-tailor/$f" || echo "DRIFT: $f"
   done
   diff -r skills/job-scan/tests/fixtures/ledger_format skills/cv-tailor/tests/fixtures/ledger_format
   cmp skills/job-scan/config.example/ledger.md skills/cv-tailor/tests/fixtures/ledger_format/valid_minimal.md
   (cd skills/job-scan && PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests \
     && python3 -m unittest discover -s tests/cloud)
   (cd skills/cv-tailor && PYTHONDONTWRITEBYTECODE=1 python3 tests/run_tests.py --quick \
     && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests/test_ledgerfmt.py tests/test_cvtext.py \
        tests/test_resolution_parity.py)
   ```

   Run the Python tests under a throwaway `HOME` (`HOME=$(mktemp -d)`) so nothing reads or writes
   your own configuration.
6. **One commit, two tags.** Commit steps 2-4 together, then tag that commit
   `job-scan-v<version>` and `cv-tailor-v<version>` (each version from its
   `.claude-plugin/plugin.json`). Check `git config user.email` first. Push the branch and both
   tags yourself. Cloud users vendor job-scan from its tag ([cloud.md](cloud.md)).
