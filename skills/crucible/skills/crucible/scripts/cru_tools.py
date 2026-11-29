"""Opt-in `--with-tools`: run the repository's own read-only checkers and keep their
output as evidence for validators.

Only checkers that are both configured in the repository and already installed run;
nothing is installed or downloaded. No builds, no tests: type checkers and linters only,
each with flags that stop it from writing caches or build artifacts into the repository.
Timeouts come from subprocess, not a `timeout` binary.

Caution: eslint loads its JavaScript config from the repository, which is code execution.
That is why the whole feature is opt-in.
"""
from __future__ import annotations

import os
import shutil
import subprocess

TIMEOUT = 120
MAX_LINES = 200


def _exists(repo, *names):
    return any(os.path.exists(os.path.join(repo, n)) for n in names)


def _local_bin(repo, name):
    for rel in (f"node_modules/.bin/{name}", f".venv/bin/{name}", f"venv/bin/{name}"):
        p = os.path.join(repo, rel)
        if os.access(p, os.X_OK):
            return p
    return None


def detect(repo: str, paths, which=shutil.which) -> list:
    """-> [{name, argv, env}] for checkers configured here and installed."""
    exts = {os.path.splitext(p)[1] for p in paths}
    tools = []
    tsc = _local_bin(repo, "tsc")
    if exts & {".ts", ".tsx", ".mts", ".cts"} and tsc and _exists(repo, "tsconfig.json"):
        tools.append({"name": "tsc", "argv": [tsc, "--noEmit", "--incremental", "false",
                                               "--pretty", "false", "-p", "tsconfig.json"]})
    if ".go" in exts and _exists(repo, "go.mod") and which("go"):
        tools.append({"name": "go vet", "argv": ["go", "vet", "./..."],
                      "env": {"GOFLAGS": "-mod=readonly", "GOPROXY": "off",
                              "GOTOOLCHAIN": "local"}})
    py = sorted(p for p in paths if p.endswith(".py"))
    ruff_cfg = _exists(repo, "ruff.toml", ".ruff.toml")
    if not ruff_cfg and _exists(repo, "pyproject.toml"):
        try:
            with open(os.path.join(repo, "pyproject.toml"), encoding="utf-8") as fh:
                ruff_cfg = "[tool.ruff" in fh.read()
        except OSError:
            pass
    ruff = _local_bin(repo, "ruff") or which("ruff")
    if py and ruff_cfg and ruff:
        tools.append({"name": "ruff", "argv": [ruff, "check", "--no-cache",
                                                "--output-format", "concise", *py]})
    js = sorted(p for p in paths if os.path.splitext(p)[1] in
                {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"})
    eslint = _local_bin(repo, "eslint")
    eslint_cfg = _exists(repo, "eslint.config.js", "eslint.config.mjs", "eslint.config.cjs",
                         "eslint.config.ts", ".eslintrc", ".eslintrc.js", ".eslintrc.cjs",
                         ".eslintrc.json", ".eslintrc.yml", ".eslintrc.yaml")
    if js and eslint and eslint_cfg:
        tools.append({"name": "eslint", "argv": [eslint, "--format", "unix", *js]})
    return tools


def run(repo: str, tools: list, paths, timeout: int = TIMEOUT) -> list:
    """Run each checker; keep only output lines that mention a reviewed path."""
    wanted = set(paths)
    results = []
    for t in tools:
        env = dict(os.environ, **t.get("env", {}))
        try:
            proc = subprocess.run(t["argv"], cwd=repo, capture_output=True, timeout=timeout,
                                  env=env)
            text = (proc.stdout + proc.stderr).decode("utf-8", "replace")
            code, timed_out = proc.returncode, False
        except subprocess.TimeoutExpired:
            text, code, timed_out = "", None, True
        except OSError as exc:
            text, code, timed_out = str(exc), None, False
        lines = [ln for ln in text.splitlines()
                 if any(ln.startswith(p) or f"/{p}" in ln or f" {p}" in ln for p in wanted)]
        results.append({"name": t["name"], "argv": " ".join(os.path.basename(a) if i == 0
                                                             else a for i, a in enumerate(t["argv"])),
                        "exit": code, "timed_out": timed_out, "lines": lines[:MAX_LINES]})
    return results


def by_path(results: list, paths) -> dict:
    """{path: ["<tool>: <line>", ...]} for routing into validator prompts."""
    out: dict[str, list] = {}
    for r in results:
        for ln in r["lines"]:
            for p in paths:
                if ln.startswith(p) or f"/{p}" in ln or f" {p}" in ln:
                    out.setdefault(p, []).append(f"{r['name']}: {ln}")
    return out
