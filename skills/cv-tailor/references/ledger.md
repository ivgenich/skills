# The ledger contract, and how to correct it

The ledger is the only factual basis. This skill never embeds a fact; it reads one.

**Why the split.** A skill that embeds facts goes stale the moment the candidate confirms something
new — and it goes stale *silently*. The next run writes a claim the ledger has since bounded, or
bans a technology the ledger has since confirmed. One file of facts means one place to correct and
one place to audit.

## The section contract

| § | Holds | What this skill does with it |
|---|---|---|
| **§0** | the one rule: every sentence traces to §2 | the whole skill is its enforcement |
| **§1** | file layout, the master source, the render and extract recipe | locate the master to start from. Where §1's recipe and `scripts/` disagree, **the scripts win** — they are the tested version |
| **§2** | **confirmed facts — the only permitted factual basis** | every map row's anchor, every sentence's provenance, and N1's list of the numbers a page may carry. An entry it marks *interview only* anchors nothing on a page. Its role headings (`### <Employer> — <Title> \| <dates>`) are the titles held, which `gate.py` L7 checks every role line against |
| **§3** | prohibitions, each one a real caught fabrication | B1's banned-term scan over every §3 table, scoped and plural-only rows included (Scope values below), plus the shapes in `claim-shapes.md` |
| **§4** | the process that works | superseded by SKILL.md's six phases. Read it for the reasoning; follow the phases |
| **§5** | **open questions — prohibitions until answered** | grep every draft against it; every open item the ad touches goes into SKILL.md Phase 2's one gap question, unless §5 marks it "do not ask again"; unanswered, it ships as `Ask:` |
| **§6** | ATS and formatting rules, learned the hard way, and the page layout | `ats.py`'s assertions; the master's CSS is where these actually live. Optionally, two §6 bullets set the AI-first layout: the one carrying *Every CV leads* (the positioning line's fixed prefix) and *Section order, AI-first* (the headings and the first skills row's label). `gate.py` L1-L7 read both, and L7 takes the positioning words from the prefix, up to its *&* or *and*. Both or neither: a ledger with neither gets L1-L7 SKIP, never INCOMPLETE. One bullet without the other, a doubled bullet, a lead bullet without its backticked `<prefix> \| <per ad>` string, or an order list without exactly one heading carrying *project*, one carrying *experience* on each side of it and one carrying *skill* with its `first row *<label>*`, is a ledger error, exit 2 (`gate.md`, the layout rows) |
| **§7** | per-role framings and phrasings proved by past runs | starting points for the Phase-3 angle menu |
| **§8** | transcription errors already fixed | do not reintroduce — and note its warning about trusting a *summary* of the ground truth |
| **§9** | the AI-smell gate | the reasoning behind `gate.md`'s rules. Where they disagree, `gate.md` and `gate.py` win; §9 says so itself |
| **§10** | what each employer actually holds | **not an input to drafting.** It is the interview-prep record, where a defect found after shipping gets written down, and one of the three places Phase 1's `Prior:` check reads for an earlier CV to the same company |

**On §7 specifically:** a recorded framing is a starting point, not a mandate. §7 contains at least
one tactic that a later section explicitly reverses, having been inferred rather than measured. Read
the whole ledger before trusting any single row of it.

**§3's Scope column** (its Scoped bans table) says where B1 scans a row. An unknown value is a
ledger error (exit 2).

| Scope | B1 scans |
|---|---|
| `page` | the whole page body |
| `project` | every section whose heading carries *project* and not *experience*: §6's projects section under the AI-first layout |
| `current` | the current role's block |
| an employer a §2 role heading names | every role printed under an org name carrying it |
| `except-entry:<token>` | the page body minus every project-section entry whose name carries the token, with case, hyphens and spaces folded (`demo-app` matches *Demo App*). No entry matches: the whole page, fail closed, which is every page in the AI-first layout's one-paragraph projects section. A plain string, a probe's, is scanned whole |

**A term §2 permits on one project entry only is enforced by an `except-entry` scope:** a drafter
writes it only inside that entry, and only beside the label that entry requires. In the
AI-first layout's one-paragraph projects section there is no entry to write it in, so it stays
off the page.

## Precedence, when the record disagrees with itself

1. **A newer explicit confirmation from the candidate beats everything**, including §2 and §3.
   One exception: when it contradicts a §3 ban recorded from the candidate's own earlier "no",
   or §2 Identity, ask once, then pick wording that stays inside the ledger.
2. **§3 and §5 beat §2's inferences.** A fact in §2 never licenses a claim §3 bans or §5 has open.
3. **§2 beats the original document on wording.** The original beats §2 only on facts that were
   *dropped* — the transcription-loss case. It does **not** win on wording the prohibitions have
   since tightened: applying "the original wins" mechanically reintroduces banned claims, and that
   was measured, not predicted.
4. **A tailored CV is never evidence.** It is derived from the ledger. One recorded failure: a
   ground-truth pointer resolved to a tailored derivative saved under a generic filename, so "verify
   against the original" meant checking the ledger against a document produced *from* the ledger.
   **Verify a ground-truth pointer by metadata** — producer, creator, creation date — never by
   filename.

## Reading the ledger

- **Read it in full, once.** A grep returns the fact without the scope note that bounds it, and the
  scope note is the part doing the work. The ledger runs past the Read tool's 2000-line default,
  and one default Read stops there: *in full* means paging with offset and limit through every
  page, to the last line. Count its lines first (`wc -l`); the sent-CV record sits at the end.
- **Never summarise the ledger into a subagent prompt.** Give the agent the absolute path and name
  the sections it must read itself, paging included. A summary drops the ceilings, and the ceilings
  are what stop the next sentence from inflating. §6's two layout bullets go into a drafter's
  prompt verbatim (SKILL.md Phase 3): verbatim is not a summary.
- **Every recorded number is a claim, not a measurement.** Re-measure. One recorded gate score in the
  ledger is off by one because the script that produced it had a counting bug (`gate.md`, bug 1) — so
  a run that "reproduces the recorded number" is reproducing the bug.
- Treat the ledger as the best available record **and** fallible: it has carried two provenance
  errors and at least one wrong measurement, every one of them found by measuring rather than by
  reading.

## The ceiling rule

**A confirmation of *use* is not a confirmation of the *sub-skills*.** "Works with X in a few
places" says nothing about designing, modelling, tuning, optimising, partitioning or migrating X.
Job ads spell those lists out explicitly, so a drafter is pulled, again and again, to upgrade *works
with it* into *architects and optimises it*.

So: **when a fact is recorded, record its ceiling in the same breath** — what the confirmation does
not cover. A fact recorded without a ceiling gets read as unbounded by the next run. That is not
hypothetical; it is the mechanism behind most of §3.

## The candidate's word, before it reaches §2

**An answer the candidate gives in a session is an anchor before it is a §2 line.** Each goes into
`jobs/<company>/confirmed_<date>.md`, one row per answer: the question asked, the reply verbatim,
the Permitted upper bound and the Ceiling. A validator treats a sentence that traces there exactly
as one that traces to §2. Each row also gets a `Propose:` §2 line, written only on an explicit
"yes ledger". Most of these answers come from the one gap question per ad (SKILL.md Phase 2).

**Use-level tokens.** When the candidate says they use a technology ("I use
it", "just say I use it", "it doesn't matter where"), that is the ceiling rule's *use*, and
nothing more:

- it is a skills-row token at use level; do not ask where or how;
- the words go verbatim into the confirmed file, with a `Propose:` §2 line;
- never a bullet, never under an employer, never a depth they did not state;
- when a repo audit found nothing for it, the report's `Interview risks:` says so once.

The `Propose:` line reads `Permitted: <technology> as a skills token, use level`, with a Ceiling
naming what it does not confirm: where, for how long, at what depth, under which employer.

Ask once, and only, when the answer would contradict the ledger: a §3 ban recorded from the
candidate's own earlier "no", or §2 Identity. Then the wording stays inside the ledger.

**`yes <place>` to a gap-question line** licenses the requirement's phrase, in the ad's words, at
that place: past tense unless the candidate says it continues, with no count, scale or depth beyond it. Years
or a number are not licensed by the answer: they reach a page only as a Permitted number (gate
N1), so they go to `Propose:` for "yes ledger".

## The correction protocol

Corrections happen on most runs. They are also the highest-risk write in the skill, because a wrong
correction becomes authoritative. Four steps, in order, none skippable.

1. **Verify first, in the source of truth** — the repository, the original document, the candidate's
   own message. **Never** from a CV, a previous run's output, or memory. A code-level claim is
   verified by reading the code; a date is verified against the document that records it.
2. **Record with provenance and a scope note.** Provenance: who said it or what file proves it, when,
   and the verbatim words where they exist. Scope note: what this does **not** confirm. Both, always.
   **When the candidate answers a multiple-choice question, record the full text of the option
   picked, not only its label.** The label is the asker's wording; the option's text is what was
   agreed to. Derive the Permitted wording from the option's content. There are no
   multi-select popups: the gap question is typed plain text, and a requirement in it may be in
   the ad's words. Record the requirement as asked beside the reply, and keep §2's Permitted
   wording to the fact confirmed: each later CV takes its own ad's words for it.
3. **Propose the §2 edit as a diff** — the exact lines to add or change, in place, under the heading
   they belong to.
4. **Write only on explicit confirmation from the user.** Proposing is free; writing is not.

```
Propose: §2 / <heading>
  Add:        <the fact, as the candidate or the file states it>
  Permitted:  <the strongest wording it supports: an upper bound, not text to paste>
  Ceiling:    does NOT confirm <Y>, <Z>
  Provenance: <who or what, when, verbatim words if any exist>
  Effect:     unblocks <requirement> on this ad; would have changed <n> earlier runs.
```

**Why `Permitted:` and `Ceiling:` are separate lines.** A §2 line written as a finished CV sentence
gets pasted: the same bullets then recur word for word across most sent CVs, and every pasted
ceiling reads like a disclaimer. The Permitted wording is the most a page may claim, recomposed
in each draft's own words; `gate.py` B4 warns when a Permitted string of five or more words reaches
the page verbatim. A Ceiling on its own line is the one the next run cannot miss.

### Why the protocol exists

**A correction that lives only in chat produces wrong bans later.** One recorded run banned a
technology on the ledger's authority that the candidate had in fact used; only the candidate's own
message in that session overrode it, and the ledger was still wrong when the session ended. The cost compounds
in both directions:

- an unrecorded **confirmation** becomes a false ban, and a false ban deletes a true claim from every
  future CV;
- an unrecorded **prohibition** becomes a repeated fabrication — which is how one wrong verb reached
  four employers before anyone noticed.

Neither is visible at the time. Both are cheap to prevent and expensive to find.

### Where a correction goes

| Kind | Section | Also |
|---|---|---|
| the candidate's answer in a session | `jobs/<company>/confirmed_<date>.md`, verbatim, first | a `Propose:` §2 line, written on "yes ledger" |
| a new confirmed fact | §2, under its role heading | with its ceiling |
| a newly bounded fact | §2, as a scope note beside the fact | and §3, if a specific wording is now banned |
| a new prohibition | §3, in the matching table, **with the reason** | the reason is what stops it being reverted later |
| a question this run needed answered | §5, under High or Medium value | with what answering it would unlock |
| a defect found in a CV already sent | §10 | with the honest answer to have ready |
| a measurement contradicting a recorded one | wherever the number lives | **with the command that measured it** — a number without its command is the next bug |

**A correction without a provenance line is not a correction. It is an assertion with better
formatting.**

## What this skill never does to the ledger

- write without explicit confirmation
- edit the ground-truth original
- delete a prohibition because this particular ad makes it inconvenient
- record a fact whose only source is a CV, a draft, or the skill's own earlier output
- silently fix a recorded number — a corrected number is written down together with the command that
  measured it
