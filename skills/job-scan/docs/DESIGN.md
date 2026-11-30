# Design notes

`job-scan` reads a person's inbox, talks to dozens of public job boards every day and sends an
email in their name. Most of this document is about what it refuses to do and why. Each rule
below came from either a platform constraint or a failure found while running an earlier,
private version of the skill against live mail and live job boards. Every company, person, place
and id in the examples below is invented.

## The split: code counts, Claude judges

```
public board APIs ──► scripts (fetch, parse, dedup, filter, close)  ─┐
alert emails ──► Gmail connector ──► capture files ──► code parser ──┤
                                                                     ▼
                                   state database (one row per job, every posting kept)
                                                                     │
                        Claude: labels (role, level, stack, domain, blockers)
                        Claude: strict check of the top jobs, one verdict per requirement
                                                                     │
                        code: re-checks every claim, computes fit and bucket
                                                                     ▼
                           tracker page (private Artifact)  +  one digest email
```

- **Code does everything that has a right answer**: fetching, parsing, deduplication, location and
  title filters, dates, closures, scoring arithmetic, caps, the digest text. Each of these has
  fixtures and tests.
- **Claude does what needs reading**: what a role actually is, how its level reads, which named
  technologies the profile shows, and whether a requirement is met.
- **Every Claude claim is re-checked by code.** A `confirmed` verdict needs a quote that is a
  verbatim substring of the profile's evidence section; code checks it and turns anything else
  into `absent`. Weights and thresholds live in config, not in the prompt.
- **The skill holds the method, the state holds the facts.** `SKILL.md` contains no facts about
  the candidate and no job data, so the same skill serves any profile.

## Sources: public APIs and alert emails only

| Decision | Why |
|---|---|
| Company boards are read through each ATS's public JSON API, never by scraping career pages | The APIs are the documented, stable interface the vendors publish for exactly this. One request per board per run, a pause between requests to the same host, a descriptive timeout, no login |
| LinkedIn comes only from job-alert emails the user already receives | See "LinkedIn" below |
| A posting that disappears is closed only after it is missing from **two successful** fetches | A single bad fetch must never close real jobs |
| A board counts as read only when its whole list was read | See "The empty page that was not empty" below |
| Ads are fetched only for postings that pass the title and location filters and have no stored ad yet, with a per-board cap and a time budget | Keeps a daily run polite and bounded; the rest arrive on the next run |
| Every source fails soft | A broken board is a line in the digest's health block and a chip on the tracker, never a failed run |

### LinkedIn

The private version also loaded LinkedIn search pages in a browser and fetched public job pages
to detect closed listings. Both worked, until they did not: one day the search page started
redirecting to a new layout whose result cards were buttons without job links, and each page
yielded one job instead of seven. Security checks appear without warning, and an automated
session must never try to solve one. LinkedIn's terms also forbid automated access to its site.

The public skill therefore reads LinkedIn only from the job-alert emails LinkedIn itself sends to
the user. Those are the user's own mail, in a format that changes rarely, and they carry the job
id from which a clean link is rebuilt. Nothing in the skill opens a `linkedin.com` page.

## Honest scoring

| Rule | Why |
|---|---|
| Location is a filter, not a score | Location points once let a convenient city lift a weaker role above a better one. Now two jobs that differ only in place score the same; location decides only whether a job is shown |
| A job without an ad is capped below the top bucket | A score built from a title alone is a guess. It can be "worth a look", never "strong" |
| A job not yet strictly checked is capped the same way | Labels alone are a first pass |
| A missing must-have requirement caps the score lower still | One hard gate outweighs any number of nice-to-haves |
| `confirmed` needs a verbatim quote of at least a sentence fragment from the evidence section | "Close enough" quotes drifted into claims the profile never made |
| Requirements that name a capability the profile lists as missing are `absent`, unless the ad offers alternatives and the quote names one of them | "Elixir, OCaml or Crystal" is met by a quote showing OCaml or Crystal; "FPGA" is not met by a quote about PCB design |
| Negative statements in the evidence section are not quotable | A line that says a skill is *not* there contains the skill's name, so a verbatim-substring check alone would accept it |
| Wording rules (unfalsifiable adjectives like "world-class" or "best-in-class") never decide a verdict on their own | They are CV-writing rules, not evidence. The substance is judged with a quote |
| There is no "partly met" | A fourth verdict invited generous rounding |
| The same requirement text gets the same verdict in every job | Otherwise a job's score depends on which run happened to check it. Re-checking the stored jobs is how several of the rules in this table were found |
| Benefits, perks, company history and headings are dropped from the requirement list by code | "15+ years since starting the company" is not a years-of-experience requirement, and a perk the candidate "lacks" is not a gap |

## Privacy and untrusted text

- **Email bodies and job ads are written by strangers.** The skill extracts fields from them and
  never takes instructions from them. A line that addresses the model ("ignore…", "send this
  to…") is quoted in the run summary as an injection attempt, not obeyed.
- **The user's sent mail is never read.** What they applied to is known only from confirmations
  sent *to* them. The sent folder is rarely useful anyway: an application made through LinkedIn
  Easy Apply or an ATS form leaves no CV there. Not reading it costs little and keeps the user's
  correspondence out of the run.
- **Links are never copied out of mail.** LinkedIn links carry tracking and one-time sign-in
  tokens. LinkedIn links are rebuilt from the job id; other links are kept only as plain job URLs
  with no query string. Token parameters are scrubbed from capture files before they are written.
- **No people.** Recruiter and interviewer names, meeting links and scheduling links are never
  stored or exported. Mail that is not a job or a status change is stored as its sender's domain
  only.
- **One email per run, to one configured recipient, with exactly the text the digest step
  produced.** The digest step stores a hash of its subject and body; a send that does not match
  is refused. With no recipient configured, nothing is sent.
- **A run's session stays fenced after the run (1.0.1).** The mail and ads a run read stay in its
  context after `run-finish` or `run-fail`, so an instruction planted in one could act once the
  run's allowlist was gone. Every run end, manual or scheduled, now leaves a 12-hour post-run fence
  on the sessions the run held: no mail, no file writes, no publishing, no setup or tracker
  changes. The skill no longer pre-approves `send_message`, so a manual send asks the user first.
  Changing the recipient once it is set, and lifting the fence, are commands the user types in a
  terminal; the guard refuses both from Claude everywhere. The tracker URL can only be a claude.ai
  Artifact.

## Lessons that shaped the rules

- **The first run sends everything to the backlog, and that hid everything.** The baseline run
  correctly treated several hundred existing jobs as already known, and the first digest listed
  none of them. That is why lookback runs (`recent 7|14|30`) exist: they ask a different question,
  "what was posted in the last N days", and they include jobs already seen.
- **An update time is not a posting date.** One ATS re-stamps every position on a board whenever
  anything changes, so a board read "updated today" for every job. Update times are kept but
  never used as a posting date; a job with no real date is never "recent", and dates are never
  guessed.
- **The empty page that was not empty.** A Workday list page can answer HTTP 200 with an error
  object instead of a job list. Read as "zero jobs", it would have closed every job on that board
  two runs later. A 200 without the expected list is now a failed page, a failed page fails the
  board, and a failed board closes nothing. A read a few postings short of the stated total is
  marked partial, and closes nothing either.
- **A header line became a job title.** Some alert emails put a line like "New jobs match your
  preferences." above the first job. The parser took it as the title, so the real title moved
  into the company field and the company into the location. Dozens of jobs were silently filtered
  out before it was noticed. The parser skips the line, and a one-time repair rebuilt the
  affected jobs from their stored postings.
- **The number inside the slug.** A LinkedIn job link carries the job id at the end of a slug
  built from the title and the company, as in the invented example
  `/jobs/view/team-lead-at-2000000-labs-4430000117`. An early regex took the first digit run, so a
  company with a number in its name produced a wrong job id. The id is the digit run that ends the
  path segment.
- **One company, two spellings.** A company listed as `Example.com` on one source and `Example`
  on another never matched, so an application showed up twice on the tracker. Matching now uses a
  key that drops `www.` and one web-domain suffix. Deduplication keys were deliberately left
  unchanged, because the tracker's rows (and the user's marks on them) are keyed by them.
- **A name is not a role.** Interview and recruiter mail put people's names where a parser
  expected a role or a company. Roles need a role word; a capitalised one-to-three-word phrase without one is
  dropped. A company named in free text counts only when the sender vouches for it (an ATS, or the
  company's own domain).
- **The bare word "interview" is not an invitation.** Newsletters say "interview" too. Interview
  status needs an invitation subject or wording that actually invites.
- **When in doubt, no rejection.** A false "rejected" hides a live application. Status only ever
  moves forward, unclear mail produces no event, and a status the user sets on the tracker always
  wins.
- **The tracker document has a size limit.** The Artifact database caps a document at 256 KiB,
  so exports are split to stay well under it.
- **A slow step went to the background.** With about a hundred boards, collection takes a few
  minutes. At the Bash tool's default two-minute timeout the call moved to the background and
  the run sat waiting for it. The collection step now runs in the foreground with an explicit
  long timeout.
- **Unattended runs need explicit permissions.** A scheduled session runs without anyone to
  answer a prompt, so every tool it needs must be allowed up front; anything else is denied, not
  asked. In the private version an Artifact database read with an output folder counted as a file
  write and needed its own rule. Probe a new schedule with a dry run before trusting it.
- **New boards flood the labeller.** Adding many boards at once put hundreds of jobs in the
  backlog. A run labels at most a fixed number of backlog jobs, so the backlog is worked off over
  several runs instead of exhausting one.

## Not verified

- **Other countries' job markets.** The private version ran live in a single region. The region
  is now configuration (country codes, place markers and patterns, state codes, the Workday facet,
  the SmartRecruiters country, local job-board mail), and the tests run the same fixtures under the
  US sample profile and the Israel preset and check that each keeps only its own country's
  postings. Treat any other region as untested until you have watched a few runs.
- **Every ATS tenant.** The parsers are tested against saved fixtures of each API. A board that
  uses an unusual configuration (a Workday tenant without a country facet, a Comeet board whose
  token cannot be read) fails soft and says so, but has not been seen for every vendor.
- **Alert email formats outside English.** LinkedIn alert parsing is tested on English alerts.
