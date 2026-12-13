#!/usr/bin/env bash
# reclaim — find and safely delete the disk space Claude Code and Claude Desktop leave behind.
#
#   reclaim scan [--json]                         measure, write a plan, print a report. Never deletes.
#   reclaim apply TIER... [--dry-run] [--json]    delete rows of the approved plan in the named tiers,
#                                                 re-verifying every safety gate per row first.
#
# Design: every row in a plan names a "group" whose target shape is whitelisted (valid_target),
# every deletion goes through safe_rm (physical-path containment + test-mode guard), and every
# row is re-checked for liveness at apply time. Nothing here deletes a transcript (*.jsonl),
# a memory directory, background-job state, or user config. See docs/DESIGN.md.
#
# Compatible with bash 3.2 (the macOS system bash).
set -uo pipefail

VERSION="1.0.2"

usage() {
  cat <<'EOF'
reclaim — reclaim disk space used by Claude Code and Claude Desktop, safely.

Usage:
  reclaim scan [--json]
      Measure everything, write the plan, print a report. Read-only: it writes
      nothing except the plan file in $RECLAIM_STATE.
  reclaim apply TIER [TIER...] [--dry-run] [--json]
      Delete the rows of the current plan in the named tiers. Every row is
      re-checked (liveness, open files, Desktop running, worktree state) first.
      --dry-run runs every gate and prints what would go, deleting nothing.
  reclaim --help | --version

Tiers (case-insensitive):
  SAFE      regenerable, nothing to lose (superseded CLI builds, idle sidecars, debug logs)
  CONFIRM   regenerable but costly (Desktop caches, dead scratchpads, bundled builds)
  WORKTREE  clean, pushed, unlocked git worktrees in Claude-owned locations
  VM        the Claude Desktop agent VM image (macOS)
  SPARED rows are reported only and can never be applied.

Exit codes:
  0  success (rows skipped because they became live are reported, not errors)
  1  runtime error (no plan, missing dependency)
  2  usage error (unknown command, option or tier; SPARED requested)
  3  plan rejected (older than RECLAIM_PLAN_MAX_AGE, malformed, or other roots)
  4  apply finished, but one or more plan rows were refused by a safety gate
     or only partially removed (FAILED)
  5  test-mode guard violation (a root or target outside RECLAIM_TEST_ROOT)

Environment (all optional):
  RECLAIM_CLAUDE_HOME    default $CLAUDE_CONFIG_DIR, else ~/.claude
  RECLAIM_SCRATCH_ROOT   default ${CLAUDE_CODE_TMPDIR:-/tmp}/claude-<uid>
  RECLAIM_VERSIONS_DIR   default ~/.local/share/claude/versions
  RECLAIM_BIN_LINK       default ~/.local/bin/claude
  RECLAIM_CLI_CACHE      default ~/Library/Caches/claude-cli-nodejs (Linux: ~/.cache/...)
  RECLAIM_DESKTOP_DIR    default ~/Library/Application Support/Claude (macOS only)
  RECLAIM_DEV_ROOT       colon-separated dirs whose child repos are checked for worktrees
                         default: existing of ~/Dev ~/dev ~/src ~/code ~/projects ~/work ~/repos
  RECLAIM_STATE          default ${XDG_STATE_HOME:-~/.local/state}/reclaim
  RECLAIM_PLAN_MAX_AGE   seconds a plan stays valid for apply (default 1800)
  RECLAIM_SIDECAR_DAYS   idle days before a session sidecar is a candidate (default 14)
  RECLAIM_SCRATCH_DAYS   idle days before a scratchpad is a candidate (default 3)
  RECLAIM_MCP_LOG_DAYS   idle days before an MCP log dir is a candidate (default 14)
  RECLAIM_ACTIVE_MINUTES minutes of recent writes that mark a session/worktree active (default 120)
  RECLAIM_TEST_ROOT      test mode: refuse to run if any root, or touch any path, is outside it
EOF
}

die() { local code="$1"; shift; printf 'reclaim: %s\n' "$*" >&2; exit "$code"; }

# ---------- paths ----------
physdir() { (cd "$1" 2>/dev/null && pwd -P); }
# physical path with the parent resolved and the leaf kept (a symlink leaf stays a symlink)
physpath() {
  local d b
  d="$(dirname -- "$1")"; b="$(basename -- "$1")"
  d="$(physdir "$d")" || return 1
  [ -n "$d" ] || return 1
  if [ "$d" = / ]; then printf '/%s\n' "$b"; else printf '%s/%s\n' "$d" "$b"; fi
}
canon() { if [ -d "$1" ]; then physdir "$1"; else printf '%s\n' "${1%/}"; fi; }

OS="$(uname -s)"
UID_N="$(id -u)"
if [ "$OS" = Darwin ]; then
  _tmp_default=/tmp
  _desktop_default="$HOME/Library/Application Support/Claude"
  _cache_default="$HOME/Library/Caches/claude-cli-nodejs"
else
  _tmp_default="${TMPDIR:-/tmp}"
  _desktop_default=""
  _cache_default="${XDG_CACHE_HOME:-$HOME/.cache}/claude-cli-nodejs"
fi
_tmp_base="${CLAUDE_CODE_TMPDIR:-$_tmp_default}"

CLAUDE_HOME="$(canon "${RECLAIM_CLAUDE_HOME:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}}")"
SCRATCH_ROOT="$(canon "${RECLAIM_SCRATCH_ROOT:-${_tmp_base%/}/claude-$UID_N}")"
VERSIONS_DIR="$(canon "${RECLAIM_VERSIONS_DIR:-$HOME/.local/share/claude/versions}")"
BIN_LINK="${RECLAIM_BIN_LINK:-$HOME/.local/bin/claude}"
CLI_CACHE="$(canon "${RECLAIM_CLI_CACHE:-$_cache_default}")"
DESKTOP="${RECLAIM_DESKTOP_DIR-$_desktop_default}"
[ -n "$DESKTOP" ] && DESKTOP="$(canon "$DESKTOP")"
STATE="${RECLAIM_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/reclaim}"

if [ -n "${RECLAIM_DEV_ROOT+x}" ]; then
  DEV_ROOTS="$RECLAIM_DEV_ROOT"
else
  DEV_ROOTS=""
  for _d in "$HOME/Dev" "$HOME/dev" "$HOME/src" "$HOME/code" "$HOME/projects" "$HOME/work" "$HOME/repos"; do
    [ -d "$_d" ] && DEV_ROOTS="${DEV_ROOTS:+$DEV_ROOTS:}$_d"
  done
fi

PLAN_MAX_AGE="${RECLAIM_PLAN_MAX_AGE:-1800}"
SIDECAR_DAYS="${RECLAIM_SIDECAR_DAYS:-14}"
SCRATCH_DAYS="${RECLAIM_SCRATCH_DAYS:-3}"
MCP_LOG_DAYS="${RECLAIM_MCP_LOG_DAYS:-14}"
ACTIVE_MIN="${RECLAIM_ACTIVE_MINUTES:-120}"
for _n in "$PLAN_MAX_AGE" "$SIDECAR_DAYS" "$SCRATCH_DAYS" "$MCP_LOG_DAYS" "$ACTIVE_MIN"; do
  case "$_n" in ''|*[!0-9]*) die 2 "numeric RECLAIM_* settings must be non-negative integers (got '$_n')";; esac
done

PLAN="$STATE/plan.tsv"
STAMP="$(date +%Y%m%d-%H%M%S)"

# Gitignored directories that are regenerable; any OTHER ignored path (.env, a local DB,
# "Q3 target accounts.xlsx") makes a worktree HOLDS, because `git worktree remove` deletes ignored
# files without asking. Names match whole directory components only, never the file name itself:
#   REGEN_ANY   tool caches with unambiguous names, at any depth
#   REGEN_ROOT  generic build-output names, only directly under the worktree root or a package
#               root (a directory holding one of PKG_MANIFESTS): docs/out/ or notes/build/ hold
REGEN_ANY="node_modules __pycache__ .pytest_cache .mypy_cache .ruff_cache .hypothesis .tox .next .turbo .parcel-cache .gradle"
REGEN_ROOT="build dist out target coverage .cache"
REGENERABLE="$REGEN_ANY $REGEN_ROOT"
PKG_MANIFESTS="package.json Cargo.toml pyproject.toml setup.py setup.cfg go.mod pom.xml build.gradle build.gradle.kts settings.gradle settings.gradle.kts Gemfile composer.json CMakeLists.txt Makefile mix.exs Package.swift pubspec.yaml deno.json"

# ---------- test-mode guard ----------
TEST_ROOT_P=""
under_test_root() {
  local p
  p="$(physpath "$1" 2>/dev/null)" || p="$1"
  case "$p/" in "$TEST_ROOT_P"/*) return 0;; esac
  return 1
}
test_guard() {   # abort the whole run if a path escapes the test root
  [ -n "$TEST_ROOT_P" ] || return 0
  under_test_root "$1" || die 5 "test mode: refusing to touch $1 (outside RECLAIM_TEST_ROOT)"
}
guard_roots() {
  [ -n "${RECLAIM_TEST_ROOT:-}" ] || return 0
  TEST_ROOT_P="$(physdir "$RECLAIM_TEST_ROOT")"
  [ -n "$TEST_ROOT_P" ] || die 5 "RECLAIM_TEST_ROOT does not exist: $RECLAIM_TEST_ROOT"
  local r old_ifs
  for r in "$CLAUDE_HOME" "$SCRATCH_ROOT" "$VERSIONS_DIR" "$BIN_LINK" "$CLI_CACHE" "$DESKTOP" "$STATE"; do
    [ -n "$r" ] || continue
    under_test_root "$r" || die 5 "test mode: root $r is outside RECLAIM_TEST_ROOT"
  done
  old_ifs="$IFS"; IFS=:
  for r in $DEV_ROOTS; do
    [ -n "$r" ] || continue
    under_test_root "$r" || { IFS="$old_ifs"; die 5 "test mode: dev root $r is outside RECLAIM_TEST_ROOT"; }
  done
  IFS="$old_ifs"
}

# ---------- helpers ----------
kb() { [ -e "$1" ] || { echo 0; return; }; du -sk "$1" 2>/dev/null | awk '{s=$1} END{print s+0}'; }
row() {  # tier group path kb reason [repo] [sha]
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "${4:-0}" "$5" "${6:--}" "${7:--}" >> "$PLAN_TMP"
}
# A directory is quiet if no file beneath it changed in N days. The dir's own mtime is useless:
# a session scratchpad's mtime freezes at creation while writes land in children.
quiet_days() { [ -d "$1" ] || return 1; [ -z "$(find "$1" -type f -mtime -"$2" -print -quit 2>/dev/null)" ]; }
quiet_min()  { [ "$2" -eq 0 ] && return 0; [ -z "$(find "$1" -type f -mmin -"$2" -print -quit 2>/dev/null)" ]; }
has_jsonl()  { [ -n "$(find "$1" -name '*.jsonl' -print -quit 2>/dev/null)" ]; }
has_git()    { [ -n "$(find "$1" -name .git -print -quit 2>/dev/null)" ]; }
# Patterns are matched with [[ =~ ]] on the whole value, not `printf | grep -q`: under pipefail a grep -q that
# exits on its first match can fail the pipeline (SC2337), and grep would accept a value whose one line matches.
RE_SID='^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
RE_VERSION='^[0-9]+(\.[0-9]+)+([-+][0-9A-Za-z.]+)?$'
RE_PROJECT='^[A-Za-z0-9-]+$'
is_sid()     { [[ $1 =~ $RE_SID ]]; }
is_version() { [[ $1 =~ $RE_VERSION ]]; }
# sort -V is missing on macOS 12 and older; without it no version row is ever produced or applied.
HAVE_SORT_V=0
[ "$(printf '1.10\n1.9\n' | sort -V 2>/dev/null | head -n 1)" = 1.9 ] && HAVE_SORT_V=1
newest_version() {  # highest version-shaped entry name in a directory
  local e
  for e in "$1"/*; do [ -e "$e" ] && [ ! -L "$e" ] || continue; e="${e##*/}"; is_version "$e" && printf '%s\n' "$e"; done \
    | sort -V | tail -n 1
}
note() { printf '%s\n' "$*" >> "$NOTES"; }
# Paths with any control character (tab, newline, ESC, \x01 ...) are never listed: they would break
# the TSV plan and the JSON output, and nothing Claude creates is named that way.
has_tab_or_nl() { case "$1" in *[[:cntrl:]]*) return 0;; esac; return 1; }
in_list() {  # word list -> exact match of one whole word ("build dist" is not "build")
  local w
  for w in $2; do [ "$1" = "$w" ] && return 0; done
  return 1
}
human() { awk -v k="${1:-0}" 'BEGIN{ if(k>=1048576) printf "%.2f GB\n",k/1048576;
                                     else if(k>=1024) printf "%.0f MB\n",k/1024; else printf "%d KB\n",k }'; }
tilde() { local p="$1"; case "$p" in "$HOME"/*) p="~${p#"$HOME"}";; esac; printf '%s' "$p"; }
json_str() {  # pure bash: identical on BSD and GNU userlands
  local v="$1"
  v="${v//\\/\\\\}"; v="${v//\"/\\\"}"
  v="${v//$'\t'/\\t}"; v="${v//$'\n'/\\n}"; v="${v//$'\r'/\\r}"
  v="${v//[[:cntrl:]]/?}"   # any other control character: JSON forbids it raw
  printf '"%s"' "$v"
}
roots_sig() {
  printf '%s\n' "$CLAUDE_HOME" "$SCRATCH_ROOT" "$VERSIONS_DIR" "$CLI_CACHE" "$DESKTOP" "$DEV_ROOTS" | cksum | awk '{print $1}'
}

# ---------- liveness ----------
# Session liveness comes from the PID registry (sessions/<pid>.json joined against ps), not pgrep:
# a running session's argv is just "claude". Bias is deliberately toward false-live — a spared
# directory costs disk, a deleted live one costs work.
build_live_set() {
  : > "$LIVE"; : > "$CWDS"
  [ -n "${CLAUDE_CODE_SESSION_ID:-}" ] && echo "$CLAUDE_CODE_SESSION_ID" >> "$LIVE"
  local f pid
  for f in "$CLAUDE_HOME"/sessions/*.json; do
    [ -e "$f" ] || continue
    pid="$(basename "$f" .json)"
    case "$pid" in ''|*[!0-9]*) continue;; esac
    if ps -p "$pid" >/dev/null 2>&1; then
      # one-line files without trailing newline: extract per file
      grep -o '"sessionId" *: *"[^"]*"' "$f" 2>/dev/null | sed 's/.*"\([^"]*\)"$/\1/' >> "$LIVE"
    fi
  done
  # additive safety net: any session whose transcript was written recently
  if [ "$ACTIVE_MIN" -gt 0 ]; then
    find "$CLAUDE_HOME/projects" -mindepth 2 -maxdepth 2 -name '*.jsonl' -mmin -"$ACTIVE_MIN" 2>/dev/null \
      | sed -E 's#.*/([^/]+)\.jsonl$#\1#' >> "$LIVE"
  fi
  sort -u -o "$LIVE" "$LIVE"
  # working directories of every process we can see: a dir someone is cd'd into is in use
  case "$OPENCHECK" in
    lsof) lsof -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' ;;
    proc) for _p in /proc/[0-9]*; do readlink "$_p/cwd" 2>/dev/null; done ;;
  esac | sort -u > "$CWDS"
}
is_live() { [ -n "$1" ] && grep -qxF "$1" "$LIVE" 2>/dev/null; }
in_use()  { awk -v p="$1" '$0==p || index($0, p "/")==1 {f=1} END{exit !f}' "$CWDS" 2>/dev/null; }
resumable() {
  [ -n "${1:-}" ] || return 1
  [ -n "$(find "$CLAUDE_HOME/projects" -mindepth 2 -maxdepth 2 -name "$1.jsonl" -print -quit 2>/dev/null)" ]
}
desktop_running() {
  [ -n "$DESKTOP" ] || return 1
  pgrep -x Claude >/dev/null 2>&1 || pgrep -f 'Claude Helper' >/dev/null 2>&1 \
    || pgrep -f 'Claude\.app/Contents' >/dev/null 2>&1
}
# Open-file detection: lsof, else /proc (Linux without lsof), else assume everything is open.
if command -v lsof >/dev/null 2>&1; then OPENCHECK=lsof
elif [ -d /proc/self/fd ]; then OPENCHECK=proc
else OPENCHECK=none; fi
proc_open_paths() {
  local p f
  for p in /proc/[0-9]*; do
    readlink "$p/exe" 2>/dev/null
    for f in "$p"/fd/*; do readlink "$f" 2>/dev/null; done
  done
}
open_paths_under() {  # print open paths beneath a directory
  case "$OPENCHECK" in
    lsof) lsof -Fn +D "$1" 2>/dev/null | sed -n 's/^n//p' ;;
    proc) proc_open_paths | awk -v d="$1/" 'index($0, d)==1' ;;
  esac
}
open_under() {  # a directory with anything open beneath it, or an open file
  [ "$OPENCHECK" = none ] && return 0
  if [ -d "$1" ] && [ ! -L "$1" ]; then [ -n "$(open_paths_under "$1" | awk 'NR==1')" ]; else file_open "$1"; fi
}
file_open() {
  case "$OPENCHECK" in
    lsof) lsof -- "$1" >/dev/null 2>&1 ;;
    proc) grep -qxF -- "$1" < <(proc_open_paths) ;;
    *) return 0 ;;
  esac
}

# CLI builds to keep: current, symlink target, and every build with an open file handle. The
# process command line cannot identify a build (argv[0] is "claude"); open file handles
# (lsof, or /proc/<pid>/fd on Linux) are the only signal.
kept_versions() {
  claude --version 2>/dev/null | awk 'NR==1{print $1}'
  local link
  link="$(readlink "$BIN_LINK" 2>/dev/null)"
  [ -n "$link" ] && basename "$link"
  [ -d "$VERSIONS_DIR" ] && open_paths_under "$VERSIONS_DIR" \
    | sed -n "s#^$VERSIONS_DIR/##p" | cut -d/ -f1
}

# ---------- protection backstop ----------
# Independent of tiering and of valid_target: refuses bare state dirs, transcripts, memory,
# and any directory that contains a transcript.
is_protected() {
  local p="$1" b
  case "$p" in
    ""|/|"$HOME"|"$HOME"/) return 0 ;;
    "$CLAUDE_HOME"|"$SCRATCH_ROOT"|"$VERSIONS_DIR"|"$CLI_CACHE") return 0 ;;
    *.jsonl|*.jsonl.*|*/memory|*/memory/*|*/session-memory|*/session-memory/*|*/agent-memory|*/agent-memory/*) return 0 ;;
    */.git|*/.git/*) return 0 ;;
  esac
  [ -n "$DESKTOP" ] && [ "$p" = "$DESKTOP" ] && return 0
  case "$p" in
    "$CLAUDE_HOME"/*)
      b="${p#"$CLAUDE_HOME"/}"
      case "$b" in
        projects|projects/*/memory*|agent-memory|skills|skills/*|plugins|plugins/*|todos|jobs|jobs/*|daemon|daemon/*) return 0 ;;
        sessions|sessions/*|memory|file-history|file-history/*|history*|usage-data|worklog|statsig|plans|tasks) return 0 ;;
        session-env|shell-snapshots|paste-cache|backups|debug|downloads|settings*.json|.credentials.json|.claude.json|CLAUDE.md) return 0 ;;
        projects/*) [ "${b#projects/*/}" = "$b" ] && return 0 ;;  # projects/<project> itself
      esac ;;
  esac
  if [ -n "$DESKTOP" ]; then
    case "$p" in
      "$DESKTOP/Local Storage"*|"$DESKTOP/IndexedDB"*|"$DESKTOP/Session Storage"*|"$DESKTOP/WebStorage"*) return 0 ;;
      "$DESKTOP/local-agent-mode-sessions"*|"$DESKTOP/claude-code-sessions"*|"$DESKTOP/shared_proto_db"*) return 0 ;;
      "$DESKTOP/Cookies"*|"$DESKTOP/Partitions"*|"$DESKTOP/File System"*|"$DESKTOP"/*.json) return 0 ;;
      "$DESKTOP/vm_bundles"|"$DESKTOP/vm_bundles/claudevm.bundle") return 0 ;;
    esac
  fi
  [ -d "$p" ] && [ ! -L "$p" ] && has_jsonl "$p" && return 0
  return 1
}

# Whitelisted target shape per group, and the tiers each group may carry. A tampered or
# hand-edited plan row that does not fit is refused.
valid_target() {
  local tier="$1" group="$2" p="$3" b
  case "$group" in
    cli/versions)
      [ "$tier" = SAFE ] || return 1
      case "$p" in "$VERSIONS_DIR"/*) b="${p#"$VERSIONS_DIR"/}";; *) return 1;; esac
      case "$b" in */*) return 1;; esac
      is_version "$b" || return 1
      [ "$HAVE_SORT_V" = 1 ] || return 1
      [ "$b" != "$(newest_version "$VERSIONS_DIR")" ] ;;
    cli/downloads)
      [ "$tier" = SAFE ] || return 1
      case "$p" in "$CLAUDE_HOME/downloads"/*) b="${p#"$CLAUDE_HOME/downloads"/}";; *) return 1;; esac
      case "$b" in */*|.*) return 1;; esac
      [ -f "$p" ] ;;
    cli/sidecars)
      case "$tier" in SAFE|CONFIRM) ;; *) return 1;; esac
      case "$p" in "$CLAUDE_HOME/projects"/*) b="${p#"$CLAUDE_HOME/projects"/}";; *) return 1;; esac
      case "$b" in */*/*/*) return 1;; */*/tool-results|*/*/workflows) ;; *) return 1;; esac
      is_sid "$(basename "$(dirname "$p")")" ;;
    cli/debug)
      [ "$tier" = SAFE ] && [ "$p" = "$CLAUDE_HOME/debug" ] ;;
    cli/mcp-logs)
      [ "$tier" = SAFE ] || return 1
      case "$p" in "$CLI_CACHE"/*) b="${p#"$CLI_CACHE"/}";; *) return 1;; esac
      case "$b" in */*|.*|'') return 1;; esac ;;
    desktop/cache)
      [ "$tier" = CONFIRM ] && [ -n "$DESKTOP" ] || return 1
      case "$p" in
        "$DESKTOP/Cache"|"$DESKTOP/Code Cache"|"$DESKTOP/GPUCache"|"$DESKTOP/DawnWebGPUCache"|"$DESKTOP/DawnGraphiteCache"|"$DESKTOP/GraphiteDawnCache"|"$DESKTOP/GPUPersistentCache") return 0;;
      esac; return 1 ;;
    desktop/crash)
      [ "$tier" = CONFIRM ] && [ -n "$DESKTOP" ] || return 1
      [ "$p" = "$DESKTOP/Crashpad" ] || [ "$p" = "$DESKTOP/sentry" ] ;;
    desktop/versions)
      [ "$tier" = CONFIRM ] && [ -n "$DESKTOP" ] || return 1
      case "$p" in "$DESKTOP/claude-code"/*|"$DESKTOP/claude-code-vm"/*) ;; *) return 1;; esac
      b="$(basename "$p")"
      [ "$(dirname "$p")" = "$DESKTOP/claude-code" ] || [ "$(dirname "$p")" = "$DESKTOP/claude-code-vm" ] || return 1
      is_version "$b" || return 1
      [ "$HAVE_SORT_V" = 1 ] || return 1
      [ "$b" != "$(newest_version "$(dirname "$p")")" ] ;;     # never the newest bundled build
    desktop/vm)
      [ "$tier" = VM ] && [ -n "$DESKTOP" ] || return 1
      case "$p" in
        "$DESKTOP/vm_bundles/claudevm.bundle/rootfs.img"|"$DESKTOP/vm_bundles/claudevm.bundle/vmlinuz"|\
        "$DESKTOP/vm_bundles/claudevm.bundle/initrd"|"$DESKTOP/vm_bundles/claudevm.bundle/initrd-micro"|\
        "$DESKTOP/vm_bundles/claudevm.bundle/initrd-micro.zst") return 0;;
      esac; return 1 ;;
    scratchpads)
      [ "$tier" = CONFIRM ] || return 1
      case "$p" in "$SCRATCH_ROOT"/*) b="${p#"$SCRATCH_ROOT"/}";; *) return 1;; esac
      case "$b" in */*/*) return 1;; -*/*) ;; *) return 1;; esac
      [[ ${b%%/*} =~ $RE_PROJECT ]] || return 1
      is_sid "${b#*/}" ;;
    worktree-build)
      [ "$tier" = CONFIRM ] || return 1
      in_list "$(basename "$p")" "$REGENERABLE" || return 1
      b="$(safe_wt_of "$p")"; [ -n "$b" ] || return 1
      regen_path "$b" "${p#"$b"/}/" ;;
    *) return 1 ;;
  esac
}

# The only deletion primitive. Physical-path containment under the group's root, never the root
# itself, never through a symlink, and the test-mode guard.
safe_rm() {
  local p="$1" root="$2" pp rp
  [ -n "$p" ] && [ -n "$root" ] || return 1
  [ -L "$p" ] && { NOTE="is a symlink"; return 1; }
  pp="$(physpath "$p")" || { NOTE="cannot resolve"; return 1; }
  rp="$(physdir "$root")" || { NOTE="root missing"; return 1; }
  case "$pp" in "$rp"/?*) ;; *) NOTE="resolves outside $root"; return 1;; esac
  test_guard "$pp"
  if [ "$DRY_RUN" = 1 ]; then return 0; fi
  # a partial failure (permissions, busy files) is detected by the caller and reported as FAILED
  rm -rf -- "$pp" 2>/dev/null || true
}

# ---------- git hygiene ----------
# A repository under a dev root is not necessarily the user's own: a take-home or a bug repro can
# arrive as an archive with its .git inside. Repo-local config can make git run programs:
# core.fsmonitor and filter drivers fire during `git status`, hooks during `git update-ref`. Two
# layers keep the scan from running them:
#  1. Before reclaim runs any git command in a repository, gitdirs_risk reads its config files
#     (common dir config, config.worktree) with git's config parser alone: run from /, on the file,
#     includes not followed. A key that can run a program, an include, an unreadable or unparsable
#     config file marks the repository's worktrees HOLDS, and no git command runs there at all.
#  2. g runs every git command with system config off; fsmonitor, hooks and the untracked cache
#     switched off on the command line (command-line config outranks repo config and reaches git's
#     own child processes); no pager, no lazy fetch of missing objects, no prompt, stdin closed.
g() {
  GIT_CONFIG_NOSYSTEM=1 GIT_NO_LAZY_FETCH=1 GIT_TERMINAL_PROMPT=0 \
    command git --no-pager -c core.fsmonitor=false -c core.hooksPath=/dev/null -c core.untrackedCache=false \
    "$@" </dev/null
}
# A config key (as `git config --list` prints it: section and name lower-cased) that can make git
# run a program. Matching on the name catches every *.command, *.cmd, *.program, *.textconv ...
config_key_risky() {  # key value
  local k="$1" v="$2" sec name
  sec="${k%%.*}"; name="${k##*.}"
  case "$sec" in include|includeif|filter|pager) return 0 ;; esac
  case "$sec.$name" in
    core.fsmonitor)       # a boolean selects the built-in daemon (off on our command line); anything else is a hook
      case "$(printf '%s' "$v" | tr '[:upper:]' '[:lower:]')" in ''|true|false|yes|no|on|off|1|0) return 1 ;; esac
      return 0 ;;
    extensions.*)         # partialclone makes status fetch missing objects through a remote
      case "$name" in worktreeconfig|objectformat|compatobjectformat|refstorage|relativeworktrees|preciousobjects|noop|noop-v1) return 1 ;; esac
      return 0 ;;
    remote.promisor) return 0 ;;
    submodule.update) case "$v" in '!'*) return 0 ;; esac; return 1 ;;
  esac
  case "$name" in
    *command|*cmd|*program|*hook|hookspath|textconv|driver|helper|clean|smudge|process|external|difffilter) return 0 ;;
    pager|editor|askpass|gitproxy|uploadpack|receivepack|vcs) return 0 ;;
  esac
  return 1
}
RISK=""
config_file_risk() {  # config file -> sets RISK and succeeds when it can make git run a program
  local f="$1" rec k v
  [ -e "$f" ] || [ -L "$f" ] || return 1
  if [ ! -f "$f" ] || [ ! -r "$f" ]; then RISK="unreadable ${f##*/}"; return 0; fi
  if ! (cd / && GIT_CONFIG_NOSYSTEM=1 command git config --no-includes -z --file "$f" --list) \
       > "$RUN/config" 2>/dev/null </dev/null; then
    RISK="unparsable ${f##*/}"; return 0
  fi
  while IFS= read -r -d '' rec || [ -n "$rec" ]; do
    k="${rec%%$'\n'*}"
    if [ "$k" = "$rec" ]; then v=""; else v="${rec#*$'\n'}"; fi
    if config_key_risky "$k" "$v"; then
      case "$k" in *.*.*) k="${k%%.*}.*.${k##*.}" ;; esac     # the subsection is attacker text: drop it
      RISK="$(printf '%s' "$k" | tr -c 'A-Za-z0-9.*_-' '?')"
      return 0
    fi
  done < "$RUN/config"
  return 1
}
gitdirs_risk() {  # gitdir commondir -> sets RISK and succeeds when the repository's config can run a program
  config_file_risk "$2/config" && return 0
  config_file_risk "$2/config.worktree" && return 0
  [ "$1" != "$2" ] && config_file_risk "$1/config.worktree" && return 0
  return 1
}
# Resolve a checkout's git dir (GD) and common dir (CD), physically, from its .git entry the way git
# does (a directory, or a "gitdir: <path>" file; then <gitdir>/commondir), without running git in it.
git_dirs() {  # checkout dir
  local dir="$1" line c
  GD=""; CD=""
  if [ -d "$dir/.git" ]; then
    GD="$(physdir "$dir/.git")"
  elif [ -f "$dir/.git" ]; then
    line=""; IFS= read -r line < "$dir/.git" 2>/dev/null
    case "$line" in "gitdir: "?*) line="${line#gitdir: }"; line="${line%$'\r'}" ;; *) return 1 ;; esac
    case "$line" in /*) ;; *) line="$dir/$line" ;; esac
    GD="$(physdir "$line")"
  fi
  [ -n "$GD" ] || return 1
  CD="$GD"
  if [ -e "$GD/commondir" ] || [ -L "$GD/commondir" ]; then
    [ -f "$GD/commondir" ] || return 1            # a FIFO here would hang git (and this read)
    c=""; IFS= read -r c < "$GD/commondir" 2>/dev/null; c="${c%$'\r'}"
    [ -n "$c" ] || return 1
    case "$c" in /*) ;; *) c="$GD/$c" ;; esac
    CD="$(physdir "$c")"; [ -n "$CD" ] || return 1
  fi
}
wt_gitdir_ok() {  # worktree commondir -> its .git is a gitdir file into <commondir>/worktrees/; sets WGD
  WGD=""
  [ -f "$1/.git" ] && git_dirs "$1" && [ "$CD" = "$2" ] || return 1
  case "$GD" in "$2"/worktrees/?*) WGD="$GD"; return 0 ;; esac
  return 1
}
# The worktree registrations of a repository read straight from <commondir>/worktrees/<id>/, for a
# repository git must not run in. Same columns as the porcelain listing below.
raw_worktrees() {  # commondir
  local id p head br sha lk
  for id in "$1"/worktrees/*/; do
    [ -f "${id}gitdir" ] || continue
    p=""; IFS= read -r p < "${id}gitdir" 2>/dev/null; p="${p%$'\r'}"
    [ -n "$p" ] || continue
    case "$p" in /*) ;; *) p="${id}$p" ;; esac
    p="$(physpath "$p" 2>/dev/null || printf '%s' "$p")"; p="${p%/.git}"
    head=""; [ -f "${id}HEAD" ] && IFS= read -r head < "${id}HEAD" 2>/dev/null
    case "$head" in "ref: refs/heads/"?*) br="${head#ref: refs/heads/}"; sha="-" ;; *) br="(detached)"; sha="${head:--}" ;; esac
    lk=-; [ -e "${id}locked" ] && lk=locked
    printf '%s\t%s\t%s\t%s\t%s\n' "$p" "${sha//[[:cntrl:]]/?}" "${br//[[:cntrl:]]/?}" - "$lk"
  done
}

# ---------- worktree census (always dynamic) ----------
claude_owned_wt() {
  case "$1" in
    "$CLAUDE_HOME/jobs"/*) return 1 ;;          # background-job state: keep (official docs)
    "$SCRATCH_ROOT"/*|*/.claude/worktrees/*) return 0 ;;
  esac
  return 1
}
discover_repos() {
  local old_ifs r d gf
  {
    old_ifs="$IFS"; IFS=:
    for r in $DEV_ROOTS; do
      IFS="$old_ifs"
      [ -d "$r" ] || continue
      for d in "$r"/*/; do
        [ -e "${d}.git" ] || continue
        printf '%s\t%s\n' "$(inode "${d}.git")" "$(physdir "$d")"
      done
    done
    IFS="$old_ifs"
    # worktrees Claude created under the scratch root point back at their repo
    if [ -d "$SCRATCH_ROOT" ]; then
      find "$SCRATCH_ROOT" -mindepth 2 -maxdepth 6 -name .git -type f 2>/dev/null | while IFS= read -r gf; do
        git_dirs "$(dirname "$gf")" || continue      # resolved from the files: git never runs here
        d="$CD"
        [ "$(basename "$d")" = .git ] && printf '%s\t%s\n' "$(inode "$d")" "$(physdir "$(dirname "$d")")"
      done
    fi
  } | awk -F'\t' '$2!="" && !seen[$1]++ {print $2}'   # dedupe by inode: ~/Dev and ~/dev may be one dir
}
inode() { stat -c %d:%i "$1" 2>/dev/null || stat -f %d:%i "$1" 2>/dev/null; }
pkg_root() {  # worktree reldir -> succeed for the worktree root or a directory holding a package manifest
  local m
  [ -z "$2" ] && return 0
  for m in $PKG_MANIFESTS; do [ -f "$1/$2/$m" ] && return 0; done
  return 1
}
regen_path() {  # worktree relpath -> succeed when an ignored path lies inside a regenerable directory
  local wtp="$1" dir comp prefix="" isdir=0
  has_tab_or_nl "$2" && return 1
  case "$2" in */) dir="${2%/}"; isdir=1 ;; */*) dir="${2%/*}" ;; *) return 1 ;; esac   # never the file name itself
  while [ -n "$dir" ]; do
    comp="${dir%%/*}"
    case "$dir" in */*) dir="${dir#*/}" ;; *) dir="" ;; esac
    in_list "$comp" "$REGEN_ANY" && return 0
    # A generic name counts only as the ignored directory itself (`--ignored=matching` lists an
    # ignored directory alone, as "dist/"). A file ignored inside a tracked target/ is someone's file.
    [ -z "$dir" ] && [ "$isdir" = 1 ] && in_list "$comp" "$REGEN_ROOT" && pkg_root "$wtp" "$prefix" && return 0
    prefix="${prefix:+$prefix/}$comp"
  done
  return 1
}
# `git status -z`: NUL-terminated records, paths never quoted. Sets ST_DIRTY (count), ST_KEEP
# (ignored paths that are not regenerable) and ST_REGEN (regenerable ones), one per line, with any
# control character shown as '?'. Submodules are not entered: their config is not checked.
wt_status() {  # worktree
  local rec xy p skip=0
  ST_DIRTY=0; ST_KEEP=""; ST_REGEN=""
  g -C "$1" --no-optional-locks status --porcelain=v1 -z --ignored=matching -uall --ignore-submodules=all \
    > "$RUN/status" 2>/dev/null || return 1
  while IFS= read -r -d '' rec || [ -n "$rec" ]; do
    if [ "$skip" = 1 ]; then skip=0; continue; fi      # the source path of a rename or copy
    xy="${rec:0:2}"; p="${rec:3}"
    if [ "$xy" = '!!' ]; then
      if regen_path "$1" "$p"; then ST_REGEN="$ST_REGEN${p//[[:cntrl:]]/?}"$'\n'
      else ST_KEEP="$ST_KEEP${p//[[:cntrl:]]/?}"$'\n'; fi
    else
      ST_DIRTY=$((ST_DIRTY + 1))
      case "$xy" in *R*|*C*) skip=1 ;; esac
    fi
  done < "$RUN/status"
}
first3() {  # newline-separated list -> "a, b, c (+N more)"
  local n out
  n="$(printf '%s' "$1" | grep -c .)"
  out="$(printf '%s' "$1" | awk 'NR<=3' | sed 's/$/, /' | tr -d '\n')"; out="${out%, }"
  [ "${n:-0}" -gt 3 ] && out="$out (+$((n - 3)) more)"
  printf '%s' "$out"
}
safe_wt_of() {  # path -> the SAFE worktree it lies in, from the current census
  awk -F'\t' -v p="$1" '$1=="SAFE" && index(p, $3 "/")==1 {print $3; exit}' "$WT"
}
scan_worktrees() {
  : > "$WT"
  local repo rcd risk
  discover_repos > "$RUN/repos.txt"
  while IFS= read -r repo; do
    [ -n "$repo" ] || continue
    git_dirs "$repo" || continue
    rcd="$CD"; risk=""
    gitdirs_risk "$GD" "$CD" && risk="$RISK"
    if [ -n "$risk" ]; then
      raw_worktrees "$rcd" > "$RUN/wtlist"      # git must not run in this repository at all
    else
      g -C "$repo" rev-parse --git-dir >/dev/null 2>&1 || continue
      g -C "$repo" worktree list --porcelain 2>/dev/null | awk '
        function flush(){ if(p!="" && n>1) printf "%s\t%s\t%s\t%s\t%s\n", p, h, (b==""?"(detached)":b), (pr?"prunable":"-"), (lk?"locked":"-");
                          p="";h="";b="";pr=0;lk=0 }
        /^worktree /{ n++; p=substr($0,10) } /^HEAD /{h=substr($0,6)}
        /^branch /{b=substr($0,8); sub(/^refs\/heads\//,"",b)} /^detached/{b="(detached)"}
        /^prunable/{pr=1} /^locked/{lk=1}
        /^$/{flush()} END{flush()}' > "$RUN/wtlist"
      # (n>1 skips the first entry, which is always the main checkout)
    fi
    local wtp sha br prun lock verdict reason remote
    while IFS=$'\t' read -r wtp sha br prun lock; do
      [ -n "$wtp" ] || continue
      has_tab_or_nl "$wtp" && continue
      [ -d "$wtp" ] && wtp="$(physdir "$wtp")"
      if ! claude_owned_wt "$wtp"; then
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "OUT" "$repo" "$wtp" "$br" "$sha" 0 "not in a Claude-owned location" >> "$WT"
        continue
      fi
      verdict=HOLDS; reason=""
      if [ -n "$risk" ]; then
        reason="repository config can run commands ($risk); git not run here"
      elif [ "$lock" = locked ]; then
        reason="locked (git worktree lock)"
      elif [ ! -d "$wtp" ]; then
        verdict=GONE; reason="directory absent; prune only"
      elif [ "$prun" = prunable ] && ! git_dirs "$wtp"; then
        verdict=GONE; reason="prunable, gitdir link broken; prune only"
      elif ! wt_gitdir_ok "$wtp" "$rcd"; then
        reason="its .git does not point back into this repository; git not run here"
      elif config_file_risk "$WGD/config.worktree"; then
        reason="worktree config can run commands ($RISK); git not run here"
      elif wt_owner_active "$wtp"; then
        reason="$OWNER_NOTE"
      elif in_use "$wtp"; then
        reason="a running process has its working directory here"
      elif [ "$ACTIVE_MIN" -gt 0 ] && [ -n "$(find "$wtp" \( -name .git -o -name node_modules \) -prune -o -type f -mmin -"$ACTIVE_MIN" -print -quit 2>/dev/null)" ]; then
        reason="files changed within ${ACTIVE_MIN} min"
      elif [ -n "$(find "$wtp" \( -path "$wtp/.git" -o -name node_modules \) -prune -o -name .git -print -quit 2>/dev/null)" ]; then
        # git worktree remove checks cleanliness with a status that enters populated submodules,
        # whose own config was never checked
        reason="contains a nested git repository (populated submodule or clone)"
      elif ! wt_status "$wtp"; then
        reason="git status failed"
      elif [ "$ST_DIRTY" -gt 0 ]; then
        reason="$ST_DIRTY uncommitted or untracked file(s)"
      elif [ -n "$ST_KEEP" ]; then
        reason="ignored files would be lost: $(first3 "$ST_KEEP")"
      elif ! remote="$(g -C "$repo" branch -r --contains "$sha" 2>/dev/null | grep -c .)"; then
        # a HEAD on no remote ref is reachable from nothing: removal loses it at gc
        reason="HEAD $(printf '%s' "$sha" | cut -c1-8) on no remote ref"
      else
        verdict=SAFE; reason="clean; HEAD on $remote remote ref(s); unlocked"
        [ -n "$ST_REGEN" ] && reason="$reason; ignored build dirs removed with it: $(first3 "$ST_REGEN")"
      fi
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$verdict" "$repo" "$wtp" "$br" "$sha" \
        "$( [ "$verdict" = SAFE ] && kb "$wtp" || echo 0)" "$reason" >> "$WT"
    done < "$RUN/wtlist"
  done < "$RUN/repos.txt"
}
# Does a running (or recently active) session own this worktree? Sets OWNER_NOTE when it does.
#   <scratch>/<project>/<session>/...           -> that session
#   <repo>/.claude/worktrees/agent-<id>         -> projects/*/<sid>/subagents/**/agent-<id>.jsonl
#   <repo>/.claude/worktrees/wf_<x>-<n>         -> projects/*/<sid>/subagents/workflows/wf_<x>/
#   any other .claude/worktrees entry           -> unknown owner: held while any session of
#                                                  that repo wrote a transcript recently
encode_project() { printf '%s' "$1" | sed 's/[^A-Za-z0-9]/-/g'; }
recent_jsonl() { [ "$ACTIVE_MIN" -gt 0 ] && [ -n "$(find "$@" -name '*.jsonl' -mmin -"$ACTIVE_MIN" -print -quit 2>/dev/null)" ]; }
wt_owner_active() {
  local wtp="$1" rest sid name hit repo enc d
  OWNER_NOTE=""
  case "$wtp" in
    "$SCRATCH_ROOT"/*/*/*)
      rest="${wtp#"$SCRATCH_ROOT"/*/}"; sid="${rest%%/*}"
      is_live "$sid" && { OWNER_NOTE="session is live"; return 0; }
      return 1 ;;
    */.claude/worktrees/*) ;;
    *) return 1 ;;
  esac
  name="${wtp##*/}"; hit=""
  case "$name" in
    agent-*) hit="$(find "$CLAUDE_HOME/projects" -mindepth 4 -maxdepth 7 -path '*/subagents/*' -name "$name.jsonl" -print 2>/dev/null | head -n 1)" ;;
    wf_*-*)  hit="$(find "$CLAUDE_HOME/projects" -mindepth 5 -maxdepth 6 -type d -path '*/subagents/workflows/*' -name "${name%-*}" -print 2>/dev/null | head -n 1)" ;;
  esac
  if [ -n "$hit" ]; then
    rest="${hit#"$CLAUDE_HOME/projects"/*/}"; sid="${rest%%/*}"
    is_live "$sid" && { OWNER_NOTE="owning session is live"; return 0; }
    recent_jsonl "$hit" && { OWNER_NOTE="owning agent wrote its transcript within ${ACTIVE_MIN} min"; return 0; }
    return 1
  fi
  # unknown owner: conservative while the repo (or anything beneath it) has an active session
  repo="${wtp%/.claude/worktrees/*}"; enc="$(encode_project "$repo")"
  for d in "$CLAUDE_HOME/projects/$enc" "$CLAUDE_HOME/projects/$enc"-*; do
    [ -d "$d" ] || continue
    recent_jsonl "$d" && { OWNER_NOTE="owner unknown and a session in this repo is active"; return 0; }
    for sid in $(find "$d" -mindepth 1 -maxdepth 1 -name '*.jsonl' 2>/dev/null | sed 's#.*/##; s/\.jsonl$//'); do
      is_live "$sid" && { OWNER_NOTE="owner unknown and a session in this repo is live"; return 0; }
    done
  done
  return 1
}
wt_lookup() { awk -F'\t' -v p="$1" '$3==p' "$WT" | head -n 1; }

# ---------- scan ----------
debug_eligible() {  # print debug log files that may go: session not live, quiet, not `latest`
  local d="$CLAUDE_HOME/debug" latest f sid
  [ -d "$d" ] || return 0
  latest="$(readlink "$d/latest" 2>/dev/null)"; latest="$(basename "${latest:-none}")"
  find "$d" -mindepth 1 -maxdepth 1 -type f -name '*.txt' 2>/dev/null | while IFS= read -r f; do
    sid="$(basename "$f" .txt)"
    [ "$sid.txt" = "$latest" ] && continue
    is_live "$sid" && continue
    [ "$ACTIVE_MIN" -gt 0 ] && [ -n "$(find "$f" -mmin -"$ACTIVE_MIN" -print 2>/dev/null)" ] && continue
    printf '%s\n' "$f"
  done
}

do_scan() {
  PLAN_TMP="$RUN/plan.tsv"; : > "$PLAN_TMP"
  build_live_set
  scan_worktrees
  local cur v f d sid n k proj pname base

  [ "$OPENCHECK" = none ] && note "open-file detection unavailable (no lsof, no /proc): builds are treated as in use"
  [ "$HAVE_SORT_V" = 1 ] || note "version rows skipped: sort -V unavailable (CLI and Desktop builds not considered)"
  # --- SAFE: superseded CLI builds ---
  cur="$(claude --version 2>/dev/null | awk 'NR==1{print $1}')"
  if [ -d "$VERSIONS_DIR" ] && [ "$HAVE_SORT_V" = 1 ]; then
    kept_versions | sort -u > "$RUN/keep"
    if [ -s "$RUN/keep" ]; then
      for v in "$VERSIONS_DIR"/*; do [ -e "$v" ] && basename "$v"; done | grep -E '^[0-9]' | sort -V | sed '$d' \
        | while IFS= read -r v; do
          is_version "$v" || continue
          if grep -qxF "$v" "$RUN/keep" || open_under "$VERSIONS_DIR/$v"; then
            row SPARED cli/versions "$VERSIONS_DIR/$v" "$(kb "$VERSIONS_DIR/$v")" "kept: current, symlink target, or open (or open files cannot be checked)"
            continue
          fi
          row SAFE cli/versions "$VERSIONS_DIR/$v" "$(kb "$VERSIONS_DIR/$v")" "superseded build (current ${cur:-unknown})"
        done
    fi
  fi

  # --- SAFE: stale installer downloads (old, non-current, not open) ---
  if [ -d "$CLAUDE_HOME/downloads" ] && [ -n "$cur" ]; then
    find "$CLAUDE_HOME/downloads" -mindepth 1 -maxdepth 1 -type f ! -name ".*" ! -name "*$cur*" -mtime +0 2>/dev/null \
      | while IFS= read -r f; do
        has_tab_or_nl "$f" && continue
        file_open "$f" && continue
        row SAFE cli/downloads "$f" "$(kb "$f")" "installer for a non-current version, >1 day old"
      done
  fi

  # --- SAFE/CONFIRM: per-session sidecars (tool-results, workflows) — never subagents/ ---
  find "$CLAUDE_HOME/projects" -mindepth 3 -maxdepth 3 -type d \( -name tool-results -o -name workflows \) 2>/dev/null \
    | while IFS= read -r d; do
      has_tab_or_nl "$d" && continue
      sid="$(basename "$(dirname "$d")")"
      is_sid "$sid" || continue
      k="$(kb "$d")"
      if has_jsonl "$d"; then row SPARED cli/sidecars "$d" "$k" "contains *.jsonl transcripts — never deleted"; continue; fi
      is_live "$sid" && { row SPARED cli/sidecars "$d" "$k" "session is live"; continue; }
      in_use "$d" && { row SPARED cli/sidecars "$d" "$k" "in use by a running process"; continue; }
      quiet_days "$d" "$SIDECAR_DAYS" || { row SPARED cli/sidecars "$d" "$k" "written within ${SIDECAR_DAYS}d"; continue; }
      if resumable "$sid"; then
        row CONFIRM cli/sidecars "$d" "$k" "session resumable (transcript kept either way)"
      else
        row SAFE cli/sidecars "$d" "$k" "no transcript for this session; idle >${SIDECAR_DAYS}d"
      fi
    done
  n="$(find "$CLAUDE_HOME/projects" -mindepth 3 -maxdepth 3 -type d -name subagents 2>/dev/null | wc -l | tr -d ' ')"
  [ "${n:-0}" -gt 0 ] && row SPARED protected "$CLAUDE_HOME/projects/*/*/subagents" \
    "$(find "$CLAUDE_HOME/projects" -mindepth 3 -maxdepth 3 -type d -name subagents -exec du -sk {} + 2>/dev/null | awk '{s+=$1}END{print s+0}')" \
    "$n subagent transcript dir(s) — transcripts are never deleted (cleanupPeriodDays handles them)"

  # --- SAFE: debug logs of sessions that are not running ---
  if [ -d "$CLAUDE_HOME/debug" ]; then
    debug_eligible > "$RUN/debug"
    n="$(grep -c . "$RUN/debug" || true)"
    if [ "${n:-0}" -gt 0 ]; then
      k="$(tr '\n' '\0' < "$RUN/debug" | xargs -0 du -sk 2>/dev/null | awk '{s+=$1}END{print s+0}')"
      row SAFE cli/debug "$CLAUDE_HOME/debug" "$k" "$n debug log(s) of sessions not running (files only; latest kept)"
    fi
  fi

  # --- SAFE: idle MCP log dirs ---
  if [ -d "$CLI_CACHE" ]; then
    find "$CLI_CACHE" -mindepth 1 -maxdepth 1 -type d ! -name '.*' 2>/dev/null | while IFS= read -r d; do
      has_tab_or_nl "$d" && continue
      quiet_days "$d" "$MCP_LOG_DAYS" && row SAFE cli/mcp-logs "$d" "$(kb "$d")" "MCP logs idle >${MCP_LOG_DAYS}d"
    done
  fi

  # --- Desktop (macOS): caches, crash dumps, bundled builds, VM image ---
  if [ -n "$DESKTOP" ] && [ -d "$DESKTOP" ]; then
    local running=0 tier
    desktop_running && running=1
    for c in Cache "Code Cache" GPUCache DawnWebGPUCache DawnGraphiteCache GraphiteDawnCache GPUPersistentCache; do
      [ -d "$DESKTOP/$c" ] || continue
      if [ "$running" = 1 ]; then row SPARED desktop/cache "$DESKTOP/$c" "$(kb "$DESKTOP/$c")" "Claude Desktop is running"
      else row CONFIRM desktop/cache "$DESKTOP/$c" "$(kb "$DESKTOP/$c")" "Chromium cache; rebuilds on next launch"; fi
    done
    for c in Crashpad sentry; do
      [ -d "$DESKTOP/$c" ] || continue
      if [ "$running" = 1 ]; then row SPARED desktop/crash "$DESKTOP/$c" "$(kb "$DESKTOP/$c")" "Claude Desktop is running"
      else row CONFIRM desktop/crash "$DESKTOP/$c" "$(kb "$DESKTOP/$c")" "crash reports"; fi
    done
    for base in claude-code claude-code-vm; do
      [ -d "$DESKTOP/$base" ] && [ "$HAVE_SORT_V" = 1 ] || continue
      for v in "$DESKTOP/$base"/*; do [ -d "$v" ] && basename "$v"; done | while IFS= read -r v; do
        is_version "$v" && printf '%s\n' "$v"
      done | sort -V | sed '$d' | while IFS= read -r v; do
        d="$DESKTOP/$base/$v"
        if [ "$running" = 1 ]; then row SPARED desktop/versions "$d" "$(kb "$d")" "Claude Desktop is running"
        elif open_under "$d"; then row SPARED desktop/versions "$d" "$(kb "$d")" "open by a running process"
        else row CONFIRM desktop/versions "$d" "$(kb "$d")" "superseded bundled build"; fi
      done
    done
    local B="$DESKTOP/vm_bundles/claudevm.bundle"
    if [ -d "$B" ]; then
      tier=VM; [ "$running" = 1 ] && tier=SPARED
      for f in rootfs.img vmlinuz initrd initrd-micro initrd-micro.zst; do
        [ -f "$B/$f" ] || continue
        if [ "$tier" = VM ]; then row VM desktop/vm "$B/$f" "$(kb "$B/$f")" "content-addressed image; re-download is UNVERIFIED"
        else row SPARED desktop/vm "$B/$f" "$(kb "$B/$f")" "Claude Desktop is running"; fi
      done
      for f in sessiondata.img efivars.fd machineIdentifier macAddress gvisorMacAddress vmIP; do
        [ -e "$B/$f" ] && row SPARED protected "$B/$f" "$(kb "$B/$f")" "local VM identity/state — not regenerable"
      done
    fi
  fi

  # --- CONFIRM: session scratchpads (<root>/<project>/<session-uuid> only) ---
  if [ -d "$SCRATCH_ROOT" ]; then
    for proj in "$SCRATCH_ROOT"/*/; do
      [ -d "$proj" ] || continue
      proj="${proj%/}"; pname="$(basename "$proj")"
      case "$pname" in -*) ;; *) continue;; esac
      [[ $pname =~ $RE_PROJECT ]] || continue
      for d in "$proj"/*/; do
        [ -d "$d" ] || continue
        d="${d%/}"; sid="$(basename "$d")"
        is_sid "$sid" || continue
        k="$(kb "$d")"
        if is_live "$sid"; then row SPARED scratchpads "$d" "$k" "session is live"; continue; fi
        if in_use "$d"; then row SPARED scratchpads "$d" "$k" "in use by a running process"; continue; fi
        if awk -F'\t' -v p="$d/" 'index($3, p)==1 {f=1} END{exit !f}' "$WT"; then
          row SPARED scratchpads "$d" "$k" "holds git worktree(s) — see WORKTREE"; continue
        fi
        if has_git "$d"; then row SPARED scratchpads "$d" "$k" "contains an unregistered .git"; continue; fi
        if has_jsonl "$d"; then row SPARED scratchpads "$d" "$k" "contains *.jsonl — never deleted"; continue; fi
        quiet_days "$d" "$SCRATCH_DAYS" || { row SPARED scratchpads "$d" "$k" "written within ${SCRATCH_DAYS}d"; continue; }
        if resumable "$sid"; then row CONFIRM scratchpads "$d" "$k" "session resumable but not running; scratch files only"
        else row CONFIRM scratchpads "$d" "$k" "session not running, no worktree, idle >${SCRATCH_DAYS}d"; fi
      done
    done
  fi

  # --- WORKTREE rows ---
  local wv repo wtp br sha size reason nd nm
  while IFS=$'\t' read -r wv repo wtp br sha size reason; do
    case "$wv" in
      SAFE)  row WORKTREE worktree "$wtp" "$size" "SAFE — $br — $reason" "$repo" "$sha" ;;
      GONE)  row WORKTREE worktree "$wtp" 0 "GONE — $br — $reason" "$repo" "$sha" ;;
      HOLDS) row SPARED worktree "$wtp" "$(kb "$wtp")" "HOLDS — $br — $reason" "$repo" "$sha" ;;
      OUT)   row SPARED worktree "$wtp" 0 "out of scope — $br — $reason" "$repo" "$sha" ;;
    esac
  done < "$WT"
  # gitignored build output inside SAFE worktrees (outermost match only: no double counting)
  awk -F'\t' '$1=="SAFE"{print $3}' "$WT" | while IFS= read -r wtp; do
    find "$wtp" -maxdepth 3 -name .git -prune -o -type d \( -name node_modules -o -name build -o -name dist -o -name .next -o -name target \) -print -prune 2>/dev/null \
      | while IFS= read -r nd; do
        has_tab_or_nl "$nd" && continue
        regen_path "$wtp" "${nd#"$wtp"/}/" || continue
        g -C "$wtp" check-ignore -q -- "$nd" 2>/dev/null || continue
        nm="$(kb "$nd")"
        [ "$nm" -gt 10240 ] && row CONFIRM worktree-build "$nd" "$nm" "gitignored build output; rebuildable"
      done
  done

  # --- SPARED: named so the report proves they were considered ---
  for f in "$CLAUDE_HOME/jobs" "$CLAUDE_HOME/daemon" "$CLAUDE_HOME/skills" "$CLAUDE_HOME/plugins" \
           "$CLAUDE_HOME/agent-memory" "$CLAUDE_HOME/sessions" "$CLAUDE_HOME/file-history" "$CLAUDE_HOME/history.jsonl"; do
    [ -e "$f" ] && row SPARED protected "$f" "$(kb "$f")" "state to keep — never touched"
  done
  if [ -n "$DESKTOP" ]; then
    for f in "Local Storage" IndexedDB "Session Storage" WebStorage local-agent-mode-sessions claude-code-sessions; do
      [ -e "$DESKTOP/$f" ] && row SPARED protected "$DESKTOP/$f" "$(kb "$DESKTOP/$f")" "Desktop auth/session state — never touched"
    done
  fi
  n="$(find "$CLAUDE_HOME/projects" -mindepth 2 -maxdepth 2 -name '*.jsonl' 2>/dev/null | wc -l | tr -d ' ')"
  [ "${n:-0}" -gt 0 ] && row SPARED protected "$CLAUDE_HOME/projects/*/*.jsonl" \
    "$(find "$CLAUDE_HOME/projects" -mindepth 2 -maxdepth 2 -name '*.jsonl' -exec du -sk {} + 2>/dev/null | awk '{s+=$1}END{print s+0}')" \
    "$n session transcript(s) — never deleted (use cleanupPeriodDays or claude purge)"
  n="$(find "$CLAUDE_HOME/projects" -mindepth 2 -maxdepth 2 -type d -name memory 2>/dev/null | wc -l | tr -d ' ')"
  [ "${n:-0}" -gt 0 ] && row SPARED protected "$CLAUDE_HOME/projects/*/memory" 0 "$n auto-memory dir(s) — never deleted"

  # atomically publish the plan with its header
  mkdir -p "$STATE" && chmod 700 "$STATE" 2>/dev/null
  if ! { printf '#reclaim-plan\t1\t%s\t%s\n' "$(date +%s)" "$(roots_sig)"; cat "$PLAN_TMP"; } > "$PLAN.tmp.$$" \
     || ! mv -f "$PLAN.tmp.$$" "$PLAN"; then
    die 1 "cannot write plan to $PLAN"
  fi

  if [ "$JSON" = 1 ]; then render_json_plan; else render_report; fi
}

render_report() {
  local tier tot
  echo
  echo "CLAUDE DISK RECLAIM — $(date '+%Y-%m-%d %H:%M')"
  printf 'live sessions: %s   worktrees checked: %s   desktop: %s\n' \
    "$(grep -c . "$LIVE" || true)" "$(grep -vc '^OUT' "$WT" || true)" \
    "$( if [ -z "$DESKTOP" ]; then echo 'not scanned (macOS only)'; elif desktop_running; then echo RUNNING; else echo closed; fi)"
  for tier in SAFE CONFIRM WORKTREE VM SPARED; do
    tot="$(awk -F'\t' -v t="$tier" '$1==t{s+=$4; n++}END{print n+0}' "$PLAN_TMP")"
    [ "$tot" -eq 0 ] && continue
    echo
    if [ "$tier" = SPARED ]; then echo "── SPARED (considered, deliberately not deleted)"
    else echo "── $tier — $(human "$(awk -F'\t' -v t="$tier" '$1==t{s+=$4}END{print s+0}' "$PLAN_TMP")")"; fi
    awk -F'\t' -v t="$tier" '$1==t' "$PLAN_TMP" | sort -t"$(printf '\t')" -k4,4nr | while IFS=$'\t' read -r _ g p k r _ _; do
      printf '  %10s  %-18s %s\n             %s\n' "$(human "$k")" "$g" "$(tilde "$p")" "$r"
    done
  done
  echo
  awk -F'\t' '{t[$1]+=$4} END{printf "%d %d %d %d %d\n", t["SAFE"], t["CONFIRM"], t["WORKTREE"], t["VM"], t["SPARED"]}' "$PLAN_TMP" \
    | { read -r a b c d e; printf 'TOTALS  safe %s | confirm %s | worktree %s | vm %s | spared %s\n' \
          "$(human "$a")" "$(human "$b")" "$(human "$c")" "$(human "$d")" "$(human "$e")"; }
  [ -s "$NOTES" ] && sed 's/^/note: /' "$NOTES"
  echo "plan: $PLAN (valid for ${PLAN_MAX_AGE}s)"
}

render_json_plan() {
  local first=1 t g p k r repo sha
  printf '{"version":%s,"plan":%s,"generated":%s,"desktop":%s,"live_sessions":%s,"totals_kb":' \
    "$(json_str "$VERSION")" "$(json_str "$PLAN")" "$(date +%s)" \
    "$(json_str "$( if [ -z "$DESKTOP" ]; then echo unsupported; elif desktop_running; then echo running; else echo closed; fi)")" \
    "$(grep -c . "$LIVE" || true)"
  awk -F'\t' '{t[$1]+=$4} END{printf "{\"SAFE\":%d,\"CONFIRM\":%d,\"WORKTREE\":%d,\"VM\":%d,\"SPARED\":%d}", t["SAFE"], t["CONFIRM"], t["WORKTREE"], t["VM"], t["SPARED"]}' "$PLAN_TMP"
  printf ',"notes":['
  local nf=1 nl
  while IFS= read -r nl; do [ "$nf" = 1 ] || printf ','; nf=0; json_str "$nl"; done < "$NOTES"
  printf '],"rows":['
  while IFS=$'\t' read -r t g p k r repo sha; do
    [ "$first" = 1 ] || printf ','; first=0
    printf '{"tier":%s,"group":%s,"path":%s,"kb":%s,"reason":%s' "$(json_str "$t")" "$(json_str "$g")" "$(json_str "$p")" "${k:-0}" "$(json_str "$r")"
    [ "$repo" != "-" ] && printf ',"repo":%s,"sha":%s' "$(json_str "$repo")" "$(json_str "$sha")"
    printf '}'
  done < "$PLAN_TMP"
  printf ']}\n'
}

# ---------- apply ----------
REFUSED=0
result() {  # status tier group path kb note
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "${5:-0}" "${6:-}" >> "$RESULTS"
  case "$1" in REFUSED|FAILED) REFUSED=$((REFUSED + 1));; esac
  return 0
}

# Per-row liveness re-check at apply time. Sets NOTE and fails when the row must be skipped.
recheck() {
  local group="$1" p="$2" sid wtroot
  NOTE=""
  case "$group" in
    cli/versions)
      kept_versions | sort -u > "$RUN/keep"
      grep -qxF "$(basename "$p")" "$RUN/keep" && { NOTE="now current, symlink target, or in use"; return 1; }
      open_under "$p" && { NOTE="a running session has it open"; return 1; } ;;
    cli/downloads)
      file_open "$p" && { NOTE="file is open"; return 1; }
      [ -n "$(find "$p" -mtime -1 -print 2>/dev/null)" ] && { NOTE="modified within a day (download in progress?)"; return 1; } ;;
    cli/sidecars)
      sid="$(basename "$(dirname "$p")")"
      is_live "$sid" && { NOTE="session went live"; return 1; }
      in_use "$p" && { NOTE="in use by a running process"; return 1; }
      quiet_days "$p" "$SIDECAR_DAYS" || { NOTE="written since the scan"; return 1; } ;;
    cli/mcp-logs)
      quiet_days "$p" "$MCP_LOG_DAYS" || { NOTE="written since the scan"; return 1; } ;;
    desktop/cache|desktop/crash)
      desktop_running && { NOTE="Claude Desktop is running"; return 1; } ;;
    desktop/versions|desktop/vm)
      desktop_running && { NOTE="Claude Desktop is running"; return 1; }
      if [ -d "$p" ]; then open_under "$p" && { NOTE="open by a running process"; return 1; }
      else file_open "$p" && { NOTE="file is open"; return 1; }; fi ;;
    scratchpads)
      sid="$(basename "$p")"
      is_live "$sid" && { NOTE="session went live"; return 1; }
      in_use "$p" && { NOTE="in use by a running process"; return 1; }
      has_git "$p" && { NOTE="still contains a git checkout"; return 1; }
      awk -F'\t' -v q="$p/" 'index($3, q)==1 {f=1} END{exit !f}' "$WT" && { NOTE="still holds a registered worktree"; return 1; }
      quiet_days "$p" "$SCRATCH_DAYS" || { NOTE="written since the scan"; return 1; } ;;
    worktree-build)
      in_use "$p" && { NOTE="in use by a running process"; return 1; }
      # run git from the worktree root the census vetted, never from a directory inside it
      wtroot="$(safe_wt_of "$p")"
      if [ -z "$wtroot" ] || ! g -C "$wtroot" check-ignore -q -- "$p" 2>/dev/null; then
        NOTE="no longer gitignored"; return 1
      fi ;;
  esac
  return 0
}

unique_ref() {  # repo name sha -> an unused refs/reclaimed/... name
  local repo="$1" name="$2" sha="$3" base ref i=1
  name="$(printf '%s' "$name" | tr -c 'A-Za-z0-9._-' '_' | sed 's/^[.]*//; s/[.]*$//; s/\.\.*/./g')"
  [ -n "$name" ] || name=worktree
  base="refs/reclaimed/$STAMP/$name-$(printf '%s' "$sha" | cut -c1-8)"
  ref="$base"
  while g -C "$repo" show-ref --verify --quiet "$ref" 2>/dev/null; do i=$((i + 1)); ref="$base-$i"; done
  printf '%s\n' "$ref"
}

retire_worktree() {
  local repo="$1" wtp="$2" sha="$3" size="$4" ref
  test_guard "$repo"; test_guard "$wtp"
  if [ "$DRY_RUN" = 1 ]; then result WOULD WORKTREE worktree "$wtp" "$size" "would write backup ref, then git worktree remove"; return 0; fi
  ref="$(unique_ref "$repo" "$(basename "$wtp")" "$sha")"
  # a real ref keeps the commits alive past gc: removal becomes reversible
  if ! g -C "$repo" update-ref "$ref" "$sha" "" 2>/dev/null; then
    result SKIPPED WORKTREE worktree "$wtp" 0 "could not write backup ref"; return 1
  fi
  # never --force: git itself refuses dirty, untracked, locked or submodule-bearing trees
  if ! g -C "$repo" worktree remove "$wtp" 2>"$RUN/wterr"; then
    result SKIPPED WORKTREE worktree "$wtp" 0 "git worktree remove refused: $(head -n 1 "$RUN/wterr")"
    return 1
  fi
  result REMOVED WORKTREE worktree "$wtp" "$size" "backup ref $ref in $repo"
  printf '%s\t%s\n' "$repo" "$ref" >> "$RUN/refs"
}

# `git worktree prune` is repo-wide. Run it only when every prunable registration in the repo is
# in a Claude-owned location, and write a backup ref for each one first. At most once per repo.
GIT_VER="$(git --version 2>/dev/null | sed -n 's/^git version \([0-9][0-9]*\)\.\([0-9][0-9]*\).*/\1 \2/p')"
git_has_prunable() {  # `prunable` in worktree list --porcelain appeared in git 2.31
  local major="${GIT_VER% *}" minor="${GIT_VER#* }"
  [ -n "$GIT_VER" ] || return 1
  [ "$major" -gt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -ge 31 ]; }
}
prune_repo() {
  local repo="$1" path="$2" others p h ref
  if ! git_has_prunable; then
    result SKIPPED WORKTREE worktree "$path" 0 "git older than 2.31 cannot list prunable entries; prune by hand"
    return 0
  fi
  if grep -qxF "$repo" "$RUN/pruned" 2>/dev/null; then
    result PRUNED WORKTREE worktree "$path" 0 "stale registration pruned"; return 0
  fi
  g -C "$repo" worktree list --porcelain 2>/dev/null | awk '
    function flush(){ if(p!="" && pr && !lk) printf "%s\t%s\n", p, h; p="";h="";pr=0;lk=0 }
    /^worktree /{p=substr($0,10)} /^HEAD /{h=substr($0,6)} /^prunable/{pr=1} /^locked/{lk=1}
    /^$/{flush()} END{flush()}' > "$RUN/prunable"
  if ! grep -qxF -- "$path" < <(cut -f1 "$RUN/prunable"); then
    result SKIPPED WORKTREE worktree "$path" 0 "git does not report this entry as prunable; not pruning"
    return 0
  fi
  others=""
  while IFS=$'\t' read -r p h; do claude_owned_wt "$p" || others="$others $p"; done < "$RUN/prunable"
  if [ -n "$others" ]; then
    result SKIPPED WORKTREE worktree "$path" 0 "repo-wide prune would also drop registrations outside Claude-owned locations:$others — prune by hand"
    return 0
  fi
  test_guard "$repo"
  if [ "$DRY_RUN" = 1 ]; then result WOULD WORKTREE worktree "$path" 0 "would write backup refs, then prune stale registration(s)"; return 0; fi
  while IFS=$'\t' read -r p h; do
    [ -n "$h" ] || continue
    ref="$(unique_ref "$repo" "$(basename "$p")" "$h")"
    g -C "$repo" update-ref "$ref" "$h" "" 2>/dev/null \
      || { result SKIPPED WORKTREE worktree "$path" 0 "could not write backup ref; not pruning"; return 1; }
    printf '%s\t%s\n' "$repo" "$ref" >> "$RUN/refs"
  done < "$RUN/prunable"
  g -C "$repo" worktree prune 2>/dev/null
  echo "$repo" >> "$RUN/pruned"
  result PRUNED WORKTREE worktree "$path" 0 "stale registration pruned"
}

check_plan() {
  [ -s "$PLAN" ] || die 1 "no plan at $PLAN — run 'reclaim scan' first"
  local tag ver epoch sig now age
  IFS=$'\t' read -r tag ver epoch sig < "$PLAN"
  [ "$tag" = "#reclaim-plan" ] && [ "$ver" = 1 ] || die 3 "plan is malformed or from another version — run 'reclaim scan' again"
  case "$epoch" in ''|*[!0-9]*) die 3 "plan has no valid timestamp — run 'reclaim scan' again";; esac
  now="$(date +%s)"; age=$((now - epoch))
  [ "$age" -ge -60 ] || die 3 "plan timestamp is in the future — run 'reclaim scan' again"
  [ "$age" -le "$PLAN_MAX_AGE" ] || die 3 "plan is ${age}s old (max ${PLAN_MAX_AGE}s) — run 'reclaim scan' again and re-approve"
  [ "$sig" = "$(roots_sig)" ] || die 3 "plan was produced with different roots — run 'reclaim scan' again"
}

do_apply() {
  check_plan
  RESULTS="$RUN/results.tsv"; : > "$RESULTS"; : > "$RUN/refs"
  local want=" $* " free_before
  free_before="$(df -k "$HOME" 2>/dev/null | awk 'NR==2{print $4}')"
  build_live_set          # re-derive liveness immediately before deleting anything
  scan_worktrees          # re-derive worktree verdicts; the plan may be minutes old

  local tier group path k reason repo sha cur

  # 1. Worktrees first, and only those in the approved plan that are still SAFE at the same HEAD.
  if [ "${want#* WORKTREE }" != "$want" ]; then
    while IFS=$'\t' read -r tier group path k reason repo sha; do
      [ "$tier" = WORKTREE ] || continue
      cur="$(wt_lookup "$path")"
      if [ -z "$cur" ] && [ ! -e "$path" ]; then result GONE WORKTREE worktree "$path" 0 "already removed"; continue; fi
      if [ -z "$cur" ]; then result REFUSED WORKTREE worktree "$path" 0 "not a registered worktree of a scanned repo"; continue; fi
      case "$reason" in
        GONE*)
          if [ "$(printf '%s' "$cur" | cut -f1)" = GONE ]; then
            test_guard "$repo"
            prune_repo "$repo" "$path"
          else result SKIPPED WORKTREE worktree "$path" 0 "no longer gone"; fi ;;
        SAFE*)
          if [ "$(printf '%s' "$cur" | cut -f1)" != SAFE ]; then
            result SKIPPED WORKTREE worktree "$path" 0 "no longer safe: $(printf '%s' "$cur" | cut -f7)"
          elif [ "$(printf '%s' "$cur" | cut -f5)" != "$sha" ] || [ "$(printf '%s' "$cur" | cut -f2)" != "$repo" ]; then
            result SKIPPED WORKTREE worktree "$path" 0 "HEAD or repo changed since the scan"
          elif wt_owner_active "$path"; then
            result SKIPPED WORKTREE worktree "$path" 0 "$OWNER_NOTE"
          else
            retire_worktree "$repo" "$path" "$sha" "$k"
          fi ;;
        *) result REFUSED WORKTREE worktree "$path" 0 "plan row has no SAFE/GONE verdict" ;;
      esac
    done < <(tail -n +2 "$PLAN")
  fi

  # 2. Everything else, row by row, every gate re-evaluated.
  local f before after root
  while IFS=$'\t' read -r tier group path k reason repo sha; do
    [ "$tier" = WORKTREE ] && continue
    [ "${want#* "$tier" }" != "$want" ] || continue
    if [ ! -e "$path" ] && [ ! -L "$path" ]; then result GONE "$tier" "$group" "$path" 0 "already gone"; continue; fi
    valid_target "$tier" "$group" "$path" || { result REFUSED "$tier" "$group" "$path" 0 "not a recognised target for $group/$tier"; continue; }
    # cli/debug is contents-only: the dir itself is protected, each file is gated below
    [ "$group" != cli/debug ] && is_protected "$path" && { result REFUSED "$tier" "$group" "$path" 0 "protected path"; continue; }
    recheck "$group" "$path" || { result SKIPPED "$tier" "$group" "$path" 0 "$NOTE"; continue; }
    case "$group" in
      cli/versions) root="$VERSIONS_DIR" ;;
      cli/downloads) root="$CLAUDE_HOME/downloads" ;;
      cli/sidecars) root="$CLAUDE_HOME/projects" ;;
      cli/mcp-logs) root="$CLI_CACHE" ;;
      scratchpads) root="$SCRATCH_ROOT" ;;
      worktree-build) root="$(awk -F'\t' -v p="$path" '$1=="SAFE" && index(p, $3 "/")==1 {print $3; exit}' "$WT")" ;;
      desktop/*) root="$DESKTOP" ;;
      cli/debug) root="$CLAUDE_HOME/debug" ;;
    esac
    if [ "$group" = cli/debug ]; then
      # contents only, each file re-checked now
      before=0
      debug_eligible > "$RUN/debug"
      [ -s "$RUN/debug" ] || { result GONE "$tier" "$group" "$path" 0 "no eligible debug logs left"; continue; }
      while IFS= read -r f; do
        k="$(kb "$f")"
        NOTE=""
        if ! safe_rm "$f" "$root"; then result SKIPPED "$tier" "$group" "$f" 0 "$NOTE"
        elif [ "$DRY_RUN" != 1 ] && [ -e "$f" ]; then result FAILED "$tier" "$group" "$f" 0 "could not remove"
        else before=$((before + k)); fi
      done < "$RUN/debug"
      result "$( [ "$DRY_RUN" = 1 ] && echo WOULD || echo REMOVED)" "$tier" "$group" "$path" "$before" "debug log files of sessions not running"
      continue
    fi
    before="$(kb "$path")"
    NOTE=""
    if ! safe_rm "$path" "$root"; then result REFUSED "$tier" "$group" "$path" 0 "$NOTE"; continue; fi
    if [ "$DRY_RUN" = 1 ]; then result WOULD "$tier" "$group" "$path" "$before" "$reason"; continue; fi
    after="$(kb "$path")"
    if [ ! -e "$path" ]; then result REMOVED "$tier" "$group" "$path" "$((before - after))" ""
    else result FAILED "$tier" "$group" "$path" "$((before - after))" "partially removed (permission or busy)"; fi
  done < <(tail -n +2 "$PLAN")

  if [ "$JSON" = 1 ]; then render_json_results; else render_results "$free_before"; fi
  [ "$REFUSED" -gt 0 ] && return 4
  return 0
}

render_results() {
  local st t g p k n freed
  echo
  [ "$DRY_RUN" = 1 ] && echo "DRY RUN — nothing was deleted."
  while IFS=$'\t' read -r st t g p k n; do
    case "$st" in
      REMOVED|PRUNED) printf '  ✓ %-9s %10s  %s %s\n' "$st" "$(human "$k")" "$(tilde "$p")" "${n:+— $n}" ;;
      WOULD)          printf '  ~ WOULD-RM  %10s  %s\n' "$(human "$k")" "$(tilde "$p")" ;;
      GONE)           printf '  · gone                  %s\n' "$(tilde "$p")" ;;
      *)              printf '  ! %-9s             %s — %s\n' "$st" "$(tilde "$p")" "$n" ;;
    esac
  done < "$RESULTS"
  freed="$(awk -F'\t' '$1=="REMOVED"||$1=="FAILED"{s+=$5}END{print s+0}' "$RESULTS")"
  echo
  if [ "$DRY_RUN" = 1 ]; then
    echo "Would reclaim $(human "$(awk -F'\t' '$1=="WOULD"{s+=$5}END{print s+0}' "$RESULTS")")."
  else
    echo "Reclaimed $(human "$freed") (measured per target)."
    [ -n "${1:-}" ] && echo "free before: $(human "$1")  now: $(human "$(df -k "$HOME" 2>/dev/null | awk 'NR==2{print $4}')")"
    if [ -s "$RUN/refs" ]; then
      echo "Backup refs (restore with: git -C <repo> worktree add <path> <ref>):"
      while IFS=$'\t' read -r p n; do echo "  $n  in $p"; done < "$RUN/refs"
    fi
  fi
  [ "$REFUSED" -gt 0 ] && echo "$REFUSED plan row(s) refused by a safety gate or only partially removed."
  return 0
}

render_json_results() {
  local first=1 st t g p k n
  printf '{"version":%s,"dry_run":%s,"refused":%s,"results":[' "$(json_str "$VERSION")" \
    "$( [ "$DRY_RUN" = 1 ] && echo true || echo false)" "$REFUSED"
  while IFS=$'\t' read -r st t g p k n; do
    [ "$first" = 1 ] || printf ','; first=0
    printf '{"status":%s,"tier":%s,"group":%s,"path":%s,"kb":%s,"note":%s}' \
      "$(json_str "$st")" "$(json_str "$t")" "$(json_str "$g")" "$(json_str "$p")" "${k:-0}" "$(json_str "$n")"
  done < "$RESULTS"
  printf '],"backup_refs":['
  first=1
  while IFS=$'\t' read -r p n; do
    [ "$first" = 1 ] || printf ','; first=0
    printf '{"repo":%s,"ref":%s}' "$(json_str "$p")" "$(json_str "$n")"
  done < "$RUN/refs"
  printf ']}\n'
}

# ---------- main ----------
JSON=0; DRY_RUN=0
cmd="${1:-scan}"; [ $# -gt 0 ] && shift
case "$cmd" in
  -h|--help|help) usage; exit 0 ;;
  -V|--version|version) echo "reclaim $VERSION"; exit 0 ;;
  scan)
    for a in "$@"; do
      case "$a" in --json) JSON=1 ;; *) die 2 "scan takes only --json (got '$a')" ;; esac
    done ;;
  apply)
    TIERS=""
    for a in "$@"; do
      case "$a" in
        --json) JSON=1 ;;
        --dry-run|-n) DRY_RUN=1 ;;
        -*) die 2 "unknown option for apply: $a" ;;
        *)
          t="$(printf '%s' "$a" | tr '[:lower:]' '[:upper:]')"
          case "$t" in
            SAFE|CONFIRM|WORKTREE|VM) TIERS="$TIERS $t" ;;
            SPARED) die 2 "SPARED rows are never deleted; it is not an applicable tier" ;;
            *) die 2 "unknown tier '$a' (use SAFE, CONFIRM, WORKTREE, VM)" ;;
          esac ;;
      esac
    done
    [ -n "$TIERS" ] || die 2 "usage: reclaim apply TIER [TIER...] [--dry-run] [--json]" ;;
  *) usage >&2; exit 2 ;;
esac

command -v git >/dev/null 2>&1 || die 1 "git is required"
guard_roots
mkdir -p "$STATE" 2>/dev/null || die 1 "cannot create state dir $STATE"
chmod 700 "$STATE" 2>/dev/null
RUN="$(mktemp -d "$STATE/run.XXXXXX")" || die 1 "cannot create a work dir in $STATE"
trap 'rm -rf -- "$RUN"' EXIT
LIVE="$RUN/live"; CWDS="$RUN/cwds"; WT="$RUN/worktrees.tsv"; NOTES="$RUN/notes"; : > "$NOTES"

case "$cmd" in
  scan) do_scan ;;
  apply)
    # shellcheck disable=SC2086  # TIERS is a whitelisted, space-separated word list
    do_apply $TIERS; exit $? ;;
esac
