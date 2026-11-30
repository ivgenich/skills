#!/bin/bash
# job-scan local scheduler wrapper (macOS). A LaunchAgent rendered from
# contrib/macos/job-scan.plist.template starts it as `run.sh run`. The supported scheduler is a cloud
# scheduled task (docs/cloud.md); this script is for running the scan on your own Mac instead.
#
#   run.sh run [--force] [--dry-run]   guarded scheduled run (the LaunchAgent's entry point)
#   run.sh status                      today's attempts, last outcome, recent log
#
# Must run under macOS /bin/bash 3.2: no associative arrays, no ${x,,}, no mapfile,
# and there is no `timeout` binary (perl alarm + loop counters instead).
# Configuration: JOBSCAN_CONFIG_DIR / JOBSCAN_STATE_DIR (docs/CONFIG.md). The time zone, work week and
# schedule time come from profile.json (tz, work_week, schedule_time).
# The network wait has a wall-clock deadline; a slot that ends with no run at all writes STATE/MISSED
# (jobscan.py record-missed) and notifies; cleanup fails only this attempt's own scheduled run, never
# a concurrent manual one.
set -u
umask 077

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export LANG="${LANG:-en_US.UTF-8}"
export PYTHONDONTWRITEBYTECODE=1

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"   # BASH_SOURCE: also when sourced
SKILL_DIR="$(cd "$SCRIPT_DIR/.." 2>/dev/null && pwd)"
PY="${JOBSCAN_PYTHON:-$(command -v python3 2>/dev/null || echo /usr/bin/python3)}"
JS="${JS:-$SKILL_DIR/scripts/jobscan.py}"
GUARD="$SKILL_DIR/scripts/guard.py"

# One Python call reads the state directory and the schedule from jsconf + profile.json:
# line 1 state dir, 2 time zone, 3 work days as `date +%u` numbers (1=Mon .. 7=Sun), 4 the
# scheduled time in minutes after midnight.
_CONF="$("$PY" - "$SCRIPT_DIR" <<'PYCONF' 2>/dev/null
import json, os, re, sys
sys.path.insert(0, sys.argv[1])
import jsconf
try:
    with open(os.path.join(jsconf.config_dir(), "profile.json"), encoding="utf-8") as fh:
        prof = json.load(fh)
except Exception:
    prof = {}
days = {"mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6, "sun": 7}
week = [days[str(d).lower()[:3]] for d in (prof.get("work_week") or ["mon", "tue", "wed", "thu", "fri"])
        if str(d).lower()[:3] in days] or [1, 2, 3, 4, 5]
m = re.match(r"^(\d{1,2}):(\d{2})$", str(prof.get("schedule_time") or "07:30"))
mins = int(m.group(1)) * 60 + int(m.group(2)) if m else 450
print(jsconf.state_dir())
print(prof.get("tz") or "UTC")
print(" ".join(str(d) for d in week))
print(mins)
PYCONF
)"
STATE="$(printf '%s\n' "$_CONF" | sed -n 1p)"
[ -n "$STATE" ] || STATE="${JOBSCAN_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/job-scan}"
LOCAL_TZ="$(printf '%s\n' "$_CONF" | sed -n 2p)"; [ -n "$LOCAL_TZ" ] || LOCAL_TZ="UTC"
WORK_DAYS="$(printf '%s\n' "$_CONF" | sed -n 3p)"; [ -n "$WORK_DAYS" ] || WORK_DAYS="1 2 3 4 5"
SCHED_MINS="$(printf '%s\n' "$_CONF" | sed -n 4p)"; [ -n "$SCHED_MINS" ] || SCHED_MINS=450
SETTINGS="$STATE/claude-settings.json"   # written by write_settings before each launch
LOG_DIR="$STATE/logs"
LOCK_DIR="$STATE/run.lock"
POLL_SECS=20
POLL_MAX=120         # 120 x 20 s = 40 min per attempt (counted in polls: a session slowed by sleep keeps its time).
                     # Keep it under FLAG_TTL.
NET_WAIT_S=120       # network wait, by wall clock: a sleeping Mac can stretch each pass to an hour
WAKE_GRACE_S=30      # once, after the first wake seen during that wait (Wi-Fi reconnects)
MAX_ATTEMPTS=3       # per day, across scheduler triggers
FLAG_TTL=2700        # 45 min: a younger run.flag means a run is live
CUTOFF_HOUR=14       # no new attempt from 14:00 local time
CURL="/usr/bin/curl"
OSASCRIPT="/usr/bin/osascript"

TODAY="$(TZ="$LOCAL_TZ" date +%Y-%m-%d)"
LOG_FILE="$LOG_DIR/run-$TODAY.log"
ATT_FILE="$LOG_DIR/attempts-$TODAY"
LAST_FILE="$LOG_DIR/scheduler.last"

mkdir -p "$LOG_DIR" 2>/dev/null
chmod 700 "$STATE" "$LOG_DIR" 2>/dev/null

log() { printf '%s [%s] %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$$" "$*" >> "$LOG_FILE"; }
say() { printf '%s\n' "$*"; log "$*"; }
die() { say "error: $*"; exit 1; }
outcome() { printf '%s %s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$1" "${2:-}" > "$LAST_FILE"; }

# Run a command with a hard wall-clock limit (no `timeout` on macOS). SIGALRM survives exec.
with_alarm() {
  local secs="$1"; shift
  /usr/bin/perl -e 'alarm shift @ARGV; exec { $ARGV[0] } @ARGV or die "exec failed: $!\n"' "$secs" "$@"
}

mtime() { /usr/bin/stat -f %m "$1" 2>/dev/null || echo 0; }

# Sleep that a trapped signal interrupts at once (a foreground `sleep` would delay the trap).
nap() { sleep "$1" & wait $! 2>/dev/null; }

now_s() { date +%s; }

write_settings() {
  # The Claude Code settings of the scheduled session: no permission prompts (dontAsk), only the
  # tools a run uses, and the run guard on every tool call. Paths are this install's own.
  # JSON payloads go through files: dontAsk refuses a Bash heredoc holding braces and quotes, so the
  # Write tool creates runs/<run>/in/<name>.json (an Edit rule is what grants Write a path; a
  # Write(...) rule does not) and jobscan.py reads it with --file. The guard narrows both further.
  "$PY" - "$SETTINGS" "$GUARD" "$STATE" <<'PYSET'
import json, os, sys
out, guard, state = sys.argv[1:4]
hook = [{"matcher": "*", "hooks": [{"type": "command", "command": 'python3 "%s"' % guard,
                                    "timeout": 30, "onFailure": "block"}]}]
cfg = {"permissions": {"defaultMode": "dontAsk",
                       "allow": ['Bash(python3 "%s" *)' % os.path.join(os.path.dirname(guard), "jobscan.py"),
                                 "Read", "ToolSearch", "Skill",
                                 "ArtifactData(*)", "Edit(/%s/runs/*/in/*.json)" % state,
                                 "mcp__claude_ai_Gmail__search_threads", "mcp__claude_ai_Gmail__get_thread",
                                 "mcp__claude_ai_Gmail__send_message"],
                       "deny": ["Bash(gcloud *)", "Bash(bq *)", "Bash(gsutil *)"]},
       "hooks": {"PreToolUse": hook, "PostToolUse": hook, "PostToolUseFailure": hook}}
tmp = out + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, indent=2)
os.replace(tmp, out)
PYSET
}

keep_awake() { /usr/bin/caffeinate -i -w "$$" >/dev/null 2>&1 & }   # no idle sleep while this script lives

CURRENT_ID=""      # background session of the attempt in progress, once known
ATTEMPT_LIVE=0     # 1 while an attempt may have a session running
ATTEMPT_START=0    # epoch at the attempt's launch: an older run.flag is not this attempt's
LAST_RESULT=""     # how the last attempt ended: done, failed, timeout, launch-failed, live

flag_live() {
  # A run is live: run.flag younger than 45 min (every jobscan.py call during a run rewrites it).
  [ -e "$STATE/run.flag" ] && [ $(( $(now_s) - $(mtime "$STATE/run.flag") )) -lt "$FLAG_TTL" ]
}

flag_is_ours() {
  # $1 = the session id this attempt launched (optional). run.flag is this attempt's own run only
  # when it is a SCHEDULED run that started at or after ATTEMPT_START, or carries that session id
  # (the --bg short id is the prefix of the full one). A manual run's flag is never ours.
  [ "$ATTEMPT_START" -gt 0 ] || return 1
  [ -e "$STATE/run.flag" ] || return 1
  "$PY" -c '
import calendar, json, sys, time
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        f = json.load(fh)
except Exception:
    sys.exit(1)
if not isinstance(f, dict) or f.get("mode") != "scheduled":
    sys.exit(1)
sid, cur = str(f.get("session_id") or ""), sys.argv[3]
if len(cur) >= 4 and (sid == cur or sid.startswith(cur + "-")):
    sys.exit(0)
try:
    t = calendar.timegm(time.strptime(str(f.get("started_at") or "")[:19], "%Y-%m-%dT%H:%M:%S"))
except ValueError:
    sys.exit(1)
sys.exit(0 if t >= int(sys.argv[2]) else 1)' "$STATE/run.flag" "$ATTEMPT_START" "${1:-}"
}

record_missed() {
  # STATE/MISSED {date, reason, at}: a slot that ended with no run at all. The digest, `jobscan.py
  # status` and a manual /job-scan report it; nothing is written once today's run is done.
  with_alarm 60 "$PY" "$JS" record-missed --reason "$1" >> "$LOG_FILE" 2>&1 || log "warn: record-missed did not succeed"
}

notify() {
  # A local notification. Silent when osascript is missing or fails; the text is passed as an
  # argument, never spliced into the AppleScript.
  [ -x "$OSASCRIPT" ] || return 0
  with_alarm 20 "$OSASCRIPT" -e 'on run argv' -e 'display notification (item 1 of argv) with title "job-scan"' \
    -e 'end run' "$1" >/dev/null 2>&1 || true
  return 0
}

past_cutoff() {
  # CUTOFF_HOUR reached in profile.json's time zone (the Mac's own zone may differ).
  [ $((10#$(TZ="$LOCAL_TZ" date +%H))) -ge "$CUTOFF_HOUR" ]
}

gave_up() {
  # $1 = why. The slot ends without a digest: always notify after the day's last attempt; otherwise
  # once a day per reason (the next catch-up slot retries).
  local why="$1" key mark hm
  if [ "$(attempts_today)" -ge "$MAX_ATTEMPTS" ]; then
    log "notify: day's last attempt failed ($why)"
    notify "No digest today: $MAX_ATTEMPTS attempts failed (last: $why). Run /job-scan status."
    return 0
  fi
  key="$(printf '%s' "$why" | tr -c 'A-Za-z0-9' '_' | cut -c1-48)"
  mark="$LOG_DIR/notified-$TODAY"
  if [ -f "$mark" ] && grep -qxF "$key" "$mark" 2>/dev/null; then return 0; fi
  printf '%s\n' "$key" >> "$mark"
  hm="$(TZ="$LOCAL_TZ" date +%H%M)"   # profile.json tz, like the window check and TODAY
  log "notify: slot gave up ($why)"
  if [ $((10#$hm)) -ge $(( (CUTOFF_HOUR - 1) * 100 + 30 )) ]; then
    notify "No digest yet today: $why. No slot is left today; run /job-scan by hand."
  else
    notify "Scheduled run did not finish: $why. A later slot today retries, if your schedule has one."
  fi
}

stop_state_sessions() {
  # Best effort: stop and remove every background session started in STATE.
  local sid
  for sid in $(with_alarm 60 "$CLAUDE" agents --json --cwd "$STATE" 2>/dev/null | "$PY" -c '
import json, sys
try:
    rows = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if isinstance(rows, dict):
    rows = rows.get("sessions") or rows.get("agents") or []
for r in rows if isinstance(rows, list) else []:
    sid = (r.get("shortId") or r.get("short_id") or r.get("id")) if isinstance(r, dict) else None
    if isinstance(sid, str) and sid.replace("-", "").replace("_", "").isalnum():
        print(sid)'); do
    log "stopping background session $sid (cwd STATE)"
    with_alarm 60 "$CLAUDE" stop "$sid" >> "$LOG_FILE" 2>&1 || log "warn: claude stop $sid failed"
    with_alarm 60 "$CLAUDE" rm "$sid" >> "$LOG_FILE" 2>&1 || log "warn: claude rm $sid failed"
  done
}

on_signal() {
  # INT/TERM/HUP (scheduler stop, logout): stop the session, record the failure, release the lock.
  trap - INT TERM HUP
  log "run: launcher terminated by a signal (session ${CURRENT_ID:-unknown})"
  if [ -n "$CURRENT_ID" ]; then
    with_alarm 30 "$CLAUDE" stop "$CURRENT_ID" >> "$LOG_FILE" 2>&1 || log "warn: claude stop $CURRENT_ID failed"
    with_alarm 30 "$CLAUDE" rm "$CURRENT_ID" >> "$LOG_FILE" 2>&1 || log "warn: claude rm $CURRENT_ID failed"
  elif [ "$ATTEMPT_LIVE" -eq 1 ]; then
    stop_state_sessions
  fi
  if [ -n "$CURRENT_ID" ] || [ "$ATTEMPT_LIVE" -eq 1 ]; then
    # Only this attempt's own scheduled run is failed; a concurrent manual run keeps its flag.
    release_run_flag "launcher terminated" "$CURRENT_ID"
    if [ "$?" -eq 1 ] && [ ! -e "$STATE/done/$TODAY.stamp" ]; then
      record_missed "launcher terminated before the run started"
    fi
  fi
  outcome "terminated" "$CURRENT_ID"
  exit 1
}

find_claude() {
  local c
  if [ -n "${CLAUDE_BIN:-}" ] && [ -x "${CLAUDE_BIN:-}" ]; then printf '%s\n' "$CLAUDE_BIN"; return 0; fi
  for c in "$HOME/.local/bin/claude" "$HOME/.claude/local/claude" /opt/homebrew/bin/claude /usr/local/bin/claude; do
    if [ -x "$c" ]; then printf '%s\n' "$c"; return 0; fi
  done
  command -v claude 2>/dev/null
}

take_lock() {
  local pid age
  if mkdir "$LOCK_DIR" 2>/dev/null; then echo "$$" > "$LOCK_DIR/pid"; return 0; fi
  pid="$(cat "$LOCK_DIR/pid" 2>/dev/null)"
  age=$(( $(date +%s) - $(mtime "$LOCK_DIR") ))
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && [ "$age" -lt 7200 ]; then return 1; fi
  log "removing stale lock (pid=${pid:-?} age=${age}s)"
  rm -rf "$LOCK_DIR"
  mkdir "$LOCK_DIR" 2>/dev/null || return 1
  echo "$$" > "$LOCK_DIR/pid"
}

wait_network() {
  # Up to NET_WAIT_S of wall-clock time (date +%s), not a count of passes: on battery with the lid
  # closed each pass can last an hour. The first wake detected (a pass that took over a minute)
  # gets WAKE_GRACE_S more, once, for Wi-Fi to reconnect; then the slot gives up and a later
  # catch-up slot tries again.
  local t prev woke=0 deadline
  t="$(now_s)"; deadline=$(( t + NET_WAIT_S ))
  while :; do
    # Any HTTP answer (even 404) means the network is up; -f is deliberately absent.
    if "$CURL" -sS -o /dev/null --max-time 5 https://api.anthropic.com/ 2>/dev/null; then return 0; fi
    [ "$(now_s)" -lt "$deadline" ] || return 1
    prev="$(now_s)"
    nap 5
    t="$(now_s)"
    if [ "$woke" -eq 0 ] && [ $(( t - prev )) -gt 60 ]; then
      woke=1; [ $(( t + WAKE_GRACE_S )) -gt "$deadline" ] && deadline=$(( t + WAKE_GRACE_S ))
      log "network wait: the Mac slept $(( t - prev )) s; $WAKE_GRACE_S s more after the wake"
    fi
  done
}

attempts_today() {
  if [ -f "$ATT_FILE" ]; then wc -l < "$ATT_FILE" | tr -d ' '; else echo 0; fi
}

paused_today() {
  # `jobscan.py status` -> paused_until (YYYY-MM-DD or ISO). Unknown -> not paused (run-start re-checks).
  local out
  out="$(with_alarm 60 "$PY" "$JS" status 2>/dev/null)" || return 1
  printf '%s' "$out" | "$PY" -c '
import json, sys
try:
    p = json.load(sys.stdin).get("paused_until") or ""
except Exception:
    sys.exit(1)
sys.exit(0 if p and str(p)[:10] >= sys.argv[1] else 1)' "$TODAY"
}

parse_bg_id() {
  # `claude --bg` prints "backgrounded · <id>"; strip ANSI codes first.
  printf '%s\n' "$1" | /usr/bin/perl -ne 's/\e\[[0-9;?]*[A-Za-z]//g; if (/backgrounded\W+([A-Za-z0-9][A-Za-z0-9_-]{3,})/i) { print $1; exit }'
}

find_bg_id() {
  # Fallback when the --bg output had no id: newest background session started in STATE.
  with_alarm 60 "$CLAUDE" agents --json --cwd "$STATE" 2>/dev/null | "$PY" -c '
import json, sys
try:
    rows = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if isinstance(rows, dict):
    rows = rows.get("sessions") or rows.get("agents") or []
found = ""
for r in rows if isinstance(rows, list) else []:
    if isinstance(r, dict) and "job-scan" in json.dumps(r):
        found = r.get("shortId") or r.get("short_id") or r.get("id") or found
print(found)'
}

release_run_flag() {
  # $1 = error, $2 = the session id this attempt launched (optional). A session that never reached
  # run-finish/run-fail leaves run.flag (and the guard) live. Only this attempt's own scheduled run
  # is failed (flag_is_ours): never a concurrent manual run. Returns 0 after run-fail, 1 when no
  # run.flag exists, 2 when the flag belongs to another run (left alone).
  [ -e "$STATE/run.flag" ] || return 1
  if flag_is_ours "${2:-}"; then
    log "run.flag of this attempt still present; calling run-fail: $1"
    with_alarm 60 "$PY" "$JS" run-fail --error "$1" >> "$LOG_FILE" 2>&1 || log "warn: run-fail did not succeed"
    return 0
  fi
  log "run.flag belongs to another run (not this attempt's scheduled run); left alone"
  return 2
}

one_attempt() {
  # $1 = attempt number today. Returns 0 when today's done stamp appears, 2 when nothing was launched
  # (right before launch the day turned out done, or a run had gone live), 1 otherwise. Sets LAST_RESULT.
  local n="$1" out rc id start i result lf why
  # Re-check right before launching: a manual run may have started or finished during the waits.
  if [ -e "$STATE/done/$TODAY.stamp" ]; then log "attempt $n: not launched, done/$TODAY.stamp exists"; LAST_RESULT="done"; return 2; fi
  if flag_live; then log "attempt $n: not launched, a run is live (run.flag younger than 45 min)"; LAST_RESULT="live"; return 2; fi
  echo "$(date +%s)" >> "$ATT_FILE"
  start="$(now_s)"; ATTEMPT_START="$start"
  ATTEMPT_LIVE=1
  write_settings || log "warn: could not write $SETTINGS"
  out="$(cd "$STATE" && with_alarm 120 "$CLAUDE" --bg "/job-scan scheduled" --settings "$SETTINGS" 2>&1)"
  rc=$?
  log "attempt $n: claude --bg rc=$rc output: $(printf '%s' "$out" | tr '\n' ' ' | cut -c1-500)"
  id="$(parse_bg_id "$out")"
  [ -n "$id" ] || id="$(find_bg_id)"
  if [ -z "$id" ]; then
    # Never poll blind. A session that did start and reached run-start is fenced by run-fail first
    # (only this attempt's own scheduled run, never a concurrent manual one), then whatever runs in
    # STATE stops, then once more for a session that reached run-start meanwhile.
    why="launch failed: no session id from claude --bg (rc $rc)"
    log "attempt $n: no session id from claude --bg (rc=$rc); treating as launch-failed"
    release_run_flag "$why"; rc=$?
    stop_state_sessions
    if [ "$rc" -ne 0 ]; then release_run_flag "$why"; rc=$?; fi
    ATTEMPT_LIVE=0
    # run-fail wrote LAST_FAILURE when a run had started; otherwise the slot ran nothing: MISSED.
    if [ "$rc" -ne 0 ] && [ ! -e "$STATE/done/$TODAY.stamp" ]; then record_missed "$why"; fi
    outcome "launch-failed"
    LAST_RESULT="launch-failed"
    return 1
  fi
  CURRENT_ID="$id"
  log "attempt $n: session $id started; polling up to $((POLL_MAX * POLL_SECS / 60)) min"
  result="timeout"; i=0
  while [ "$i" -lt "$POLL_MAX" ]; do
    nap "$POLL_SECS"
    if [ -e "$STATE/done/$TODAY.stamp" ]; then result="done"; break; fi
    if [ -e "$STATE/LAST_FAILURE" ]; then
      lf="$(mtime "$STATE/LAST_FAILURE")"
      if [ "$lf" -ge "$start" ]; then result="failed"; break; fi
    fi
    i=$((i + 1))
  done
  log "attempt $n: result=$result after $(( $(date +%s) - start ))s"
  [ "$result" = "timeout" ] || nap 15   # let the session print its last line
  with_alarm 60 "$CLAUDE" logs "$id" > "$LOG_DIR/session-$TODAY-$n.log" 2>&1 || log "warn: claude logs failed"
  with_alarm 60 "$CLAUDE" stop "$id" >> "$LOG_FILE" 2>&1 || log "warn: claude stop $id failed"
  with_alarm 60 "$CLAUDE" rm "$id" >> "$LOG_FILE" 2>&1 || log "warn: claude rm $id failed"
  CURRENT_ID=""; ATTEMPT_LIVE=0
  if [ "$result" = "timeout" ]; then
    if [ -e "$STATE/done/$TODAY.stamp" ]; then
      result="done"                                   # it finished while being stopped
    elif [ -e "$STATE/LAST_FAILURE" ] && [ "$(mtime "$STATE/LAST_FAILURE")" -ge "$start" ]; then
      result="failed"                                 # it called run-fail at the last moment
    else
      release_run_flag "scheduler timeout after $((POLL_MAX * POLL_SECS / 60)) min (attempt $n)" "$id"
      # No run.flag at all: the session never started a run (a prompt, an auth problem, a skip),
      # which nothing else records. A foreign flag is a live manual run: it reports for itself.
      if [ "$?" -eq 1 ]; then record_missed "the session timed out without starting a run (attempt $n)"; fi
    fi
  fi
  outcome "$result" "$id"
  LAST_RESULT="$result"
  [ "$result" = "done" ]
}

cmd_run() {
  local force=0 dry=0 dow hm hour mins n tries rc
  while [ $# -gt 0 ]; do
    case "$1" in
      --force) force=1 ;;
      --dry-run) dry=1 ;;
      *) die "unknown option for run: $1" ;;
    esac
    shift
  done
  dow="$(TZ="$LOCAL_TZ" date +%u)"   # 1=Mon .. 7=Sun, in profile.json's time zone
  hm="$(TZ="$LOCAL_TZ" date +%H%M)"; hour=$((10#${hm%??})); mins=$(( hour * 60 + 10#${hm#??} ))
  log "run: start force=$force dry=$dry dow=$dow hour=$hour today=$TODAY"
  if [ "$force" -eq 0 ]; then
    case " $WORK_DAYS " in *" $dow "*) ;; *) log "skip: not a work day (work_week)"; exit 0 ;; esac
    # schedule_time and later catch-up slots pass; nothing starts from CUTOFF_HOUR.
    if [ "$mins" -lt "$SCHED_MINS" ] || [ "$hour" -ge "$CUTOFF_HOUR" ]; then
      log "skip: outside the schedule_time-$CUTOFF_HOUR:00 window"; exit 0
    fi
  fi
  # Before the lock, the network wait and claude: a catch-up slot after a success is a no-op.
  if [ -e "$STATE/done/$TODAY.stamp" ]; then log "skip: done/$TODAY.stamp exists"; exit 0; fi
  if [ "$(attempts_today)" -ge "$MAX_ATTEMPTS" ]; then log "skip: $MAX_ATTEMPTS attempts already today"; exit 0; fi
  if flag_live; then
    log "skip: a run is live (run.flag younger than 45 min)"; exit 0
  fi
  if paused_today; then log "skip: paused"; exit 0; fi
  CLAUDE="$(find_claude)" || CLAUDE=""
  [ -n "$CLAUDE" ] || { outcome "no-claude"; die "claude binary not found"; }
  if [ "$dry" -eq 1 ]; then
    say "dry-run: would launch (cwd \"$STATE\"): $CLAUDE --bg \"/job-scan scheduled\" --settings \"$SETTINGS\""
    exit 0
  fi
  take_lock || { log "skip: another run.sh holds the lock"; exit 0; }
  trap 'rm -rf "$LOCK_DIR"' EXIT
  trap on_signal INT TERM HUP
  keep_awake
  if ! wait_network; then
    outcome "no-network"
    if [ ! -e "$STATE/done/$TODAY.stamp" ]; then
      record_missed "no network after $NET_WAIT_S s"
      gave_up "no network"
    fi
    die "no network after $NET_WAIT_S s"
  fi
  tries=0
  while [ "$tries" -lt 2 ]; do                  # one attempt plus one retry per trigger
    n=$(( $(attempts_today) + 1 ))
    [ "$n" -le "$MAX_ATTEMPTS" ] || break
    if [ "$force" -eq 0 ] && past_cutoff; then
      log "run: $CUTOFF_HOUR:00 reached; no new attempt"; LAST_RESULT="${LAST_RESULT:-14:00 cutoff}"; break
    fi
    tries=$((tries + 1))
    one_attempt "$n"; rc=$?
    if [ "$rc" -eq 0 ]; then log "run: success (attempt $n)"; exit 0; fi
    if [ "$rc" -eq 2 ]; then log "run: nothing launched ($LAST_RESULT)"; exit 0; fi
    [ -e "$STATE/done/$TODAY.stamp" ] && exit 0
    [ "$tries" -lt 2 ] && nap 60
  done
  log "run: no success today after $(attempts_today) attempt(s)"
  case "$LAST_RESULT" in
    timeout) gave_up "the session timed out" ;;
    failed) gave_up "the run failed" ;;
    launch-failed) gave_up "claude --bg did not start a session" ;;
    *) gave_up "${LAST_RESULT:-no attempt}" ;;
  esac
  exit 1
}

cmd_status() {
  echo "state:      $STATE"
  echo "work days:  $WORK_DAYS (date +%u), from minute $SCHED_MINS, time zone $LOCAL_TZ"
  if [ -e "$STATE/done/$TODAY.stamp" ]; then echo "today:      done ($TODAY)"; else echo "today:      not done ($TODAY)"; fi
  echo "attempts:   $(attempts_today) of $MAX_ATTEMPTS"
  if [ -f "$LAST_FILE" ]; then echo "last:       $(cat "$LAST_FILE")"; else echo "last:       (no scheduled attempt yet)"; fi
  if [ -e "$STATE/run.flag" ]; then echo "run.flag:   present (a run is live, or one died before run-finish/run-fail)"; fi
  if [ -f "$STATE/LAST_FAILURE" ]; then echo "failure:    $(head -n 1 "$STATE/LAST_FAILURE" | cut -c1-200)"; fi
  if [ -f "$STATE/MISSED" ]; then echo "missed:     $(head -n 1 "$STATE/MISSED" | cut -c1-200) (ignored once a later run succeeds)"; fi
  if [ -f "$LOG_FILE" ]; then echo "log tail:   $LOG_FILE"; tail -n 8 "$LOG_FILE" | sed 's/^/  /'; fi
}

# Tests source this file with JOBSCAN_RUNSH_LIB=1 to call its functions one at a time (stubs for
# claude, curl and osascript); nothing below runs then.
if [ "${JOBSCAN_RUNSH_LIB:-}" = "1" ]; then return 0 2>/dev/null || exit 0; fi

case "${1:-}" in
  run) shift; cmd_run "$@" ;;
  status) cmd_status ;;
  *) echo "usage: run.sh run [--force] [--dry-run] | status" >&2; exit 2 ;;
esac
