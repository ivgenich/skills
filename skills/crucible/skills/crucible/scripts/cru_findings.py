"""Findings pipeline: path canonicalization, evidence anchoring, dedup and
grouping, the validator vote tally, scope re-verification, ranking and caps.

Every function is deterministic. Judgement (is this hit a real reader? do these
two claims contradict?) stays with the orchestrator; these functions only
compute what can be computed.
"""
from __future__ import annotations

import math
import os
import subprocess

import cru_git
import cru_scope

SEV_RANK = {"S0": 0, "S1": 1, "S2": 2, "S3": 3}
VERDICT_RANK = {"CONFIRMED": 0, "PLAUSIBLE": 1, None: 2}
RENDER_CAP = 7
RENDER_CAP_UNVALIDATED = 5
DEDUP_WINDOW = 5
APOS = "\u2019"   # ’ : how data passed on a single-quoted command line spells '


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------

def canonical_path(raw: str, scope_paths, repo: str | None = None) -> str | None:
    """Map an agent-supplied path onto the scope file list.

    Agents return absolute, relative, `./`-prefixed and backslash forms of one
    file. Exact match first, then the scope path sharing the longest run of
    trailing path components (unique winner only). A path outside the scope
    that exists in the repo as a regular file, reached without a symlink, is
    returned as-is (an agent read it unprompted). A `..` component is refused
    outright: it names something outside the repository, or a path the agent
    did not take from the scope list.
    """
    if not raw:
        return None
    p = raw.strip().replace("\\", "/")
    if repo:
        for root in {repo.rstrip("/") + "/", os.path.realpath(repo).rstrip("/") + "/"}:
            if p.startswith(root):
                p = p[len(root):]
                break
    while p.startswith("./"):
        p = p[2:]
    if ".." in p.split("/"):
        return None
    scope = list(scope_paths)
    if p in scope:
        return p
    parts = [x for x in p.split("/") if x]
    best, best_len, tie = None, 0, False
    for s in scope:
        sp = s.split("/")
        k = 0
        while k < min(len(sp), len(parts)) and sp[-1 - k] == parts[-1 - k]:
            k += 1
        if k > best_len:
            best, best_len, tie = s, k, False
        elif k == best_len and k > 0:
            tie = True
    if best and not tie:
        return best
    rel = p.lstrip("/")
    full = cru_git.safe_worktree_path(repo, rel) if repo else None
    if full and os.path.isfile(full):
        return rel
    return None


# --------------------------------------------------------------------------
# anchoring
# --------------------------------------------------------------------------

def find_line(content: str, evidence: str, added_lines=(), hint: int | None = None):
    """-> (line, status, all_matches). status: ok | ambiguous | pre-change | no-match.

    Whole-line match ignoring surrounding whitespace (A5: a substring grep on a
    common line is ambiguous). Ties break toward lines this diff added, then
    toward the finder's own line hint, then the first match.
    """
    ev = (evidence or "").strip()
    if not ev:
        return None, "no-match", []
    lines = content.split("\n")
    stripped = [ln.strip() for ln in lines]

    def hits(text):
        return [i + 1 for i, s in enumerate(stripped) if s == text]

    matches = hits(ev)
    if not matches and APOS in ev:          # typographic apostrophe from the CLI channel
        ev = ev.replace(APOS, "'")
        matches = hits(ev)
    if not matches and ev.startswith("+"):
        matches = hits(ev[1:].strip())
    if not matches:
        return None, ("pre-change" if ev.startswith("-") else "no-match"), []
    if len(matches) == 1:
        return matches[0], "ok", matches
    added = set(added_lines)
    pool = [m for m in matches if m in added] or matches
    if hint:
        pool = sorted(pool, key=lambda m: (abs(m - hint), m))
    return pool[0], ("ok" if len(pool) == 1 else "ambiguous"), matches


def anchor(state: dict, candidates: list) -> tuple[list, list]:
    """Re-derive every candidate's line from its evidence. -> (kept, dropped)."""
    repo = state["repo"]
    source = state.get("content_source", "worktree")
    scope_paths = [f["path"] for f in state["files"]]
    by_path = {f["path"]: f for f in state["files"]}
    kept, dropped = [], []
    cache: dict[str, str | None] = {}
    for c in candidates:
        path = canonical_path(c.get("path", ""), scope_paths, repo)
        if path is None:
            dropped.append({**c, "drop": "path not found"})
            continue
        f = by_path.get(path)
        removed = (c.get("removed") or "").strip()
        if removed:  # A2: a deleted guard is anchored on its surviving neighbour
            base_path = f["old_path"] if f else path
            base_txt = cru_git.read_text(repo, base_path, state.get("base_sha") or "HEAD") or ""
            base_lines = {ln.strip() for ln in base_txt.split("\n")}
            if removed not in base_lines and removed.replace(APOS, "'") not in base_lines:
                dropped.append({**c, "path": path, "drop": "removed line not on base"})
                continue
            if f and f["status"] == "D":
                kept.append({**c, "path": path, "line": 0, "anchor": "deleted-file"})
                continue
        if source == "worktree" and cru_git.safe_worktree_path(repo, path) is None:
            dropped.append({**c, "path": path,
                            "drop": "symlink or outside the repository (not followed)"})
            continue
        if path not in cache:
            cache[path] = cru_git.read_text(repo, path, source)
        content = cache[path]
        if content is None:
            dropped.append({**c, "path": path, "drop": "file unreadable"})
            continue
        added = [n for n, _ in state.get("added_lines", {}).get(path, [])]
        hint = c.get("line") if isinstance(c.get("line"), int) else None
        line, status, matches = find_line(content, c.get("evidence", ""), added, hint)
        if line is None:
            dropped.append({**c, "path": path, "drop": status})
            continue
        out = {**c, "path": path, "line": line, "anchor": status,
               "in_scope": path in by_path}
        if status == "ambiguous":
            out["other_lines"] = [m for m in matches if m != line]
        kept.append(out)
    return kept, dropped


# --------------------------------------------------------------------------
# dedup and grouping
# --------------------------------------------------------------------------

def _sev(c) -> int:
    return SEV_RANK.get(str(c.get("severity", "S2")).upper(), 2)


def dedup(cands: list) -> list:
    """Merge one root cause reported by several finders.

    Same path AND either the same deleted line (`removed`), or the same line with
    the same evidence, or the same category AND (same line, or same non-empty
    symbol within DEDUP_WINDOW lines). Two different bugs a few lines apart have different
    categories or symbols and stay separate (A5). Merged at the higher severity.
    """
    parent = list(range(len(cands)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(cands)):
        for j in range(i + 1, len(cands)):
            a, b = cands[i], cands[j]
            if a["path"] != b["path"]:
                continue
            rem_a = (a.get("removed") or "").strip()
            if rem_a and rem_a == (b.get("removed") or "").strip():
                parent[find(i)] = find(j)   # one deleted line is one root cause,
                continue                    # whatever slug each finder chose
            ev_a = " ".join((a.get("evidence") or "").split())
            if a["line"] == b["line"] and ev_a and \
                    ev_a == " ".join((b.get("evidence") or "").split()):
                parent[find(i)] = find(j)   # same line, same quote: one defect, two slugs
                continue
            if (a.get("category") or "").lower() != (b.get("category") or "").lower():
                continue
            same_line = a["line"] == b["line"]
            sym_a = (a.get("symbol") or "").strip()
            near_sym = sym_a and sym_a == (b.get("symbol") or "").strip() and \
                abs(a["line"] - b["line"]) <= DEDUP_WINDOW
            if same_line or near_sym:
                parent[find(i)] = find(j)
    clusters: dict[int, list] = {}
    for i in range(len(cands)):
        clusters.setdefault(find(i), []).append(cands[i])
    merged = []
    for members in clusters.values():
        lead = min(members, key=lambda c: (_sev(c), c["line"]))
        out = dict(lead)
        out["sources"] = len(members)
        out["lenses"] = sorted({m.get("lens", "?") for m in members})
        cats = []
        for m in sorted(members, key=lambda c: _sev(c)):
            c = m.get("category")
            if c and c not in cats:
                cats.append(c)
        out["categories"] = cats
        out["also_claimed"] = [f"{m.get('category')}: {m.get('mechanism')}" for m in members
                               if m is not lead and m.get("mechanism")
                               and m.get("mechanism") != lead.get("mechanism")]
        absence = [m for m in members if m.get("absence_term")]
        if absence and not out.get("absence_term"):
            out["absence_term"] = absence[0]["absence_term"]
            out["absence_hits"] = absence[0].get("absence_hits", [])
        merged.append(out)
    merged.sort(key=lambda c: (c["path"], c["line"], _sev(c)))
    for k, c in enumerate(merged):
        c["id"] = f"F{k + 1}"
    return merged


def group(findings: list, max_groups: int) -> tuple[list, list]:
    """(path, line) groups for validation, trimmed to the agent budget.

    When the budget binds, whole locations are dropped (lowest severity, then
    fewest independent sources) and M is never reduced. -> (groups, dropped).
    """
    by_loc: dict[tuple, list] = {}
    for f in findings:
        by_loc.setdefault((f["path"], f["line"]), []).append(f)
    groups = []
    for (path, line), members in by_loc.items():
        groups.append({"path": path, "line": line, "evidence": members[0].get("evidence", ""),
                       "finding_ids": [m["id"] for m in members],
                       "severity": min(_sev(m) for m in members),
                       "sources": sum(m.get("sources", 1) for m in members)})
    groups.sort(key=lambda g: (g["severity"], -g["sources"], g["path"], g["line"]))
    for k, g in enumerate(groups):
        g["id"] = f"G{k + 1}"
    return groups[:max_groups], groups[max_groups:]


# --------------------------------------------------------------------------
# validator tally
# --------------------------------------------------------------------------

def quoted_line_exists(repo: str, text: str, source: str = "worktree") -> bool:
    text = (text or "").strip()
    if not text:
        return False
    if APOS in text and quoted_line_exists(repo, text.replace(APOS, "'"), source):
        return True
    cmd = ["git", "-c", "core.quotepath=off", "grep", "-F", "-q", "-e", text]
    cmd += ["--untracked", "--no-exclude-standard"] if source == "worktree" else [source]
    try:
        proc = subprocess.run(cmd, cwd=repo, capture_output=True, timeout=30,
                              env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except subprocess.TimeoutExpired:
        return True       # cannot check in time: do not penalise the validator
    return proc.returncode == 0


def normalize_vote(v: dict, repo: str, source: str, added_texts: set) -> tuple[str, str]:
    """Apply the refutation rules. -> (verdict, note)."""
    verdict = (v.get("verdict") or "").strip().lower().replace("_", "-")
    if verdict.startswith("refut"):
        if not (v.get("quoted_line") or "").strip():
            return "cannot-refute", "refute without a quoted line"
        if v.get("unchanged_on_base") is True and v.get("diff_articulates_a_rule_about_it") is True:
            return "cannot-refute", "refuted as pre-existing although an added line states the rule"
        if not quoted_line_exists(repo, v["quoted_line"], source):
            return "cannot-refute", "quoted line not found in the repository"
        return "refuted", ""
    if verdict.startswith("unverif"):
        return "unverifiable", ""
    return "cannot-refute", ""


def tally(findings: list, votes: dict, m: int, repo: str, source: str,
          added_texts: set = frozenset()) -> list:
    """votes: {finding_id: [validator verdict dicts]}. Annotates and returns findings.

    Kill when refuted >= ceil(M/2). Otherwise CONFIRMED when cannot-refute >=
    ceil(M/2); else NEEDS-HUMAN when unverifiable votes outnumber cannot-refute;
    else PLAUSIBLE. Missing votes count as nothing (A8: every split is routed).
    """
    out = []
    need = math.ceil(m / 2) if m else 0
    for f in findings:
        f = dict(f)
        if m == 0:
            f["verdict"] = None
            f["status"] = "unvalidated"
            out.append(f)
            continue
        raw = votes.get(f["id"])
        if not raw:              # group missing from the payload, or every validator failed
            f["verdict"] = None
            f["status"] = "dropped-unvalidated"
            f["unvalidated_reason"] = ("no validator output for this location" if raw is None
                                       else "every validator failed to return")
            out.append(f)
            continue
        counts = {"refuted": 0, "cannot-refute": 0, "unverifiable": 0}
        notes, settled = [], []
        for v in raw:
            verdict, note = normalize_vote(v, repo, source, added_texts)
            counts[verdict] += 1
            if note:
                notes.append(note)
            if verdict == "unverifiable" and v.get("settled_by"):
                settled.append(v["settled_by"])
        r, c, u = counts["refuted"], counts["cannot-refute"], counts["unverifiable"]
        f["tally"] = f"({m}-vote: {c} cannot-refute / {r} refuted" + \
            (f" / {u} unverifiable)" if u else ")")
        f["vote_notes"] = notes
        if len(raw) < m:
            f["vote_notes"].append(f"{m - len(raw)} validator(s) did not return")
        if r >= need:
            f["status"], f["verdict"] = "killed", None
        elif c >= need:
            f["status"], f["verdict"] = "report", "CONFIRMED"
        elif u > c:
            f["status"], f["verdict"] = "needs-human", None
            f["settled_by"] = settled[0] if settled else ""
            if _sev(f) < 2:
                f["severity"] = "S2"
        else:
            f["status"], f["verdict"] = "report", "PLAUSIBLE"
        out.append(f)
    return out


# --------------------------------------------------------------------------
# scope re-verification (report time)
# --------------------------------------------------------------------------

def current_file_set(state: dict) -> set:
    """The target's file set now, with HEAD and base pinned to the frozen shas.

    A9: if the author commits mid-review, `git diff HEAD` changes meaning; pinning
    the frozen shas keeps the comparison about the same subject.
    """
    repo, kind = state["repo"], state["target"]["kind"]
    paths = state["target"].get("paths") or []
    frozen_head = state["head_sha"]
    args = list(state["diff_args"])
    if kind == "worktree" and frozen_head:
        args = [frozen_head]
    elif kind == "staged" and frozen_head:
        args = ["--cached", frozen_head]
    out = {p for _, _, p in cru_scope.parse_name_status(
        cru_scope._git_diff(repo, "--name-status", "-z", args=args, paths=paths))}
    if state.get("untracked_included"):
        out |= set(cru_scope._untracked(repo, paths))
    return out


def absence_hits(repo: str, term: str) -> list:
    if not term:
        return []
    cmd = ["git", "-c", "core.quotepath=off", "grep", "-n", "-F", "-I", "--untracked",
           "-e", term]
    try:
        proc = subprocess.run(cmd, cwd=repo, capture_output=True, timeout=60,
                              env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except subprocess.TimeoutExpired:
        return []
    hits = []
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        parts = line.split(":", 2)
        if len(parts) >= 2:
            hits.append(f"{parts[0]}:{parts[1]}")
    return hits


def verify(state: dict, findings: list) -> dict:
    repo = state["repo"]
    lines, stale, keep = [], [], []
    result = {"head_moved": False, "changed": [], "appeared": [], "vanished": [],
              "absence_review": []}
    if state.get("content_source") != "worktree":
        # the subject is an immutable commit: nothing can go stale
        result["findings"] = findings
        result["lines"] = []
        return result
    head_now = cru_git.ok(repo, "rev-parse", "--verify", "--quiet", "HEAD")
    if head_now != state["head_sha"]:
        result["head_moved"] = True
        lines.append(f"Note: HEAD moved {str(state['head_sha'])[:7]}→{str(head_now)[:7]} during "
                     f"the review; re-verified findings against the working tree.")
    fp = state["fingerprint"]
    for path, sha in fp.items():
        now = cru_git.worktree_sha(repo, path)
        if now is None and sha != "deleted":
            result["vanished"].append(path)
        elif now is not None and now != sha:
            result["changed"].append(path)
    try:
        now_set = current_file_set(state)
    except cru_git.GitError:
        now_set = set()
    in_scope_all = {f["path"] for f in state["files"]}
    result["appeared"] = sorted(p for p in now_set - in_scope_all
                                if os.path.exists(os.path.join(repo, p)))
    changed = set(result["changed"])
    vanished = set(result["vanished"])
    anchored_outside = set()
    for f in findings:
        path = f["path"]
        if path in vanished:
            stale.append(f)
            continue
        if path in changed or not f.get("in_scope", True):
            content = cru_git.read_text(repo, path) or ""
            added = [n for n, _ in state.get("added_lines", {}).get(path, [])]
            line, status, _ = find_line(content, f.get("evidence", ""), added, f.get("line"))
            if line is None:
                stale.append(f)
                continue
            f = {**f, "line": line}
            if not f.get("in_scope", True):
                anchored_outside.add(path)
        if f.get("absence_term"):
            now_hits = absence_hits(repo, f["absence_term"])
            recorded = set(f.get("absence_hits") or [])
            own = f"{path}:{f['line']}"
            new = [h for h in now_hits if h not in recorded and h != own]
            if new:
                result["absence_review"].append({"id": f.get("id"), "new_hits": new})
        keep.append(f)
    if stale:
        paths = sorted({f["path"] for f in stale})
        lines.append(f"Stale: {len(stale)} findings dropped — {', '.join(paths)} changed during "
                     f"the review.")
    for p in sorted(set(result["appeared"]) | anchored_outside):
        if p in anchored_outside:
            lines.append(f"NOT REVIEWED: {p} — outside the frozen scope; reviewed only by the "
                         f"agent that read it unprompted")
        else:
            lines.append(f"NOT REVIEWED: {p} — appeared during the review")
    for p in sorted(vanished):
        lines.append(f"NOT REVIEWED: {p} — vanished during the review")
    result["findings"] = keep
    result["stale"] = [f.get("id") for f in stale]
    result["lines"] = lines
    return result


# --------------------------------------------------------------------------
# ranking and caps
# --------------------------------------------------------------------------

def rank(findings: list, m: int) -> dict:
    """Order and cap what gets rendered. -> {shown, needs_human, suppressed}."""
    report = [f for f in findings if f.get("status") in ("report", "unvalidated")]
    human = [f for f in findings if f.get("status") == "needs-human"]
    report.sort(key=lambda f: (_sev(f), VERDICT_RANK.get(f.get("verdict"), 2),
                               -f.get("sources", 1), f["path"], f["line"]))
    has_s0 = any(_sev(f) == 0 for f in report)
    has_s01 = any(_sev(f) <= 1 for f in report)
    s3_cap = 0 if has_s0 else 3
    s2_cap = 2 if has_s01 else 10 ** 6
    if has_s01:
        s3_cap = 0
    shown, suppressed, s2, s3 = [], 0, 0, 0
    cap = RENDER_CAP if m else RENDER_CAP_UNVALIDATED
    for f in report:
        sev = _sev(f)
        if sev == 2:
            if s2 >= s2_cap:
                suppressed += 1
                continue
            s2 += 1
        if sev == 3:
            if s3 >= s3_cap:
                suppressed += 1
                continue
            s3 += 1
        if len(shown) >= cap:
            suppressed += 1
            continue
        shown.append(f)
    human.sort(key=lambda f: (_sev(f), f["path"], f["line"]))
    return {"shown": shown, "needs_human": human, "suppressed": suppressed}
