"""Incremental re-review: resume tokens and `--since <token>`.

Design (see docs/DESIGN.md, "Incremental re-review"): at finalize the scope fingerprint is
hashed into a short token, and a resume file named after it is written to a per-user 0700
directory under the system temp directory (never the repository). The file holds, per
reviewed path, the content hash and
the reviewed text itself, plus the findings that were reported. Storing the text is what
makes "only the hunks changed since then" computable for uncommitted work, whose earlier
bytes exist nowhere in git. `--since <token>` loads that file, skips paths whose hash is
unchanged, narrows changed paths to the line ranges that differ, and classifies every
prior finding as still-present or fixed by re-anchoring its evidence.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import stat
import tempfile
import time

import cru_findings
import cru_git

PREFIX = "crucible-resume-"
MAX_STORED_BYTES = 4_000_000
TOKEN_RE = re.compile(r"^[0-9a-f]{12}$")
KEEP_FIELDS = ("id", "path", "line", "severity", "category", "verdict", "evidence",
               "removed", "symbol", "mechanism")


class PrivateDirError(OSError):
    """The per-user directory exists but is not safe to use."""


def private_dir() -> str:
    """`<temp dir>/crucible-<uid>`, created mode 0700: where state and resume files live.

    A resume file decides which files a review skips, so on a shared temp directory
    (Linux /tmp, a persistent CI runner) another user must not be able to plant one, or
    pre-create the directory. An existing directory is used only when it is a real
    directory (not a symlink) owned by this user; group or other bits on it are removed.
    Anything else raises PrivateDirError, and the caller degrades (no state, no token).
    """
    uid = os.getuid() if hasattr(os, "getuid") else None
    path = os.path.join(tempfile.gettempdir(), "crucible" if uid is None else f"crucible-{uid}")
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise PrivateDirError(f"{path} is not a directory; set TMPDIR to a directory only "
                              f"you can write")
    if uid is not None:
        if st.st_uid != uid:
            raise PrivateDirError(f"{path} belongs to uid {st.st_uid}, not to you; set TMPDIR "
                                  f"to a directory only you can write")
        if st.st_mode & 0o077:
            os.chmod(path, 0o700)
    return path


def _dir() -> str:
    return private_dir()


def path_for(token: str) -> str | None:
    if not TOKEN_RE.match(token or ""):
        return None
    return os.path.join(_dir(), f"{PREFIX}{token}.json")


def read_private(path: str) -> str | None:
    """Text of `path` only if it is a regular file (not a symlink) owned by this user with
    no group or other permission bits, as `write_private` leaves it; otherwise None."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        if hasattr(os, "getuid") and (st.st_uid != os.getuid() or st.st_mode & 0o077):
            return None
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            fd = -1
            return fh.read()
    except (OSError, ValueError):
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def current_files(state: dict) -> dict:
    """{path: (hash, text)} for every reviewable path, from the reviewed content source."""
    repo, source = state["repo"], state.get("content_source", "worktree")
    out = {}
    for f in state.get("files", []):
        if f["class"] not in ("REVIEW", "SCAN") or f.get("binary"):
            continue
        text = cru_git.read_text(repo, f["path"], source)
        if text is None:
            out[f["path"]] = ("deleted", None)
        else:
            out[f["path"]] = (cru_git.blob_sha(text.encode("utf-8", "surrogateescape")), text)
    return out


def token_for(state: dict, files: dict) -> str:
    h = hashlib.sha1()
    h.update(json.dumps({"repo": state["repo"], "base": state.get("base_sha"),
                         "target": state.get("target", {}).get("kind"),
                         "files": sorted((p, v[0]) for p, v in files.items())},
                        sort_keys=True).encode())
    return h.hexdigest()[:12]


def save(state: dict, findings: list, carry: dict | None = None,
         prior: list | None = None) -> str:
    """Write the resume file; -> token.

    With --since, `carry` is the previous resume file: paths skipped as unchanged are
    carried forward with their stored content, and so are earlier findings still present
    and not re-reported, so a chain T1 -> T2 -> T3 never forgets a file or a finding.
    """
    files = current_files(state)
    stored, budget = {}, MAX_STORED_BYTES
    for p, (sha, text) in sorted(files.items()):
        keep = text if text is not None and len(text) <= budget else None
        if keep is not None:
            budget -= len(keep)
        stored[p] = {"hash": sha, "content": keep}
    findings = list(findings)
    if carry:
        unchanged = {f["path"] for f in state.get("files", [])
                     if f.get("reason", "").startswith("unchanged since")}
        for p, entry in (carry.get("files") or {}).items():
            if p in unchanged and p not in stored:
                stored[p] = entry
                files[p] = (entry.get("hash"), entry.get("content"))
        for f in prior or []:
            if f.get("status") == "still-present" and not f.get("reported_again"):
                findings.append({**f, "line": f.get("line_now") or f.get("line")})
    token = token_for(state, files)
    doc = {"version": 1, "token": token, "created": int(time.time()), "repo": state["repo"],
           "target": state.get("target"), "base_sha": state.get("base_sha"),
           "head_sha": state.get("head_sha"), "subject_sha": state.get("subject_sha"),
           "files": stored,
           "findings": [{k: f.get(k) for k in KEEP_FIELDS} for f in findings]}
    write_private(path_for(token), doc)
    return token


def write_private(path: str, doc) -> None:
    """Atomic JSON write, mode 0600: these files hold source text and added lines, and
    the temp directory is shared on Linux. mkstemp gives a unique 0600 file, so a
    pre-planted symlink at a predictable name cannot redirect the write."""
    fd, tmp = tempfile.mkstemp(prefix=".crucible-", suffix=".tmp",
                               dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load(token: str) -> dict | None:
    """The resume document, or None when missing, unreadable, corrupt, mis-shaped, or not
    a private file of this user (a planted file would make the review skip everything):
    a bad token file degrades to "token not found", never a traceback."""
    try:
        path = path_for(token)
    except OSError:
        return None
    text = read_private(path) if path else None
    if text is None:
        return None
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    if not isinstance(doc, dict) or doc.get("token") != token or \
            not isinstance(doc.get("files"), dict) or \
            not isinstance(doc.get("findings"), list) or \
            not all(isinstance(v, dict) for v in doc["files"].values()) or \
            not all(isinstance(f, dict) and isinstance(f.get("path"), str)
                    for f in doc["findings"]):
        return None
    return doc


def changed_ranges(old: str, new: str) -> list:
    """Line ranges [start, end] (1-based, inclusive) of `new` that differ from `old`.

    A pure deletion is marked on the surviving line just below it (or above, at EOF),
    so a removed guard still gets looked at.
    """
    a, b = old.split("\n"), new.split("\n")
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            out.append([j1 + 1, j2])
        elif tag == "delete":
            line = min(j1 + 1, len(b)) or 1
            out.append([line, line])
    return out


def apply_since(state: dict, resume: dict) -> list:
    """Narrow a fresh scope to what changed since the resume token. -> header lines."""
    token = resume["token"]
    files = current_files(state)
    ranges, skipped = {}, 0
    for f in state.get("files", []):
        if f["class"] not in ("REVIEW", "SCAN") or f["path"] not in files:
            continue
        old = resume.get("files", {}).get(f["path"])
        sha, text = files[f["path"]]
        if old and old.get("hash") == sha:
            f["class"], f["reason"] = "SKIP", f"unchanged since {token}"
            skipped += 1
        elif old and old.get("content") is not None and text is not None:
            ranges[f["path"]] = changed_ranges(old["content"], text)
    review = [f for f in state["files"] if f["class"] == "REVIEW"]
    scan = [f for f in state["files"] if f["class"] == "SCAN"]
    state["counts"]["review"] = len(review)
    state["counts"]["scan"] = len(scan)
    state["counts"]["skipped"] = sum(1 for f in state["files"] if f["class"] == "SKIP")
    state["since"] = {"token": token, "ranges": ranges}
    for p in list(state.get("fingerprint", {})):
        if p not in {f["path"] for f in review + scan}:
            del state["fingerprint"][p]
    if not review and not scan and not state.get("empty"):
        state["empty"] = f"Nothing to review: no changes since {token}."
    return [f"Note: incremental review since {token} — {len(review) + len(scan)} file(s) "
            f"changed, {skipped} unchanged and skipped."]


def prior_status(state: dict, resume: dict, new_findings: list) -> list:
    """Classify each prior finding as still-present or fixed, by re-anchoring it."""
    repo, source = state["repo"], state.get("content_source", "worktree")
    out = []
    for f in resume.get("findings", []):
        text = cru_git.read_text(repo, f["path"], source)
        line, status = None, "fixed"
        if text is not None and f.get("evidence"):
            line, _, _ = cru_findings.find_line(text, f["evidence"], (), f.get("line"))
            if line is not None:
                status = "still-present"
        again = any(n["path"] == f["path"] and
                    (n.get("evidence") or "").strip() == (f.get("evidence") or "").strip()
                    for n in new_findings)
        out.append({**f, "status": status, "line_now": line, "reported_again": again})
    return out


def prior_lines(prior: list, token: str) -> list:
    lines = []
    for p in prior:
        where = f"{p['path']}:{p['line_now'] or p['line']}"
        lines.append(f"Prior ({token}): {p['status']}  {p.get('severity')}  {p.get('category')}  "
                     f"{where}")
    return lines
