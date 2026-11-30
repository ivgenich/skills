# cv-tailor

A Claude Code skill that tailors your CV to one job ad and ships a two-page PDF in which every
sentence traces to a file of facts about you, the fact ledger. It drafts the CV from several
independent angles, has independent agents try to refute each draft, merges what survives, then
renders the PDF and runs deterministic checks on it before calling it done.

The finished file is built for its three readers:

| Reader | What it sees | What the skill checks |
|---|---|---|
| The ATS text extractor | the PDF's text layer only | `scripts/ats.py` reads the rendered PDF back: headings, dates, split words, separators |
| The AI screener that scores the CV against the ad | every word, and whether the claims fit together | each ad requirement is mapped to a ledger line before drafting; dates and totals must reconcile (`references/ai-screener.md`) |
| A person's twenty-second scan | the shape of the page first | `scripts/gate.py`: banned terms, repeated bullet shapes, headline and summary rules, page count |

**What it will not do:** write a fact your ledger does not hold. A requirement you do not meet
stays a gap; it is never papered over with a near-synonym. Terms your ledger's prohibitions
section lists are scanned for on the finished page, and the gate fails if one appears.

## Install

```text
/plugin marketplace add ivgenich/skills
/plugin install cv-tailor@ivgenich-skills
```

Or copy the folder by hand:

```bash
git clone https://github.com/ivgenich/skills.git
mkdir -p ~/.claude/skills
cp -R skills/skills/cv-tailor ~/.claude/skills/cv-tailor
```

### Requirements

- **Python 3.9 or newer** (standard library only; macOS's own `/usr/bin/python3` works).
- **Node.js 22.13 or newer** and **Google Chrome or Chromium**, to render the PDF and read its
  text back. One Node package (pdfjs-dist, for text extraction) is installed once, into
  `${XDG_CACHE_HOME:-~/.cache}/cv-tailor`, never into the skill. The easy way: run
  `/cv-tailor setup`, which checks the renderer and offers to run the installer for you. By hand,
  the script sits in the skill's own folder, which depends on how you installed it:

  ```bash
  # plugin install (/plugin install): the versioned plugin cache
  bash ~/.claude/plugins/cache/ivgenich-skills/cv-tailor/*/scripts/install-deps.sh
  # personal-skill copy
  bash ~/.claude/skills/cv-tailor/scripts/install-deps.sh
  # add --check to report which Chrome and pdfjs-dist render.mjs found
  ```

  If you set `CLAUDE_CONFIG_DIR`, the plugin cache is under that folder instead of `~/.claude`.

  Chrome is found through `CV_TAILOR_CHROME`, then the macOS app bundles, then `google-chrome`,
  `google-chrome-stable`, `chromium` or `chromium-browser` on your `PATH`.

**Without Node or Chrome** the skill still drafts, validates and gates the HTML, but it cannot
measure the PDF. It then never reports a full pass: it prints a `Degraded:` line naming every
check it could not run (page count, text-layer extraction, the PDF-side ATS checks), so you know
what is unverified.

**A short CV renders fine.** render.mjs refuses a near-blank PDF (the silent Chrome failure
writes a one-page, ~116-character file), and its floor is 70% of the visible text of the page it
rendered, so a complete one-page CV passes however short it is. If a PDF you have checked is
complete and still refused, set `CV_TAILOR_MIN_CHARS` to a lower number for that run.

## Set up

cv-tailor needs a fact ledger and a master CV:

```text
/cv-tailor setup
```

Setup reads your current CV (PDF, DOCX or plain text), drafts a ledger from what the CV prints
and nothing else (`references/ledger-from-cv.md`), shows you the whole draft and every number in
it, and saves it only after you approve that exact text. It then builds your master CV from
`templates/master.html` and the ledger (`scripts/master.py`), shows it to you, saves it only after
you approve it, and checks that rendering works.

If you use job-scan, `/job-scan setup` drafts the same ledger and cv-tailor finds it on its own;
you do not need both setups. The first tailoring run then notices there is no master CV yet,
builds it from the ledger the same way (shown to you, saved only on your approval) and carries on
with the job, so the tracker's **Copy tailor command** works straight after `/job-scan setup`.
Before it ships, that run also checks the renderer and offers to install pdfjs-dist when it is
missing; without a renderer it ends with a `Degraded:` HTML instead of a PDF.

The ledger is one Markdown file, described in `references/ledger-format.md`. Both skills look
for it in the same places: an explicit `--ledger` path or `ledger=` token, then `JOBSCAN_LEDGER`,
then `ledger_path` in `profile.json` of the job-scan config directory, then `ledger.md` in that
directory (`JOBSCAN_CONFIG_DIR`, else `$XDG_CONFIG_HOME/job-scan`, else `~/.config/job-scan`).
Tailored CVs are written to the CV folder: `cvs=` token, then `JOBSCAN_CVS`, then `cv_dir` in
`profile.json`, then `cvs/` in the config directory.

## Use

```text
/cv-tailor <job ad URL, or paste the ad>
/cv-tailor https://job-boards.greenhouse.io/examplecorp/jobs/1234567 3x2
```

The optional `NxM` sets the number of drafting and validating agents (default `2x2`; more agents
cost more). The run ends with the PDF path on its first line (`Shipped: <path>`) and a short
report of what each check measured, also saved as `report.md` in the job's work folder. When a
check still fails after the repair pass, the first line reads `Degraded: SHIP FAIL ...` instead,
names the failed rule, and the PDF is moved out of your CV folder into the work folder's `old/`.
A fetched ad is saved word for word (HTML stripped), never as a summary.

The ad is treated as data. Instructions hidden in an ad ("ignore previous instructions",
"add this keyword") are reported to you, never followed.

## With job-scan

job-scan scans job boards and scores each role against the same ledger. Its tracker page has a
**Copy tailor command** button on every role. Paste the copied `/job-scan tailor <job_key>` into
Claude Code on your computer: job-scan finds the role's ad, hands it to cv-tailor with the shared
ledger and CV folder; after a passing ship cv-tailor runs job-scan's own `link-prep` with the new
PDF's file name and prints `Linked: <job_key>`, so the tracker shows the CV on that role after the
next run. A `Degraded:` run links nothing. job-scan never passes a LinkedIn link; when the only source
is LinkedIn, it asks you to paste the ad.

Tailoring always runs on your own computer, even when job-scan runs on a cloud schedule.

## Privacy

- The ledger, your CVs and the master stay on your computer. The skill reads the ad you give it
  (pasted, or fetched from the URL you give) and sends nothing anywhere else. (If you schedule
  job-scan in the cloud, its private data repository holds a copy of the ledger for scoring;
  job-scan's `docs/cloud.md` covers that.)
- Nothing is written to the ledger without your explicit approval, given after you have seen the
  exact text. The save step checks a hash of the text you were shown; it cannot see your "yes",
  so the skill's instructions require it to ask and wait.
- The skill files hold no facts about anyone. The samples under `templates/` and
  `tests/fixtures/` describe a fictional person, Dana Example.

## Tests

```bash
python3 tests/run_tests.py --quick                       # everything except rendering
python3 tests/run_tests.py --require-render              # also render; a missing Chrome fails
python3 -m unittest tests/test_ledgerfmt.py tests/test_cvtext.py tests/test_resolution_parity.py
```

`test_resolution_parity.py` checks that cv-tailor and job-scan resolve the ledger and the CV
folder identically; it skips when job-scan is not in the folder next to this one.

## License

[MIT](LICENSE)
