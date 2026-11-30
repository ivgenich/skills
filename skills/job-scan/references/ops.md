# Ops

## Schedule

job-scan does not schedule itself. Two ways to run it unattended, never both at once (two
schedulers send two digests and write two diverging copies of the state):

- **Cloud scheduled task** (the supported way): `docs/cloud.md`. The config and state live in a
  private data repository; the task checks it out, runs `/job-scan scheduled` with
  `JOBSCAN_CONFIG_DIR` / `JOBSCAN_STATE_DIR` set, and commits the state back.
- **macOS LaunchAgent**: render `contrib/macos/job-scan.plist.template` (its README). The agent
  starts `scripts/run.sh run` at your scheduled time(s).

`run.sh run` reads `tz`, `work_week` and `schedule_time` from profile.json and checks, in order,
exiting 0 quietly on any "no". All five come before the lock, the network wait and claude, so a
second slot after a success does nothing:
1. a work day, from `schedule_time` to 13:59 in the profile's time zone (`--force` skips only this check)
2. no `done/<today>.stamp` (the profile's local date)
3. fewer than 3 attempts today (`logs/attempts-<date>`; every slot shares the cap)
4. no live run (`run.flag` younger than 45 min)
5. not paused (`jobscan.py status`)

Then it takes `STATE/run.lock`, keeps the Mac awake with `caffeinate -i`, waits up to 120 s of
wall-clock time for the network (the first wake it sees gets 30 s more, once, for Wi-Fi to
reconnect), re-checks the done stamp and `run.flag` (a manual run may have started or finished
meanwhile; then nothing launches and no attempt is counted), writes the session settings to
`STATE/claude-settings.json` (below), and from `STATE` starts
`claude --bg "/job-scan scheduled" --settings STATE/claude-settings.json`. It parses the id from
"backgrounded · <id>", polls every 20 s for up to 40 min for the done stamp or a fresh
`LAST_FAILURE`, saves `claude logs <id>`, then runs `claude stop` and `claude rm`. It makes one
retry per trigger, at most three attempts a day, and no new attempt from 14:00. After a timeout or
a launch failure it calls `run-fail` only for **this attempt's own** run: a `run.flag` whose mode
is `scheduled` and whose `started_at` is at or after the launch, or whose `session_id` starts with
the launched id. A concurrent manual run's flag is left alone (logged "left alone").

## Missed runs and notifications

A slot that ends with no run at all leaves no `LAST_FAILURE`, so `run.sh` records it in
`STATE/MISSED` `{date, reason, at}` through `jobscan.py record-missed --reason R` (outside a run;
the guard denies it mid-run; it writes nothing once today's done stamp exists):

| When | `reason` |
|---|---|
| no network by the deadline | `no network after 120 s` |
| `claude --bg` gave no session id, and no run of this attempt had started | `launch failed: no session id from claude --bg (rc N)` |
| a 40-minute timeout and no `run.flag` at all (a prompt, an auth problem: the session never ran `run-start`) | `the session timed out without starting a run (attempt N)` |
| a signal during an attempt that had not started a run | `launcher terminated before the run started` |

Nothing deletes the file; readers ignore an old one. `jobscan.py status` returns it as `missed`
only when it is newer than the last success. The digest adds
`Missed: <weekday> <time> — <reason>` just before `Sources:` when it is newer than the previous
digest that was sent.

When a slot gives up it posts a macOS notification through `osascript` (silent if that is
missing): once a day per reason, and always after the day's third failed attempt ("No digest
today …"). Keys already notified are in `logs/notified-<date>`.

`run.sh run --dry-run` evaluates the checks and prints the launch line without starting anything.
`run.sh status` prints today's attempts, the last outcome and the log tail.

## Lookback runs (`/job-scan recent 7|14|30`)

A manual run that answers "what was posted in the last week / two weeks / month", not only
"what is new since the last run". It starts with
`jobscan.py run-start --mode manual --lookback-days N --session-id <id>` (N 1–31; the skill
offers 7, 14 and 30) and then runs the normal steps. Code does the rest:

- `since` = local today − N, so Gmail's `after:` covers N days.
- Recent = passes the filters, open, and `posted_at` on or after the start of local day
  today − N. Recent jobs leave the backlog (flag `recent`) and are labelled first. A job with no
  known date is never recent.
- The digest is `Recent roles · last N days · S + L`: recent jobs by bucket and fit, each line
  ending with its age (`· 3d`), including jobs digested before, plus a count line and the
  `ALREADY SENT` section (applications sent in the last N days, newest first, at most 6 lines).
- The scheduled run never looks back: the guard denies `--lookback-days` while a scheduled run is
  live.

A lookback run fetches more mail: its `get_thread` cap is 240. Like any manual run it writes
today's done stamp, so a scheduled run later that day skips.

## Applications ("Already sent")

Code reads applications from mail sent to the user (LinkedIn application confirmations, ATS
confirmations, interview mail, rejections; `references/sources.md`), never from the sent folder.
The first two runs backfill 90 days (`apps_since`; kv `apps_backfill_done` marks it done after
the second), so expect a longer Gmail step and up to 240 threads. The user's own replies inside a
thread are skipped by code. Afterwards:

- `jobscan.py applications [--days N]` lists them (N 1–31 during a run; the guard checks it).
- The digest's `ALREADY SENT` section: changes since the last run (≤4 lines) and the count
  tracked; jobs already sent are never listed as new.
- The tracker's Already sent view shows each one with its sent date, stage and evidence.
- Follow-up: every sent row carries `last_mail_at` (the latest inbound mail date), `interview_mails`
  and `days_since_mail`. The wording is "No mail since · N d", never "no reply" or "rejected": the
  inbox cannot see calls or LinkedIn messages.
- On the first day of the work week the digest adds, just before `Sources:`,
  `Waiting on mail 14+ days: N · oldest: <Company> (<N> d)`: rows still at applied/viewed whose
  last mail is 14+ days old.

## Board suggestions (`/job-scan suggest-boards`)

`jobscan.py suggest-boards [--limit N] [--probe]` (N 1–100, default 20; maintenance, outside runs:
the guard denies it mid-run) lists companies with at least 2 open Strong/Look/Stretch jobs seen
only in LinkedIn alerts (no company-board posting) that no `watchlist.json` board covers (same
match key, or one name extending the other at a word boundary), that are not recruiting agencies
or `titles.json` `company.no_board` names, and that the watchlist does not list under
`unsupported`. `--probe` (network) tries the public Greenhouse, Lever, Ashby and Workable board
APIs for up to 3 slugs made from the company name alone (never from mail text or a link); a hit
reports `ats`, `slug`, `jobs`, `in_region` (postings kept by the region filter) and `title_hits`. Comeet, Workday and SmartRecruiters need
ids no name gives, so they are never guessed. Output is suggest-only: a board is added only when
the user says yes. On the first day of the work week the digest adds
`Board candidates: N — /job-scan suggest-boards` (database only).

## Scheduled-session settings

`run.sh` writes `STATE/claude-settings.json` before each launch; a cloud task uses the settings
`docs/cloud.md` gives. Both follow the same rules:

- `defaultMode: "dontAsk"`: anything not pre-approved is denied instead of prompting, so an
  unattended session can never stall on a dialog.
- `permissions.allow` lists exactly the run's tools (`Bash(python3 "<skill>/scripts/jobscan.py" *)`,
  the same form SKILL.md's allowed-tools and command lines use; Read, ToolSearch, Skill,
  ArtifactData, `Edit(/STATE/runs/*/in/*.json)` so the Write tool can create the run's JSON payload
  files (an `Edit` path rule is what grants Write a path), and the three Gmail tools; `send_message`
  must be here, since the skill's own `allowed-tools` no longer lists it (1.0.1)); `deny` blocks
  gcloud, bq and gsutil. The guard, not the allowlist, is the real fence. The skill's own
  `allowed-tools` grants that Write only for the default folders (`~/.local/state/job-scan`,
  `~/.config/job-scan`), so a hand-written or older settings file must carry the Edit rule for any
  other STATE (`JOBSCAN_STATE_DIR` or `XDG_STATE_HOME` set elsewhere): without it the dontAsk run's
  Write is denied, and so is the heredoc fallback on `--stdin`. The file `run.sh` writes before
  each launch always carries the rule.
- Hooks (PreToolUse, PostToolUse, PostToolUseFailure) match SKILL.md's. A scheduled run may
  register them twice, so every call is checked twice; the guard is idempotent per `tool_use_id`.
  Caps reserve a pending marker under a lock; a failed call releases it, a stale one lapses in
  15 min.
- `JOBSCAN_CONFIG_DIR` and `JOBSCAN_STATE_DIR` must be set where Claude Code runs, so the guard
  hook sees the same directories as `jobscan.py`.

## Files (STATE: dirs 700, files 600)

| Path | Holds |
|---|---|
| `state.db` | jobs, postings, applications, runs, events |
| `run.flag` | the live run `{run_id, mode, started_at, expires_at, session_id}`; arms the guard; each `jobscan.py` call extends it to now+45 min |
| `fence.json` | `{session_id, until}`, written when a scheduled run ends; that session gets no tool calls until `until` |
| `postrun/<session>.json` | `{session_id, run_id, mode, ended_at, until}`, written by `run-finish`/`run-fail` for every session the run held; until `until` (12 h) the guard keeps that session off mail, file writes, publishing and job-scan's settings. `unfence` (the user, in their own terminal; it asks them to type `unfence`) removes them |
| `tracker_url` | the tracker's claude.ai Artifact URL (`set-tracker`; else profile.json `tracker_url`; any other URL is ignored) |
| `LAST_FAILURE` | written by `run-fail`, and by `run-finish --digest-sent 0` ("digest not sent"); the next digest reports it until a digest goes out |
| `MISSED` | `{date, reason, at}`, a scheduled slot that ran nothing (see "Missed runs") |
| `done/<date>.stamp` | that day's run succeeded (a scheduled run that did not send its digest writes none, so a later slot retries) |
| `runs/<run_id>/` | `capture/` (Gmail, LinkedIn tokens scrubbed), `bodies/`, `in/` (the JSON payloads Claude writes for `--file`), `extract/` (their scrubbed copies), `tracker/`, `pull/`, `guard/` (binding, members, cap markers, `decisions.log`) |
| `logs/` | `run-<date>.log`, `session-<date>-<n>.log`, `attempts-<date>`, `scheduler.last`, `notified-<date>` (run.sh) |
| `claude-settings.json` | the session settings run.sh writes before a launch |

## Reading a failed run

1. `/job-scan status`: last run, last failure, a missed slot, the config check.
2. `logs/scheduler.last` (run.sh): done, failed, timeout, no-network, launch-failed, terminated or
   no-claude; `MISSED` holds the reason when a slot ran nothing.
3. `logs/run-<date>.log`: which check skipped the run, the `--bg` output, the poll result.
4. `logs/session-<date>-<n>.log`: the session's own last output.
5. `runs/<run_id>/guard/decisions.log`: every deny, as tool and reason (inputs are never logged).
6. `LAST_FAILURE`: the reason `run-fail` recorded.

Usual causes: the machine was off or asleep at the scheduled time; the Gmail connector was not
available to the session; no network; a guard deny the run could not route around; no config
(`no config:`).

## Switches

`/job-scan pause until YYYY-MM-DD` · `/job-scan resume` · `/job-scan recent 7|14|30`.
A manual session still guarded after a crashed run: `jobscan.py run-fail --error "aborted"`; the
guard also lapses 45 min after the last `jobscan.py` call. A fenced scheduled session just waits
for its scheduler to stop it.

## First unattended runs

- The session starts without a person present; the Gmail and ArtifactData tools are there;
  nothing prompts.
- If the session waits on a folder-trust prompt, trust STATE once (run `claude` there).
- A send to another address is denied (`decisions.log`), and so are a search of the sent mail
  (`in:sent`, `from:me`) and `run-start --lookback-days` in a scheduled run.

## After a page change

`page/tracker.html` lives in the skill; the published tracker is a copy. After the page file
changes, republish it to the tracker URL (Artifact tool, `url` set, no `icon` or `capabilities`:
the stored ones and all data carry forward). Do it outside a run; the guard denies Artifact
mid-run. `references/tracker.md` has the details.
