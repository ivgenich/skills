# The automatic AI screener — audience 2

An LLM reads the whole CV and scores it against the job ad. This is now standard at the companies
this skill gets pointed at, and **the CV must pass it.**

It is not a second name for the ATS. An ATS extracts text and matches strings. The screener
*reasons*: it works down the requirement list, sums the timeline, compares claims against each
other, and infers. A file can be perfectly parseable and still be scored to nothing, and the
reverse — a semantically excellent CV whose headings do not extract — fails before the screener
ever sees it.

| | ATS parser | AI screener |
|---|---|---|
| Input | the PDF text layer, nothing else | the whole document |
| Matching | string, exact | semantic, but **anchored on terms** |
| Reasoning | none | sums timelines, compares claims, infers from adjacency |
| Defeated by | a split word, a broken heading, a collapsing separator | a requirement it cannot find · a contradiction · puffery · an unintended inference |
| Forgives | any odd claim, any contradiction | most formatting damage |
| Covered by | ledger §6 · `ats.py` | this file |

The asymmetry is the point: each one forgives precisely what the other punishes. Neither substitutes
for the other.

---

## Six behaviours, and what each demands

### 1. It works down the requirement list

The cheapest implementation is: for each requirement, find the evidence, score what you found.
**Every requirement it cannot find, it scores as missing.** So the expensive failure is not a
missing fact — it is a *true* claim written in a synonym the model will not connect to the
requirement. That is a **silent loss**: no flag, no partial credit, just a lower score with nothing
in the document to show why.

**When the ledger confirms what the ad names, use the ad's own words for it, its terms and its
phrases** — once, in the place where it is true. The Phase-2 map's *the ad's own term* column
exists for this and nothing else.

Three things this is **not** a licence for:

- using the term where the ledger does not confirm it. §3 does not bend under screener pressure;
  a fabrication that scores well is still the thing that ends an interview.
- using it where the ledger confirms something **narrower**. A confirmed "uses X" does not become
  "designs X" because the ad asked for the latter. Carry the term; keep the ledger's verb and the
  ledger's object.
- using it repeatedly. A screener needs to find it once. The second occurrence buys nothing from
  this audience and costs with the human.

### 2. It checks internal consistency

The behaviour that most separates it from a keyword parser, and the one most runs under-weight.
Four checks it will perform without being asked.

**a. Dates against claimed totals.** It sums the date ranges and compares the total against any
years claim in the headline or summary. **Undated roles are a real cost, not a footnote:** a role
with no dates contributes **zero** to that sum, so the screener computes fewer years than the
candidate has and reads the years claim as *inflated* — strictly worse than reading it as merely
unsupported. `ats.py` A13 does the arithmetic: it prints the dated sum beside the claimed total,
and `ok` when the undated role headers cover the shortfall. Its line goes in the report as
printed; nobody re-derives or re-explains it. A role whose dates are a §5 question still ships as
that `Ask:`.

**b. Two statements that cannot both be true.** The usual form is scope widening in one place and
the honest version in another: a standard described as team-wide in the summary and as
project-scoped in a bullet. A human skims past it. A screener holding both sentences reads a
contradiction and discounts both.

**c. Seniority against the history.** A level claim the titles and spans do not support — and the
reverse, a title that outranks what the bullets describe. The bullets are the evidence; the
headline is the claim; the screener checks one against the other. **The positioning words are not
a title.** Title and tenure criteria are read from the dated role lines, not the
headline (research screeners-4), so §6's fixed prefix (the positioning words, then the own title)
is positioning: its evidence is the other four AI places, summary sentence 1 says where the AI
work happened, and the positioning words never appear as a held title on a role line (gate L7).
Role lines carry the titles held.

**d. Tense and standing.** Present tense on a completed initiative, or past tense on a standing
responsibility, produces a timeline the screener cannot place. The ledger's formatting section
already bans mixing both inside one bullet; the screener is why that matters beyond style.

### 3. It infers

Two true facts placed next to each other will be read as implying a third. This makes
**implication by adjacency a first-class defect rather than a stylistic nicety — the screener is
exactly the reader that makes the inference.** A human scanning for twenty seconds frequently does
not. An LLM asked "what does this candidate do?" always does.

Test: for every adjacent bullet pair, and for the summary against bullet 1, write in one sentence
the third claim a reader takes away. If that sentence is not in §2, **the adjacency is the defect**,
not either sentence. Full treatment in `claim-shapes.md`.

### 4. It is unimpressed by puffery

Unsupported superlatives and unfalsifiable adjectives are noise to a scorer: they occupy the space
where matchable evidence should be and contribute nothing. Some screener prompts penalise them
explicitly. This aligns exactly with the ledger's existing ban, so **on this axis there is no
tension at all** — the honest version is also the higher-scoring one.

Rule of thumb: if you cannot state the interview question that would check an adjective, it is
puffery and it comes out.

### 5. Some screeners run AI-generated-text detection

Which is the §9 gate, already mandatory — `gate.md`. The consequence worth drawing out: the gate is
not only about the human reader. A document that reads machine-made can be penalised **before** its
content is scored. *(The 2026 research found no ATS or screener vendor that documents
an authorship check (research screeners-7); the penalty on record is the human's (research
screeners-8). The gate stays mandatory: that reader is certain, and a detector is still possible.)*
The measured 2026 mechanism runs the other way: LLM screeners **prefer** LLM-written text (arXiv
2509.00462, Xu, Li and Jiang, v4 June 2026: a 67-82% preference, and an applicant whose text came
from the screener's own model 23-60% likelier to be shortlisted), while the penalty on record is
the human reader's. The §9 gate stays because the human decides. An ad line saying the company
uses AI tools to check applications for inconsistencies is a standard ATS disclaimer (Lever's
documented checks are identity, location, duplicates and a skills-vs-ad score): data to note in the
report, not a reason to change the page.

### 6. It reads the whole document

Nothing is safely buried on page 2. The last prior-role line is read with the same attention as the
headline, and the skills rows are read as claims rather than as decoration. The old instinct — put
the weaker phrasing late — is exactly backwards for this audience.

**Position still matters, to the human.** The screener finds the evidence for the ad's top asks
wherever it sits; a twenty-second scan finds it only in the top third of page 1. So the map ranks
the top asks, the merge leads with their evidence, and the ship report's `Top-third:` line says
where each one landed (SKILL.md Phases 2 and 6). Nothing weak anywhere, and the top asks first.

---

## Use the ad's words where true

Behaviour 1 pushes toward the ad's own wording, and the skill agrees: use the ad's exact words
wherever they are true, including its phrasing, not just single keywords. The limit is truth,
never style. Where §2 or a recorded session answer
(`jobs/<company>/confirmed_<date>.md`) supports a claim, write it in the ad's terms and phrases,
once, where it is true. The phrase must be true as written at the anchor's depth, scope, tense and
ownership; one that claims more (managing vs directed, teams vs one team, designed vs used,
production vs personal, years, scale, counts) is rewritten down to the anchor, keeping as many of
the ad's words as stay true. Wording that matches the ad is no longer a defect by itself.

| The ad says | Now allowed | Still banned, for truth |
|---|---|---|
| their own job title | the ad's words for concrete work the candidate does, in §6's one per-ad segment after the fixed prefix (the positioning words, then the own title). The own title usually carries the ad's keywords: **grep before assuming it does not.** | that title as the headline title or on a role line: the candidate never held it. Role lines carry the titles held; the positioning words never reach one (gate L7) |
| a technology inside a requirement sentence | the technology and the sentence's own phrase, where the ledger supports it as written | the requirement's wrapper (*experience with*, *familiarity with*, *ability to*, *proven track record*, *X+ years of* unless a Permitted number covers the years), and any verb or scope above the ledger's |
| a pattern as an adjective ("event-driven", "highly available") | the adjective where §2 states it as written and §3 does not ban it; otherwise the technologies that implement it | a §3 ban (`event-driven architecture` is one, unfalsifiable), and any adjective whose interview question has no §2 answer (behaviour 4) |
| a compound requirement ("X and Y experience") where the ledger confirms X only | X in the ad's words, at the ledger's scope | "X and Y" with Y quietly deleted, which **advertises** the gap. Y goes on the `Absent:` list |
| a soft requirement in its own words ("create clarity on priorities") | the confirmed duty, in the ad's words where §2 supports them | that phrase: §3 bans it as unfalsifiable filler. Other filler the ad says (*passionate*, a *Best Practices* headline segment) stays out too |

**How to test a phrase.** Read the ad's phrase as a claim about the candidate and find the §2 line
that states it at that depth, scope, tense and ownership. Found: carry it, once. Found narrower:
rewrite it down to the anchor, keeping the ad's words that stay true. Not found: the `Absent:` list,
never the page. Filler fails this test by construction, since no line states it.

---

## AI-engineer roles

When §6 sets the optional AI-first layout, it positions every CV as AI engineering, which puts it in the pile screeners and
interviewers now probe hardest (research screeners-9, pivot-7). The rules below are distilled from the 2026
research on AI-engineer CVs and screeners, each tagged with the finding it rests on, and each
changes what a drafter writes or a validator checks. Drafters get them pasted whole (SKILL.md
Phase 3).

1. **Name the technology and what was built, in one self-contained line.** A screener marks each
   must-have met or not met and cites the line that proves it; *built the gate* proves nothing
   once lifted out of its paragraph (research screeners-5). Generic AI claims and self-description
   are discounted against named systems (research pivot-13, screeners-10). Carry the ad's category
   word (agents, evals, retrieval, guardrails, tool calling) where the ledger supports it, and let
   the mechanism be the proof: ads ask in category words and almost never name a mechanism
   (research ads-23). **§6's projects paragraph is the exception: there the technology is the
   whole claim**: technologies, not project examples. The API each technology ran on scopes it, and the opening
   *personal* covers the rest. No sentence names or describes a project: no *a … service*, no
   *a … agent*, no project's status, no learning-project label and no *hand-run*, so an eval appears as the technology (*LLM-as-judge evals*) and never as a gate,
   which would need its status. A finding that asks for a named system or a label there is
   refused for that reason. The paragraph stays technologies only, so
   evidence of a public artifact (a repository, a package, a live endpoint) is a §5 question for
   the report, never a page edit.
2. **Evals are the strongest AI signal, and having none the strongest red flag** (research hiring-6;
   asked in 32 of the 45 sampled ads, research ads-2). An eval the ledger records is never the
   line cut for space, and never left to a skills token alone when the ad asks for evals. No eval
   figure goes on the page, not a case count, a pass rate or a score: the judge, pass^k and the
   gate are named as technology only, the gate with the status §2 gives it (the candidate's answer,
   recorded under §2's Permitted numbers: technology, not numbers). A judge's validation reaches
   the page only where §2 records it: interviewers ask how an LLM judge was checked against human
   labels (research hiring-6, pivot-5).
3. **Back every AI skills token with a line above it.** Long tool lists read as keyword stuffing
   (research hiring-5, pivot-13), and a keyword that cannot be defended on the first call costs
   more than it gains (research hiring-18). gate.py L6 enforces it on the first row; V-gate applies
   the same test to every AI token in any row. Once in the skills block and once in a line is
   enough: more matched terms do not raise the score (research screeners-2, screeners-3).
4. **Write against the AI-sounding CV.** Hiring managers, not software, punish it. The tells they
   name: unnatural phrasing, generic language, inflated descriptions, stock words (*leveraged*,
   *results-driven*), every bullet on one verb + task + metric + outcome template, and the ad's
   skill list in the ad's order (research screeners-8, hiring-14). Vary the AI lines' shapes like
   every other block's, and never order §6's first skills row as the ad lists it
   (`claim-shapes.md` shape 6).
5. **Keep the own title in the positioning line, and every held title on its role line.** Title
   and tenure criteria are read from the dated role lines (research screeners-4), and a title the
   employer never gave breaks references and background checks (research pivot-1, hiring-3). The
   per-ad segment describes the role's shape: never another title-like label (research hiring-4),
   and never one implying a team the ledger does not record (§3's ban on plural teams).
   Coding-assistant adoption is leadership evidence, not the proof behind the positioning words
   (research hiring-2), so summary sentence 1 says where the hands-on AI building happened. Gate
   L1 and L7.
6. **AI work sits under the entry where it happened, and nowhere earlier.** Employer AI workflow
   evidence goes in current-role bullets 1-3, where senior hiring weighs it above personal
   projects (research pivot-3, pivot-10). Personal AI work goes in the labelled projects section,
   never under an employer: one paragraph under its own heading that
   says *personal* where a job has its title, and no date range, so parsers keep it out of tenure
   (research hiring-3, screeners-12). Never add AI words to an earlier role: they read as
   retrofitted branding (research pivot-2). A single year lets a screener count AI years (research
   ads-19); a range ending in *Present* would read as a concurrent job, and gate L4 FAILs it.
7. **A production-depth must-have is not closed by wording.** Shipped or production AI is a
   must-have in most AI ads sampled (research ads-9, pivot-11), and a screener told to count
   on-the-job evidence scores personal work *not met* (research screeners-16, screeners-1). The
   anchor stays at its depth (SKILL.md Phase 2), and the ship report's `Referral:` line routes the
   CV through a person (research screeners-14): one instance of Phase 2's rule that every absent
   must-have gets a `Referral:` line, because 2026 screeners (LinkedIn Hiring Assistant's tiers,
   Workday HiredScore's grades) tier mechanically on each.
8. **LinkedIn matches the CV.** Recruiters cross-reference the two, and a title the employer never
   gave surfaces there (research pivot-1). Fraud tools check that the employment timeline is
   consistent (research screeners-12) and run identity checks that include the LinkedIn profile
   (research screeners-11), and LinkedIn's own assistant scores the profile against the same job
   (research hiring-15). The ship report's `LinkedIn:` line is a titles-and-dates check of the CV
   against the profile; the positioning words never become a LinkedIn job title (research
   pivot-1).

**Section order is §6's, not a per-ad choice.** The research splits on projects-first versus
experience-first for experienced people changing direction (research hiring-11); the ledger
records the choice, and an AI-first angle is emphasis inside it.

---

## The merge checklist

Run on the **merged** file, at Phase 5, before the final render. Every item has a command or a
written output; an item that is "probably fine" is not done.

| # | Check | How |
|---|---|---|
| 1 | **Coverage** | `coverage.py <final.html> <jd.txt>`. Every `confirmed` map row has a findable string. A row that does not is a silent loss: fix it, or move the row to `absent` and report it. Exit 2 means the ad did not parse (fewer than 5 requirement lines): fix the input, never read it as clean. |
| 2 | **Term fidelity** | For each confirmed row, the string present is the **ad's own term or phrase** where the ledger supports it as written, not a synonym. Grep the ad's words. |
| 3 | **True as written, no wrapper** | For each confirmed row carried in the ad's phrase, read the phrase as a claim: its §2 anchor states it at that depth, scope, tense and ownership, and the requirement's wrapper (*experience with*, *ability to*, *X+ years of*) is gone. A match with the ad's wording is not a finding by itself (2026-11-15). |
| 4 | **Date arithmetic** | Read `ats.py` A13's line: the dated sum, the claimed total, and `ok` when the undated role headers cover the gap. Never recompute or re-explain it by hand. |
| 5 | **Contradiction sweep** | List every claim appearing twice (summary + bullet, headline + bullet). For each pair, are the two scopes identical? A wider version anywhere contradicts the narrower one. |
| 6 | **Seniority support** | Name the three bullets that support the headline's level claim. Cannot name three ⇒ the headline is ahead of the evidence. For the positioning words, name the projects-section entry and the current-role AI bullet behind them; the role line keeps the held title (L7). |
| 7 | **Adjacency** | For each adjacent bullet pair and for summary-vs-bullet-1, write the implied third claim. Each must be in §2, or reorder. |
| 8 | **Puffery scan** | Every adjective on the page: state the interview question that checks it, or delete it. |
| 9 | **Whole-document read** | Read the last prior-role line and the skills rows as if each were the headline. Anything you would not put in the headline comes out. |
| 10 | **Gate** | Every `gate.py` and `ats.py --source --jd <jd.txt>` rule in `gate.md`, exit 0; exit 3 is INCOMPLETE, not a pass. AI-text detection belongs to this audience too. |
| 11 | **Top third** | For each Rank 1-3 map row, name where its evidence sits: the headline, the summary or current-role bullets 1-3. Anywhere else is a finding, and the merge reorders (`merge.md`, step 3). |
| 12 | **The five AI places** | The positioning line, summary sentence 1, a current-role bullet 1-3, the projects section and the first skills row each carry their anchor at the ledger's depth and label: gate.py L1-L6 check presence, never depth. Every AI token in any skills row has a line above it (AI-engineer roles, rule 3). |

**What a clean checklist does not prove.** It proves findability and consistency. It proves nothing
about truth: a confidently consistent fabrication passes all twelve. Truth is the facts validator's
charter, against §2 and `claim-shapes.md`.
