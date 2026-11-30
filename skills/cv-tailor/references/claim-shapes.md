# Claim shapes — what the gate cannot catch

Three categories of defect exist, and only two of them are automated.

| | Caught by | Example |
|---|---|---|
| Wrong **shape** | `gate.py` and `ats.py` — every rule `gate.md` lists | a four-segment headline |
| Wrong **string** | the §3 banned-term scan | a technology that is not in the ledger |
| Wrong **claim** | **nothing. A reader with the ledger open.** | everything below |

Every shape in this file was caught by a validator **after all nine original rules were green and the
banned-term scan reported CLEAN.** Each is built entirely from words that appear nowhere in §3, and
each asserts something §2 does not. A regex cannot see any of them — that is the definition of the
category, not a gap in the tooling.

**How to run the pass.** One sweep per shape over the whole page, in the order below — **not** one
sweep per sentence. Shapes 1–3 are per-sentence. Shapes 4 and 6 are per-**document** and are
invisible to anyone reading top to bottom once. Shape 5 is no longer a defect: it is the
bullet-order rule the page is checked against. Shape 7 is a measurement. A validator that
reads the page once, start to finish, finds 1–3 and misses 4 and 6 every time; that is the
recorded failure pattern.

**Wording that matches the ad is not a shape.** Under the rule "use the ad's words where true"
the ad's terms and phrases are carried wherever §2 supports them as written. Every shape below is a claim §2 does not make; none is a match with the ad.

---

## 1. Comparative claims about peers

**Looks like.** A clause positioning the candidate against an unnamed cohort: *"Most leads hand the
API off at a boundary"*, *"unlike most teams"*, *"where others stop"*, *"deeper than the title
usually implies"*. It reads as confident framing.

**Why a regex misses it.** Every word is innocent and no banned term appears. The claim lives in the
comparison, and a comparison has no lexical signature.

**Why it is a defect.** The ledger records what the candidate did. It never records what other
people do, so there is no line to trace the comparison to — and the comparison is unfalsifiable,
which makes it puffery to the screener as well. It loses on both audiences at once.

**How to test.** Flag every sentence containing a cohort word — *most, many, other, typical,
average, unlike, usually, where others* — or a comparative with no named baseline. For each, ask:
*which §2 line states what other people do?* There is never one. Delete the comparison and keep the
claim.

## 2. Standing hands-on constructions

**Looks like.** A present-tense claim of ongoing personal production work with no object:
*"still hand-builds the hardest services and owns their code paths"*, *"the core service is still
mine to write"*, *"stays in the code"*. It gets written every single time an ad says "hands-on".

**Why a regex misses it.** It is assembled from ordinary verbs. The defect is the *combination* —
present tense, plus a category instead of an object, plus no scope.

**How to test.** Does the clause name a **specific thing**, and does §2 credit the candidate with
building *that thing*? If the object is a category — *the critical systems, the hard problems, the
architecture* — it is this shape. The substitute is both honest and stronger: name the two or three
specific things §2 says were built, using §2's verb. A specific claim is checkable, which is exactly
why it is more persuasive than the sweeping one.

**Weight.** This shape has shipped in a real CV and was found afterwards. It is on this list because
it got through.

## 3. Metaphor asserting a competency the ledger does not record

**Looks like.** A vivid clause that reads as voice and decodes into a claim. *"The engineer who
stops needing the same note twice"* decodes to an individual-development outcome. *"Making the
systems you do not control agree with the ones you do"* decodes to data reconciliation. The
metaphor is doing load-bearing claim work while looking like personality.

**Why a regex misses it.** The claim's vocabulary is absent **by construction**. The banned term is
what the metaphor *means*, never what it says.

**How to test.** Translate every figurative clause into its literal claim, in one sentence, then
look that sentence up in §2, §3 and §5. If the literal version is banned or open, the metaphor is
banned. And note the corollary: **a CV has no room for a sentence that needs decoding.** If the
literal version is permitted, write the literal version — it reads better and it survives the room.

## 4. Implication by adjacency

**Looks like.** Two true sentences whose *placement* asserts a third. Observed: the AI bullets sat
immediately next to the employer's security description, at a company hiring for AI security. No
sentence claimed AI-security experience. The pair did. Other forms: a skills row whose neighbouring
tokens read as one stack; a prior-role line placed under a current-role bullet so its scope reads as
current; a number in bullet 4 that attaches itself to bullet 5's subject.

**Why a regex misses it.** There is nothing to match. Both sentences pass individually and the
defect lives in the whitespace between them.

**Why it is first-class here and not a stylistic nicety.** The AI screener is *exactly* the reader
that makes the inference — inference is what it does (`ai-screener.md`, behaviour 3). A human
scanning for twenty seconds often misses it; a model asked "what does this candidate do?" never
does.

**How to test.** Two checks.

- For each adjacent pair, and for the summary against bullet 1, write the implied third claim in one
  sentence. Each must be in §2.
- **Order independence:** if moving a bullet three positions changes what the page asserts, the
  assertion was coming from position, not content.
- **The seam the AI-first order creates** (when §6 sets it): the current role's last bullet sits directly above
  §6's projects paragraph. A personal build read as employer work is this shape; the word
  *personal* in the paragraph's opening clause is what breaks the inference (gate L4 finds it
  anywhere in the paragraph, so the opening is the drafter's job). Test the pair like any other.

**Fix by reordering, not rewriting.** The sentences were fine.

## 5. Bullet order: the ordering rule (retired as a defect)

*(This shape was once "Mirroring at the structural level": bullet order tracking the ad's
headings, or one bullet per requirement, counted as a defect even with zero n-gram overlap. The
rule "use the ad's words where true" retired it. The number stays so files that cite shape 5 for
the order still land here.)*

**The order.** Section order is the master's (or ledger §6's, when it sets the AI-first layout),
fixed for every ad. Inside the current role, and among
project entries where a page has them:

1. the evidence for the map's Rank 1-3 asks, in the top third (headline, summary, current-role
   bullets 1-3), strongest first;
2. then the lines that match the ad's other asks;
3. then the rest, by **evidence strength**.

The adjacency bans (ledger §3) and shape 4 still apply to every pair this order makes: where it
would place a banned pair, the ban wins and the next line moves up.

**No longer a finding.** Bullet order that tracks the ad's headings, and one bullet per
requirement. A validator still reports a Rank 1-3 ask whose evidence sits below the top third, and
a weaker line placed above a stronger one in the same tier.

`coverage.py` measures presence, not position, so it checks neither. The ship report's
`Top-third:` line checks the lead (SKILL.md Phase 6); this rule orders the rest.

## 6. Their stack listed back with the one missing item deleted

**Looks like.** The ad names five technologies, the ledger confirms four, and the headline or skills
row lists exactly those four, in the ad's order. **The deletion is the signal.** A reader holding
the ad sees the gap framed: the one absence becomes the only thing the list draws attention to. This
killed an otherwise-passing headline that had all nine original rules green.

**Why a regex misses it.** Every listed term is confirmed. Nothing is fabricated. The defect is the
**set**, relative to a document the scanner has never read.

**How to test.** Compare the CV's technology list against the ad's **as sets**. If the CV's list is
the ad's list minus one or two items, it does not ship. §6's first skills row gets the same test.
Three repairs, in order of preference:

1. reorder away from the ad's order, so the correspondence is not visible;
2. **add a confirmed technology the ad never mentions** — this is the one case where a
   confirmed-but-not-required term earns its place, because it is what stops the list reading as a
   checklist;
3. drop the list form entirely and put the terms in clauses.

## 7. R4 bought by amputation

**Looks like.** Nine bullets in a 22–30 word band plus two seven-word stubs. R4's standard deviation
clears 5.0 **entirely on the stubs.** The number is satisfied; the instruction behind it — *write
unevenly, like a person* — is not.

**Why a regex misses it.** This is not a regex failure. The statistic is computed correctly and it
measures the wrong thing.

**How to test.** R4′ — drop the two shortest bullets and recompute (`gate.md`). Observed split: bad
drafts 2.91–3.13, good drafts 4.66–5.03. Report it beside the master's R4′ measured on the same run
(`gate.py --master`), never beside a number copied from a file, and never as a bare verdict.

**And the shape generalises.** Whenever a gate rule is passed by an edit that made the document
worse, the measure needs a sibling. Two of the first four extended measures were born exactly this
way.

---

## Second tier: the six drift mechanisms

Smaller, each a real catch, and each producing a sentence that is *almost* the ledger's. These are
how a faithful-sounding paraphrase turns into a new claim.

| Mechanism | What happens | Test |
|---|---|---|
| **Verb creep** | the confirmed verb is upgraded one level: *set* → *authored*, *handled* → *absorbed*, *analysed* → *measured* / *benchmarked*, *uses* → *designs*. Each upgrade is a different claim, and the upgraded one is what an interviewer digs into. | quote the §2 verb beside the drafted verb. Identical or weaker, or it does not ship. |
| **The splice** | two confirmed facts fused into a third claim — a confirmed duty welded to a skills-row entry manufactures methodology ownership; a confirmed scope welded to a confirmed object manufactures a wider scope. | for each clause, count the §2 lines needed to support it. More than one ⇒ the clause asserts their conjunction, which is a new claim nobody confirmed. |
| **Scope widening** | a narrowly-scoped fact presented without its scope: a standard scoped to one project appearing as team-wide; a tool used in one place appearing in a row that reads as current across the stack. | the anchor's scope note travels with the fact. **A fact quoted without its ceiling is the mechanism by which the ceiling disappears.** |
| **The vacated slot** | a compound is split, one half is cut, and the gap is immediately backfilled with a wider word. **Vacated slots get backfilled** — a finished PDF once went out widened in exactly this way. | `singleton.py` before any cut; after any cut, re-read the surrounding sentence. Whatever moved into the gap is a new claim until proven otherwise. |
| **Count drift** | a singular scope turned plural, or a plural read as concurrent: *"ran the platform group"* in successive jobs became the headline *"8+ Years Running Platform Groups"*, read as several groups at once. *"Squads"* was written for one squad. It reached many CVs, and both validators passed it because the ledger's own line was plural. | for every leadership noun (team, squad, group, manager, org), count how many existed **at once** per §2, and match the number. A plural with no §2 count behind it is singular until the candidate says otherwise. B1 now fails the plurals §3 records; this test is for the next one. |
| **Reflected framing** | the ad's framing sentence applied to the candidate's own employer — *"where every millisecond of latency reaches the shopper"*. Every one of the **three drafts** of a single run carried it, and that is the signature: when independent drafters converge on a clause, it came from the ad, not the ledger. | any clause appearing in two or more independent drafts is presumed ad-derived. Grep it against `jd.txt`, then find its §2 line. Coming from the ad is not the defect; a clause §2 does not state about this employer is. |

And one more, now automated: **third-person drift.** *"standards she authored"* reads as though
somebody else wrote the CV. B1 fails on the third-person pronouns ledger §3 lists under Framing
traps, in the page body only, and the count must be zero. Write *the team's* instead, or recast the sentence.

---

## Two meta-rules

**Subtraction cannot fabricate — but it can delete a confirmed fact, and the gap gets filled.**
Every cut goes through `singleton.py`: a cut taking a load-bearing term from 1 occurrence to 0 is
refused unless `<work>/declared.txt` declares it with its reason, and a vacated slot is never
backfilled with a widened claim. Both halves are required; the check alone does
not help if the next edit fills the hole.

**A validator blocking something that sounds true is a signal to ask, not a permanent ban.** One
recorded case: a fact-checker correctly blocked a claim against the ledger as it then stood, and the
candidate later confirmed the claim directly, voiding the block. The right move is to put the
blocked item on the report's `Ask:` list with the exact question. The two wrong moves are writing it
anyway, and letting the block harden into a ledger prohibition that is not true — which has its own
cost, recorded in `ledger.md`.
