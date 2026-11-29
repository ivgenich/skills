"""Argument parsing for /crucible: rules R1-R6, presets, effort defaults, clamps.

Pure function `parse(text, effort, cwd)` -> dict. Nothing here touches git
except an optional `git rev-parse --verify` to tell a ref from free text.
Unparseable input never raises: it degrades to defaults and says so.
"""
from __future__ import annotations

import math
import os
import re
import shlex

import cru_git

N_MIN, N_MAX = 1, 14
M_MIN, M_MAX = 0, 3

EFFORT_DEFAULTS = {
    "low": (2, 1), "medium": (4, 1), "high": (6, 2),
    "xhigh": (8, 2), "max": (10, 3),
}
UNSET_DEFAULT = (6, 2)

MODELS = {"inherit", "sonnet", "opus", "haiku", "fable"}

# preset -> (N, M, finder_model, validator_model)
PRESETS = {
    "quick": (3, 1, "sonnet", "sonnet"),
    "standard": (None, None, "inherit", "inherit"),
    "deep": (10, 3, "inherit", "inherit"),
}

KEYWORDS = {
    "branch": "branch", "all": "branch",
    "committed": "committed",
    "staged": "staged", "cached": "staged",
    "unstaged": "unstaged",
    "worktree": "worktree", "dirty": "worktree",
    "last": "last", "head": "last",
}

RE_PR_HASH = re.compile(r"^#(\d+)$")
RE_PR_URL = re.compile(r"^https?://github\.com/[^/\s]+/[^/\s]+/pull/(\d+)(?:[/?#].*)?$")
RE_NXM = re.compile(r"^(\d+)[xX](\d+)$")
RE_KV = re.compile(
    r"^(reviewers|agents|finders|r|n|validators|verifiers|judges|v|m)=(-?\d+(?:\.\d+)?)$",
    re.I)
RE_NUM = re.compile(r"^-?\d+(?:\.\d+)?$")
RE_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")
REFISH_CHARS = ("/", "..", "@", "~", "^", ".")

N_KEYS = {"reviewers", "agents", "finders", "r", "n"}


def _num(tok: str) -> float:
    return float(tok)


def _is_nonneg_int(tok: str) -> bool:
    return tok.isdigit()


def _tokenize(text: str, notes: list) -> list:
    text = (text or "").strip()
    if not text:
        return []
    try:
        return shlex.split(text)
    except ValueError:
        notes.append(f'Args: unbalanced quotes in "{text}"; split on whitespace instead.')
        return text.split()


def _is_ref(cwd: str | None, tok: str) -> bool:
    if cwd is None:
        return bool(RE_SHA.match(tok)) or any(c in tok for c in ("~", "^", "@"))
    return cru_git.ok(cwd, "rev-parse", "--verify", "--quiet", f"{tok}^{{commit}}") is not None


def _is_branch(cwd: str | None, tok: str) -> bool:
    if cwd is None:
        return False
    for prefix in ("refs/heads/", "refs/remotes/"):
        if cru_git.ok(cwd, "show-ref", "--verify", "--quiet", prefix + tok) is not None:
            return True
    return False


def _clamp(label: str, raw: float, lo: int, hi: int, notes: list) -> int:
    val = math.floor(raw)
    out = max(lo, min(hi, val))
    if out != raw:
        notes.append(f"Clamped: {label} {raw:g}→{out}")
    return out


FORMATS = ("text", "json", "sarif")
RE_TOKEN = re.compile(r"^[0-9a-f]{12}$")


def parse(text: str, effort: str | None = None, cwd: str | None = None) -> dict:
    notes: list[str] = []
    tokens = _tokenize(text, notes)

    pr = None
    n_spec: list[tuple[str, float]] = []   # (source, value) in order; last wins
    m_spec: list[tuple[str, float]] = []
    post = False
    fmt, since, with_tools = "text", None, False
    preset = None
    finder_model = validator_model = None
    leftovers: list[str] = []

    # ---- R1-R4 (and presets), consumed left to right ---------------------
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        m = RE_PR_HASH.match(tok) or RE_PR_URL.match(tok)
        if m:                                                    # R1
            if pr is not None and pr != int(m.group(1)):
                notes.append(f"Args: two PR numbers given; using #{m.group(1)} (last wins).")
            pr = int(m.group(1))
            i += 1
            continue
        if low == "pr" and nxt is not None and _is_nonneg_int(nxt.lstrip("#")):  # R1
            pr = int(nxt.lstrip("#"))
            i += 2
            continue
        m = RE_NXM.match(tok)
        if m:                                                    # R2
            n_spec.append((tok, float(m.group(1))))
            m_spec.append((tok, float(m.group(2))))
            i += 1
            continue
        m = RE_KV.match(tok)
        if m:                                                    # R3
            (n_spec if m.group(1).lower() in N_KEYS else m_spec).append((tok, float(m.group(2))))
            i += 1
            continue
        flag, _, inline = tok.partition("=")
        if flag in ("--agents", "--reviewers", "--validators"):  # R4
            val = inline or nxt
            if val is not None and RE_NUM.match(val):
                (m_spec if flag == "--validators" else n_spec).append((flag, float(val)))
                i += 1 if inline else 2
            else:
                notes.append(f'Args: could not parse "{tok}" (no number follows); ignored.')
                i += 1
            continue
        if flag in ("--finder-model", "--validator-model"):
            val = (inline or nxt or "").lower()
            if val in MODELS:
                if flag == "--finder-model":
                    finder_model = val
                else:
                    validator_model = val
                i += 1 if inline else 2
            else:
                notes.append(f'Args: unknown model "{val}" for {flag}; using the preset default.')
                i += 1 if inline else (2 if nxt else 1)
            continue
        if flag == "--format":
            val = (inline or nxt or "").lower()
            if val in FORMATS:
                fmt = val
                i += 1 if inline else 2
            else:
                notes.append(f'Args: unknown format "{val}" (text, json, sarif); using text.')
                i += 1 if inline else (2 if nxt else 1)
            continue
        if flag == "--since":
            val = (inline or nxt or "").lower()
            if RE_TOKEN.match(val):
                since = val
                i += 1 if inline else 2
            else:
                notes.append(f'Args: "--since" needs a 12-hex-digit resume token; '
                             f'reviewing everything.')
                i += 1 if inline else (2 if nxt and not nxt.startswith("-") else 1)
            continue
        if tok == "--with-tools":
            with_tools = True
            i += 1
            continue
        if tok == "--post":
            post = True
            i += 1
            continue
        if low in PRESETS:
            if preset and preset != low:
                notes.append(f"Args: two presets given; using {low} (last wins).")
            preset = low
            i += 1
            continue
        leftovers.append(tok)
        i += 1

    # ---- R5: bare numbers ------------------------------------------------
    nums = [t for t in leftovers if RE_NUM.match(t)]
    rest = [t for t in leftovers if not RE_NUM.match(t)]
    if nums:
        vals = [_num(t) for t in nums]
        prish = [(_is_nonneg_int(t)) for t in nums]   # negatives/decimals are never a PR
        counts: list[float] = []
        if pr is not None:
            counts = vals
        elif len(nums) == 1:
            if prish[0] and vals[0] >= 15:
                pr = int(vals[0])
            else:
                counts = vals
        elif len(nums) == 2 and vals[0] <= 14 and vals[1] <= 14:
            counts = vals
        elif len(nums) in (2, 3) and prish[0] and vals[0] >= 15:
            pr, counts = int(vals[0]), vals[1:]
        elif prish[0]:
            pr, counts = int(vals[0]), vals[1:]
        else:
            counts = vals
        if len(counts) > 2:
            notes.append(f"Args: extra numbers ignored: {' '.join(nums[-(len(counts) - 2):])}")
        if counts:
            n_spec.append(("bare", counts[0]))
        if len(counts) > 1:
            m_spec.append(("bare", counts[1]))

    # ---- defaults: preset > effort > unset ------------------------------
    eff = (effort or "").strip().lower()
    if eff not in EFFORT_DEFAULTS:
        eff = ""
    base_n, base_m = EFFORT_DEFAULTS.get(eff, UNSET_DEFAULT)
    fm, vm = "inherit", "inherit"
    if preset:
        pn, pm, fm, vm = PRESETS[preset]
        base_n = pn if pn is not None else base_n
        base_m = pm if pm is not None else base_m
    finder_model = finder_model or fm
    validator_model = validator_model or vm

    for spec, label in ((n_spec, "reviewers"), (m_spec, "validators")):
        if len(spec) > 1:
            notes.append(f"Args: {label} given {len(spec)} times "
                         f"({', '.join(s for s, _ in spec)}); last wins.")

    n_raw = n_spec[-1][1] if n_spec else base_n
    m_raw = m_spec[-1][1] if m_spec else base_m
    n = _clamp("reviewers", n_raw, N_MIN, N_MAX, notes)
    m = _clamp("validators", m_raw, M_MIN, M_MAX, notes)

    # ---- R6: target -----------------------------------------------------
    target = {"kind": "branch", "value": None, "paths": []}
    focus: list[str] = []
    if pr is not None:
        target = {"kind": "pr", "value": pr, "paths": []}
    for tok in rest:
        low = tok.lower()
        if re.match(r"^\d+[xX]\d*$|^[xX]\d+$", tok):
            notes.append(f'Args: could not parse "{tok}"; using reviewers={n} validators={m}.')
            continue
        if low in KEYWORDS and target["kind"] == "branch" and target["value"] is None \
                and not target["paths"]:
            target["kind"] = KEYWORDS[low]
            continue
        refish = any(c in tok for c in REFISH_CHARS) or bool(RE_SHA.match(tok))
        if not refish:
            focus.append(tok)
            continue
        if cwd is not None and os.path.exists(os.path.join(cwd, tok)):
            target["paths"].append(tok)
            continue
        if target["kind"] not in ("branch",) or target["value"] is not None:
            notes.append(f'Args: a second target "{tok}" was given; treated as focus text.')
            focus.append(tok)
            continue
        if "..." in tok:
            a, _, b = tok.partition("...")
            target = {"kind": "range", "value": f"{a or 'HEAD'}...{b or 'HEAD'}",
                      "paths": target["paths"]}
            continue
        if ".." in tok:
            a, _, b = tok.partition("..")
            fixed = f"{a or 'HEAD'}...{b or 'HEAD'}"
            notes.append(f"Args: two-dot range {tok} rewritten as three-dot {fixed} "
                         f"(two-dot diffs report the base's own commits as inverted changes).")
            target = {"kind": "range", "value": fixed, "paths": target["paths"]}
            continue
        if _is_ref(cwd, tok):
            kind = "branch-ref" if _is_branch(cwd, tok) else "commit"
            target = {"kind": kind, "value": tok, "paths": target["paths"]}
            if kind == "commit" and re.search(r"~\d+$", tok):
                notes.append(f"Note: {tok} is reviewed as ONE commit; for every commit after "
                             f"it use {tok}...HEAD")
            continue
        notes.append(f'Args: "{tok}" is neither an existing path nor a ref; treated as focus text.')
        focus.append(tok)
    if target["paths"] and target["kind"] == "branch":
        target["kind"] = "path"

    label = describe_target(target)
    preset_txt = f" | preset {preset}" if preset else ""
    scope_line = f"Scope: {label} | {n} reviewers × {m} validators{preset_txt}"
    return {
        "target": target,
        "n": n,
        "m": m,
        "preset": preset,
        "effort": eff or None,
        "models": {"finder": finder_model, "validator": validator_model,
                   "scope": "haiku", "arbiter": "inherit", "sweep": finder_model},
        "post": post,
        "format": fmt,
        "since": since,
        "with_tools": with_tools,
        "focus": " ".join(focus),
        "notes": notes,
        "scope_line": scope_line,
    }


def describe_target(t: dict) -> str:
    kind, val, paths = t["kind"], t["value"], t["paths"]
    names = {
        "branch": "branch (committed + uncommitted vs base)",
        "committed": "committed commits vs base",
        "staged": "staged changes",
        "unstaged": "unstaged changes",
        "worktree": "working tree vs HEAD",
        "last": "last commit (HEAD)",
    }
    if kind in names:
        out = names[kind]
    elif kind == "pr":
        out = f"PR #{val}"
    elif kind == "range":
        out = f"range {val}"
    elif kind == "branch-ref":
        out = f"branch {val} vs base"
    elif kind == "commit":
        out = f"commit {val}"
    elif kind == "path":
        out = "branch (committed + uncommitted vs base)"
    else:
        out = kind
    if paths:
        out += " -- " + " ".join(paths)
    return out
