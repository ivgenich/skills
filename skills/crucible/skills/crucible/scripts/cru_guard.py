#!/usr/bin/env python3
"""PreToolUse guard for Bash: holds crucible's reviewer agents (and, with
CRUCIBLE_STRICT_BASH=1, a whole headless session) to plain read-only commands.

The plugin's hooks/hooks.json pipes every Bash hook input here when it mentions the reviewer
agent or when CRUCIBLE_STRICT_BASH=1. The guard acts only when

- the call comes from crucible's reviewer agent (hook input `agent_type` is
  `crucible-reviewer` or `<plugin>:crucible-reviewer`), or
- CRUCIBLE_STRICT_BASH=1 is in the environment of `claude` (the CI example sets it, so the
  orchestrating session is held to the same rule as its agents).

In scope, every Bash command is denied except:

- `git <sub> ...` for a read-only subcommand in READ_ONLY_GIT, with no option that writes
  a file (`--output`), runs a program (`--open-files-in-pager`/`-O`, `--ext-diff`,
  `--textconv`), or reads outside the repository (`--no-index`, `--contents`, an absolute
  or `..` path given to `git diff`). Long options are matched by prefix too, because git
  accepts abbreviations (`--open=cmd` runs cmd);
- `gh pr view` / `gh pr list` without `--web` or `--repo`;
- in strict mode, on the main thread only: `python3 <this directory>/crucible.py <stage>`.

The command must be ONE simple command: no `;`, `&`, `|`, redirection, substitution,
`$`, backtick, unquoted glob, brace, leading tilde or `=`, or newline. Data in single
quotes is fine. A `#` word is checked like any other word: whether the shell reads it as
a comment or passes it on, no word after it can carry a denied option.

It never allows: an accepted command still goes through Claude Code's own permission
check. Outside its scope it prints nothing and exits 0. Python 3.9+ standard library only.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CRUCIBLE_PY = os.path.join(HERE, "crucible.py")
STAGES = {"args", "scope", "plan", "collect", "tally", "tools", "finalize", "sarif", "gate"}

READ_ONLY_GIT = {"diff", "show", "log", "blame", "grep", "ls-files", "cat-file",
                 "check-attr", "rev-parse", "merge-base"}
DENY_LONG = ("--output", "--output-directory", "--open-files-in-pager", "--no-index",
             "--ext-diff", "--textconv", "--filters", "--contents", "--exec", "--exec-path",
             "--upload-pack", "--receive-pack", "--git-dir", "--work-tree", "--config-env",
             "--orderfile", "--ignore-revs-file", "--show-signature", "--batch",
             "--batch-check", "--batch-command", "--paginate", "--resolve-git-dir")
ALLOW_EXACT = {"--text"}            # real options that happen to prefix a denied one
DENY_SHORT = {"grep": "O", "diff": "O", "log": "O", "show": "O", "blame": "S"}
VALUE_SHORT = {"grep": "efABCm", "diff": "SGULMCBlIX", "log": "SGULnMCBlIX",
               "show": "SGULnMCBlIX", "blame": "LCM"}
GH_DENY_LONG = ("--web", "--repo", "--hostname")
GH_DENY_SHORT = "wR"

ALLOWED_HELP = ("Allowed: one plain read-only git command (diff, show, log, blame, grep, "
                "ls-files, cat-file, check-attr, rev-parse, merge-base) without --output, "
                "pager, external-diff, textconv or --no-index options; or gh pr view/list. "
                "Put patterns and globs in single quotes, run one command per call, and use "
                "the Read, Grep and Glob tools for everything else.")


class Refused(Exception):
    pass


def words(cmd: str) -> list:
    """Split a command the way a POSIX shell would, refusing anything the shell would
    expand, run or redirect, so the words checked are exactly the words git receives."""
    out, cur, have, state, i = [], [], False, None, 0
    n = len(cmd)
    while i < n:
        c = cmd[i]
        if c == "\0" or (ord(c) < 32 and c != "\t") or ord(c) == 127:
            raise Refused("control character or newline in the command")
        if state == "'":
            if c == "'":
                state = None
            else:
                cur.append(c)
            i += 1
            continue
        if state == '"':
            if c == '"':
                state = None
            elif c in "$`":
                raise Refused("$ or backtick inside double quotes (use single quotes)")
            elif c == "\\" and i + 1 < n and cmd[i + 1] in '$`"\\':
                cur.append(cmd[i + 1])
                i += 2
                continue
            else:
                cur.append(c)
            i += 1
            continue
        if c in " \t":
            if have:
                out.append("".join(cur))
                cur, have = [], False
            i += 1
            continue
        if c in ";&|<>()`$!":
            raise Refused(f"shell operator or expansion {c!r} (one simple command only)")
        if c in "'\"":
            state, have = c, True
            i += 1
            continue
        if c == "\\":
            if i + 1 >= n:
                raise Refused("trailing backslash")
            cur.append(cmd[i + 1])
            have = True
            i += 2
            continue
        if c in "*?[]{}":
            raise Refused(f"unquoted {c!r} would be expanded by the shell (quote it)")
        if not have and c in "~=":
            raise Refused(f"unquoted {c!r} at the start of a word (quote it)")
        cur.append(c)
        have = True
        i += 1
    if state:
        raise Refused("unterminated quote")
    if have:
        out.append("".join(cur))
    return out


def _denied_long(word: str, deny) -> bool:
    name = word.split("=", 1)[0]
    if name in ALLOW_EXACT:
        return False
    return any(d == name or (len(name) > 2 and d.startswith(name)) for d in deny)


def _denied_short(word: str, deny: str, value: str) -> str | None:
    for ch in word[1:]:
        if ch in deny:
            return ch
        if ch in value:          # the rest of the word is this option's value
            return None
    return None


def check_git(w: list) -> None:
    k = 1
    if len(w) > k and w[k] == "--no-pager":
        k += 1
    if len(w) <= k:
        raise Refused("git with no subcommand")
    sub = w[k]
    if sub not in READ_ONLY_GIT:
        raise Refused(f"git {sub} is not a read-only subcommand this guard allows"
                      if not sub.startswith("-") else f"git option {sub} before the "
                      f"subcommand")
    paths = False
    for word in w[k + 1:]:
        if paths or not word.startswith("-") or word == "-":
            if sub == "diff" and (word.startswith("/") or ".." in word.split("/")):
                raise Refused("git diff with an absolute or `..` path reads files outside "
                              "the repository")
            continue
        if word == "--":
            paths = True
            continue
        if word.startswith("--"):
            if _denied_long(word, DENY_LONG):
                raise Refused(f"git {sub} {word.split('=', 1)[0]} writes, runs a program, or "
                              f"reads outside the repository")
            continue
        bad = _denied_short(word, DENY_SHORT.get(sub, ""), VALUE_SHORT.get(sub, ""))
        if bad:
            raise Refused(f"git {sub} -{bad} runs a program or reads outside the repository")


def check_gh(w: list) -> None:
    if len(w) < 3 or w[1] != "pr" or w[2] not in ("view", "list"):
        raise Refused("only gh pr view and gh pr list are allowed")
    for word in w[3:]:
        if word == "--":
            break
        if word.startswith("--") and _denied_long(word, GH_DENY_LONG):
            raise Refused(f"gh {word.split('=', 1)[0]} is not allowed")
        if word.startswith("-") and not word.startswith("--") and \
                any(ch in GH_DENY_SHORT for ch in word[1:]):
            raise Refused("gh -w / -R are not allowed")


def check_crucible(w: list) -> None:
    if len(w) < 3 or os.path.realpath(w[1]) != os.path.realpath(CRUCIBLE_PY) \
            or w[2] not in STAGES:
        raise Refused("python3 may run only this plugin's crucible.py")


def decide(payload: dict, env=None) -> str | None:
    """None when the command may proceed (to the normal permission check), else the reason
    for denying it."""
    env = os.environ if env is None else env
    agent = str(payload.get("agent_type") or "")
    reviewer = bool(payload.get("agent_id")) and (
        agent == "crucible-reviewer" or agent.endswith(":crucible-reviewer"))
    strict = env.get("CRUCIBLE_STRICT_BASH") == "1"
    if not reviewer and not strict:
        return None
    if payload.get("tool_name") not in (None, "Bash"):
        return None
    command = (payload.get("tool_input") or {}).get("command")
    if not isinstance(command, str) or not command.strip():
        return "no command"
    try:
        w = words(command.strip())
        if not w:
            raise Refused("empty command")
        if w[0] == "git":
            check_git(w)
        elif w[0] == "gh":
            check_gh(w)
        elif w[0] in ("python3", "python") and strict and not payload.get("agent_id"):
            check_crucible(w)
        else:
            raise Refused(f"{w[0]} is not allowed here")
    except Refused as exc:
        return str(exc)
    return None


def main() -> int:
    raw = sys.stdin.read()
    in_scope = os.environ.get("CRUCIBLE_STRICT_BASH") == "1" or "crucible-reviewer" in raw
    try:
        payload = json.loads(raw or "{}")
        if not isinstance(payload, dict):
            raise ValueError("hook input is not an object")
        why = decide(payload)
    except Exception as exc:                       # noqa: BLE001 - fail closed when in scope
        if not in_scope:
            return 0
        why = f"cannot check the command ({type(exc).__name__})"
    if why is None:
        return 0
    json.dump({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": f"crucible read-only guard: {why}. {ALLOWED_HELP}",
    }}, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
