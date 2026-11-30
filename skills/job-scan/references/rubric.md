# Rubric

Used by R8 (labels) and R9 (strict check). Weights and thresholds live in `profile.json`
and code is the authority; the numbers below are the contract defaults.

## 1 · Hard filters (code, before Claude sees a job)

- **Location** (`locations.json`). Core and edge cities pass; out cities and abroad are
  filtered. The sample profile is centred on Austin, Texas (the Israel preset on Tel Aviv); each user sets their own commute area. A
  bare country name is `unknown`: it passes and is flagged. Location is a filter only: it adds no
  points to fit.
- **Title family** (`titles.json`). Passing: TL, EM, AI lead, architect/principal,
  senior IC (ראש צוות, ר"צ, מוביל טכנולוגי, מנהל פיתוח, מנהל מו"פ, ארכיטקט, בכיר). Excluded:
  product, project, program or account manager, sales, design, QA-only, hardware, junior,
  intern, research scientist. A frontend-only or mobile-only role passes only at lead or
  architect level.
- Every dropped job keeps its reason. No industry is excluded.

## 2 · Labels (Claude, R8)

| Field | How to judge |
|---|---|
| `role` | TL: leads a team and stays hands-on. EM: managing people is the job. AI: leads AI/ML engineering (an AI role below lead level, with no lead/head/director/manager in the title, is weighted as IC). ARCH: architect or principal. IC: senior individual contributor. OTHER: none of these. |
| `level` | lead · manager · director · principal · staff · senior · other, from what the ad asks, not the title alone. Director, head of, VP and CTO roles are `director`. A level worth no points (`other`) gives way to the title's level when the title has one. |
| `function` | backend, fullstack, platform, data, ai, frontend, mobile, devops, security or other |
| `stack_match` | the share of the ad's core named technologies that §2 shows the user using; 0 when there is no ad (code stores 0 for a job without an ad, whatever is sent, and records `had_jd`) |
| `domain_match` | 1 for a domain §2 shows the user working in, 0.5 for an adjacent one, 0 for a new one |
| `blockers` | explicit hard mismatches only: a required language or degree the user lacks, relocation abroad, a clearance, onsite outside the area. Each costs 15 points, so never pad the list. |
| `title_en` | an English rendering of a Hebrew title; otherwise the title itself |
| `why` | at most 12 words, facts only |

**Relabel.** When an ad reaches a job labeled without one (an ad pasted on the tracker, a
company-board posting of the same job, a posting that gains its description), code sets
`relabel` on the job (`store.queue_relabel`, called from the one function that stores ads).
`pending-labels` hands relabel jobs out first, with the ad, flagged `relabel: true`; their old
labels and score stand until `apply-labels` replaces them, and `pending-verify` skips them
until then. Once relabeled, the job can take the strict check in the same run.

## 3 · fit0 (code)

```
pos  = role      (TL / EM / AI lead 40 · architect / principal 30 · senior IC 20)
     + 25 × stack_match
     + level     (lead / manager / director 15 · principal / staff 12 · senior 8)
     + 10 × domain_match
P    = max(role) + 25 + max(level) + 10 = 90        (computed from config/profile.json)
fit0 = 100 × pos / P − 15 × len(blockers)           clamped to 0–100, 2 decimals
```

A perfect TL/lead role (full stack and domain match, no blockers) scores 100. Location
(core, edge, remote_local, unknown) adds nothing: two jobs that differ only in place score the same.

## 4 · Strict check (Claude, R9: the top ≤10 by fit0 that have an ad)

One verdict per requirement: `confirmed`, `absent` or `open5`. There is no fourth value.
The requirements are the ad's bullets and years clauses, at most 30, after code drops what the
ad offers or says about the company (benefits, perks, salary, equity, insurance, hybrid work,
"Why join", "About us", "About <Company>", LinkedIn life pages).

What else code drops (v1.13, `scoring.requirement_split`; a line holding a requirement word,
a "N+ years of …" clause or a technology token is never dropped by the heading rules):
- a known section heading on its own ("Requirements", "Nice to have", "Bonus points",
  "About the role", "What you'll do", "Who you are", "The perks:" …);
- a heading-shaped line (≤8 words, no requirement word, no technology) that stands alone
  between a list or a ":" line above and a list or a paragraph below; never a line that names a
  language, degree or clearance, a list of names ("Kafka, Redis and Postgres", "Python or Go"), or
  the first line under a qualifications heading ("Requirements:", "Nice to have", "What you'll need:");
- equal-opportunity statements (not a line that asks for experience or knowledge of them) and
  "apply even if you don't meet 100%" encouragement;
- an offer intro ("Benefits of working with us include:") with the bullets under it up to the first
  bullet that holds a requirement word (judged on the intro's last sentence; "you'll get to:" lists
  duties), and offer
  lines anywhere in the ad (private health … insurance, "Hybrid, flexible work", "work model:
  hybrid");
- a years figure with no requirement context ("15+ years since starting the company", "for more
  than 25 years"); "at least 5 years", "5+ years of experience in …" always stay.

"Working with AI" (and any short title-like line) is decided by position, never by meaning: as
a standalone line between a bulleted list and a paragraph it is a heading and goes; as a bullet,
right under "Nice to have:" or among unbulleted items it is a requirement and stays.
`reaudit` applies the same split to stored checks: an item the current split rejects for that
job's own ad leaves the check (recorded under `non_requirements` with its reason); nothing is
added, no verdict changes, and a check whose every item would go is kept whole. A
parenthesised `req_short` from Claude (§6) never removes an item.

Claude (R9):
- `confirmed` only with a quote copied from §2 that on its own shows the requirement's core
  skill or duty. Only a purpose or culture clause ("to ensure successful delivery", "fostering a
  culture of …", "in a fast-paced environment") may go without its own quote; the object of the
  main verb, a system type, a domain, a scale word or a technology never may. No inference across
  two lines, no partial credit.
- `absent` when the requirement names a §3 **capability** the user lacks (the ledger's §3 and
  profile.json `capability_bans`: languages, platforms, duties never held and the like). If §5
  lists it as an open question, `open5` instead; code accepts either, never `confirmed`. With
  alternatives offered in the same list, confirm only with a quote that names an option from that
  list the user has.
- A §3 **wording** rule alone decides nothing (unfalsifiable adjectives such as world-class or
  best-in-class, framing traps, words never to write): judge the substance with a §2 quote. When
  the adjective or system type is the requirement itself ("large-scale distributed systems",
  "multi-tenant architecture"), the quote must show exactly that; scale requirements are `open5`.
- `open5` for a §5 open question, even when a Skills-row quote names the item.
- Before submitting, re-check each `absent` that names a core skill, a technology or a number of
  years against the §2 Skills rows and experience bullets; then re-check each `confirmed`: the
  quote alone must show the core skill or duty.
- The same requirement text gets the same verdict and `hard_gate` in every job.
- `hard_gate` marks a requirement the ad states as a must.

Code (apply-verify, reaudit):
- `confirmed` needs a quote of at least 12 characters that, after whitespace normalisation, is
  a verbatim substring of §2 (from `## 2.` up to `## 3.`) **without** its negative statements:
  the "Rejected | Why" table, the "Banned until it actually runs" column and every "Still NOT
  confirmed" sentence. Anything else becomes `absent`.
- A `confirmed` claim on a requirement whose **ad text** names a term from `profile.json`
  `capability_bans` becomes `absent` (the model's `req_short` is never consulted). The one
  exception: the banned term sits in a list of alternatives (" or ", "e.g.", "such as", "one of",
  "any other", "and/or", "etc", a "/" touching the term, or a parenthesised list holding it), and
  the quote itself names another option **from that same list**. `absent` and `open5` claims keep
  their verdict.
- `open5` counts as absent.

## 5 · Final fit and buckets (code)

`fit = round(fit0 × (0.5 + 0.5 × share_confirmed))`. A missing hard gate caps fit at 59. A job
with no ad is capped at 74, so it is never Strong.

| Bucket | fit | Shown in |
|---|---|---|
| strong | ≥75 | digest (≤8, full entry) and tracker |
| look | 60–74 | digest (≤5 one-liners) and tracker |
| stretch | 45–59 | tracker only |
| none | <45 | not exported |

Order (v1.13): within a bucket, jobs with a stored strict check come before unchecked ones,
then higher fit first (digest lists; tracker rows carry `checked` and `has_ad`). An unchecked
score rests on labels alone, so it never outranks a checked one of the same bucket. Fit and
thresholds are unchanged.

## 6 · Match and Gap lines

Built only from audited items. Match lists confirmed `req_short`s; Gap lists absent hard gates
first, then other absent items. A `req_short` in parentheses marks an ad line that is not a
requirement (company blurb, heading, perk); it never appears in Gap. A line never names a skill that §2 does not quote.

## 7 · Backlog and applied-before

The first run is a baseline: its jobs carry the `backlog` flag and stay out of the digest.
`applied_seed.json` and the status emails set `applied_before`.
