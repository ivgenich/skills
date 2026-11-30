"""Where job-scan keeps its configuration and its state (Python 3.9 standard library only).

Two directories, both plain files, so a scheduled cloud run can check them out of a private data
repository and commit the state back afterwards:

    JOBSCAN_CONFIG_DIR  the user's profile: profile.json, watchlist.json, titles.json,
                        locations.json, applied_seed.json (optional) and the fact ledger.
                        Default: $XDG_CONFIG_HOME/job-scan, else ~/.config/job-scan.
    JOBSCAN_STATE_DIR   the database, run folders, logs and flags job-scan writes.
                        Default: $XDG_STATE_HOME/job-scan, else ~/.local/state/job-scan.

jobscan.py also takes --config-dir PATH / --state-dir PATH (anywhere on its command line), which
set the same two variables for that call; the run guard refuses both during a live run.

Relative paths inside profile.json (ledger_path, cv_dir) resolve against the config directory.
The skill folder itself holds no user data; config.example/ is a fictional sample profile.
"""
from __future__ import annotations

import json
import os
import re

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE_CONFIG_DIR = os.path.join(SKILL_DIR, "config.example")


def _xdg(var: str, fallback: str) -> str:
    base = os.environ.get(var) or os.path.join(os.path.expanduser("~"), fallback)
    return os.path.join(base, "job-scan")


def config_dir() -> str:
    """The user's config directory (JOBSCAN_CONFIG_DIR, else the XDG default)."""
    d = os.environ.get("JOBSCAN_CONFIG_DIR")
    return os.path.abspath(os.path.expanduser(d)) if d else _xdg("XDG_CONFIG_HOME", ".config")


def state_dir() -> str:
    """The state directory (JOBSCAN_STATE_DIR, else the XDG default)."""
    d = os.environ.get("JOBSCAN_STATE_DIR")
    return os.path.abspath(os.path.expanduser(d)) if d else _xdg("XDG_STATE_HOME", ".local/state")


def config_path(value, default: str = "") -> str:
    """A path from profile.json: '~' expanded, relative to the config directory when relative."""
    p = os.path.expanduser(str(value or default or ""))
    if not p:
        return ""
    return p if os.path.isabs(p) else os.path.join(config_dir(), p)


_EMAIL = re.compile(r"[^@\s\"'<>,;()]+@[^@\s\"'<>,;()]+\.[A-Za-z]{2,}")


def sample_recipient() -> str:
    """The recipient of the shipped sample profile (config.example/profile.json), lower-cased."""
    try:
        with open(os.path.join(EXAMPLE_CONFIG_DIR, "profile.json"), encoding="utf-8") as fh:
            r = json.load(fh).get("recipient")
        return r.strip().lower() if isinstance(r, str) else ""
    except Exception:
        return ""


# Placeholder addresses nobody receives mail at: the RFC 2606 example domains (and
# their subdomains), the stock "domain.com" family, and template local parts such as name@ or
# you@. A recipient like these is treated as unset, so a digest can never go to one. Tests and evals
# use the reserved .test domain instead (RFC 6761: never delivered, never refused here).
_PLACEHOLDER_DOMAINS = ("example.com", "example.org", "example.net", "domain.com", "yourdomain.com",
                        "mydomain.com", "yourcompany.com")
_PLACEHOLDER_LOCAL = re.compile(
    r"(?:your?|name|your[._-]?name|first[._-]?(?:name)?[._-]?last(?:[._-]?name)?|firstname|lastname|"
    r"your[._-]?e-?mail|e-?mail|username|someone|somebody)")


def placeholder_reason(address: str) -> str:
    """Why `address` is a placeholder rather than a usable recipient, or "" when it is not."""
    a = (address or "").strip().lower()
    if "@" not in a:
        return ""
    local, _, domain = a.rpartition("@")
    if any(domain == d or domain.endswith("." + d) for d in _PLACEHOLDER_DOMAINS):
        return "%s is a placeholder domain" % domain
    if _PLACEHOLDER_LOCAL.fullmatch(local):
        return "%s@ is a template name, not a mailbox" % local
    return ""


def recipient(profile: dict | None = None) -> str:
    """profile.json "recipient", lower-cased, or "" when it is unset, not one plain address, the
    sample profile's own address, a placeholder (placeholder_reason), or the config directory is
    the shipped config.example/ itself.
    "" means: never send the digest."""
    if profile is None:
        try:
            with open(os.path.join(config_dir(), "profile.json"), encoding="utf-8") as fh:
                profile = json.load(fh)
        except Exception:
            return ""
    r = profile.get("recipient") if isinstance(profile, dict) else None
    r = r.strip().lower() if isinstance(r, str) else ""
    if not _EMAIL.fullmatch(r):
        return ""
    if os.path.realpath(config_dir()) == os.path.realpath(EXAMPLE_CONFIG_DIR) or r == sample_recipient():
        return ""
    if placeholder_reason(r):
        return ""
    return r


# 1.0.1 post-run fence: run-finish and run-fail write STATE/postrun/<session>.json for every session
# the run held; the guard then keeps those sessions off mail, file writes, publishing and job-scan's
# settings for POSTRUN_HOURS (text from the run's mail and ads may still be in their context).
POSTRUN_DIR = "postrun"
POSTRUN_HOURS = 12

# 1.0.1: the user-only actions (a change of the digest recipient, lifting the post-run fence) are
# confirmed only by an answer typed at the controlling terminal. Claude Code's Bash tool runs commands
# with no terminal (stdin is not a tty and /dev/tty cannot be opened), so nothing Claude runs, and no
# command-line flag, can give that answer; text Claude read (an email, a job ad) cannot either.
class NoTerminal(Exception):
    """There is no interactive terminal to ask the user at."""


def terminal_answer(prompt: str) -> str:
    """Write `prompt` to the controlling terminal and return the line typed there (stripped).
    Raises NoTerminal when stdin is not a terminal or /dev/tty cannot be opened. Never reads stdin,
    an environment variable or an argument: only the terminal itself."""
    try:
        if not os.isatty(0):
            raise NoTerminal("stdin is not a terminal")
    except (OSError, ValueError):
        raise NoTerminal("stdin is not a terminal")
    try:
        fd = os.open("/dev/tty", os.O_RDWR | getattr(os, "O_NOCTTY", 0))
    except OSError:
        raise NoTerminal("no controlling terminal")
    try:
        os.write(fd, prompt.encode("utf-8", "replace"))
        buf = b""
        while len(buf) < 4096 and not buf.endswith(b"\n"):
            chunk = os.read(fd, 1024)
            if not chunk:
                break
            buf += chunk
    finally:
        os.close(fd)
    return buf.decode("utf-8", "replace").strip()


# 1.0.1: the tracker is a claude.ai Artifact. set-tracker stores only such a URL, and the guard lets a
# run's ArtifactData touch only such a URL.
_TRACKER_URL = re.compile(r"https://claude\.ai/(?:code/)?artifact/[A-Za-z0-9][A-Za-z0-9_-]{0,127}/?")


def is_tracker_url(url) -> bool:
    """A claude.ai Artifact URL: https://claude.ai/artifact/<id> or https://claude.ai/code/artifact/<id>."""
    return isinstance(url, str) and bool(_TRACKER_URL.fullmatch(url.strip()))


# The --config-dir / --state-dir values the current command gave, as absolute paths (tailor-prep
# repeats them in the link command it hands cv-tailor, so link-prep reaches the same store).
CLI_DIRS: dict = {}


def apply_cli_dirs(argv: list) -> list:
    """Take --config-dir PATH / --state-dir PATH (or =PATH) out of argv, anywhere, and export them as
    JOBSCAN_CONFIG_DIR / JOBSCAN_STATE_DIR (relative paths resolve against the current directory).
    Returns the remaining arguments."""
    out, i = [], 0
    names = {"--config-dir": "JOBSCAN_CONFIG_DIR", "--state-dir": "JOBSCAN_STATE_DIR"}
    CLI_DIRS.clear()
    while i < len(argv):
        arg = argv[i]
        key, val = arg, None
        if "=" in arg and arg.split("=", 1)[0] in names:
            key, val = arg.split("=", 1)
        if key in names:
            if val is None:
                if i + 1 >= len(argv):
                    raise ValueError("%s needs a path" % key)
                val = argv[i + 1]
                i += 1
            os.environ[names[key]] = os.path.abspath(os.path.expanduser(val))
            CLI_DIRS[key] = os.environ[names[key]]
        else:
            out.append(arg)
        i += 1
    return out
