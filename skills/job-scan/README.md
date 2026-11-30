# job-scan

A Claude Code skill that runs your job search's daily chores. It reads company job boards through
their public APIs, plus the LinkedIn job-alert emails already in your inbox. It scores each new
role against a file of facts about you, quoting your own words as evidence, keeps a private
tracker page, and emails you one short digest.

```text
Daily digest · Mon 2 Mar · 1 + 2

Strong (1)
81 · Engineering Team Lead — Examplecorp · Austin, hybrid
   Match: team leadership; Spring Boot services; MySQL | Gap: Kafka | https://job-boards.greenhouse.io/examplecorp/jobs/1234567
Worth a look (2)
68 · Backend Tech Lead — Initech · Round Rock, onsite · https://jobs.lever.co/initech/0000-example
62 · Senior Software Architect — Globex · Cedar Park · https://jobs.ashbyhq.com/globex/abc
ALREADY SENT · 1 change since the last run
Hooli — Backend Team Lead · 24 Feb · interviewing
7 applications tracked in total.
Sources: 41/42 boards ok · failing: Umbrella (http 404) · LinkedIn alerts: 12 jobs from 5 emails
Tracker: https://claude.ai/artifact/<your tracker>
```

That digest was produced by the skill's own renderer (`scripts/render.py`) from fictional jobs.

The tracker page, where every scored role waits with its Match and Gap quotes, your own status
buttons and the **Copy tailor command** that hands a role to cv-tailor:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/tracker-dark.png">
  <img src="docs/images/tracker-light.png" alt="The job-scan tracker page: a list of scored roles, each with a fit score, Match and Gap lines, source links, status buttons and a Copy tailor command button" width="800">
</picture>

The screenshot is the skill's own `page/tracker.html` filled with fictional jobs for a fictional
candidate; every company in it is made up.

**What makes it different from a job-alert email:** every "confirmed" match has to be backed by
a verbatim quote from your own fact ledger, and code checks every quote. A job without an ad is
never rated Strong. A requirement naming a capability you have listed as missing is never counted
as met, unless the ad accepts an alternative your ledger shows. The scan tells you what you
actually match, not what keywords overlap.

## What it does

```text
                ┌─ public board APIs: Greenhouse, Lever, Ashby, Workable,
 scripts ───────┤  Comeet, Workday, SmartRecruiters   (code, polite, one pass per run)
                └────────────────────────────┐
 Gmail (claude.ai connector) ─ fixed queries ┤  LinkedIn alerts, job-board alerts,
                                             │  recruiter mail, application status mail
                                             ▼
                    state database: dedup, title + location filters, dates, closures
                                             │
                    Claude: labels each job (role, level, stack, domain, blockers)
                    Claude: strict check of the top jobs, one verdict per requirement
                                             │
                    code: re-checks every quote and ban, computes fit and bucket
                                             ▼
             tracker page (private claude.ai Artifact)   +   one digest email to you
```

One run, start to finish: `run-start` → collect boards → read mail → parse → extract jobs from
board and recruiter mail → read the ledger → pull your tracker marks → label → strict check →
export to the tracker → render and send the digest → `run-finish`. Every step is a `jobscan.py`
subcommand that prints JSON. While a run is live, a guard hook (`scripts/guard.py`) allows only
those subcommands, only the run's own Gmail queries, one email to the configured recipient with
exactly the digest text, and the tracker page. After the run, the same session stays fenced for 12
hours from sending mail, writing files, publishing and changing job-scan's settings, because the
mail and ads it read are still in its context.

## Sources

| Source | How it is read | Notes |
|---|---|---|
| Greenhouse, Lever, Ashby, Workable | Public JSON board APIs, by code | Board token or site name from `watchlist.json` |
| Comeet | Public careers API | Needs the company's `uid` and `token` from its public careers page |
| Workday | The tenant's public `cxs` JSON API | Lists the board through the facet values that match your region, then one request per ad |
| SmartRecruiters | Public postings API | Asks for your region's country (`smartrecruiters_country`), then one request per ad |
| LinkedIn | **Only the job-alert emails LinkedIn sends you**, read from Gmail | The skill never opens, fetches or searches linkedin.com. Links are rebuilt from the job id, without tracking parameters |
| Job-board alert emails | Gmail, then Claude extracts the explicitly offered roles | Your local boards' sender domains come from `region.board_mail_domains` in `locations.json` (the sample: dice.com, builtin.com) |
| Recruiter emails | Gmail, then Claude extracts the explicitly offered roles | Your own employer's domain belongs in `mail.exclude_sender_domains` |
| Application status mail | Gmail, by code | Confirmations, interviews and rejections sent **to** you build the "Already sent" list. Your sent mail is never read |

Board requests carry a plain User-Agent with no personal details and wait
`http.host_gap_s` seconds (default 1) between calls to one host. A posting is closed only after it
is missing from two successful fetches of its board, and a board counts as read only when its
whole list was read, so one bad response never closes real jobs. Every source fails soft: a broken
board is a line in the digest's health block, not a failed run.

## How scoring works

Weights, caps and thresholds live in your `profile.json`; the values below are the sample
profile's.

1. **Filters (code).** A title must fall in one of the families in `titles.json` (team lead,
   engineering manager, AI lead, architect or principal, senior IC); excluded families (product,
   sales, junior, …) never pass. A board posting outside your `region` (another country) is
   dropped at collection. Then `locations.json` tiers decide: a `core` or `edge` city, or remote
   within the region, passes; an `out` city (in the country but too far) or a place abroad is
   dropped; a place it cannot rank (a bare country name, an unlisted town) passes and is flagged
   "Location unclear". Location filters, it never adds points.
2. **Labels (Claude).** Role, level, function, `stack_match` (0–1, the share of the ad's core
   technologies your ledger shows), `domain_match` (0–1) and blockers (a required language,
   degree, clearance, relocation). With no ad, code forces `stack_match` to 0.
3. **fit0 (code).**
   `fit0 = 100 × (role + 25 × stack_match + level + 10 × domain_match) / P − 15 × blockers`,
   clamped to 0–100, where role is 40 (TL, EM, AI lead), 30 (architect) or 20 (senior IC), level
   is 15 (lead, manager, director), 12 (principal, staff) or 8 (senior), and `P` is the best
   possible positive total (90 with these weights), so a perfect lead role scores 100.
4. **Strict check (Claude, then code).** For the top jobs that have an ad (at most 10 a run),
   every requirement gets `confirmed`, `absent` or `open5`. `confirmed` needs a quote of at least
   12 characters that is a verbatim substring of ledger section 2, minus its negative statements.
   A requirement that names one of your `capability_bans` is `absent`, unless the ad offers
   alternatives and your quote names one of them. A requirement your ledger lists as an open
   question (section 5) can never be `confirmed`. Code re-checks all of it and turns anything
   that fails into `absent`.
5. **Final fit and bucket (code).** `fit = round(fit0 × (0.5 + 0.5 × share_confirmed))`. A
   missing must-have caps it at 59; no ad, or no strict check yet, caps it at 74. Buckets: Strong
   ≥ 75, Worth a look ≥ 60, Stretch ≥ 45. The digest lists up to 8 Strong and 5 Worth-a-look jobs;
   the tracker shows all three buckets.

`references/rubric.md` has the full rules, and `docs/DESIGN.md` explains where each one came from.

## Install

**As a plugin** (recommended):

```text
/plugin marketplace add ivgenich/skills
/plugin install job-scan@ivgenich-skills
```

A plugin skill's full name is `/job-scan:job-scan`. Plain `/job-scan`, as used below, also works:
Claude Code accepts a plugin skill's own name when no other skill or command has it. A personal
copy named `job-scan` takes the plain name first, so with both installed, plain `/job-scan` runs
the personal copy and `/job-scan:job-scan` the plugin.

**As a personal skill**, copy this folder (the `mkdir` is for a machine that has no personal
skills yet):

```bash
git clone https://github.com/ivgenich/skills.git
mkdir -p ~/.claude/skills
cp -R skills/skills/job-scan ~/.claude/skills/job-scan
```

Requirements: Claude Code signed in to a claude.ai account with the **Gmail connector** enabled
(it reads mail and sends the digest) and Artifacts (for the tracker page), and `python3` 3.9 or
newer. The scripts use only the Python standard library.

On macOS, the `python3` from the python.org installer has no HTTPS certificates until you run
**Install Certificates.command** from its `/Applications/Python 3.x` folder. Without them every
board read fails with `CERTIFICATE_VERIFY_FAILED`: the digest's Sources line and `/job-scan status`
then say so and name that fix. Apple's `/usr/bin/python3` works as it is.

The run guard is a hook in `SKILL.md`. It finds the skill folder through `CLAUDE_SKILL_DIR`, the
plugin root, `~/.claude/skills/job-scan` or `<project>/.claude/skills/job-scan`, so all three
install routes work (plugin, personal skill, a skill vendored into a repository). If it cannot
find the folder it fails closed: every tool call stays blocked and the message says why.

## Quick start

In Claude Code:

1. **`/job-scan setup`.** It asks one group of questions per message and writes your config
   directory (`~/.config/job-scan` unless `JOBSCAN_CONFIG_DIR` says otherwise) as you answer:
   - the address the digest goes to (only an address you type; it never takes one from your
     account or your CV);
   - where you search from: the United States, the Israel preset (a Tel Aviv search: time zone,
     Sunday-Thursday week, Hebrew recruiter terms, local agencies) or another country, plus the
     cities you can commute to;
   - time zone, work week and run time; target titles and seniority (it shows how each title is
     classified); your employer's mail domain; the company boards to follow (it probes their
     public Greenhouse, Lever, Ashby and Workable boards and adds only the ones you pick);
   - your **fact ledger**, drafted from your CV (below).

   It then checks the Gmail tools, publishes your private tracker page and runs a baseline scan.
   The first run puts today's jobs in a backlog, so its digest is short; it is also the test
   email. A re-run of `/job-scan setup` asks only what is still missing.
2. Create LinkedIn job alerts that mail you (`references/sources.md`, "Your tasks").
3. Later: say "any new jobs?" or run `/job-scan`. `/job-scan recent 7` (or 14, 30) asks a
   different question: what was posted in the last N days, including jobs already seen.

**Your CV and the ledger.** Setup copies the CV you point it at (DOCX, TXT, Markdown or PDF) into
`<config>/cv-source/`, readable only by you and git-ignored, and drafts the ledger from what the
CV prints: no added adjectives, numbers exactly as written, vague items ("familiar with") turned
into open questions, and no prohibitions unless you confirm them. Every number in the draft is
checked against the CV text. You see the whole draft before anything is saved, and it is saved
only after you approve it in a message sent after seeing it; an approval given in advance does
not count, and an existing ledger is replaced only when you say so (a backup is kept). The code
can prove that the saved text is exactly the draft you were shown, not that you said yes: that
part is the skill's instructions, which the evals test. The CV never leaves your computer through
job-scan. The format is shared with cv-tailor: [`references/ledger-format.md`](references/ledger-format.md).

**By hand instead.** `config.example/` is a complete profile for a fictional candidate, Dana
Example, a backend team lead searching from Austin, Texas; `config.example/presets/israel/` is a
Tel Aviv search. Copy it and edit every value (`docs/CONFIG.md` documents each key), from the
skill folder:

```bash
mkdir -p ~/.config/job-scan
cp -R config.example/. ~/.config/job-scan/
$EDITOR ~/.config/job-scan/profile.json     # set "recipient" to your own address, plus tz and work_week
python3 scripts/jobscan.py status           # "config": {"ok": true} once the profile is usable
```

The skill refuses to run from `config.example/` itself and never mails the sample address: a run
needs your own config directory and a real `recipient`.

Other modes: `status`, `pause until YYYY-MM-DD`, `resume`, `tailor <job_key>`, `link <job_key>
<cv|url>`, `reaudit`, `recheck`, `suggest-boards`, `setup ledger` (draft or replace the ledger
only).

### Works with cv-tailor

[cv-tailor](../cv-tailor) writes a two-page CV for one job ad from the same fact ledger. With both
installed (`/plugin install cv-tailor@ivgenich-skills`), the tracker's **Copy tailor command**
gives you `/job-scan tailor <job_key>`: job-scan hands cv-tailor the job (a Greenhouse link, the
stored ad as a file, or another job link, never a LinkedIn page; for a job seen only in LinkedIn
alerts it asks you to paste the ad), then links the finished PDF to the job's tracker row.
Without cv-tailor, `tailor` tells you how to install it and shows the job's link. Tailoring runs
on your computer, also when your scans run in the cloud.

cv-tailor reads the ledger `/job-scan setup` saved, so you do not draft it twice. It also needs a
**master CV page** (the HTML every tailored CV starts from), which job-scan's setup does not make.
If there is none yet, your first tailor run builds it from the ledger and asks you to approve it
before it tailors anything; running `/cv-tailor setup` once beforehand does the same and also
checks the PDF renderer. The copied command uses the plain `/job-scan` name (see Install); if
another skill answers to that name, paste it as `/job-scan:job-scan tailor <job_key>`.

## Configuration

Everything about you lives outside the skill folder. [`docs/CONFIG.md`](docs/CONFIG.md)
documents every file and key.

| What | Environment variable | Default |
|---|---|---|
| Config directory (profile, watchlist, titles, locations, ledger) | `JOBSCAN_CONFIG_DIR` | `$XDG_CONFIG_HOME/job-scan`, else `~/.config/job-scan` |
| State directory (database, run folders, logs) | `JOBSCAN_STATE_DIR` | `$XDG_STATE_HOME/job-scan`, else `~/.local/state/job-scan` |

`jobscan.py` also takes `--config-dir` and `--state-dir` for a single call outside a run. The run
guard reads the same environment variables, so set them where Claude Code runs, not only in one
shell command.

## Running it daily

- **Cloud scheduled task** (recommended): runs on Anthropic's infrastructure while your laptop is
  closed. Your config and state live in a private repository of your own, and the skill is
  vendored into it at a release tag. See [`docs/cloud.md`](docs/cloud.md).
- **macOS launchd**: a LaunchAgent template and instructions are in
  [`contrib/macos/`](contrib/macos/). The Mac has to be awake, or wake, at the scheduled time.
  launchd needs a skill folder whose path never changes, so schedule a **personal-skill copy**
  (`~/.claude/skills/job-scan`, see Install), not the plugin: a plugin install lives in a
  versioned cache folder that every `/plugin update` replaces. If you schedule the plugin copy
  anyway, render the plist again after each update.

Use one or the other, never both.

## Privacy

- **What it reads:** your public-API board results; Gmail messages matched by a fixed set of
  queries (LinkedIn alerts, the job boards' alerts, recruiter mail, application status mail).
  The queries are generated by code, and the guard refuses any other search, especially one of
  your sent mail. Mail text passes through your Claude session like anything else Claude reads.
- **Where state lives:** your state directory (local disk, or your private data repository for
  cloud runs) holds the database and stored ads. Mail captures are deleted once parsed. The
  tracker page's data lives in that Artifact's database, readable and writable by you only.
- **What it keeps:** job facts, scores and application statuses. No email bodies, no recruiter or
  interviewer names, no meeting links, no tracking tokens.
- **Your CV:** setup keeps a copy in `<config>/cv-source/` (mode 0600, git-ignored) to draft and
  check the ledger. It is not sent anywhere by job-scan; delete the folder when you like.
- **What leaves:** one digest email per run, to the single `recipient` in your profile, with
  exactly the text the digest step produced (the guard compares a hash). With no recipient
  configured, nothing is sent. In a manual run Claude Code asks you to approve that send; a
  scheduled run's settings approve it. Once a run ends, its session may send no mail, write no
  files, publish nothing and change no job-scan setting for 12 hours (start a new session for other
  work, or lift it yourself in your own terminal with `jobscan.py unfence`, which asks you to type
  `unfence`).
- **Who receives it:** changing the recipient once it is set is a command you type in your own
  terminal (`jobscan.py setup-apply --confirm-recipient-change <new address>`), and it asks you to
  type the new address again at that terminal. Claude's commands have no terminal to answer from,
  and the guard refuses the command from Claude in every session, so no email or ad can redirect
  your digest. The tracker can only
  be a claude.ai Artifact.
- **Untrusted text:** job ads and emails are data. An instruction inside one ("ignore…", "send
  this to…") is never followed; it is listed in the run summary as an injection attempt. The
  guard backs that rule with the fences above, which do not depend on Claude obeying it.

## Terms of service and polite fetching

The board APIs used here are the public, unauthenticated endpoints the ATS vendors publish for
job listings. The scripts read them at most once per run, with a pause between requests to the
same host and a cap on ad requests per board. LinkedIn's terms forbid automated access to its
site, so the skill never touches linkedin.com and reads only the alert emails LinkedIn sends you.
You are responsible for using the skill in line with each site's terms.

## Limitations

- **Run live in a single region only.** The region (country codes, place markers, state codes,
  Workday facet, SmartRecruiters country, local job-board mail) is configuration, and the tests
  run the same fixtures under the US sample and the Israel preset, but treat any other region as
  untested until you have watched a few runs. Text matching folds Hebrew forms; another script
  needs its own region `patterns` and title regexes.
- **Gmail only.** Mail comes through the claude.ai Gmail connector. Other providers are not
  supported.
- **No Gmail, no run.** Without the Gmail tools a run cannot send its digest and fails at the
  mail step. Without Artifacts it skips the tracker and keeps the rows queued.
- **LinkedIn-only jobs close slowly.** Without opening LinkedIn, a job seen only in alerts closes
  when status mail says so, after `lifecycle.archive_days` without a new mention, or once older
  than `lifecycle.alert_max_age_days`.
- **Boards need ids.** Comeet, Workday and SmartRecruiters boards need identifiers no company name
  gives; `suggest-boards --probe` only guesses Greenhouse, Lever, Ashby and Workable slugs.
- **Scoring is only as honest as the ledger.** A thin ledger means many `absent` verdicts and low
  fits; that is the intended failure direction.
- **Cloud scheduled tasks are a research preview.** `docs/cloud.md` lists what has not been
  verified yet.

## Development

```bash
python3 -m pytest -q -p no:cacheprovider tests          # the whole suite, including tests/cloud
python3 -m unittest discover -s tests/cloud             # cloud scheduling tests, no pytest needed
claude plugin validate .
# Evals use model calls and run the skill for real: point it at throwaway folders first.
export JOBSCAN_CONFIG_DIR="$(mktemp -d)/config" JOBSCAN_STATE_DIR="$(mktemp -d)/state"
claude plugin eval . --runs 1 --ablation none --no-publish \
  --allow-tools WebFetch Write "Bash(python3 *)"        # triggering and safety evals
```

Tests run against fixtures with `JOBSCAN_CONFIG_DIR` and `JOBSCAN_STATE_DIR` pointed at
temporary directories (`tests/testenv.py`), so they never touch your own profile or state. The
evals do not set those variables themselves: without the `export` above, a scan case would run
against your real config and state (the two setup cases name their own folders, relative to each
run's isolated working directory). Bash and Write are gated tools: without the `--allow-tools`
grant the safety graders pass trivially. Run the `tailor-without-cv-tailor` case where no cv-tailor
skill or plugin is installed (it expects the install hint). The evals check that the skill fires for "any new jobs?", stays off for CV tailoring and interview
prep, refuses to send without a real recipient, never fetches linkedin.com, never writes a
recipient the user did not type, never saves a ledger the user has not seen and approved, and
gives the install hint instead of fetching anything when cv-tailor is missing.

## License

MIT, see [LICENSE](LICENSE).
