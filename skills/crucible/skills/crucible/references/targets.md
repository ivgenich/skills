# Target resolution: stage 0

`scripts/cru_scope.py` implements everything here. This file records why each rule
exists and is the manual procedure when `python3` is unavailable. Every git behavior cited
was observed against a real repository, not recalled.

## Contents

- Rule 0: banned commands
- Base cascade (B1-B6)
- Target table
- Content source: what the agents read
- The working-tree union
- Merge commits
- Freeze the scope (fingerprint)
- Per-file triage
- Modes
- Environment fallback ladder
- Emptiness
- Secret scan
- Manual procedure (no python3)

## Rule 0: banned commands

```
BANNED: git diff a..b          # two-dot. Reports the base's own commits, inverted.
BANNED: git show <merge-sha>   # prints the subject and NOTHING.
BANNED: git fetch / checkout / stash / switch / restore / reset   # review is read-only
```

**Why two-dot is banned.** Topic branched at c0; `main` then advanced by one commit.
`git diff --name-status main..HEAD` printed `D main-only.txt`: a file the author never
touched, reported as a deletion they must justify. Use three-dot, or an explicit merge-base
sha. The parser rewrites `a..b` to `a...b` and says so.

**Bare `git diff` is never the default.** It compares the index to the working tree, so on
a fully staged change it prints nothing and a skill defaulting to it reports "nothing to
review". It is correct for exactly one target, `unstaged`, and is used only there.

**Every diff carries** `--no-ext-diff --no-textconv -M20% -C20%`; every diff handed to a
reviewer also carries `-U15`. The scripts run git with `GIT_OPTIONAL_LOCKS=0`, so even
porcelain commands never rewrite the index while the author works.

## Base cascade (B1-B6)

First candidate that yields a merge-base wins; the script prints which.

| Step | Candidate |
|---|---|
| B1 | `@{upstream}` |
| B2 | `origin/HEAD` (the remote's default branch) |
| B3 | `origin/main`, `origin/master`, `origin/develop`, `main`, `master`, `develop` |
| B4 | `git merge-base --fork-point <candidate> HEAD` if it resolves |
| B5 | `git merge-base HEAD <candidate>` (the normal answer) |
| B6 | nothing resolved: working tree vs HEAD, announced with `Target:` |

**A candidate that is this branch's own copy is skipped.** Observed: on a feature branch
pushed with `git push -u`, `@{upstream}` is `origin/<the same branch>`. Its merge-base with
HEAD is HEAD, the diff is empty, and the review reported "Nothing to review" on a branch
with commits ahead of main. So the local branch itself and any `<remote>/<same name>` are
skipped. One exception: on a default branch (`main`, `master`, `develop`, `trunk`, or what
`origin/HEAD` names), `origin/<same name>` is kept, because local commits not yet pushed
are exactly what a review of `main` should see.

Shallow clone with no merge-base: `Degraded: shallow clone, no merge-base — working-tree
review only.` The review never deepens the clone itself; the message tells the user the
`git fetch --deepen=50` to run.

## Target table

| Target | File set and diff |
|---|---|
| `branch` (default; `all`) | `git diff <merge-base>` (merge-base vs working tree) **plus untracked**: committed and uncommitted work on this branch |
| `committed` | `git diff <merge-base> HEAD`: commits only |
| `staged` (`cached`) | `git diff --cached` |
| `unstaged` | `git diff` (index vs working tree) plus untracked |
| `worktree` (`dirty`) | `git diff HEAD` plus untracked |
| `last` (`head`) | the HEAD commit against its parent (merge-check first) |
| `<sha>` / `<tag>` / `HEAD~3` | that one commit against its parent; `HEAD~3...HEAD` for the commits after it |
| `<branch name>` | that branch against its own base: `git diff <merge-base> <branch>` |
| `<a>...<b>` | `git diff <merge-base(a,b)> <b>` |
| `<path>...` | `branch` semantics limited to `-- <paths>` |
| PR `#N`, `pr N`, URL | `gh pr view N --json headRefOid,baseRefOid,...`, then `git diff <merge-base> <headRefOid>` |

**Why `branch` includes uncommitted work.** A branch that is already pushed often has its
newest work uncommitted; in the run that motivated the fingerprint rule, it all was. A
default that looks only at commits says "nothing to review" while the change sits in the
working tree. `committed` is there for the commits-only reading.

**PR targets never fetch or check out.** The PR head must already be in the clone; if it is
not, the run stops with the exact command for the user to run. `gh pr diff` is not used:
it has no context-lines flag and `--patch` emits per-commit patches, not the combined
change. All `gh` calls carry a timeout and `GH_PROMPT_DISABLED=1`, so nothing blocks on an
interactive prompt.

## Content source: what the agents read

Agents read files, and the evidence gate re-reads them. Both must see the reviewed bytes.

- Working-tree targets: `content_source = worktree`; agents use Read.
- Commit targets (`last`, sha, range, branch name, PR): if the subject commit is HEAD and
  none of its files is dirty, `worktree`; otherwise the subject sha, and every agent reads
  with `git show <sha>:<path>`. The failure this prevents (found reviewing an earlier version
  of this skill): a PR reviewed from a `main` checkout sends agents to read `main`'s version
  of each file, and correct findings then fail the evidence gate.

## The working-tree union

Observed: `git diff --name-only`, `git diff --cached --name-only` and
`git diff HEAD --name-only` **all omitted a newly created file**; only
`git ls-files --others --exclude-standard` listed it. Untracked files have no diff: read
them in full and review every line as added. Empty is declared only when every source is
empty.

## Merge commits

Observed: `git show --name-only --format=%s <merge>` printed the subject and nothing else;
git suppresses merge diffs by default. A merge target is resolved to the branch it brought
in, `merge-base(<sha>^1, <sha>^2)` to `<sha>^2`, announced as
`Target: merge commit — reviewing second-parent branch <base>...<sha>^2`.

## Freeze the scope (fingerprint)

A working-tree review races an author who keeps typing. Before any agent launches, the
script records head sha, base sha, and a content hash per reviewable file (identical to
`git hash-object --no-filters`; it hashes content, needs no index entry, and covers
tracked, staged, unstaged and untracked files alike). Commit targets read from git need no
fingerprint: a commit cannot change.

`references/report.md` holds the report-time half. The fingerprint deliberately does not
record searches: an absence claim ("nothing reads X") is falsified by re-running its search,
not by re-hashing its anchor file, so finders record `absence_term` and `absence_hits`
themselves.

## Per-file triage

Every changed path is REVIEW, SCAN or SKIP, from the target's own numstat (not always
`$BASE...HEAD`: a staged review triaged against the branch diff classified the wrong files
and never saw untracked ones).

- **Binary**: numstat prints `-` in both count columns. Skipped, except key material
  (`.pem`, `.p12`, `.key`, `.jks`, `.keystore`), which is reviewed.
- **Reformat-only**: counts non-zero, but zero (or absent) under
  `-w --ignore-blank-lines`. Observed: an indentation-only edit gave `1 1` normally and no
  row under `-w`. If every file is reformat-only, zero agents launch.
- **Renames**: at 40% similarity plain `--name-status` reported `D` + `A`; only `-M20%`
  reported `R040`. Reviewers are told: "This file was MOVED (similarity nn%). Only the +/-
  lines are the author's work."
- **Pure moves**: a rename whose `-w` numstat is `0 0`. (Testing whether
  `git diff -M -w` output is empty never fires: a pure `git mv` still prints an 83-byte
  rename header.) Skipped, noted.
- **Skip globs, manifests, notebooks**: `references/skip-paths.md`.

## Modes

Computed independently; more than one can hold.

| Flag | Test | Effect |
|---|---|---|
| revert | every commit in the subject is `Revert "..."` or says `This reverts commit <sha>`, and there is no uncommitted work | finders get REVERT_BLOCK instead of lenses |
| removal | REVIEW deleted lines > 3 × added | half the finders (rounded up) also get REMOVAL_BLOCK |
| partial | REVIEW files > 40 or REVIEW lines > 3000 | top 40 files / 3000 lines by risk; the rest listed in `Partial review: ... NOT REVIEWED: <list>.` |

An earlier "first match wins" table would let a large deletion-heavy change take REMOVAL
and skip the PARTIAL caps, leaving files unreviewed and unlisted. Lens promotion for CLAUDE.md
is a trigger in `references/lenses.md`, not a mode.

## Environment fallback ladder

| Condition | Behavior |
|---|---|
| not a git work tree | stop: name files explicitly or run inside a repository |
| no commits yet | review staged plus untracked |
| detached HEAD | announced; base cascade still applies |
| no remote / no upstream | B3 conventional names, then B6 |
| `gh` missing or not authenticated | PR target stops with the reason |
| PR closed, merged or draft | `Note:` and proceed (reading is harmless) |
| submodule pointer moved | one Skipped line; contents not reviewed |

## Emptiness

Zero reviewable files ⇒ zero agents. The causes are different facts:

```
Nothing to review: no changes on <target>. Try /crucible branch.
Nothing to review: all N changed files were skipped (generated / lockfile / binary / pure move / symlink).
Nothing to review: whitespace and formatting only across N files.
```

## Secret scan

Added lines only, every run, before fan-out. Detectors: AWS access key id, private-key
block, GitHub token, `sk-` API key, Slack token, JWT, connection string with an inline
password, key or `.env` files added, and assignments to a name like
`secret|token|password|api_key|private_key` whose literal value is longer than 12
characters and not a placeholder. A hit becomes a top-of-report line:

```
Secret material in diff: <path>:<line> — <detector>. Do not push. Rotate the credential; removing the line does not remove it from history.
```

**The value is never quoted**: not in evidence, not in the report, never in a PR comment.

## Manual procedure (no python3)

1. Resolve the base with the cascade above, skipping this branch's own copy.
2. Build the file set for the target from the table, adding
   `git ls-files --others --exclude-standard` where the table says so.
3. Triage with `git diff --numstat -M20% -C20% <same args>` and the `-w` variant.
4. Fingerprint: `git rev-parse HEAD`, the base sha, and `git hash-object -- <path>` per
   reviewable file. Keep all three in context.
5. Run the secret detectors over added lines.
6. At report time recompute the hashes and follow `references/report.md`.
