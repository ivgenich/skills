# Tracker

A private claude.ai artifact (`page/tracker.html`) backed by that artifact's `db` store. A run
writes only `runs/`; only the page writes `status/`. So a run can never overwrite the user's edits.

## Publish (SETUP step 2)

```json
{"db": {"rules": [{"path": "runs",   "read": "owner", "write": "owner"},
                  {"path": "status", "read": "owner", "write": "owner"}]},
 "user": {}}
```

Only the artifact's owner meets `owner`; to anyone else both collections read as empty, and a
write is refused. Republishing to the same URL keeps the data. The URL is stored in
`STATE/tracker_url` by `JS set-tracker --url`, and it is the only artifact the guard lets a run
touch. It must be the Artifact's own `https://claude.ai/artifact/<id>` or
`https://claude.ai/code/artifact/<id>` URL: `set-tracker` refuses any other, and the guard treats
no other URL as the tracker.

**After the page file changes** (outside a run; the guard denies Artifact mid-run): publish
`page/tracker.html` again with `url` = the URL in `STATE/tracker_url`, and leave out `icon` and
`capabilities` so the stored ones carry forward. The data stays. Until then the old page shows
the new rows with its old views.

## `runs/<doc_id>`: written by a run, never updated

`{run_id, seq: int, created_at, baseline: bool, schedule: {tz, work_days, time}, jobs: [JobRow], closed: [job_key], health: {src: {ok, count, streak, note}}, counts}`

JobRow: `{job_key, title, title_orig, company, location, city, tier, workplace, fit, bucket: strong|look|stretch|below, match, gap, why, links: [{source, url}], first_seen, posted_at, applied_before: bool, pipeline: null|applied|viewed|interviewing|rejected|offer, flags: [backlog, agency, repost, no_jd, unknown_location, recent, sent, closed], sent_at, app_status, evidence_short}`

- `links[].source` is the posting's source; the page names each link with `SOURCE_LABELS`
  (v1.14 adds `workday` → "Workday ↗" and `smartrecruiters` → "SmartRecruiters ↗"); a source
  missing from the map shows its raw name.
- `recent` (v1.2): posted within a lookback run's window; such rows leave the backlog.
- `sent` (v1.3): the user's inbox shows the user applied. `sent_at` is the first sent date, `app_status` one
  of applied, viewed, interviewing, rejected, offer, and `evidence_short` a short line such as
  `LinkedIn Easy Apply · 12 Mar` (the page also accepts a list of strings or `{kind, date}`).
  `closed` rides along on a sent job whose posting closed; the page treats it like a `closed`
  entry, and the row stays in Already sent.
- **Application rows:** an application that matches no scanned job is exported as its own row
  with `job_key = "app_" + app_key`, the role as title (or `(role not stated)`), the company,
  and no fit (`fit: null`, `bucket: null`). When it is matched to a job later, the page drops
  the `app_` row if its key is in a doc's `closed` list or a job row carries the same `app_key`,
  since the job row now holds the application.
- **v1.13 fields** (absent on older rows; the page renders without them): `checked` (the strict
  check ran), `has_ad` (an ad is stored; when absent the `no_jd` flag decides), `prep: {cv, urls}`
  (a CV file's basename and claude.ai prep pages), and on applications `last_mail_at`,
  `days_since_mail`, `interview_mails`.

A large run is split into docs of at most 200,000 bytes that share `run_id` and `seq` (the store
caps a document at 256 KiB and an artifact at 25,000 documents). Because docs are never updated, a set
needs no `if_version`.

## `status/<job_key>`: written only by the page

`{status?: new|shortlist|applied|interviewing|rejected|offer|skipped, note, updated_at, ad?, ad_at?}`

Clicking the current status again writes `new`, which clears the user's choice. A run reads these
through `list → out_dir → tracker-pull` and stores them as `status_manual`. Application rows take
statuses too (`status/app_<key>`), so the user can skip or update an application by hand.

**Pasted ad (v1.13).** A job row without an ad has a "Paste job ad" box. Saving writes `ad` (the user's
text, trimmed, ≤20,000 chars) and `ad_at` on the row's own `status/<job_key>` doc, keeping the user's
status and note; a doc may hold an ad and no status. Status clicks carry a pending `ad` along
until the row's `has_ad` is true. `tracker-pull` (R7) cleans it like any ad (URL queries and
tokens scrubbed), stores it through `store._store_jd` (labelled again, then strict-checked) when
it is 200+ chars and longer than the stored ad, and records its hash in meta `pasted_ads`, so the
same paste is read once. Its result has `ads: {stored: [job_key], unchanged, too_short,
kept_longer, unknown}`. No new collection and no capability change.

## Fold (page logic)

1. Sort `runs` docs by `seq`, then by doc id.
2. For each doc, every job sets `rows[job_key]` (a later row wins and reopens a closed job);
   every key in `closed` marks that row closed.
3. Effective status: the user's manual status, when it is anything but `new`; otherwise the mail's
   status (`app_status`, else `pipeline`); an application with neither counts as applied;
   anything else is new.
4. The newest run (highest `seq`) gives the "Last scan" time, the source-health chips and the
   stale check.

## Views

| View | Holds |
|---|---|
| New | effective status new, not closed, not below; fresh jobs first, the baseline backlog behind a toggle |
| Shortlist | the user's shortlist, not closed (even for an application the user shortlisted) |
| Already sent | every application: rows flagged `sent`, `app_` rows, and any job the user marked applied, interviewing, offer or rejected. Rejected ones stay, so the user sees everything the user sent; closed postings stay too |
| Archive | skipped (the user's Skip beats the mail, even for an application), closed ("Posting closed"), or fit under 45 ("Below threshold") |

New, Shortlist and Archive sort strong, then look, then stretch; within a bucket, checked jobs
(`checked: true`) first, then by fit. Already sent sorts by sent date, newest first.

Archive hides the jobs the user marked Not relevant by default (`hideIrrelevant`, kept in localStorage
as `jobtracker.hideIrrelevant`); its toolbar button "Show not relevant (N)" shows them and "Hide
not relevant" hides them again. While hidden they are left out of the Archive tab's count too.

**Role filter and sort (v1.6).**
- Above the list, one-choice chips filter every view by `role_group`, with counts for the current view: All roles · Team & tech lead · Manager · Developer · Architect · Other.
- A Sort control offers Best fit, Newest posted and Recently found; Already sent also offers Date sent, which is its default.
- Both choices are kept in localStorage, the sort per view.
- A row sent before rows carried `role_group` is typed from its title, using the same words as `store._ROLE_WORDS`.
- A role found only in the hidden backlog says so and offers the backlog.
- A short status line, not the whole list, is announced to screen readers.
- Any row flagged `merged` is hidden.

Each application, in whatever view, shows a status chip (Applied, Viewed, Interviewing,
Rejected, Offer: the user's own status when the user set one, else the mail's), `Sent 12 Mar` (or "Marked by
you" when only the user's button says so) and the evidence line. An `app_` row shows a dash instead of a
fit score and has no "Copy tailor command" button. Every other row's "Copy tailor command" button
(its tooltip says so) copies `/job-scan tailor <job_key>`, which hands that job's ad to cv-tailor on
the user's computer and links the finished PDF back to the row. The plain `/job-scan` name works
for the plugin install (Claude Code accepts a plugin skill's own name when nothing else has it)
and for a personal copy, which takes the name first when both are installed; when another skill
holds the name, the user types `/job-scan:job-scan tailor <job_key>`. cv-tailor also needs a
master CV page: when there is none, the first tailor run builds it from the ledger and asks the
user to approve it before tailoring (`/cv-tailor setup` does the same up front). "Applied before" (an earlier application at
the same company) shows only on rows that are not applications themselves. The Already sent
toolbar counts applications by stage.

Every row may also carry "Recent" (flag `recent`), "Posted 3d ago" (when `posted_at` is set)
and "Found 5 h ago" (`first_seen`).

v1.13: "No job ad" shows when `has_ad` is false (or, on an older row, flag `no_jd`). A job row
with `prep` shows "Prep", the CV's basename as plain text and "Prep page ↗" links (https on
claude.ai only, at most 6). An application shows "No mail since · N d" (`days_since_mail`, else
days since `last_mail_at`) and "N interview mails"; never "no reply" or "rejected" from silence.

## Stale banner

Shown when the newest run is more than 26 h old **and** a work-day slot half an hour after the
scheduled time (two hours' grace) has passed since it. The page takes the time zone, work days and
scheduled time from the newest run doc's `schedule` (`{tz, work_days, time}`, from profile.json),
and shows every date in that time zone; a day off never raises it.

## In a run (R7, R10)

R7, after the ledger and before labelling: `list status` (out_dir `RUN_DIR/pull`, files land in
`pull/status/<job_key>.json`) → `tracker-pull --dir RUN_DIR/pull`, so the user's marks and pasted ads
are in before R8 labels and checks. R10, only when that list succeeded: `tracker-export` → one
`set` per doc with its `file_path`. Without ArtifactData (a `claude -p` session) both are
skipped, the rows stay unexported, and the next run with ArtifactData sends them.

## Safety

The page renders every value with `textContent`, opens only `https:` links, in a new tab, and
stores nothing but ids, statuses, the user's notes and ads the user pastes (untrusted text, cleaned by the run
before it is stored). Job rows carry no email text, recruiter or
interviewer names, meeting links or tokens; `evidence_short` names the kind of mail and its date
only. Label lookups use prototype-free maps, so a stray value such as `constructor` is ignored.
Tests: `tests/test_guard.py` (`TrackerPage`, including a full render in node against a fake DOM)
and `tests/test_v113_mail.py` (`TestTrackerPage`: v1.13 fields, the paste box's writes).
