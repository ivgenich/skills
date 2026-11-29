"""Stage planning: effective agent count, lens assignment, agent budget, and a
rough input-token estimate shown before fan-out. Pure functions over the
scope state; no git, no agents.
"""
from __future__ import annotations

import math
import os
import re

AGENT_CAP = 40
FLOOR = ("L0", "L1", "L2")
RANK = ["L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8", "L9", "L10", "L11", "L12", "L13", "L14"]
LENS_NAMES = {
    "L0": "absence", "L1": "correctness", "L2": "failure-paths", "L3": "security",
    "L4": "test-quality", "L5": "data-persistence", "L6": "contract-compat",
    "L7": "concurrency", "L8": "resource-lifecycle", "L9": "repo-context",
    "L10": "archaeology", "L11": "performance", "L12": "observability",
    "L13": "supply-chain-config", "L14": "docs-truth",
}
SCOPE_AGENT_FILES = 10      # above this many changed files a cheap agent builds the scope summary
SWEEP_MIN_N = 8
SWEEP_GROUPS = 2            # sweep candidates validated out of a reserved slice
ARBITER_RESERVE = 1
CHARS_PER_TOKEN = 4         # stated heuristic, not a measurement


def effective_n(n: int, reviewable: int) -> int:
    if reviewable <= 0:
        return 0
    return min(n, max(3, reviewable))


def finder_cap(n_eff: int) -> int:
    return max(4, min(10, math.ceil(40 / max(1, n_eff))))


def assign_lenses(n_eff: int, triggers: dict) -> tuple[list[list[str]], list[str]]:
    """-> (per-agent lens lists, `Lens:` log lines)."""
    if n_eff <= 0:
        return [], []
    if n_eff == 1:
        return [["L0", "L1", "L2"]], []
    if n_eff == 2:
        return [["L0"], ["L1", "L2"]], []
    if n_eff == 3:
        return [["L0"], ["L1"], ["L2"]], []
    if n_eff >= 14:
        return [["L0", "L1"]] + [[lens] for lens in RANK[1:]], []
    assigned = ["L0"] + RANK[: n_eff - 1]
    log = []
    budget = n_eff // 2
    for lens in RANK:
        if budget == 0:
            break
        if lens in triggers and lens not in assigned:
            victims = [x for x in reversed(assigned) if x not in FLOOR and x not in triggers]
            if not victims:
                break
            victim = victims[0]
            assigned[assigned.index(victim)] = lens
            budget -= 1
            log.append(f"Lens: promoted {lens} {LENS_NAMES[lens]} ({triggers[lens]}), "
                       f"dropped {victim} {LENS_NAMES[victim]}")
    order = {lens: i for i, lens in enumerate(["L0"] + RANK)}
    return [[lens] for lens in sorted(assigned, key=order.get)], log


def max_groups(n_eff: int, m: int, scope_agent: int) -> tuple[int, int, int]:
    """-> (groups validatable in the main pass, sweep agents, reserved agents)."""
    sweep = 1 if n_eff >= SWEEP_MIN_N else 0
    reserve = ARBITER_RESERVE + sweep * SWEEP_GROUPS * m
    fixed = scope_agent + n_eff + sweep + reserve
    if m == 0:
        return 10 ** 6, sweep, reserve
    return max(0, (AGENT_CAP - fixed) // m), sweep, reserve


def _template_chars(refs_dir: str) -> dict:
    """Measure the prompt templates the agents will actually receive."""
    out = {"finder": 6000, "validator": 7000, "lens": 2500}
    try:
        with open(os.path.join(refs_dir, "agent-prompts.md"), encoding="utf-8") as fh:
            prompts = fh.read()
        blocks = dict(re.findall(r"^## (\w+)\n.*?```\n(.*?)```", prompts, re.S | re.M))
        common = len(blocks.get("READ_ONLY_CLAUSE", "")) + len(blocks.get("UNTRUSTED_CLAUSE", ""))
        out["finder"] = common + len(blocks.get("FINDER_PROMPT", ""))
        out["validator"] = common + len(blocks.get("GROUP_VERIFIER_PROMPT", ""))
        with open(os.path.join(refs_dir, "lenses.md"), encoding="utf-8") as fh:
            lenses = fh.read()
        quoted = re.findall(r"(?:^> .*\n)+", lenses, re.M)
        if quoted:
            out["lens"] = sum(len(q) for q in quoted) // len(quoted)
    except OSError:
        pass
    return out


def plan(state: dict, refs_dir: str) -> dict:
    parsed = state["parsed"]
    n, m = parsed["n"], parsed["m"]
    counts = state["counts"]
    # SCAN files (manifests, notebooks) are reviewed too: a change touching only
    # package.json must not launch zero agents and then report "No findings".
    reviewable = counts["review"] + counts.get("scan", 0)
    n_eff = effective_n(n, reviewable)
    lines = []
    if n_eff < n:
        if n_eff == 0:
            lines.append("Clamped: reviewers → 0 (nothing reviewable; no agents launched)")
        else:
            lines.append(f"Clamped: reviewers {n}→{n_eff} (only {reviewable} reviewable files)")
    scope_agent = 1 if counts["changed"] > SCOPE_AGENT_FILES and n_eff else 0
    groups, sweep, reserve = max_groups(n_eff, m, scope_agent)
    lenses, lens_log = assign_lenses(n_eff, state.get("triggers", {}))
    if state.get("modes", {}).get("revert"):
        lenses = [["REVERT"]] * max(1, min(n_eff, 3)) if n_eff else []
        lens_log = ["Lens: REVERT MODE — standard lenses replaced by the three revert questions"]
    if counts["review"] == 0 and counts.get("scan", 0) and lenses and \
            not any("L13" in ls for ls in lenses):
        lenses[-1] = lenses[-1] + ["L13"]
        lens_log.append("Lens: added L13 supply-chain-config (only manifest or config "
                        "files changed)")
    removal_agents = math.ceil(len(lenses) / 2) if state.get("modes", {}).get("removal") else 0

    # rough input-token estimate (lower bound: prompts + diff + changed files once per finder)
    t = _template_chars(refs_dir)
    repo = state["repo"]
    file_chars = 0
    for f in state["files"]:
        if f["class"] in ("REVIEW", "SCAN"):
            try:
                file_chars += os.path.getsize(os.path.join(repo, f["path"]))
            except OSError:
                pass
    diff_chars = 120 * (counts["added"] + counts["deleted"]) + 2000
    finder_tok = (t["finder"] + t["lens"] + diff_chars + file_chars) / CHARS_PER_TOKEN
    avg_file = file_chars / max(1, reviewable)
    validator_tok = (t["validator"] + 1500 + avg_file) / CHARS_PER_TOKEN
    # validation can never exceed what the finders are allowed to return
    groups = min(groups, n_eff * finder_cap(n_eff)) if m else 0
    est = (n_eff + sweep) * finder_tok + groups * m * validator_tok
    max_agents = min(AGENT_CAP, scope_agent + n_eff + sweep + groups * m + reserve)
    est_txt = f"{est / 1e6:.1f}M" if est >= 1e6 else f"{max(1, round(est / 1e3))}k"
    models = parsed["models"]
    budget_line = (
        f"Budget: {n_eff} finders"
        + (f" + ≤{groups} locations × {m} validators" if m else " + no validators")
        + (f" + 1 sweep" if sweep else "")
        + (f" + 1 scope agent" if scope_agent else "")
        + f" = ≤{max_agents} agents (cap {AGENT_CAP})"
        + f" · est. ≥{est_txt} input tokens"
        + f" · models: finders {models['finder']}, validators {models['validator']}"
    ) if n_eff else "Budget: 0 agents (nothing reviewable)"
    lines += lens_log
    return {
        "n_eff": n_eff, "m": m, "finder_cap": finder_cap(n_eff) if n_eff else 0,
        "lenses": lenses, "removal_checklist_agents": removal_agents,
        "scope_agent": scope_agent, "sweep": sweep, "max_groups": groups,
        "reserve": reserve, "max_agents": max_agents, "est_input_tokens": int(est),
        "waves": [list(range(i, min(i + 8, n_eff))) for i in range(0, n_eff, 8)],
        "models": models, "budget_line": budget_line, "lines": lines,
    }
