"""ops - v1.13: missed scheduled runs, application follow-up and watchlist board suggestions.

- MISSED. run.sh records a scheduled slot that ended with no run at all (no network, a launch
  failure, a session that timed out without starting a run, a launcher stopped before the run
  began) in STATE/MISSED {date, reason, at}, through `jobscan.py record-missed`, outside any run.
  Nothing clears it: a reader ignores a record older than its reference (the latest success for
  `status` and the manual opener, the previous digest for the digest's "Missed:" line).
- Follow-up. An application still at applied/viewed whose latest inbound mail is 14+ days old is
  "waiting on mail". The inbox cannot see calls or LinkedIn messages, so it is never "no reply".
- Board suggestions. Companies with at least 2 open, scored (strong/look/stretch) LinkedIn-only jobs
  that no watchlist board covers. Suggest only: a board joins config/watchlist.json only when
  the user says yes. `--probe` tries the public Greenhouse/Lever/Ashby/Workable board of slugs made
  from the company name only (never from mail text or a link), through feeds.py's fetch helpers.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from collections import Counter

import store as ST
import textnorm as T

MISSED_FILE = "MISSED"
DOW = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def scheduled_at() -> str:
    """profile.json schedule_time ("HH:MM", local), only for the digest's "Missed:" line."""
    v = T.load_config("profile.json").get("schedule_time")
    return v if isinstance(v, str) and re.fullmatch(r"\d{2}:\d{2}", v) else "07:30"


def week_start() -> int:
    """date.weekday() of the first day of profile.json work_week (default Monday): the day the digest
    adds its weekly lines (applications waiting on mail, board candidates)."""
    ww = T.load_config("profile.json").get("work_week") or ["mon"]
    first = str(ww[0]).strip().lower()[:3] if isinstance(ww, list) and ww else "mon"
    return DAY_NAMES.index(first) if first in DAY_NAMES else 0
WAIT_DAYS = 14                  # "Waiting on mail 14+ days"
WAIT_STATUSES = ("applied", "viewed")
SETTLED_MANUAL = ("interviewing", "rejected", "offer", "skipped")
MIN_JOBS = 2                    # a company needs this many open scored LinkedIn-only jobs
SCORED = ("strong", "look", "stretch")
# Comeet needs a uid, Workday a tenant, wdN host and site, SmartRecruiters an exact company id: no
# company name gives them, so those boards are never guessed (v1.14 keeps the probe as it was).
PROBE_ATS = ("greenhouse", "lever", "ashby", "workable")
_PREFIX = {"greenhouse": "gh", "lever": "lv", "ashby": "ab", "workable": "wk", "comeet": "cm",
           "workday": "wd", "smartrecruiters": "sr"}   # posting source_key prefixes (jobscan.PREFIX)
MAX_SLUGS = 3
_SLUG_OK = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_GENERIC_TAIL = frozenset({"software", "technologies", "technology", "systems", "group", "labs", "inc"})


def _generic_tail() -> frozenset:
    """Words a slug guess may drop from a name's end: the generic ones and the search region's
    name ("Zorg Software", "Zorg <Country>" -> zorg)."""
    try:
        words = set(re.findall(r"[a-z0-9]+", T.region()["name"].lower()))
    except Exception:
        words = set()
    return _GENERIC_TAIL | words
# Job aggregators and outsourcing houses are never board candidates: they list other employers' roles,
# so no board of theirs covers those jobs. titles.json company.no_board names them (matched like the
# watchlist: "Acme" also covers "Acme Source"); the words below catch the rest. Board suggestions
# only: job keying keeps using titles.json agencies alone.
NO_BOARD: tuple = ()
NO_BOARD_WORDS = ("hr experts", "outsourc", "placement")


def _one_line(s, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# ---------------------------------------------------------------------------------------------
# Missed scheduled runs
# ---------------------------------------------------------------------------------------------

def record_missed(reason: str) -> dict:
    """STATE/MISSED = {date (local), reason, at (UTC)}. A day whose run is done records nothing."""
    today = ST.today_local()
    if os.path.exists(ST.spath("done", today + ".stamp")):
        return {"recorded": False, "reason": "today's run is done", "missed": None}
    rec = {"date": today, "reason": T.ws_norm(T.scrub_text(reason or ""))[:200] or "unknown", "at": ST.iso()}
    ST.write_json(ST.spath(MISSED_FILE), rec)
    return {"recorded": True, "missed": rec}


def read_missed() -> dict | None:
    m = ST.read_json(ST.spath(MISSED_FILE))
    if not isinstance(m, dict) or ST.parse_iso(m.get("at")) is None:
        return None
    return m


def missed_after(ref_iso) -> dict | None:
    """The MISSED record when it is newer than ref_iso (no ref: any record)."""
    m = read_missed()
    if not m:
        return None
    ref = ST.parse_iso(ref_iso)
    return m if ref is None or ST.parse_iso(m["at"]) > ref else None


def missed_since_success(conn) -> dict | None:
    ok = ST.one(conn, "SELECT finished_at FROM runs WHERE status='success' ORDER BY finished_at DESC LIMIT 1")
    return missed_after((ok or {}).get("finished_at"))


def missed_since_digest(conn) -> dict | None:
    d = ST.one(conn, "SELECT finished_at FROM runs WHERE status='success' AND digest_sent=1 "
                     "ORDER BY finished_at DESC LIMIT 1")
    return missed_after((d or {}).get("finished_at"))


def missed_line(m: dict) -> str:
    """'Missed: Tue 07:30 — no network after 120 s'."""
    try:
        day = DOW[dt.date.fromisoformat(str(m.get("date"))[:10]).weekday()]
    except ValueError:
        day = "?"
    return "Missed: %s %s — %s" % (day, scheduled_at(), _one_line(m.get("reason") or "unknown", 120))


# ---------------------------------------------------------------------------------------------
# Application follow-up
# ---------------------------------------------------------------------------------------------

def waiting_on_mail(conn, days: int = WAIT_DAYS) -> list:
    """What the tracker shows as sent and still at applied/viewed, with no inbound mail for `days`+
    local days, most days first. One item per tracker row: a job and every application linked to it
    (its furthest status, its latest mail), or an application that matches no job. A job the user settled
    on the tracker (interviewing, rejected, offer, skipped) is not waiting."""
    by_job, alone = {}, []
    for a in ST.visible_applications(conn):
        if a.get("job_key"):
            by_job.setdefault(a["job_key"], []).append(a)
        else:
            alone.append(a)
    units = []
    for jk, apps in by_job.items():
        j = ST.one(conn, "SELECT company, app_status, status_manual FROM jobs WHERE job_key=?", (jk,)) or {}
        status = j.get("app_status") or max(apps, key=lambda a: a.get("rank") or 0).get("status")
        if j.get("status_manual") in SETTLED_MANUAL:
            continue
        units.append((jk, j.get("company") or apps[0].get("company"), status, apps))
    for a in alone:
        units.append(("app_" + (a.get("app_key") or ""), a.get("company"), a.get("status"), [a]))
    out = []
    for key, company, status, apps in units:
        if status not in WAIT_STATUSES:
            continue
        f = ST.mail_follow_up(apps)
        n = ST.days_since(f["last_mail_at"]) if f["last_mail_at"] else None
        if n is not None and n >= days:
            out.append({"job_key": key, "company": company or "", "status": status,
                        "last_mail_at": f["last_mail_at"], "days": n})
    out.sort(key=lambda x: (-x["days"], x["company"].lower(), x["job_key"]))
    return out


def waiting_line(items: list, days: int = WAIT_DAYS) -> str:
    """'Waiting on mail 14+ days: 23 · oldest: Example Co (86 d)'."""
    top = items[0]
    return "Waiting on mail %d+ days: %d · oldest: %s (%d d)" % (days, len(items), _one_line(top["company"], 40),
                                                                 top["days"])


# ---------------------------------------------------------------------------------------------
# Board suggestions
# ---------------------------------------------------------------------------------------------

def _key(company_norm) -> str:
    return T.company_match_key(company_norm or "") or (company_norm or "")


def watch_keys(boards) -> set:
    return {k for k in (_key(T.norm_company(b.get("company") or "")) for b in boards or [] if isinstance(b, dict))
            if k}


def on_watchlist(key: str, keys: set) -> bool:
    """Equal match keys (v1.12), or one name extending the other at a word boundary ("Acme" /
    "Acme Networks"), the rule applications use: a doubtful company counts as covered."""
    return key in keys or any(ST._same_co_prefix(key, k) for k in keys)


def unsupported_keys(feeds) -> set:
    """v1.14: match keys of the companies watchlist.json lists under `unsupported` (their board
    exists but the scan cannot read it: a hidden Comeet uid, an ATS it does not read). They are not
    suggested again. Read from the watchlist file feeds reads (feeds.watchlist_path(), or a
    WATCHLIST_PATH attribute); none when feeds names none."""
    path = getattr(feeds, "WATCHLIST_PATH", None)
    if not path and callable(getattr(feeds, "watchlist_path", None)):
        path = feeds.watchlist_path()
    if not path:
        return set()
    try:
        with open(str(path), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set()
    items = data.get("unsupported") if isinstance(data, dict) else None
    out = set()
    for u in items if isinstance(items, list) else []:
        name = u.get("company") if isinstance(u, dict) else u
        if isinstance(name, str):
            out.add(_key(T.norm_company(name)))
    out.discard("")
    return out


def board_candidates(conn, boards, min_jobs: int = MIN_JOBS, skip=()) -> list:
    """Companies with >= min_jobs open, passing, scored LinkedIn-only jobs (an open LinkedIn posting
    and no ATS posting), not on the watchlist, not hidden behind an agency,
    not among `skip` (match keys: unsupported_keys). Database and config only: no network."""
    li = ",".join("'%s'" % s for s in ST.LI_SOURCES)
    ats = ",".join("'%s'" % s for s in ST.ATS_SOURCES)
    jobs = ST.rows(conn, (
        "SELECT j.job_key, j.company, j.company_norm, j.title, j.title_en, j.title_norm, j.bucket, j.fit "
        "FROM jobs j WHERE j.status='open' AND j.passes=1 AND j.bucket IN ('strong','look','stretch') "
        "AND COALESCE(j.agency,0)=0 AND COALESCE(j.company_norm,'')!='' "
        "AND EXISTS (SELECT 1 FROM postings p WHERE p.job_key=j.job_key AND p.source IN (%s) AND p.status='open') "
        "AND NOT EXISTS (SELECT 1 FROM postings p WHERE p.job_key=j.job_key AND p.source IN (%s)) "
        "ORDER BY COALESCE(j.fit,0) DESC, j.job_key") % (li, ats))
    keys = watch_keys(boards)
    agencies = {_key(a) for a in T._company_cfg().get("agencies") or ()}
    try:
        extra = T.load_config("titles.json").get("company", {}).get("no_board") or []
    except Exception:
        extra = []
    agencies |= {_key(T.norm_company(a)) for a in tuple(NO_BOARD) + tuple(x for x in extra if isinstance(x, str))}
    agencies.discard("")
    groups = {}
    for j in jobs:
        k = _key(j["company_norm"])
        if not k or on_watchlist(k, keys) or (skip and on_watchlist(k, set(skip))):
            continue
        # A recruiting agency never has the employer's board: titles.json agencies, also under a
        # longer name ("SQLink Group"), the agency words ("recruit", "staffing", "השמה"), and the
        # aggregators and outsourcing houses of NO_BOARD / NO_BOARD_WORDS.
        if (T.company_flags(j["company"])["agency"] or on_watchlist(k, agencies)
                or any(w in k for w in NO_BOARD_WORDS)):
            continue
        groups.setdefault(k, []).append(j)
    out = []
    for k, js in groups.items():
        if len(js) < min_jobs:
            continue
        names = Counter(j["company"] for j in js if j["company"])
        buckets = Counter(j["bucket"] for j in js)
        out.append({"company": names.most_common(1)[0][0] if names else k, "key": k, "jobs": len(js),
                    "buckets": {b: buckets[b] for b in SCORED if buckets[b]},
                    "best_fit": max((j["fit"] or 0) for j in js),
                    "titles": [j["title_en"] or j["title"] for j in js][:5],
                    "job_keys": [j["job_key"] for j in js]})
    out.sort(key=lambda c: (-c["jobs"], -c["buckets"].get("strong", 0), -c["best_fit"], c["company"].lower()))
    return out


def slug_guesses(company: str) -> list:
    """Board slugs to try, made from the company name alone: the name's Latin letters and digits run
    together, then hyphenated; a web-domain name also without its suffix. At most MAX_SLUGS."""
    cn = T.norm_company(re.sub(r"\([^)]*\)", " ", company or ""))   # "Bob (Formerly Acme)" -> bob
    out = []
    tail = _generic_tail()
    for name in (_key(cn), cn):
        words = re.findall(r"[a-z0-9]+", name or "")
        core = list(words)
        while len(core) > 1 and core[-1] in tail:          # "Zorg Software" -> zorg
            core.pop()
        for s in ("".join(words), "-".join(words), "".join(core)):
            if _SLUG_OK.match(s) and s not in out:
                out.append(s)
    return out[:MAX_SLUGS]


def probe(cands: list, feeds, timeout: float = 10) -> None:
    """Adds `probe` to each candidate: {tried, found: [{ats, slug, jobs, in_region, title_hits}]}. One
    feeds.fetch_all over every guess (its host gate and parallel cap apply); a board counts as found
    when it answers with at least one job. title_hits = the candidate's titles also on that board."""
    plan = []
    for i, c in enumerate(cands):
        for slug in slug_guesses(c["company"]):
            for ats in PROBE_ATS:
                b = dict(feeds.BOARD_DEFAULTS)
                b.update(company="probe %d %s %s" % (i, ats, slug), ats=ats, slug=slug, eu=False)
                plan.append((i, ats, slug, b))
    for c in cands:
        c["probe"] = {"tried": 0, "found": []}
    if not plan:
        return
    postings, health = feeds.fetch_all([b for _, _, _, b in plan], timeout)
    by_board = {}
    for p in postings or []:
        if isinstance(p, dict):   # 'gh:<slug>:<id>' -> the board ('gh', slug)
            parts = str(p.get("source_key") or "").split(":")
            if len(parts) >= 3:
                by_board.setdefault((parts[0], parts[1]), []).append(T.norm_title(p.get("title") or ""))
    for i, ats, slug, b in plan:
        c = cands[i]
        c["probe"]["tried"] += 1
        h = (health or {}).get(b["company"]) or {}
        if not (h.get("ok") and (h.get("total") or 0) > 0):
            err = str(h.get("error") or "")
            # A probe that never reached the board is not "no board here": keep it apart from a 404.
            if err.startswith(("network", "ssl")) or re.fullmatch(r"http (?:429|5\d\d)", err):
                c["probe"].setdefault("errors", []).append({"ats": ats, "slug": slug, "error": err})
            continue
        titles = by_board.get((_PREFIX.get(ats, ats), slug), [])
        mine = [T.norm_title(t) for t in c["titles"]]
        hits = sum(1 for t in mine if any(ST.roles_match(t, x) for x in titles))
        c["probe"]["found"].append({"ats": ats, "slug": slug, "jobs": int(h.get("total") or 0),
                                    "in_region": int(h.get("count") or 0), "title_hits": hits})


def suggest_boards(conn, feeds, limit: int = 20, do_probe: bool = False) -> dict:
    boards = feeds.load_watchlist() or []
    cands = board_candidates(conn, boards, skip=unsupported_keys(feeds))
    shown = cands[:limit]
    if do_probe:
        probe(shown, feeds)
    return {"candidates": shown, "count": len(cands), "shown": len(shown), "watchlist_boards": len(boards),
            "min_jobs": MIN_JOBS, "probed": bool(do_probe),
            "note": "Suggestions only. A board joins watchlist.json only when the user says yes to that "
                    "company; its ats and slug come from a probe hit, never from mail text. Companies the "
                    "watchlist lists as unsupported are not suggested."}


# ---------------------------------------------------------------------------------------------
# The digest's lines just before "Sources:"
# ---------------------------------------------------------------------------------------------

def digest_lines(conn, feeds=None) -> list:
    """A missed scheduled run newer than the previous digest; on the first day of the work week,
    applications waiting on mail 14+ days and the board candidate count (database and config only,
    never the network)."""
    out = []
    m = missed_since_digest(conn)
    if m:
        out.append(missed_line(m))
    if ST.local().weekday() == week_start():
        w = waiting_on_mail(conn)
        if w:
            out.append(waiting_line(w))
        try:
            boards = feeds.load_watchlist() if feeds is not None else None
        except Exception:
            boards = None
        if boards is not None:
            n = len(board_candidates(conn, boards, skip=unsupported_keys(feeds)))
            if n:
                out.append("Board candidates: %d — /job-scan suggest-boards" % n)
    return out
