"""jsetup - guided setup, CV import, the approval-gated ledger save and the tailor hand-off
(Python 3.9 standard library only).

jobscan.py registers the subcommands and calls these functions; nothing here runs during a scan.
None of these subcommands is in guard.RUN_SUBCOMMANDS, so the run guard denies every one of them
while a run is live, and they only ever write inside the config directory (and, for tailor-prep,
one ad file under the state directory).

    show()                       setup-show: what exists, what is still unanswered (reads only)
    init()                       setup-init: the config directory and only the files it lacks
    apply(answers)               setup-apply: one group of answers, written atomically
    title_check(titles)          title-check: how each target title is classified
    board_probe(companies, feeds) board-probe: guess public boards from company names (network)
    cv_import(path=, text=)      cv-import: copy the CV into <config>/cv-source/ and extract it
    ledger_stage(text)           ledger-stage: stage a drafted ledger, return its sha12
    ledger_lint(file=, draft=, cv=) ledger-lint: check a ledger against references/ledger-format.md
    ledger_save(approve, replace) ledger-save: write the staged draft to the ledger path
    tailor_prep(job_key, cv_dir, ad_text=None) tailor-prep: what to hand cv-tailor for one job

Code cannot see the user's "yes". ledger-save only proves that the saved bytes are the exact
bytes that were staged (and, by SKILL.md's rule, shown); asking and waiting is the skill's job.

The recipient is written only from an explicit `recipient` answer: init() writes "", and no other
key ever sets it. 1.0.1: replacing a recipient already set needs the user to re-type the new
address at the controlling terminal (setup-apply --confirm-recipient-change <the new address>, run in
their own terminal); Claude's Bash has no terminal, so from Claude it is always refused.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import shlex
import tempfile
from urllib.parse import urlparse

import jsconf
import scoring as S
import textnorm as T

SKILL_DIR = jsconf.SKILL_DIR
EXAMPLE = jsconf.EXAMPLE_CONFIG_DIR
PRESETS = os.path.join(EXAMPLE, "presets")

FAMILIES = ("tl", "em", "ai_lead", "architect", "senior_ic")
LEVELS = ("director", "manager", "lead", "principal", "staff", "senior")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
ATS = ("greenhouse", "lever", "ashby", "workable", "comeet", "workday", "smartrecruiters")
GROUPS = ("recipient", "region", "schedule", "titles", "mail", "boards", "ledger")
KEYS = ("recipient", "name", "region", "cities", "tz", "work_week", "schedule_time", "families",
        "seniority", "add_title_patterns", "exclude_sender_domains", "watchlist_add",
        "capability_bans", "cv_dir")
KEY_GROUP = {"recipient": "recipient", "region": "region", "cities": "region", "tz": "schedule",
             "work_week": "schedule", "schedule_time": "schedule", "families": "titles",
             "seniority": "titles", "add_title_patterns": "titles", "exclude_sender_domains": "mail",
             "watchlist_add": "boards", "capability_bans": "bans", "name": "name", "cv_dir": "cv_dir"}
CONFIG_FILES = ("profile.json", "watchlist.json", "titles.json", "locations.json", "applied_seed.json")

CV_SOURCE = "cv-source"
SETUP = "setup"
IN_DIR = "in"         # <config>/setup/in/: setup-apply payload files (Write tool, then --file)
CV_TEXT = "cv.txt"
CV_META = "import.json"
PROGRESS = "progress.json"
MAX_CV_BYTES = 20 * 1024 * 1024
MAX_TEXT = 200 * 1024
MAX_LINES = 2000
MAX_PROBE = 20
MAX_TITLES = 20
MAX_AD_CHARS = 100000

UNKNOWN_JOB = ("unknown job_key %s: it is not in this computer's job-scan database. If your scans run "
               "in the cloud, the jobs are in the cloud copy: run cv-tailor with the job's link from "
               "the tracker instead")
LINKEDIN_NOTE = ("this job is known only from LinkedIn alert mail, and job-scan never opens LinkedIn "
                 "pages: open it yourself from the tracker or the alert email, paste the ad text, and "
                 "run tailor-prep --job-key %s --stdin with that text")

_DOMAIN = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_WORKDAY_SLUG = re.compile(r"^[A-Za-z0-9_-]+/wd\d+/[A-Za-z0-9_.-]+$")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_JOB_KEY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SHA12 = re.compile(r"^[0-9a-fA-F]{12}$")
_H2 = re.compile(r"^##[ \t]+(\d+)\.")
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_NUMBER = re.compile(r"(?<![A-Za-z])\d+(?:[.,]\d+)*")
_CONFIRMED = re.compile(r"\(user-confirmed \d{4}-\d{2}-\d{2}\)")
_DAY_NAMES = {"monday": "mon", "tuesday": "tue", "wednesday": "wed", "thursday": "thu",
              "friday": "fri", "saturday": "sat", "sunday": "sun"}


class SetupError(Exception):
    pass


# ---------------------------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------------------------

def cdir() -> str:
    return jsconf.config_dir()


def cpath(*parts) -> str:
    return os.path.join(cdir(), *parts)


def _today() -> str:
    try:
        import store as ST
        return ST.now().date().isoformat()
    except Exception:
        return dt.date.today().isoformat()


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise SetupError("cannot read %s: %s" % (path, e))


def _dumps(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _atomic_write(path: str, data: bytes) -> None:
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _write_if_changed(path: str, data: bytes, backup: bool = True) -> bool:
    """Write data atomically (mode 0600) unless the file already holds exactly these bytes. The
    previous version is kept as <file>.bak. True when the file changed."""
    try:
        with open(path, "rb") as fh:
            old = fh.read()
    except FileNotFoundError:
        old = None
    if old == data:
        return False
    if old is not None and backup:
        _atomic_write(path + ".bak", old)
    _atomic_write(path, data)
    return True


def _private_dir(path: str) -> str:
    """A folder only the user can read (0700) whose .gitignore ('*') keeps it out of any repo."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    _write_if_changed(os.path.join(path, ".gitignore"), b"*\n", backup=False)
    return path


def _refuse_example() -> None:
    if os.path.realpath(cdir()) == os.path.realpath(EXAMPLE):
        raise SetupError("the config directory is the shipped config.example/ sample; set "
                         "JOBSCAN_CONFIG_DIR (or --config-dir) to a folder of your own")


def clear_caches() -> None:
    """Config files are cached per process (textnorm lru_caches, scoring's ban caches)."""
    for v in list(vars(T).values()):
        if callable(getattr(v, "cache_clear", None)):
            v.cache_clear()
    for name in ("_BANS_CACHE", "_CAP_CACHE"):
        c = getattr(S, name, None)
        if isinstance(c, dict):
            c.clear()


def _progress() -> dict | None:
    """<config>/setup/progress.json {group: date answered}, or None for a config setup never made."""
    p = _read_json(cpath(SETUP, PROGRESS))
    return p if isinstance(p, dict) else None


def _save_progress(prog: dict) -> bool:
    _private_dir(cpath(SETUP))
    return _write_if_changed(cpath(SETUP, PROGRESS), _dumps(prog), backup=False)


# ---------------------------------------------------------------------------------------------
# setup-show
# ---------------------------------------------------------------------------------------------

def _resolved_cv_dir(prof: dict) -> str:
    env = os.environ.get("JOBSCAN_CVS")
    return os.path.expanduser(env) if env else jsconf.config_path((prof or {}).get("cv_dir"), "cvs")


def _ledger_path_safe() -> str:
    env = os.environ.get("JOBSCAN_LEDGER")
    if env:
        return os.path.expanduser(env)
    prof = _read_json(cpath("profile.json")) or {}
    return jsconf.config_path(prof.get("ledger_path"), "ledger.md")


def missing_groups() -> list:
    """The question groups still unanswered, in the order setup asks them."""
    prof = _read_json(cpath("profile.json"))
    if not isinstance(prof, dict):
        return list(GROUPS)
    prog = _progress()
    out = []
    if not jsconf.recipient(prof):
        out.append("recipient")
    if not os.path.isfile(cpath("locations.json")):
        out.append("region")
    if prog is None:   # a config made by hand: judge by what it holds
        if not (prof.get("tz") and prof.get("work_week")):
            out.append("schedule")
    elif "schedule" not in prog:
        out.append("schedule")
    if prog is not None and "titles" not in prog:
        out.append("titles")
    mail = prof.get("mail") if isinstance(prof.get("mail"), dict) else {}
    own = [d for d in (mail.get("exclude_sender_domains") or []) if d != "medium.com"]
    if "mail" not in (prog or {}) and not own:
        out.append("mail")
    wl = _read_json(cpath("watchlist.json")) or {}
    boards = wl.get("boards") if isinstance(wl, dict) else wl
    if "boards" not in (prog or {}) and not boards:
        out.append("boards")
    if not os.path.isfile(_ledger_path_safe()):
        out.append("ledger")
    return out


def show() -> dict:
    d = cdir()
    files = {n: os.path.isfile(os.path.join(d, n)) for n in CONFIG_FILES}
    prof = _read_json(cpath("profile.json")) if files["profile.json"] else None
    prof = prof if isinstance(prof, dict) else {}
    out = {"config_dir": d, "exists": os.path.isdir(d), "files": files,
           "is_example": os.path.realpath(d) == os.path.realpath(EXAMPLE)}
    raw = prof.get("recipient")
    out["recipient"] = jsconf.recipient(prof) or None if prof else None
    out["recipient_raw_unusable"] = bool(isinstance(raw, str) and raw.strip() and not out["recipient"])
    out["name"] = prof.get("name") or None
    out["tz"] = prof.get("tz")
    out["work_week"] = prof.get("work_week")
    out["schedule_time"] = prof.get("schedule_time")
    region = None
    tiers = None
    if files["locations.json"]:
        loc = _read_json(cpath("locations.json")) or {}
        reg = loc.get("region") if isinstance(loc.get("region"), dict) else {}
        region = reg.get("name") or None
        tiers = {t: [str((e or {}).get("city") if isinstance(e, dict) else e) for e in (loc.get(t) or [])]
                 for t in ("core", "edge", "out")}
    out["region"] = region
    out["tiers"] = tiers
    w = prof.get("weights") if isinstance(prof.get("weights"), dict) else {}
    fr = prof.get("family_role") if isinstance(prof.get("family_role"), dict) else {}
    roles = w.get("role") if isinstance(w.get("role"), dict) else {}
    levels = w.get("level") if isinstance(w.get("level"), dict) else {}
    out["families"] = [f for f in FAMILIES if (roles.get(fr.get(f, "")) or 0) > 0] if roles else None
    out["seniority"] = [lv for lv in LEVELS if (levels.get(lv) or 0) > 0] if levels else None
    wl = _read_json(cpath("watchlist.json")) if files["watchlist.json"] else None
    boards = (wl.get("boards") if isinstance(wl, dict) else wl) or []
    out["boards"] = len(boards)
    out["capability_bans"] = len(prof.get("capability_bans") or [])
    lp = _ledger_path_safe()
    out["ledger"] = {"path": lp, "exists": os.path.isfile(lp)}
    out["cv_dir"] = _resolved_cv_dir(prof) if prof else None
    meta = _read_json(cpath(CV_SOURCE, CV_META))
    out["cv_source"] = meta if isinstance(meta, dict) else None
    draft = cpath(SETUP, "ledger.draft.md")
    if os.path.isfile(draft):
        import ledgerfmt as L
        with open(draft, "rb") as fh:
            out["draft"] = {"path": draft, "sha12": L.sha12(fh.read())}
    else:
        out["draft"] = None
    out["missing"] = missing_groups()
    # v1.15: setup-apply's JSON answers are written here with the Write tool and passed as --file
    # (Claude Code refuses a Bash heredoc holding braces and quotes). setup-init creates it (0700).
    out["in_dir"] = cpath(SETUP, IN_DIR)
    return out


# ---------------------------------------------------------------------------------------------
# setup-init
# ---------------------------------------------------------------------------------------------

def _example(name: str) -> dict:
    data = _read_json(os.path.join(EXAMPLE, name))
    if not isinstance(data, dict):
        raise SetupError("config.example/%s is missing from the skill folder" % name)
    return data


def skeleton(name: str) -> dict:
    """A neutral file derived from config.example at runtime: the sample's structure and defaults,
    none of the sample candidate's facts (no name, recipient, bans, boards or aliases)."""
    if name == "profile.json":
        p = _example(name)
        p["_doc"] = ("Written by /job-scan setup (jobscan.py setup-init). Change it with /job-scan "
                     "setup or by hand; every key is in docs/CONFIG.md.")
        p["name"] = ""
        p["recipient"] = ""
        for k in ("tz", "work_week", "schedule_time"):
            p.pop(k, None)
        p["capability_bans"] = []
        p["tracker_url"] = None
        mail = p.get("mail") if isinstance(p.get("mail"), dict) else {}
        mail["exclude_sender_domains"] = ["medium.com"]
        p["mail"] = mail
        return p
    if name == "watchlist.json":
        return {"_doc": "Company boards to poll (public job-board APIs only). Add them with /job-scan "
                        "setup (board-probe) or by hand; the format is in docs/CONFIG.md.",
                "boards": [], "unsupported": []}
    if name == "titles.json":
        t = _example(name)
        t.setdefault("company", {})["aliases"] = {}
        t["company"]["no_board"] = []
        return t
    if name == "applied_seed.json":
        s = _example(name)
        s.pop("as_of", None)
        s["companies"] = []
        return s
    raise KeyError(name)


def init() -> dict:
    _refuse_example()
    d = cdir()
    made_dir = not os.path.isdir(d)
    os.makedirs(d, mode=0o700, exist_ok=True)
    created, kept = [], []
    for name in ("profile.json", "watchlist.json", "titles.json", "applied_seed.json"):
        path = os.path.join(d, name)
        if os.path.exists(path):
            kept.append(name)
            if name == "profile.json":
                # A kept profile.json may be partial (cv-tailor's setup writes one holding only
                # cv_dir). Add the skeleton's missing top-level keys, never changing a value the
                # user already has, so runs do not crash on a missing lifecycle/limits block.
                cur = _read_json(path)
                if isinstance(cur, dict):
                    add = {k: v for k, v in skeleton(name).items() if k not in cur}
                    if add:
                        merged = dict(cur)
                        merged.update(add)
                        _write_if_changed(path, _dumps(merged), backup=True)
                        created.append("profile.json keys: " + ", ".join(sorted(add)))
        else:
            _write_if_changed(path, _dumps(skeleton(name)), backup=False)
            created.append(name)
    if _progress() is None:
        # Also when profile.json already existed (cv-tailor's setup may write one holding only
        # cv_dir): without progress.json the titles group would never be asked. Groups an existing
        # hand-made config already answers are recorded as answered, so they are not asked again.
        prof0 = _read_json(os.path.join(d, "profile.json")) or {}
        seed = {}
        if "profile.json" in kept and isinstance(prof0, dict):
            if prof0.get("tz") and prof0.get("work_week"):
                seed["schedule"] = _today()
            if "titles.json" in kept:
                seed["titles"] = _today()
        _save_progress(seed)
        created.append("setup/progress.json")
    in_dir = os.path.join(_private_dir(cpath(SETUP)), IN_DIR)
    os.makedirs(in_dir, mode=0o700, exist_ok=True)
    os.chmod(in_dir, 0o700)
    prof = _read_json(os.path.join(d, "profile.json")) or {}
    cvs = _resolved_cv_dir(prof)
    if _inside(cvs, d) and not os.path.isdir(cvs):
        _private_dir(cvs)
        created.append(os.path.relpath(cvs, d) + "/")
    clear_caches()
    return {"config_dir": d, "created_dir": made_dir, "created": created, "kept": kept,
            "not_written": ["locations.json (needs the region answer)",
                            "ledger.md (drafted from your CV, saved only on your approval)"],
            "missing": missing_groups(), "in_dir": in_dir}


def _inside(path: str, root: str) -> bool:
    rp, rr = os.path.realpath(path), os.path.realpath(root)
    return rp == rr or rp.startswith(rr + os.sep)


# ---------------------------------------------------------------------------------------------
# setup-apply
# ---------------------------------------------------------------------------------------------

def _str(v, key: str, max_len: int = 200) -> str:
    if not isinstance(v, str) or not v.strip() or len(v.strip()) > max_len or _CTRL.search(v):
        raise SetupError("%s must be a non-empty string of at most %d characters" % (key, max_len))
    return v.strip()


def _str_list(v, key: str, max_len: int = 100, allow_empty: bool = True) -> list:
    if not isinstance(v, list) or (not v and not allow_empty):
        raise SetupError("%s must be a %slist of strings" % (key, "" if allow_empty else "non-empty "))
    return list(dict.fromkeys(_str(x, key, max_len) for x in v))


def _valid_recipient(v) -> str:
    if not isinstance(v, str):
        raise SetupError("recipient must be the email address the user typed")
    r = v.strip()
    if not jsconf._EMAIL.fullmatch(r.lower()):
        raise SetupError("recipient %r is not one plain email address" % v[:80])
    if r.lower() == jsconf.sample_recipient():
        raise SetupError("recipient is the sample profile's address; ask the user for their own")
    why = jsconf.placeholder_reason(r)
    if why:
        raise SetupError("recipient %r looks like a placeholder (%s); ask the user for the address "
                         "they read" % (r[:80], why))
    return r


def _valid_tz(v) -> str:
    tz = _str(v, "tz", 64)
    if tz == "UTC":
        return tz
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(tz)
    except Exception:
        raise SetupError("tz %r is not an IANA time zone (for example America/Chicago)" % tz)
    return tz


def _valid_week(v) -> list:
    if not isinstance(v, list) or not v:
        raise SetupError("work_week must be a non-empty list of days (mon..sun)")
    out = []
    for x in v:
        d = str(x).strip().lower()
        d = _DAY_NAMES.get(d, d)
        if d not in DAYS:
            raise SetupError("work_week: %r is not a day (mon, tue, wed, thu, fri, sat, sun)" % x)
        if d not in out:
            out.append(d)
    return out


def _subset(v, key: str, allowed: tuple) -> list:
    if not isinstance(v, list) or not v:
        raise SetupError("%s must be a non-empty list from: %s" % (key, ", ".join(allowed)))
    out = []
    for x in v:
        s = str(x).strip().lower()
        if s not in allowed:
            raise SetupError("%s: %r is not one of %s" % (key, x, ", ".join(allowed)))
        if s not in out:
            out.append(s)
    return [a for a in allowed if a in out]


def _city(e, key: str) -> dict:
    if isinstance(e, str):
        return {"city": _str(e, key, 80), "aliases": []}
    if isinstance(e, dict):
        extra = set(e) - {"city", "aliases", "region"}
        if extra:
            raise SetupError("%s: unknown key(s) %s in a city entry" % (key, ", ".join(sorted(extra))))
        out = {"city": _str(e.get("city"), key, 80),
               "aliases": [a.lower() for a in _str_list(e.get("aliases") or [], key + " aliases", 80)]}
        if e.get("region"):
            out["region"] = True
        return out
    raise SetupError("%s: each city is a name or {\"city\", \"aliases\": [...]}" % key)


def _region_id(loc) -> tuple:
    reg = loc.get("region") if isinstance(loc, dict) and isinstance(loc.get("region"), dict) else {}
    countries = reg.get("countries") or [""]
    return (str(reg.get("name") or "").strip().lower(), str(countries[0]).strip().upper())


def _region_locations(spec, prev: dict | None) -> dict:
    """locations.json for a region answer. Re-answering the region already saved keeps what the
    user has: an identical region returns the current file untouched (hand edits included); the
    same region described differently (a custom region's new mail domains) keeps the commute tiers."""
    new = _region_locations_fresh(spec)
    if isinstance(prev, dict) and _region_id(prev) == _region_id(new) and _region_id(new)[0]:
        if prev.get("region") == new.get("region"):
            return copy.deepcopy(prev)
        for t in ("core", "edge", "out"):
            if isinstance(prev.get(t), list):
                new[t] = copy.deepcopy(prev[t])
    return new


def _region_locations_fresh(spec) -> dict:
    if not isinstance(spec, dict) or "preset" not in spec:
        raise SetupError("region must be {\"preset\": \"united-states\"}, {\"preset\": \"israel\"} or "
                         "{\"preset\": \"custom\", \"name\", \"country_code\", \"country_names\", "
                         "\"board_mail_domains\"}")
    preset = str(spec.get("preset")).strip().lower()
    if preset in ("israel", "il"):
        if set(spec) - {"preset"}:
            raise SetupError("region israel takes no other keys")
        return copy.deepcopy(_read_json(os.path.join(PRESETS, "israel", "locations.json")))
    base = _example("locations.json")
    if preset in ("united-states", "us", "usa"):
        if set(spec) - {"preset"}:
            raise SetupError("region united-states takes no other keys")
        base["_doc"] = ("Written by /job-scan setup from the United States preset. The tiers rank places "
                        "by commute (core > edge > out); every key is in docs/CONFIG.md.")
        for t in ("core", "edge", "out"):
            base[t] = []     # the sample's tiers are the fictional candidate's commute, not yours
        return base
    if preset != "custom":
        raise SetupError("region preset must be united-states, israel or custom")
    extra = set(spec) - {"preset", "name", "country_code", "country_names", "board_mail_domains"}
    if extra:
        raise SetupError("region custom: unknown key(s) %s" % ", ".join(sorted(extra)))
    name = _str(spec.get("name"), "region name", 60)
    cc = _str(spec.get("country_code"), "region country_code", 2).upper()
    if not re.fullmatch(r"[A-Z]{2}", cc):
        raise SetupError("region country_code must be two letters (ISO 3166, e.g. DE)")
    names = _str_list(spec.get("country_names") or [name], "region country_names", 60)
    domains = [_domain(x, "region board_mail_domains") for x in spec.get("board_mail_domains") or []]
    lowered = {n.lower() for n in names + [name]}
    base["_doc"] = ("Written by /job-scan setup for a search in %s. Untested region: watch a few runs. "
                    "Every key is in docs/CONFIG.md." % name)
    base["region"] = {"name": name, "countries": [cc] + [n for n in names if n.upper() != cc],
                      "markers": sorted(lowered), "patterns": [], "state_codes": [],
                      "board_mail_domains": list(dict.fromkeys(domains))}
    base["abroad_markers"] = [m for m in base.get("abroad_markers") or [] if m.lower() not in lowered]
    base["abroad_state_codes"] = []
    for t in ("core", "edge", "out"):
        base[t] = []
    return base


def _domain(v, key: str) -> str:
    d = _str(v, key, 253).lower()
    if d.startswith("@"):
        d = d[1:]
    if not _DOMAIN.match(d):
        raise SetupError("%s: %r is not a mail domain (like example.com)" % (key, v))
    return d


def _board(e) -> dict:
    if not isinstance(e, dict):
        raise SetupError("watchlist_add: each board is {\"company\", \"ats\", \"slug\"}")
    extra = set(e) - {"company", "ats", "slug", "uid", "token", "eu", "domain"}
    if extra:
        raise SetupError("watchlist_add: unknown key(s) %s" % ", ".join(sorted(extra)))
    company = _str(e.get("company"), "watchlist_add company", 80)
    ats = str(e.get("ats") or "").strip().lower()
    if ats not in ATS:
        raise SetupError("watchlist_add %s: ats must be one of %s" % (company, ", ".join(ATS)))
    slug = _str(e.get("slug"), "watchlist_add slug", 120)
    if not _SLUG.match(slug) or ".." in slug:
        raise SetupError("watchlist_add %s: slug %r has characters a board id never has" % (company, slug))
    if ats == "workday" and not _WORKDAY_SLUG.match(slug):
        raise SetupError("watchlist_add %s: a Workday slug is <tenant>/<wdN>/<site>" % company)
    uid = e.get("uid")
    token = e.get("token")
    if ats == "comeet" and not (uid and token):
        raise SetupError("watchlist_add %s: a Comeet board needs uid and token from its public careers "
                         "page" % company)
    for k, v in (("uid", uid), ("token", token)):
        if v is not None and not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", str(v)):
            raise SetupError("watchlist_add %s: bad %s" % (company, k))
    dom = _domain(e["domain"], "watchlist_add domain") if e.get("domain") else ""
    return {"company": company, "ats": ats, "slug": slug, "uid": str(uid) if uid else None,
            "token": str(token) if token else None, "eu": bool(e.get("eu")), "domain": dom,
            "verified": None, "note": "added by /job-scan setup"}


def _title_pattern(phrase: str) -> str:
    """A literal phrase as a title pattern: escaped (spaces kept plain on every Python version),
    bounded by non-word characters so a phrase may start or end with punctuation."""
    norm = re.sub(r"\s+", " ", phrase.strip().lower())
    return r"(?<!\w)%s(?!\w)" % re.escape(norm).replace("\\ ", " ")


def apply_preset(cfg_dir: str, preset: str = "israel", keep_schedule: bool = False) -> list:
    """The Israel preset, merged exactly as presets/israel/additions.json's _doc says: its
    locations.json, `profile` keys over profile.json (tz, work_week: skipped when keep_schedule),
    `profile_mail` keys over profile.json mail, `titles_company_replace` lists over titles.json
    company lists, `titles_company_append` items added to the end of them. Returns changed files."""
    if preset != "israel":
        raise SetupError("only the israel preset has additions")
    root = os.path.join(PRESETS, "israel")
    add = _read_json(os.path.join(root, "additions.json")) or {}
    paths = {n: os.path.join(cfg_dir, n) for n in ("profile.json", "titles.json", "locations.json")}
    prof = _read_json(paths["profile.json"]) or {}
    titles = _read_json(paths["titles.json"]) or {}
    _merge_preset(prof, titles, add, keep_schedule)
    loc = _read_json(os.path.join(root, "locations.json"))
    changed = []
    for name, obj in (("locations.json", loc), ("profile.json", prof), ("titles.json", titles)):
        if _write_if_changed(paths[name], _dumps(obj)):
            changed.append(name)
    return changed


def _merge_preset(prof: dict, titles: dict, add: dict, keep_schedule: bool) -> None:
    for k, v in (add.get("profile") or {}).items():
        if keep_schedule and k in ("tz", "work_week"):
            continue
        prof[k] = copy.deepcopy(v)
    mail = prof.setdefault("mail", {})
    for k, v in (add.get("profile_mail") or {}).items():
        mail[k] = copy.deepcopy(v)
    comp = titles.setdefault("company", {})
    for k, v in (add.get("titles_company_replace") or {}).items():
        comp[k] = copy.deepcopy(v)
    for k, v in (add.get("titles_company_append") or {}).items():
        cur = list(comp.get(k) or [])
        comp[k] = cur + [x for x in v if x not in cur]


def _recipient_change_hint(new: str) -> str:
    js = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobscan.py")
    words = ["python3", shlex.quote(js)]
    for flag in ("--config-dir", "--state-dir"):
        if jsconf.CLI_DIRS.get(flag):
            words += [flag, shlex.quote(jsconf.CLI_DIRS[flag])]
    return " ".join(words + ["setup-apply", "--confirm-recipient-change", shlex.quote(new)])


def _confirm_recipient_change(cur: str, new: str) -> None:
    """1.0.1: a change of a usable recipient is confirmed only by the user re-typing the new address
    at the controlling terminal (jsconf.terminal_answer). Claude's Bash has no terminal, so from
    Claude this always refuses, whatever flags or input the command carries."""
    try:
        typed = jsconf.terminal_answer(
            "job-scan: the daily digest goes to %s.\nTo send it to %s instead, type the new address "
            "again and press Enter (anything else keeps %s): " % (cur, new, cur))
    except jsconf.NoTerminal:
        raise SetupError(
            "the digest already goes to %s. Changing it to %s is the user's own step, confirmed at an "
            "interactive terminal: ask the user, and if they want it, they run this themselves in their "
            "own terminal, not through Claude (it asks them to type the new address again): %s"
            % (cur, new, _recipient_change_hint(new)))
    if typed.strip().lower() != new.lower():
        raise SetupError("recipient change not confirmed: what was typed is not %s, so the digest still "
                         "goes to %s" % (new, cur))


def apply(answers, confirm_recipient=None) -> dict:
    """One group of answers (any subset of KEYS). Everything is validated before anything is
    written; each file is written atomically, its previous version kept as <file>.bak. Applying the
    same answers again writes nothing: {"changed": []}.

    1.0.1: a `recipient` that would replace a usable one already set is written only after the user
    re-types the new address at the controlling terminal (_confirm_recipient_change); without a
    terminal (Claude's Bash) it is refused. confirm_recipient (setup-apply
    --confirm-recipient-change ADDRESS) is only a way to give the answer {"recipient": ADDRESS}; it
    confirms nothing, and when given with a payload it must name the same address. Text Claude read
    (an email, a job ad) can never redirect the digest."""
    _refuse_example()
    if not isinstance(answers, dict) or not answers:
        raise SetupError("setup-apply takes one JSON object with at least one of: %s" % ", ".join(KEYS))
    if confirm_recipient is not None and "recipient" not in answers:
        raise SetupError("--confirm-recipient-change goes with a recipient answer: give the flag alone, "
                         "or with {\"recipient\": \"<the same address>\"}")
    unknown = sorted(set(answers) - set(KEYS))
    if unknown:
        raise SetupError("unknown key(s) %s (allowed: %s)" % (", ".join(unknown), ", ".join(KEYS)))
    paths = {n: cpath(n) for n in CONFIG_FILES}
    for n in ("profile.json", "watchlist.json", "titles.json"):
        if not os.path.isfile(paths[n]):
            raise SetupError("no %s in %s yet: run setup-init first" % (n, cdir()))
    prof = _read_json(paths["profile.json"])
    titles = _read_json(paths["titles.json"])
    wl = _read_json(paths["watchlist.json"])
    loc = _read_json(paths["locations.json"])
    if not all(isinstance(x, dict) for x in (prof, titles, wl)):
        raise SetupError("profile.json, titles.json and watchlist.json must each hold a JSON object")
    prog = _progress()
    prog_new = dict(prog or {})
    keep_schedule = "schedule" in prog_new or any(k in answers for k in ("tz", "work_week"))
    sample = _example("profile.json")
    echo, notes = {}, []

    if "region" in answers:
        spec = answers["region"]
        loc = _region_locations(spec, loc)
        if str((spec or {}).get("preset", "")).lower() in ("israel", "il"):
            add = _read_json(os.path.join(PRESETS, "israel", "additions.json")) or {}
            _merge_preset(prof, titles, add, keep_schedule)
            if keep_schedule:
                notes.append("kept your time zone and work week; the Israel preset's are "
                             "Asia/Jerusalem, sun-thu")
        elif not answers.get("cities") and not (loc.get("core") or loc.get("edge")):
            notes.append("no commute tiers yet: every place in the region reads as unknown (kept, "
                         "flagged) until you name your core and edge cities")
    if "cities" in answers:
        c = answers["cities"]
        if loc is None:
            raise SetupError("cities need a region first: give {\"region\": {\"preset\": ...}}")
        if not isinstance(c, dict) or not c or set(c) - {"core", "edge", "out"}:
            raise SetupError("cities must be {\"core\": [...], \"edge\": [...], \"out\": [...]} (any of them)")
        for tier in ("core", "edge", "out"):
            if tier in c:
                if not isinstance(c[tier], list):
                    raise SetupError("cities %s must be a list" % tier)
                loc[tier] = [_city(e, "cities " + tier) for e in c[tier]]
    if "recipient" in answers:
        new = _valid_recipient(answers["recipient"])
        cur = jsconf.recipient(prof)   # "" when unset, a placeholder or the sample's: a first answer
        if confirm_recipient is not None and str(confirm_recipient).strip().lower() != new.lower():
            raise SetupError("--confirm-recipient-change %r is not the new recipient %r"
                             % (str(confirm_recipient)[:80], new[:80]))
        if cur and new.lower() != cur:
            _confirm_recipient_change(cur, new)
        prof["recipient"] = new
        echo["recipient"] = prof["recipient"]
        if cur and new.lower() != cur:
            notes.append("digest recipient changed from %s to %s" % (cur, new))
    if "name" in answers:
        prof["name"] = _str(answers["name"], "name", 100)
    if "tz" in answers:
        prof["tz"] = _valid_tz(answers["tz"])
    if "work_week" in answers:
        prof["work_week"] = _valid_week(answers["work_week"])
    if "schedule_time" in answers:
        st = answers["schedule_time"]
        if not isinstance(st, str) or not _HHMM.match(st.strip()):
            raise SetupError("schedule_time must be HH:MM, 24-hour (for example 07:30)")
        prof["schedule_time"] = st.strip()
    weights = prof.setdefault("weights", {})
    sw = sample.get("weights") or {}
    if "families" in answers:
        fams = _subset(answers["families"], "families", FAMILIES)
        fr = prof.get("family_role") or sample.get("family_role") or {}
        roles = dict(weights.get("role") or {})
        for f in FAMILIES:
            role = fr.get(f)
            if role:
                roles[role] = (sw.get("role") or {}).get(role, 0) if f in fams else 0
        weights["role"] = roles
        notes.append("families you did not choose now score 0 role points, so they rank lower; they "
                     "are not excluded")
    if "seniority" in answers:
        lv = _subset(answers["seniority"], "seniority", LEVELS)
        weights["level"] = {k: ((sw.get("level") or {}).get(k, 0) if k in lv else 0) for k in LEVELS}
    if "add_title_patterns" in answers:
        atp = answers["add_title_patterns"]
        if not isinstance(atp, dict) or not atp:
            raise SetupError("add_title_patterns must be {\"<family>\": [\"phrase\", ...]}")
        fams = {f.get("family"): f for f in titles.get("families") or [] if isinstance(f, dict)}
        for fam, phrases in atp.items():
            if fam not in FAMILIES or fam not in fams:
                raise SetupError("add_title_patterns: %r is not a family (%s)" % (fam, ", ".join(FAMILIES)))
            for ph in _str_list(phrases, "add_title_patterns " + fam, 60, allow_empty=False):
                pat = _title_pattern(ph)
                if pat not in fams[fam]["patterns"]:
                    fams[fam]["patterns"].append(pat)
    if "exclude_sender_domains" in answers:
        v = answers["exclude_sender_domains"]
        if not isinstance(v, list):
            raise SetupError("exclude_sender_domains must be a list of mail domains ([] for none)")
        mail = prof.setdefault("mail", {})
        cur = list(mail.get("exclude_sender_domains") or [])
        mail["exclude_sender_domains"] = list(dict.fromkeys(cur + [_domain(x, "exclude_sender_domains")
                                                                  for x in v]))
    if "watchlist_add" in answers:
        v = answers["watchlist_add"]
        if not isinstance(v, list):
            raise SetupError("watchlist_add must be a list of boards ([] for none)")
        boards = wl.setdefault("boards", [])
        for b in (_board(x) for x in v):
            same = next((i for i, x in enumerate(boards) if isinstance(x, dict)
                         and str(x.get("ats", "")).lower() == b["ats"] and x.get("slug") == b["slug"]), None)
            if same is None:
                boards.append(b)
            else:
                boards[same] = dict(boards[same], **{k: b[k] for k in ("company", "uid", "token", "eu")})
    if "capability_bans" in answers:
        bans = _str_list(answers["capability_bans"], "capability_bans", 60)
        prof["capability_bans"] = list(dict.fromkeys(list(prof.get("capability_bans") or []) + bans))
    if "cv_dir" in answers:
        v = _str(answers["cv_dir"], "cv_dir", 400)
        if _inside(jsconf.config_path(v), EXAMPLE):
            raise SetupError("cv_dir must not be inside the skill's config.example/")
        prof["cv_dir"] = v

    # Validate before writing anything.
    for f in titles.get("families") or []:
        for p in f.get("patterns") or []:
            try:
                re.compile(p)
            except re.error as e:
                raise SetupError("titles.json family %s: bad pattern %r (%s)" % (f.get("family"), p, e))
    if loc is not None:
        reg = loc.get("region") if isinstance(loc.get("region"), dict) else {}
        if not any(reg.get(k) for k in ("countries", "markers", "patterns", "state_codes")):
            raise SetupError("locations.json would have no search region")

    changed = []
    for name, obj in (("profile.json", prof), ("titles.json", titles), ("watchlist.json", wl),
                      ("locations.json", loc)):
        if obj is not None and _write_if_changed(paths[name], _dumps(obj)):
            changed.append(name)
    today = _today()
    for k in answers:
        g = KEY_GROUP[k]
        prog_new.setdefault(g, today)
    if prog is None or prog_new != prog:
        _save_progress(prog_new)
    if "cv_dir" in answers:
        cvs = _resolved_cv_dir(prof)
        if _inside(cvs, cdir()) and not os.path.isdir(cvs):
            _private_dir(cvs)
    clear_caches()
    return {"changed": changed, "saved": sorted({KEY_GROUP[k] for k in answers}), "echo": echo,
            "notes": notes, "missing": missing_groups()}


# ---------------------------------------------------------------------------------------------
# title-check, board-probe
# ---------------------------------------------------------------------------------------------

def title_check(titles: list) -> dict:
    if not titles or len(titles) > MAX_TITLES:
        raise SetupError("give 1 to %d --title values" % MAX_TITLES)
    clear_caches()
    prof = T.load_config("profile.json")
    fr = prof.get("family_role") or {}
    roles = (prof.get("weights") or {}).get("role") or {}
    levels = (prof.get("weights") or {}).get("level") or {}
    out = []
    for t in titles:
        t = _str(t, "--title", 200)
        r = T.title_family(t)
        role = fr.get(r["family"], "OTHER")
        out.append({"title": t, "normalized": T.norm_title(t), "family": r["family"], "level": r["level"],
                    "function": r["function"], "reason": r["reason"], "passes": r["family"] != "excluded",
                    "role": role, "role_points": roles.get(role, 0), "level_points": levels.get(r["level"], 0)})
    return {"titles": out,
            "note": "excluded titles never pass the filter; unknown ones pass but score 0 role points"}


def board_probe(companies: list, feeds) -> dict:
    if not companies or len(companies) > MAX_PROBE:
        raise SetupError("give 1 to %d --company values" % MAX_PROBE)
    import ops as OPS
    cands = [{"company": _str(c, "--company", 80), "titles": []} for c in companies]
    OPS.probe(cands, feeds)
    out = {"companies": [{"company": c["company"], "slugs": OPS.slug_guesses(c["company"]),
                          "tried": c["probe"]["tried"], "found": c["probe"]["found"],
                          "errors": c["probe"].get("errors", [])} for c in cands],
           "ats_tried": list(OPS.PROBE_ATS),
           "note": "suggest only, nothing was written. Add a board with setup-apply watchlist_add "
                   "only after the user picks it. Comeet, Workday and SmartRecruiters ids cannot be "
                   "guessed from a name (docs/CONFIG.md). A company with errors was not checked "
                   "(network, certificates or a server error), which is not the same as no board."}
    cert = getattr(feeds, "CERT_ERROR", None)
    if cert and any(e["error"] == cert for c in out["companies"] for e in c["errors"]):
        out["network_hint"] = getattr(feeds, "CERT_FIX", None)
    return out


# ---------------------------------------------------------------------------------------------
# cv-import
# ---------------------------------------------------------------------------------------------

def _numbered(text: str) -> tuple:
    lines = text.split("\n")
    return [[i + 1, ln] for i, ln in enumerate(lines[:MAX_LINES])], len(lines) > MAX_LINES, len(lines)


def _write_private(path: str, data: bytes) -> None:
    _atomic_write(path, data)
    os.chmod(path, 0o600)


def cv_import(path: str | None = None, text: str | None = None) -> dict:
    """--path FILE: copy the CV to <config>/cv-source/source.<ext> and extract its text to cv.txt
    (DOCX, TXT, MD); a PDF is copied and answered with needs_read (Claude reads it and sends the
    text back with --stdin). --stdin: the CV text itself, raw or {"text", "from": "pdf"|"paste"}."""
    import hashlib
    import cvtext as CV
    _refuse_example()
    if (path is None) == (text is None):
        raise SetupError("give exactly one of --path FILE or --stdin")
    d = cpath(CV_SOURCE)
    today = _today()
    meta = _read_json(os.path.join(d, CV_META)) if os.path.isdir(d) else None
    meta = meta if isinstance(meta, dict) else {}
    if path is not None:
        src = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(src):
            raise SetupError("no file at %s" % src)
        if os.path.getsize(src) > MAX_CV_BYTES:
            raise SetupError("%s is over 20 MB; export a smaller PDF, DOCX or plain-text file" % src)
        try:
            res = CV.extract(src)
        except CV.CVTextError as e:
            raise SetupError(str(e))
        os.makedirs(cdir(), mode=0o700, exist_ok=True)
        _private_dir(d)
        ext = os.path.splitext(src)[1].lower()
        for old in os.listdir(d):
            if old.startswith("source.") and old != "source" + ext:
                os.remove(os.path.join(d, old))
        dest = os.path.join(d, "source" + ext)
        if os.path.realpath(src) != os.path.realpath(dest):
            with open(src, "rb") as fh:
                _write_private(dest, fh.read())
        meta = {"file_name": os.path.basename(src), "kind": res["kind"], "imported": today,
                "source": dest}
        if res.get("needs_read"):
            try:
                os.remove(os.path.join(d, CV_TEXT))
            except FileNotFoundError:
                pass
            meta.update(needs_read=True, sha256=None)
            _write_private(os.path.join(d, CV_META), _dumps(meta))
            return {"kind": "pdf", "needs_read": True, "source": dest, "file_name": meta["file_name"],
                    "imported": today, "text_path": None,
                    "next": "Read the PDF at source with the Read tool (pages, for more than 10 pages), "
                            "then send its text, verbatim, with cv-import --stdin"}
        body = res["text"] or ""
    else:
        raw = text
        # A PDF waiting for its transcription takes the text as that transcription.
        origin = "pdf" if (meta.get("kind") == "pdf" and meta.get("needs_read")) else "paste"
        if raw.lstrip().startswith("{"):
            try:
                obj = json.loads(raw)
            except ValueError:
                obj = None
            if isinstance(obj, dict) and isinstance(obj.get("text"), str):
                raw = obj["text"]
                origin = str(obj.get("from") or origin).lower()
        if origin not in ("pdf", "paste"):
            raise SetupError("\"from\" must be pdf or paste")
        if len(raw.encode("utf-8")) > MAX_TEXT:
            raise SetupError("the CV text is over 200 KB")
        body = raw
        os.makedirs(cdir(), mode=0o700, exist_ok=True)
        _private_dir(d)
        if origin == "pdf" and meta.get("kind") == "pdf":
            meta = dict(meta, needs_read=False, transcribed=True, imported=meta.get("imported") or today)
        else:
            for old in os.listdir(d):
                if old.startswith("source."):
                    os.remove(os.path.join(d, old))
            meta = {"file_name": "pasted text", "kind": "paste", "imported": today, "source": None}
    body = body.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not body.strip():
        raise SetupError("the CV has no text")
    data = (body + "\n").encode("utf-8")
    tp = os.path.join(d, CV_TEXT)
    _write_private(tp, data)
    digest = hashlib.sha256(data).hexdigest()
    meta["sha256"] = digest
    _write_private(os.path.join(d, CV_META), _dumps(meta))
    lines, truncated, n = _numbered(body)
    return {"kind": meta["kind"], "needs_read": False, "source": meta.get("source"),
            "file_name": meta["file_name"], "imported": meta["imported"], "text_path": tp,
            "sha256": digest, "chars": len(body), "line_count": n, "truncated": truncated,
            "lines": lines,
            "sources_line": "CV source: %s (imported %s)" % (meta["file_name"], meta["imported"])}


NO_CV_TEXT = ("no imported CV text (cv-source/cv.txt): run cv-import first (a PDF: send its text "
              "with cv-import --stdin), so every number in the draft is checked against the CV (F08)")


def _cv_text() -> str | None:
    try:
        with open(cpath(CV_SOURCE, CV_TEXT), encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


# ---------------------------------------------------------------------------------------------
# ledger-stage, ledger-lint, ledger-save
# ---------------------------------------------------------------------------------------------

def _section2_numbers(text: str, cv_text: str | None) -> list:
    """Every §2 line holding a number: [{line, text, numbers, on_cv, user_confirmed}]."""
    out, in2, fence = [], False, None
    for i, ln in enumerate(text.split("\n"), start=1):
        m = _FENCE.match(ln)
        if m:
            fence = None if fence and m.group(1)[0] == fence else (fence or m.group(1)[0])
            continue
        if fence:
            continue
        h = _H2.match(ln)
        if h:
            in2 = h.group(1) == "2"
            continue
        if not in2:
            continue
        nums = _NUMBER.findall(ln)
        if nums:
            out.append({"line": i, "text": ln.strip()[:200], "numbers": nums,
                        "on_cv": None if cv_text is None else all(n in cv_text for n in nums),
                        "user_confirmed": bool(_CONFIRMED.search(ln))})
    return out


def ledger_stage(text: str) -> dict:
    import ledgerfmt as L
    _refuse_example()
    if text.lstrip().startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and isinstance(obj.get("ledger"), str):
            text = obj["ledger"]
    if not text.strip():
        raise SetupError("the draft is empty")
    if len(text.encode("utf-8")) > MAX_TEXT:
        raise SetupError("the draft is over 200 KB")
    text = text.replace("\r\n", "\n").strip("\n") + "\n"
    clear_caches()
    cv = _cv_text()
    if cv is None:
        # The CV text is what F08 checks every §2 number against (ledgerfmt --cv-text): without it
        # an invented metric would stage clean, and save's no-errors gate (S04) would pass it.
        raise SetupError(NO_CV_TEXT)
    d = _private_dir(cpath(SETUP))
    tmp = os.path.join(d, "ledger.input.md")
    _write_private(tmp, text.encode("utf-8"))
    try:
        res = L.stage(tmp, d, "both", cv)
    except L.SaveError as e:
        raise SetupError("%s: %s" % (e.code, e.msg))
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    res["cv_checked"] = cv is not None
    res["numbers"] = _section2_numbers(text, cv)
    res["ledger_path"] = os.path.abspath(S.ledger_path())
    res["ledger_exists"] = os.path.isfile(res["ledger_path"])
    res["next"] = ("fix every error and stage again" if res["errors"] else
                   "Read path and show the user the WHOLE draft and the numbers list; save only after "
                   "an explicit approval the user types after seeing it (ledger-save --approve sha12)")
    return res


def ledger_lint(file: str | None = None, draft: bool = False, cv: bool | None = None) -> dict:
    """cv: None (the default) checks every §2 number against <config>/cv-source/cv.txt whenever
    setup imported a CV (cv_checked true), True requires that text, False skips the check."""
    import ledgerfmt as L
    if file and draft:
        raise SetupError("give --file or --draft, not both")
    clear_caches()
    cv_text = _cv_text() if cv is not False else None
    if cv and cv_text is None:
        raise SetupError("--cv needs an imported CV (cv-import first)")
    path = os.path.abspath(os.path.expanduser(file)) if file else (
        cpath(SETUP, L.DRAFT_NAME) if draft else os.path.abspath(S.ledger_path()))
    if not os.path.isfile(path):
        return {"path": path, "exists": False, "ok": False,
                "errors": [{"code": "F00", "line": 0, "msg": "no ledger at %s" % path}], "warnings": []}
    with open(path, "rb") as fh:
        data = fh.read()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return {"path": path, "exists": True, "ok": False,
                "errors": [{"code": "F00", "line": 0, "msg": "not UTF-8 text"}], "warnings": []}
    res = L.check(text, "both", cv_text)
    bans = [b["term"] for b in S.load_bans(path)]
    low = {b.lower() for b in bans}
    try:
        caps = list(T.load_config("profile.json").get("capability_bans") or [])
    except T.ConfigError:
        caps = []
    return {"path": path, "exists": True, "ok": not res["errors"], "sha12": L.sha12(data),
            "errors": res["errors"], "warnings": res["warnings"], "roles": len(res["roles"]),
            "bans": len(bans), "cv_checked": cv_text is not None,
            "cv_text": cpath(CV_SOURCE, CV_TEXT) if cv_text is not None else None,
            "numbers": _section2_numbers(text, cv_text) if cv_text is not None else None,
            "capability_bans_not_in_section3": [c for c in caps if str(c).lower() not in low]}


def ledger_save(approve: str, replace: bool = False) -> dict:
    import ledgerfmt as L
    _refuse_example()
    if not _SHA12.match(approve or ""):
        raise SetupError("--approve takes the 12-hex sha12 that ledger-stage printed for the draft "
                         "the user approved")
    clear_caches()
    target = os.path.abspath(S.ledger_path())
    cv = _cv_text()
    if cv is None and os.path.isfile(cpath(SETUP, "ledger.draft.md")):
        raise SetupError(NO_CV_TEXT)   # no draft at all: ledgerfmt's S01 says so
    try:
        res = L.save(cpath(SETUP), approve, target, replace, "both", cv)
    except L.SaveError as e:
        raise SetupError("%s: %s" % (e.code, e.msg))
    clear_caches()
    res["ledger_path"] = target
    res["sections"] = sorted(S.ledger_sections(target), key=int)
    res["bans"] = len(S.load_bans(target))
    return res


# ---------------------------------------------------------------------------------------------
# tailor-prep
# ---------------------------------------------------------------------------------------------

_LINKEDIN_IN_QUERY = re.compile(r"(?:https?:)?//(?:[\w-]+\.)*(?:linkedin\.[a-z.]+|lnkd\.in)(?![\w.-])", re.I)


def is_linkedin(url) -> bool:
    """A LinkedIn page, a lnkd.in short link (any subdomain), or a redirect wrapper whose query or
    fragment carries one (a click-tracking link like https://r.example/u?q=https://www.linkedin.com/...)."""
    try:
        u = urlparse(str(url))
        host = (u.hostname or "").lower()
    except ValueError:
        return True
    if host == "lnkd.in" or host.endswith(".lnkd.in") or host == "linkedin.com" or \
            host.endswith(".linkedin.com") or "linkedin." in host:
        return True
    from urllib.parse import unquote
    rest = unquote(unquote((u.query or "") + "#" + (u.fragment or "") + (u.params or "")))
    return bool(_LINKEDIN_IN_QUERY.search(rest))


def _plain_url(url) -> bool:
    try:
        u = urlparse(str(url))
    except ValueError:
        return False
    return u.scheme in ("http", "https") and bool(u.hostname) and not re.search(r"\s", str(url))


# 1.0.1: what job-scan hands cv-tailor as a route (a job URL or ad=<path>) holds only characters no
# shell treats specially: never ' " $ ` ; | & < > \ ( ) { } * ! ? # whitespace or a control or
# non-ASCII character. A stored job link that does not fit is dropped (the user pastes the ad).
# 1.0.1 round 2: and only a link cv-tailor will fetch (its fetchad.url_problem plus handoff.py's route
# shape): https on the default port (no port written at all), a DNS host name, never localhost, a
# local suffix or an IP literal, at most 2048 characters. Anything else would make cv-tailor refuse the
# whole hand-off, so such a job is `paste` instead.
_HANDOFF_URL = re.compile(r"https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9._~%+,=:@/-]*)?")
_HANDOFF_PATH = re.compile(r"/[A-Za-z0-9._~%+,=:@/-]+")
_HANDOFF_HOST = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_HANDOFF_LOCAL = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home.arpa", ".arpa",
                  ".corp", ".home")
HANDOFF_URL_MAX = 2048
UNSAFE_LINK_NOTE = ("this job's stored link is not one cv-tailor fetches (it takes only an https link on the "
                    "standard port to a public host name, with no character a shell would treat "
                    "specially), so it is not handed on: open the job yourself, paste the ad text, and run "
                    "tailor-prep --job-key %s --stdin with that text")


def handoff_url_ok(url) -> bool:
    """A plain job URL that is safe to hand cv-tailor (and any shell it may build) as one token, and
    one cv-tailor fetches (the same rule as its fetchad.url_problem and handoff.py's route shape)."""
    if not (isinstance(url, str) and len(url) <= HANDOFF_URL_MAX and _plain_url(url)
            and _HANDOFF_URL.fullmatch(url)):
        return False
    host = url[len("https://"):].split("/", 1)[0].lower()
    return (bool(_HANDOFF_HOST.fullmatch(host)) and host != "localhost"
            and not host.endswith(_HANDOFF_LOCAL))


def _ad_path(job_key: str) -> str:
    """Where the ad file for cv-tailor goes: <state>/tailor/<K>.txt, or, when that path holds a
    character cv-tailor's one-token ad=<path> or a shell would trip on (a space in "Application
    Support"), a new private folder from tempfile.mkdtemp (random name, mode 0700): never a fixed
    name in a shared temp folder that another user could create first (1.0.1)."""
    import store as ST
    p = ST.spath("tailor", job_key + ".txt")
    if not _HANDOFF_PATH.fullmatch(p):
        base = tempfile.mkdtemp(prefix="job-scan-tailor-")
        p = os.path.join(base, job_key + ".txt")
        if not _HANDOFF_PATH.fullmatch(p):
            raise SetupError("no safe place for the ad file: the state path and the temp folder (%s) both "
                             "hold spaces or shell characters; set TMPDIR to a plain path" % base)
    return p


def tailor_prep(job_key: str, cv_dir: str, ad_text: str | None = None) -> dict:
    """What to hand cv-tailor for one job: route = a Greenhouse URL, ad=<file> (the stored or a
    pasted ad, written to a file here), or another non-LinkedIn job URL; else kind "paste". Never
    returns a LinkedIn URL."""
    import store as ST
    if not _JOB_KEY.match(job_key or ""):
        raise SetupError("--job-key takes a job key from the tracker or the digest")
    clear_caches()
    conn = ST.connect()
    try:
        job = ST.one(conn, "SELECT * FROM jobs WHERE job_key=?", (job_key,))
        if not job:
            raise SetupError(UNKNOWN_JOB % job_key)
        ledger = os.path.abspath(S.ledger_path())
        cvs = os.path.abspath(os.path.expanduser(cv_dir))
        out = {"job_key": job_key, "company": job["company"], "title": job["title"],
               "ledger_path": ledger, "ledger_exists": os.path.isfile(ledger), "cv_dir": cvs,
               "kind": None, "route": None, "ad_file": None, "args": None, "notes": []}
        head = "%s — %s\n%s\n" % (job["title"], job["company"], job["location"] or "")
        if ad_text is not None:
            ad = ad_text.replace("\r\n", "\n").strip()
            if not ad:
                raise SetupError("the pasted ad is empty")
            if len(ad) > MAX_AD_CHARS:
                raise SetupError("the pasted ad is over %d characters" % MAX_AD_CHARS)
            out["kind"] = "ad_file"
            out["source"] = "pasted"
            body = ad
        else:
            body = None
            gh = ST.one(conn, "SELECT source_key FROM postings WHERE job_key=? AND source='greenhouse' "
                              "ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END LIMIT 1", (job_key,))
            m = re.match(r"^gh:([^:]+):(\d+)$", (gh or {}).get("source_key") or "")
            if m and re.fullmatch(r"[A-Za-z0-9_-]+", m.group(1)):
                out.update(kind="url", source="greenhouse",
                           route="https://job-boards.greenhouse.io/%s/jobs/%s" % (m.group(1), m.group(2)))
            else:
                jd = ST.read_jd(job_key)
                if jd.strip():
                    out.update(kind="ad_file", source="stored ad")
                    body = jd.strip()
                else:
                    plain = [x["url"] for x in ST.job_links(conn, job_key)
                             if _plain_url(x.get("url")) and not is_linkedin(x.get("url"))]
                    links = [u for u in plain if handoff_url_ok(u)]
                    if links:
                        out.update(kind="url", source="job link", route=links[0])
                    else:
                        out.update(kind="paste", source=None)
                        out["notes"].append((UNSAFE_LINK_NOTE if plain else LINKEDIN_NOTE) % job_key)
        if body is not None:
            p = _ad_path(job_key)
            ST.write_file(p, head + "\n" + body + "\n")
            out["ad_file"] = p
            out["route"] = "ad=" + p
    finally:
        conn.close()
    if out["route"]:
        parts = [out["route"]]
        for tok, p in (("ledger", ledger), ("cvs", cvs)):
            if not _HANDOFF_PATH.fullmatch(p):
                out["notes"].append("%s path has a space or a shell character, so it is left out of args; "
                                    "cv-tailor finds the same file through the shared resolution order" % tok)
            else:
                parts.append("%s=%s" % (tok, p))
        # Hand-off contract: cv-tailor, after a successful ship, runs link_cmd itself with the
        # shipped PDF's file name appended as the last argument, and reports `Linked: <job_key>`.
        parts.append("job_key=%s" % job_key)
        cmd = link_cmd(job_key)
        if cmd:
            out["link_cmd"] = cmd
            parts.append("link_cmd=" + shlex.quote(cmd))
        else:
            out["notes"].append("jobscan.py's path has a character a shell would expand, so no link_cmd "
                                "is passed; link the CV afterwards with /job-scan link")
        out["args"] = " ".join(parts)
    if not out["ledger_exists"]:
        out["notes"].append("no ledger at %s: run /job-scan setup (or /cv-tailor setup) first" % ledger)
    out["master_exists"] = _master_exists(cvs)
    if not out["master_exists"]:
        out["notes"].append("no master CV page under %s yet: cv-tailor builds one from the ledger on "
                            "this first run and asks you to approve it before it tailors"
                            % os.path.join(cvs, "source"))
    return out


# A path that is literal inside double quotes in bash and zsh: no $ ` \\ " ! or control characters.
_LINK_PATH_BAD = re.compile(r'[$`\\"!\x00-\x1f\x7f]')


def link_cmd(job_key: str) -> str | None:
    """The command prefix cv-tailor runs after a successful ship, with the PDF's file name appended
    as its last argument: python3 "<abs jobscan.py>" link-prep --job-key <K> --cv. --config-dir /
    --state-dir are repeated only when this command was given them. None when a path would expand."""
    js = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobscan.py")
    words = ['python3 "%s" link-prep --job-key %s' % (js, job_key)]
    paths = [js]
    for flag in ("--config-dir", "--state-dir"):
        val = jsconf.CLI_DIRS.get(flag)
        if val:
            words.append('%s "%s"' % (flag, val))
            paths.append(val)
    if not _JOB_KEY.match(job_key or "") or any(_LINK_PATH_BAD.search(p) for p in paths):
        return None
    return " ".join(words) + " --cv"


def _master_exists(cvs: str) -> bool:
    """cv-tailor's master CV page: $CV_TAILOR_MASTER, else <cv_dir>/source/*_Master.html."""
    env = os.environ.get("CV_TAILOR_MASTER")
    if env:
        return os.path.isfile(os.path.expanduser(env))
    import glob
    return bool(glob.glob(os.path.join(glob.escape(cvs), "source", "*_Master.html")))
