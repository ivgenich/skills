# Changelog

## 1.0.1 — 2026-11-30

Security release. Upgrade recommended for everyone.

- **The guard no longer switches off when a run ends.** Mail and job-ad text a run read stays in
  the session's context after `run-finish` or `run-fail`, and until now a manual run left the
  session with the skill's pre-approved tools and no guard. Every run end, manual or scheduled
  (and a stale run a new `run-start` replaces), now writes a post-run fence for each session the
  run held (`STATE/postrun/<session>.json`). For 12 hours the guard denies those sessions Gmail
  sends and other Gmail writes, ArtifactData writes, Artifact publish and delete, ArtifactComments,
  WebFetch, Write and Edit, and every `jobscan.py` subcommand except the run's own and a few
  read-only ones (so no `setup-apply`, `set-tracker`, `pause`, `resume`, `link-prep`). The deny
  says how to go on: a new Claude Code session, or `jobscan.py unfence` typed in the user's own
  terminal, which asks them to type `unfence` at the prompt (no terminal, no lifting). The
  plugin hook's pre-check also starts the guard while `postrun/` exists; the guard deletes lapsed
  entries and the folder. Cloud state commits leave `postrun/` out.
- **`send_message` is no longer pre-approved by the skill.** A manual run's digest send now asks
  the user first; scheduled runs keep it in their own settings (`run.sh`, `docs/cloud.md`), and the
  guard's recipient and digest-hash checks are unchanged.
- **The digest recipient cannot be changed by Claude.** Once a usable recipient is set,
  `setup-apply` writes a different one only after the user types the new address again at an
  interactive terminal: it reads the answer from the controlling terminal (`/dev/tty`, with stdin a
  terminal), never from stdin, an argument or the environment. Claude Code's Bash has no terminal,
  so the skill's pre-approved commands cannot confirm it, and no command-line flag confirms
  anything. This is not a sandbox: a command that drives a pseudo-terminal, or a direct edit of
  `profile.json`, could still change it, but neither is pre-approved by the skill, so Claude Code
  asks you before it runs. The documented command is
  `jobscan.py setup-apply --confirm-recipient-change <the new address>`, run by the user; the guard
  also denies it to Claude in every session, run or not. SKILL.md tells Claude to ask and hand over
  the command. The first recipient answer needs no confirmation, and scheduled and cloud runs never
  change it. `setup-apply` accepts no abbreviated flags.
- **Fewer shell tricks around `jobscan.py`.** In every session the guard sees, a Bash command that names
  `jobscan.py` or `jsetup.py` may not hold shell expansion or operators (`$`, backquotes, `\`, `!`,
  `|`, `<`, `>`, `;`, `&`, globs, braces, a newline, `$'...'`), apart from one trailing quoted
  heredoc. Earlier 1.0.1 builds checked the recipient and unfence commands only as text, so
  `--confirm-recip${X}ient-change` or `unf${X}ence` slipped past outside a run. The documented forms,
  the JSON heredoc fallback (`--stdin <<'JSON'`) and the text heredocs included, pass unchanged.
  The check reads the command as text, so wrappers such as `bash -c '...'` or a glob in the script
  name can hide it; those are not pre-approved either, so Claude Code asks before running them.
- **`set-tracker` accepts only a claude.ai Artifact URL** (`https://claude.ai/artifact/<id>` or
  `https://claude.ai/code/artifact/<id>`), and the guard and `tracker_url()` ignore any other URL.
- **`vendor_skill.sh` strips credentials** (user, password or token, query and fragment) from the
  source remote URL before it writes `VENDORED.txt`.
- **`tailor-prep` uses a private temporary folder.** When the state path has a space, the ad file
  goes to a new `mkdtemp` folder (random name, mode 0700) instead of a fixed name in the shared
  temp folder.
- **No job link with shell characters is handed to cv-tailor.** `tailor-prep` and `tailor-input`
  hand on a stored job link only when it holds plain URL characters (no quotes, `$`, backquotes,
  `;`, `|`, `&`, `<`, `>`, backslashes, brackets, whitespace or non-ASCII) and is one cv-tailor
  fetches: https, no port, a public DNS host name (never `localhost`, `.local` and similar, or an IP
  address), the same rule as cv-tailor's own. Otherwise the job is `kind: "paste"` with a note, and
  the user pastes the ad, instead of cv-tailor refusing the whole hand-off. Ledger and CV folder paths with such
  characters are left out of the hand-off arguments.
- **Board responses are bounded.** A gzip or deflate response may not inflate past 40 MB (the cap
  on an uncompressed one), and redirects are followed only to https and public addresses (never
  loopback, private or link-local).
- **CV import is hardened** (`scripts/cvtext.py`, shared byte for byte with cv-tailor). A DOCX part
  holding a DTD (`<!DOCTYPE` or `<!ENTITY`, checked on the decoded text the XML parser gets) is
  refused, as is a part that is not UTF-8. Size caps: at most 1000 zip members, 20 MB per member and
  50 MB in all uncompressed, no large member unpacking more than 100 times its packed size, 5 MB per
  Word XML part, and 200 KB for a .txt or .md CV.
- SETUP now runs the baseline scan as its last step, since a run fences the session afterwards.

## 1.0.0 — 2026-11-29

First public release, generalised from an earlier private version of the skill.

- **Sources:** public JSON board APIs for Greenhouse, Lever (including the EU host), Ashby,
  Workable, Comeet, Workday and SmartRecruiters, read by code with a per-host pause and a cap on
  ad requests; LinkedIn job-alert emails, job-board alert emails, recruiter mail and application
  status mail, read through the claude.ai Gmail connector with fixed, code-generated queries.
- **LinkedIn only through alert emails.** The skill opens no browser and never fetches or searches
  linkedin.com; links are rebuilt from the job id without tracking parameters. A LinkedIn-only job
  closes on status mail, after `lifecycle.archive_days` without a mention, or once older than
  `lifecycle.alert_max_age_days`.
- **Honest scoring:** title and location filters in code; Claude labels and strictly checks the
  top jobs; code accepts `confirmed` only with a verbatim quote from ledger section 2, applies
  `capability_bans` (with the alternatives exception), caps jobs with no ad or no check at 74 and
  a missing must-have at 59. Weights, caps and thresholds come from `profile.json`.
- **Region as configuration:** `locations.json` `region` sets the country codes, place markers and
  patterns, state codes, the Workday facet, the SmartRecruiters country and the local job-board
  mail senders; postings from other countries are dropped at collection. The sample profile
  searches from Austin, Texas; `config.example/presets/israel/` is a Tel Aviv search.
- **A region is required.** `locations.json` must have a `region` that gives at least one of
  `countries`, `markers`, `patterns` or `state_codes`; without one `run-start` refuses to start and
  `status` reports `no config: ... no search region`, instead of reading every place as abroad.
- **State code or country code:** a country code from the board decides first. A state code that
  is only a state code puts a place in the region whatever the town is called (`Dublin, OH`). A
  suffix that is both a state code and the code of a country `abroad_markers` names (`, IL`,
  `, CA`, `, IN`) is decided by the city: a tier city is in, a place listed abroad is out, any
  other town is kept as `unknown`.
- **Workday boards with no region jobs:** a board whose region facet worked on an earlier read,
  and whose facet now has no value in the region, is an empty success, so its region jobs close
  normally. Without a stored facet it still fails with `no region facet` and closes nothing.
- **A digest that was not sent is a failure:** `run-finish --digest-sent 0` writes `LAST_FAILURE`
  and leaves no done stamp, scheduled or manual, so the day's scheduled run still goes ahead and
  the next digest reports the miss.
- **HTTPS certificate failures are named:** a Python with no CA certificates (a python.org macOS
  install before "Install Certificates.command") fails every board with
  `ssl: certificate verify failed`; `collect-ats` adds a `network_hint`, the digest's Sources line
  gives one line naming the fix, `status` reports `https: {ok, fix}`, and `board-probe` lists such
  companies under `errors` instead of reporting no board.
- **Recruiter search terms are configuration:** profile.json `mail.recruiter_terms` (default
  `position`, `role`, `opportunity`, `hiring`, `recruiter`) sets the words the recruiters query
  looks for.
- **Status warnings:** `jobscan.py status` adds `config.warnings`, non-fatal notes for keys a run
  does without (no `region` block, no `work_week`, no `mail.exclude_sender_domains`, no
  `mail.recruiter_terms`), so a config from an older version shows what it is missing while it
  still runs.
- **Israel preset additions:** `config.example/presets/israel/additions.json` carries the rest of
  the Tel Aviv preset (time zone, Sunday-Thursday work week, Hebrew recruiter terms, company-name
  trailing words, Hebrew "company not disclosed" names, local recruiting agencies);
  `docs/CONFIG.md` shows how to merge it.
- **Guided setup:** `/job-scan setup` asks one group of questions per message (recipient, region
  and commute, schedule, target titles and seniority, the employer's mail domain, company boards,
  the fact ledger) and writes the config through new subcommands: `setup-show`, `setup-init`,
  `setup-apply`, `title-check` and `board-probe` (`scripts/jsetup.py`). A re-run asks only what is
  missing; re-applying the same answers changes nothing; every write is atomic with a `.bak`. The
  recipient is only ever an address the user typed, and placeholder addresses (`example.com`,
  `example.org`, `example.net`, `domain.com`, template names such as `name@`) are refused by setup
  and never used by a run. Re-answering the saved region keeps the commute cities. The Israel preset (`locations.json` plus
  `additions.json`) is applied in one answer. Title families and levels left out score lower; they
  are not excluded.
- **Fact ledger from a CV, saved only on approval:** `cv-import` copies a DOCX, TXT, Markdown or
  PDF CV into `<config>/cv-source/` (mode 0600, git-ignored) and extracts its text (a PDF is read
  by Claude and its text sent back); the draft follows the shared `references/ledger-from-cv.md`
  rules; `ledger-stage` checks it with the shared `scripts/ledgerfmt.py` (every section-2 number
  against the imported CV text, which it requires) and prints its sha12; `ledger-save --approve <sha12>` writes it only when
  the hash matches the staged draft, never over an existing ledger without `--replace` (which keeps
  a timestamped backup); `ledger-lint` checks any ledger against `references/ledger-format.md`.
  The skill shows the whole draft and saves only after an approval typed after it.
- **Hand-off to cv-tailor:** `/job-scan tailor <job_key>` runs `tailor-prep` (a Greenhouse URL, the
  stored or pasted ad as a file, or another job link; never a LinkedIn URL), invokes
  `cv-tailor:cv-tailor` or `cv-tailor` with explicit `ledger=` and `cvs=` paths plus `job_key=` and
  `link_cmd=` (the exact `link-prep` command): cv-tailor links the PDF it shipped itself and reports
  `Linked: <job_key>`, and job-scan's last step checks it (`link-prep --show`) or links it when
  cv-tailor did not. Without cv-tailor it prints the
  install commands. Both skills find the ledger and the CV folder in the same order;
  `tailor-prep` also reports `master_exists` (cv-tailor builds the master CV page on its first run
  when there is none). `tailor-input` never returns a LinkedIn link either.
- **New subcommands stay outside runs:** none of the setup, ledger or tailor subcommands is a run
  subcommand, so the guard denies them during a run. `run-start` accepts only a UUID
  `--session-id` (the id the guard can match), and `pause --until` refuses a past date.
- **Generic configuration:** no user data in the skill folder. Config in `JOBSCAN_CONFIG_DIR`
  (default `~/.config/job-scan`), state in `JOBSCAN_STATE_DIR` (default
  `~/.local/state/job-scan`), `--config-dir` / `--state-dir` flags for single calls outside a run.
  `config.example/` is a fictional sample profile; a run refuses it and its sample address.
- **One email, one recipient:** the run guard allows a single `send_message` per run, to the
  profile's `recipient`, with exactly the subject and body the digest step produced (hash check).
  No recipient, no email.
- **Run guard** (`scripts/guard.py`): during a run only the run's subcommands, its own Gmail
  queries and the tracker Artifact are allowed; path flags, browser tools, web fetches, Skill,
  Agent, Edit and Write (except the run's own payload files) are denied; a finished scheduled
  session is fenced. The hook locates the skill folder for plugin, personal-skill and vendored
  installs, and fails closed when it cannot. The plugin also ships it as `hooks/hooks.json`, so a
  resumed run session stays guarded; that copy never binds a session and is a no-op outside runs:
  a POSIX `sh` pre-check starts python only when the state folder holds `run.flag` or `fence.json`
  (and exits 0 when `guard.py` or `python3` is missing), and any error before a session is shown to
  be the run's allows the call silently.
- **JSON payloads travel as files:** Claude Code refuses a Bash heredoc holding braces and quotes
  (denied outright in the scheduler's `dontAsk` mode), so `ingest`, `apply-labels`,
  `apply-verify` and `setup-apply` read JSON the Write tool put in `in_dir` (`runs/<run>/in/`,
  `<config>/setup/in/`) with `--file`. The guard allows Write and `--file` only directly inside the
  live run's `in/`; the scheduler, cloud settings and the skill grant Write only to those folders
  (the skill's rules are anchored to the default `~/.local/state/job-scan` and `~/.config/job-scan`;
  a custom folder gets a permission prompt). `jobscan.py` deletes a payload file in `in/` as soon as
  it has read it, and `run-finish`/`run-fail` remove every `runs/*/in/`, so only the scrubbed copy
  in `extract/` stays.
  The quoted heredoc on `--stdin` stays accepted as the fallback when a session's permissions refuse
  that Write (e.g. a scheduler settings file written before this route).
- **Ledger re-checks:** `ledger-lint` checks every §2 number against the CV setup imported, when
  there is one (`--no-cv` skips it).
- **No bytecode in the skill folder:** `jobscan.py`, `guard.py` and the test harness never write
  `__pycache__` next to the scripts.
- **Tracker page:** a private claude.ai Artifact with owner-only database rules. Runs write
  `runs/`, only the page writes `status/`, so a run never overwrites your marks. Views include
  Already sent, built from application mail sent to you; your sent mail is never read.
- **Scheduling:** cloud scheduled task guide (`docs/cloud.md`) with `scripts/cloud/state_sync.py`
  (rebuilds the database from a committed text dump, verifies and pushes it back) and
  `scripts/cloud/vendor_skill.sh`; a macOS LaunchAgent template in `contrib/macos/`.
- Modes: run, `recent 7|14|30`, `setup`, `setup ledger`, `status`, `pause until`, `resume`,
  `tailor`, `link`, `reaudit`, `recheck`, `suggest-boards`.
- Plugin packaging, standard-library Python with pytest and unittest suites, plugin evals
  (triggering, staying off for CV tailoring and interview prep, no email without a real
  recipient, no LinkedIn fetches, no invented recipient during setup, no ledger saved without an
  approval after the draft is shown, the install hint when cv-tailor is missing), CI on Python 3.10 and 3.13 plus `claude plugin validate`
  (the scripts also run on macOS's Python 3.9).
