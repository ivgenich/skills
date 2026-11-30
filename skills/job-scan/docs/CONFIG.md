# Configuration reference

job-scan keeps no user data in the skill folder. It reads a **config directory** (your profile)
and writes a **state directory** (its database and run folders). Both are plain files, so a
scheduled cloud run can check them out of a private data repository and commit the state back.

## Where the files are

| What | Environment variable | CLI flag (jobscan.py) | Default |
|---|---|---|---|
| Config directory | `JOBSCAN_CONFIG_DIR` | `--config-dir PATH` | `$XDG_CONFIG_HOME/job-scan`, else `~/.config/job-scan` |
| State directory | `JOBSCAN_STATE_DIR` | `--state-dir PATH` | `$XDG_STATE_HOME/job-scan`, else `~/.local/state/job-scan` |
| Fact ledger (override) | `JOBSCAN_LEDGER` | | `profile.json` `ledger_path` |
| Tailored CVs folder (override) | `JOBSCAN_CVS` | | `profile.json` `cv_dir` |

- The CLI flags may appear anywhere on a `jobscan.py` command line and win over the environment
  for that call. Relative paths resolve against the current directory. The run guard refuses both
  flags during a live run, so a scheduled run always uses the environment.
- The guard hook reads the same two environment variables, so set them where Claude Code itself
  runs (the `env` block of the settings file the scheduled session uses, or the shell that starts
  `claude`), not only in one Bash call.
- Relative paths **inside** `profile.json` (`ledger_path`, `cv_dir`) resolve against the config
  directory.
- `jobscan.py status` reports `config: {dir, ok, error, warnings}`: whether a run could start from
  the config directory (profile, watchlist, titles, locations with a search region, a usable
  recipient, the ledger). It reads only. `warnings` lists keys a run does without, using a default
  in their place; they never make `ok` false. Today they are a `locations.json` with no `region`
  block (the legacy format, read as Israel), and a profile.json with no `work_week` (Mon-Fri is
  used), no `mail.exclude_sender_domains` (only the default is excluded) or no
  `mail.recruiter_terms` (the default words are used). An empty list means none apply.
- There is no fallback to `config.example/`. A missing config file stops with
  `missing config file ...` (`/job-scan setup` creates the files), and `run-start` refuses to
  start without a usable `recipient`.

### Set up a new profile

Run **`/job-scan setup`** in Claude Code. It asks one group of questions per message and saves
each answer as it goes, through `jobscan.py` subcommands (`CONTRACT.md`, "Setup subcommands"):

1. the digest recipient: only an address you type, never one taken from your account or your CV;
2. the search region (the United States sample, the Israel preset, or a custom country) and your
   commute cities;
3. time zone, work week and run time;
4. target titles (`title-check` shows how each is classified) and seniority. The families and
   levels you leave out score lower; they are not excluded;
5. your employer's mail domain, kept out of the recruiter search;
6. company boards (`board-probe` guesses public Greenhouse, Lever, Ashby and Workable boards from
   a company name; only the ones you pick are added);
7. your fact ledger, drafted from your CV (below) and saved only after you approve the exact text.

A re-run asks only what is still missing (`jobscan.py setup-show` lists it). `setup ledger` runs
only the ledger step.

By hand instead (the same files, edited yourself):

```bash
mkdir -p ~/.config/job-scan
cp -R config.example/. ~/.config/job-scan/
$EDITOR ~/.config/job-scan/profile.json      # recipient, tz, work_week, scoring, bans
$EDITOR ~/.config/job-scan/watchlist.json    # the company boards to poll
cp /path/to/your/ledger.md ~/.config/job-scan/ledger.md
```

The sample is a fictional candidate: replace every value, including the ledger and the
`capability_bans`.

Other environment variables (rarely needed):

| Variable | Read by | Meaning |
|---|---|---|
| `JOBSCAN_DOC_BYTES` | `tracker-export` | Size cap of one tracker document (default `limits.doc_bytes`, 200000) |
| `JOBSCAN_PYTHON` | `scripts/run.sh` | The python3 the macOS wrapper uses (default: `python3` on `PATH`, else `/usr/bin/python3`) |
| `CLAUDE_BIN` | `scripts/run.sh` | The claude binary the macOS wrapper uses. Default: the first executable of `~/.local/bin/claude`, `~/.claude/local/claude`, `/opt/homebrew/bin/claude`, `/usr/local/bin/claude`, then `claude` on `PATH` |
| `JOBSCAN_NOW` | `store.py` | Tests only: a fixed "now" (ISO time) |
| `JOBSCAN_RUNSH_LIB` | `scripts/run.sh` | Tests only: source run.sh without running it |

The cloud runner's own variables are in `docs/cloud.md`.

## Config directory layout

| File | Required | What it holds |
|---|---|---|
| `profile.json` | yes | Recipient, time zone, work week, sources, scoring weights, thresholds, caps, capability bans, limits, lifecycle |
| `watchlist.json` | yes (may list no boards) | Company job boards to poll |
| `titles.json` | yes | Title families, levels, functions, exclusions, company name rules |
| `locations.json` | yes | City tiers (core / edge / out) and workplace markers |
| `applied_seed.json` | no | Companies applied to before job-scan started |
| `ledger.md` (or `ledger_path`) | yes, for scoring | Your fact ledger: the only basis for "confirmed" |
| `cvs/` (or `cv_dir`) | no | Tailored CV files that `link-prep --cv` may point a job at (cv-tailor writes its PDFs here). Setup creates the default `cvs/` with mode 0700 and a `.gitignore` holding `*` |
| `cv-source/` | no | Written by `cv-import`: a copy of your CV (`source.<ext>`), its text (`cv.txt`) and `import.json`. Mode 0700, files 0600, a `.gitignore` holding `*`, so a data repository never commits it. Delete it whenever you like; setup only needs it while drafting the ledger |
| `setup/` | no | Written by setup: `progress.json` (which question groups are answered) and `ledger.draft.md` (the last staged ledger draft). Same modes and `.gitignore` as `cv-source/` |
| `*.bak`, `ledger.md.bak-<time>` | no | The previous version of a file setup rewrote, and a ledger replaced with `ledger-save --replace` |

## State directory layout

Written by job-scan only; safe to commit to a **private** repository between runs.

| Path | What |
|---|---|
| `state.db` | SQLite: postings, jobs, applications, processed Gmail message ids, health, runs |
| `runs/<run_id>/` | One run's captures, extracts, guard markers and exports (captures are deleted once parsed) |
| `jd/` | Stored job-ad texts |
| `logs/`, `done/` | Logs and per-day done stamps |
| `run.flag`, `fence.json` | Present only while a run is live (the guard reads them) |
| `postrun/` | One `<session>.json` per session a finished run held: the guard keeps that session off mail, file writes, publishing and job-scan's settings for 12 hours after the run. The guard deletes lapsed entries; `jobscan.py unfence`, typed in your terminal (it asks you to type `unfence`), removes them all |
| `tracker_url` | Written by `set-tracker` (a claude.ai Artifact URL only) |
| `LAST_FAILURE`, `MISSED` | The last failed or missed scheduled run. `LAST_FAILURE` is also written when a run ends with `run-finish --digest-sent 0` (the digest email did not go out); a scheduled run then leaves no done stamp in `done/`, so a later slot the same day runs again and the next digest reports the miss |

## profile.json

| Key | Type | Default | Meaning |
|---|---|---|---|
| `version` | int | `2` | Schema version |
| `name` | string | | Display name only; never sent anywhere |
| `recipient` | string (one email) | none: **required** | Where the one daily digest goes. The guard allows `send_message` to this address only. A run refuses to start when it is unset, still the sample's `dana@example.com`, or a placeholder: an address at `example.com`, `example.org`, `example.net` (or a subdomain), `domain.com`, `yourdomain.com`, `mydomain.com` or `yourcompany.com`, or a template name such as `name@`, `you@`, `your.name@` or `first.last@`. Setup refuses the same addresses. Once a usable recipient is set, setup changes it only with `setup-apply --confirm-recipient-change <new address>`, which you type in your own terminal and which asks you to type the new address again there (Claude's commands have no terminal to answer from, and the guard refuses it from Claude); editing this file by hand works as before |
| `tz` | IANA zone | `"UTC"` | Local calendar days, digest dates, Gmail `after:` dates |
| `work_week` | list of `mon`..`sun` | `["mon","tue","wed","thu","fri"]` | Working days. Its first day is the weekly-summary day (applications waiting on mail, board candidates). The tracker page's "no scan since" notice and `scripts/run.sh` (macOS) skip the other days; set your cloud task's cron weekdays to match |
| `schedule_time` | `"HH:MM"` | `"07:30"` | Local time of the scheduled run, shown in the digest's `Missed:` line and used by the tracker page's "no scan since" notice. `scripts/run.sh` (macOS) starts no run before it or from 14:00 |
| `ledger_path` | path | `"ledger.md"` | Fact ledger (see below) |
| `cv_dir` | path | `"cvs"` | Folder searched by `link-prep --cv <file name>` |
| `tracker_url` | claude.ai Artifact URL or null | `null` | Tracker Artifact URL (`https://claude.ai/artifact/<id>` or `https://claude.ai/code/artifact/<id>`; any other is ignored), if not set with `set-tracker` |
| `sources.ats` | bool | `true` | Poll the watchlist boards (`collect-ats`) |
| `sources.linkedin_alerts` | bool | `true` | Read LinkedIn job-alert emails |
| `sources.board_email` | bool | `true` | Read job-board alert emails |
| `sources.recruiter_email` | bool | `true` | Read recruiter emails |
| `sources.status_email` | bool | `true` | Read application status mail (confirmations, interviews, rejections) |
| `mail.exclude_sender_domains` | list of domains | `["medium.com"]` | Never pulled in by the recruiter and interview queries. Put your own employer's domain here |
| `mail.recruiter_terms` | list of words or phrases | `["position", "role", "opportunity", "hiring", "recruiter"]` | The recruiters query keeps mail that contains any one of them. A phrase with a space is searched as a quoted phrase. Add the titles you are approached for (`"team lead"`) and, for mail in another language, its words; the Israel preset's `additions.json` adds Hebrew ones. Setting the key replaces the default list, so repeat the default words you want to keep |
| `http.user_agent` | string | `job-scan/1.0 (reads public job-board APIs; polite, rate-limited)` | User-Agent for board API requests. Keep it free of personal contact details |
| `http.host_gap_s` | number | `1.0` (min 0.5, max 30) | Seconds between two requests to the same host |
| `weights.role` | map TL/EM/AI/ARCH/IC/OTHER to points | 40/40/40/30/20/0 | Points for the role family |
| `weights.stack` | number | `25` | Points times `stack_match` (0-1) |
| `weights.level` | map level to points | director/manager/lead 15, principal/staff 12, senior 8 | Points for seniority |
| `weights.domain` | number | `10` | Points times `domain_match` (0-1) |
| `weights.blocker` | number | `15` | Points subtracted per blocker |
| `family_role` | map title family to role | `tl`->TL, `em`->EM, `ai_lead`->AI, `architect`->ARCH, `senior_ic`->IC | Role used when labels omit it |
| `thresholds.strong` / `look` / `stretch` | number | 75 / 60 / 45 | Bucket cut-offs on the final fit |
| `caps.no_jd` | number | `74` | A job without an ad is never above this (never Strong) |
| `caps.hard_gate` | number | `59` | A missing must-have requirement caps the fit here |
| `caps.unverified` | number | `74` | Cap until the strict check has run |
| `capability_bans` | list of strings | `[]` | Capabilities you do **not** have. A requirement naming one is `absent` in code, whatever the model claims (unless the ad offers an alternative you have) |
| `limits.labels` | int | `40` | Jobs `pending-labels` hands out per call |
| `limits.backlog_labels` | int | `30` | Backlog jobs labelled per run |
| `limits.verify` | int | `10` | Jobs strictly checked per call |
| `limits.digest_lines` | int | `25` | Line budget of the digest |
| `limits.strong` / `limits.look` | int | 8 / 5 | Jobs listed per bucket in the digest |
| `limits.jd_excerpt` | int | `1500` | Ad characters shown to the labeller |
| `limits.doc_bytes` | int | `200000` | Max bytes of one tracker export document |
| `limits.requirements_per_job` | int | `30` | Requirements checked per job |
| `limits.description_chars` | int | `20000` | Stored ad length cap |
| `limits.min_quote_chars` | int | `12` | Shortest ledger quote accepted as evidence |
| `limits.sent_change_lines` / `limits.sent_recent_lines` | int | 4 / 6 | Lines in the digest's ALREADY SENT section |
| `lifecycle.ats_miss_close` | int | `2` | Successful board fetches a posting must be missing from before it closes |
| `lifecycle.archive_days` | int | `30` | A job with no board posting is archived after this many days without any alert or mail mentioning it |
| `lifecycle.alert_max_age_days` | int | `21` | A job with no board posting (LinkedIn alert, board or recruiter mail) is archived once it is older than this, counted from its posting date, else from the day it was first seen. Jobs your inbox shows you applied to never age out. `0` turns the rule off |
| `lifecycle.baseline_days` | int | `14` | How far back the first run reads mail |
| `lifecycle.run_ttl_min` | int | `45` | Minutes before a run flag expires |
| `lifecycle.since_overlap_days` | int | `1` | Days of overlap between runs' mail windows |
| `lifecycle.apps_backfill_days` / `apps_backfill_runs` | int | 90 / 2 | Application-history backfill on the first runs |

### How a job closes

job-scan never opens LinkedIn or a company's own careers page. A job closes through one of:

1. **Board closure**: a job with a watchlist board posting closes when that board stops listing it
   in `lifecycle.ats_miss_close` successful fetches in a row.
2. **Unseen**: a job with no board posting is archived after `lifecycle.archive_days` days without
   a new alert or email mentioning it.
3. **Age-out**: a job with no board posting is archived when it is older than
   `lifecycle.alert_max_age_days`.
4. **Your status**: rejected, offer or skipped on the tracker, or a rejection email for the
   application, settles it.

## watchlist.json

```json
{"boards": [
  {"company": "Examplecorp", "ats": "greenhouse", "slug": "examplecorp", "uid": null, "token": null,
   "eu": false, "domain": "example.com", "verified": null, "note": ""}
], "unsupported": [{"company": "Hooli", "ats_seen": "custom", "note": "why it cannot be read"}]}
```

| `ats` | Public JSON endpoint | `slug` | Also needs |
|---|---|---|---|
| `greenhouse` | `boards-api.greenhouse.io/v1/boards/<slug>/jobs` | board token | |
| `lever` | `api.lever.co/v0/postings/<slug>` (`api.eu.lever.co` when `eu` is true) | site name | |
| `ashby` | `api.ashbyhq.com/posting-api/job-board/<slug>` | board name | |
| `workable` | `apply.workable.com/api/v1/widget/accounts/<slug>` | account | |
| `comeet` | `www.comeet.co/careers-api/2.0/company/<uid>/positions` | company slug | `uid`, `token` from the company's public careers page |
| `workday` | `<tenant>.<wdN>.myworkdayjobs.com/wday/cxs/...` | `<tenant>/<wdN>/<site>` | |
| `smartrecruiters` | `api.smartrecruiters.com/v1/companies/<slug>/postings` | company identifier | |

`unsupported` lists companies you follow whose board job-scan cannot read; `suggest-boards` never
proposes them. The sample's entries are placeholders for fictional companies.

## titles.json

Regexes matched against the normalised title (lower case, Hebrew gender forms folded). Keys:
`title_rewrites` (pairs applied first), `exclude` (reason + patterns: product, sales, ... roles never
pass), `families` (tl, em, ai_lead, architect, senior_ic, in order; first match wins),
`engineering_signal`, `levels`, `functions`, `lead_only_functions` (functions that pass only at a
lead level), `lead_levels`, and `company`:

| `company` key | Meaning |
|---|---|
| `legal_suffixes`, `trailing_words` | Stripped when matching company names ("Ltd", a country word such as "USA") |
| `aliases` | Spelling -> canonical name, so "Globex Corporation" and "Globex" are one company |
| `hidden`, `hidden_contains` | Names that mean "company not disclosed" |
| `agencies`, `agency_contains` | Recruiting agencies: their posts never count as the employer |
| `no_board` | Job aggregators and outsourcing houses that `suggest-boards` never proposes (they list other employers' roles) |

## locations.json

Where you are looking. Two parts: the **region** (the country or countries the search covers) and
the **tiers** (places inside it, ranked by commute).

### `region`

Required. A `locations.json` must have a `region` block that gives at least one of `countries`,
`markers`, `patterns` or `state_codes`; without one, `run-start` refuses to start and `jobscan.py
status` reports `config.ok: false` with a `no config: ... no search region` error. (Without a
region every posting with a country code, and every place but a tier city, would read as abroad.)

```json
"region": {
  "name": "United States",
  "countries": ["US", "USA", "United States", "United States of America"],
  "markers": ["united states", "usa", "us", "u.s."],
  "patterns": [],
  "state_codes": ["AL", "AK", "...", "WY"],
  "board_mail_domains": ["dice.com", "builtin.com"]
}
```

| Key | Meaning |
|---|---|
| `name` | The region's name. It stands in as the place of a Workday posting the region facet vouches for but whose list entry names no site ("2 Locations") |
| `countries` | Country codes and names (ISO 3166 alpha-2 first). A posting whose board gives one of them as its country is in the region; a posting with any other country code is out |
| `markers` | Words that put a location text in the region ("Remote, US") |
| `patterns` | Regular expressions (case-insensitive) that do the same; use them for spellings the markers cannot list, or a script (the Israel preset matches Hebrew letters) |
| `state_codes` | `", TX"` after a place puts it in the region (matched case-sensitively). A code that is also the country code of a country your `abroad_markers` name (`IL` Illinois or Israel when `"israel"` is listed, `CA` California or Canada, `IN` Indiana or India) is decided by the place before it; see below |
| `smartrecruiters_country` | Optional. The `country=` SmartRecruiters is asked for; default: the first two-letter code in `countries`. `""` asks for every country (the page cap still applies) |
| `board_mail_domains` | Your local job boards. Their alert mail is read by the `board_alerts` query and kept out of the recruiters query. Empty: no `board_alerts` query. (builtin.com, startup.jobs, indeed.com and glassdoor.com always count as job boards when classifying mail) |

The region decides, in code:

- **Company boards** (`collect-ats`): a posting is `in` when a country code matches, or its location
  text matches a marker, a pattern, a state code or any tier city; `out` when it names any other
  place; `unknown` when it says only "Remote", "Hybrid", "Multiple locations" and the like.
  `out` postings are dropped at collection; `in` and `unknown` are kept (`extra.region`).
- **State code or country code?** A country code the board gives decides first: a posting with
  any country code outside the region is `out`, whatever its text says. Without one, a state code
  that is only a state code puts the posting in the region whatever the town is called
  (`Dublin, OH`, `Paris, TX`). A suffix that is both one of your state codes and the code of a
  country your `abroad_markers` name is decided by the city: a tier city before it is `in`, a
  place listed in `abroad_markers` is `out` (`Toronto, CA` with `"canada"` and `"toronto"`
  listed), and any other town is `unknown`, kept and flagged. A local town that shares its name
  with a foreign marker (`Dublin, CA`) needs a tier entry to count as `in`.
- **Workday**: the board is listed through the country facet value (else the place-facet values)
  that read as in the region. No such value: the board fails with `no region facet`, so nothing
  closes. The one exception is a board whose region facet worked on an earlier read: when that
  facet is still offered but no longer has a value in the region (Workday lists only values that
  have jobs), the board is an empty success, and its region jobs close through
  `lifecycle.ats_miss_close` as usual. A board reads at most 60 pages of 20 jobs (1,200 jobs in
  the region); a bigger list fails the board with `too many pages` on every run instead of being
  read in part (a part-read would close the jobs it did not reach). For a very large employer,
  point the slug at a narrower career site of the same tenant if it has one, or remove the board
  and rely on alert mail for that company.
- **SmartRecruiters**: the list is asked for `country=<smartrecruiters_country>`.
- **Mail**: `board_mail_domains`, above.
- **Tiers**: a remote job in the region is `remote_local`; a text naming only a place abroad
  (`abroad_markers`, `abroad_state_codes`) is `out`.

### Tiers and markers

`core`, `edge` and `out` lists of `{"city", "aliases", "region"?}`, all inside the region. A job in
a `core` or `edge` city passes; `out` (in the country but too far) is filtered. Aliases match
case-folded with word boundaries (Hebrew aliases also behind a one or two letter prefix). A named
city beats an entry marked `"region": true`; a bare country name is unknown (passes, flagged).
`remote_markers`, `hybrid_markers` and `onsite_markers` decide the workplace; `abroad_markers` and
`abroad_state_codes` name places outside the region.

### The sample and the Israel preset

The sample (`config.example/locations.json`) is a search from Austin, Texas: United States region,
Austin-area core, Houston and the coasts `out`. `config.example/presets/israel/` is a second
complete example, a search from Tel Aviv, in two files:

- `locations.json`: copy it over your `locations.json`.
- `additions.json`: the rest of the preset, to merge into your other files:
  - `profile` keys replace the same keys of profile.json: `tz` (`"Asia/Jerusalem"`) and
    `work_week` (Sunday-Thursday);
  - `profile_mail` keys replace the same keys of profile.json `mail`: `recruiter_terms`, the
    default words plus Hebrew ones;
  - `titles_company_replace` lists replace the same titles.json `company` lists: `trailing_words`;
  - `titles_company_append` lists are added to the end of the same titles.json `company` lists:
    Hebrew `hidden` and `hidden_contains` names and the local recruiting `agencies` and
    `agency_contains`.

  `/job-scan setup` applies both files when you choose the Israel preset (it keeps a time zone
  and work week you already answered). By hand, from the skill folder:

  ```bash
  python3 - ~/.config/job-scan <<'PY'
  import json, os, sys
  d = sys.argv[1]
  add = json.load(open("config.example/presets/israel/additions.json", encoding="utf-8"))
  def rw(name, fn):
      p = os.path.join(d, name)
      data = json.load(open(p, encoding="utf-8"))
      fn(data)
      with open(p, "w", encoding="utf-8") as fh:
          json.dump(data, fh, ensure_ascii=False, indent=2)
          fh.write("\n")
  def profile(p):
      p.update(add["profile"])
      p.setdefault("mail", {}).update(add["profile_mail"])
  def titles(t):
      c = t.setdefault("company", {})
      c.update(add["titles_company_replace"])
      for k, v in add["titles_company_append"].items():
          c[k] = list(c.get(k) or []) + [x for x in v if x not in (c.get(k) or [])]
  rw("profile.json", profile)
  rw("titles.json", titles)
  PY
  ```

The tests run the same fixtures under both and check that each keeps its own country's postings.

A `locations.json` from before `region` (with `israel_markers` and `us_state_codes`) still loads
as an Israel search, but without the place patterns or board domains: add a `region` block.

## applied_seed.json (optional)

```json
{"companies": [{"company": "Pied Piper", "status": "applied", "role": "Backend Team Lead"}]}
```

Status is one of `applied`, `viewed`, `interviewing`, `rejected`, `offer`. A new job at a listed
company is flagged `applied_before`, never hidden.

## The fact ledger

One Markdown file that job-scan and cv-tailor share. The format, the full section list and the
checker are in [`references/ledger-format.md`](../references/ledger-format.md);
`jobscan.py ledger-lint` runs that check on your ledger.

**Where it is.** Both skills use the first of: a path given for one call (cv-tailor's `--ledger`,
or the `ledger=<abs path>` token job-scan passes when it hands a job over), `JOBSCAN_LEDGER`,
`profile.json` `ledger_path` (relative to the config directory), `<config>/ledger.md`. Tailored
CVs go to the first of: a `cvs=<abs path>` token, `JOBSCAN_CVS`, `profile.json` `cv_dir`
(relative to the config directory), `<config>/cvs`.

**What job-scan reads.** Three sections:

- `## 2. ...`: confirmed facts. A requirement is `confirmed` only with a verbatim quote from this
  section. Rows of a `| Rejected | Why |` table, the "Banned until it actually runs" column of a
  permitted/banned table, and sentences starting "Still NOT confirmed" are never quotable.
- `## 3. Prohibitions ...`: things never to claim (bold terms in table first cells). An empty §3
  holds the line `*(No prohibitions recorded yet.)*`.
- `## 5. ...`: open questions; a requirement that touches one is `open5`, never `confirmed`.

**Drafted from your CV.** `/job-scan setup` (or `setup ledger`) imports your CV with `cv-import`
(DOCX, TXT, Markdown; a PDF is read by Claude and its text saved the same way) into
`cv-source/`, drafts §1, §2, §3 and §5 by the rules in `references/ledger-from-cv.md` (§2 only
from what the CV prints, numbers exactly as printed, vague items as §5 questions, §3 empty unless
you confirm bans), and stages the draft with `ledger-stage`, which checks every §2 number against
the CV text. Claude then shows you the **whole** draft and saves it with
`ledger-save --approve <sha12>` only after you approve it in a message sent after seeing it. An
approval given in advance does not count. An existing ledger is never overwritten without
`--replace`, which setup passes only when you say to replace it, and which keeps a timestamped
backup. Code cannot see your approval: the hash only proves that the saved text is exactly the
draft that was staged; the asking is in the skill's instructions.

`config.example/ledger.md` is a small fictional example of the format.
