"""Opt-in `--with-tools`: run read-only checkers that are configured in the repository and
installed on this machine, and keep their output as evidence for validators.

Nothing is installed or downloaded. No builds, no tests: type checkers and linters only,
each with flags that stop it from writing caches or build artifacts into the repository.
Timeouts come from subprocess, not a `timeout` binary.

The reviewed branch is untrusted, so:

- A checker is resolved only from absolute PATH entries that lie outside the repository
  (its realpath and every root it belongs to), never from node_modules/.bin, .venv/bin,
  venv/bin or anything else the branch could commit. Volta's shim is refused: it runs a
  project-local copy of a tool when the project depends on it.
- The checker gets a minimal environment: PATH (filtered the same way), HOME, locale,
  temp and toolchain-location variables. Tokens, keys and every other variable are dropped.
- File arguments follow `--`, so a file named like an option stays a file.
- eslint is not run at all: it executes its JavaScript config and plugins from the
  repository by design. go vet runs with cgo off, so no C toolchain processes repository
  code. ruff, tsc and go vet still READ repository configuration (ruff.toml, tsconfig.json,
  go.mod); none of them loads code from it.
"""
from __future__ import annotations

import os
import re
import subprocess

import cru_git

TIMEOUT = 120
MAX_LINES = 200

# Variables a checker may need to find itself, its toolchain and its caches. None of them
# carries a credential; everything else in the environment is dropped.
ENV_KEEP = ("HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TMP", "TEMP",
            "SYSTEMROOT", "PATHEXT", "COMSPEC", "GOPATH", "GOROOT", "GOCACHE", "GOMODCACHE",
            "GOENV", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "PYENV_ROOT", "ASDF_DIR",
            "ASDF_DATA_DIR")
SECRETISH = re.compile(r"TOKEN|SECRET|PASSW|KEY|CREDENTIAL|AUTH|COOKIE|SESSION", re.I)
REFUSED_SHIMS = {"volta-shim", "volta-shim.exe"}


def _exists(repo, *names):
    return any(os.path.isfile(os.path.join(repo, n)) and not os.path.islink(os.path.join(repo, n))
               for n in names)


def _inside(path: str, roots) -> bool:
    real = os.path.realpath(path)
    return any(real == r or real.startswith(r + os.sep) for r in roots)


def repo_roots(repo: str) -> list:
    """Realpaths a checker must not come from: the work tree and, for a linked worktree,
    the main checkout that shares its object store (only when that store is a `.git`
    directory, so a bare repository's parent is never swept in)."""
    roots = {os.path.realpath(repo)}
    common = cru_git.ok(repo, "rev-parse", "--path-format=absolute", "--git-common-dir",
                        timeout=10)
    if common and os.path.basename(common.rstrip("/")) == ".git":
        roots.add(os.path.realpath(os.path.dirname(common.rstrip("/"))))
    return sorted(roots)


def safe_path_dirs(roots, path_env: str | None = None) -> list:
    """PATH entries a checker may come from: absolute, existing, outside every root."""
    raw = os.environ.get("PATH", "") if path_env is None else path_env
    out = []
    for d in raw.split(os.pathsep):
        if not d or not os.path.isabs(d) or not os.path.isdir(d) or _inside(d, roots):
            continue
        if d not in out:
            out.append(d)
    return out


def resolve(name: str, roots, path_env: str | None = None) -> str | None:
    """Realpath of `name` from PATH, skipping anything inside the repository or reachable
    through it (a symlink on PATH that points into the tree counts as inside)."""
    for d in safe_path_dirs(roots, path_env):
        cand = os.path.join(d, name)
        if not os.path.isfile(cand) or not os.access(cand, os.X_OK):
            continue
        real = os.path.realpath(cand)
        if _inside(real, roots) or os.path.basename(real) in REFUSED_SHIMS:
            continue
        return real
    return None


def tool_env(roots, extra: dict | None = None) -> dict:
    """Minimal environment for a checker: no tokens, no keys, no repository PATH entries."""
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    env.update({k: v for k, v in os.environ.items() if k.startswith("LC_")})
    env = {k: v for k, v in env.items() if not SECRETISH.search(k)}
    env["PATH"] = os.pathsep.join(safe_path_dirs(roots))
    env.update(extra or {})
    return env


def detect(repo: str, paths, which=None) -> list:
    """-> [{name, argv, env}] for checkers configured here and installed outside it.

    `which(name)` overrides PATH lookup (tests); its answer is still refused when it
    lies inside the repository.
    """
    roots = repo_roots(repo)

    def find(name):
        hit = which(name) if which else resolve(name, roots)
        if not hit or _inside(hit, roots):
            return None
        return hit

    exts = {os.path.splitext(p)[1] for p in paths}
    tools = []
    tsc = find("tsc") if exts & {".ts", ".tsx", ".mts", ".cts"} else None
    if tsc and _exists(repo, "tsconfig.json"):
        tools.append({"name": "tsc", "argv": [tsc, "--noEmit", "--incremental", "false",
                                               "--pretty", "false", "-p", "tsconfig.json"]})
    go = find("go") if ".go" in exts else None
    if go and _exists(repo, "go.mod"):
        tools.append({"name": "go vet", "argv": [go, "vet", "./..."],
                      "env": {"GOFLAGS": "-mod=readonly", "GOPROXY": "off",
                              "GOTOOLCHAIN": "local", "CGO_ENABLED": "0"}})
    py = sorted(p for p in paths if p.endswith(".py"))
    ruff_cfg = _exists(repo, "ruff.toml", ".ruff.toml")
    if not ruff_cfg and _exists(repo, "pyproject.toml"):
        try:
            with open(os.path.join(repo, "pyproject.toml"), encoding="utf-8") as fh:
                ruff_cfg = "[tool.ruff" in fh.read()
        except OSError:
            pass
    ruff = find("ruff") if py and ruff_cfg else None
    if ruff:
        tools.append({"name": "ruff", "argv": [ruff, "check", "--no-cache",
                                                "--output-format", "concise", "--", *py]})
    return tools


def run(repo: str, tools: list, paths, timeout: int = TIMEOUT) -> list:
    """Run each checker; keep only output lines that mention a reviewed path."""
    wanted = set(paths)
    roots = repo_roots(repo)
    results = []
    for t in tools:
        if _inside(t["argv"][0], roots):            # never a binary from the reviewed tree
            results.append({"name": t["name"], "argv": os.path.basename(t["argv"][0]),
                            "exit": None, "timed_out": False, "lines": [],
                            "refused": "binary inside the repository"})
            continue
        env = tool_env(roots, t.get("env"))
        try:
            proc = subprocess.run(t["argv"], cwd=repo, capture_output=True, timeout=timeout,
                                  env=env, stdin=subprocess.DEVNULL)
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
