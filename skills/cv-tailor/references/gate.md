# The gate — nine rules, the shape rules, the extended measures, the layout rows, four bugs

The gate measures the document's **silhouette**: what a human sees in the first four seconds, and
what an AI-text detector scores. It says nothing about whether a sentence is **true** — that is the
facts validator's job, and the shapes it cannot measure are in `claim-shapes.md`. A green gate on a
fabricated CV is a green gate.

**It is a measurement, not a style preference.** Tailoring tends to make an untailored original
that reads human look machine-made, and it **gets worse with each run** — the tailoring process
is itself the thing generating the smell. A detector can fail a file in the first four seconds on
silhouette alone,
before a single fact had been read.

**FAIL and WARN.** A FAIL sets the exit code; a WARN never does — it is a finding a human reads.
Every `gate.py` threshold lives in its `T` table, and every FAIL threshold passes the untailored
master (`tests/run_tests.py` pins it on the fictional fixture master). Each shape and extended FAIL
rule also has a `--self-test` fixture that fails a bad page and passes its repair. "Master" values
below are what the suite's fixture master measures (`tests/fixtures/master_ai_first.html`); read
your own master's values beside a draft's, never these. Rendered, the fixture master passes the
gate and `ats.py` with no FAIL, and each script prints the reason its WARN stands (A13's `ok` when
the undated role headers cover the dated-years shortfall; Q2's note when the ledger states the
stack): a run reads those lines and never re-explains them.

## The nine rules

| # | Measures | Threshold |
|---|---|---|
| R1 | headline segments: split by a pipe, or by a **spaced** `/` `·` `•` `-` `–` `—` | **≤ 2** |
| R2 | total bold runs (`<strong>` or `<b>`) in the document | **≤ 12** |
| R3 | bold runs inside the summary paragraph | **0** |
| R4 | bullet-length standard deviation, in words | **≥ 5.0**, or ≥ the master's own sd (then WARN) |
| R5 | summary word count | **≤ 95** |
| R6 | content-word overlap, summary vs any single bullet | **< 35%** |
| R7 | serial commas | **0** |
| R8 | bullets opening with the same verb **lemma** (Built / Build / Builds are one) | **≤ 2** |
| R9 | prior-role lines sharing an identical two-clause template | **≤ 3 of 5** |

**R4 is a floor. Every other rule is a ceiling.** Getting the direction wrong produces a "fix" that
makes the document worse, and it has happened.

## Why each one, and what it costs

**R1 — two segments, not four.** `Title \| Tech \| Tech \| Tech` is the most recognisable AI-CV
shape there is. Every term dropped from a headline appears elsewhere on the page, so an ATS loses
nothing — but **verify that by grep before cutting**, do not assume it. The naive fix (swap a pipe
for a comma) passes R1 and leaves the stack list intact; that is what E3 below exists to catch. A
spaced slash, middot, bullet, hyphen or dash also splits: a probe headline
`Engineering Team Lead / Delivery Ownership / Testing Bar / People Leadership` read as one segment
while R1 counted pipes only. The spacing is what keeps `CI/CD` and `End-to-End` whole.

**R2 and R3 — bold is a text-layer no-op, measured, not assumed.** Rendering a file with every
`<strong>` stripped produced a whitespace-normalised text layer **byte-identical** to the bolded
one, the same character count both ways. Bolding therefore cannot help an ATS and cannot hurt one;
judge it purely on how it reads to a person. Bold **only** something that was built, or a number.
Never a language, framework or cloud: bolding the stack is a keyword optimiser's highlighting
rather than a writer's emphasis, and that pattern is the tell. Seven bolded phrases inside a prose
paragraph is what chat models do by default and what nobody does writing about themselves.
One coupling to keep in mind: bold glyphs are wider, so a bolding change moves line-wrap positions
and can create or cure a hyphen split — which means R2 edits require a re-render, not just a re-gate.
`<b>` counts the same as `<strong>`; a page bolded with `<b>` used to read 0.

**R4 — human writing is uneven.** Ten bullets all between 17 and 27 words is a metronome. Get the
variance by cutting, not padding: most bullets are a plain verb and object, and one or two run long
because the fact needs it. Never add a qualifier to move R4. The other cheat is amputation, and R4′
is the detector. Master: 5.52.
On the master that setup builds, `--setup-master` turns an R4 below the floor into a WARN: that page
copies the CV's own bullets, and nothing true can spread an even set. Setup reports the value and
moves on; it never pads or cuts a master bullet to clear R4.
**On a tailored page R4 is comparative to the master, like E2.** When the page measures below 5.0
but its sd is at least the master's (gate.py `--master`, else the master the paths resolve to), R4
is a WARN reported beside the master's value, never a FAIL: a short ledger whose CV bullets are
even cannot clear the floor without padding, which this page forbids. A page more even than its
master still FAILs: the tailoring flattened it. With no master to compare, the floor holds.

**R5 and R6 — a summary that restates the bullets is the structural signature of "write a summary
of this CV".** Measured on one file: 67%, 60%, 52%, 45% and 44% against five separate bullets, with
one sentence appearing near-verbatim twice on the same page. The summary has to say what the
bullets cannot: the scope (years, one team) and which of the ad's Rank 1-3 asks the candidate
answers, in the ad's words where the ledger supports them, each once, never the requirement's
wrapper. Biography (where the career started, which teams came first) only when the ad asks for
it. The AI screener cares about this from the other side:
the summary is the one place a screener looks for the candidate's shape, and a summary spent
re-describing bullet three wastes it. R6 and E1 strip a sentence's final full stop before
comparing words: without that, the last word of every sentence never matched and every reading
came out low.

**R7 — serial commas.** Already banned by the formatting section of the ledger. They shipped
anyway, repeatedly, which is why this is a measured rule rather than a note.

**R8 and R9 — uniformity of shape.** Every bullet opening with a strong verb, and five consecutive
prior-role lines in an identical `clause; clause` template, is a louder signal than the bullet
block itself. R8 folds each opener to a lemma (a table of odd verb forms, then careful suffix stripping),
so `Built … Build … Built` is three of one verb; the exact-word count read it as two and let
`build` x3 through with R8 green. R9 is the
cheapest rule on the list to fix: one recorded repair was **punctuation only** — a semicolon became
a full stop, a participle became a finite verb — taking 5/5 to 3/5 with zero facts changed and zero
tokens lost. Turning one verb into a participle turns every coordinated verb; a new sentence names
its subject.

## The shape rules

Each came from a template that tailored CVs repeated while passing the nine rules as they then
stood.

| Id | Measures | Threshold | Kind | Master |
|---|---|---|---|---|
| **R8b** | adjacent current-role bullets opening with the same lemma | 0 | WARN | 0 |
| **R9b** | prior-role descriptions opening with the same lemma | **≤ 2** | FAIL | 1 |
| **R10** | participle tails `, <verb>ing` in current-role bullets | **≤ 2, none in bullet 1** | FAIL | 0 |
| **Q1** | `from design through` / `from design to` in current-role bullets | **0** | FAIL | 0 |
| **Q1b** | any other `from X through/to Y` in current-role bullets | 0 | WARN | 0 |
| **Q2** | three or more of *readiness, stability, maintainability, reliability, performance, scalability, quality* in one bullet | ≤ 2 | WARN | 0 |
| **M1** | median current-role bullet length, beside the master's | — | INFO | 14.5 |

**R10 — the participle tail.** `Verb X spanning Y, owning A, B and C of D` is a builder's shape:
tailored CVs carry it on most bullets while the candidate's own hand-written CV carries none. A
tail is a comma, then an `-ing` word that is not one of the stack's own
nouns (*including, monitoring, alerting, engineering, testing, logging, tooling, onboarding,
streaming, pricing, networking, caching, pinning, gating*), and not an item of a noun list: an
`-ing` word that opens a series (`, tracing, …`) or follows a one-word item before its *and*
(`, tracing, profiling and alerting`) is a noun. `, owning and operating X` after the main clause
is still a tail. **Repair, and vary the three across the page** — the same repair eleven times is
a new template:
1. a full stop and a finite verb, keeping every noun: `Lead X, owning Y.` → `Lead X. Own Y.`;
2. `for X` instead of `, enabling X`;
3. move the tail's fact into its own short bullet — which also buys a one-line bullet for E6.

**R9b.** Three prior roles opening `Led …` read as one sentence pasted down the page, even with
R9 at 2/5. Vary the verb, or open one with its object.

**Q1 and Q1b — the arc is not a fact.** `from design through production readiness` came from the
qualifier example ledger §9 offered as R4's remedy, and it spreads into most drafts once offered. Cut
it; the bullet says what was built. Q1b only warns, because some `from X to Y` spans are confirmed
facts (`from sprint planning to retro`). Neither reads prior roles, where every source carries the
true `Moved from support into engineering`.

**Q2 — qualifier stacks.** `readiness, stability and maintainability` is padding bought for R4.
Keep the one the fact needs. When §2 states the stack itself, `gate.py`'s note on the row says so:
the WARN is read, never re-argued in the report.

**M1.** Bullets run long by padding, and no single bullet shows it. M1 is a reading, never pass or
fail: compare it with the master's 22.

## The extended measures — first-class, not optional

Every one of these was invented mid-run **after** a draft had all nine rules green and was still
wrong.

| Id | Measures | Target | Kind | Observed |
|---|---|---|---|---|
| **E1** | summary overlap against each **prior-role** paragraph and the current role's **org line** | **< 35%** | FAIL | master 25% · a restated org line reads 89-100% |
| **E2** (R4′) | R4 recomputed with the **two shortest bullets removed** | **compare** — beside the master's, never a bar to climb | WARN | stubbed drafts ~3 · good drafts ~4.7-5 · master 4.58 |
| **E3** | named technologies in the headline | **0–1** | FAIL | master 0 |
| **E4** | printed lines per bullet, on the **rendered page** | **≤ 2** | FAIL | master 2 |
| **E5** | longest run of bullets with the same printed-line count | **≤ 5** | FAIL | master 5 · generated blocks print runs of 7-9 |
| **E6** | one-line bullets | **≥ 3** | FAIL | master 7 · generated blocks have 1-2 |
| **E7** | phrases of 3+ content words the summary shares with bullets 1–3 | 0 | WARN | master 0 |
| **E8** | skills items of 3+ words that a bullet carries verbatim (technology names excluded) | 0 | WARN | master 0 |
| **E9** | printed lines of the longest project paragraph: each entry is held to the cap, never the section's sum | ≤ 5 | WARN | master 2 |

**E1 — extended R6.** R6's window is the `<li>` bullets. When a CV inverts — the evidence moves out
of the current-role bullets and into the prior-role blocks — a summary restating those blocks
commits exactly the same failure *outside* R6's window, and R6 reads clean. Observed: a draft
measuring 21% on R6 measured **41%** against the prior-role block. The org line is in the set
because summaries that open `Seven of those at Exampleco, a vendor whose platforms run at
operators worldwide` repeat the line printed a few lines below them. Same denominator as R6, the paragraph or the org line in the bullet's
place. Repair: say what the work was, not where it was; the org line already says where.

**E2 — R4′.** R4 is a floor on variance, which makes it gameable from below: nine bullets in a
22–30 band plus two seven-word stubs clears 5.0 **on the stubs alone**. The instruction behind R4 is
"write unevenly"; amputation satisfies the number and not the instruction. R4′ drops the two
shortest bullets and recomputes. **Calibration note, and it matters:** ~4.5 is the observed good/bad
**split point**, not a floor and not from the master — a master's own R4′ can measure below
it. A drafter never edits to move R4′: its one job is exposing variance bought by deleting or
stubbing short bullets, and an edit that raises it is either pointless or that exact defect.
So R4′ is a *comparative discriminator between drafts*, not a pass/fail against the
baseline. A draft at 3.1 is not "as human as the master"; it is a draft whose variance lives in two
stubs. Always report R4′ beside the master's R4′ rather than as a bare verdict.

**E3 — named technologies in the headline.** Target 0–1. A headline that passes R1 by replacing a
pipe with a comma while still listing a stack is the `Title \| Tech \| Tech \| Tech` shape the pipe
count cannot see. The headline is the highest-visibility place on the page, so it is the first
place a reader sees that shape; the stack's names belong in the bullets and skills rows. Known gap,
kept red in the tests (`run_tests` C4): a plain TitleCase name that the skills rows do not list
(`Terraform`) is not counted.

**E4 — printed lines per bullet.** Max 2, measured on the **rendered** PDF's text layer, which is
why `gate.py` renders by default. A three-line bullet does not get read, and it is the usual
symptom of a bullet that should have been two bullets or one shorter one.

**E5, E6 and E9 — the printed silhouette.** R4 counts words; a reader sees lines. Every bullet of
18–30 words prints as two lines, so nine of them in a row pass R4 and print as one grey block — the
visual signature of a generated CV. **Repair:** split a two-fact bullet into a one-line bullet, drop
qualifiers, or reorder so no run of equal heights passes five. Never cut a fact to get there; run
`singleton.py`. E9 warns when a project paragraph runs past five printed lines: it is the block a
screener reads in full. When the section holds several entries E9 reads the longest paragraph, so
each entry is held to five lines; the section is never summed.

**E7 and E8 — restatement the overlap rules miss.** R6 and E1 count shared words; a three-word
phrase repeated whole (`frontend, backend and infrastructure` in the summary and bullet 1) reads as
a template at any overlap. E8 catches a skills item that is a bullet phrase (`dashboards and
alerting`), which turns the skills block into a second summary. Both warn: the phrase may be the
confirmed wording, and the fix is to keep it in one place.

## The ledger rules

The skill holds no prohibitions and no numbers of its own: everything below is read from the
ledger at runtime, and a missing ledger is an error (exit 2), never an empty scan.

| Id | Measures | Threshold | Kind |
|---|---|---|---|
| **N1** | every figure on the page (`12+`, `25%`, `$25`, `40x`, `1,000,000`, and the words *one … twenty*, *dozens*, *hundreds*, *thousands*, *millions*, *billions*) | FAIL when §2 never states it; WARN when §2 states it outside **Permitted numbers** | FAIL / WARN |
| **B1** | §3 BAN strings, each scanned only inside its **Scope** block | **0** | FAIL |
| **B2** | §3 conditional prohibitions, and the prose lines no scan can decide | read them | WARN |
| **B3** | register words, whole page: *spanning* ≤ 1 · *across* ≤ 4 · *worldwide* + *deployed globally* ≤ 1 · *in practice* ≤ 1 · *reliability envelope* ≤ 1 | each cap | WARN |
| **B4** | §2 *Permitted:* strings of 5+ words found on the page verbatim | 0 | WARN |
| **O1** | §3 **Adjacency bans** table: current-role bullet pairs (or single bullets) whose placement implies a false third claim | **0** | FAIL |

**N1 — a figure is a fact.** `Cut p95 latency by 40% across 30 services.` passed every rule while
naming a figure §2 never states. N1 reads body text only (the contact line and `<head>` are not
claims). It skips date ranges, a version (`SAML 2.0` after a capitalised name, or a whole number
after a technology the skills rows name: `PostgreSQL 16`), names and ratios that carry a digit
(`S3`, `EC2`, `1:1s`), a number-carrying name the skills rows list (`Route 53`), and the pronoun
in *any one / each one*; it prints each figure with its clause.

**A figure is its value and its unit.** The unit is the count noun up to two words after it, with
synonyms folded (*developers*, *people* → engineers; *squad*, *group* → team): `12 senior
engineers` counts engineers. A bare *team of 12* counts engineers; *six of them* takes the unit
of the figure before it in the sentence; *thousands of requests* reaches through *of*; `%` and
`x` are their own units; a year is a date. So §2's `12+ years` does not license *a team of 12*,
and *hundreds of thousands of devices* does not license *thousands of requests per second*. A
figure with no count noun is compared by value alone. A figure passes when §2's
`### Permitted numbers` or a §2 role heading states it with that unit (a bare Permitted span
takes its unit from the italic example after it). It warns when §2 states it only elsewhere
(outside the `backtick` spans, which hold file:line citations and hashes) or it is a year from the
page's own date spans: the ledger records it as a fact, and Permitted numbers says which may be
printed. Anything else FAILs. **What a unit cannot tell apart:** `30%` of build time and
`30%` of latency are both percent; that reuse is the facts validator's to catch. N1 does not read
*thirty* and up as words, *a hundred*, or *doubled*. Repair: remove the figure, or ask the
candidate and record it in §2 first.

**B1 — the ban scan.** Each short §3 bold, backticked or quoted string is a BAN; the quoted examples
of a category row (`Empty buzzwords`, `Third-person pronouns`) are bans too, and the label
is not. A ban written in the plural also catches its singular (`vector databases` catches *a vector
database*) unless its Why says **plural-only** (`squads`: *a squad* is the candidate's own word). A hyphen and a
space are one character class (`fine-tuning` is *fine tuning*). The Scope column limits a row to
`page`, `project` (every section whose heading carries *project* and not *experience*),
`current` (the current role's block), an employer that a §2 `### <Employer> — …` heading names
(`acme` scans every role printed under an org name carrying it, so the scope follows Acme
Robotics when a newer role is added above it), or `except-entry:<token>`: the page body with every project-section entry whose
`span.name` carries the token removed, case, hyphens and spaces folded (`demo-app` matches *Demo
App*). When no entry matches, the whole page is scanned: fail closed. Under the AI-first layout
the projects section holds no entry (one paragraph, L4), so such a term is banned page-wide on
those pages. A plain string, a probe's,
has no entries and is scanned whole. An unknown scope word is a ledger error (exit 2); a misspelt
`except-entry` token matches no entry, so the page is scanned whole and FAILs closed, and
`--self-test` names the token. `Kafka` can be a fact at one employer and a fabrication at
another; a term §2 permits on one entry only is an
`except-entry` row, banned everywhere but that entry.
Every ### subsection must yield a **scannable** entry or carry the line *Prose-only subsection*:
a prose CHECK is read, never scanned, so a table whose bold was lost parses to prose and counts
as silent. `--self-test` fails a silent subsection, and fails a §3 that parsed to no BAN at all,
unless §3 carries only the line `*(No prohibitions recorded yet.)*`: then 0 bans is a measured
result, B1 reads ok, and the run is not INCOMPLETE.
A hit prints its term,
its scope and its §3 family. **A literal scan cannot read negation:** *has not run in production*
hits the project-scoped `in production`. Rephrase the negation (*has never run*) rather than argue
with the scan.

**B2.** A string stated as a condition (*as …*, *rather than …*, *standing alone*) or longer than
seven words is a CHECK: *Kafka or Docker as things the candidate architected or operated* matches only
verbatim and warns. A §3 line with no bold, backtick or quote is listed under B2 for a reader,
never scanned.

**B3 — register words.** *spanning*, *across* and *reliability envelope* are builder vocabulary:
tailored CVs repeat them many times over while a hand-written CV uses them once or never. The caps
sit at what a hand-written page uses.

**B4 — Permitted is a ceiling, not a sentence.** §2's *Permitted:* strings are the upper bound of a
claim. Pasted whole, the same ones recur on every CV and read like ticked form options. Recompose
with the anchor's own verb and object.

**O1 — adjacency bans.** Two true bullets can imply a false
third: a contribution bullet directly under the team-lead bullet reads as leading that project's
team. This class (claim-shapes shape 4) shipped more often than any other, because the order rules
lived in hand-copied lists in each `map.md` and a copy that missed one shipped the pair. The rules
now live in one place, ledger §3's `### Adjacency bans` table, which O1 reads at runtime; the skill
holds no rule text. Each row has an id, two case-insensitive regular expressions (a literal pipe
inside one is written `\|`), a **Where** (`adjacent bullets` in either order, `same bullet`, or
`adjacent or same`), the false third claim, the ceiling it protects and its source. O1 reads the
current role's bullets and prints each hit as `b<i>/b<j> <id>: <false third claim>`. The rows carry
no leading pipe, so the ban parser never reads an id as a banned string; the subsection is marked
prose-only. No table: O1 SKIPs saying so. A table the gate cannot read (wrong header, a Where
outside the three, a regex that does not compile, an unescaped pipe, a reused id, no rows): exit 2.
O1 is a floor: it cannot see the summary-to-bullet seam, the projects paragraph or page-level
co-occurrence, so the facts validator still reads every pair. A rule recorded in a map, a report
or a validator file that has no row yet is not enforced by O1: it goes into the validators' brief
and the report Proposes it as a row. Known limit: O1 reads the current role's bullets (the role
dated *Present*), not an employer's block, so a newer role added above the one the rows describe
would be checked instead; the employer-scoped bans above show the mechanism to copy then.
Repair: reorder with `edit.py --move-li`, never reword.

## The layout rows — the optional AI-first layout

A ledger's §6 may opt in to a fixed layout: a positioning line that opens with a fixed prefix and
then one per-ad segment, and an AI-first section order. The fixture ledger's §6 reads Summary ·
Professional Experience · AI Engineering Projects · Earlier Experience · Technical Skills (first
row *AI Engineering*) · Education & Languages; the parser drops every parenthesis but the skills
item's first-row label. The projects section is one paragraph, labelled personal, with no
per-project entry (L4). Without both bullets the L rows SKIP (below). The prefix, the
headings and the first row's label are read from §6's two layout bullets (*Every CV leads …* and
*Section order, AI-first …*), never hard-coded: the skill holds no fact about the candidate
(`ledger.md`). `cvlib.layout_policy` takes the prefix from the first bullet's backticked
`<prefix> | <per ad>` string. It splits the second bullet's list at `·`, up to its first full
stop, and matches each word in any case: the one item carrying *project* is the projects heading,
the one item carrying *experience* before it and the one after it are the current-role and
prior-role headings, and the one item carrying *skill* is the skills heading, whose parenthesis
names `first row *<label>*`. One bullet without the other, a doubled bullet, or a bullet that does
not parse this way is a ledger error (exit 2). AI then shows in five places, and five of the seven
rows check one each. Every L row but L8 is a FAIL; L8 warns.

| Id | Measures | Threshold | Kind |
|---|---|---|---|
| **L1** | the positioning line (`div.headline`) | §6's fixed prefix, then one non-empty per-ad segment | FAIL |
| **L2** | summary sentence 1 | carries an AI term | FAIL |
| **L3** | current-role bullets 1-3 | at least one carries an AI term | FAIL |
| **L4** | §6's projects section | its heading once, with no second h2 that `cvlib.is_project` accepts; after the current role and before the prior-role heading (the skills heading on a page without one); one paragraph (`div.pdesc`) and no per-project entry (`div.prior`); the paragraph carries *personal* or *learning project* and never *present*; rendered, the heading and then, on a later line, the paragraph's opening words extract on page 1 | FAIL |
| **L5** | where the roles sit | the current role alone under the current-role heading; every `div.prior` outside the projects section under the prior-role heading, and none of them with a title line carrying *personal* or *learning project*; a page with no prior roles passes | FAIL |
| **L6** | the first skills row | its label is §6's, and every token in it is backed (rules a-c below) by the page text above the skills heading, never by the name, the headline or a section heading; the FAIL note names each unbacked token | FAIL |
| **L7** | role lines: the current role's `div.role` and every prior role's `span.t`; for the positioning words, every project entry's `span.t` label too | none carries §6's positioning words (the pieces of its prefix, split at *&* or *and*, that are not a held title), in any case, hyphenated, spaced or joined; each role title is one a §2 role heading records, and a prior role with no `span.t` fails. The headline is exempt | FAIL |
| **L8** | §6's projects paragraph against the master's | every technology-like token of the paragraph (a capitalised word, an acronym, a token with a digit, a hyphen compound, a dotted name such as *claude.ai*) is one the master's paragraph carries; the note lists the rest | WARN |

**Why the positioning words are not a title.** Screeners read title and tenure criteria from the
dated role lines, not the headline, and a title the employer never gave is what breaks a reference
call (`ai-screener.md`, AI-engineer roles). So the prefix carries the own title beside the
positioning words (L1), every role line carries the title held (L7), and the evidence for the
positioning sits in the other four places.

**L2 and L3** match `cvlib.AI_VOCAB`: generic method terms, never the candidate's own. It lives
in the code and is not copied here, so the two cannot drift. Summary sentence 1 ends at the first
full stop that closes no abbreviation: initials, a dotted abbreviation (*e.g.*, *i.e.*) and the
lowercase *vs.*, *etc.*, *approx.* and *incl.* never end it, also right after an opening bracket
or quote (*(e.g. …)*). A sentence carrying an AI term with no AI anchor behind it passes L2 and
dies in V-facts: the L rows check presence and position, never truth or depth.

**L4 — one paragraph, starting on page 1.** The projects section is one paragraph under its
heading, with no per-project entry:

```html
<h2>AI Engineering Projects</h2>
<div class="pdesc">ONE PARAGRAPH</div>
```

With no title line, the paragraph carries the label: it says *personal* or *learning project*
(the fixture master's opens *Built a personal learning project*). It never says *Present*, where a range to Present reads as a concurrent job,
and L4 FAILs the word in any case. A `div.prior` in the section FAILs with its name in the note:
it is the per-project entry the layout leaves out. A second paragraph, an empty section and a
second projects heading FAIL too: §6 names one section. The page-1 half reads the rendered text
layer. It finds the page-1 line holding the projects heading, in any case because the CSS
uppercases it, then needs a later page-1 line that starts with the paragraph's first six words,
with any spacing, so words wrapped onto the next printed line still count. The same words anywhere
else on page 1, the summary included, do not count. Only the opening must be on page 1; the rest
may run onto page 2, ahead of the prior-role heading. With `--no-render` the page-1 half is an
asked-for SKIP, and a ship always renders (SKILL.md Phase 6). Work the ledger marks *interview
only* is never in the paragraph. L5, L7 and the `except-entry` scope still parse the old entry
markup (`div.prior` holding `span.name` and a `span.t` label) for pages with per-project entries;
on an AI-first page they find no entry.

**L5.** Prior roles keep the master's markup (`span.name`, `span.t` with the title, `span.d` with
the dates) under their own heading, so a parser still reads them as jobs; the current role keeps
`div.org`, `div.role` and its bullets under the current-role heading. A project entry outside the
projects section (a `div.prior` whose title line carries *personal* or *learning project*) FAILs:
among the jobs it reads as one, and the project-scoped bans would not reach it.

**L6 — every token backed.** Tokens split on commas outside parentheses. The evidence is the page
text above the skills heading; the name, the headline and the section headings never back a token.
A token is backed when (a) it appears there; else (b) its head appears, the token with its
parenthetical sub-items removed; else (c) each maximal run of adjacent capitalised or name-shaped
words in the head appears as one phrase. A name-shaped word is an acronym (two or more capitals,
with an optional plural *s*: *LLM*, *SDK*, *APIs*), a word with an inner capital (*LangGraph*,
*OpenAI*) or a word with a digit, dot, slash, plus or hash (*Node.js*, *S3*, *C#*); a lowercase
ordinary word ends a run. A hyphenated word that is name-shaped as a whole stays whole, so
*LLM-powered search* needs *LLM-powered* and a page naming only *LLM* does not back it; any other
hyphenated word is read part by part. Rule (c) never backs a head with a run that is one ordinary
capitalised word (*Production*, *Enterprise*, and each of the two in *Production & Enterprise
platforms*), unless the evidence carries that word capitalised somewhere other than a sentence
start. Matching folds case, hyphens and spaces, except that a capitalised run of four characters
or fewer is case-exact (*RAG* is not backed by *rag*, nor *Go* by *go*). So on a page that never
names them, *Claude API*, *Claude Agent SDK*, *OpenAI Agents SDK*, *Production LLM systems*,
*Enterprise LLM platforms* and *Enterprise platforms* FAIL, while *Claude Code agent skills* is
backed by *Claude Code* and *LLM-as-judge evals* by *LLM-as-judge*. A skills token with no line
above it is the thin claim an interviewer opens with (`ai-screener.md`, AI-engineer roles).

**L7.** The headline is the one place the positioning words may stand. They are the pieces of
§6's prefix, split at *&* or *and*, that are not a title §2 records (in the fixture, *AI
Engineering*), read
at runtime, never written into the code, and matched in any case, hyphenated, spaced or joined
(*AI-Engineer*, *AIEngineer*); a project entry's label may not carry them either. A prefix that
is only a held title has no positioning words, so L7 never bans a title the candidate holds. Each role title
must also be one the candidate held: the current role's `div.role` text before its first `|`, and
each prior role's `span.t`, must equal a title in one of §2's `### <Employer> — <Title> | <dates>`
headings, with case, spacing and *&* / *and* folded. `span.t` is read to its own closing tag, so
a nested `span.nb` hides nothing after it, and a prior role printed with no `span.t` FAILs closed,
as an empty one does. A title never held FAILs whatever its wording (*GenAI Engineer*, *AI/ML
Engineer*, *Artificial Intelligence Engineer*, *AI Engineering Lead*), and the FAIL note names
it. A ledger may also ban held-title wordings in §3, which B1 scans. **Known limit:** L7 checks
that a title is one §2 records, not that it was held at the employer it is printed under; a title
moved to another employer passes L7, and V-facts catches it against §2.

**L8 — the paragraph in the master's form.** Under the AI-first layout the projects paragraph
names technologies only, in the master's form: no project names, no descriptions, no labels. So the master's paragraph is the paragraph's vocabulary, and any
technology-like token a tailored paragraph carries that the master's lacks is one of two things:
a new fact the ledger backs and the master has not yet taken up, or a drift (a project name, an adjective, a figure). L8 cannot
tell them apart, so it warns and names each token; a reader checks it against §2. Tokens are
compared by stem with an acronym's plural folded (*APIs* is *API*); the capitalised first word
of a sentence (*Built*, *Also*), stop words and plain lower-case prose are never tokens, so a
lower-case name the master lacks (*pydantic*) is invisible to it. The master is `--master` or
the `*Master*.html` `cvlib.master_path` finds beside the source or in `<cv_dir>/source/`;
without one, or on a page with no paragraph, L8 is an asked-for SKIP. The master itself reads 0,
and so does a page carrying the master's paragraph verbatim.

**When the L rows SKIP.** A ledger whose §6 carries neither layout bullet sets no AI-first layout:
L1-L8 print SKIP with the note *the ledger sets no AI-first layout*, and the run is not
INCOMPLETE — exit 3 stays reserved for B1 and E4. `--legacy-layout` is an asked-for SKIP of all
eight that reads no §6, for an audit of a page built before §6's layout. Never on a draft or a
ship. Like every FAIL row, L1-L7 pass the untailored master the suite pins: on the AI-first
fixture master L4 reads one paragraph, the heading and the paragraph on page 1, and L6 reads 6
tokens, each backed. A master built before §6's layout fails them until it is redrafted, and
until then each draft is reordered into §6's order (SKILL.md Phase 1).

## ats.py rows on the current role and the text layer

| Id | Measures | Threshold | Kind |
|---|---|---|---|
| **A11** | bullets in the current role | **8–11** by default, or §6's `Current-role bullets: MIN-MAX` (`--bullets` overrides both): above the top FAILs, below the bottom warns | FAIL / WARN |
| **A11b** | words across the current role's bullets, beside the master's | ≤ 230 by default, or §6's `Current-role words: N` | WARN |
| **A7** | non-ASCII characters in the text layer, the em dash included | **== 0**: pure ASCII | FAIL |

Tailored CVs drift past the bullet range with A11 a WARN nobody reads, and they run far longer in
the current role than a hand-written CV does. Repair: merge two bullets that carry one fact, or
move one into a prior role or the projects section when its fact belongs there; an employer's
fact never becomes a project's.

## ats.py row A15: font text maps

| Id | Measures | Threshold | Kind |
|---|---|---|---|
| **A15** | glyphs whose font text map (ToUnicode) is a control character, read from the PDF bytes, not from pdfjs | **== 0** | FAIL |

From Chrome m156 (late October 2026) Helvetica Neue Bold's space glyph maps to U+000A. pdfjs
rebuilds lines by position, so every other row passed, while pdfminer and pypdf, the readers many
parsers use, printed each bold word on its own line: the name, the headline, the headings and the
role and date line. The template's `@font-face` "CV Sans" keeps regular text in Helvetica Neue
(or the next local sans) and sends weight 700 to Helvetica Bold. A draft
starts from the master, so it inherits the fix; an older source re-rendered for sending needs the
same CSS block first.

## Exit codes, and INCOMPLETE

`gate.py`, `ats.py`: **0** no FAIL · **1** at least one FAIL · **2** usage or ledger error (a
missing ledger is one, and so is a §6 layout bullet that is half-present, doubled or unparseable,
unless `--legacy-layout` leaves §6 unread, and a §3 Adjacency bans table O1 cannot read; `ats.py` also exits 2 when no source resolves, unless
`--no-source`) ·
**3 INCOMPLETE**, from `gate.py`: B1 or E4 was skipped without being asked to — the ledger parsed
to no bans, or the render failed. `ats.py` cannot reach 3 from its command line: a missing source
exits 2 first, and with `--no-source` its A3, A11 and A14 skips are asked for (the code exists for
callers of `check()`). `--no-render`, `--no-ledger-scan`, `--no-source` and `--legacy-layout` are
asked-for skips: they print loudly and never exit 3. L1-L7 never reach 3 either: on a ledger that
sets no AI-first layout they SKIP with a note (the layout rows, above). A FAIL outranks INCOMPLETE.
`coverage.py` exits 2 when fewer than five requirement lines parse from the ad, or, with
`--map <work>/map.md`, fewer than five rows from the Phase 2 map table (its columns are found
by their header words: `#`, *Requirement*, *term*, *Rank*, *Verdict*). In map mode each row's
*ad's own term* entries are its key terms, Rank and Verdict print on the row, the summary adds
`Rank 1-3: k/n MATCHED`, and an `absent` row whose term is on the page prints `CHECK`.

## Four measurement bugs — each silently produces a PASSING wrong answer

### Bug 1 — counting tags on raw HTML

`s.count("<strong>")` counts the literal string `<strong>` wherever it appears, **including inside
an HTML comment.** A source file carrying a commented-out block, a worked example, or a previous
run's note therefore reports more bold runs than it renders — or fewer of something else.

```python
s = re.sub(r"<!--.*?-->", "", open(path, encoding="utf-8").read(), flags=re.S)
```

**Strip comments before every count**, not only R2: serial commas, banned terms, `nb`-span counts,
all of them. Evidence this is not theoretical: the ledger's own §10 records a master `R2=7`; the
comment-stripped value was **6** (two bolds have since gone: 4 today, 5 raw). Note the corollary —
the recorded number was produced by the buggy script, so a run that "reproduces the recorded
value" is reproducing the bug. Re-measure; never calibrate against a recorded figure.

### Bug 2 — R6's denominator

```
overlap = |content_words(summary) ∩ content_words(bullet)| / |content_words(BULLET)|
```

The **bullet** is the denominator, because the question R6 asks is *how much of this bullet does the
summary restate*. Using the summary as the denominator roughly **halves every reading**, and the
error grows with summary length — so it is most wrong exactly where R5 is closest to failing. A 34%
reading computed the wrong way can be a 60%-plus true overlap. Same denominator for E1, with the
prior-role paragraph or the org line in the bullet's place.

### Bug 3 — R9's regex and the space the tag-strip leaves behind

Tag-stripping turns `CI/CD</span>;` into `CI/CD ;`. A pattern anchored on `\w;` then finds nothing,
and R9 reports 0/5 on a file that is 5/5 — a clean pass on the rule that was failing hardest.

```python
TEMPLATE = re.compile(r"\w\s*;")      # \s* is not optional
```

The general rule: every post-strip regex is written against the **stripped** text and tested on a
line that had a tag sitting on the boundary.

### Bug 4 — a relative path to headless Chrome

Chrome given a relative path treats it as a hostname, performs a DNS lookup, and writes a
**one-page, 116-character PDF with no error on stdout.** A source-only gate passes it, because the
HTML is fine. This happened once for real.

- Always an **absolute `file://` URL**, for the input, and an absolute path for the output.
- Always assert the render: `pages == 2`, and extracted character count within a sane band of the
  master's. **Any extraction under 2000 characters is a failed render, not a short CV** —
  `render.mjs` refuses it (exit 3) by default, and the 116-character figure is the whole tell.

## Banned-term scanning: boundaries, then a positive control

Two separate requirements, and skipping either produces a confident `CLEAN`.

**Word boundaries.** Every row below cost a real run.

| Pattern | Fires inside |
|---|---|
| `RAG` | cove**rag**e |
| `dash` | **dash**boards |
| `RDS` | standa**rds** |
| `Mongo` | **Mongo**lia |
| `lambda` | a Python keyword, in any code block or filename |
| `ecs` | Ex**ecS**tart, sp**ecs** |
| `he` | t**he**, t**he**n, ot**he**r |

And the opposite error, a pattern so tight it misses the real hit:

| Pattern | Misses |
|---|---|
| `1:1` | `1:1s` |
| `benchmark` | `benchmarks` |
| `vector databases` | *a vector database* |
| `fine-tuning` | *fine tuning* |

So: boundary lookarounds on both sides, plural-tolerant on the tail, singular-tolerant for a ban
written in the plural, and **acronym patterns stay case-sensitive** — the moment someone
case-folds, `RDS` eats `standards` and `ecs` eats `specs`. A term of four characters or fewer that
carries a capital is matched exactly; everything longer is case-insensitive.

**The positive control.** `gate.py --self-test` injects a sentence carrying each banned family and
asserts every pattern fires, then asserts that `coverage` / `dashboards` / `standards` produce zero
hits. Run it **every run**, before trusting a `CLEAN`. A scanner with a broken regex and a scanner
with nothing to find print the same word; only the control tells them apart. Its probes are built
from the parsed terms, so it cannot see a lost variant: `tests/ban_probes.tsv` holds hand-written
probes in both directions, `tests/ban_inventory.txt` pins every parsed entry (regenerate with
`python3 tests/run_tests.py --regen-inventory` after reading the diff). Both run on the fictional
fixture ledger.

## Order of operations

1. `gate.py` on the **source** — it renders by default and catches the silhouette.
2. `render.mjs` with absolute paths — assert pages and characters.
3. `ats.py` on the **rendered PDF**, with `--source` and `--jd <work>/jd.txt` — the text layer is
   the only thing an ATS ever sees, and without `--jd` A3 never checks the ad's own phrases.
   `--map <work>/map.md` builds A3's pool from the map's *ad's own term* column instead (the
   same filters, tagged `[map]`, the pool line reading `declared N / map N / inferred N`); given
   both, the map pool replaces the jd pool.
4. `singleton.py --declared <work>/declared.txt` before any cut is finalised.
5. Re-run 1–3 after **any** edit. A gate result describes a file, not an intention, and an edit
   invalidates it. A gate that passes proves the rules pass; it does not prove the edit happened.

## What a failing rule does NOT license

| Failing | Do not | Do |
|---|---|---|
| R5 | delete a fact | delete a restatement — which is R6's job anyway |
| R4 | shorten bullets into stubs, or add qualifiers | cut qualifiers from mid-length bullets or split a two-fact bullet, then check R4′ |
| R1 | replace pipes with commas | drop a segment, after grepping that its terms survive elsewhere |
| R2 | unbold the one number on the page | unbold the stack first; numbers and built things last |
| R6, E1 | paraphrase the summary into synonyms | change what the summary is *about* — a synonym swap loses the term the screener matches on |
| R10 | swap `owning` for `driving` | one of the three repairs above, varied across the page |
| E5, E6 | cut a fact to make a one-line bullet | split a two-fact bullet, drop qualifiers, or reorder |
| A11 | delete the weakest fact | merge two bullets that carry one fact, or move one out of the role |
| N1 | round the figure or move it into prose | remove it, or record it in §2 with the candidate's yes first |
| B1 | rephrase around the ban with a synonym | write the confirmed fact the §3 row names, or cut the claim |
| O1 | reword either bullet, or cut a fact, to break the match | reorder with `edit.py --move-li` so the two lines are not adjacent (or not in one bullet), then re-gate |
| L1 | reword the prefix or add a segment for the ad | restore §6's prefix verbatim; the ad's shape goes in the one per-ad segment |
| L2, L3 | drop an AI word into a sentence with no AI anchor | move an anchored AI fact into the slot, or report the gap |
| L4 | move the projects above the current role, or cut a fact to pull the heading and the paragraph's opening onto page 1 | cut qualifiers, or merge two current-role bullets that carry one fact |
| L6 | write a line whose only job is to back a token | drop the token, or carry its anchored fact in a line above |
| L7 | fold the positioning words into a held title (*AI Engineering Lead*) | the role line carries the title as held, verbatim from §2 |
| any | cut a term to zero occurrences | run `singleton.py` first. A load-bearing cut from 1 → 0 exits 1 unless `<work>/declared.txt` carries its `term: reason` line, and a vacated slot is **never** backfilled with a wider claim. |
