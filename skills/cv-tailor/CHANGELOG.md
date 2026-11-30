# Changelog

## 1.0.1 — 2026-11-30

Security release. Every fix below has a regression test in `tests/` that fails on 1.0.0.

- **Private scratch folders and a trusted pdfjs.** The default scratch is now
  `$TMPDIR/cv-tailor-<uid>`, created mode 0700; a scratch folder that is a symlink, belongs to
  another account or that another account can write is refused (an explicit one) or replaced by a
  new private folder (the default). `render.mjs` no longer reads a `.pdfjs-path` file or resolves
  pdfjs through Node's ancestor `node_modules` search: it loads pdfjs only from `PDFJS_PATH`, the
  folders beside the scripts, the user cache or `npm root -g`, and only when that copy and the
  folders above it are owned by you or root and writable by no other account.
  `install-deps.sh` refuses such a cache folder, and the master's staging folder is checked the
  same way.
- **The page is checked before Chrome prints it.** A new `scripts/pagecheck.py` refuses a CV page
  holding script, frames, plugins, SVG or MathML, `<base>` or `<link>`, event-handler attributes,
  `javascript:` or `file:` URLs, remote resources, CSS imports or a meta refresh; `render.mjs`
  runs it first (exit 6) and `ship.py` runs it as its first step. Chrome then prints a copy whose
  Content-Security-Policy allows no script and no network, with host-name resolution and proxying
  disabled, and is stopped after 120 s.
- **Fetching a job ad.** `fetchad.py` fetches https URLs on port 443 from a public host name only;
  every address the name resolves to must be a public unicast address, the connection goes to the
  address that was checked, and every redirect (at most 5) is checked again. A URL holding a
  quote, `$`, backtick, bracket or similar character is refused. New `--url-file` reads the URL
  from a file, so the skill never puts a URL into a shell command, and the skill no longer
  suggests a `curl` command when a fetch fails. The Greenhouse API host is fixed to
  `boards-api.greenhouse.io` or `boards-api.eu.greenhouse.io`.
- **Hostile HTML cannot stall the fetch.** Pages are read with a new linear-time tokenizer
  (`scripts/htmlscan.py`) instead of `html.parser` and regular expressions that slowed down
  quadratically on malformed markup; JSON-LD is walked breadth first with node and script caps;
  saved files and downloads are capped at 5 MB and a fetch at 90 s.
- **`cvtext.py` (shared with job-scan)** refuses a DOCX whose XML is UTF-16 or UTF-32, declares an
  encoding other than UTF-8 or holds a DTD in any encoding, and caps the member count (1000), a
  part's size (5 MB) and the compression ratio; deeply nested XML is an error, not a traceback.
- **File and folder names from the ad are built in code.** A new `scripts/jobpaths.py` turns the
  ad's company and role into ASCII names (no path separators, no `..`, no leading `-` or `.`, 60
  characters at most) and creates the job folder inside the CV folder. Phase 0 takes `ledger=`,
  `cvs=`, `ad=`, counts and URLs only from the leading tokens of the argument line, never from
  pasted ad text. `ship.py` refuses a PDF name outside that character set.
- **The job-scan hand-off is held to job-scan's own files.** `handoff.py` runs `link_cmd` only when
  it names the `jobscan.py` of a real job-scan install that no other account can change, and only
  with a `--config-dir` / `--state-dir` that is a private job-scan folder of yours (and the one the
  line's `ledger=` resolves from); the route URL must pass the same check as `fetchad.py`.

## 1.0.0 — 2026-11-29

First public release, generalised from an earlier private version of the skill.

- **One ledger, shared with job-scan.** The fact ledger is found by the same order in both
  skills: an explicit `--ledger` path or `ledger=` token, `JOBSCAN_LEDGER`, `ledger_path` in the
  job-scan config's `profile.json`, then `ledger.md` in the config directory. Tailored CVs go to
  the shared CV folder (`cvs=` token, `JOBSCAN_CVS`, `cv_dir`, then `cvs/` in the config
  directory). No other fallback; a missing ledger stops the run with the paths it tried.
- **Ledger format and tools shared with job-scan**, byte-identical in both plugins:
  `references/ledger-format.md`, `references/ledger-from-cv.md`, `scripts/ledgerfmt.py`
  (check, stage, and save only with the approval hash of the exact text shown, no overwrite
  without `--replace`, a timestamped backup, atomic write, mode 0600) and `scripts/cvtext.py`
  (DOCX, TXT and Markdown text; PDFs are read with Claude's Read tool).
- **`/cv-tailor setup`** drafts a ledger from your CV under the shared drafting rules, saves it
  only after your explicit approval, and builds a first master CV from `templates/master.html`
  and the ledger (`scripts/master.py build`, shown and saved only on approval). A first tailoring
  run after only `/job-scan setup` builds that master the same way, so one setup is enough.
  `cvconfig.py --set-cv-dir` records the CV folder in `profile.json` without touching its other
  keys; `gate.py --setup-master` reports the master's bullet-length spread instead of failing it.
- **Hand-off from job-scan:** the tracker's "Copy tailor command" runs `/job-scan tailor`, which
  calls cv-tailor with the ad, the ledger and the CV folder; cv-tailor prints
  `Shipped: <pdf path>` first so job-scan can link the PDF to the role.
- **Fresh ledgers work:** a ledger may start with `## 2.`, an empty prohibitions section holds the
  line `*(No prohibitions recorded yet.)*`, and a ledger without `### Permitted numbers` makes the
  numbers self-test SKIP instead of failing.
- **Portable rendering:** Chrome or Chromium is found through `CV_TAILOR_CHROME`, the macOS app
  bundles, or the usual names on `PATH`; `scripts/install-deps.sh` installs the one Node package
  (pdfjs-dist, Node 22.13 or newer) into a cache folder; `render.mjs --check` reports what it
  found. Without a renderer the run prints `Degraded:` with every unmeasured check and never
  reports a full pass.
- **Opt-in layout rules:** the mobile-evidence rule and the AI-first layout apply only when the
  ledger's §6 asks for them.
- Tests use fictional fixtures only (Dana Example); the plugin holds no facts about any real
  person.
- **Release-candidate fixes from a model-driven end-to-end run:**
  - Setup refuses an approval given before the draft is shown, or a request to skip the preview,
    and shows the staged ledger and master page in the reply text, not only in tool output.
  - CV text, drafts and staging live in one private folder from `cvconfig.py --mktemp` (what
    `mktemp -d "${TMPDIR:-/tmp}/cv-tailor.XXXXXX"` makes, 0700, as one `python3` call: a probe
    showed the `${...}` form refused under a permission rule, and the model then fell back to a
    literal `/tmp`); commands write that path out, never `$T`; `cvtext.py --out-dir` writes the
    text 0600; the render scratch and master staging folders are created 0700.
  - `scripts/fetchad.py` saves a fetched ad's own text to `jd.txt` (Greenhouse boards-api JSON,
    a page's JobPosting JSON-LD, or its visible text), never a summary.
  - ship.py prints the reply's first line: `Shipped:` only after SHIP PASS; a SHIP FAIL opens
    `Degraded: SHIP FAIL at <step> (<rules>)` and moves the PDF out of the CV folder. R4 is
    comparative to the master, like E2.
  - ship.py `--report` writes `report.md` on every run (`LinkedIn:` computed from the page) and
    `--report-check` holds the reply until every marker line is filled.
  - job-scan hand-off: `job_key=` and `link_cmd=` are parsed by `scripts/handoff.py`; ship.py
    `--handoff-file` runs job-scan's link-prep after SHIP PASS only and prints `Linked: <key>`.
  - The renderer setting is the user's: no browser search or `CV_TAILOR_CHROME` change without
    their yes; without a user, the run ships `Degraded:`.
  - `ledger-format.md` specifies the `### Permitted numbers` entry shape and `ledgerfmt.py check`
    warns (`W12`) on a figure the number gate does not permit.
- **Fixes from an independent pre-release review:**
  - `master.py build` copies only real §2 fact lines: `Permitted:` / `Ceiling:` annotations,
    `interview only` entries, `Still NOT confirmed` sentences and rejected-claim tables never
    reach the master's summary or bullets, under `### Identity` as in role sections; an indented
    sub-bullet is never merged into a fact. Build's JSON lists what it left out (`dropped`).
  - The hand-off is read only from job-scan's exact one-line shape, from a file the model writes
    with the Write tool (`handoff.py parse --args-file`, ship.py `--handoff-file`), never from a
    heredoc: `job_key=` or `link_cmd=` inside a pasted ad is ad text, and the link command must be
    exactly the `python3 "<jobscan.py>" link-prep ...` job-scan writes, run without a shell.
  - `master.py text` ends with the `sha12:` of the page it shows, so an edited master is approved
    by the digest of the edited page; M01 no longer prints the new digest.
  - `fetchad.py` keeps an escaped `&lt;template&gt;` in a JSON-LD description as text instead of
    dropping the rest of the ad, and a Greenhouse or JSON-LD answer with a field of the wrong type
    is left out or exit 3, never a traceback.
  - `W12` now warns exactly about figures the number gate does not permit, instead of calling
    lines it reads in full "permits nothing".
- **Fixes from a second independent review:**
  - `master.py build` matches annotation markers only where annotations sit: a key such as
    `Permitted:`, `Ceiling:`, `Provenance (who, when):` or `Scope (2026):` directly followed by
    its colon (also in `_emphasis_`, and with a dash under a bullet), a sentence starting
    `Still NOT confirmed`, a `(not confirmed)` tag or a trailing `: not confirmed`. A real fact
    holding the words (`retries unconfirmed bank transfers`, `Rejected 40% of vendor proposals
    after review: ...`, `Note-taking SDK: ...`) stays on the page; `### Identity` lines such as
    `Summary:` or `Headline:` are summary facts; a heading marked `interview-only` or
    `not confirmed` is left out; a bullet wrapped without an indent is kept whole. Build prints
    every §2 line and heading it left off as one `LEFT OFF THE PAGE:` list, and Setup shows it to
    the user beside the page.
  - ship.py: a `--handoff-file` it cannot read no longer stops the ship; it prints
    `Linked: none (...)`. SKILL.md keeps one `<T>` per run, so Phase 6 reads the `args.txt`
    Phase 0 wrote.
  - `W12` counts a word value as its digits (`` `seven` (*a team of 7 engineers*) `` is fine), as
    the number gate does.
  - `fetchad.py` unescapes a JSON-LD description when its escaped tags outnumber its raw ones, so
    a stray raw `<` (`latency < 50ms`) no longer turns an escaped ad into one unreadable line.
