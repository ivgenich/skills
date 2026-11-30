# Run job-scan as a cloud scheduled task

This guide moves the daily scan off your laptop and into a Claude Code
[cloud scheduled task](https://code.claude.com/docs/en/routines.md) (the feature was called
"routines"). The task runs on Anthropic-managed infrastructure at the time you pick, so it keeps
running while your laptop is closed.

Scheduled tasks are in research preview: behaviour, limits and the UI may change. Items this guide
could not confirm from the documentation are listed under [Not verified yet](#not-verified-yet);
your first **Run now** settles them.

## How it fits together

```
github.com/<you>/job-scan-data  (PRIVATE, yours)
├── .claude/settings.json        hooks, permissions, env for the cloud session
├── .claude/skills/job-scan/     the skill, vendored from the public repository at a release tag
├── config/                      your profile, watchlist, titles, locations, ledger
├── state/                       db.sql (text dump of the database), jd/, runs/, done/ ...
└── TASK_PROMPT.md               the scheduled task's prompt, kept under version control

github.com/ivgenich/skills       (PUBLIC) skills/job-scan: the method, no user data
```

Each run:

1. The scheduler starts a fresh cloud VM and clones **only your data repository**, from its default
   branch.
2. The data repository's `SessionStart` hook (`scripts/cloud/state_sync.py session-start`)
   rebuilds `state/state.db` from `state/db.sql` and points `/tmp/job-scan-data` at the clone, so
   `JOBSCAN_CONFIG_DIR` and `JOBSCAN_STATE_DIR` have fixed paths. On success it prints
   `job-scan data repo ready: …` into the session; on any failure it prints
   `JOB-SCAN STATE RESTORE FAILED: …`.
3. Claude follows the task prompt. Only when the session shows the `job-scan data repo ready`
   line does it invoke `/job-scan scheduled`, which reads the job boards, reads your job-alert
   mail through the claude.ai Gmail connector, updates the tracker page and sends the digest.
4. When Claude finishes, the `Stop` hook (`state_sync.py stop`) dumps the database back to
   `state/db.sql`, checks that the dump restores to the same rows, commits `state/` and pushes it
   to the default branch. The next run clones that commit.

`state/db.sql` is a plain SQL dump with two guard lines: a header that declares each table's row
count and an end marker. A restore that finds no header, no end marker or different counts
fails, so a truncated or emptied file never loads as a smaller history. A missing `db.sql` counts
as a first run only when no commit in the repository ever had one.

Nothing persists on the VM between runs. The data repository is the only memory.

## How a cloud run gets the skill

**Choice: vendor the skill into the data repository as a project skill
(`.claude/skills/job-scan/`), pinned to a release, with `scripts/cloud/vendor_skill.sh`.**

What the documentation says a cloud session loads:

| Option | What the docs say | Verdict |
|---|---|---|
| Declare the public skills marketplace and enable the plugin in the data repo's committed `.claude/settings.json` | "Marketplaces declared in your repo's `.claude/settings.json`: **No**, in an Anthropic-hosted environment. The session doesn't add the marketplaces a repository lists under `extraKnownMarketplaces`." ([cloud-environments: What carries over](https://code.claude.com/docs/en/cloud-environments.md#what-carries-over-from-your-setup)) | Does not work |
| Add the public skills repository as a second repository of the task | "A session with several repositories starts above the clones and reads only the `enabledPlugins` and `extraKnownMarketplaces` keys from each repository's `.claude/settings.json`, not permission rules, hooks, `env`, or other keys." ([settings: Settings in cloud sessions](https://code.claude.com/docs/en/settings.md#settings-in-cloud-sessions)); SessionStart hooks don't load from any repository in that case ([cloud-environments: Limitations](https://code.claude.com/docs/en/cloud-environments.md#limitations-in-cloud-sessions)) | Loses the hooks and permissions the run depends on |
| Add the plugin to your claude.ai account (claude.ai/customize/plugins) | "To use a plugin in a cloud session, add it to your claude.ai account … then start a new session." ([plugins: Install, Cloud session tab](https://code.claude.com/docs/en/plugins/install.md#install-a-plugin)) | Possible, but unpinned (the run uses whatever version the account has) and plugin skill hooks in scheduled runs are unverified here |
| Commit the skill to the data repo's `.claude/skills/` | "Your repo's `.claude/skills/` … **Yes**, part of the clone"; "`.claude/settings.json` hooks and permission rules: **Yes**, in a session with one repository" ([cloud-environments: What carries over](https://code.claude.com/docs/en/cloud-environments.md#what-carries-over-from-your-setup)); "For cloud sessions, you can instead commit the skill to the repository's `.claude/skills/`" ([skills: Skills in Cowork and cloud sessions](https://code.claude.com/docs/en/skills.md)) | **Chosen** |

Vendoring keeps the task to one repository, so the data repository's `.claude/settings.json`
(hooks, permissions, `env`) applies in full, and the skill version a run uses is the one you
reviewed and committed. The cost is one command when you upgrade (see
[Updating the skill](#updating-the-skill)). A git submodule would also pin the version, but
the documentation does not say whether the cloud clone fetches submodules, so this guide does not
rely on one.

The vendored skill is invoked as `/job-scan` (a plugin install would name it `/job-scan:job-scan`).

## 1. Create the private data repository

Create a **private** GitHub repository, for example `job-scan-data`, and clone it locally.

```bash
git clone https://github.com/ivgenich/skills.git
cd skills && git checkout job-scan-v1.0.1 && cd ..   # job-scan's release tags are job-scan-v<version>
bash skills/skills/job-scan/scripts/cloud/vendor_skill.sh skills/skills/job-scan job-scan-data
```

Then add, in the data repository:

**`config/`**: your own configuration (copy `config.example/` and edit it; every file is described
in [CONFIG.md](CONFIG.md)), including your fact ledger at the path `profile.json` names.
Never commit the setup folders `config/cv-source/` (the CV you imported) and `config/setup/` (the
staged ledger draft): setup gives each its own `.gitignore` holding `*`, and the `.gitignore`
below lists them again. Keep tailored CVs out of the data repository too; if your `cv_dir` is the
default `config/cvs/`, the `.gitignore` below covers it.

**`state/`**: empty for a new user (the first run is a baseline). If you already ran job-scan
locally, copy your durable state in, without the binary database or run-time files:

```bash
STATE_SRC="$HOME/.local/state/job-scan"          # your local JOBSCAN_STATE_DIR
mkdir -p job-scan-data/state
rsync -a --exclude 'state.db*' --exclude '*.bak*' --exclude '*.tar.gz' --exclude 'logs/' \
  --exclude 'fence.json' --exclude 'run.flag' --exclude 'run.lock/' --exclude 'postrun/' \
  --exclude 'runs/*/capture/' --exclude 'runs/*/bodies/' --exclude 'runs/*/guard/' --exclude 'runs/*/pull/' --exclude 'runs/*/in/' \
  "$STATE_SRC/" job-scan-data/state/
# a consistent copy of the database through SQLite's backup API (only while no run is active)
python3 - "$STATE_SRC/state.db" job-scan-data/state/state.db <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
dst = sqlite3.connect(sys.argv[2]); src.backup(dst); dst.close(); src.close()
PY
python3 job-scan-data/.claude/skills/job-scan/scripts/cloud/state_sync.py dump --state job-scan-data/state
rm job-scan-data/state/state.db
```

**`.gitignore`**:

```gitignore
state/state.db
state/state.db-*
state/.tmp-*
state/.restore-*
state/run.flag
state/fence.json
state/postrun/
state/run.lock/
state/logs/
state/runs/*/capture/
state/runs/*/bodies/
state/runs/*/guard/
state/runs/*/pull/
state/runs/*/in/
config/cv-source/
config/setup/
config/cvs/
*.bak
*.bak-*
*.tar.gz
.claude/settings.local.json
.claude/skills/.vendor.*
__pycache__/
.DS_Store
```

**`.gitattributes`**: never let git text-merge two database dumps.

```gitattributes
state/db.sql -merge
```

The Stop hook already refuses to rebase over a remote that changed `state/` (see
[Where the state is committed](#where-the-state-is-committed-and-branch-protection)); this line
keeps any other merge, yours included, from splicing two dumps together.

**`.claude/settings.json`**: read by the cloud session because the task has one repository.

```json
{
  "env": {
    "JOBSCAN_CONFIG_DIR": "/tmp/job-scan-data/config",
    "JOBSCAN_STATE_DIR": "/tmp/job-scan-data/state"
  },
  "permissions": {
    "allow": [
      "Skill(job-scan)",
      "Read",
      "Edit(//**/runs/*/in/*.json)",
      "ToolSearch",
      "ArtifactData",
      "mcp__claude_ai_Gmail__search_threads",
      "mcp__claude_ai_Gmail__get_thread",
      "mcp__claude_ai_Gmail__send_message"
    ],
    "deny": [
      "WebFetch", "WebSearch", "Agent", "Artifact", "NotebookEdit",
      "SearchPlugins", "SuggestPluginInstall",
      "Bash(git *)", "Bash(gh *)", "Bash(curl *)", "Bash(wget *)",
      "mcp__claude_ai_Gmail__get_message", "mcp__claude_ai_Gmail__list_labels",
      "mcp__claude_ai_Gmail__download_gmail_attachment",
      "mcp__claude_ai_Gmail__create_draft", "mcp__claude_ai_Gmail__update_draft",
      "mcp__claude_ai_Gmail__delete_draft", "mcp__claude_ai_Gmail__get_draft",
      "mcp__claude_ai_Gmail__list_drafts",
      "mcp__claude_ai_Gmail__forward", "mcp__claude_ai_Gmail__reply",
      "mcp__claude_ai_Gmail__trash_message", "mcp__claude_ai_Gmail__trash_thread",
      "mcp__claude_ai_Gmail__untrash_message", "mcp__claude_ai_Gmail__untrash_thread",
      "mcp__claude_ai_Gmail__mark_message_spam", "mcp__claude_ai_Gmail__mark_thread_spam",
      "mcp__claude_ai_Gmail__unmark_message_spam", "mcp__claude_ai_Gmail__unmark_thread_spam",
      "mcp__claude_ai_Gmail__label_message", "mcp__claude_ai_Gmail__label_thread",
      "mcp__claude_ai_Gmail__unlabel_message", "mcp__claude_ai_Gmail__unlabel_thread",
      "mcp__claude_ai_Gmail__update_message_labels",
      "mcp__claude_ai_Gmail__create_label", "mcp__claude_ai_Gmail__update_label",
      "mcp__claude_ai_Gmail__delete_label",
      "mcp__claude_ai_Gmail__apply_sensitive_message_label",
      "mcp__claude_ai_Gmail__apply_sensitive_thread_label"
    ]
  },
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "timeout": 120,
      "command": "/usr/bin/python3 \"${CLAUDE_PROJECT_DIR}/.claude/skills/job-scan/scripts/cloud/state_sync.py\" session-start"}]}],
    "Stop": [{"hooks": [{"type": "command", "timeout": 300,
      "command": "/usr/bin/python3 \"${CLAUDE_PROJECT_DIR}/.claude/skills/job-scan/scripts/cloud/state_sync.py\" stop"}]}]
  }
}
```

The deny list names every other tool the claude.ai Gmail connector offers, read-only ones
(`get_message`, `list_labels`, drafts, attachments) included: only the three the skill uses stay
open. If the connector gains a tool, deny it too. Why each part is there:

- **`env`**: the clone's absolute path is not documented, so the SessionStart hook links the fixed
  path `/tmp/job-scan-data` to `$CLAUDE_PROJECT_DIR`, and these variables point there. The hook
  also links the XDG defaults (`~/.config/job-scan`, `~/.local/state/job-scan`) to the clone, so
  state still lands in the repository if the `env` block were not applied.
- **`allow`**: a scheduled run starts in [auto mode](https://code.claude.com/docs/en/permission-modes.md);
  an allow rule resolves a call before the classifier sees it, and an allow-listed connector tool
  such as `send_message` is not reviewed by the classifier. Since 1.0.1 the skill's own
  `allowed-tools` no longer lists `send_message` (a manual send asks first), so this rule is what
  lets the unattended run send its digest; keep it. There is **no Bash rule here on
  purpose.** Every command the skill gives Claude is exactly
  `python3 "${CLAUDE_SKILL_DIR}/scripts/jobscan.py" <subcommand> …`, and the skill's own
  `allowed-tools` carries the one matching rule, `Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/jobscan.py" *)`.
  Claude Code substitutes `${CLAUDE_SKILL_DIR}` in that rule
  ([skills](https://code.claude.com/docs/en/skills.md)), so it matches the real path wherever the
  clone lands. A settings-file rule gets no such substitution, and the clone's absolute path is
  not documented, so a literal path here would be a guess. A broad `Bash(python3 *)` would not
  help either: auto mode drops wildcarded interpreter rules. If the first run shows a `jobscan.py`
  call that prompted or was blocked, copy the exact path from the transcript into an allow rule
  `Bash(python3 "<that path>" *)` (see the checklist). The skill's run guard (its `hooks:`) is the
  real fence: during a run it allows only the skill's own commands, queries and recipient.
- **`Edit(//**/runs/*/in/*.json)`**: the run hands JSON to `jobscan.py` as files: the Write tool
  creates `state/runs/<run>/in/<name>.json` and the command reads it with `--file`, because Claude
  Code refuses a Bash heredoc holding braces and quotes. An `Edit(...)` path rule is what lets the
  Write tool create a file without a prompt (a `Write(...)` rule does not, in Claude Code 2.1.332);
  the `//**/` form matches whatever absolute path the clone has, through the `/tmp/job-scan-data`
  link or not. The wildcard is acceptable here because the cloud session holds only this
  repository; the skill's own `allowed-tools` is anchored to the local default folders
  (`~/.local/state/job-scan/runs/*/in/*.json`), so it does not cover the clone. During a run the
  guard allows Write only directly inside that run's `in/` folder, and `jobscan.py` deletes each
  payload file once read.
- **`deny`**: no web access, no subagents, no artifact publishing, no git from the model (the Stop
  hook commits, deterministically), no Gmail writes beyond the one digest, and no Gmail reads outside `search_threads`/`get_thread`.
- **`hooks`**: hooks run outside the model, so they never wait for a permission prompt. The Stop
  hook never exits 2 (that would keep the session going). It also reports `guard: active` when
  the skill's run guard wrote its folder for this run, `guard: absent` when it did not.

These rules also apply if you open the data repository in Claude Code on your laptop. Don't run
`/job-scan` from inside the data repository locally: `JOBSCAN_*_DIR` would point at `/tmp/job-scan-data`,
which only the cloud hook creates.

Commit and push everything, including `state/db.sql`.

**Optional, UNVERIFIED: deny instead of waiting.** A run that hits a permission prompt waits until
someone answers. Claude Code has a key that denies such calls instead,
`permissions.denyInsteadOfPrompting` ([permissions](https://code.claude.com/docs/en/permissions.md)),
and it is honoured only from user or managed settings, not from the repository. A cloud
environment's setup script runs as root before Claude Code starts and can write the user file.
Whether a scheduled run reads it has not been tested; check the first run's transcript.

```bash
#!/bin/bash
mkdir -p ~/.claude
printf '%s\n' '{"permissions": {"denyInsteadOfPrompting": true}}' > ~/.claude/settings.json
```

## 2. Give the cloud access to the repository

The task clones a private repository, so your claude.ai account needs GitHub access to it: install
the Claude GitHub App on the repository, or run `/web-setup` in the CLI to share your `gh` token
([GitHub authentication options](https://code.claude.com/docs/en/claude-code-on-the-web.md#github-authentication-options)).
Pushes go through Anthropic's GitHub proxy, which keeps your token outside the VM and refuses
branch deletions and tag pushes but not pushes to an ordinary branch
([GitHub proxy](https://code.claude.com/docs/en/cloud-environments.md#github-proxy)).

## 3. Create a cloud environment

At claude.ai/code, create an environment for this task (or edit one you use only for it). Set
**Network access** to **Limited** and paste the hosts below into **Allowed domains**, one per line
([Allow specific domains](https://code.claude.com/docs/en/cloud-environments.md#allow-specific-domains)).
**Allow package managers** can stay unchecked: the skill uses the Python standard library only, and
GitHub and the Gmail connector take their own routes that don't go through this list. No
environment variables and no setup script are needed.

These are every host the skill's code fetches. All requests go through one function in
`scripts/feeds.py`; the `suggest-boards --probe` maintenance command uses the same hosts:

```text
boards-api.greenhouse.io
api.lever.co
api.eu.lever.co
api.ashbyhq.com
apply.workable.com
www.comeet.co
api.smartrecruiters.com
*.myworkdayjobs.com
```

| Host | Used for |
|---|---|
| `boards-api.greenhouse.io` | Greenhouse board API |
| `api.lever.co`, `api.eu.lever.co` | Lever board API (US and EU hosting; keep the EU one only if a board has `"eu": true`) |
| `api.ashbyhq.com` | Ashby job-board API |
| `apply.workable.com` | Workable widget API |
| `www.comeet.co` | Comeet careers API (uid and token from the watchlist; the careers page itself is never read) |
| `api.smartrecruiters.com` | SmartRecruiters postings list and detail |
| `*.myworkdayjobs.com` | Workday: each board is its own host, `<tenant>.<wdN>.myworkdayjobs.com` (see below) |

Notes:

- **Workday wildcard.** The documentation says a leading `*.` "matches every subdomain"; a
  Workday host sits two labels below `myworkdayjobs.com` (`acme.wd5.myworkdayjobs.com`). If the
  first run shows Workday boards failing with a blocked-host error, replace the wildcard with each
  board's exact host, built from its watchlist slug `<tenant>/<wdN>/<site>` as
  `<tenant>.<wdN>.myworkdayjobs.com`.
- **Hosts that are only stored, never fetched**: `job-boards.greenhouse.io`, `jobs.lever.co`,
  `jobs.eu.lever.co`, `jobs.ashbyhq.com`, `jobs.smartrecruiters.com`, `www.comeet.com` and
  `www.linkedin.com` appear in the digest and on the tracker as links. job-scan never opens
  LinkedIn or a careers page, so they need no allowlist entry.
- **Redirects.** Python follows HTTP redirects. If a board moves and redirects to a new host, the
  run's `collect-ats` result lists that board as failed with a network error; add the new host.
- **Not needed**: `api.anthropic.com` (Claude Code's own traffic is always allowed), GitHub, the
  Gmail connector and the tracker page (connector and artifact traffic go through Anthropic).
- **LinkedIn** reaches job-scan only as job-alert email, read through the Gmail connector.

## 4. Create the scheduled task

At [claude.ai/code/routines](https://claude.ai/code/routines) (or **Scheduled** in the desktop
app), click **New task**:

- **Account.** A task belongs to one claude.ai account and runs as you. Use the account whose
  Gmail connector reads the mailbox your job alerts reach, and which owns the tracker page.
- **Prompt**: the text below, verbatim. Keep a copy in the data repository as `TASK_PROMPT.md`.
- **Repository**: the data repository only.
- **Not inside a project.** Create the task on its own, not as a thread of a claude.ai
  [project](https://code.claude.com/docs/en/claude-projects.md): a project's cloud threads don't
  apply a repository's `.claude/settings.json` hooks, permission rules or `env`
  ([Settings in cloud sessions](https://code.claude.com/docs/en/settings.md#settings-in-cloud-sessions)),
  so the state would never be restored or saved. The prompt below then refuses to run.
- **Cloud environment**: the one from step 3.
- **Connectors** (under Advanced settings): every connected connector is included by default.
  Remove all except Gmail.
- **Trigger**: Schedule. For a fixed local time on your work days, choose **Custom** and enter a
  cron expression with a `CRON_TZ=` prefix, for example `CRON_TZ=America/Chicago 5 7 * * 1-5`
  (07:05, Monday-Friday) or `CRON_TZ=Asia/Jerusalem 12 9 * * 0-4` (09:12, Sunday-Thursday).
  Without the prefix the hours are UTC. Pick a few minutes past the hour: a run set exactly on
  the hour can start several minutes late
  ([Add a schedule trigger](https://code.claude.com/docs/en/routines.md#add-a-schedule-trigger)).
  Set profile.json `work_week` and `schedule_time` to the same days and time: the tracker page's
  "no scan since" notice and the digest's `Missed:` line go by them, not by the cron.

The prompt:

```text
Run the job-scan skill once, unattended: /job-scan scheduled

This is a scheduled run and nobody is watching. Rules for this session:
1. Run the skill only if the session-start context contains the line "job-scan data repo ready".
   If that line is missing, or the context contains "JOB-SCAN STATE RESTORE FAILED", do not run
   the skill and do not try to fix anything: reply "Failed: state restore" and end your turn.
2. Follow the skill's RUN steps for scheduled mode exactly. Never ask a question or wait for
   input; a step that cannot complete ends the run with the skill's run-fail command.
3. Use only the tools the skill names: its python3 command, Read, ToolSearch, ArtifactData and the
   Gmail search_threads, get_thread and send_message tools. No other connector, no web fetch or
   web search, no subagents, no artifact publishing.
4. Do not run git, gh or any network command yourself and do not open a pull request. The
   repository's Stop hook commits and pushes the state after you finish.
5. A denied or blocked tool call is final: never retry a variant. Follow the reason it gives,
   skip the step, or end the run with run-fail.
6. End with the skill's one-line summary ("Done: <subject>" or "Failed: <reason>") and stop.
```

Why it is shaped this way. Rule 1 is a positive check: if the SessionStart hook never ran at all
(skill not vendored, task created inside a project, broken settings file, no Python), the
success line is missing and the run stops instead of scanning on an empty state. A run that hits
a permission prompt waits until someone answers it
([Permission prompts during a run](https://code.claude.com/docs/en/routines.md#permission-prompts-during-a-run)),
and auto mode falls back to prompting after 3 classifier blocks in a row or 20 in a session
([repeated-block thresholds](https://code.claude.com/docs/en/permission-modes.md)). So the prompt
names a small tool set, forbids retrying denied calls, and leaves git to a hook that is not a tool
call at all.

### Where the state is committed, and branch protection

The Stop hook commits `state/` and pushes it to **the branch the run cloned, i.e. your default
branch**. Every run clones the default branch
([Repositories and branch permissions](https://code.claude.com/docs/en/routines.md#repositories-and-branch-permissions)),
so pushing there is what lets the next run see this run's state with no extra step. The proxy
doesn't limit which branch a push updates; GitHub branch protection does, applied to the GitHub
access you connected. So:

- **Recommended:** no "require a pull request" rule on the data repository's default branch. A
  ruleset that only blocks force pushes and deletions is fine: the hook never force-pushes. If you
  push a config change while a run is in flight, the hook rebases its state commit onto yours and
  retries.
- **The push always targets the default branch** (read from `origin/HEAD`), never the branch the
  session happens to be on, so a run that ends on a `claude/…` branch or a detached HEAD still
  saves to where the next run clones from.
- **If the default branch must stay protected:** add `"JOBSCAN_STATE_BRANCH": "claude/state"` to
  the `env` block, or set it as a variable on the cloud environment. The SessionStart hook then switches the clone to `claude/state` and merges the
  default branch into it (your config and skill updates; a shallow clone is deepened first), and
  the Stop hook pushes a fast-forward to `claude/state`. State history then lives on `claude/state`; edit config on the default branch
  as usual.
- If a push fails anyway, or another run changed `state/` on the remote since this run started,
  the hook pushes the commit to a side branch named `claude/job-scan-state-<UTC time>` and says so
  on stderr. It never text-merges two dumps. Until you act, the next run starts from the state on
  the default branch.

**Recovery from a side branch.** Two runs wrote state from the same starting point; pick one.
To keep the side branch's state (usually the newer run):

```bash
git fetch origin
git log --oneline -3 origin/main -- state/              # what the default branch has
git log --oneline -3 origin/claude/job-scan-state-<UTC> -- state/
git checkout main && git pull
git checkout origin/claude/job-scan-state-<UTC> -- state/
git commit -m "state: take claude/job-scan-state-<UTC>"
git push && git push origin --delete claude/job-scan-state-<UTC>
```

The other run's state changes are dropped; jobs it alone recorded come back as new on a later run
if their sources still list them. To keep the default branch's state instead, delete the side
branch.

## 5. First run: verify before you trust it

Turn off any other scheduler first (see [Switching from a local scheduler](#switching-from-a-local-scheduler)).
Then click **Run now** on the task's page, wait for the run to finish, open it from **History** and
check each item. A **History** row without "Error" only means the session ended normally; blocked
requests and missing tools show only in the transcript
([View and interact with runs](https://code.claude.com/docs/en/routines.md#view-and-interact-with-runs)).

- [ ] **No waiting prompt.** The run finished; it is not sitting on a permission question.
- [ ] **State restored.** Early in the transcript: `job-scan data repo ready: state restored from
      state/db.sql (… rows, … jobs)` (or "no db.sql" for a brand-new user). If the run replied
      `Failed: state restore` without that line, the SessionStart hook did not run: check that the
      skill is vendored, the task is not inside a project and `.claude/settings.json` parses.
- [ ] **Skill loaded and found its state.** `run-start` returned a `run_id`; `first_run` is false
      unless this is a new user; `capture_dir` is under `/tmp/job-scan-data/state/runs/`.
      `skip: already done today` means today's done stamp came over from a local run: run again
      on a day nothing else has run.
- [ ] **Boards reachable.** `collect-ats` lists no board failing with a blocked-host error (`403`,
      `ENOTFOUND`, "host not allowed"). Compare `failed` with your last local run.
- [ ] **Gmail read works.** The Gmail tools loaded through ToolSearch and `search_threads`
      returned threads. A run-fail with `Gmail tools unavailable` means the connector is not on the
      task or the task belongs to another account.
- [ ] **Tracker updated.** The ArtifactData `list` and `set` calls succeeded (no `Tracker: skipped`
      line), and the tracker page shows today's run.
- [ ] **Digest sent.** The email arrived; its subject matches the `Done: <subject>` line.
- [ ] **State committed.** The data repository has a new commit `state: job-scan run <run_id> (…)`
      on the state branch, touching `state/db.sql` and today's `state/done/` stamp. It contains no
      `state.db`, `run.flag`, `fence.json`, `postrun/`, `logs/` or `capture/`.
- [ ] **No prompted `jobscan.py` call.** If any `python3 ".../jobscan.py" …` call prompted or was
      blocked, the skill's `allowed-tools` rule did not match: copy the exact command path from the
      transcript into the data repository's allow list as `Bash(python3 "<that path>" *)`, push,
      and run again.
- [ ] **Guard active.** The Stop hook's line reads `guard: active` (the skill's run guard ran for
      this run). `guard: absent` means its frontmatter hooks did not fire in the cloud session and
      the run was unfenced; don't leave the task scheduled until that is understood.
- [ ] **Nothing else blocked.** Search the transcript for "blocked", "denied" and "not allowed".
      A guard deny that the skill expects (for example a call after `run-finish`) is fine; an
      auto-mode block is not.
- [ ] **Usage.** Note your usage at claude.ai/settings/usage before and after (see [Cost](#cost)).

Run it on a second day too: the second run must start from the first run's committed state
(`first_run` false, no repeat of yesterday's jobs in the digest).

## Failure modes and where to see them

There is no completion notification. **The digest email is the heartbeat:** no digest by the
usual time means look at the task's **History**, open the run, read the transcript. `/schedule`
in the CLI can also list recent runs and explain one.

| Symptom | Where it shows | Cause and fix |
|---|---|---|
| Run still "running" hours later | History | Waiting on a permission prompt (an `ask` rule, or auto mode paused after repeated blocks). Open it, answer or cancel; add the missing allow rule or tighten the prompt. |
| Warning under History ("This didn't run", "The last run didn't start…") | History | Concurrency limit, environment unavailable, repository not accessible, usage limit. Each warning names its fix ([Warnings under History](https://code.claude.com/docs/en/routines.md#warnings-under-history)). |
| `Failed: state restore` | Transcript, no digest | `state/db.sql` did not load. Nothing was committed. Check the last state commit; revert it if it is broken. |
| Boards failing with `403` / `ENOTFOUND` | `collect-ats` output, digest "Failed sources" | Host missing from Allowed domains. |
| `Gmail tools unavailable` | Transcript | Gmail connector removed from the task, or the task is on an account without it. |
| `Tracker: skipped, rows stay queued` | Digest, transcript | ArtifactData unavailable or the tracker URL not found. The digest still goes out; rows wait for the next run that can write. |
| Skill not found | Transcript | `.claude/skills/job-scan/` missing in the data repository: vendor and push it. |
| No state commit after a run | GitHub; Stop hook stderr in the transcript | Push rejected (branch protection), another run changed `state/` meanwhile, or the hook could not dump the database. Look for a `claude/job-scan-state-*` branch and follow the recovery steps. |
| `Failed: state restore` with no `data repo ready` line | Transcript | The SessionStart hook did not run: skill not vendored, task inside a project, settings file broken. |
| Digest repeats yesterday's jobs | Inbox | The previous run's state was not committed or not merged; see the row above. |
| Two digests a day | Inbox | A local scheduler is still running. Remove it. |

## Tailoring a CV stays on your computer

The scheduled cloud task never tailors a CV, and it should not:

- Only job-scan is vendored into the data repository (`vendor_skill.sh` refuses any other skill).
  The committed settings allow `Skill(job-scan)` and deny `Agent` and `WebFetch`, and the run
  guard denies `Skill` during a run. cv-tailor also needs Node and a local Chrome or Chromium to
  render and measure the PDF.
- Do not add cv-tailor to the task prompt or to the data repository.

Tailor on your own computer with cv-tailor installed. With a cloud schedule, the local
`/job-scan tailor <job_key>` and `/job-scan link` read your **local** job-scan database, not the
data repository's, so the tracker's "Copy tailor command" may not find the job locally. Use the
job's link from the tracker instead, `/cv-tailor:cv-tailor <link>` (or paste the ad), and leave
out LinkedIn links, which neither skill fetches. In 1.0, a CV you link locally does not appear on
a tracker the cloud task updates.

## Cost

Scheduled runs draw down your subscription usage the same way interactive sessions do, and the VM
itself carries no separate charge ([Usage and limits](https://code.claude.com/docs/en/routines.md#usage-and-limits);
[cloud sessions](https://code.claude.com/docs/en/claude-code-on-the-web.md)). A run that reaches
your usage limit is rejected until the window resets, unless usage credits are on. How much one
scan uses depends on how much mail and how many new jobs it reads, so measure it: compare
claude.ai/settings/usage before and after the first few runs, then multiply by your runs a month
(about 22 on a five-day week).

## Switching from a local scheduler

1. Unload the local scheduler: `launchctl bootout "gui/$(id -u)/<your label>"` for a LaunchAgent
   (see `contrib/macos/README.md`), then remove its plist. Never run both.
2. Copy the latest local state into the data repository (step 1, `state/`) and push.
3. **Run now**, verify, and keep the local copy until a week of cloud runs looks right.

## Updating the skill

Check out the new release tag of the skills repository, run `vendor_skill.sh` again, review
`git diff` in the data repository (the skill's `VENDORED.txt` names the revision), commit and push.
The next run uses it. Roll back by reverting that commit.

## Not verified yet

The documentation does not settle these; the first **Run now** does.

- Gmail through the claude.ai connector in a scheduled run (the docs say connectors are included
  and route through Anthropic; not observed with this skill yet).
- The `ArtifactData` tool in a cloud session, and writes to a tracker page published from a local
  session of the same account.
- Whether `*.myworkdayjobs.com` matches the two-level Workday hosts.
- Whether the skill's frontmatter hooks (its run guard) and `${CLAUDE_SKILL_DIR}` behave in a
  project skill of a cloud session as they do locally.
- Whether the `env` block of the committed settings reaches hook processes (the XDG links are the
  fallback) and whether the clone's git identity is set (the Stop hook falls back to
  `job-scan <job-scan@users.noreply.github.com>`).
- Whether the skill's `allowed-tools` rule with `${CLAUDE_SKILL_DIR}` matches in a scheduled run
  (the checklist covers the fallback), and whether auto mode keeps it.
- Whether a setup-script-written `~/.claude/settings.json` (`denyInsteadOfPrompting`) is read by a
  scheduled run.
