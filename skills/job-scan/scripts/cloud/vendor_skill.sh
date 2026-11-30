#!/usr/bin/env bash
# Copy the job-scan skill into a data repository as a project skill (.claude/skills/job-scan/), so a
# cloud scheduled run that clones only the data repository has the skill, its scripts and its hooks.
# See docs/cloud.md ("How a cloud run gets the skill").
#
#   vendor_skill.sh SKILL_SRC DATA_REPO
#
#   SKILL_SRC  a folder whose SKILL.md says "name: job-scan": skills/job-scan in a checkout of the
#              skills repository, ideally at a release tag.
#   DATA_REPO  the root of your private data repository.
#
# Replaces DATA_REPO/.claude/skills/job-scan with a clean copy (no tests, evals, caches or config)
# and records where it came from in VENDORED.txt. It does not commit: review `git diff`, then commit.
set -euo pipefail

usage() { echo "usage: vendor_skill.sh SKILL_SRC DATA_REPO" >&2; exit 2; }
[ "$#" -eq 2 ] || usage
src="$(cd "$1" 2>/dev/null && pwd)" || { echo "vendor_skill: no such folder: $1" >&2; exit 1; }
repo="$(cd "$2" 2>/dev/null && pwd)" || { echo "vendor_skill: no such folder: $2" >&2; exit 1; }

[ -f "$src/SKILL.md" ] || { echo "vendor_skill: $src has no SKILL.md" >&2; exit 1; }
grep -Eq '^name:[[:space:]]*job-scan[[:space:]]*$' "$src/SKILL.md" \
  || { echo "vendor_skill: $src/SKILL.md is not the job-scan skill" >&2; exit 1; }
[ -d "$repo/.git" ] || { echo "vendor_skill: $repo is not the root of a git repository" >&2; exit 1; }
case "$repo/" in "$src/"*) echo "vendor_skill: DATA_REPO is inside SKILL_SRC" >&2; exit 1 ;; esac

dest="$repo/.claude/skills/job-scan"
mkdir -p "$repo/.claude/skills"
tmp="$(mktemp -d "$repo/.claude/skills/.vendor.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT

# Copy, then prune what a run never needs. config/ is pruned too: user data never rides along.
cp -R "$src/." "$tmp/"
rm -rf "$tmp/.git" "$tmp/tests" "$tmp/evals" "$tmp/config" "$tmp/.github" "$tmp/.pytest_cache"
find "$tmp" \( -name '__pycache__' -o -name '.DS_Store' -o -name '*.pyc' -o -name '*.bak' -o -name '*.bak-*' \) \
  -prune -exec rm -rf {} +

rev="unknown"
if git -C "$src" rev-parse --git-dir >/dev/null 2>&1; then
  rev="$(git -C "$src" describe --tags --always --dirty 2>/dev/null || git -C "$src" rev-parse --short HEAD)"
  url="$(git -C "$src" config --get remote.origin.url 2>/dev/null || true)"
  # 1.0.1: VENDORED.txt is committed to the data repository, so never a credential: drop any
  # user[:password]@ (a token in an https remote), the query and fragment, and control characters.
  url="$(printf '%s' "$url" | LC_ALL=C tr -d '\000-\037\177' \
    | sed -E -e 's#^([A-Za-z][A-Za-z0-9+.-]*://)[^/]*@#\1#' -e 's/[?#].*$//')"
else
  url=""
fi
{
  echo "job-scan skill, vendored by scripts/cloud/vendor_skill.sh"
  echo "source:   ${url:-<local folder>}"
  echo "revision: $rev"
  echo "date:     $(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$tmp/VENDORED.txt"

rm -rf "$dest"
mv "$tmp" "$dest"
trap - EXIT
echo "vendored job-scan ($rev) into $dest"
echo "next: git -C \"$repo\" add .claude/skills/job-scan && git -C \"$repo\" commit -m \"Vendor job-scan $rev\""
