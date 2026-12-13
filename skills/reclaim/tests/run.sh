#!/usr/bin/env bash
# Test runner for reclaim.sh — plain bash, no dependencies beyond git.
#
# Every test builds a throwaway fixture (fake HOME, fake ~/.claude, fake Desktop dir, fake scratch
# root, real git repos) under $BASE, points EVERY root at it, sets RECLAIM_TEST_ROOT so the script
# itself refuses to touch anything outside, and shims ps/lsof/pgrep/claude/osascript on PATH.
#
#   tests/run.sh            run all tests
#   tests/run.sh NAME...    run only tests whose function name contains NAME
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd -P)"
SCRIPT="${RECLAIM_SCRIPT:-$HERE/../scripts/reclaim.sh}"   # override only to run mutation checks
BASE="${RECLAIM_TESTS_BASE:-/private/tmp/claude-$(id -u)/reclaim-tests}"
[ -d /private/tmp ] || BASE="${RECLAIM_TESTS_BASE:-/tmp/claude-$(id -u)/reclaim-tests}"
mkdir -p "$BASE"
BASE="$(cd "$BASE" && pwd -P)"

PASS=0; FAIL=0; FAILED_NAMES=""
OLD=202001010000                      # timestamp used to age fixture files
SID_A=aaaaaaaa-1111-4111-8111-111111111111
SID_B=bbbbbbbb-2222-4222-8222-222222222222
SID_C=cccccccc-3333-4333-8333-333333333333
SID_D=dddddddd-4444-4444-8444-444444444444

export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.invalid
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.invalid
unset CLAUDE_CONFIG_DIR CLAUDE_CODE_TMPDIR CLAUDE_CODE_SESSION_ID XDG_STATE_HOME XDG_CACHE_HOME

# ---------- assertions ----------
fail() { echo "    FAIL: $*"; CUR_FAILED=1; }
assert_exists()  { [ -e "$1" ] || [ -L "$1" ] || fail "expected to exist: ${1#"$T"/}"; }
assert_missing() { [ ! -e "$1" ] && [ ! -L "$1" ] || fail "expected to be deleted: ${1#"$T"/}"; }
assert_eq()      { [ "$1" = "$2" ] || fail "${3:-value}: expected '$2', got '$1'"; }
assert_grep()    { grep -qE -- "$1" "$2" || fail "expected /$1/ in ${2##*/}"; }
assert_nogrep()  { ! grep -qE -- "$1" "$2" || fail "did not expect /$1/ in ${2##*/}"; }

# ---------- fixture ----------
safe_cleanup() {  # only ever rm inside $BASE
  case "$1" in "$BASE"/?*) chmod -R u+w "$1" 2>/dev/null; rm -rf -- "$1" ;; *) echo "refusing to clean $1" >&2 ;; esac
}

new_fixture() {
  T="$(mktemp -d "$BASE/t.XXXXXX")"
  export HOME="$T/home"
  CH="$HOME/.claude"; DT="$HOME/desktop"; SR="$T/scratch"; VD="$HOME/versions"; CC="$HOME/cli-cache"
  DEV="$HOME/Dev"; ST="$T/state"; SH="$T/shim"
  mkdir -p "$CH/projects/-proj" "$CH/sessions" "$CH/debug" "$CH/jobs/job1" "$CH/skills/mine" "$CH/plugins" \
           "$CH/agent-memory/x" "$CH/downloads" "$DT" "$SR" "$VD" "$CC" "$DEV" "$SH" "$T/bin" "$HOME/bin"
  export RECLAIM_TEST_ROOT="$T" RECLAIM_CLAUDE_HOME="$CH" RECLAIM_DESKTOP_DIR="$DT" RECLAIM_SCRATCH_ROOT="$SR"
  export RECLAIM_VERSIONS_DIR="$VD" RECLAIM_CLI_CACHE="$CC" RECLAIM_DEV_ROOT="$DEV" RECLAIM_STATE="$ST"
  export RECLAIM_BIN_LINK="$HOME/bin/claude"
  unset RECLAIM_PLAN_MAX_AGE RECLAIM_ACTIVE_MINUTES
  : > "$SH/live_pids"; : > "$SH/cwds"; : > "$SH/open"; echo "1.0.3" > "$SH/claude_version"
  write_shims
  export PATH="$T/bin:$ORIG_PATH"
}

write_shims() {
  cat > "$T/bin/ps" <<EOF
#!/bin/sh
# ps -p PID: alive iff listed in live_pids
[ "\$1" = "-p" ] && grep -qx "\$2" "$SH/live_pids" && exit 0
exit 1
EOF
  cat > "$T/bin/lsof" <<EOF
#!/bin/sh
# lsof -d cwd -Fn | lsof -Fn +D DIR | lsof -- FILE   (backed by cwds / open files)
case "\$*" in
  *"-d cwd"*) sed 's/^/n/' "$SH/cwds"; exit 0 ;;
  *"+D"*) for a in "\$@"; do d="\$a"; done
          r=1; while IFS= read -r f; do case "\$f" in "\$d"/*) echo "n\$f"; r=0;; esac; done < "$SH/open"; exit \$r ;;
  *) for a in "\$@"; do f="\$a"; done; grep -qxF "\$f" "$SH/open" ;;
esac
EOF
  cat > "$T/bin/pgrep" <<EOF
#!/bin/sh
[ -e "$SH/desktop_running" ]
EOF
  cat > "$T/bin/claude" <<EOF
#!/bin/sh
[ "\$1" = "--version" ] && echo "\$(cat "$SH/claude_version") (Claude Code)"
EOF
  printf '#!/bin/sh\nexit 0\n' > "$T/bin/osascript"
  chmod +x "$T/bin/"*
}

age() { find "$@" -exec touch -h -t "$OLD" {} + 2>/dev/null; }
run() { "$SCRIPT" "$@" > "$T/out" 2>&1; RC=$?; }
plan_edit() {  # append a hand-crafted (hostile) row to the current plan
  printf '%s\t%s\t%s\t0\thostile\t-\t-\n' "$1" "$2" "$3" >> "$ST/plan.tsv"
}
session_live() { echo "$2" >> "$SH/live_pids"; printf '{"pid":%s,"sessionId":"%s"}' "$2" "$1" > "$CH/sessions/$2.json"; }

# Typical machine: builds, sidecars, debug logs, Desktop, scratch.
populate() {
  # CLI builds: 1.0.1 and 1.0.2 superseded, 1.0.3 current
  for v in 1.0.1 1.0.2 1.0.3; do head -c 2048 /dev/zero > "$VD/$v"; done
  ln -s "$VD/1.0.3" "$HOME/bin/claude"
  # sessions: A dead+resumable, B dead+no transcript, C will be live
  for s in $SID_A $SID_C; do echo '{}' > "$CH/projects/-proj/$s.jsonl"; done
  for s in $SID_A $SID_B $SID_C; do
    mkdir -p "$CH/projects/-proj/$s/tool-results" "$CH/projects/-proj/$s/subagents"
    echo data > "$CH/projects/-proj/$s/tool-results/out.txt"
    echo '{}' > "$CH/projects/-proj/$s/subagents/agent-1.jsonl"
  done
  mkdir -p "$CH/projects/-proj/memory"; echo note > "$CH/projects/-proj/memory/MEMORY.md"
  # debug logs
  echo log > "$CH/debug/$SID_A.txt"; echo log > "$CH/debug/$SID_C.txt"; echo log > "$CH/debug/$SID_D.txt"
  ln -s "$CH/debug/$SID_D.txt" "$CH/debug/latest"
  echo state > "$CH/jobs/job1/state.json"
  echo old > "$CH/downloads/claude-1.0.1-darwin-arm64"
  mkdir -p "$CC/mcp-logs-old"; echo l > "$CC/mcp-logs-old/x.log"
  # Desktop
  mkdir -p "$DT/Cache" "$DT/Local Storage" "$DT/IndexedDB" "$DT/claude-code/2.0.1" "$DT/claude-code/2.0.2" \
           "$DT/claude-code/not-a-version" "$DT/vm_bundles/claudevm.bundle"
  echo c > "$DT/Cache/c"; echo auth > "$DT/Local Storage/leveldb"
  echo img > "$DT/vm_bundles/claudevm.bundle/rootfs.img"; echo id > "$DT/vm_bundles/claudevm.bundle/machineIdentifier"
  # scratch: project/session dirs plus non-session dirs that must never be touched
  mkdir -p "$SR/-proj/$SID_B/scratchpad" "$SR/-proj/$SID_C/scratchpad" "$SR/bundled-skills/1.0.3" "$SR/-proj/not-a-session"
  echo s > "$SR/-proj/$SID_B/scratchpad/f"; echo s > "$SR/-proj/$SID_C/scratchpad/f"
  echo s > "$SR/bundled-skills/1.0.3/x"; echo s > "$SR/-proj/not-a-session/x"
  age "$HOME" "$SR"
}

# A repo with an origin remote and a set of worktrees in Claude-owned locations.
make_repo() {
  R="$DEV/app"; git init -q "$R"; git -C "$R" commit -q --allow-empty -m init
  printf 'node_modules/\n.env\n' > "$R/.gitignore"; git -C "$R" add .gitignore; git -C "$R" commit -q -m ignore
  git init -q --bare "$T/origin.git"; git -C "$R" remote add origin "$T/origin.git"
  git -C "$R" push -q origin HEAD:refs/heads/main 2>/dev/null; git -C "$R" fetch -q origin
  W="$R/.claude/worktrees"; mkdir -p "$W"
}
add_wt() { git -C "$R" worktree add -q --detach "$1" HEAD 2>/dev/null; }

# ---------- tests ----------
test_cli_help_version_usage() {
  run --help;    assert_eq "$RC" 0 "--help exit"; assert_grep 'Exit codes' "$T/out"
  run --version; assert_eq "$RC" 0 "--version exit"; assert_grep '^reclaim [0-9]' "$T/out"
  run frobnicate; assert_eq "$RC" 2 "unknown command exit"
  run scan apply; assert_eq "$RC" 2 "scan with extra args exit"
  run apply;     assert_eq "$RC" 2 "apply without tier exit"
}

test_spared_tier_refused() {
  populate; run scan; assert_eq "$RC" 0 "scan exit"
  run apply SPARED; assert_eq "$RC" 2 "apply SPARED exit"
  run apply spared; assert_eq "$RC" 2 "apply spared exit"
  run apply SAFE SPARED; assert_eq "$RC" 2 "apply SAFE SPARED exit"
  assert_exists "$CH/skills/mine"; assert_exists "$CH/plugins"; assert_exists "$DT/Local Storage/leveldb"
  assert_exists "$VD/1.0.1"   # nothing at all ran
}

test_unknown_tier_refused_and_case_insensitive() {
  populate; run scan
  run apply EVERYTHING; assert_eq "$RC" 2 "unknown tier exit"
  run apply 'SAFE;rm'; assert_eq "$RC" 2 "injection-ish tier exit"
  assert_exists "$VD/1.0.1"
  run apply safe; assert_eq "$RC" 0 "lower-case safe exit"
  assert_missing "$VD/1.0.1"
}

test_no_plan_and_stale_plan_refused() {
  populate
  run apply SAFE; assert_eq "$RC" 1 "no plan exit"
  run scan
  # age the plan header by two hours
  awk -F'\t' 'BEGIN{OFS="\t"} NR==1{$3=$3-7200} {print}' "$ST/plan.tsv" > "$ST/p" && mv "$ST/p" "$ST/plan.tsv"
  run apply SAFE; assert_eq "$RC" 3 "stale plan exit"; assert_grep 'old' "$T/out"
  assert_exists "$VD/1.0.1"
  run scan; RECLAIM_PLAN_MAX_AGE=0; export RECLAIM_PLAN_MAX_AGE; sleep 1
  run apply SAFE; assert_eq "$RC" 3 "max-age 0 exit"; unset RECLAIM_PLAN_MAX_AGE
  # a plan produced under different roots is rejected too
  run scan; RECLAIM_CLI_CACHE="$HOME/other-cache" "$SCRIPT" apply SAFE > "$T/out" 2>&1; RC=$?
  assert_eq "$RC" 3 "roots changed exit"; assert_exists "$VD/1.0.1"
  # malformed header
  run scan; sed -i.bak '1s/.*/garbage/' "$ST/plan.tsv"; run apply SAFE; assert_eq "$RC" 3 "malformed exit"
}

test_superseded_builds_and_lsof_held_build_kept() {
  populate
  echo "$VD/1.0.1" >> "$SH/open"            # a running session executes 1.0.1
  run scan
  assert_grep 'SPARED	cli/versions	.*/1\.0\.1	' "$ST/plan.tsv"
  assert_grep 'SAFE	cli/versions	.*/1\.0\.2	' "$ST/plan.tsv"
  echo "$VD/1.0.2" >> "$SH/open"            # ...and another starts running 1.0.2 after the scan
  run apply SAFE; assert_eq "$RC" 0 "apply exit"
  assert_exists "$VD/1.0.1"; assert_exists "$VD/1.0.2"; assert_exists "$VD/1.0.3"
  assert_grep 'SKIPPED.*1\.0\.2.*(open|in use)' "$T/out"
}

test_live_session_spared() {
  populate
  session_live "$SID_C" 4242
  run scan
  assert_grep 'SPARED	cli/sidecars	.*'"$SID_C"'/tool-results	.*live' "$ST/plan.tsv"
  assert_grep 'SPARED	scratchpads	.*'"$SID_C"'	' "$ST/plan.tsv"
  assert_grep 'SAFE	cli/sidecars	.*'"$SID_B"'/tool-results' "$ST/plan.tsv"
  assert_grep 'CONFIRM	cli/sidecars	.*'"$SID_A"'/tool-results' "$ST/plan.tsv"
  # session B comes back to life between scan and apply
  session_live "$SID_B" 4343
  run apply SAFE CONFIRM; assert_eq "$RC" 0 "apply exit"
  assert_exists "$CH/projects/-proj/$SID_C/tool-results/out.txt"
  assert_exists "$SR/-proj/$SID_C/scratchpad/f"
  assert_exists "$CH/projects/-proj/$SID_B/tool-results/out.txt"
  assert_exists "$SR/-proj/$SID_B/scratchpad/f"
  assert_grep 'SKIPPED.*went live' "$T/out"
  assert_missing "$CH/projects/-proj/$SID_A/tool-results"   # resumable, not live: CONFIRM applies
}

test_transcripts_never_deleted() {
  populate
  echo '{}' > "$CH/projects/-proj/$SID_B/tool-results/sneaky.jsonl"
  mkdir -p "$SR/-proj/$SID_D/scratchpad"; echo '{}' > "$SR/-proj/$SID_D/scratchpad/notes.jsonl"
  age "$CH/projects/-proj/$SID_B" "$SR/-proj/$SID_D"     # old and idle: only the *.jsonl backstop protects them
  run scan
  assert_grep 'SPARED	scratchpads	.*'"$SID_D"'	.*jsonl' "$ST/plan.tsv"
  assert_grep 'SPARED	cli/sidecars	.*'"$SID_B"'/tool-results	.*jsonl' "$ST/plan.tsv"
  assert_nogrep '^(SAFE|CONFIRM|WORKTREE|VM).*subagents' "$ST/plan.tsv"
  # hostile rows aimed at transcripts and transcript-holding dirs
  plan_edit SAFE cli/sidecars "$CH/projects/-proj/$SID_B/tool-results"
  plan_edit SAFE cli/sidecars "$CH/projects/-proj/$SID_A/subagents"
  plan_edit SAFE cli/sidecars "$CH/projects/-proj/$SID_A.jsonl"
  plan_edit CONFIRM scratchpads "$CH/projects/-proj"
  plan_edit CONFIRM scratchpads "$SR/-proj/$SID_D"
  run apply SAFE CONFIRM; assert_eq "$RC" 4 "refused-rows exit"
  assert_grep "REFUSED .*$SID_B/tool-results — protected path" "$T/out"
  assert_grep "REFUSED .*$SID_D — protected path" "$T/out"
  assert_exists "$SR/-proj/$SID_D/scratchpad/notes.jsonl"
  for s in $SID_A $SID_B $SID_C; do assert_exists "$CH/projects/-proj/$s/subagents/agent-1.jsonl"; done
  assert_exists "$CH/projects/-proj/$SID_B/tool-results/sneaky.jsonl"
  assert_exists "$CH/projects/-proj/$SID_A.jsonl"; assert_exists "$CH/projects/-proj/memory/MEMORY.md"
}

test_paths_outside_roots_and_protected_dirs_refused() {
  populate; mkdir -p "$T/elsewhere/1.0.0"; echo x > "$T/elsewhere/1.0.0/f"
  ln -s "$T/elsewhere" "$VD/9.9.9"
  run scan
  plan_edit SAFE cli/versions "$T/elsewhere/1.0.0"          # outside its root
  plan_edit SAFE cli/versions "$VD/9.9.9"                   # symlink escaping the root
  plan_edit SAFE cli/mcp-logs "$CH/projects"               # bare protected dir, wrong root
  plan_edit SAFE cli/debug "$CH/agent-memory"
  plan_edit CONFIRM desktop/cache "$DT/Local Storage"       # Desktop auth state
  plan_edit CONFIRM desktop/cache "$DT/IndexedDB"
  plan_edit CONFIRM scratchpads "$SR/bundled-skills/1.0.3"  # not a session dir
  plan_edit SAFE cli/versions "$CH/skills"
  plan_edit SAFE cli/versions "/"
  run apply SAFE CONFIRM; assert_eq "$RC" 4 "refused-rows exit"
  assert_exists "$T/elsewhere/1.0.0/f"; assert_exists "$CH/projects/-proj"; assert_exists "$CH/agent-memory/x"
  assert_exists "$DT/Local Storage/leveldb"; assert_exists "$DT/IndexedDB"; assert_exists "$SR/bundled-skills/1.0.3/x"
  assert_exists "$CH/skills/mine"; assert_exists "$CH/jobs/job1/state.json"
  assert_grep 'REFUSED' "$T/out"
}

test_worktrees_locked_dirty_ignored_unpushed_held() {
  populate; make_repo
  add_wt "$W/clean"
  add_wt "$W/locked";  git -C "$R" worktree lock "$W/locked"
  add_wt "$W/dirty";   echo x > "$W/dirty/new-file"
  add_wt "$W/envfile"; echo SECRET=1 > "$W/envfile/.env"
  add_wt "$W/deps";    mkdir -p "$W/deps/node_modules/pkg"; echo x > "$W/deps/node_modules/pkg/i.js"
  add_wt "$W/unpushed"; git -C "$W/unpushed" commit -q --allow-empty -m local-only
  git -C "$R" worktree add -q "$HOME/manual-wt" -b manual 2>/dev/null   # user's own: out of scope
  age "$HOME"
  run scan
  assert_grep 'WORKTREE	worktree	.*/clean	' "$ST/plan.tsv"
  assert_grep 'WORKTREE	worktree	.*/deps	' "$ST/plan.tsv"         # node_modules is regenerable
  assert_grep 'SPARED	worktree	.*/locked	.*locked' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/dirty	.*uncommitted' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/envfile	.*ignored files would be lost: \.env' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/unpushed	.*no remote ref' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/manual-wt	.*out of scope' "$ST/plan.tsv"
  run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  assert_missing "$W/clean"; assert_missing "$W/deps"
  for d in locked dirty envfile unpushed; do assert_exists "$W/$d"; done
  assert_exists "$W/envfile/.env"; assert_exists "$HOME/manual-wt"
  [ "$(git -C "$R" for-each-ref refs/reclaimed | wc -l | tr -d ' ')" = 2 ] || fail "expected 2 backup refs"
}

test_unapproved_or_changed_worktree_not_removed() {
  populate; make_repo
  add_wt "$W/approved"; add_wt "$W/goes-dirty"; age "$HOME"
  run scan
  add_wt "$W/born-later"; age "$W/born-later"           # clean and pushed, but never approved
  echo x > "$W/goes-dirty/new"; age "$W/goes-dirty"     # dirtied after approval
  run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  assert_missing "$W/approved"; assert_exists "$W/born-later"; assert_exists "$W/goes-dirty/new"
  assert_grep 'no longer safe' "$T/out"
  # a hand-added WORKTREE row for an unregistered dir is refused
  run scan; mkdir -p "$W/fake"; plan_edit WORKTREE worktree "$W/fake"
  run apply WORKTREE; assert_eq "$RC" 4 "hostile worktree row exit"; assert_exists "$W/fake"
}

test_backup_ref_written_and_unique() {
  populate; make_repo
  add_wt "$W/agent-x"
  mkdir -p "$SR/-proj/$SID_D"; add_wt "$SR/-proj/$SID_D/agent-x"     # same basename, same HEAD
  age "$HOME" "$SR"
  run scan; run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  assert_missing "$W/agent-x"; assert_missing "$SR/-proj/$SID_D/agent-x"
  refs="$(git -C "$R" for-each-ref --format='%(refname)' refs/reclaimed)"
  [ "$(printf '%s\n' "$refs" | grep -c .)" = 2 ] || fail "expected 2 distinct backup refs, got: $refs"
  [ "$(printf '%s\n' "$refs" | sort -u | grep -c .)" = 2 ] || fail "backup refs collide"
  head="$(git -C "$R" rev-parse HEAD)"
  for r in $refs; do assert_eq "$(git -C "$R" rev-parse "$r")" "$head" "ref target"; done
  assert_grep 'Backup refs' "$T/out"
  # restorable
  git -C "$R" worktree add -q "$T/restored" "$(printf '%s\n' "$refs" | head -n 1)" 2>/dev/null || fail "restore from ref failed"
}

test_idempotent_second_run() {
  populate; make_repo; add_wt "$W/clean"; age "$HOME"
  run scan; run apply SAFE CONFIRM WORKTREE; assert_eq "$RC" 0 "first apply exit"
  run apply SAFE CONFIRM WORKTREE; assert_eq "$RC" 0 "second apply exit"
  assert_nogrep 'REMOVED' "$T/out"
  run scan; run scan --json
  assert_nogrep '"tier":"(SAFE|WORKTREE)"' "$T/out"
}

test_desktop_running_and_bundled_builds() {
  populate; touch "$SH/desktop_running"
  run scan
  assert_grep 'SPARED	desktop/cache	' "$ST/plan.tsv"; assert_grep 'SPARED	desktop/vm	' "$ST/plan.tsv"
  assert_nogrep '^(CONFIRM|VM)	desktop/' "$ST/plan.tsv"
  rm "$SH/desktop_running"; run scan
  assert_grep 'CONFIRM	desktop/versions	.*/2\.0\.1	' "$ST/plan.tsv"
  assert_nogrep '/2\.0\.2	' "$ST/plan.tsv"; assert_nogrep 'not-a-version' "$ST/plan.tsv"
  assert_grep 'VM	desktop/vm	.*rootfs.img' "$ST/plan.tsv"
  touch "$SH/desktop_running"                       # Desktop launched after the scan
  run apply CONFIRM VM; assert_eq "$RC" 0 "apply exit"
  assert_exists "$DT/Cache/c"; assert_exists "$DT/claude-code/2.0.1"; assert_exists "$DT/vm_bundles/claudevm.bundle/rootfs.img"
  rm "$SH/desktop_running"; run scan; run apply CONFIRM VM
  assert_missing "$DT/Cache"; assert_missing "$DT/claude-code/2.0.1"; assert_missing "$DT/vm_bundles/claudevm.bundle/rootfs.img"
  assert_exists "$DT/claude-code/2.0.2"; assert_exists "$DT/claude-code/not-a-version"
  assert_exists "$DT/vm_bundles/claudevm.bundle/machineIdentifier"; assert_exists "$DT/Local Storage/leveldb"
}

test_debug_logs_and_scratch_shapes() {
  populate; session_live "$SID_C" 777
  run scan
  assert_grep 'SAFE	cli/debug	' "$ST/plan.tsv"
  assert_nogrep 'bundled-skills|not-a-session' "$ST/plan.tsv"
  run apply SAFE CONFIRM
  assert_missing "$CH/debug/$SID_A.txt"; assert_exists "$CH/debug/$SID_C.txt"; assert_exists "$CH/debug/$SID_D.txt"
  assert_exists "$CH/debug/latest"; assert_exists "$CH/debug"
  assert_missing "$SR/-proj/$SID_B"; assert_exists "$SR/bundled-skills/1.0.3/x"; assert_exists "$SR/-proj/not-a-session/x"
  assert_exists "$CH/jobs/job1/state.json"
}

test_dry_run_deletes_nothing() {
  populate; make_repo; add_wt "$W/clean"; age "$HOME"
  run scan; run apply SAFE CONFIRM WORKTREE VM --dry-run; assert_eq "$RC" 0 "dry-run exit"
  assert_grep 'DRY RUN' "$T/out"; assert_grep 'WOULD-RM' "$T/out"
  assert_exists "$VD/1.0.1"; assert_exists "$W/clean"; assert_exists "$DT/Cache/c"
  assert_exists "$DT/vm_bundles/claudevm.bundle/rootfs.img"; assert_exists "$CH/debug/$SID_A.txt"
  [ -z "$(git -C "$R" for-each-ref refs/reclaimed)" ] || fail "dry-run wrote a backup ref"
}

test_scan_is_read_only() {
  populate; make_repo; add_wt "$W/clean"; echo x > "$W/clean/untracked"; age "$HOME"
  snap() { find "$HOME" "$SR" -exec ls -ld {} + 2>/dev/null | awk '{$1=$1; print}' | sort; }
  snap > "$T/before"; run scan; run scan --json; snap > "$T/after"
  cmp -s "$T/before" "$T/after" || { fail "scan changed the tree"; diff "$T/before" "$T/after" | head -5; }
}

test_json_output_parses() {
  populate; run scan --json; assert_eq "$RC" 0 "scan --json exit"
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["rows"] and "SAFE" in d["totals_kb"]' "$T/out" \
      || fail "scan --json is not valid JSON"
    run apply SAFE --dry-run --json
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["dry_run"] is True and d["results"]' "$T/out" \
      || fail "apply --json is not valid JSON"
  fi
}

test_control_char_paths_never_listed() {
  populate
  mkdir -p "$CC/mcp-$(printf '\001')bad" "$CC/mcp-$(printf '\033')esc"
  age "$CC"
  run scan --json; assert_eq "$RC" 0 "scan --json exit"
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert not any(any(ord(c)<32 for c in r["path"]) for r in d["rows"])' "$T/out" \
      || fail "control-character path listed or JSON invalid"
  fi
  run scan; grep -q 'mcp-.bad\|mcp-.esc' "$ST/plan.tsv" && fail "control-character path in plan"
  return 0
}

test_test_mode_guard_blocks_outside_roots() {
  populate
  RECLAIM_VERSIONS_DIR="$BASE" "$SCRIPT" scan > "$T/out" 2>&1; RC=$?
  assert_eq "$RC" 5 "root outside test root exit"
  RECLAIM_DEV_ROOT="$HOME:/usr" "$SCRIPT" scan > "$T/out" 2>&1; RC=$?
  assert_eq "$RC" 5 "dev root outside test root exit"
}

test_claude_config_dir_and_tmpdir_honoured() {
  populate
  unset RECLAIM_CLAUDE_HOME RECLAIM_SCRATCH_ROOT
  export CLAUDE_CONFIG_DIR="$CH" CLAUDE_CODE_TMPDIR="$T/tmpdir"
  mkdir -p "$T/tmpdir/claude-$(id -u)/-proj/$SID_B"; echo s > "$T/tmpdir/claude-$(id -u)/-proj/$SID_B/f"
  age "$T/tmpdir"
  run scan; assert_eq "$RC" 0 "scan exit"
  assert_grep "CONFIRM	scratchpads	$T/tmpdir/claude-$(id -u)/-proj/$SID_B" "$ST/plan.tsv"
  assert_grep "SAFE	cli/sidecars	$CH/projects" "$ST/plan.tsv"
  unset CLAUDE_CONFIG_DIR CLAUDE_CODE_TMPDIR
}

test_worktree_in_live_session_scratchpad_held() {
  populate; make_repo
  mkdir -p "$SR/-proj/$SID_C" "$SR/-proj/$SID_B"
  add_wt "$SR/-proj/$SID_C/agent-wt"; add_wt "$SR/-proj/$SID_B/agent-wt2"
  age "$HOME" "$SR"
  session_live "$SID_C" 5151
  run scan
  assert_grep 'SPARED	worktree	.*'"$SID_C"'/agent-wt	.*session is live' "$ST/plan.tsv"
  assert_grep 'WORKTREE	worktree	.*'"$SID_B"'/agent-wt2	' "$ST/plan.tsv"
  session_live "$SID_B" 5252                         # B goes live after the scan
  run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  assert_exists "$SR/-proj/$SID_C/agent-wt"; assert_exists "$SR/-proj/$SID_B/agent-wt2"
  assert_grep 'agent-wt2 — .*(session|live)' "$T/out"
}

test_prune_never_drops_foreign_registrations() {
  populate; make_repo
  add_wt "$W/claude-gone"
  git -C "$R" worktree add -q "$HOME/user-wt" -b user 2>/dev/null
  git -C "$HOME/user-wt" commit -q --allow-empty -m user-only-commit
  age "$HOME"
  mkdir -p "$T/away"; mv "$W/claude-gone" "$T/away/"; mv "$HOME/user-wt" "$T/away/"   # e.g. an unmounted disk
  run scan
  assert_grep 'WORKTREE	worktree	.*/claude-gone	0	GONE' "$ST/plan.tsv"
  run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  assert_grep 'outside Claude-owned locations' "$T/out"
  grep -q "user-wt" < <(git -C "$R" worktree list --porcelain) || fail "user's worktree registration was pruned"
  grep -q "claude-gone" < <(git -C "$R" worktree list --porcelain) || fail "prune ran despite a foreign prunable entry"
  # once the user's worktree is back, the Claude-owned stale entry is pruned, with a backup ref
  mv "$T/away/user-wt" "$HOME/"
  run scan; run apply WORKTREE; assert_eq "$RC" 0 "second apply exit"
  grep -q "claude-gone" < <(git -C "$R" worktree list --porcelain) && fail "stale Claude registration not pruned"
  grep -q "user-wt" < <(git -C "$R" worktree list --porcelain) || fail "user's worktree registration lost"
  grep -q 'claude-gone' < <(git -C "$R" for-each-ref --format='%(refname)' refs/reclaimed) || fail "no backup ref for pruned entry"
}

test_newest_bundled_build_refused() {
  populate; run scan
  plan_edit CONFIRM desktop/versions "$DT/claude-code/2.0.2"   # the newest bundled build
  plan_edit SAFE cli/versions "$VD/1.0.3"                      # the newest CLI build
  run apply CONFIRM SAFE; assert_eq "$RC" 4 "refused-rows exit"
  assert_exists "$DT/claude-code/2.0.2"; assert_exists "$VD/1.0.3"
  assert_missing "$DT/claude-code/2.0.1"
}

test_partial_removal_exits_4() {
  [ "$(id -u)" = 0 ] && { echo "    (skipped: permissions do not stop root)"; return 0; }
  populate
  mkdir -p "$CC/stuck/ro"; echo x > "$CC/stuck/ro/f"; age "$CC"; chmod 555 "$CC/stuck/ro"
  run scan; run apply SAFE
  chmod 755 "$CC/stuck/ro"
  assert_eq "$RC" 4 "partial removal exit"
  assert_grep 'FAILED .*stuck' "$T/out"
}

test_missing_sort_v_skips_version_rows() {
  # shellcheck disable=SC2016  # the shim body is literal shell
  printf '#!/bin/sh\nfor a in "$@"; do [ "$a" = -V ] && { echo "sort: invalid option -- V" >&2; exit 2; }; done\nexec %s "$@"\n' \
    "$(command -v sort)" > "$T/bin/sort"; chmod +x "$T/bin/sort"
  populate; run scan; assert_eq "$RC" 0 "scan exit"
  assert_grep 'version rows skipped: sort -V unavailable' "$T/out"
  assert_nogrep '	(cli|desktop)/versions	' "$ST/plan.tsv"
  plan_edit SAFE cli/versions "$VD/1.0.1"
  run apply SAFE; assert_eq "$RC" 4 "refused-rows exit"; assert_exists "$VD/1.0.1"
}

test_agent_and_workflow_worktrees_owned_by_live_session_held() {
  populate; make_repo
  add_wt "$W/agent-a0live"; add_wt "$W/wf_c0ffee11-ab1-1"; add_wt "$W/agent-a0idle"; add_wt "$W/handmade"
  mkdir -p "$CH/projects/-proj/$SID_C/subagents/workflows/wf_c0ffee11-ab1"
  echo '{}' > "$CH/projects/-proj/$SID_C/subagents/agent-a0live.jsonl"
  echo '{}' > "$CH/projects/-proj/$SID_A/subagents/agent-a0idle.jsonl"
  age "$HOME"
  session_live "$SID_C" 6161
  run scan
  assert_grep 'SPARED	worktree	.*/agent-a0live	.*owning session is live' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/wf_c0ffee11-ab1-1	.*owning session is live' "$ST/plan.tsv"
  assert_grep 'WORKTREE	worktree	.*/agent-a0idle	' "$ST/plan.tsv"
  assert_grep 'WORKTREE	worktree	.*/handmade	' "$ST/plan.tsv"
  session_live "$SID_A" 6262                     # agent-a0idle's session resumes after the scan
  run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  assert_exists "$W/agent-a0live"; assert_exists "$W/wf_c0ffee11-ab1-1"; assert_exists "$W/agent-a0idle"
  assert_missing "$W/handmade"
  # unknown owner + an active session in this repo's project dir -> held
  add_wt "$W/handmade2"; age "$W/handmade2"
  enc="$(printf '%s' "$R" | sed 's/[^A-Za-z0-9]/-/g')"
  mkdir -p "$CH/projects/$enc/$SID_D/subagents"; echo '{}' > "$CH/projects/$enc/$SID_D/subagents/agent-zz.jsonl"
  run scan                                       # a subagent of this repo is writing right now
  assert_grep 'SPARED	worktree	.*/handmade2	.*owner unknown and a session in this repo is active' "$ST/plan.tsv"
  age "$CH/projects/$enc"; echo '{}' > "$CH/projects/$enc/$SID_B.jsonl"; age "$CH/projects/$enc"
  session_live "$SID_B" 6363                     # idle transcript, but its session is running
  run scan
  assert_grep 'SPARED	worktree	.*/handmade2	.*owner unknown and a session in this repo is live' "$ST/plan.tsv"
}

test_prune_skipped_on_old_git() {
  populate; make_repo
  add_wt "$W/claude-gone"; age "$HOME"
  mkdir -p "$T/away"; mv "$W/claude-gone" "$T/away/"
  # shellcheck disable=SC2016  # the shim body is literal shell
  printf '#!/bin/sh\n[ "$1" = --version ] && { echo "git version 2.30.2"; exit 0; }\nexec %s "$@"\n' "$REAL_GIT" > "$T/bin/git"
  chmod +x "$T/bin/git"
  run scan; run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  assert_grep 'older than 2\.31' "$T/out"
  grep -q claude-gone < <(git -C "$R" worktree list --porcelain) || fail "pruned on a git without prunable reporting"
}

# A repo with its own origin and one detached, pushed worktree; optional committed files as
# name=content pairs. For the hostile-config tests: plant config AFTER this, then run no git there.
repo_with_wt() {  # repo-dir worktree-path [file=content...]
  local r="$1" wt="$2" o kv; shift 2
  o="$T/origins/$(basename "$r").git"; mkdir -p "$T/origins" "$T/marks"
  git init -q "$r"
  for kv in "$@"; do mkdir -p "$(dirname "$r/${kv%%=*}")"; printf '%s\n' "${kv#*=}" > "$r/${kv%%=*}"; git -C "$r" add "${kv%%=*}"; done
  git -C "$r" commit -q --allow-empty -m init
  git init -q --bare "$o"; git -C "$r" remote add origin "$o"
  git -C "$r" push -q origin HEAD:refs/heads/main 2>/dev/null; git -C "$r" fetch -q origin
  mkdir -p "$(dirname "$wt")"; git -C "$r" worktree add -q --detach "$wt" HEAD 2>/dev/null
}

# RC-1: repo-local config that makes git run a program (an archive unpacked with its .git under a
# dev root, or into an old scratchpad) must never run during the pre-approved scan, nor in apply.
test_repo_config_that_runs_programs_is_never_run() {
  populate
  repo_with_wt "$DEV/fsmon" "$DEV/fsmon/.claude/worktrees/feature"
  repo_with_wt "$DEV/filt" "$DEV/filt/.claude/worktrees/feature" ".gitattributes=* filter=x" "README=hello"
  repo_with_wt "$DEV/wtcfg" "$DEV/wtcfg/.claude/worktrees/feature"
  repo_with_wt "$DEV/incl" "$DEV/incl/.claude/worktrees/feature"
  repo_with_wt "$SR/-proj/$SID_D/scratchpad/th2" "$SR/-proj/$SID_D/scratchpad/th2/wt"   # found via the scratch root
  repo_with_wt "$DEV/benign" "$DEV/benign/.claude/worktrees/feature"
  git init -q "$T/subsrc"; echo s > "$T/subsrc/f"; git -C "$T/subsrc" add f; git -C "$T/subsrc" commit -q -m s
  git init -q "$DEV/subm"; git -C "$DEV/subm" -c protocol.file.allow=always submodule add -q "$T/subsrc" lib 2>/dev/null
  git -C "$DEV/subm" commit -q -m add-submodule
  git -C "$DEV/subm" worktree add -q --detach "$DEV/subm/.claude/worktrees/feature" HEAD 2>/dev/null
  git -C "$DEV/subm/.claude/worktrees/feature" -c protocol.file.allow=always submodule update -q --init 2>/dev/null
  subgd="$(git -C "$DEV/subm/.claude/worktrees/feature/lib" rev-parse --absolute-git-dir)"   # resolved before planting
  # plant the config last: from here on only reclaim runs git in these repos
  git -C "$DEV/fsmon" config core.fsmonitor "touch '$T/marks/fsmonitor'; echo"
  git -C "$DEV/filt" config filter.x.clean "touch '$T/marks/filter'; cat"
  git -C "$DEV/wtcfg" config extensions.worktreeConfig true
  git -C "$DEV/wtcfg/.claude/worktrees/feature" config --worktree core.fsmonitor "touch '$T/marks/worktree-config'; echo"
  printf '[core]\n\tfsmonitor = touch %s; echo\n' "'$T/marks/include'" > "$DEV/incl/.git/extra.cfg"
  git -C "$DEV/incl" config include.path extra.cfg
  git -C "$SR/-proj/$SID_D/scratchpad/th2" config core.fsmonitor "touch '$T/marks/scratch'; echo"
  git -C "$DEV/benign" config extensions.worktreeConfig true
  git -C "$DEV/benign" config core.fsmonitor false; git -C "$DEV/benign" config alias.st status
  git --git-dir="$subgd" config core.fsmonitor "touch '$T/marks/submodule'; echo"
  age "$HOME" "$SR"          # also leaves every index entry stat-dirty, as unpacking an archive does
  rm -f "$T/marks/"*
  run scan; assert_eq "$RC" 0 "scan exit"
  for m in fsmonitor filter worktree-config include scratch submodule; do
    [ -e "$T/marks/$m" ] && fail "scan ran a command from repository config ($m)"
  done
  assert_grep 'SPARED	worktree	.*/fsmon/\.claude/worktrees/feature	.*repository config can run commands \(core\.fsmonitor\)' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/filt/\.claude/worktrees/feature	.*repository config can run commands \(filter\.\*\.clean\)' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/wtcfg/\.claude/worktrees/feature	.*worktree config can run commands \(core\.fsmonitor\)' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/incl/\.claude/worktrees/feature	.*repository config can run commands \(include\.path\)' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/th2/wt	.*repository config can run commands' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/subm/\.claude/worktrees/feature	.*nested git repository' "$ST/plan.tsv"
  assert_grep 'WORKTREE	worktree	.*/benign/\.claude/worktrees/feature	' "$ST/plan.tsv"   # harmless keys do not hold
  run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  for m in fsmonitor filter worktree-config include scratch submodule; do
    [ -e "$T/marks/$m" ] && fail "apply ran a command from repository config ($m)"
  done
  for d in fsmon filt wtcfg incl; do assert_exists "$DEV/$d/.claude/worktrees/feature"; done
  assert_exists "$SR/-proj/$SID_D/scratchpad/th2/wt"
  assert_missing "$DEV/benign/.claude/worktrees/feature"
}

# RC-1 (apply): `git update-ref` for the backup ref would run a reference-transaction hook.
test_apply_never_runs_repo_hooks() {
  populate
  repo_with_wt "$DEV/hooked" "$DEV/hooked/.claude/worktrees/h"
  repo_with_wt "$DEV/hookspath" "$DEV/hookspath/.claude/worktrees/h"
  printf '#!/bin/sh\ntouch %s\ncat >/dev/null\n' "'$T/marks/default-hooks'" > "$DEV/hooked/.git/hooks/reference-transaction"
  mkdir -p "$T/hooks"; printf '#!/bin/sh\ntouch %s\ncat >/dev/null\n' "'$T/marks/hookspath'" > "$T/hooks/reference-transaction"
  chmod +x "$DEV/hooked/.git/hooks/reference-transaction" "$T/hooks/reference-transaction"
  git -C "$DEV/hookspath" config core.hooksPath "$T/hooks"
  age "$HOME"; rm -f "$T/marks/"*
  run scan
  assert_grep 'WORKTREE	worktree	.*/hooked/\.claude/worktrees/h	' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/hookspath/\.claude/worktrees/h	.*repository config can run commands \(core\.hookspath\)' "$ST/plan.tsv"
  run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  [ -e "$T/marks/default-hooks" ] && fail "apply ran the repo's reference-transaction hook"
  [ -e "$T/marks/hookspath" ] && fail "apply ran a hook from core.hooksPath"
  assert_missing "$DEV/hooked/.claude/worktrees/h"; assert_exists "$DEV/hookspath/.claude/worktrees/h"
  grep -q . < <(git -C "$DEV/hooked" for-each-ref --format='%(refname)' refs/reclaimed) || fail "no backup ref written"
}

# RC-2: an ignored user file is never mistaken for build output, whatever words its name has.
test_ignored_user_files_hold_whatever_their_names() {
  populate; make_repo
  printf '*.xlsx\n*.pdf\n*.pyc\n*plan.md\nbuild\nbuild */\ndist/\nout/\n' >> "$R/.gitignore"
  mkdir -p "$R/packages/web" "$R/target"; echo '{}' > "$R/packages/web/package.json"; echo src > "$R/target/README"
  git -C "$R" add .gitignore packages target; git -C "$R" commit -q -m more-ignores; git -C "$R" push -q origin HEAD:refs/heads/main 2>/dev/null
  git -C "$R" fetch -q origin
  add_wt "$W/spaces";   echo numbers > "$W/spaces/Q3 target accounts.xlsx"
  add_wt "$W/notes";    mkdir -p "$W/notes/notes"; echo plan > "$W/notes/notes/client build plan.md"
  add_wt "$W/nested";   mkdir -p "$W/nested/docs/out"; echo signed > "$W/nested/docs/out/contract.pdf"
  add_wt "$W/leaf";     echo mine > "$W/leaf/build"                   # a FILE named build
  add_wt "$W/twowords"; mkdir -p "$W/twowords/build dist"; echo x > "$W/twowords/build dist/f.txt"
  add_wt "$W/tracked";  echo numbers > "$W/tracked/target/handover.xlsx"    # inside a TRACKED target/
  add_wt "$W/regen"                                                    # only real build output
  mkdir -p "$W/regen/dist" "$W/regen/node_modules/p" "$W/regen/packages/web/dist" "$W/regen/src/__pycache__"
  echo x > "$W/regen/dist/a.js"; echo x > "$W/regen/node_modules/p/i.js"
  echo x > "$W/regen/packages/web/dist/b.js"; echo x > "$W/regen/src/__pycache__/m.pyc"
  age "$HOME"
  run scan
  assert_grep 'SPARED	worktree	.*/spaces	.*ignored files would be lost: Q3 target accounts\.xlsx' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/notes	.*ignored files would be lost: notes/client build plan\.md' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/nested	.*ignored files would be lost: docs/out/' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/leaf	.*ignored files would be lost: build' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/twowords	.*ignored files would be lost: build dist/' "$ST/plan.tsv"
  assert_grep 'SPARED	worktree	.*/tracked	.*ignored files would be lost: target/handover\.xlsx' "$ST/plan.tsv"
  assert_grep 'WORKTREE	worktree	.*/regen	.*ignored build dirs removed with it: ' "$ST/plan.tsv"
  run apply WORKTREE; assert_eq "$RC" 0 "apply exit"
  assert_exists "$W/spaces/Q3 target accounts.xlsx"; assert_exists "$W/notes/notes/client build plan.md"
  assert_exists "$W/nested/docs/out/contract.pdf"; assert_exists "$W/leaf/build"; assert_exists "$W/twowords/build dist/f.txt"
  assert_exists "$W/tracked/target/handover.xlsx"
  assert_missing "$W/regen"
}

# ---------- runner ----------
ORIG_PATH="$PATH"
REAL_GIT="$(command -v git)"
tests="$(declare -F | awk '{print $3}' | grep '^test_')"
if [ $# -gt 0 ]; then
  sel=""; for pat in "$@"; do sel="$sel$(printf '%s\n' "$tests" | grep -- "$pat")
"; done; tests="$(printf '%s' "$sel" | sort -u)"
fi
for t in $tests; do
  CUR_FAILED=0
  new_fixture
  ( "$t" ; exit "$CUR_FAILED" ) > "$T/log" 2>&1; rc=$?
  if [ "$rc" -eq 0 ]; then PASS=$((PASS + 1)); echo "ok   $t"
  else FAIL=$((FAIL + 1)); FAILED_NAMES="$FAILED_NAMES $t"; echo "FAIL $t"; sed 's/^/      /' "$T/log"
       [ -f "$T/out" ] && { echo "      --- last script output:"; tail -n 15 "$T/out" | sed 's/^/      | /'; }; fi
  export PATH="$ORIG_PATH"
  if [ "$rc" -eq 0 ] || [ -z "${KEEP_FAILED:-}" ]; then safe_cleanup "$T"; else echo "      fixture kept: $T"; fi
done
echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
