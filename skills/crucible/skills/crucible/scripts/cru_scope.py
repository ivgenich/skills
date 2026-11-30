"""Stage 0: resolve the base, the target's file set, triage, modes, secret scan,
and the scope fingerprint. Read-only: never fetches, checks out, or writes the
index. See references/targets.md for the reasoning behind each rule.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess

import cru_args
import cru_report
import cru_git
import cru_globs
from cru_git import EMPTY_TREE

DIFF_FLAGS = ["--no-ext-diff", "--no-textconv", "--no-color", "-M20%", "-C20%"]
PARTIAL_FILES, PARTIAL_LINES = 40, 3000
MAX_STORED_LINES = 40000
CONVENTIONAL = ["origin/main", "origin/master", "origin/develop", "main", "master", "develop"]
DEFAULT_NAMES = {"main", "master", "develop", "trunk"}

SECRET_DETECTORS = [
    ("aws-access-key-id", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private-key-block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")),
    ("github-token", re.compile(r"gh[pousr]_[A-Za-z0-9]{36}")),
    ("sk-api-key", re.compile(r"\bsk-[A-Za-z0-9_-]{32,}")),
    ("slack-token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}")),
    ("connection-string-password",
     re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@'\"]+:[^\s@/'\"]{3,}@[^\s'\"]+", re.I)),
]
SECRET_ASSIGN = re.compile(
    r"(secret|token|password|passwd|api[_-]?key|private[_-]?key)\w*['\"]?\s*[:=]\s*"
    r"['\"]([^'\"\s]{13,})['\"]", re.I)
PLACEHOLDER = re.compile(r"example|placeholder|changeme|change_me|xxxx|dummy|fake|redacted|"
                         r"your[_-]|<|\$\{|\{\{|\*\*\*|test", re.I)
SECRET_FILES = ["**/*.pem", "**/*.p12", "**/*.key", "**/.env", "**/*.env"]
# A committed symlink is never followed: its target can be any file on the reviewer's
# machine (`settings.ini -> ../../.aws/credentials`), which would then be quoted as
# evidence in the report, the SARIF and a posted PR comment.
SYMLINK_REASON = "symlink (target not followed)"


# --------------------------------------------------------------------------
# base resolution (B1-B6)
# --------------------------------------------------------------------------

def _branch_part(ref: str) -> str:
    return ref.split("/", 1)[1] if "/" in ref else ref


def resolve_base(repo: str, cur_branch: str | None, head: str = "HEAD"):
    """-> (base_sha, base_ref, how, notes). Never returns the branch's own copy.

    A1: on a branch pushed with `-u`, @{upstream} is origin/<same branch>; its
    merge-base with HEAD is HEAD itself and the diff is empty. Any candidate
    that is this branch's own local or remote copy is skipped, except the
    remote copy of a default branch (main/master/...), which is a legitimate
    base for local commits not yet pushed.
    """
    notes: list[str] = []
    candidates: list[tuple[str, str]] = []
    up = cru_git.ok(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    if up:
        candidates.append((up, "upstream"))
    origin_head = cru_git.ok(repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    default_name = None
    if origin_head:
        origin_head = origin_head.replace("refs/remotes/", "", 1)
        default_name = _branch_part(origin_head)
        candidates.append((origin_head, "origin/HEAD"))
    for ref in CONVENTIONAL:
        if cru_git.ok(repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}"):
            candidates.append((ref, "conventional name"))

    seen = set()
    for ref, how in candidates:
        if ref in seen:
            continue
        seen.add(ref)
        if cur_branch:
            is_local_self = ref == cur_branch
            is_remote_self = "/" in ref and _branch_part(ref) == cur_branch
            is_default = cur_branch == default_name or cur_branch in DEFAULT_NAMES
            if is_local_self or (is_remote_self and not is_default):
                notes.append(f"Target: skipped {how} {ref} — it is this branch's own copy, "
                             f"not a base.")
                continue
        fork = cru_git.ok(repo, "merge-base", "--fork-point", ref, head)
        mb = fork or cru_git.ok(repo, "merge-base", head, ref)
        if mb:
            return mb, ref, how + (" (fork-point)" if fork else " (merge-base)"), notes
    return None, None, None, notes


# --------------------------------------------------------------------------
# target -> diff spec
# --------------------------------------------------------------------------

def _gh_pr(repo: str, number: int):
    if shutil.which("gh") is None:
        return None, f"Target: gh not installed — cannot fetch PR #{number}. " \
                     f"Review the local branch instead (/crucible branch)."
    fields = "headRefOid,baseRefOid,baseRefName,headRefName,state,isDraft,title,url"
    try:
        proc = subprocess.run(["gh", "pr", "view", str(number), "--json", fields],
                              cwd=repo, capture_output=True, timeout=30,
                              env=dict(os.environ, GH_PROMPT_DISABLED="1"))
    except subprocess.TimeoutExpired:
        return None, f"Target: gh pr view {number} timed out after 30s (check `gh auth status`)."
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        return None, f"Target: cannot read PR #{number}: {msg[0] if msg else 'gh failed'}"
    return json.loads(proc.stdout.decode("utf-8")), None


def target_spec(repo: str, parsed: dict, head_sha: str | None, cur_branch: str | None):
    """-> spec dict: diff_args, untracked, base_sha, head_ref(sha or None=worktree), notes."""
    t = parsed["target"]
    kind, val = t["kind"], t["value"]
    spec = {"kind": kind, "diff_args": [], "untracked": False, "base_sha": None,
            "base_ref": None, "base_how": None, "subject_sha": None, "notes": [],
            "stop": None, "pr": None, "commits": True}

    def need_commit(ref):
        return cru_git.ok(repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}")

    if head_sha is None:  # unborn branch: nothing committed yet
        spec.update(diff_args=["--cached"], untracked=True, base_sha=EMPTY_TREE,
                    base_how="no commits yet", commits=False)
        spec["notes"].append("Target: repository has no commits — reviewing staged and "
                             "untracked files.")
        return spec

    if kind in ("branch", "path", "committed"):
        base, ref, how, notes = resolve_base(repo, cur_branch)
        spec["notes"] += notes
        if base is None:
            shallow = cru_git.ok(repo, "rev-parse", "--is-shallow-repository") == "true"
            if shallow:
                spec["notes"].append("Degraded: shallow clone, no merge-base — working-tree "
                                     "review only. Run `git fetch --deepen=50` yourself to fix.")
            else:
                spec["notes"].append("Target: no base branch resolved — reviewing working "
                                     "tree only.")
            spec.update(diff_args=["HEAD"], untracked=True, base_sha=head_sha,
                        base_how="none (working tree vs HEAD)", commits=False)
            return spec
        spec.update(base_sha=base, base_ref=ref, base_how=how)
        if kind == "committed":
            spec["diff_args"] = [base, head_sha]
            spec["subject_sha"] = head_sha
        else:
            spec["diff_args"] = [base]          # merge-base vs working tree
            spec["untracked"] = True
        return spec

    if kind == "staged":
        spec.update(diff_args=["--cached"], base_sha=head_sha, base_how="HEAD (index vs HEAD)",
                    commits=False)
        return spec
    if kind == "unstaged":
        spec.update(diff_args=[], untracked=True, base_sha=head_sha,
                    base_how="index (worktree vs index)", commits=False)
        return spec
    if kind == "worktree":
        spec.update(diff_args=["HEAD"], untracked=True, base_sha=head_sha,
                    base_how="HEAD (worktree vs HEAD)", commits=False)
        return spec

    if kind in ("last", "commit"):
        sha = head_sha if kind == "last" else need_commit(val)
        if not sha:
            spec["stop"] = f"Target: {val} does not name a commit."
            return spec
        parents = (cru_git.ok(repo, "rev-list", "--parents", "-n", "1", sha) or "").split()[1:]
        if len(parents) >= 2:
            mb = cru_git.ok(repo, "merge-base", parents[0], parents[1]) or parents[0]
            spec.update(diff_args=[mb, parents[1]], base_sha=mb, subject_sha=parents[1],
                        base_how="merge commit: second-parent branch")
            spec["notes"].append(f"Target: merge commit — reviewing second-parent branch "
                                 f"{mb[:7]}...{parents[1][:7]}")
        elif parents:
            spec.update(diff_args=[parents[0], sha], base_sha=parents[0], subject_sha=sha,
                        base_how="parent commit")
        else:
            spec.update(diff_args=[EMPTY_TREE, sha], base_sha=EMPTY_TREE, subject_sha=sha,
                        base_how="root commit")
        return spec

    if kind == "range":
        a, _, b = val.partition("...")
        sa, sb = need_commit(a), need_commit(b)
        if not sa or not sb:
            spec["stop"] = f"Target: range {val} — {a if not sa else b} does not name a commit."
            return spec
        mb = cru_git.ok(repo, "merge-base", sa, sb)
        if not mb:
            spec["stop"] = f"Target: range {val} has no merge-base."
            return spec
        spec.update(diff_args=[mb, sb], base_sha=mb, subject_sha=sb, base_how="merge-base")
        return spec

    if kind == "branch-ref":
        sha = need_commit(val)
        base, ref, how, notes = resolve_base(repo, val if "/" not in val else _branch_part(val), sha)
        spec["notes"] += notes
        if base is None:
            spec["stop"] = f"Target: no base branch resolved for {val}."
            return spec
        spec.update(diff_args=[base, sha], base_sha=base, base_ref=ref, base_how=how,
                    subject_sha=sha)
        return spec

    if kind == "pr":
        pr, err = _gh_pr(repo, int(val))
        if err:
            spec["stop"] = err
            return spec
        spec["pr"] = {k: pr.get(k) for k in ("url", "state", "isDraft", "headRefName",
                                              "baseRefName", "title")}
        head = pr.get("headRefOid")
        if not head or not need_commit(head):
            spec["stop"] = (f"Target: PR #{val} head {str(head)[:7]} is not in this clone. "
                            f"Fetch it yourself (git fetch origin pull/{val}/head) and re-run; "
                            f"crucible never fetches or checks out.")
            return spec
        base_tip = pr.get("baseRefOid")
        if not base_tip or not need_commit(base_tip):
            base_tip = need_commit(f"origin/{pr.get('baseRefName')}")
        if not base_tip:
            spec["stop"] = (f"Target: PR #{val} base {pr.get('baseRefName')} is not in this "
                            f"clone. Fetch it yourself and re-run.")
            return spec
        mb = cru_git.ok(repo, "merge-base", base_tip, head)
        spec.update(diff_args=[mb, head], base_sha=mb, subject_sha=head,
                    base_ref=f"origin/{pr.get('baseRefName')}", base_how="PR base (merge-base)")
        state = (pr.get("state") or "").upper()
        if state in ("MERGED", "CLOSED"):
            spec["notes"].append(f"Note: PR #{val} is {state.lower()}; reviewing it anyway.")
        if pr.get("isDraft"):
            spec["notes"].append(f"Note: PR #{val} is a draft.")
        return spec

    spec["stop"] = f"Target: unknown target kind {kind}."
    return spec


# --------------------------------------------------------------------------
# diff parsing
# --------------------------------------------------------------------------

def parse_name_status(z: str):
    """`git diff --name-status -z` -> list of (status, old_path, path)."""
    parts = z.split("\0")
    out, i = [], 0
    while i < len(parts) and parts[i]:
        status = parts[i]
        if status[0] in "RC":
            out.append((status, parts[i + 1], parts[i + 2]))
            i += 3
        else:
            out.append((status, parts[i + 1], parts[i + 1]))
            i += 2
    return out


def parse_numstat(z: str):
    """`git diff --numstat -z` -> {path: (added|None, deleted|None)}; None = binary."""
    parts = z.split("\0")
    out, i = {}, 0
    while i < len(parts) and parts[i]:
        added, deleted, path = parts[i].split("\t", 2)
        if path == "":           # rename/copy: old and new follow as separate fields
            path = parts[i + 2]
            i += 3
        else:
            i += 1
        a = None if added == "-" else int(added)
        d = None if deleted == "-" else int(deleted)
        out[path] = (a, d)
    return out


HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


_C_ESC = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def _c_unquote(q: str) -> str:
    """Undo git's C-style path quoting: octal escapes are raw bytes (UTF-8), not chars."""
    out, i = bytearray(), 0
    while i < len(q):
        c = q[i]
        if c == "\\" and i + 1 < len(q):
            nxt = q[i + 1]
            if nxt in "01234567" and re.match(r"[0-7]{3}", q[i + 1:i + 4]):
                out.append(int(q[i + 1:i + 4], 8)); i += 4; continue
            if nxt in _C_ESC:
                out.append(_C_ESC[nxt]); i += 2; continue
        out += c.encode("utf-8"); i += 1
    return out.decode("utf-8", "replace")


def _diff_path(line: str) -> str | None:
    p = line[4:].rstrip("\n")
    if "\t" in p:               # git appends a TAB after a name that contains spaces
        p = p.split("\t", 1)[0]
    if p == "/dev/null":
        return None
    if p.startswith('"') and p.endswith('"'):
        p = _c_unquote(p[1:-1])
    return p[2:] if p[:2] in ("a/", "b/") else p


def parse_unified0(text: str):
    """`git diff -U0` -> {path: {"added": [[line, text]], "removed": [text]}}."""
    out: dict[str, dict] = {}
    old_path = new_path = None
    cur = None
    new_line = 0
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            cur, old_path, new_path = None, None, None
            continue
        if line.startswith("--- "):
            old_path = _diff_path(line)
            continue
        if line.startswith("+++ "):
            new_path = _diff_path(line)
            key = new_path or old_path
            cur = out.setdefault(key, {"added": [], "removed": []})
            continue
        m = HUNK.match(line)
        if m:
            new_line = int(m.group(3))
            continue
        if cur is None:
            continue
        if line.startswith("+"):
            cur["added"].append([new_line, line[1:]])
            new_line += 1
        elif line.startswith("-"):
            cur["removed"].append(line[1:])
    return out


# --------------------------------------------------------------------------
# build the scope
# --------------------------------------------------------------------------

def _git_diff(repo, *extra, args, paths):
    cmd = ["diff", *DIFF_FLAGS, *extra, *args]
    if paths:
        cmd += ["--", *paths]
    return cru_git.run(repo, *cmd)


def _untracked(repo, paths):
    cmd = ["ls-files", "--others", "--exclude-standard", "-z"]
    if paths:
        cmd += ["--", *paths]
    return [p for p in cru_git.run(repo, *cmd).split("\0") if p]


def _claude_md(repo: str, paths) -> list:
    found = []
    for p in paths:
        d = os.path.dirname(p)
        while True:
            for name in ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md"):
                cand = os.path.join(d, name) if d else name
                full = cru_git.safe_worktree_path(repo, cand)   # never a symlinked rule file
                if cand not in found and full and os.path.isfile(full):
                    found.append(cand)
            if not d:
                break
            d = os.path.dirname(d)
    return sorted(found, key=lambda c: (c.count("/"), c))


def secret_scan(added: dict, file_paths) -> list:
    hits = []
    for path, rows in added.items():
        for lineno, text in rows:
            for name, rx in SECRET_DETECTORS:
                if rx.search(text):
                    hits.append({"path": path, "line": lineno, "detector": name})
                    break
            else:
                m = SECRET_ASSIGN.search(text)
                if m and not PLACEHOLDER.search(m.group(2)):
                    hits.append({"path": path, "line": lineno, "detector": "secret-assignment"})
    for p in file_paths:
        if cru_globs.matches(p, SECRET_FILES) and not p.endswith((".example", ".sample")):
            hits.append({"path": p, "line": 0, "detector": "key-or-env-file-added"})
    return hits


def _risk(f: dict, triggers_by_path) -> tuple:
    score = 0
    if re.search(cru_globs.PATH_TRIGGERS[1][1].pattern, f["path"], re.I):
        score += 3
    if cru_globs.PATH_TRIGGERS[0][1].search(f["path"]):
        score += 2
    if f["domain"] in ("ci", "iac", "container", "k8s"):
        score += 1
    return (-score, -(f["added"] + f["deleted"]), f["path"])


def build(repo: str, parsed: dict) -> dict:
    repo = os.path.abspath(repo)
    if cru_git.ok(repo, "rev-parse", "--is-inside-work-tree") != "true":
        try:
            cru_git.run(repo, "rev-parse", "--is-inside-work-tree")
            why = ""
        except (cru_git.GitError, OSError) as exc:
            why = f" (git said: {str(exc)[:200]})"
        return {"stop": f"Target: not inside a git work tree{why}. Name the files to review "
                        "explicitly, or run from a repository.", "lines": []}
    top = cru_git.ok(repo, "rev-parse", "--show-toplevel") or repo
    head_sha = cru_git.ok(repo, "rev-parse", "--verify", "--quiet", "HEAD")
    cur_branch = cru_git.ok(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    paths = parsed["target"].get("paths") or []
    if top != repo and paths:   # pathspecs are relative to the invocation dir
        rel = os.path.relpath(repo, top)
        paths = [os.path.normpath(os.path.join(rel, p)) for p in paths]
    repo = top

    spec = target_spec(repo, parsed, head_sha, cur_branch)
    lines = list(parsed.get("notes", [])) + list(spec["notes"])
    if cur_branch is None and head_sha:
        lines.append(f"Target: detached HEAD at {head_sha[:7]}.")
    state = {"version": 1, "repo": repo, "parsed": parsed, "branch": cur_branch,
             "head_sha": head_sha, "lines": lines, "stop": spec["stop"], "pr": spec["pr"]}
    if spec["stop"]:
        return state

    args = spec["diff_args"]
    name_status = parse_name_status(_git_diff(repo, "--name-status", "-z", args=args, paths=paths))
    numstat = parse_numstat(_git_diff(repo, "--numstat", "-z", args=args, paths=paths))
    numstat_w = parse_numstat(_git_diff(repo, "--numstat", "-z", "-w", "--ignore-blank-lines",
                                        args=args, paths=paths))
    unified = parse_unified0(_git_diff(repo, "-U0", "--src-prefix=a/", "--dst-prefix=b/",
                                       args=args, paths=paths))
    untracked = _untracked(repo, paths) if spec["untracked"] else []

    # content source: the working tree unless the subject is a commit that is
    # not what is on disk (A4: a PR or an older commit must be read from git).
    subject = spec["subject_sha"]
    content_source = "worktree"
    if subject:
        dirty = set(p for _, _, p in parse_name_status(
            cru_git.run(repo, "diff", "--name-status", "-z", "HEAD")))
        touched = {p for _, _, p in name_status}
        if subject != head_sha or (dirty & touched):
            content_source = subject

    files = []
    for status, old, path in name_status:
        a, d = numstat.get(path, (0, 0))
        binary = a is None or d is None
        a, d = a or 0, d or 0
        head_txt = ""
        if not binary and status[0] != "D":
            head_txt = (cru_git.read_text(repo, path, content_source) or "")[:4096]
        cls, reason = cru_globs.classify(path, head_txt)
        mode = "normal"
        w = numstat_w.get(path)
        if status[0] == "D":
            mode = "deleted"
        elif status[0] in "RC":
            mode = f"rename {status} from {old}"
            if not binary and (w is None or w == (0, 0)):
                mode, cls, reason = "pure-move", "SKIP", f"pure move from {old}"
        elif not binary and (a or d) and (w is None or w == (0, 0)):
            mode, cls, reason = "reformat-only", "SKIP", "reformat-only"
        if binary:
            key = cru_globs.matches(path, cru_globs.KEY_MATERIAL)
            cls, reason = ("REVIEW", "key material added") if key else ("SKIP", "binary")
        if content_source == "worktree" and status[0] != "D" and \
                cru_git.is_unsafe_entry(repo, path):
            mode, cls, reason = "symlink", "SKIP", SYMLINK_REASON
        files.append({"path": path, "old_path": old, "status": status[0], "added": a,
                      "deleted": d, "binary": binary, "untracked": False, "class": cls,
                      "reason": reason, "mode": mode, "domain": cru_globs.domain(path)})
    for path in untracked:
        if cru_git.is_unsafe_entry(repo, path):
            files.append({"path": path, "old_path": path, "status": "A", "added": 0,
                          "deleted": 0, "binary": False, "untracked": True, "class": "SKIP",
                          "reason": SYMLINK_REASON, "mode": "symlink",
                          "domain": cru_globs.domain(path)})
            continue
        data = cru_git.worktree_bytes(repo, path)
        if data is None:
            continue
        binary = cru_git.is_binary(data)
        text = "" if binary else data.decode("utf-8", "surrogateescape")
        rows = [] if binary else [[i + 1, ln] for i, ln in enumerate(text.split("\n"))]
        if rows and rows[-1][1] == "":
            rows.pop()
        unified[path] = {"added": rows, "removed": []}
        cls, reason = cru_globs.classify(path, text[:4096])
        if binary:
            cls, reason = "SKIP", "binary"
        files.append({"path": path, "old_path": path, "status": "A", "added": len(rows),
                      "deleted": 0, "binary": binary, "untracked": True, "class": cls,
                      "reason": reason, "mode": "untracked-new",
                      "domain": cru_globs.domain(path)})

    review = [f for f in files if f["class"] == "REVIEW"]
    scan = [f for f in files if f["class"] == "SCAN"]
    skipped = [f for f in files if f["class"] == "SKIP"]

    # modes: independent flags, not first-match-wins (A6)
    added_total = sum(f["added"] for f in review)
    deleted_total = sum(f["deleted"] for f in review)
    removal = deleted_total > 3 * added_total and deleted_total > 0
    review_lines = added_total + deleted_total
    partial = len(review) > PARTIAL_FILES or review_lines > PARTIAL_LINES
    not_reviewed = []
    if partial:
        ranked = sorted(review, key=lambda f: _risk(f, None))
        keep, budget = [], 0
        for f in ranked:
            size = f["added"] + f["deleted"]
            if not keep or (len(keep) < PARTIAL_FILES and budget + size <= PARTIAL_LINES):
                keep.append(f)
                budget += size
        keep_paths = {f["path"] for f in keep}
        for f in review:
            if f["path"] not in keep_paths:
                f["class"], f["reason"] = "NOT-REVIEWED", "partial review cap"
                not_reviewed.append(f["path"])
        review = [f for f in review if f["path"] in keep_paths]

    commits = []
    if spec["commits"] and spec["base_sha"] and spec["base_sha"] != EMPTY_TREE:
        tip = subject or head_sha
        log = cru_git.ok(repo, "log", "--format=%H%x00%s%x00%b%x1e", "-n", "200",
                         tip, "--not", spec["base_sha"]) or ""
        for rec in log.split("\x1e"):
            rec = rec.strip("\n")
            if rec:
                sha, subj, body = (rec.split("\0") + ["", ""])[:3]
                commits.append({"sha": sha, "subject": subj,
                                "revert": subj.startswith('Revert "') or
                                bool(re.search(r"This reverts commit [0-9a-f]{7,}", body))})
    uncommitted = spec["kind"] in ("branch", "path") and (
        bool(untracked) or cru_git.ok(repo, "diff", "--quiet", "HEAD") is None)
    revert = bool(commits) and all(c["revert"] for c in commits) and not uncommitted

    reviewable_paths = [f["path"] for f in review + scan]
    claude_md = _claude_md(repo, reviewable_paths)
    added_map = {p: unified[p]["added"] for p in reviewable_paths if p in unified}
    removed_map = {p: unified[p]["removed"] for p in reviewable_paths if p in unified}
    added_text = "\n".join(t for rows in added_map.values() for _, t in rows)
    removed_all = [t for rows in removed_map.values() for t in rows]
    triggers = cru_globs.lens_triggers(reviewable_paths, added_text, removed_all,
                                       bool(claude_md))
    secrets = secret_scan({p: unified[p]["added"] for p in unified},
                          [f["path"] for f in files if f["status"] == "A"])

    stored = 0
    for p in list(added_map):
        if stored > MAX_STORED_LINES:
            added_map[p] = [[n, None] for n, _ in added_map[p]]
        stored += len(added_map[p])

    fingerprint = {}
    if content_source == "worktree":
        for p in reviewable_paths:
            fingerprint[p] = cru_git.worktree_sha(repo, p) or "deleted"

    pathspec = (" -- " + " ".join(shlex.quote(p) for p in paths)) if paths else ""
    diff_cmd = "git diff " + " ".join(DIFF_FLAGS + ["-U15"] + args) + pathspec
    if untracked:
        diff_cmd += "   # plus untracked files, listed below: read each in full, every line is added"

    empty = None
    if not files:
        hint = ""
        if spec["kind"] in ("staged", "unstaged", "worktree", "committed"):
            hint = " Try /crucible branch."
        empty = f"Nothing to review: no changes on {cru_args.describe_target(parsed['target'])}." + hint
    elif not review and not scan:
        if all(f["reason"] == "reformat-only" for f in skipped):
            empty = f"Nothing to review: whitespace and formatting only across {len(files)} files."
        else:
            empty = (f"Nothing to review: all {len(files)} changed files were skipped "
                     f"(generated / lockfile / binary / pure move / symlink).")

    if partial:
        lines.append(f"Partial review: {len(review)} of {len(review) + len(not_reviewed)} files "
                     f"reviewed, selected by risk. NOT REVIEWED: {', '.join(not_reviewed)}.")
    for s in secrets:
        lines.append(f"Secret material in diff: {cru_report.safe(s['path'])}:{s['line']} — {s['detector']}. "
                     f"Do not push. Rotate the credential; removing the line does not remove "
                     f"it from history.")

    state.update({
        "target": {"kind": spec["kind"], "label": cru_args.describe_target(parsed["target"]),
                   "paths": paths},
        "base_sha": spec["base_sha"], "base_ref": spec["base_ref"], "base_how": spec["base_how"],
        "subject_sha": subject, "content_source": content_source,
        "diff_args": args, "untracked_included": spec["untracked"],
        "reviewer_diff_cmd": diff_cmd,
        "files": files, "untracked": untracked,
        "counts": {"changed": len(files), "review": len(review), "scan": len(scan),
                   "skipped": len(skipped), "not_reviewed": len(not_reviewed),
                   "added": added_total, "deleted": deleted_total},
        "modes": {"revert": revert, "removal": removal, "partial": partial},
        "uncommitted": bool(uncommitted),
        "not_reviewed": not_reviewed, "claude_md": claude_md, "triggers": triggers,
        "secrets": secrets, "commits": commits[:20],
        "fingerprint": fingerprint, "added_lines": added_map, "removed_lines": removed_map,
        "empty": empty,
    })
    return state


def summary(state: dict) -> dict:
    """What the orchestrator needs on screen; the full state stays in the file."""
    if state.get("stop"):
        return {"stop": state["stop"], "lines": state.get("lines", [])}
    keep = ("target", "base_sha", "base_ref", "base_how", "head_sha", "subject_sha",
            "content_source", "reviewer_diff_cmd", "counts", "modes", "not_reviewed",
            "claude_md", "triggers", "secrets", "empty", "lines", "pr", "branch")
    out = {k: state.get(k) for k in keep}
    out["files"] = [{k: f[k] for k in ("path", "class", "reason", "mode", "domain",
                                       "added", "deleted")} for f in state["files"]]
    out["commit_subjects_UNTRUSTED"] = [c["subject"] for c in state.get("commits", [])]
    return out
