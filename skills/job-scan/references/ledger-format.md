# The fact ledger format

job-scan and cv-tailor read one file, the fact ledger. job-scan uses it to decide which job
requirements you meet; cv-tailor uses it as the only source of what a CV may say. This page is the
format both skills read. The same page ships in both skills (`references/ledger-format.md`), and
`scripts/ledgerfmt.py check` tests a ledger against it.

The ledger holds facts about you. Keep it on your computer, or in a private repository if you
schedule job-scan in the cloud. Neither skill writes it without your explicit approval of the
exact text (see "Writing the ledger" below).

## Where the ledger lives

Both skills look in the same places, in this order, and use the first one that applies:

1. A path given for this one call: cv-tailor's `--ledger` option or a `ledger=<absolute path>`
   token (job-scan passes this token when it hands a job to cv-tailor).
2. The environment variable `JOBSCAN_LEDGER`.
3. `ledger_path` in `<config>/profile.json`. A relative path is read from the config directory.
4. `<config>/ledger.md`.

The config directory `<config>` is `JOBSCAN_CONFIG_DIR` if it is set, else
`$XDG_CONFIG_HOME/job-scan`, else `~/.config/job-scan`.

Tailored CVs go to the CV folder, found the same way: a `cvs=<absolute path>` token, then
`JOBSCAN_CVS`, then `cv_dir` in `profile.json` (relative to the config directory), then
`<config>/cvs`.

When no ledger exists, both skills stop and say where they looked:
`no ledger at <path> (tried: ...). Run /job-scan setup or /cv-tailor setup`. Neither skill makes
up facts to fill the gap.

## File rules

- UTF-8 Markdown.
- Sections are headings of the form `## N. Title` at the start of a line: two `#`, one space, a
  number, a dot, then the title. Each number is used at most once.
- No other level-2 heading is allowed. Use `###` for anything inside a section.
- Anything before the first section (a `#` title, a note) is ignored. A ledger may begin directly
  with `## 2.`.
- Fenced code blocks (```` ``` ```` or `~~~`) are ignored by every reader, so a heading quoted
  inside a fence is not a section.
- A section runs until the next `## N.` heading.

## Sections

| § | Title | Required | Read by |
|---|---|---|---|
| 0 | The one rule | optional | people |
| 1 | Sources | optional | people, setup |
| 2 | Confirmed facts | **required**, not empty | job-scan, cv-tailor |
| 3 | Prohibitions | **required**; may hold only the empty marker | job-scan, cv-tailor |
| 4 | Positioning | optional | cv-tailor |
| 5 | Open questions | **required**; may be empty | job-scan, cv-tailor |
| 6 | Layout and page rules | optional | cv-tailor |
| 7-10 | Your own notes (titles, skills row, cover notes, CVs sent) | optional | cv-tailor |

### §1 Sources

One optional line records where §2 came from:

```
CV source: <file name> (imported YYYY-MM-DD)
```

### §2 Confirmed facts

The only facts either skill may use. job-scan accepts a requirement as met only with a quote
copied word for word from §2; cv-tailor writes no sentence that §2 does not support.

- `### Identity` with optional lines `Name:`, `Location:`, `Email:`, `Phone:`, `LinkedIn:` and
  `GitHub:` (cv-tailor builds the contact block from them), plus any summary facts.
- `### Skills` with rows shaped `- Area: skill, skill, skill`.
- One role heading per job:

  ```
  ### <Employer> — <Title> | <YYYY> – <YYYY or Present>
  ```

  The dashes may be em dashes (—) or en dashes (–). The facts of that role follow as `- ` bullets.
  A personal project gets a heading without the `|` part, for example
  `### Shelf Scout — personal project, 2023 – Present`.
- `### Permitted numbers` (optional): the figures a CV may print. Without it, cv-tailor's
  numbers self-test reports SKIP rather than failing. One figure per line, the value in
  backticks and an optional italic example of how it reads on a CV:

  ```
  ### Permitted numbers

  - `12+` (*12+ years building software*)
  - `nine` (*a team of nine engineers*)
  - `40%` (*cut build time by 40%*)
  - The dates above.
  ```

  cv-tailor's number gate reads every backticked value and nothing outside the backticks; a
  bare word value (`nine`) takes its unit from the italic example. So a figure it would not
  permit is a warning (`W12`): a line with figures and no backticks (a comma list such as
  `- 12 years, 9 engineers` permits nothing), a figure written only outside the backticks
  (``- `40%` (*in 3 months*)`` permits 40, not 3), or two figures in one value (`10-15%` reads
  as 10). A figure outside the backticks that repeats the value, as in the examples above, is
  fine; a word value counts as its digits (``- `seven` (*a team of 7 engineers*)``). A line with no figure, such as `- The dates above.`, is prose and is fine.
- The marker `interview only` on a line means: true, but talk about it, never write it.
- A line that ends with `(user-confirmed YYYY-MM-DD)` holds a fact you confirmed in a
  conversation rather than one printed on your CV.

These constructs record what is **not** true. They stay in §2 for context, but neither skill ever
quotes them as a fact:

- a table whose header starts `| Rejected | Why |`, every row of it;
- a column headed `Banned until it actually runs`;
- any sentence starting `Still NOT confirmed`.

### §3 Prohibitions

The section title must start with `Prohibitions`, and no other section may use that title. Bans
are tables:

```
| Never write | Why |
|---|---|
| **Elixir, Erlang** | Never used professionally. |
```

- The banned terms are the **bold** text of the first cell, split at commas. A first cell without
  bold is ignored by job-scan and only reported by cv-tailor (`W02`).
- An optional `Scope` column narrows where cv-tailor scans a ban: `page` (the default), `project`,
  `current`, one word of an employer named by a §2 role heading (for example `acme`), or
  `except-entry:<token>` (everywhere except the project entry whose name carries the token, for
  example `except-entry:shelf-scout`). Any other value is refused (`W10`).
- An optional `### Adjacency bans` table lists terms that must not sit next to each other.
- Dash items (`- **term** ...`) also count as rows.

An empty §3 holds exactly this line, so a reader can tell "nothing banned yet" from "the bans
were lost":

```
*(No prohibitions recorded yet.)*
```

### §5 Open questions

Items shaped `- [ ] question`. An item may end with `do not ask again`. Until it is answered, an
open question counts as not confirmed. The section may be empty, but its heading is required.

### §6 Layout and page rules (cv-tailor)

Lines cv-tailor reads; all are optional:

- `Current-role bullets: MIN-MAX` (default 8-11)
- `Current-role words: N` (default 230)
- `Suppress mobile evidence on non-mobile ads` (off unless the line is present)
- The AI-first layout: a bullet containing `Every CV leads` and a bullet containing
  `Section order, AI-first`. Write both or neither (`W11`).

## Checking a ledger

```
python3 scripts/ledgerfmt.py check <ledger.md> [--for job-scan|cv-tailor|both] [--cv-text cv.txt] [--json]
```

Exit 0 means no errors, 1 means errors, 2 means the file could not be read.

| Code | Kind | Meaning |
|---|---|---|
| F03 | error | a level-2 heading that is not `## N. Title` |
| F04 | error | a section number used twice, or a second section titled Prohibitions |
| F05 | error | §2 missing or empty |
| F06 | error | §3 missing, not titled `Prohibitions...`, or empty without the marker line |
| F07 | error | §5 missing |
| F08 | error | with `--cv-text`: a number in §2 that the CV text does not contain, on a line without `(user-confirmed YYYY-MM-DD)` |
| W02 | warning | a §3 row whose first cell has no bold term |
| W03 | warning | §2 has no role heading |
| W10 | warning | (`--for cv-tailor` or `both`) a Scope value cv-tailor cannot place |
| W11 | warning | (`--for cv-tailor` or `both`) one AI-first bullet without the other, or a doubled one |
| W12 | warning | (`--for cv-tailor` or `both`) a figure on a `### Permitted numbers` line that the number gate does not permit: no backticks on the line, a figure only outside them, or two figures in one value |

F08 treats any run of digits in §2 as a number, including the years of role headings and the
digits of a phone number. Digits inside a product name (`B2B`, `S3`, `OAuth2`) are skipped.

## Writing the ledger

Both setups draft a ledger from your CV with the rules in `references/ledger-from-cv.md`, then
save it in two steps:

```
python3 scripts/ledgerfmt.py stage <draft.md> --dir <private folder>
python3 scripts/ledgerfmt.py save --dir <private folder> --approve <sha12> --target <ledger path> [--replace]
```

- `stage` copies the draft into the folder as `ledger.draft.md` (folder mode 0700 with a
  `.gitignore` holding `*`, file mode 0600) and prints its `sha12`, the first 12 hex digits of
  its SHA-256, with any errors and warnings.
- The skill shows you the **whole** staged draft and waits for your explicit approval, typed
  after you have seen it. An approval given in advance, or silence, does not count.
- `save` writes the draft only if `--approve` matches the staged text exactly (`S02` otherwise),
  the draft has no errors (`S04`), and no ledger exists at the target (`S03`) unless you said to
  replace it and `--replace` is passed. A replaced ledger is first copied to
  `<ledger>.bak-YYYYmmddHHMMSS`. The write is atomic and the file mode is 0600.

The hash proves that the saved text is exactly the text you were shown. It cannot prove that you
said yes; asking and waiting is the skill's job, and both skills' instructions require it.
