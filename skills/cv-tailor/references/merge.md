# The merge — where the CV actually gets good

## Validator disagreement is the normal case

**On most recorded runs the facts validator and the gate validator picked different drafts.** That
is not a failure of validation and it is not a tie to settle by vote. It is structural: the two
charters optimise different objectives, and the draft that reads best is usually the one carrying
the riskier claim — because the riskiest claim is also the most flattering sentence, which is why it
got written in the first place.

The procedural consequence: **you never "pick the winner". There is no winner.** There is a spine,
and there are parts.

When both validators *do* pick the same draft, that is **weak** evidence rather than strong: check
first that they actually ran different charters. A gate validator that drifted into fact-checking
produces agreement by duplication, and two correlated judges are one judge counted twice. Merge
anyway — see the record at the bottom of this file.

## Spine and parts

| **Spine** — from the factually safest draft | **Parts** — grafted from the best-reading draft |
|---|---|
| the claim set: which assertions the page makes | sentence rhythm and length variance |
| every verb, and every scope qualifier | bullet order after the lead: Rank 1-3 evidence in the top third, then lines that match the ad, then evidence strength (`claim-shapes.md` shape 5); step 3 fixes only the lead |
| the role blocks and what each one says, in §6's section order | the summary's wording; its content is the scope and the Rank 1-3 asks (`gate.md`), never a career story |
| the headline's claim — level, discipline; its prefix is §6's and never varies (L1) | the per-ad segment's wording, once the claim is fixed |
| the skills-row taxonomy | the shorter phrasing of a claim both drafts make. R4 variance comes from cutting, never from an added qualifier |
| anything a §2 anchor is attached to | connective tissue, punctuation, tense normalisation |

**A graft never carries a claim across.** If a sentence is wanted for its rhythm but asserts
something the spine does not, take the rhythm and rewrite the claim from the spine's anchor. The
moment a graft arrives with its own §2 anchor it is not a graft, it is a claim change, and it goes
back through the facts pass.

## The protocol

1. **Choose the spine: the draft with the fewest *facts* defects, not the fewest total defects.** A
   draft with six gate defects and zero facts defects is a better spine than the reverse. Gate
   defects are mechanical to repair; a facts defect requires re-deriving the claim, and re-derivation
   is where new fabrications enter.
2. **Build the defect union.** Every defect either validator named, each with its quoted line. Union,
   never intersection. A defect only one validator found is still a defect — they were looking at
   different things, which is the entire design.
3. **Graft parts only**, per the table above. **Then set the lead:** the evidence for every Rank 1-3
   map row goes in the headline, the summary or current-role bullets 1-3, strongest first, even when
   neither draft had that order. Reorder only. A Rank 1-3 row the spine has no evidence for stays a
   gap (`Absent:` or `Ask:`); the merge never writes a claim in to fill the top. When the spine's
   only evidence for a Rank 1-3 row sits in a prior role or a personal project, name it in the
   summary in §2's nouns with its scope (*in a personal project*); never move it into the current
   role. If the summary cannot carry it, the Top-third line reports it as prior role or project.
   **AI evidence, in §6's order** (when §6 sets the optional AI-first layout):
   the current employer's strongest AI fact sits in one of current-role bullets 1-3 (L3); AI work
   from a personal project is named in summary sentence 1 with its scope and listed in §6's
   projects paragraph, which follows the current role and starts on page 1: one paragraph, no
   per-project entry, the technology answering the highest-ranked AI
   ask first (then what matches the ad, then evidence strength, `claim-shapes.md` shape 5), and each technology
   inside the clause that carries its scope: the API it ran on. The opening *personal* covers
   the rest, with no learning-project label. It lists technologies only, in the master's form,
   and no sentence names or describes a project (`ai-screener.md` rule 1). A defect asking for a named
   system there gets a reasoned refusal. The paragraph never moves above the current role or among the prior roles, and work the ledger
   marks *interview only* never enters it (gate.py L4, L5).
4. **Repair the union.** Every defect gets an explicit fix, or an explicit reasoned refusal that
   goes into the ship report. Silence is not a resolution.

   4b. **Cut for length in the matching order.** A matching fact takes a bullet slot ahead of a
   non-matching one. When the merged page is over a cap (A11's current-role bullet range, 8-11
   unless §6 sets one; A11b's word cap, 230 unless §6 sets one, E4's 2 printed lines per bullet, two pages), read
   `coverage.py --map`'s `confirmed, not carried` line first, then cut in this order:
   (a) words inside lines; (b) lines and skills tokens that match no map row; (c) only then
   matching lines, the lowest-ranked and weakest first. A line carrying a `confirmed` map row is
   never cut while a non-matching line remains. §6's AI places (L1-L6, the AI-first layout) and
   the lead line are exempt. Merging two bullets that carry one fact, or moving a line into a
   prior role, comes before any cut (`gate.md`, the repair table). Each cut of a term a map row
   matches gets its `declared.txt` line: `length: no non-matching line left`, or a truth or
   adjacency reason. A validator's defect that a confirmed row was cut while a non-matching line
   stayed is repaired by restoring the row's line from a draft or the master and cutting the
   non-matching one.
5. **Assert every anchored edit matched.** Count occurrences before and after. Four replacements in
   one run silently matched nothing and were caught only by reading the rendered text back. **A gate
   that passes proves the rules pass; it does not prove the edit happened.**
6. **Re-measure from zero.** Nothing is inherited — not a gate number, not a page count, not a
   coverage result.
7. **Re-run the facts pass on the merged file.** Grafting creates defects that exist in neither
   input; the next section lists the ones that have actually occurred.
8. **Then, in order:** `singleton.py` against the master, `--declared <work>/declared.txt` (add
   this merge's deliberate off-ad cuts to it first) → `coverage.py --map <work>/map.md`, read for
   its two `confirmed,` lines (step 4b; a near-variant row goes into the ad's own words where
   true) → the `ai-screener.md` checklist → `render.mjs` → `ats.py --source <html> --jd
   <work>/jd.txt`.
9. **One repair pass** on whatever step 8 finds. Then stop.

## Defects the merge itself creates

Every row below happened, and none of them is present in either input draft. This is why step 6
exists.

| Seam defect | Symptom | Catch |
|---|---|---|
| **Duplication** | a term or a whole clause present twice after the graft | diff the merged text against both inputs; grep each grafted term's count |
| **Tense disagreement at the seam** | a grafted present-tense clause inside a past-tense bullet | read every merged bullet; §6 bans both tenses in one bullet |
| **R7 created by a graft** | a three-item list arriving with its serial comma intact | R7, re-run |
| **R2 summing over threshold** | each draft under 12, the union over it | R2, re-run. Bold counts **add**. |
| **B3 summing over a cap** | each draft under a register-word cap (*spanning*, *across*), the union over it | B3, re-run. Register counts add too |
| **A flattened silhouette** | grafted bullets even out to the same printed length | E5 and E6 on the re-render |
| **R6 regression** | the summary came from draft A and the bullet it now overlaps came from draft B | R6 **and** extended R6, against every bullet |
| **A third page** | a grafted bullet pushes the page count | the pages assertion on the render. **Never resolve it by amputation** — that is R4′'s failure mode. Cut in step 4b's order: a non-matching line goes before a matching one |
| **A new adjacency** | two sentences that were never neighbours now are | gate.py O1 (ledger §3's Adjacency bans table, read at runtime; no map copies its rules), then `claim-shapes.md` shape 4 over the merged order for the pairs no row names. Repair by reordering with `edit.py --move-li`, never by rewording |
| **A vacated slot** | the graft replaced a clause whose term appeared nowhere else | `singleton.py` |
| **Order drift** | a grafted block arriving in its own draft's section order, or the projects heading or its paragraph pushed onto page 2 | gate.py L4 and L5 on the re-render. L4 checks the heading and the paragraph's opening words on page 1; the rest may run onto page 2, ahead of the prior roles |

## Tie-breaks

- Anything **factual**: the facts validator wins. No exceptions, including when its alternative reads
  worse.
- Anything **stylistic**: the gate validator wins. **The lead is not stylistic:** step 3 sets which
  bullets open the role, and neither validator overrides it on taste.
- **The headline is never stylistic.** Its wording asserts level, scope and tenure, so choosing
  between two headlines is a facts decision even when both validators argue it on style. Only the
  per-ad segment is in play; §6's prefix is fixed (L1). On one
  run the gate validator's pick, "8+ Years Running Platform Groups", won as a style call. Its
  plural claimed several groups at once, which the candidate had never done.
- **The ad's own words against a synonym, both true at the anchor's depth: the ad's words win.**
  Not a style call: the screener connects one and may miss the other.
- **Disagreement about which kind it is: treat it as factual.** The asymmetry is deliberate — a
  stylistic loss costs a reader's attention, a factual loss costs the interview.
- A defect one validator found and the other explicitly refuted: fix it anyway when the fix is cheap
  and lossless — punctuation, reordering, a qualifier. Escalate only when the fix costs a fact.
- **Never average two phrasings into a third that neither validator saw.** The blended sentence is
  unvalidated, and it reads like neither draft. The rule is about phrasing. A new bullet **order**
  is not a blend when step 3 needs it. Rewriting a sentence to repair a named defect (an R10 tail,
  a Q1 range, a B3 word) is a repair, not an average: it keeps the spine's claim and is measured
  from zero.

## The record

**On every recorded run, the merge beat every individual draft.** Two consequences:

- **Never ship a draft unmerged because it passed.** Passing is the floor, not the goal.
- **Never merge toward the average.** The merge wins by taking the best of each, not by splitting the
  difference. A merged sentence that is milder than both inputs is a sign the merge went wrong.

## What the merge may not do

- Introduce a sentence that appears in no draft — unless it is the repair of a named defect **and**
  it traces to a §2 anchor or a row of `<work>/confirmed_<date>.md`.
- Cut a line carrying a `confirmed` map row while a line that matches no map row remains (step
  4b; §6's AI places and the lead line exempt).
- Raise N to resolve a disagreement. A third drafter is not a tie-break, and widening without an
  explicit number from the user is prohibited.
- Carry any number from either draft's report into the final report.
- Resolve a facts defect by deleting the last occurrence of a term.
- Change a role line's title. Role lines carry the titles held, and the positioning words stay in
  the headline (L7).
- Run more than one repair pass. If the merged file still fails after the repair pass, report the
  failing measure with its number rather than grafting again.
