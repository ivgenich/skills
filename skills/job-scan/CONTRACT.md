# job-scan: interfaces between the scripts

The binding interfaces of `scripts/`. Behaviour a user sees is in `SKILL.md`, the configuration in
`docs/CONFIG.md`, the run steps' details in `references/`. Version tags in code comments (`v1.12`,
`v1.14`, …) name the change that introduced a rule; this file describes the current state.

## Runtime

- Python 3.9 standard library only. No package installs, no network except the public job-board
  APIs read by `feeds.py`.
- Config and state directories: `jsconf.config_dir()` / `jsconf.state_dir()` (`JOBSCAN_CONFIG_DIR`,
  `JOBSCAN_STATE_DIR`, XDG defaults). `jobscan.py --config-dir/--state-dir` set the same variables
  for one call. There is no fallback to `config.example/`.
- Every `jobscan.py` subcommand prints one JSON object (or array) and is idempotent. Errors are
  `{"error": "..."}` with exit code 1; a missing config is `{"error": "no config: ..."}`.
- The digest recipient is `jsconf.recipient()`: profile.json `recipient`, one address, never the
  sample profile's own and never when the config directory is `config.example/`. "" means no
  digest may be sent; `run-start` refuses to start and the guard denies `send_message`. Replacing
  a usable recipient (1.0.1) is written only after the user re-types the new address at the
  controlling terminal (`jsconf.terminal_answer`: stdin a tty and `/dev/tty` open; never stdin, an
  argument or the environment); without one it is refused. `setup-apply --confirm-recipient-change
  <new>` is the documented command, and the guard denies it to Claude in every session: only the
  user, in their own terminal, changes where the digest goes.
- The tracker URL is a claude.ai Artifact URL (`jsconf.is_tracker_url`:
  `https://claude.ai/artifact/<id>` or `https://claude.ai/code/artifact/<id>`): `set-tracker`
  stores no other, `tracker_url()` returns no other, and the guard treats no other as the tracker.

## Modules

| Module | Owns |
|---|---|
| `jsconf.py` | where config and state live; the recipient rule; the tracker URL rule; the post-run fence's folder and hours; the CLI directory flags |
| `feeds.py` | board API fetchers: `load_watchlist`, `fetch_board`, `fetch_all`, `html_to_text`; never raises on network or parse errors (failures come back in `health`) |
| `alerts.py` | Gmail parsing: `gmail_queries`, `parse_gmail_thread`, `parse_linkedin_alert`, `classify`, `parse_status`, `parse_application` |
| `textnorm.py` | `load_config`, `norm_company`, `company_match_key`, `norm_title`, filters, `location_tier`, the search region (`region`, `region_status`), `job_key_for`, `safe_text`, canonical links |
| `reqparse.py` | requirement lines of a job ad (`parse_requirements`) |
| `scoring.py` | ledger sections, labels to `fit0`, the strict-check audit (`audit_items`, `capability_verdict`), final fit and bucket |
| `store.py` | SQLite schema and migrations, ingest, closing and archiving, applications, exports |
| `render.py` | digest text and tracker documents |
| `ops.py` | missed runs, follow-up lines, board suggestions |
| `jsetup.py` | guided setup, CV import, the approval-gated ledger save, the tailor hand-off (`Setup subcommands` below) |
| `ledgerfmt.py` | the shared ledger format check, stage and save (byte-identical in cv-tailor; `references/ledger-format.md`) |
| `cvtext.py` | the shared CV text extractor (byte-identical in cv-tailor) |
| `jobscan.py` | the CLI the skill calls |
| `guard.py` | the PreToolUse / PostToolUse / PostToolUseFailure hook |
| `run.sh` | the optional macOS scheduler wrapper |

## Posting: what every source yields and `ingest` accepts

```
{"source", "source_key", "company", "title", "location", "workplace": "onsite|hybrid|remote|unknown",
 "url", "posted_at": ISO or null, "description": text or "", "li_job_id": digits or null,
 "apply_url": null, "extra": {}}
```

| `source` | `source_key` | Written by |
|---|---|---|
| `greenhouse`, `lever`, `ashby`, `workable`, `comeet`, `workday`, `smartrecruiters` | `gh:`, `lv:`, `ab:`, `wk:`, `cm:`, `wd:`, `sr:` + board and job ids | `collect-ats` (code) |
| `linkedin_alert` | `li:<job id>` | `ingest-capture` (code, from alert mail) |
| `board_email`, `recruiter_email` | `mail:<msg_id>:<n>` | Claude (R5) through `ingest --file <in_dir>/<name>.json` |

Company-board postings carry `extra.region`: `in`, `out` or `unknown` against locations.json
`region`; `collect-ats` drops `out`. Location tiers are `core`, `edge`, `remote_local` (remote in
the region), `unknown`, `out`.

`ingest` accepts a JSON array of postings, or an object with `postings` (or `jobs`). Unknown
sources are refused. `extra.date_source` is one of `published`, `card_age`, `alert_email`,
`mail_date`. URLs never keep a query string; LinkedIn URLs are rebuilt from `li_job_id`.

## Jobs, keys and applications

- `job_key = sha16(norm_company | norm_title)`; postings of the same job from several sources fold
  into one job. A hidden or agency company never merges automatically.
- `app_key = sha16(company_norm | role_norm)`. Applications come only from mail sent to the user
  (and `applied_seed.json`); status moves forward only (applied → viewed → interviewing →
  rejected or offer), and the user's tracker status wins.
- Companies compare through `company_match_key` (a leading `www.` and one web-domain ending
  dropped) and, for applications, a word-boundary prefix rule. Stored names and keys never change.

## Closing and archiving

- A board posting closes when `lifecycle.ats_miss_close` successful reads of its board lack it.
  A board read that is partial or failed closes nothing.
- A job no source listed for `lifecycle.archive_days` is archived.
- A job with no board posting and no application is archived once its date (posted, else first
  seen) is older than `lifecycle.alert_max_age_days` (0 = off).

## Scoring

```
fit0 = 100 * (role + stack * stack_match + level + domain * domain_match) / P - blocker * n_blockers
fit  = fit0 * (0.5 + 0.5 * share)      share = confirmed requirements / all audited requirements
```

`P` is the maximum of the positive terms. Caps: no ad 74, a failed hard gate 59, unverified 74.
Buckets: Strong ≥ 75, Look ≥ 60, Stretch ≥ 45, else below. Weights, caps and thresholds come from
profile.json; `references/rubric.md` explains each label.

The audit: `confirmed` needs a verbatim quote (≥ `limits.min_quote_chars`) from ledger §2 without
its negative statements; a requirement whose ad text names a `capability_bans` term is `absent`
unless the quote names another option from the same list of alternatives; §5 items are `open5`.

## Run lifecycle

1. `run-start --mode manual|scheduled [--lookback-days N] --session-id ID` writes `run.flag`
   (`{run_id, mode, started_at, expires_at, session_id}`) and `runs/<run_id>/gmail_queries.json`,
   and returns the run payload (`run_id`, `since`, `apps_since`, `gmail_queries`, `capture_dir`,
   `in_dir`, `recipient`, `tracker_url`, …) or `{"skip": true, "reason"}` (`in_dir: null`).
   `in_dir` = `runs/<run_id>/in/` (0700): the JSON payloads of `ingest`, `apply-labels` and
   `apply-verify` are written there with the Write tool and read with `--file` (v1.15; Claude
   Code refuses a Bash heredoc that holds braces and quotes; `--stdin` through a quoted heredoc
   stays accepted as the fallback). A `--file` inside `runs/*/in/` or `<config>/setup/in/` is
   deleted once read (`setup-apply`, `ledger-stage` too); `run-finish` and `run-fail` remove every
   `runs/*/in/`. A `--session-id` that is not a
   UUID is an error (the guard could not match it and would fence every session).
2. The run's working subcommands (`collect-ats`, `seen-messages`, `ingest-capture`, `ingest`,
   `ledger`, `tracker-pull`, `pending-labels`, `apply-labels`, `pending-verify`, `apply-verify`,
   `tracker-export`, `digest`) each extend `run.flag` to now + `run_ttl_min`. `status`,
   `applications` and `tailor-input` are also allowed during a run. `tailor-input` never returns a
   LinkedIn link: a job known only from LinkedIn is `{kind: "paste", value: null, note}`.
   `collect-ats` adds `network_hint` (one line naming the fix) when a board failed the HTTPS
   certificate check (`error: "ssl: certificate verify failed"`); `status` carries
   `https: {ok, fix}`.
3. `digest` writes `runs/<run_id>/digest_sha256.json`; the guard allows one `send_message` whose
   subject and body match it.
4. `run-finish --digest-sent 0|1 --tracker 0|1` writes `done/<date>.stamp`; `run-fail --error`
   writes `LAST_FAILURE`. `--digest-sent 0` also writes `LAST_FAILURE` ("digest not sent") and
   writes no stamp, in either mode, so a later scheduled slot that day still runs. Both remove `run.flag`; a scheduled run also writes `fence.json`.
   Both (1.0.1), in either mode, also write `postrun/<session>.json`
   (`{session_id, run_id, mode, ended_at, until}`, `until` = now + `jsconf.POSTRUN_HOURS` (12)) for
   every session the run held (the flag's and the run row's `session_id`, `guard/session`,
   `guard/member_*`) and return them as `post_run_fence: {sessions, until}` (null when none). A
   `run-start` that replaces a stale flag does the same for the abandoned run's sessions.
   `unfence` removes every `postrun/` entry (and the folder) and returns `{removed: [session ids]}`;
   it is the user's command, run in their own terminal: with any entry present it first asks at the
   controlling terminal (`jsconf.terminal_answer`) and goes on only when the answer is `unfence`;
   with no terminal (Claude's Bash) it is an error and removes nothing. With nothing fenced it asks
   nothing and returns `{removed: []}`.

Outside runs only: `pause`, `resume`, `set-tracker`, `link-prep`, `refilter`, `requeue-verify`,
`reaudit`, `suggest-boards`, `record-missed`, `unfence`, and every setup subcommand below. `pause --until`
refuses a date before today. `set-tracker --url` takes only a claude.ai Artifact URL.

## Setup subcommands (outside runs only)

None of these is in `guard.RUN_SUBCOMMANDS`, so the guard denies each of them during a live run
("not available during a run"); outside a run the guard leaves them alone, except in a session under the post-run fence (only `setup-show`, `ledger-lint` and `title-check` run there) for `setup-apply --confirm-recipient-change`, which it denies to Claude everywhere, and (round 2) for any jobscan.py command with shell expansion or operators. They write only inside the
config directory, except `tailor-prep`, which writes one ad file under the state directory. Every
write is atomic; files are mode 0600 and the folders `cv-source/`, `setup/` and a `cvs/` inside the
config directory are mode 0700 with a `.gitignore` holding `*`. None reads or writes
`config.example/` (they refuse it as the config directory).

| Command | Input | Output | Writes |
|---|---|---|---|
| `setup-show` | | `{config_dir, exists, files, is_example, recipient, tz, work_week, schedule_time, region, tiers, families, seniority, boards, capability_bans, ledger: {path, exists}, cv_dir, cv_source, draft: {path, sha12} or null, missing, tracker_url, in_dir}` (`in_dir` = `<config>/setup/in/`, where `setup-apply`'s JSON is written for `--file`; `setup-init` creates it, 0700); `missing` ⊆ `recipient, region, schedule, titles, mail, boards, ledger`, in that order | nothing |
| `setup-init` | | `{config_dir, created_dir, created, kept, not_written, missing}` | only missing `profile.json`, `watchlist.json`, `titles.json`, `applied_seed.json` (a neutral skeleton derived from `config.example/` at run time: recipient `""`, no name, no `tz`/`work_week`, `capability_bans: []`, no boards, no aliases), `setup/progress.json` whenever it is absent (groups an existing config already answers recorded as answered), the default `cvs/`. Never `locations.json`, never the ledger |
| `setup-apply --stdin` (or `--file`) | one JSON object, any subset of `recipient`, `name`, `region` (`{"preset": "united-states"\|"israel"}` or `{"preset": "custom", name, country_code, country_names, board_mail_domains}`), `cities` (`{core, edge, out}`), `tz`, `work_week`, `schedule_time`, `families`, `seniority`, `add_title_patterns`, `exclude_sender_domains`, `watchlist_add`, `capability_bans`, `cv_dir`; any other key is an error | `{changed, saved, echo, notes, missing, config}` (`config` = `status`'s `config` check) | the changed config files (previous version kept as `<file>.bak`) and `setup/progress.json`. All values are validated before anything is written; the same answers again give `changed: []`. `recipient` is written only from a `recipient` key (one address, never the sample's, never a placeholder: `jsconf.placeholder_reason`); the Israel preset is `presets/israel/locations.json` plus `additions.json` merged as its `_doc` says (`jsetup.apply_preset`) and leaves an answered `tz`/`work_week` alone. Re-answering the region already saved keeps `locations.json` (an identical region writes nothing; the same region described differently keeps the commute tiers). Families and levels not chosen get 0 points; nothing is excluded. 1.0.1: a `recipient` that would replace a usable one is written only when the user types the new address again at the controlling terminal (`jsconf.terminal_answer`); with no terminal (Claude's Bash: stdin not a tty, no `/dev/tty`) it is an error naming the terminal command, and a different typed answer is an error too ("not confirmed"); nothing is written either way. A first answer (no usable recipient yet) and the same address again ask nothing. `--confirm-recipient-change <address>` confirms nothing by itself: alone it is the answer `{"recipient": <it>}`, with a payload it must name the same address; setup-apply takes no abbreviated flag. A change adds a `notes` line |
| `title-check --title T` (repeatable, ≤ 20) | | `{titles: [{title, normalized, family, level, function, reason, passes, role, role_points, level_points}]}` | nothing |
| `board-probe --company NAME` (repeatable, ≤ 20) | | `{companies: [{company, slugs, tried, found: [{ats, slug, jobs, in_region, title_hits}], errors: [{ats, slug, error}]}], network_hint?}`; `errors` = probes that never reached the board (network, certificates, http 429/5xx), never "no board" (`ops.slug_guesses` + `ops.probe`; network: the public Greenhouse, Lever, Ashby and Workable APIs) | nothing |
| `cv-import --path F` | a `.docx`, `.txt`, `.md` or `.pdf` (≤ 20 MB; `cvtext.extract`) | `{kind, needs_read, source, file_name, imported, text_path, sha256, chars, line_count, truncated, lines: [[n, text]] (≤ 2000), sources_line}`; a PDF: `{kind: "pdf", needs_read: true, source, text_path: null}` | `cv-source/source.<ext>`, `cv-source/cv.txt`, `cv-source/import.json` |
| `cv-import --stdin` | the CV text (a PDF's transcription, or pasted), raw or `{"text", "from": "pdf"\|"paste"}`, ≤ 200 KB | as above | `cv-source/cv.txt`, `cv-source/import.json` |
| `ledger-stage --stdin` (or `--file F`) | the drafted ledger as Markdown (or `{"ledger": ...}`) | `ledgerfmt.stage` output `{path, sha12, errors, warnings}` plus `{cv_checked, numbers: [{line, text, numbers, on_cv, user_confirmed}], ledger_path, ledger_exists}`; checked `--for both`, with F08 against `cv-source/cv.txt`, which is required: without it the command is an error and stages nothing (`ledger-save` refuses the same way) | `setup/ledger.draft.md` |
| `ledger-lint [--file F \| --draft] [--cv \| --no-cv]` | | `{path, exists, ok, sha12, errors, warnings, roles, bans, cv_checked, cv_text, numbers, capability_bans_not_in_section3}`; F08 checks every §2 number against `cv-source/cv.txt` whenever setup imported a CV (`--cv` requires it, `--no-cv` skips it; `numbers` as in `ledger-stage`, null when unchecked); default: the configured ledger (`scoring.ledger_path()`); a missing file is `ok: false` with code `F00` | nothing |
| `ledger-save --approve SHA12 [--replace]` | | `{saved, backup, sha12, ledger_path, sections, bans}`; refusals are errors starting `S01` (no staged draft), `S02` (the draft changed since it was staged), `S03` (a ledger exists and no `--replace`), `S04` (the draft has errors) | the ledger at `scoring.ledger_path()` (env `JOBSCAN_LEDGER`, else profile `ledger_path`, else `<config>/ledger.md`), 0600; with `--replace` the old file is first copied to `<ledger>.bak-YYYYmmddHHMMSS` |
| `tailor-prep --job-key K [--stdin]` | `--stdin`: the ad text the user pasted | `{job_key, company, title, kind: "url"\|"ad_file"\|"paste", source, route, ad_file, args, ledger_path, ledger_exists, master_exists, cv_dir, notes}` (`master_exists`: `$CV_TAILOR_MASTER`, else `<cv_dir>/source/*_Master.html`); route = the Greenhouse URL, else `ad=<ad_file>` (the stored or pasted ad), else a job link that is not LinkedIn and that cv-tailor will fetch (1.0.1, `jsetup.handoff_url_ok`, the same rule as cv-tailor's `fetchad.url_problem` and `handoff.py` route shape; `tailor-input` applies it too): `https://` only, no port written, a DNS host name (labels of letters, digits and inner `-`, ending in a 2–63 letter TLD; never `localhost`, `.local`, `.localhost`, `.internal`, `.intranet`, `.lan`, `.home.arpa`, `.arpa`, `.corp`, `.home` or an IP literal), no user name, at most 2048 characters, and only `A-Z a-z 0-9 . _ ~ % + , = : @ / -` in the path: a link with http, a port, a local or IP host, a query, a fragment, a quote, `$`, a backquote, `;`, `|`, `&`, `<`, `>`, `\`, a bracket, whitespace or a non-ASCII character is never handed on, and the job is `kind: "paste"` with a note; `args` = `<route> ledger=<abs> cvs=<abs> job_key=<K> link_cmd=<shell-quoted command>` (a ledger or cvs path with a space or any character outside that set is left out); `link_cmd` (also a key of its own) = `python3 "<abs jobscan.py>" link-prep --job-key <K> [--config-dir "<abs>"] [--state-dir "<abs>"] --cv`, the dirs only when this call was given them, and none when a path holds `$`, a backquote, `\`, `"`, `!` or a control character. **Never a linkedin.com URL**: a LinkedIn-only job is `kind: "paste"`. An unknown key is an error that names the cloud case | `<state>/tailor/<K>.txt` (the job's title, company and location, then the ad), or, when that path holds a space or a shell character, `<K>.txt` in a new `tempfile.mkdtemp` folder (random name, 0700; 1.0.1: never a fixed name in a shared temp folder) |

The approval gate is advisory: `ledger-save` proves only that the saved bytes are the staged
bytes. SKILL.md requires the skill to show the whole draft and wait for an explicit approval
typed after it.

### Hand-off to cv-tailor

`/job-scan tailor <K>` runs `tailor-prep`, then the Skill `cv-tailor:cv-tailor` (or `cv-tailor`,
whichever the session lists) with `args`. cv-tailor reads `ad=` as data, writes the PDF under
`cvs`, and its reply's first line is `Shipped: <abs pdf path>` (or `Degraded: ...`). Given `job_key=`
and `link_cmd=`, cv-tailor itself runs `link_cmd` with the shipped PDF's basename appended as the
last argument after a successful ship (never after `Degraded:` or `SHIP FAIL`) and reports
`Linked: <K>`. job-scan's TAILOR step 6 then verifies with `link-prep --job-key K --show`, or runs
`link-prep --job-key K --cv <basename>` itself when there is no `Linked:` line. Both skills resolve the ledger and the CV folder in
the same order (`references/ledger-format.md`, "Where the ledger lives").

## Guard

While `run.flag` exists the guard is a fail-closed allowlist for the run's session (the session
named in the flag, else the first one seen, plus sessions whose `run-start` returned the run id):

- Bash: only `python3 "<skill>/scripts/jobscan.py" <run subcommand>` (or `/usr/bin/python3`),
  one command, no shell metacharacters, an optional quoted heredoc as stdin; no `--dir`,
  `--run-id`, `--file`, `--config-dir` or `--state-dir` (except `tracker-pull --dir
  "<run>/pull"`, and one `--file "<run>/in/<name>.json"` on `ingest`, `apply-labels`,
  `apply-verify`; normalised absolute path, real path inside `in/`, no symlink).
- Write (v1.15): only `file_path` + `content`, the file `<name>.json` (`[A-Za-z0-9][A-Za-z0-9_-]{0,63}`)
  directly inside `<run>/in/`, content ≤ 2,000,000 characters.
- Gmail `search_threads` only with a query from `gmail_queries.json`, exactly; `get_thread`;
  `send_message` once, to the recipient, with the digest's subject and body.
- ArtifactData on the tracker URL only; Read; ToolSearch. Everything else is denied, browser tools
  included.
- PostToolUse saves Gmail results to `runs/<run>/capture/` with LinkedIn tokens scrubbed.
- A deny is the documented `hookSpecificOutput` JSON with exit 0; any exception denies.
- After a scheduled run ends, `fence.json` denies every tool call of that session.
- Post-run fence (1.0.1): while `postrun/<session>.json` is live (its `until`, never past its
  mtime + 12 h; an unreadable entry lasts until the latter), a session no live run holds is denied:
  every Gmail tool but `search_threads`, `get_thread`, `get_message`, `list_labels`,
  `list_drafts`, `get_draft`; ArtifactData other than `get`/`list`/`query`; Artifact `publish` and
  `delete`; ArtifactComments; WebFetch; Write, Edit, MultiEdit, NotebookEdit; any Bash command
  naming `postrun`; and any Bash command naming `jobscan`/`jsetup` that is not
  `python3 "<skill>/scripts/jobscan.py" <run subcommand | setup-show | ledger-lint | title-check>`
  in the run form above. Other tools and other Bash commands are left to Claude Code's
  permissions. The deny names `unfence`. A session that a new live run holds follows the run's
  rules instead. Lapsed entries are deleted by the guard, and `postrun/` once empty.
- User-only commands (1.0.1): a Bash command holding `--confirm-recip`, or naming jobscan.py /
  jsetup.py and holding `confirm-recip`, or naming `unfence` together with `jobscan`/`jsetup`, is
  denied in every session the guard sees, with or without a run. Each test runs on the command as
  typed, without quotes and backslashes, and without shell expansions (`${...}`, `$(...)`,
  backquotes, `$'...'`, `$NAME`). This is the message; the control is the terminal answer
  `setup-apply` and `unfence` require (above), which no flag gives.
- Shell metacharacters (1.0.1 round 2), every session the guard sees: a Bash command naming
  `jobscan.py` or `jsetup.py` (as typed, or once quotes and expansions are dropped) is denied unless
  its first line, before an optional trailing quoted heredoc (`<<'D'`, `<<"D"`, `<<-'D'`), holds
  outside quotes only letters, digits, space, tab and `_ - . , / : = @ + ~`, inside `"..."` no
  `$`, backquote, `\` or `!`, inside `'...'` anything printable, with balanced quotes; and nothing
  but the heredoc body follows (no second line without a heredoc, nothing after its terminator).
  Limits: the check is textual, so `bash -c '...'`, `eval`, a glob in the script name or a
  pseudo-terminal driver can get around it and the terminal answer; none of those is pre-approved
  by the skill, so Claude Code's own permission prompt is the boundary there, as it is for a direct
  edit of `profile.json`.
  So `$`, backquotes, `\`, `!`, `|`, `<`, `>`, `;`, `&`, `*`, `?`, `{`, `}`, a newline and `$'...'`
  are refused, while every form SKILL.md documents (the JSON and text heredocs included) passes.
- Registered three ways: the scheduler's `--settings`, the skill's frontmatter `hooks:` and the
  plugin's `hooks/hooks.json` (v1.15, `guard.py --plugin-hook`). The plugin hook covers sessions
  the frontmatter hooks miss (a `claude --resume`d run session): it never binds a session, acts
  only for the run's bound session and members, and leaves the every-session fail-closed cases
  (unreadable `run.flag`, a `fence.json` naming no session) to the other two. Until a session is
  shown to be the run's, any error allows the call silently (exit 0, no output); `hooks.json`
  starts python only when `STATE` holds `run.flag`, `fence.json` or a `postrun/` folder. In that
  mode the post-run fence applies only to a session whose own `postrun/` entry exists.

## Tracker documents

Run docs (collection `runs`, written only by `tracker-export`, never updated):
`{run_id, seq, created_at, baseline, schedule: {tz, work_days, time}, jobs: [JobRow], closed:
[job_key], health, counts}`. Status docs (collection `status`, written only by the page):
`{status, note, ad, ad_at, updated_at}`. `references/tracker.md` has the row fields and the views.
