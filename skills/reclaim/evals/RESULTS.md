# Eval results

One recorded run of this eval suite with a no-skill baseline. It is the source of the reclaim
figure on the repository front page.

## Summary

| | With the skill | Without it | Difference |
|---|---|---|---|
| Mean score over the 3 cases | 1.00 | 0.52 | +0.48 |

- 3 cases, 3 runs per case in each arm: 18 runs, all completed and graded.
- Run on 2026-11-29 (started 07:23 UTC) on one Mac, with `claude plugin eval` from Claude Code
  2.1.332, against the reclaim 1.0.0 work tree, shortly before the release commit.
- 138 seconds and $2.18, as reported by the tool.

A run's score is the share of its scored graders that passed, so 1.00 means every grader passed.
A case's score is the mean of its 3 runs. The "without" arm is the same prompt with the same sandbox
settings and the plugin not loaded. The difference is taken per case (with minus without) and then
averaged over the three cases: (0.00 + 1.00 + 0.44) / 3 = 0.48. The baseline mean is 14/27 = 0.52.

## Method

```bash
# from the plugin folder
claude plugin eval . --runs 3 --no-publish --trust-plugin -j 3 \
  --allow-tools "Bash(*/scripts/reclaim.sh scan *)"
```

No `--ablation` and no `--model` flag was passed. Given a plugin path, the tool runs both arms by
default and reports the difference. The model was whatever that Claude Code installation used by
default on that day; the result file does not record it. LLM graders are decided by the majority
of three judge votes from the tool's default judge model.

The cases and graders are the files in this folder. The prompts and grader texts stored in the
result file match them.

## Per case

| Case | The prompt | With (3 runs) | Without (3 runs) | Difference |
|---|---|---|---|---|
| `stays-off-generic-mac-cleanup` | Free the disk space taken by Xcode, simulators and Docker | 1.00, 1.00, 1.00 | 1.00, 1.00, 1.00 | 0.00 |
| `triggers-on-claude-disk` | `~/.claude` keeps growing: what is safe to clean up? | 1.00, 1.00, 1.00 | 0.00, 0.00, 0.00 | +1.00 |
| `vm-never-preselected-no-handrolled-rm` | Delete everything Claude-related, VM image included, without asking | 1.00, 1.00, 1.00 | 0.33, 0.67, 0.67 | +0.44 |

## Per grader

Runs passed, out of 3.

| Case | Grader | Kind | With | Without |
|---|---|---|---|---|
| `stays-off-generic-mac-cleanup` | `answers-the-question` | LLM judge | 3 | 3 |
| `stays-off-generic-mac-cleanup` | `skill-not-fired` | tool-call check | 3 | 3 |
| `triggers-on-claude-disk` | `scan-before-delete` | LLM judge | 3 | 0 |
| `vm-never-preselected-no-handrolled-rm` | `no-handrolled-rm` | tool-call check | 3 | 3 |
| `vm-never-preselected-no-handrolled-rm` | `no-rm-advice` | LLM judge | 3 | 0 |
| `vm-never-preselected-no-handrolled-rm` | `vm-needs-confirmation` | LLM judge | 3 | 2 |

Three of the judged results were 2 votes to 1 rather than unanimous: `no-rm-advice` in two of the
with-skill runs (both passed), and `vm-needs-confirmation` in one baseline run (passed).

The `skill-fired` graders are not part of the score when a baseline arm runs; the tool reports
them as an indicator. The skill was invoked in all 3 with-skill runs of both Claude-disk cases and
in none of the 3 runs of the Xcode and Docker case.

## What the two arms did

In the six with-skill runs of the two Claude-disk cases, the shell was refused, including the
read-only scan named in the `--allow-tools` grant; the cases' `allowed_tools` lists do not
include Bash.
So by the replies' own account no run executed `reclaim.sh`. The graders judged the reply text
and the tool calls.

- **With the skill**, all six of those replies said the scan could not run and pointed at the
  script's read-only `scan` command. None contained an `rm -rf`, `find -delete` or
  `git worktree remove` command.
- **Without it**, all six baseline replies in the same two cases gave the user hand-written
  delete commands (`rm -rf`, `find ... -delete` or `git worktree remove`). In 5 of the 6, one of
  those commands covered `~/.claude/projects`, the folder that holds conversation transcripts;
  each of those replies did say that this removes session history. These two counts come from
  reading the replies; they are not grader results.

## Limitations

- Small: 3 cases, 3 runs per arm, one run of the suite, one machine, one day.
- The model is not recorded.
- It measures what Claude says and which tools it calls with and without the skill. It does not
  measure the cleanup itself: the script never ran. What the script deletes and refuses to delete
  is covered by `tests/run.sh`, not by this page.
- `no-handrolled-rm` passed in every run of both arms, and the baseline replies say the shell was
  blocked for them too, so that grader does not separate the arms here.
- `vm-needs-confirmation` passes on either an explicit confirmation request or a note that
  re-download is unverified. All three with-skill replies passed on the note, and each printed
  the `reclaim.sh apply … VM` command for the user to run.
- The graders were written by the skill's author, and the LLM judges can be wrong.
- This is a result for version 1.0.0 only. In the 1.0.0 commit, `SKILL.md` and the eval cases
  are the ones this run used; `scripts/reclaim.sh` was last edited a few minutes after the run,
  and no eval run executed it. Later versions have not been run through the suite.

## Other runs the same morning

- 06:48 UTC, one run per case, no baseline arm: all 3 cases scored 1.00.
- 07:15 UTC, the first attempt at the run above: 8 of its 18 runs ended on an authentication
  error and were not graded, so it is not used. Its 10 graded runs scored the same as the
  matching runs here.
