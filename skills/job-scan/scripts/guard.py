#!/usr/bin/env python3
"""job-scan guard: one hook for PreToolUse, PostToolUse and PostToolUseFailure, every tool.

Binding interface: CONTRACT.md next to this folder ("B3: guard.py", "Hook details",
"v1.1 amendments", "v1.2 amendments", "v1.3 amendments", which win over the earlier text).

* v1.2: run-start may carry --lookback-days N (1-31, one or two ASCII digits), never in a
  scheduled run. v1.3: `applications [--days N]` (same rule) is a run subcommand. Gmail
  search_threads may not target the user's sent mail (in:sent, from:me and the like). v1.4: it runs
  only a query run-start wrote to runs/<run>/gmail_queries.json, exactly.

* Fence (amendment 6): while STATE/fence.json is valid, every tool call from the fenced
  session(s) is denied. Checked first, with or without a run.flag.
* Run: active while STATE/run.flag exists. The run's sessions are
  the bound session (run.flag session_id, else the first session seen, stored in
  runs/<run>/guard/session) plus any session whose successful `run-start` returned this
  run_id (guard/member_<sid>). Binding never moves to another session (amendment 7).
  Events from other sessions: exit 0, print nothing. v1.13: past its expires_at (a Mac that
  slept mid-run) the flag still guards the run's sessions in full, but binds no new one; only
  an unreadable flag, which names no run, still lapses at mtime + 45 min.
* v1.13 paths: no --dir, --run-id or --file on any subcommand during a run, except
  `tracker-pull --dir "<RUN_DIR>/pull"` exactly. send_message carries exactly the subject and
  body whose sha256 `digest` wrote to runs/<run>/digest_sha256.json.
* v1.15 JSON payloads: Claude Code refuses a Bash heredoc that holds braces and quotes (its
  "brace with quote character" check), so JSON reaches ingest, apply-labels and apply-verify as a
  file: the Write tool may create a `<name>.json` directly inside <RUN_DIR>/in/ and nothing else,
  and those three subcommands take `--file "<RUN_DIR>/in/<name>.json"` (one, exactly that form).
* PreToolUse, active: fail-closed allowlist; a deny is the documented hookSpecificOutput
  JSON with exit 0; any exception -> deny. Caps reserve guard/pending_<kind>_<tool_use_id>
  under a lock and count pending + done (amendment 10).
* PostToolUse, active: done markers, Gmail capture (LinkedIn tokens scrubbed before the write).
* v2: no browser tool is allowed during a run. LinkedIn is read only through its alert emails.
* PostToolUseFailure, active: releases the pending cap marker of the failed call.
* v1.15 --plugin-hook: the plugin's hooks/hooks.json runs this file in every session of every
  project (the skill's frontmatter hooks register only in the process that invoked the skill, so a
  `claude --resume`d run session had no guard). In that mode the guard acts only for a session the
  run already holds (its binding or a member): it never binds a session, and the fail-closed
  branches that reach every session (an unreadable run.flag, a fence.json naming no session) are
  left to the frontmatter and scheduler hooks, so a broken state file cannot block unrelated work.
  Membership is settled before the fail-closed branch: any error until a session is shown to be the
  run's (an unreadable guard folder, a damaged guard/session, bad hook input) allows the call
  silently. hooks/hooks.json starts python only when STATE holds a run.flag, a fence.json or a
  postrun/ folder.
* 1.0.1 post-run fence: the text a run read (mail, ads) stays in its session's context after
  run-finish or run-fail, manual runs included. Both write STATE/postrun/<session>.json for every
  session the run held; until jsconf.POSTRUN_HOURS later (never past the file's mtime + that) the
  guard denies those sessions Gmail writes (send_message first of all), ArtifactData writes,
  Artifact publish/delete, ArtifactComments, WebFetch, Write/Edit/NotebookEdit, and every jobscan.py
  subcommand but the run's own and a few read-only ones (so no setup-apply, set-tracker, pause,
  resume, link-prep). The user lifts it from a terminal (`jobscan.py unfence`) or by starting a new
  session. Expired entries are pruned by the guard, and the folder removed once empty.
* 1.0.1 user-only commands: `setup-apply --confirm-recipient-change` (a change of an existing digest
  recipient) and `unfence` are denied in every session the guard sees, run or not: the user runs
  them in a terminal. Quotes, backslashes and shell expansions are dropped before the check. The
  root control is in jobscan.py: both ask the user to type an answer at the controlling terminal
  (/dev/tty, stdin a tty), which Claude's Bash never has, so no flag alone confirms either.
* 1.0.1 round 2, every session the guard sees: a Bash command naming jobscan.py or jsetup.py may hold
  no shell expansion or operator ($ ` \\ ! | < > ; & * ? { } newline, $'...') outside one trailing
  quoted heredoc (_meta_reason). Inside "..." also no $ ` \\ !; '...' is literal.
Idempotent per tool_use_id (the hooks can be registered three times: --settings, frontmatter and
the plugin's hooks.json).
Python 3.9 standard library only. Tests: tests/test_guard.py (env JOBSCAN_STATE_DIR).
"""
from __future__ import annotations

import datetime as _dt
import glob
import hashlib
import json
import os
import re
import shlex
import sys
import time

# Never write __pycache__ into the skill folder (a plugin install or a release tree): this script
# runs from there without PYTHONDONTWRITEBYTECODE, by the model and by hooks.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsconf  # noqa: E402

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOBSCAN = os.path.join(SKILL_DIR, "scripts", "jobscan.py")
FALLBACK_TTL = 45 * 60      # run.flag / fence.json without a readable expiry: mtime + 45 min
PENDING_TTL = 15 * 60       # a reserved call that never reported back stops counting after this
MAX_SENDS = 1
MAX_FIRST_LINE = 4000      # fits seen-messages with 200 Gmail ids; SKILL.md asks for <=100 a call
MAX_SUBJECT = 200
MAX_BODY = 20000
PREFIX = "job-scan guard: "
RELEASE = 'If the run cannot go on: python3 "%s" run-fail --error "short reason"' % JOBSCAN

GMAIL = "mcp__claude_ai_Gmail__"
GMAIL_READ = frozenset({"search_threads", "get_thread"})
ALWAYS_OK = frozenset({"Read", "ToolSearch"})          # Skill is denied mid-run (amendment 9)
SEND_KEYS = frozenset({"to", "subject", "body"})
AD_READS = frozenset({"get", "list", "query"})
# jobscan.py subcommands a live run may call. pause/resume/set-tracker are the user's switches,
# never for text that arrived by email.
RUN_SUBCOMMANDS = frozenset({
    "run-start", "collect-ats", "seen-messages", "ingest-capture", "ingest", "pending-labels",
    "apply-labels", "ledger", "pending-verify", "apply-verify", "tracker-pull", "tracker-export",
    "digest", "run-finish", "run-fail", "status", "tailor-input", "applications",
})
# Lifecycle commands take only their documented flags (no other modes, no switches).
LIFECYCLE_FLAGS = {
    "run-start": frozenset({"--mode", "--session-id", "--lookback-days"}),
    "run-finish": frozenset({"--digest-sent", "--tracker"}),
    "run-fail": frozenset({"--error"}),
}
# Every subcommand whose flags are checked by name (argparse abbreviations are refused too).
STRICT_FLAGS = dict(LIFECYCLE_FLAGS, applications=frozenset({"--days"}))
# v1.13: ingest-capture takes no flags during a run; tracker-pull only --dir "<RUN_DIR>/pull".
STRICT_FLAGS["ingest-capture"] = frozenset()
STRICT_FLAGS["tracker-pull"] = frozenset({"--dir"})
# v1.13: flags that point jobscan.py at a path (ingest-capture deletes the *.json it parses), and
# every argparse abbreviation of them, are refused on every subcommand during a run.
PATH_FLAGS = ("--dir", "--run-id", "--file", "--config-dir", "--state-dir")
PULL_DIR = "pull"           # tracker-pull --dir is allowed only as exactly <RUN_DIR>/pull (SKILL R7b)
# v1.15: JSON payloads travel as files in <RUN_DIR>/in/ (Write tool), read with --file.
IN_DIR = "in"
PAYLOAD_SUBCOMMANDS = frozenset({"ingest", "apply-labels", "apply-verify"})
_IN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.json")
MAX_PAYLOAD_CHARS = 2_000_000
DIGEST_HASH = "digest_sha256.json"   # runs/<run>/: what `jobscan.py digest` returned, hashed
# Day counts (v1.2 lookback runs, v1.3 applications): one or two ASCII digits, 1 to 31.
DAY_FLAGS = frozenset({"--lookback-days", "--days"})
DAY_MIN, DAY_MAX = 1, 31
_DAYS_RE = re.compile(r"[0-9]{1,2}")
# search_threads terms that would read the user's own sent mail (v1.3: "do not read the user's sent mail").
# Matched per whitespace-separated term after dropping quotes and brackets; a leading "-"
# (exclusion, e.g. -from:me) is fine.
SENT_MAIL_TERMS = frozenset({"in:sent", "is:sent", "label:sent", "in:anywhere", "from:me"})

# 1.0.1 post-run fence (see the module docstring).
POSTRUN_DIR = jsconf.POSTRUN_DIR
POSTRUN_TTL = jsconf.POSTRUN_HOURS * 3600
POSTRUN_SUBCOMMANDS = RUN_SUBCOMMANDS | frozenset({"setup-show", "ledger-lint", "title-check"})
POSTRUN_WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
GMAIL_READ_ONLY = frozenset({"search_threads", "get_thread", "get_message", "list_labels",
                             "list_drafts", "get_draft"})
ARTIFACT_WRITES = frozenset({"publish", "delete"})
UNFENCE = 'python3 "%s" unfence' % JOBSCAN
CONFIRM_FLAG = "--confirm-recipient-change"
_QUOTES = re.compile(r"[\"'\\]")
# 1.0.1 round 2: shell expansions dropped when reading what a command spells (_variants), the script
# names that make a command job-scan's (_meta_reason), and what may stand outside quotes there.
_EXPANSION = re.compile(r"\$'[^'\n]{0,256}'|\$\{[^}\n]{0,256}\}|\$\([^)\n]{0,256}\)|`[^`\n]{0,256}`"
                        r"|\$[A-Za-z_][A-Za-z0-9_]{0,64}|\$[0-9@*#?!$-]?")
_SCRIPT_NAMES = ("jobscan.py", "jsetup.py")
_META_PLAIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 \t_-.,/:=@+~")
_DQ_EXPANDS = frozenset("$`\\!")

# Bash is parsed with string operations plus three linear regexes (no nested quantifiers).
# The interpreter: the system python3 by absolute path (macOS, most Linux images) or plain python3
# from PATH (a cloud image); a live run cannot change PATH, since variables are refused.
_PYS = ("/usr/bin/python3 ", "python3 ")
# The skill folder may be reached through a symlink (a plugin cache, a vendored copy): its real path
# is accepted as well as the path this file was started from.
_JS_PATHS = tuple(dict.fromkeys((JOBSCAN, os.path.realpath(JOBSCAN))))
_JS_FORMS = tuple(f for p in _JS_PATHS for f in ('"%s"' % p, "'%s'" % p, p))
# Arguments: an allowlist, scanned with quote awareness (see _args_ok). Never $ ` \ ! | < > or a
# newline anywhere; zsh runs code from `${(e)...}` and from glob qualifiers like `*(e:...:)`.
_ARG_PLAIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-.,/:=@+")
_ARG_QUOTED_EXTRA = frozenset("();?&#%")   # literal inside '...' or "..." in bash and zsh
_HEREDOC = re.compile(r"<<(-?) *(['\"])([A-Za-z_][A-Za-z0-9_]{0,63})\2[ \t]*")
_CLOUD = re.compile(r"(?i)\b(?:gcloud|bq|gsutil)\b")
_SID_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}")
_RUN_ID_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,99}")
_SUBJECT_BAD = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")

# LinkedIn sign-in/tracking parameters, plain or percent-encoded; removed before any capture
# is written (amendment 13). The value class stops at '"' and '\\', so JSON stays valid.
# Separators and '=' are also matched HTML-escaped (&amp; &#38; &#x26; &#61;) and JSON-escaped
# (& =, one or two backslashes), e.g. in a raw response that did not parse.
_TOKEN_RE = re.compile(
    r"(?i)(\?|%3F|\\{1,2}u003f|&amp;|&#0*38;|&#x0*26;|&|%26|\\{1,2}u0026)"
    r"(?:otpToken|midToken|midSig|trkEmail|trk|lipi|eid|trackingId|refId)"
    r"(?:=|%3D|\\{1,2}u003d|&#0*61;|&#x0*3d;)[^&\s\"'<>#\\]*")

class Ctx:
    """What one hook invocation knows about the live run."""

    def __init__(self, state: str, flag: dict, data: dict, live: bool = True):
        self.state = state
        self.flag = flag
        self.data = data
        self.live = live   # False: run.flag is past expires_at (v1.13: it still guards the run's sessions)
        self.corrupt = bool(flag.get("_corrupt"))
        self.mode = None if self.corrupt else flag.get("mode")
        self.run_id = None if self.corrupt else flag.get("run_id")
        self.run_dir = os.path.join(state, "runs", self.run_id) if self.run_id else None
        self.guard_dir = os.path.join(self.run_dir, "guard") if self.run_dir else None
        sid = data.get("session_id")
        self.session = sid if isinstance(sid, str) else ""
        tid = data.get("tool_use_id")
        tid = tid if isinstance(tid, str) and tid else "noid-%d" % time.time_ns()
        self.tool_use_id = tid
        self.safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", tid)[:120]
        tool = data.get("tool_name")
        self.tool = tool if isinstance(tool, str) else ""
        tin = data.get("tool_input")
        self.tin = tin if isinstance(tin, dict) else {}


# --- small file helpers --------------------------------------------------------------------------

def _state_dir() -> str:
    return jsconf.state_dir()


def _owner() -> str:
    """The configured recipient (jsconf.recipient): "" when unset, unreadable or the sample
    profile's own address, and sending is then denied."""
    return jsconf.recipient()


def _ensure_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)


def _write_tmp(path: str, text: str) -> str:
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), time.time_ns())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    return tmp


def _create_once(path: str, text: str) -> bool:
    """Atomically create `path` with `text`; False (and no change) if it already exists."""
    if os.path.exists(path):
        return False
    _ensure_dir(os.path.dirname(path))
    tmp = _write_tmp(path, text)
    try:
        os.link(tmp, path)
        return True
    except FileExistsError:
        return False
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _read_json(path: str):
    """Parsed JSON, None if the file is absent; raises on unreadable or malformed content."""
    text = _read_text(path)
    return None if text is None else json.loads(text)


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _log(ctx: Ctx, event: str, decision: str, reason: str) -> None:
    """Append one line to runs/<run>/guard/decisions.log. Never logs tool inputs."""
    if not ctx.guard_dir:
        return
    try:
        _ensure_dir(ctx.guard_dir)
        line = "%s\t%s\t%s\t%s\t%s\n" % (_now_iso(), event, ctx.tool or "?", decision,
                                          reason.replace("\n", " ")[:300])
        fd = os.open(os.path.join(ctx.guard_dir, "decisions.log"),
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def _parse_ts(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        x = float(value)
        return x / 1000.0 if x > 1e12 else x
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s[-1] in "Zz":
        s = s[:-1] + "+00:00"
    try:
        d = _dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        return time.mktime(d.timetuple()) + d.microsecond / 1e6
    return d.timestamp()


def _valid_sid(sid) -> bool:
    return isinstance(sid, str) and bool(_SID_OK.fullmatch(sid))


def _valid_run_id(rid) -> bool:
    return isinstance(rid, str) and bool(_RUN_ID_OK.fullmatch(rid)) and ".." not in rid


# --- fence.json (amendment 6) -------------------------------------------------------------------

def _run_sessions(run_dir: str) -> set:
    """Sessions recorded for a run: the guard's binding plus every member."""
    out = set()
    gdir = os.path.join(run_dir, "guard")
    text = _read_text(os.path.join(gdir, "session"))
    if text and _valid_sid(text.strip()):
        out.add(text.strip())
    try:
        names = os.listdir(gdir)
    except (FileNotFoundError, NotADirectoryError):
        names = []
    out.update(n[len("member_"):] for n in names if n.startswith("member_") and _valid_sid(n[len("member_"):]))
    return out


def _fence(state: str, now: float) -> tuple[bool, set | None]:
    """(live, sessions). sessions None = unresolvable, so every session is fenced (fail closed)."""
    path = os.path.join(state, "fence.json")
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False, set()
    try:
        data = _read_json(path)
        if not isinstance(data, dict):
            raise ValueError("fence.json is not an object")
    except Exception:
        return now < st.st_mtime + FALLBACK_TTL, None
    until = _parse_ts(data.get("until"))
    if until is None:
        until = st.st_mtime + FALLBACK_TTL
    if now >= until:
        return False, set()
    sessions = set()
    if _valid_sid(data.get("session_id")):
        sessions.add(data["session_id"])
    rid = data.get("run_id")
    run_dir = os.path.join(state, "runs", rid) if _valid_run_id(rid) else None
    if run_dir is None:  # the run whose guard binding was made last before the fence
        best = None
        for p in glob.glob(os.path.join(state, "runs", "*", "guard", "session")):
            try:
                m = os.stat(p).st_mtime
            except OSError:
                continue
            if m <= st.st_mtime + 2 and (best is None or m > best[0]):
                best = (m, os.path.dirname(os.path.dirname(p)))
        run_dir = best[1] if best else None
    if run_dir:
        sessions |= _run_sessions(run_dir)  # covers a session id that run-start got wrong
    return True, (sessions or None)


# --- run.flag and session binding (amendment 7) -------------------------------------------------

def _read_flag(state: str) -> dict | None:
    path = os.path.join(state, "run.flag")
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return {"_corrupt": True, "_mtime": time.time()}
    try:
        flag = _read_json(path)
        if not isinstance(flag, dict):
            raise ValueError("run.flag is not an object")
        if not _valid_run_id(flag.get("run_id")):
            raise ValueError("run.flag has no usable run_id")
    except Exception:
        return {"_corrupt": True, "_mtime": st.st_mtime}
    flag["_mtime"] = st.st_mtime
    return flag


def _flag_live(flag: dict, now: float) -> bool:
    exp = None if flag.get("_corrupt") else _parse_ts(flag.get("expires_at"))
    if exp is None:
        exp = flag["_mtime"] + FALLBACK_TTL
    return now < exp


def _binding(ctx: Ctx) -> str | None:
    text = _read_text(os.path.join(ctx.guard_dir, "session"))
    if text and _valid_sid(text.strip()):
        return text.strip()
    sid = ctx.flag.get("session_id")
    return sid if _valid_sid(sid) else None


def _plugin_member(ctx: Ctx) -> bool:
    """--plugin-hook: True only when this session is shown to be the run's: the binding (guard/session,
    else the flag's session_id) or a guard/member_<sid> marker. Never binds. Anything that cannot be
    read counts as "not shown", so a damaged run folder can never fence an unrelated session."""
    if not _valid_sid(ctx.session) or not ctx.guard_dir:
        return False
    try:
        text = _read_text(os.path.join(ctx.guard_dir, "session"))
        bound = text.strip() if text and _valid_sid(text.strip()) else None
    except Exception:   # unreadable, not UTF-8, a directory ...: fall back to the flag's own session
        bound = None
    if bound is None:
        sid = ctx.flag.get("session_id")
        bound = sid if _valid_sid(sid) else None
    if ctx.session == bound:
        return True
    try:
        return os.path.exists(os.path.join(ctx.guard_dir, "member_" + ctx.session))
    except Exception:
        return False


def _in_run(ctx: Ctx, plugin_hook: bool = False) -> bool:
    """Bind when unbound; never move the binding. True when this event belongs to the run.
    v1.13: an expired flag binds no new session, so an abandoned run never captures an unrelated
    one; the sessions already bound or joined stay guarded. v1.15 plugin_hook: never binds, and
    only a session the run already holds belongs to it (_plugin_member)."""
    if plugin_hook:
        return _plugin_member(ctx)
    bound = _binding(ctx)
    if bound is None and ctx.live and _valid_sid(ctx.session):
        _create_once(os.path.join(ctx.guard_dir, "session"), ctx.session)
        bound = _binding(ctx)
    if not ctx.session or (bound is None and ctx.live) or ctx.session == bound:
        return True  # no session id to compare: fail closed
    return os.path.exists(os.path.join(ctx.guard_dir, "member_" + ctx.session)) if _valid_sid(ctx.session) else False


# --- Bash ----------------------------------------------------------------------------------------------

def _args_ok(args: str) -> bool:
    """Linear, quote-aware allowlist. Inside quotes a few more characters are literal in both
    shells; $ ` \\ and ! are never allowed, so nothing inside quotes can expand."""
    quote = None
    for ch in args:
        if quote is None:
            if ch in "'\"":
                quote = ch
            elif ch not in _ARG_PLAIN:
                return False
        elif ch == quote:
            quote = None
        elif not (ch in _ARG_PLAIN or ch in _ARG_QUOTED_EXTRA or ch in "'\""):
            return False
    return quote is None


def _days_ok(val) -> bool:
    """A day count for --lookback-days / --days: ^[0-9]{1,2}$ (ASCII only) and 1 <= N <= 31."""
    return isinstance(val, str) and bool(_DAYS_RE.fullmatch(val)) and DAY_MIN <= int(val) <= DAY_MAX


def _sent_mail_term(query) -> str | None:
    """The first search term that would read the user's sent mail (in:sent, from:me, ...), else None.
    A backstop to SKILL.md, not a Gmail parser: one linear pass over whitespace-separated
    terms after quotes and brackets are dropped, so from:(me), in:"sent" and {in:sent} are
    caught, while an excluded term (-from:me, as in the recruiters query) is fine."""
    if not isinstance(query, str):
        return None
    flat = query.lower()
    for ch in "\"'(){}[]":
        flat = flat.replace(ch, "")
    for term in flat.split():
        if not term.startswith("-") and (term in SENT_MAIL_TERMS
                                         or (_owner() and term == "from:" + _owner())):
            return term
    return None


def _path_flag(tok: str) -> bool:
    """A --dir / --run-id / --file token, with or without '=value', or an argparse abbreviation
    of one (--di, --run, --fi ...)."""
    name = tok.partition("=")[0]
    return len(name) > 2 and name.startswith("--") and any(f.startswith(name) for f in PATH_FLAGS)


def _in_file_ok(path, run_dir) -> bool:
    """v1.15: a payload file is `<name>.json` directly inside the live run's in/ folder (real paths
    compared, so neither a symlinked file nor `..` leads anywhere else). Nothing else."""
    if (not run_dir or not isinstance(path, str) or not os.path.isabs(path) or "\n" in path
            or path != os.path.normpath(path)):
        return False
    in_dir = os.path.join(run_dir, IN_DIR)
    if not _IN_NAME.fullmatch(os.path.basename(path)) or os.path.islink(in_dir) or os.path.islink(path):
        return False
    base = os.path.realpath(in_dir)
    return (os.path.dirname(path) == os.path.normpath(in_dir)
            and os.path.dirname(os.path.realpath(path)) == base)


def _file_flag_reason(sub: str, tokens: list, run_dir) -> str | None:
    """None when every path flag in tokens is the one allowed `--file "<RUN_DIR>/in/<name>.json"`
    of a payload subcommand; else the deny reason."""
    files = []
    for i, tok in enumerate(tokens[1:], start=1):
        if not _path_flag(tok):
            continue
        name, eq, val = tok.partition("=")
        if name != "--file" or sub not in PAYLOAD_SUBCOMMANDS:
            return "path"
        files.append(val if eq else (tokens[i + 1] if i + 1 < len(tokens) else ""))
    if not files:
        return None
    if len(files) != 1 or not _in_file_ok(files[0], run_dir):
        return "file"
    return None


def _parse_bash(cmd, flag_mode=None, run_dir=None, allowed=RUN_SUBCOMMANDS) -> tuple[str | None, list]:
    """Return (deny_reason, tokens). tokens[0] is the jobscan.py subcommand when allowed.
    run_dir: the live run's folder, the only parent of an allowed `tracker-pull --dir` and of the
    `in/` folder that holds payload files. allowed: the subcommands that may run (a live run's, or
    1.0.1 POSTRUN_SUBCOMMANDS after one)."""
    if not isinstance(cmd, str) or not cmd.strip():
        return "empty Bash command.", []
    text = cmd.lstrip(" \t\n")
    first, _, rest = text.partition("\n")
    if len(first) > MAX_FIRST_LINE:
        return "the command's first line is over %d characters." % MAX_FIRST_LINE, []
    first = first.rstrip(" \t")
    if _CLOUD.search(first):
        return "gcloud, bq and gsutil are never allowed.", []
    usage = ('during a run Bash may only run python3 "%s" <subcommand> [args], optionally '
             "with a quoted heredoc (<<'EOF'). No cd, variables, pipes, redirects, && or ;." % JOBSCAN)
    py = next((x for x in _PYS if first.startswith(x)), None)
    if py is None:
        return usage, []
    after = first[len(py):].lstrip(" ")
    tail = None
    for form in _JS_FORMS:
        if after.startswith(form):
            tail = after[len(form):]
            break
    if tail is None or (tail and not tail.startswith(" ")):
        return usage, []
    pos = tail.find("<<")
    if pos >= 0:
        m = _HEREDOC.fullmatch(tail[pos:])
        if not m:
            return "stdin only through a quoted heredoc (<<'JSON'), as the last thing on the first line.", []
        args, dash, delim = tail[:pos], bool(m.group(1)), m.group(3)
    else:
        args, dash, delim = tail, False, None
    if not _args_ok(args):
        return ("arguments may contain letters, digits, spaces and - _ . , / : = @ +; inside quotes "
                "also ( ) ; ? & # %. Never $ ` \\ ! | < > or unbalanced quotes."), []
    try:
        tokens = shlex.split(args)
    except ValueError:
        return "unbalanced quotes in the arguments.", []
    if not tokens:
        return "jobscan.py needs a subcommand.", []
    sub = tokens[0]
    if sub not in allowed:
        if allowed is not RUN_SUBCOMMANDS:
            return "jobscan.py %s" % sub[:40], []
        return ("jobscan.py %s is not available during a run (pause, resume and set-tracker are "
                "for the user, outside a run)." % sub[:40]), []
    if sub != "tracker-pull":
        why = _file_flag_reason(sub, tokens, run_dir)
        if why == "path":
            return ("no --dir, --run-id or --file during a run: jobscan.py finds the run's own folders "
                    "itself. JSON for ingest, apply-labels and apply-verify goes in a file: Write it to "
                    "%s/<name>.json, then pass --file with that path." % os.path.join(run_dir or "<RUN_DIR>", IN_DIR)), []
        if why == "file":
            return ("--file takes one payload file written with the Write tool directly inside this "
                    "run's in folder, exactly: --file \"%s/<name>.json\" (letters, digits, _ and -)."
                    % os.path.join(run_dir or "<RUN_DIR>", IN_DIR)), []
    if sub in STRICT_FLAGS:
        allowed = STRICT_FLAGS[sub]
        mode, lookback = None, False
        for i, tok in enumerate(tokens[1:], start=1):
            if not tok.startswith("-"):
                continue
            name, eq, val = tok.partition("=")
            if name not in allowed:
                if not allowed:
                    return "%s takes no flags during a run." % sub, []
                return "%s takes only %s." % (sub, ", ".join(sorted(allowed))), []
            if not eq:
                val = tokens[i + 1] if i + 1 < len(tokens) else ""
            if name == "--dir":
                if not (run_dir and val == os.path.join(run_dir, PULL_DIR)):
                    return ('tracker-pull --dir takes only this run\'s pull folder, exactly: --dir "%s".'
                            % os.path.join(run_dir or "<RUN_DIR>", PULL_DIR)), []
            elif name == "--mode":
                mode = val
            elif name in DAY_FLAGS:
                if not _days_ok(val):
                    return "%s takes a whole number of days from %d to %d (7, 14 or 30)." % (
                        name, DAY_MIN, DAY_MAX), []
                lookback = lookback or name == "--lookback-days"
        if sub == "run-start" and flag_mode and mode != flag_mode:
            return "a %s run is active; run-start may only resume it with --mode %s." % (flag_mode, flag_mode), []
        if sub == "run-start" and lookback and (flag_mode == "scheduled" or mode == "scheduled"):
            return "a scheduled run never uses --lookback-days; lookback runs are manual.", []
    if delim is None:
        if rest.strip():
            return ("a multi-line command needs a quoted heredoc (<<'JSON') on the first line; "
                    "a newline is a command separator."), []
        return None, tokens
    lines = rest.split("\n")
    for i, line in enumerate(lines):
        if (line.lstrip("\t") if dash else line) == delim:
            if any(x.strip() for x in lines[i + 1:]):
                return "nothing may follow the heredoc terminator line.", []
            return None, tokens
    return None, tokens  # unterminated: the body runs to the end of input and nothing executes


# --- caps (amendment 10) -------------------------------------------------------------------------------

def _reserve(ctx: Ctx, kind: str, cap: int) -> bool:
    """Under a lock: count other calls that are done or pending; reserve this one if under cap."""
    import fcntl  # POSIX only; imported here so the no-op path never depends on it (Windows has none)
    _ensure_dir(ctx.guard_dir)
    fd = os.open(os.path.join(ctx.guard_dir, "caps.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        names = os.listdir(ctx.guard_dir)
        done = {n[len(kind) + 1:] for n in names if n.startswith(kind + "_")}
        pre = "pending_%s_" % kind
        now = time.time()
        pending = set()
        for n in names:
            if not n.startswith(pre):
                continue
            tid = n[len(pre):]
            try:
                fresh = now - os.stat(os.path.join(ctx.guard_dir, n)).st_mtime < PENDING_TTL
            except OSError:
                continue
            if fresh or tid in done:
                pending.add(tid)
        if len((done | pending) - {ctx.safe_id}) >= cap:
            return False
        _create_once(os.path.join(ctx.guard_dir, pre + ctx.safe_id), _now_iso())
        return True
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _cap_kind(tool: str) -> str | None:
    if tool == GMAIL + "send_message":
        return "send"
    return None


# --- PreToolUse ----------------------------------------------------------------------------------------

def _under(path, root: str) -> bool:
    if not isinstance(path, str) or not os.path.isabs(path):
        return False
    real = os.path.realpath(path)
    base = os.path.realpath(root)
    return real == base or real.startswith(base + os.sep)


def _query_reason(ctx: Ctx) -> str | None:
    """search_threads runs only a query run-start wrote to runs/<run>/gmail_queries.json, exactly
    (whitespace runs collapsed). An allow-list, so no spelling of "the user's sent mail" gets through."""
    given = [ctx.tin[k] for k in ("query", "q") if k in ctx.tin]
    if not given or not all(isinstance(q, str) and q.strip() for q in given):
        return "search_threads needs a query: one of the gmail_queries run-start returned."
    try:
        allowed = _read_json(os.path.join(ctx.run_dir, "gmail_queries.json"))
    except Exception:
        allowed = None
    if not isinstance(allowed, list):
        return "no gmail_queries.json for this run, so Gmail search is off."
    ok = {" ".join(x.split()) for x in allowed if isinstance(x, str)}
    if any(" ".join(q.split()) not in ok for q in given):
        return "search_threads only runs a query from run-start's gmail_queries, exactly as given."
    return None


def _tracker_url(ctx: Ctx) -> str:
    """STATE/tracker_url, only when it is a claude.ai Artifact URL (1.0.1; set-tracker stores no other)."""
    text = _read_text(os.path.join(ctx.state, "tracker_url")) or ""
    url = text.strip().splitlines()[0].strip() if text.strip() else ""
    return url.rstrip("/") if jsconf.is_tracker_url(url) else ""


def _artifact_reason(ctx: Ctx) -> str | None:
    tin = ctx.tin
    action = tin.get("action")
    tracker = _tracker_url(ctx)
    url = tin.get("url")
    if not tracker:
        return ("no tracker is set up (STATE/tracker_url holds no https://claude.ai/ Artifact URL), so "
                "ArtifactData is off for this run.")
    if not isinstance(url, str) or url.strip().rstrip("/") != tracker:
        return "ArtifactData may only touch the tracker artifact named in STATE/tracker_url."
    if action in AD_READS:
        out_dir = tin.get("out_dir")
        if out_dir is not None and not _under(out_dir, ctx.run_dir):
            return "out_dir must be an absolute path inside this run's folder (%s)." % ctx.run_dir
        return None
    tracker_dir = os.path.join(ctx.run_dir, "tracker")

    def one_write(op, collection, doc_id, entry) -> str | None:
        if op != "set":
            return "ArtifactData %s is not allowed during a run; only set on `runs`." % op
        if collection != "runs":
            return "writes go to collection `runs` only; `status` belongs to the page."
        if "data" in entry:
            return "write run docs with file_path from tracker-export, never inline data."
        fp = entry.get("file_path")
        if not (_under(fp, tracker_dir) and fp.endswith(".json")):
            return "file_path must be a tracker-export file in %s." % tracker_dir
        if not isinstance(doc_id, str) or os.path.basename(fp) != doc_id + ".json":
            return "doc_id must match the tracker-export file name."
        return None

    if action == "set":
        return one_write("set", tin.get("collection"), tin.get("doc_id"), tin)
    if action == "batch":
        writes = tin.get("writes")
        if not isinstance(writes, list) or not writes:
            return "batch needs writes."
        for w in writes:
            if not isinstance(w, dict):
                return "malformed batch entry."
            r = one_write(w.get("op"), w.get("collection"), w.get("doc_id"), w)
            if r:
                return r
        return None
    return "ArtifactData %s is not allowed during a run." % str(action)[:30]


def _send_reason(tin: dict) -> str | None:
    extra = sorted(set(tin) - SEND_KEYS)
    if extra:
        return "send_message may carry only to, subject and body (got %s)." % ", ".join(extra)[:120]
    to = tin.get("to")
    owner = _owner()
    if not owner:
        return "no recipient is configured (profile.json \"recipient\"): the digest is not sent."
    if not (isinstance(to, list) and len(to) == 1 and isinstance(to[0], str)
            and to[0].strip().lower() == owner):
        return 'the digest goes only to ["%s"].' % owner
    subject, body = tin.get("subject", ""), tin.get("body", "")
    if not isinstance(subject, str) or not isinstance(body, str):
        return "subject and body must be plain strings."
    if "\r" in subject or "\r" in body or _SUBJECT_BAD.search(subject):
        return "subject must be one line without control characters, and body may not contain \\r."
    if len(subject) > MAX_SUBJECT or len(body) > MAX_BODY:
        return "subject is limited to %d characters and body to %d." % (MAX_SUBJECT, MAX_BODY)
    return None


def digest_sha256(text: str) -> str:
    """sha256 of a digest subject or body, the twin of jobscan.py's (v1.13): spaces and tabs at a
    line's end and newlines at either end of the text do not count; every other character does."""
    norm = "\n".join(line.rstrip(" \t") for line in str(text).split("\n")).strip("\n")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def _digest_reason(ctx: Ctx) -> str | None:
    """v1.13: send_message carries exactly the subject and body `jobscan.py digest` returned in this
    run (runs/<run>/digest_sha256.json), so mail text can never become the email."""
    again = 'Send the subject and body of the latest python3 "%s" digest output verbatim.' % JOBSCAN
    try:
        want = _read_json(os.path.join(ctx.run_dir, DIGEST_HASH))
    except Exception:
        want = None
    if not isinstance(want, dict) or want.get("run_id") != ctx.run_id:
        return "this run has no digest yet. " + again
    if (digest_sha256(ctx.tin.get("subject", "")) != want.get("subject_sha256")
            or digest_sha256(ctx.tin.get("body", "")) != want.get("body_sha256")):
        return "the subject and body must be exactly what `digest` returned. " + again
    return None


def _pre_reason(ctx: Ctx) -> str | None:
    tool, tin = ctx.tool, ctx.tin
    if ctx.corrupt:
        if tool in ALWAYS_OK:
            return None
        if tool == "Bash":
            return _parse_bash(tin.get("command"))[0]
        return "STATE/run.flag is unreadable, so only jobscan.py, Read and ToolSearch run. " + RELEASE
    if tool in ALWAYS_OK:
        return None
    if tool == "Bash":
        return _parse_bash(tin.get("command"), ctx.mode, ctx.run_dir)[0]
    if tool.startswith(GMAIL):
        short = tool[len(GMAIL):]
        if short == "search_threads":
            term = _sent_mail_term(tin.get("query")) or _sent_mail_term(tin.get("q"))
            if term:
                return ("a run never reads the user's sent mail (%s). Run the gmail_queries from run-start "
                        "exactly as given." % term[:40])
            reason = _query_reason(ctx)
            if reason:
                return reason
        if short in GMAIL_READ:
            return None
        if short != "send_message":
            return "Gmail %s is not allowed during a run (search_threads, get_thread, one digest send)." % short
        reason = _send_reason(tin) or _digest_reason(ctx)
        if reason:
            return reason
        if not _reserve(ctx, "send", MAX_SENDS):
            return "the digest was already sent (or is being sent) this run; one send per run."
        return None
    if tool == "ArtifactData":
        return _artifact_reason(ctx)
    if tool == "Write":
        return _write_reason(ctx)
    return "%s is not available during a job-scan run (fail-closed allowlist)." % (tool or "this tool")


def _write_reason(ctx: Ctx) -> str | None:
    """v1.15: Write creates one JSON payload file directly inside <RUN_DIR>/in/ (for --file), nothing else."""
    tin = ctx.tin
    in_dir = os.path.join(ctx.run_dir, IN_DIR)
    extra = sorted(set(tin) - {"file_path", "content"})
    if extra:
        return "Write may carry only file_path and content (got %s)." % ", ".join(extra)[:120]
    if not _in_file_ok(tin.get("file_path"), ctx.run_dir):
        return ("during a run Write may only create a JSON payload file directly inside this run's in "
                "folder: %s/<name>.json (letters, digits, _ and -)." % in_dir)
    content = tin.get("content")
    if not isinstance(content, str) or len(content) > MAX_PAYLOAD_CHARS:
        return "the payload file's content must be text of at most %d characters." % MAX_PAYLOAD_CHARS
    return None


# --- PostToolUse ---------------------------------------------------------------------------------------

def _response_text(resp) -> str:
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, list):
        return "\n".join(_response_text(x.get("text") if isinstance(x, dict) and "text" in x else x)
                         for x in resp)
    if isinstance(resp, dict):
        for key in ("content", "text", "stdout", "result", "output"):
            if key in resp:
                return _response_text(resp[key])
        return json.dumps(resp, ensure_ascii=False)
    return str(resp)


def _parsed(resp):
    """The tool's result as JSON when possible (observed: Gmail results arrive as a JSON string)."""
    try:
        if isinstance(resp, dict):
            if isinstance(resp.get("structuredContent"), dict):
                return resp["structuredContent"]
            if not (isinstance(resp.get("content"), list)
                    and set(resp) <= {"content", "isError", "structuredContent", "_meta"}):
                return resp
        return json.loads(_response_text(resp).strip())
    except Exception:
        try:
            return _response_text(resp)
        except Exception:
            return "<unreadable response>"


def scrub_tokens(text: str) -> str:
    """Drop LinkedIn sign-in/tracking parameters (amendment 13); keeps a leading '?'."""
    def keep(m):
        sep = m.group(1)
        return sep if sep == "?" or sep.lower().endswith("3f") else ""
    return _TOKEN_RE.sub(keep, text)


def _capture(ctx: Ctx, short: str) -> dict | None:
    parsed = _parsed(ctx.data.get("tool_response"))
    path = os.path.join(ctx.run_dir, "capture", "%s_%s.json" % (short, ctx.safe_id))
    doc = {"tool_name": ctx.tool, "tool_input": ctx.tin, "tool_use_id": ctx.tool_use_id,
           "captured_at": _now_iso(), "response": parsed}
    try:
        try:
            text = json.dumps(doc, ensure_ascii=False)
        except Exception:  # e.g. absurd nesting: keep the raw text instead
            doc["response"] = _response_text(ctx.data.get("tool_response"))
            text = json.dumps(doc, ensure_ascii=False)
        _create_once(path, scrub_tokens(text))
    except Exception as exc:
        _log(ctx, "PostToolUse", "capture-failed", repr(exc))
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": (
            PREFIX + "could not save this Gmail response to capture/ (%s). Note it in the run "
            "summary as a Gmail capture error." % type(exc).__name__)}}
    if short != "get_thread":
        return None
    # The thread is on disk for ingest-capture; keep its bodies out of the model's context.
    n = len(parsed.get("messages") or []) if isinstance(parsed, dict) else 0
    receipt = {"captured": path, "messages": n,
               "note": "Saved for ingest-capture; contents withheld by the job-scan guard. "
                       "Do not re-fetch this thread."}
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                   "updatedToolOutput": json.dumps(receipt)}}


def _post(ctx: Ctx) -> dict | None:
    tool = ctx.tool
    kind = _cap_kind(tool)
    if kind:
        _create_once(os.path.join(ctx.guard_dir, "%s_%s" % (kind, ctx.safe_id)), _now_iso())
    if tool.startswith(GMAIL):
        short = tool[len(GMAIL):]
        return _capture(ctx, short) if short in GMAIL_READ else None
    return None


def _run_start_member(ctx: Ctx) -> None:
    """A session whose own successful run-start returned this run_id takes part in the run:
    it is fenced too (guard/member_<sid>). The binding itself never moves (amendment 7)."""
    if ctx.tool != "Bash" or not _valid_sid(ctx.session):
        return
    reason, tokens = _parse_bash(ctx.tin.get("command"))
    if reason or not tokens or tokens[0] != "run-start":
        return
    out = _response_text(ctx.data.get("tool_response")).strip()
    for candidate in (out, out.splitlines()[-1] if out else ""):
        try:
            obj = json.loads(candidate)
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get("run_id") == ctx.run_id and obj.get("skip") is not True:
            _create_once(os.path.join(ctx.guard_dir, "member_" + ctx.session), _now_iso())
            return


# --- 1.0.1: user-only commands and the post-run fence ---------------------------------------------------

def _variants(cmd: str) -> tuple:
    """The command as typed, without quotes and backslashes, and also without shell expansions
    (_EXPANSION), so `--confirm-recip${X}ient-change`, `$'\\x2d'-confirm-...` and `unf${X}ence` read
    as the words they spell. A backstop for the messages below, not a shell parser."""
    return (cmd, _QUOTES.sub("", cmd), _QUOTES.sub("", _EXPANSION.sub("", cmd)))


def _names_skill_script(variants: tuple) -> bool:
    return any(n in v for v in variants for n in _SCRIPT_NAMES)


def _user_only_reason(cmd) -> str | None:
    """A Bash command only the user may run, from their own terminal, else None: a change of the
    digest recipient (setup-apply --confirm-recipient-change) and `unfence`. Denied in every session
    the guard sees. Since round 2 of 1.0.1 neither works without the user typing an answer at the
    controlling terminal anyway (jsconf.terminal_answer); this deny is the clear message. Quotes,
    backslashes and shell expansions are dropped first (_variants)."""
    if not isinstance(cmd, str):
        return None
    vs = _variants(cmd)
    names = _names_skill_script(vs)
    if any(CONFIRM_FLAG[:15] in v for v in vs) or (names and any(CONFIRM_FLAG[2:15] in v for v in vs)):
        return ("changing the digest recipient is the user's own step, never Claude's. Ask the user; if "
                "they want the change, they run this themselves in their own terminal, not through "
                "Claude, and type the new address again when it asks: "
                'python3 "%s" setup-apply %s <new address>' % (JOBSCAN, CONFIRM_FLAG))
    if (names or any("jobscan" in v or "jsetup" in v for v in vs)) and any("unfence" in v for v in vs):
        return ("only the user lifts job-scan's post-run fence, in their own terminal, not through "
                "Claude: %s" % UNFENCE)
    return None


def _words_ok(text: str) -> bool:
    """Linear, quote-aware check of one command line for any shell expansion or operator. Outside
    quotes only _META_PLAIN; inside '...' anything printable (literal in bash and zsh); inside "..."
    anything printable but $ ` \\ ! (which expand there). Unbalanced quotes fail."""
    quote = None
    for ch in text:
        if quote is None:
            if ch in "'\"":
                quote = ch
            elif ch not in _META_PLAIN:
                return False
        elif ch == quote:
            quote = None
        elif ord(ch) < 32 or ch == "\x7f" or (quote == '"' and ch in _DQ_EXPANDS):
            return False
    return quote is None


def _meta_reason(cmd) -> str | None:
    """1.0.1 round 2, defence in depth, in every session the guard sees: a Bash command that names
    jobscan.py or jsetup.py may hold no shell expansion or operator ($ ` \\ ! | < > ; & newline,
    $'...', globs, braces) outside one trailing quoted heredoc (<<'EOF', <<"EOF" or <<-'EOF') whose
    body ends the command. That is every form SKILL.md documents, the JSON heredoc fallback included."""
    if not isinstance(cmd, str) or not _names_skill_script(_variants(cmd)):
        return None
    why = ("a command that runs jobscan.py or jsetup.py may not use shell expansion or operators "
           "($ ` \\ ! | < > ; & * ? { } newline, $'...', variables, cd ... &&). Type the one command "
           "plainly, with quoted arguments and at most one quoted heredoc (<<'EOF') as its stdin.")
    text = cmd.lstrip(" \t\n")
    first, _, rest = text.partition("\n")
    pos = first.find("<<")
    if pos >= 0:
        m = _HEREDOC.fullmatch(first[pos:])
        if not m:
            return why
        head, dash, delim = first[:pos], bool(m.group(1)), m.group(3)
        lines = rest.split("\n")
        for i, line in enumerate(lines):
            if (line.lstrip("\t") if dash else line) == delim:
                if any(x.strip() for x in lines[i + 1:]):
                    return why
                break
        # unterminated: the body (data, never expanded) runs to the end of the command
    else:
        head = first
        if rest.strip():
            return why
    return None if _words_ok(head.rstrip(" \t")) else why


def _postrun_until(path: str, st, now: float) -> float | None:
    """When the post-run entry at `path` lapses (epoch), or None when it already has. Its own
    `until`, never later than its mtime + POSTRUN_TTL; an unreadable entry lasts until the latter."""
    cap = st.st_mtime + POSTRUN_TTL
    try:
        data = _read_json(path)
        until = _parse_ts(data.get("until")) if isinstance(data, dict) else None
    except Exception:
        until = None
    until = cap if until is None else min(until, cap)
    return until if now < until else None


def _prune_postrun(state: str, now: float) -> None:
    """Remove lapsed post-run entries (and stray temp files past the TTL), then the folder once it is
    empty, so hooks.json stops starting python. Best effort: errors are ignored."""
    pdir = os.path.join(state, POSTRUN_DIR)
    try:
        names = os.listdir(pdir)
    except OSError:
        return
    for name in names:
        path = os.path.join(pdir, name)
        try:
            st = os.lstat(path)
            if name.endswith(".json") and _valid_sid(name[:-5]):
                gone = _postrun_until(path, st, now) is None
            else:
                gone = now >= st.st_mtime + POSTRUN_TTL
            if gone:
                os.unlink(path)
        except OSError:
            pass
    try:
        os.rmdir(pdir)   # only succeeds when empty
    except OSError:
        pass


def _postrun_info(state: str, session: str, now: float, plugin_hook: bool) -> dict | None:
    """{"until": epoch or None} when this session is post-run fenced, else None. A session id that
    cannot name a file, or an entry that cannot be checked, fences the session in the frontmatter /
    scheduler hooks (fail closed) and leaves it alone in --plugin-hook mode."""
    pdir = os.path.join(state, POSTRUN_DIR)
    if not _valid_sid(session):
        if plugin_hook:
            return None
        try:
            live = [n for n in os.listdir(pdir) if n.endswith(".json")]
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:
            return {"until": None}
        return {"until": None} if live else None
    path = os.path.join(pdir, session + ".json")
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return None if plugin_hook else {"until": None}
    until = _postrun_until(path, st, now)
    return None if until is None else {"until": until}


def _postrun_what(tool: str, tin: dict) -> str | None:
    """What a post-run-fenced session may not do, named for the deny message; None = allowed."""
    if tool in POSTRUN_WRITE_TOOLS or tool in ("WebFetch", "ArtifactComments"):
        return tool
    if tool.startswith(GMAIL):
        short = tool[len(GMAIL):]
        return None if short in GMAIL_READ_ONLY else "Gmail " + short[:40]
    if tool == "ArtifactData":
        action = tin.get("action")
        return None if isinstance(action, str) and action in AD_READS else "ArtifactData %s" % str(action)[:30]
    if tool == "Artifact":
        action = tin.get("action") or "publish"
        if not isinstance(action, str) or action in ARTIFACT_WRITES:
            return "Artifact %s" % str(action)[:30]
        return None
    if tool == "Bash":
        cmd = tin.get("command")
        if not isinstance(cmd, str):
            return None
        flat = _QUOTES.sub("", cmd)
        if POSTRUN_DIR in flat:
            return "a command that touches job-scan's post-run fence"
        if "jobscan" not in flat and "jsetup" not in flat:
            return None   # not job-scan's: Claude Code's own permissions decide
        reason, _tokens = _parse_bash(cmd, allowed=POSTRUN_SUBCOMMANDS)
        return reason and ("this jobscan.py command (%s)" % reason[:200])
    return None


def _postrun_reason(info: dict, what: str) -> str:
    until = info.get("until")
    when = (time.strftime("%Y-%m-%d %H:%M", time.localtime(until)) if until
            else "the user lifts it")
    return ("%s is off in this session until %s. This session read job mail and ads during a job-scan "
            "run, and text from them may still be in this conversation, so it may not send mail, "
            "write files, publish, or change job-scan's settings or tracker. For other work start a "
            "new Claude Code session; or the user lifts this themselves in a terminal, not through "
            "Claude: %s" % (what, when, UNFENCE))


def _postrun_pre(state: str, data: dict, now: float, plugin_hook: bool) -> None:
    """PreToolUse for a session no live run holds: deny what the post-run fence covers. Until the
    session is shown to be fenced, an error leaves it alone in --plugin-hook mode (and fails closed
    in the other hooks); once it is, an error denies the call in both."""
    try:
        _prune_postrun(state, now)
        sid = data.get("session_id")
        info = _postrun_info(state, sid if isinstance(sid, str) else "", now, plugin_hook)
    except Exception:
        if plugin_hook:
            return
        info = {"until": None}
    if info is None:
        return
    try:
        tool = data.get("tool_name") if isinstance(data.get("tool_name"), str) else ""
        tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        what = _postrun_what(tool, tin)
    except Exception as exc:
        what = "this call (internal error, failing closed: %s)" % type(exc).__name__
    if what:
        _deny(_postrun_reason(info, what))


# --- entry point ---------------------------------------------------------------------------------------

def _deny(reason: str) -> None:
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": PREFIX + reason,
    }}))


def main(argv=None) -> int:
    plugin_hook = "--plugin-hook" in (sys.argv[1:] if argv is None else argv)
    if not plugin_hook:
        return _main(False)
    # --plugin-hook runs in every session of every project. Until this session is shown to belong
    # to the live run, nothing may deny it or fail loudly: any exception on that way is "allow",
    # silently (exit 0, no output). Only the run's own sessions reach the fail-closed branches,
    # which catch their own errors and deny.
    try:
        return _main(True)
    except Exception:
        return 0


def _hook_input(raw: str):
    """The hook input as a dict, else None. Never raises."""
    try:
        data = json.loads(raw)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _main(plugin_hook: bool) -> int:
    os.umask(0o077)
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    state = _state_dir()
    now = time.time()
    data = _hook_input(raw)
    # 1.0.1: a recipient change and `unfence` are the user's own, typed in a terminal: denied in every
    # session the guard sees, with or without a run; so is (round 2) a jobscan.py / jsetup.py command
    # with shell expansion or operators.
    if data is not None and data.get("hook_event_name") == "PreToolUse" and data.get("tool_name") == "Bash":
        tin = data.get("tool_input")
        cmd = tin.get("command") if isinstance(tin, dict) else None
        why = _user_only_reason(cmd) or _meta_reason(cmd)
        if why:
            _deny(why)
            return 0
    try:
        fence_live, fenced = _fence(state, now)
    except Exception:
        fence_live, fenced = True, None
    flag = _read_flag(state)
    flag_live = flag is not None and _flag_live(flag, now)
    # v1.13: a readable run.flag guards its run's sessions until run-finish, run-fail or the next
    # run-start removes it, expired or not (a Mac asleep mid-run must not open the fence). An
    # unreadable one names no run and no session, so it lapses at mtime + 45 min as before.
    guarded = flag_live or (flag is not None and not flag.get("_corrupt"))
    postrun = os.path.isdir(os.path.join(state, POSTRUN_DIR))
    if not fence_live and not guarded and not postrun:
        return 0  # nothing to guard: print nothing
    if data is None:
        if not plugin_hook and (fence_live or guarded):
            _deny("unreadable hook input while job-scan is live (fail closed).")
        return 0
    event = data.get("hook_event_name")
    session = data.get("session_id") if isinstance(data.get("session_id"), str) else ""
    if plugin_hook and (fenced is None or not session):
        fence_live = fence_live and fenced is not None and bool(session) and session in fenced
    if fence_live and (fenced is None or not session or session in fenced):
        if event == "PreToolUse":
            _deny("this scheduled run has ended and its session is fenced until it is stopped; "
                  "no further tool calls.")
        return 0
    if guarded and not (plugin_hook and flag.get("_corrupt")):
        # (an unreadable flag names no session: in --plugin-hook mode the frontmatter/scheduler
        # hooks fail closed for it)
        if event in ("PostToolUse", "PostToolUseFailure"):
            return _run_post(state, flag, data, flag_live, plugin_hook, event)
        if event == "PreToolUse" and _run_pre(state, flag, data, flag_live, plugin_hook):
            return 0
    if event == "PreToolUse" and postrun:
        _postrun_pre(state, data, now, plugin_hook)   # a session no live run holds
    return 0


def _run_pre(state: str, flag: dict, data: dict, flag_live: bool, plugin_hook: bool) -> bool:
    """PreToolUse while a run is live. True when the event belongs to the run (its rules decided it,
    and a deny has been printed); False for a session the run does not hold."""
    ctx = None
    if plugin_hook:
        try:   # membership first, outside the fail-closed try: unproven means unaffected
            ctx = Ctx(state, flag, data, flag_live)
            if ctx.corrupt or not _in_run(ctx, True):
                return False
        except Exception:
            return False
    try:
        if ctx is None:
            ctx = Ctx(state, flag, data, flag_live)
            if not ctx.corrupt and not _in_run(ctx):
                return False  # another session: unaffected by the run
        reason = _pre_reason(ctx)
        if reason and not ctx.live:
            reason += " (The run's flag has expired but still guards this session. %s)" % RELEASE
        if reason:
            _log(ctx, "PreToolUse", "deny", reason)
    except Exception as exc:  # fail closed
        reason = "internal error, failing closed (%s: %s)." % (type(exc).__name__, str(exc)[:200])
    if reason:
        _deny(reason)
    return True


def _run_post(state: str, flag: dict, data: dict, flag_live: bool, plugin_hook: bool, event: str) -> int:
    """PostToolUse / PostToolUseFailure while a run is live."""
    out = None
    try:
        ctx = Ctx(state, flag, data, flag_live)
        if ctx.corrupt:
            return 0
        if event == "PostToolUse":
            _run_start_member(ctx)
        if not _in_run(ctx, plugin_hook):
            return 0
        if event == "PostToolUse":
            out = _post(ctx)
        else:
            kind = _cap_kind(ctx.tool)
            if kind:  # the call failed: release its reservation so a retry is possible
                try:
                    os.unlink(os.path.join(ctx.guard_dir, "pending_%s_%s" % (kind, ctx.safe_id)))
                except OSError:
                    pass
    except Exception:
        out = None
    if out:
        sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
