#!/usr/bin/env python3
"""jobscan - the job-scan CLI (no AI in here: Claude does the judgment, this does the bookkeeping).

    python3 jobscan.py <command> [options] [--config-dir PATH] [--state-dir PATH]

Every command prints exactly one JSON document on stdout and exits 0; an error prints
{"error": "..."} and exits 1. Every command is idempotent: a re-run adds no rows and returns the
same answer (run-start while a run is active returns that run).
"""

from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import glob
import inspect
import json
import os
import re
import shutil
import sys
import time
import traceback

# Never write __pycache__ into the skill folder (a plugin install or a release tree): this script
# runs from there without PYTHONDONTWRITEBYTECODE, by the model and by hooks.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import jsconf  # noqa: E402
import render as R  # noqa: E402
import scoring as S  # noqa: E402
import store as ST  # noqa: E402
import textnorm as T  # noqa: E402


class CliError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse would print usage and exit 2
        raise CliError(message)


def _b1(name: str):
    """Import a B1 module (feeds / alerts) lazily, so every other command works without it."""
    try:
        return __import__(name)
    except ImportError as e:
        raise CliError("module %s.py is not available: %s" % (name, e))


def prof() -> dict:
    return T.load_config("profile.json")


def _owned_in_file(path):
    """The verified location of `path` when it sits directly inside one of job-scan's own payload
    folders, STATE/runs/<run>/in/ or <config>/setup/in/; else None. The parent folder is resolved the
    way the kernel resolves it (realpath on the raw dirname, never a lexical abspath/normpath first,
    so `in/<link>/../x` resolves through the link and is not owned). The file itself may be a link:
    only the link at the returned path is ever removed."""
    try:
        name = os.path.basename(path)
        if not name or name in (".", ".."):
            return None
        d = os.path.realpath(os.path.dirname(path) or ".")
        if os.path.basename(d) != "in":
            return None
        parent = os.path.dirname(d)
        if (os.path.dirname(parent) == os.path.realpath(ST.spath("runs"))
                or parent == os.path.realpath(os.path.join(jsconf.config_dir(), "setup"))):
            return os.path.join(d, name)
        return None
    except (OSError, ValueError, TypeError):
        return None


def _read_in_file(path) -> str:
    """Read a --file payload. A file in job-scan's own in/ folder is deleted once read, whatever the
    outcome: a payload may carry links with sign-in tokens or mail text, and only the scrubbed copy
    _keep_payload writes may stay on disk. A file anywhere else is the user's and is left alone."""
    owned = _owned_in_file(path)
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise CliError("cannot read %s: %s" % (path, e))
    finally:
        if owned:
            try:
                os.unlink(owned)     # the verified location, never the raw path
            except OSError:
                pass


def _run_subdirs(name: str) -> list:
    """runs/<run>/<name> folders that really live inside runs/: a symlinked run folder or
    subfolder is skipped, so a cleanup never removes anything outside the state directory."""
    root = os.path.realpath(ST.spath("runs"))
    out = []
    for d in glob.glob(os.path.join(ST.spath("runs"), "*", name)):
        run = os.path.dirname(d)
        if os.path.islink(run) or os.path.islink(d):
            continue
        if os.path.dirname(os.path.realpath(run)) != root:
            continue
        out.append(d)
    return out


def _remove_in_dirs() -> None:
    """Payload files never outlive a run: run-finish and run-fail remove every runs/*/in/."""
    for d in _run_subdirs("in"):
        shutil.rmtree(d, ignore_errors=True)


def _payload(a, stdin_text):
    if bool(getattr(a, "stdin", False)) == bool(getattr(a, "file", None)):
        raise CliError("pass exactly one of --stdin or --file F")
    if a.file:
        text = _read_in_file(a.file)
    else:
        text = stdin_text if stdin_text is not None else sys.stdin.buffer.read().decode("utf-8")
    try:
        return json.loads(text)
    except ValueError as e:
        raise CliError("payload is not valid JSON: %s" % e)


def _keep_payload(run_id, name: str, data) -> None:
    if not run_id:
        return
    d = ST.run_dir(run_id, "extract")
    n = len(glob.glob(os.path.join(d, name + "-*.json"))) + 1
    # Scrubbed: a payload may carry links with sign-in tokens, which are never stored anywhere.
    ST.write_json(os.path.join(d, "%s-%03d.json" % (name, n)), T.scrub_obj(data))


def ttl_minutes() -> int:
    return int(prof()["lifecycle"].get("run_ttl_min", 45))


def current_flag() -> dict | None:
    """run.flag while the file exists, expired or not: a run's own commands keep working for as
    long as the flag exists (contract v1.1 #4)."""
    f = ST.read_json(ST.flag_path())
    return f if isinstance(f, dict) and _valid_run_id(f.get("run_id")) else None


def _need_run() -> dict:
    f = current_flag()
    if not f:
        raise CliError("no active run: call run-start first")
    return f


# v1.13: a run id names a folder under STATE/runs, so it is checked wherever it comes from (the
# guard's _RUN_ID_OK, the same pattern), and every --dir must resolve inside STATE/runs.
_RUN_ID_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,99}")


def _valid_run_id(rid) -> bool:
    return isinstance(rid, str) and bool(_RUN_ID_OK.fullmatch(rid)) and ".." not in rid


def _runs_subdir(path: str, flag: str = "--dir") -> str:
    """`path` when it resolves (realpath) to a folder inside STATE/runs, else a CliError."""
    base = os.path.realpath(ST.spath("runs"))
    real = os.path.realpath(path)
    if not real.startswith(base + os.sep):
        raise CliError("%s must be a folder inside %s" % (flag, ST.spath("runs")))
    return path


# Commands only a run makes: they keep the run alive even after a long gap (flag present but past
# its expiry). Any other command extends only a still-valid flag, so a stray `status` can never
# revive the flag of a run that died.
RUN_CMDS = frozenset({"collect-ats", "seen-messages", "ingest-capture", "ingest", "pending-labels", "apply-labels",
                      "ledger", "pending-verify", "apply-verify", "tracker-pull", "tracker-export", "digest"})
NO_TOUCH = frozenset({"run-start", "run-finish", "run-fail",
                      "record-missed"})   # v1.13: run.sh's call never extends another run's flag


def touch_run(cmd: str) -> None:
    """Contract v1.1 #4: every call during an active run pushes run.flag.expires_at to now+45 min,
    written atomically (store.write_file is temp file + rename)."""
    if cmd in NO_TOUCH:
        return
    f = current_flag()
    if not f:
        return
    exp = ST.parse_iso(f.get("expires_at"))
    if exp is not None and exp <= ST.now() and cmd not in RUN_CMDS:
        return
    f["expires_at"] = ST.iso(ST.now() + dt.timedelta(minutes=ttl_minutes()))
    ST.write_json(ST.flag_path(), f)


# ---------------------------------------------------------------------------------------------
# run-start
# ---------------------------------------------------------------------------------------------

class SinceDate(str):
    """'YYYY-MM-DD' that also behaves like a date (strftime, isoformat, f'{x:%Y/%m/%d}')."""

    @property
    def date(self) -> dt.date:
        return dt.date.fromisoformat(str(self))

    def strftime(self, fmt):
        return self.date.strftime(fmt)

    def isoformat(self):
        return str(self)

    @property
    def year(self):
        return self.date.year

    @property
    def month(self):
        return self.date.month

    @property
    def day(self):
        return self.date.day

    def __format__(self, spec):
        return self.date.strftime(spec) if "%" in spec else str.__format__(self, spec)


def _since(conn) -> str:
    lc = prof()["lifecycle"]
    last = ST.one(conn, "SELECT started_at FROM runs WHERE status='success' ORDER BY started_at DESC LIMIT 1")
    if last:
        d = ST.local(ST.parse_iso(last["started_at"])).date() - dt.timedelta(days=int(lc.get("since_overlap_days", 1)))
    else:
        d = ST.local().date() - dt.timedelta(days=int(lc.get("baseline_days", 14)))
    return d.isoformat()


STATUS_QUERIES = ("linkedin_status", "ats_status", "interviews", "rejections")
INTERVIEWS_Q = ("(subject:interview OR subject:ראיון) -from:linkedin.com -from:me -from:calendar-notification@google.com "
                "%s-category:promotions %s")


def _widen_status_queries(q: list, since: str, apps_since: str | None) -> list:
    """For an alerts.py without `apps_since` (v1.1): the status queries get after:<apps_since>, and
    the v1.3 `interviews` query is added when missing (contract v1.3 #4)."""
    after_apps = "after:" + (apps_since or since).replace("-", "/")
    out = []
    for x in q:
        if isinstance(x, dict) and apps_since and x.get("name") in STATUS_QUERIES:
            x = dict(x, q=re.sub(r"after:\d{4}/\d{1,2}/\d{1,2}", after_apps, str(x.get("q") or "")))
        out.append(x)
    if not any(isinstance(x, dict) and x.get("name") == "interviews" for x in out):
        try:
            import alerts
            excluded = "".join("-from:%s " % d for d in getattr(alerts, "QUERY_RECRUITER_EXCLUDE", ()))
        except ImportError:
            excluded = ""
        out.append({"name": "interviews", "q": INTERVIEWS_Q % (excluded, after_apps)})
    return out


def _gmail_queries(since: str, apps_since: str | None = None):
    """alerts.gmail_queries(since, apps_since=None): apps_since (earlier than since only during the
    applications backfill) applies to the status queries alone."""
    try:
        import alerts
    except ImportError as e:
        return [], "alerts.py unavailable: %s" % e
    wide = apps_since if (apps_since and apps_since < since) else None
    try:
        try:
            takes_apps = "apps_since" in inspect.signature(alerts.gmail_queries).parameters
        except (TypeError, ValueError):
            takes_apps = False
        if takes_apps:
            q = alerts.gmail_queries(SinceDate(since), apps_since=SinceDate(wide) if wide else None)
        else:   # a v1.1 alerts.py; a TypeError raised inside the current one is a real failure
            q = _widen_status_queries(list(alerts.gmail_queries(SinceDate(since)) or []), since, wide)
        return (q if isinstance(q, list) else []), None
    except Exception as e:
        return [], "alerts.gmail_queries failed: %s" % e


def _new_run_id(conn) -> str:
    base = ST.local().strftime("%Y%m%d-%H%M%S")
    rid, n = base, 1
    while ST.one(conn, "SELECT 1 AS x FROM runs WHERE run_id=?", (rid,)):
        n += 1
        rid = "%s-%d" % (base, n)
    return rid


def queries_file(run_id: str) -> str:
    return os.path.join(ST.run_dir(run_id), "gmail_queries.json")


def _run_payload(conn, run: dict, flag: dict, reason=None, resumed: bool = False) -> dict:
    apps_since = run.get("apps_since") or run["since"]
    q, qwarn = _gmail_queries(run["since"], apps_since)
    if run.get("backfill"):
        # The applications backfill reads the status queries first: if the Gmail cap is reached, it
        # cuts the oldest LinkedIn alerts (results come newest first), not what the user already applied to.
        q = [x for x in q if isinstance(x, dict) and x.get("name") in STATUS_QUERIES] + \
            [x for x in q if not (isinstance(x, dict) and x.get("name") in STATUS_QUERIES)]
    # The guard allows search_threads only with one of these queries, exactly (v1.4).
    ST.write_json(queries_file(run["run_id"]), [x.get("q") for x in q if isinstance(x, dict) and x.get("q")])
    out = {
        "skip": False, "reason": reason, "run_id": run["run_id"], "mode": run["mode"], "since": run["since"],
        "first_run": bool(run["first_run"]), "gmail_queries": q,
        "capture_dir": ST.run_dir(run["run_id"], "capture"),
        # v1.15: JSON payloads (ingest, apply-labels, apply-verify) are written here with the Write
        # tool and passed as --file; the guard allows Write and --file only directly inside it.
        "in_dir": ST.run_dir(run["run_id"], "in"),
        "tracker_url": tracker_url(), "ledger_path": S.ledger_path(), "expires_at": flag.get("expires_at"),
        "session_id": flag.get("session_id"), "recipient": jsconf.recipient(prof()),
        "apps_since": apps_since, "lookback_days": run.get("lookback_days") or None,
        "backfill": bool(run.get("backfill")),
    }
    if qwarn:
        out["warning"] = qwarn
    return out


def _schedule_for_page() -> dict:
    """The profile's time zone, work days and scheduled time, for the tracker page's dates and its
    "no scan since" notice."""
    p = prof()
    days = [str(d).strip().lower()[:3] for d in (p.get("work_week") or ["mon", "tue", "wed", "thu", "fri"])]
    names = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}
    t = str(p.get("schedule_time") or "07:30")
    return {"tz": str(p.get("tz") or "UTC"), "work_days": [names[d] for d in days if d in names],
            "time": t if re.match(r"^\d{1,2}:\d{2}$", t) else "07:30"}


def tracker_url() -> str | None:
    """STATE/tracker_url (written by set-tracker), else profile.json tracker_url; either only when it
    is a claude.ai Artifact URL (1.0.1, jsconf.is_tracker_url)."""
    u = ST.read_text(ST.spath("tracker_url")).strip()
    if not u:
        try:
            c = prof().get("tracker_url")
        except T.ConfigError:
            c = None
        u = c.strip() if isinstance(c, str) else ""
    return u if jsconf.is_tracker_url(u) else None


def _skip(conn, mode: str, reason: str) -> dict:
    return {"skip": True, "reason": reason, "run_id": None, "mode": mode, "since": None,
            "first_run": ST.is_baseline(conn), "gmail_queries": [], "capture_dir": None, "in_dir": None,
            "tracker_url": tracker_url(), "ledger_path": S.ledger_path(), "apps_since": None,
            "lookback_days": None, "backfill": False}


def _hhmm(iso_s) -> str:
    d = ST.parse_iso(iso_s)
    return ST.local(d).strftime("%H:%M") if d else "??:??"


# A Claude Code session id (${CLAUDE_SESSION_ID}) is a UUID. Anything else is refused at run-start:
# the guard would reject the stored id and fail closed, fencing every other session for the run.
_SESSION_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def cmd_run_start(a, stdin_text=None):
    if a.session_id and not _SESSION_UUID.fullmatch(a.session_id):
        raise CliError("--session-id must be this session's id, a UUID (${CLAUDE_SESSION_ID}); got %r"
                       % str(a.session_id)[:60])
    lb = getattr(a, "lookback_days", None)
    if lb is not None:
        if not (1 <= lb <= 31):
            raise CliError("--lookback-days must be a whole number of days from 1 to 31")
        if a.mode == "scheduled":
            raise CliError("a scheduled run never uses --lookback-days (it is for manual runs)")
    try:
        rcpt = jsconf.recipient(prof())
        T.region()   # refuse a locations.json with no search region before anything is collected
    except T.ConfigError as e:
        raise CliError("no config: %s" % e)
    if not rcpt:
        raise CliError("no config: profile.json in %s has no usable \"recipient\" (unset, not one "
                       "address, a placeholder, or the sample profile's own). Run /job-scan setup "
                       "to give your address; a run never mails a placeholder or the sample "
                       "recipient." % T.config_dir())
    conn = ST.connect()
    today = ST.today_local()
    if a.mode == "scheduled":
        # Contract v1.1 #5: a scheduled run skips on the done stamp or a pause, even with a run active.
        reason = None
        if os.path.exists(ST.spath("done", today + ".stamp")):
            reason = "already done today"
        paused = ST.get_meta(conn, "paused_until")
        if paused and paused >= today:
            reason = "paused until %s" % paused
        if reason:
            return _skip(conn, a.mode, reason)
    flag = ST.active_flag()
    if flag:
        run = ST.one(conn, "SELECT * FROM runs WHERE run_id=?", (flag["run_id"],))
        if run:
            # Same --session-id resumes; a different or missing one never takes over the run.
            if a.session_id and flag.get("session_id") == a.session_id:
                flag["expires_at"] = ST.iso(ST.now() + dt.timedelta(minutes=ttl_minutes()))
                ST.write_json(ST.flag_path(), flag)
                return _run_payload(conn, run, flag, reason="active run resumed", resumed=True)
            return _skip(conn, a.mode, "another run is active since %s" % _hhmm(flag.get("started_at")))
    stale = current_flag()
    if stale:
        conn.execute("UPDATE runs SET status='expired', finished_at=? WHERE run_id=? AND status='active'",
                     (ST.iso(), stale["run_id"]))
        # 1.0.1: the abandoned run's sessions read its mail too: they stay post-run fenced.
        _postrun_fence(stale["run_id"], stale, ST.one(conn, "SELECT * FROM runs WHERE run_id=?", (stale["run_id"],)))
        ST.remove(ST.flag_path())
    rid = _new_run_id(conn)
    started = ST.now()
    ttl = ttl_minutes()
    day = dt.date.fromisoformat(today)
    # v1.2 #1: a lookback run reads Gmail from local today - N. v1.3 #4: until one run has finished
    # with it, the status queries reach back apps_backfill_days (90) for the applications history.
    since = (day - dt.timedelta(days=lb)).isoformat() if lb else _since(conn)
    backfill = ST.get_meta(conn, "apps_backfill_done") is None
    back = (day - dt.timedelta(days=int(prof()["lifecycle"].get("apps_backfill_days", 90)))).isoformat()
    apps_since = min(since, back) if backfill else since
    run = {"run_id": rid, "mode": a.mode, "since": since, "first_run": 1 if ST.is_baseline(conn) else 0,
           "lookback_days": lb, "apps_since": apps_since, "backfill": 1 if backfill else 0, "local_date": today}
    flag = {"run_id": rid, "mode": a.mode, "started_at": ST.iso(started),
            "expires_at": ST.iso(started + dt.timedelta(minutes=ttl)), "session_id": a.session_id or None}
    conn.execute("INSERT INTO runs(run_id,mode,status,started_at,expires_at,session_id,since,first_run,local_date,"
                 "lookback_days,apps_since,backfill) VALUES(?,?,'active',?,?,?,?,?,?,?,?,?)",
                 (rid, a.mode, flag["started_at"], flag["expires_at"], flag["session_id"], run["since"],
                  run["first_run"], today, lb, apps_since, run["backfill"]))
    for sub in ("capture", "bodies", "tracker", "extract", "in"):
        ST.run_dir(rid, sub)
    for sub in ("done", "logs", "jd"):
        ST.ensure_dir(ST.spath(sub))
    ST.write_json(ST.flag_path(), flag)
    archived = ST.archive_stale(conn)
    conn.commit()
    out = _run_payload(conn, run, flag)
    out["archived"] = len(archived)
    return out


# ---------------------------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------------------------

# A board's postings carry source_key "<prefix>:<key>:<id>", key = the board's slug (Comeet: its
# uid). v1.14: a Workday slug is "<tenant>/<wdN>/<site>" (slashes kept), a SmartRecruiters slug the
# company identifier.
PREFIX = {"greenhouse": "gh", "lever": "lv", "ashby": "ab", "workable": "wk", "comeet": "cm",
          "workday": "wd", "smartrecruiters": "sr"}


def board_prefix(b: dict) -> str | None:
    ats = str(b.get("ats") or "").lower()
    key = b.get("uid") if ats == "comeet" else b.get("slug")
    if ats in PREFIX and key:
        return "%s:%s:" % (PREFIX[ats], key)
    return None


def _pass_id(run_id) -> str:
    return run_id or "day:" + ST.today_local()


def _board_keys(boards: list) -> list:
    """The name fetch_all keys each board's health by: its company, or "Company (ats)" for a
    second board of one company. This name is also the board's identity in the database."""
    keys, used = [], set()
    for b in boards:
        k = b["company"] if b["company"] not in used else "%s (%s)" % (b["company"], b.get("ats"))
        used.add(k)
        keys.append(k)
    return keys


def _ads_stored(conn) -> frozenset:
    """v1.14: the source_keys whose own job ad is already stored. An ad is stored per job
    (jd/<job_key>.txt, jobs.has_jd/jd_len); postings.desc_len is the longest description that posting
    delivered, and ingest hands every description to _store_jd, which keeps it or already holds a
    longer one. So desc_len > 0 means "this posting's ad is stored", with one query and no jd file
    read. A job whose ad came from elsewhere (LinkedIn, mail, a pasted ad) still gets its board's own
    ad once: usually the full text, and _store_jd keeps the longer."""
    return frozenset(r["source_key"] for r in ST.rows(conn, "SELECT source_key FROM postings WHERE desc_len > 0"))


def _want_detail(stored: frozenset):
    """v1.14: feeds' want_detail(posting) -> bool, asked by the Workday and SmartRecruiters fetchers
    (their lists carry no ad text) before each detail request: yes only for a posting the scan's own
    filter keeps (store.classify_job, on the posting as ingest cleans it) whose ad is not stored yet.
    A posting it declines comes back without an ad. It runs in fetch_all's worker threads, so it
    reads only `stored` (built before the fetch) and config, never the database, and never raises."""
    def want(p) -> bool:
        try:
            q, _ = ST.validate_posting(p)
            if q is None or q["source_key"] in stored:
                return False
            return bool(ST.classify_job(q["title"], q["location"], q["workplace"])["passes"])
        except Exception:
            return False
    return want


def _fetch_all(feeds, boards: list, want_detail):
    """feeds.fetch_all(boards, want_detail=...) (v1.14). A fetch_all that takes no want_detail (a
    feeds.py from before v1.14, or a test's fake) is called as before: only the Workday and
    SmartRecruiters fetchers ask it, and such a module has neither."""
    try:
        params = inspect.signature(feeds.fetch_all).parameters
        takes = "want_detail" in params or any(p.kind == p.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        takes = False
    return feeds.fetch_all(boards, want_detail=want_detail) if takes else feeds.fetch_all(boards)


DETAIL_KEYS = ("wanted", "fetched", "failed", "skipped")


def _sum_details(healths) -> dict:
    """v1.14: health["details"] summed over the boards that report it (Workday, SmartRecruiters): ads
    wanted, fetched, failed, and skipped (past feeds.DETAIL_CAP or the time budget; a later run
    fetches them). All zero when no board reports it."""
    out = dict.fromkeys(DETAIL_KEYS, 0)
    for h in healths:
        d = h.get("details") if isinstance(h, dict) else None
        if not isinstance(d, dict):
            continue
        for k in DETAIL_KEYS:
            try:
                out[k] += max(0, int(d.get(k) or 0))
            except (TypeError, ValueError):
                pass
    return out


WD_FACET_META = "workday_region_facet:"   # meta key prefix + board name: its last good region facet


def cmd_collect_ats(a, stdin_text=None):
    t0 = time.time()
    feeds = _b1("feeds")
    if (prof().get("sources") or {}).get("ats", True) is False:
        return {"skipped": "company boards are turned off (profile.json sources.ats)", "boards": 0,
                "ingested": 0, "failed": [], "took_s": 0.0}
    boards = [b for b in (feeds.load_watchlist() or []) if isinstance(b, dict) and b.get("company")]
    conn = ST.connect()
    keys = _board_keys(boards)
    # A Workday board carries the facet its last good read used (feeds._workday_fetch): with that
    # facet still listed but no value in the region, the board has no region jobs left.
    for i, (b, k) in enumerate(zip(boards, keys)):
        last = ST.get_meta(conn, WD_FACET_META + k) if b.get("ats") == "workday" else None
        if last:
            boards[i] = dict(b, _last_region_facet=last)
    # v1.14: the stored-ad set is read here, before the fetch and in this thread (want_detail runs in
    # fetch_all's workers); no transaction stays open while the boards are read.
    postings, health = _fetch_all(feeds, boards, _want_detail(_ads_stored(conn)))
    health = health or {}
    run_id = ST.active_run_id()
    pid = _pass_id(run_id)
    prefixes = [(board_prefix(b), k) for b, k in zip(boards, keys) if board_prefix(b)]
    by_name = {}
    for b, k in zip(boards, keys):
        by_name.setdefault(T.norm_company(b["company"]), k)

    def board_of(p):
        for pre, k in prefixes:
            if p["source_key"].startswith(pre):
                return k
        ex = p.get("extra") or {}
        return by_name.get(T.norm_company(p.get("company"))) or ex.get("board")

    new_boards = set()
    for k in keys:
        h = ST.one(conn, "SELECT last_ok_at FROM health WHERE source=?", (k,))
        if h is None or not h["last_ok_at"]:
            new_boards.add(k)
    if ST.is_baseline(conn):
        new_boards = set()  # the whole run is a baseline anyway
    st = ST.ingest(conn, postings or [], None, run_id, board_of, new_boards)
    seen = {}
    for p in postings or []:
        if isinstance(p, dict) and p.get("source_key"):
            q, _ = ST.validate_posting(p)
            if q:
                seen.setdefault(board_of(q), set()).add(q["source_key"])
    ok_n, failed, closed, partial = 0, [], [], []
    for b, k in zip(boards, keys):
        h = health.get(k) or {"ok": False, "error": "no result"}
        ok = bool(h.get("ok")) and not h.get("error")
        err = h.get("error") or (None if ok else ("http %s" % h.get("http") if h.get("http") else "failed"))
        ST.update_health(conn, k, "ats", ok, h.get("count"), err, h.get("http"), pid, note=h.get("detail"))
        fac = h.get("facet")
        if ok and b.get("ats") == "workday" and isinstance(fac, dict) and fac.get("values") and fac.get("param"):
            ST.set_meta(conn, WD_FACET_META + k, fac["param"])
        if ok:
            ok_n += 1
            if h.get("partial"):
                # v1.14: a read a few postings short of the board's stated total (feeds._short_list)
                # adds and refreshes postings but counts no misses: nothing closes on it.
                partial.append({"company": k, "detail": h.get("detail")})
            else:
                closed += ST.mark_missing(conn, k, seen.get(k, set()), pid)
        else:
            failed.append({"company": k, "error": err})
    if st["ingested"]:
        ST.relink_applications(conn)
    conn.commit()
    # v1.14: took_s = this call's wall time (it runs with a 10-minute Bash timeout, SKILL R2);
    # details = the Workday/SmartRecruiters ad fetches, summed over their boards.
    out_hint = {}
    if any(f["error"] == getattr(feeds, "CERT_ERROR", None) for f in failed):
        out_hint["network_hint"] = getattr(feeds, "CERT_FIX", None)
    return {"boards": len(boards), "ok": ok_n, "failed": failed, "partial": partial, "new": st["ingested"],
            "seen": st["seen"], "merged": st["merged"], "new_jobs": len(st["new_jobs"]), "closed": len(closed),
            "rejected": len(st["rejected"]), "baseline_boards": sorted(new_boards),
            "details": _sum_details(health.get(k) for k in keys), "took_s": round(max(0.0, time.time() - t0), 1),
            **out_hint}


def cmd_seen_messages(a, stdin_text=None):
    """--ids: comma-separated `threadId:messageId` pairs, one per message search_threads listed
    (v1.13), or bare ids (the older form: a message or thread id). A thread is unseen when ANY of
    its message ids is unprocessed, so a 08:00 alert Gmail threaded under one processed at 06:00 is
    fetched. `unseen` holds thread ids for pairs and the id itself for a bare id, in input order."""
    ids = [i.strip() for i in (a.ids or "").split(",") if i.strip()]
    ids = list(dict.fromkeys(ids))
    conn = ST.connect()
    run, reclassify = _run_row(conn), _reclassifier()
    order, threads = [], {}
    for i in ids:
        if ":" in i:
            t, _, m = i.partition(":")
            t, m = t.strip(), m.strip()
            if not t or not m:
                continue
            threads.setdefault(t, []).append(m)
            order.append(t)
        else:
            order.append(i)
    order = list(dict.fromkeys(order))
    plain = [i for i in order if i not in threads]
    # A lookback run re-reads LinkedIn alerts an older parser left undated; the applications
    # backfill re-reads status mail an older parser read (store.is_stale).
    seen = ST.processed_ids(conn, plain, run, reclassify) if plain else set()
    done = ST.processed_message_ids(conn, [m for ms in threads.values() for m in ms], run, reclassify)
    seen |= {t for t, ms in threads.items() if all(m in done for m in ms)}
    unseen = [i for i in order if i not in seen]
    return {"unseen": unseen, "seen": len(order) - len(unseen)}


def _reclassifier(alerts=None):
    """For the applications backfill: True when mail an older parser filed as recruiter/other
    mail is status mail to the current classifier (read from its stored sender and subject)."""
    if alerts is None:
        try:
            import alerts
        except ImportError:
            return None

    def fn(m):
        try:
            return alerts.classify({"sender": m.get("sender") or "", "subject": m.get("subject") or "",
                                    "snippet": "", "body": ""}) in ST.STATUS_KINDS
        except Exception:
            return False
    return fn


def _owner_addresses() -> set:
    p = prof()
    own = [p.get("recipient")] + list(p.get("own_addresses") or [])
    return {str(x).strip().lower() for x in own if x and str(x).strip()}


def _is_own(m: dict, own: set) -> bool:
    """The user's own message inside a fetched thread (a reply, a forward). Only mail to the user counts
    (v1.3), so it is never classified, parsed or written to a body file."""
    if "SENT" in [str(x).upper() for x in (m.get("labels") or [])]:
        return True
    addr = email.utils.parseaddr(str(m.get("sender") or ""))[1].strip().lower()
    return bool(addr) and addr in own


# Meeting and scheduling links never reach a stored body (v1.3 #8); the job text around them does.
_MEETING_URL = re.compile(
    r"https?://(?:[\w-]+\.)*(?:calendly\.com|meet\.google\.com|zoom\.us|teams\.microsoft\.com|teams\.live\.com|"
    r"webex\.com|whereby\.com|goodtime\.io|modernloop\.io|prelude\.co|cal\.com|savvycal\.com|chilipiper\.com|"
    r"youcanbook\.me|doodle\.com|calendar\.google\.com|calendar\.app\.google|outlook\.office\.com/(?:bookwithme|book)|"
    r"meetings\.hubspot\.com)\S*", re.I)


def _run_row(conn) -> dict | None:
    """The runs row of the run whose flag exists (expired or not)."""
    f = current_flag()
    return ST.one(conn, "SELECT * FROM runs WHERE run_id=?", (f["run_id"],)) if f else None


def _safe_name(s: str) -> str:
    s = str(s or "")
    return s if re.match(r"^[A-Za-z0-9_-]{1,80}$", s) else T.sha16(s)


def _scrubber(alerts):
    """B1's URL scrubber between two passes of the shared token stripper, which also catches
    HTML-escaped (&amp;otpToken=) and re-encoded (amp%3BotpToken=) parameters."""
    def scrub(text: str) -> str:
        text = T.strip_tokens(text)
        try:
            text = alerts.scrub_urls(text)
        except Exception:
            text = T.scrub_text(text)
        return T.strip_tokens(text)
    return scrub


def _deep(obj, fn):
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, list):
        return [_deep(x, fn) for x in obj]
    if isinstance(obj, dict):
        return {k: _deep(v, fn) for k, v in obj.items()}
    return obj


def _scrub_capture_file(path: str, alerts) -> None:
    """A capture that failed to parse is kept for debugging, but never with sign-in tokens in it."""
    scrub = _scrubber(alerts)
    text = ST.read_text(path)
    try:
        out = json.dumps(_deep(json.loads(text), scrub), ensure_ascii=False)
    except ValueError:
        out = scrub(text)
    ST.write_file(path, out)


# alerts.py's LinkedIn application-confirmation parser (v1.3 #1a), under whichever name it has.
APP_PARSERS = ("parse_application", "parse_application_sent", "parse_linkedin_application", "parse_li_application",
               "parse_application_confirmation", "parse_linkedin_confirmation", "parse_applied")
_LI_SENT_SUBJ = re.compile(r"your application was sent to\s+(?P<company>.+?)\s*[.!]?\s*$", re.I)
_LI_APPLIED_ON = re.compile(r"Applied on\s+([A-Z][a-z]+)\s+(\d{1,2}),\s*(\d{4})")
_LI_SIMILAR = re.compile(r"View similar jobs you may be interested in", re.I)


def _app_parser(alerts):
    for name in APP_PARSERS:
        fn = getattr(alerts, name, None)
        if callable(fn):
            return fn
    return None


def _is_event(ev) -> bool:
    return (isinstance(ev, dict) and bool(ev.get("company"))
            and str(ev.get("status") or "").strip().lower() in ST.RANK)


def li_application_from_mail(m: dict) -> dict | None:
    """A LinkedIn 'your application was sent to <Company>' mail (contract v1.3 #1a), read here only
    to complete what alerts.py returned. The applied job is the FIRST job block of the body (title,
    company, location, then View job); the date is 'Applied on <Month D, YYYY>'; everything after
    'View similar jobs you may be interested in' is a suggestion and never an application. With no
    body: a company-level application dated by the email."""
    sm = _LI_SENT_SUBJ.search(T.ws_norm(m.get("subject")))
    if "linkedin.com" not in str(m.get("sender") or "").lower() or not sm:
        return None
    company = sm.group("company").strip()
    out = {"kind": "application_sent", "company": company, "role": None, "li_job_id": None, "status": "applied",
           "date": m.get("date")}
    head = _LI_SIMILAR.split(str(m.get("body") or "").replace("\r\n", "\n"), 1)[0]
    am = _LI_APPLIED_ON.search(head)
    if am:
        try:
            out["date"] = dt.datetime.strptime("%s %s %s" % am.groups(), "%B %d %Y").date().isoformat()
        except ValueError:
            pass
    vm = re.search(r"View job:\s*(\S+)", head)
    if vm:
        jid = T.linkedin_job_id(vm.group(1))
        lines = [ln.strip() for ln in head[:vm.start()].split("\n")
                 if ln.strip() and "http" not in ln and not _LI_SENT_SUBJ.search(ln) and not ln.strip().startswith("-")]
        cn = T.norm_company(company)
        idx = next((i for i in range(len(lines) - 1, 0, -1) if T.norm_company(lines[i]) == cn), None)
        title = lines[idx - 1] if idx else (lines[-3] if len(lines) >= 3 else None)
        out["li_job_id"] = jid
        out["role"] = title
    return out


def _parse_application(alerts, app_parser, m: dict):
    """(event | None, error | None) for one non-alert message: alerts.py's application-confirmation
    parser, then parse_status (ATS confirmations, interviews, rejections). A LinkedIn confirmation
    that came back without its job is completed from the body (li_application_from_mail)."""
    ev, err = None, None
    if app_parser is not None:
        try:
            ev = app_parser(m)
        except Exception as e:
            err = "%s: %s" % (getattr(app_parser, "__name__", "parser"), e)
    if not _is_event(ev):
        try:
            ev = alerts.parse_status(m)
        except Exception as e:
            ev, err = None, "parse_status: %s" % e
    if not _is_event(ev):
        return None, err
    ev = dict(ev)
    if not (ev.get("li_job_id") and ev.get("role")):
        fb = li_application_from_mail(m)
        if fb:
            for k in ("role", "li_job_id"):
                if not ev.get(k) and fb.get(k):
                    ev[k] = fb[k]
            if str(ev.get("status")).lower() == "applied" and fb.get("date"):
                ev["date"] = fb["date"]
            ev.setdefault("kind", "application_sent")
    return ev, err


def cmd_ingest_capture(a, stdin_text=None):
    alerts = _b1("alerts")
    run_id = a.run_id or _need_run()["run_id"]
    if not _valid_run_id(run_id):   # v1.13: never a folder outside STATE/runs
        raise CliError("--run-id must be a run id (letters, digits and _ . : + -, no '..')")
    # v1.13: every parsed *.json in `cap` is deleted below, so --dir stays inside STATE/runs.
    cap = _runs_subdir(a.dir) if a.dir else ST.run_dir(run_id, "capture")
    files = sorted(glob.glob(os.path.join(cap, "*.json")))
    msgs, skipped, parsed_files, failed_files = {}, [], [], []
    srcs, fetched = {}, set()   # v1.13: the captures each message came in; ids a get_thread capture held
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                obj = json.loads(fh.read())
        except (OSError, ValueError):
            skipped.append({"file": os.path.basename(f), "reason": "unreadable JSON"})
            failed_files.append(f)
            continue
        try:
            lst = alerts.parse_gmail_thread(obj) or []
        except Exception as e:
            skipped.append({"file": os.path.basename(f), "reason": "parse_gmail_thread: %s" % e})
            failed_files.append(f)
            continue
        parsed_files.append(f)
        from_thread = not (isinstance(obj, dict) and obj.get("tool_name")) or "get_thread" in str(obj.get("tool_name"))
        for m in lst:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            srcs.setdefault(m["id"], set()).add(f)
            if from_thread:
                fetched.add(m["id"])
            cur = msgs.get(m["id"])
            if cur is None or len(m.get("body") or "") > len(cur.get("body") or ""):
                msgs[m["id"]] = m
    conn = ST.connect()
    baseline = ST.is_baseline(conn)
    run = ST.one(conn, "SELECT * FROM runs WHERE run_id=?", (run_id,)) or {}
    try:   # mail older than the run's own window is backfill: recorded, but not news for the digest
        fresh = ST.local_midnight_utc(dt.date.fromisoformat(run["since"])) if run.get("since") else None
    except ValueError:
        fresh = None
    app_parser = _app_parser(alerts)
    reclassify = _reclassifier(alerts)
    own = _owner_addresses()
    res = {"files": len(files), "messages": len(msgs), "processed": 0, "already_processed": 0, "reread": 0,
           "own_skipped": 0,
           "alerts": {"emails": 0, "jobs": 0, "new": 0, "merged": 0, "zero_job_emails": 0},
           "events": [], "needs_body": [], "unfetched": 0, "skipped": skipped}
    status_items = []
    # v1.13: a message that cannot be processed yet keeps its captures (scrubbed), and its thread
    # goes to needs_body so R4 fetches it once and runs ingest-capture again. Deleting them used to
    # lose alerts in lookback runs.
    keep, needs = set(), []

    def need_body(mid, m):
        keep.update(srcs.get(mid, ()))
        if mid in fetched:   # get_thread already brought it without text: a second fetch would not help
            skipped.append({"msg_id": mid, "reason": "no text in the fetched thread"})
        else:
            needs.append(str(m.get("thread_id") or mid))

    for mid, m in sorted(msgs.items(), key=lambda kv: str(kv[1].get("date") or "")):
        prev = ST.one(conn, "SELECT * FROM messages WHERE msg_id=? AND processed_at IS NOT NULL", (mid,))
        if prev and not ST.is_stale(prev, run, reclassify):
            res["already_processed"] += 1
            continue
        res["reread"] += 1 if prev else 0
        if _is_own(m, own):
            ST.mark_message(conn, m, "own", run_id, "own message", redact_subject=ST.OWN_SUBJECT)
            res["own_skipped"] += 1
            continue
        try:
            kind = alerts.classify(m) or "other"
        except Exception as e:
            skipped.append({"msg_id": mid, "reason": "classify: %s" % e})
            keep.update(srcs.get(mid, ()))
            continue
        body = str(m.get("body") or "")
        if kind == "linkedin_alert":
            if not body.strip():
                need_body(mid, m)
                continue
            try:   # v1.2 #2: the alert email's date dates its jobs
                parsed = alerts.parse_linkedin_alert(body, msg_date=m.get("date")) or {}
            except TypeError:
                parsed = alerts.parse_linkedin_alert(body) or {}
            mdate = ST.iso_or_none(m.get("date"))
            jobs = []
            for j in parsed.get("jobs") or []:
                if isinstance(j, dict):
                    j = dict(j, source="linkedin_alert")
                    ex = dict(j.get("extra") or {})
                    ex.setdefault("alert", parsed.get("alert_name"))
                    ex.setdefault("saved_search_id", parsed.get("saved_search_id"))
                    if not j.get("posted_at") and mdate:
                        j["posted_at"] = mdate
                        ex["date_source"] = "alert_email"
                    elif j.get("posted_at"):
                        ex.setdefault("date_source", "alert_email")
                    j["extra"] = ex
                    jobs.append(j)
            st = ST.ingest(conn, jobs, "linkedin_alert", run_id)
            res["alerts"]["emails"] += 1
            res["alerts"]["jobs"] += len(jobs)
            res["alerts"]["new"] += st["ingested"]
            res["alerts"]["merged"] += st["merged"]
            if not jobs:
                res["alerts"]["zero_job_emails"] += 1
            ST.mark_message(conn, m, kind, run_id, "alert: %d jobs" % len(jobs))
            res["processed"] += 1
            continue
        # v1.3 #1: application confirmations, interviews and rejections, from any sender but a job
        # board; a job recommendation ("this job is a match") is not an application.
        ev = None
        if kind != "board_alert":
            ev, err = _parse_application(alerts, app_parser, m)
            if err:
                skipped.append({"msg_id": mid, "reason": err})
        if ev:
            status_items.append((m, kind, ev))
            continue
        if kind in ST.STATUS_KINDS:
            ST.mark_message(conn, m, kind, run_id, "status: none", redact_subject="Status mail")
        elif kind in ("board_alert", "recruiter"):
            if not body.strip():
                if kind == "recruiter":
                    # R3 left it unfetched on purpose (plainly not job mail, or the Gmail cap): it stays
                    # unprocessed, so a later run offers it again, and it is never fetched from here.
                    res["unfetched"] += 1
                else:
                    need_body(mid, m)
                continue
            path = os.path.join(ST.run_dir(run_id, "bodies"), _safe_name(mid) + ".txt")
            head = "From: %s\nSubject: %s\nDate: %s\n\n" % (T.ws_norm(m.get("sender")), T.ws_norm(m.get("subject")),
                                                            m.get("date") or "")
            ST.write_file(path, _MEETING_URL.sub("[meeting link]", _scrubber(alerts)(head + body)))
            ST.mark_message(conn, m, kind, run_id, "needs_extraction", body_path=path)
        else:
            ST.mark_message(conn, m, kind, run_id, "ignored", redact_subject=ST.IGNORED_SUBJECT)
        res["processed"] += 1
    # Events that name a role or a LinkedIn job go first, so a company-level one ("viewed by X")
    # attaches to the application it is about (v1.3 #2); within each group, oldest first.
    status_items.sort(key=lambda it: (0 if (it[2].get("role") or it[2].get("li_job_id")) else 1,
                                      ST.iso_or_none(it[2].get("date")) or ST.iso_or_none(it[0].get("date")) or ""))
    for m, kind, ev in status_items:
        r = ST.record_application(conn, ev, m, run_id, baseline, fresh)
        if r:
            res["events"].append(r)
        ST.mark_message(conn, m, kind, run_id, "status: %s" % (r["status"] if r else "none"),
                        redact_subject=ST.subject_short(r["kind"], r["company"], r["role"] or "") if r else "Status mail")
        res["processed"] += 1
    link = ST.relink_applications(conn)
    res["applications"] = {"recorded": len([e for e in res["events"] if not e.get("duplicate")]),
                           "matched_jobs": link["linked"]}
    if res["alerts"]["emails"]:
        ok = res["alerts"]["zero_job_emails"] == 0
        ST.update_health(conn, "linkedin_alerts", "mail", ok, res["alerts"]["jobs"], None if ok else "parser",
                         None, _pass_id(run_id), note="%d emails" % res["alerts"]["emails"])
    res["needs_extraction"] = [
        {"msg_id": r["msg_id"], "kind": r["kind"], "sender": r["sender"], "subject": r["subject"], "date": r["date"],
         "body_path": r["body_path"]}
        for r in ST.rows(conn, "SELECT * FROM messages WHERE run_id=? AND kind IN ('board_alert','recruiter') "
                               "AND extracted=0 AND body_path IS NOT NULL ORDER BY date", (run_id,))]
    conn.commit()
    # Only after the commit: a parsed capture is deleted (it holds raw sign-in tokens); one that
    # failed to parse, or that holds a message still waiting for its text or a classify retry
    # (v1.13), is kept, rewritten with every token scrubbed.
    kept = [f for f in parsed_files if f in keep]
    for f in parsed_files:
        if f not in keep:
            ST.remove(f)
    for f in failed_files + kept:
        _scrub_capture_file(f, alerts)
    res["needs_body"] = list(dict.fromkeys(needs))
    res["deleted"] = len(parsed_files) - len(kept)
    res["kept_scrubbed"] = len(failed_files) + len(kept)
    return res


def cmd_ingest(a, stdin_text=None):
    if a.source not in ST.INGEST_SOURCES:
        raise CliError("unknown source '%s' (one of %s)" % (a.source, ", ".join(ST.INGEST_SOURCES)))
    data = _payload(a, stdin_text)
    if isinstance(data, dict):
        data = data.get("postings") or data.get("jobs") or [data]
    if not isinstance(data, list):
        raise CliError("expected a JSON list of postings")
    conn = ST.connect()
    run_id = ST.active_run_id()
    _keep_payload(run_id, "ingest-" + a.source, data)
    st = ST.ingest(conn, data, a.source, run_id)
    if st["ingested"]:
        ST.relink_applications(conn)   # a new posting may be the job the user already applied to
    conn.commit()
    out = {"ingested": st["ingested"], "merged": st["merged"], "seen": st["seen"], "rejected": st["rejected"],
           "new_jobs": len(st["new_jobs"])}
    return out


# ---------------------------------------------------------------------------------------------
# Labels and the strict check
# ---------------------------------------------------------------------------------------------

FAMILY_ORDER = "CASE family WHEN 'ai_lead' THEN 0 WHEN 'tl' THEN 0 WHEN 'em' THEN 0 WHEN 'architect' THEN 1 " \
               "WHEN 'senior_ic' THEN 2 ELSE 3 END"
TIER_ORDER = "CASE tier WHEN 'core' THEN 0 WHEN 'remote_local' THEN 0 WHEN 'edge' THEN 1 ELSE 2 END"


def _backlog_room(conn, run: dict | None) -> int | None:
    """v1.14: how many more backlog jobs this run may label for the first time; None = no cap
    (outside a run). A scheduled run has about 40 minutes, and a new board's first fetch can put
    hundreds of jobs in the backlog, so a run labels at most `limits.backlog_labels` of them. Every
    backlog job labeled since the run started counts, a relabel included (it costs the same time);
    relabels and jobs outside the backlog are never held back."""
    if not run or not run.get("started_at"):
        return None
    try:
        cap = max(0, int(prof()["limits"].get("backlog_labels", 30)))
    except (TypeError, ValueError):
        cap = 30
    done = ST.one(conn, "SELECT COUNT(*) AS n FROM jobs WHERE backlog=1 AND labeled_at IS NOT NULL "
                        "AND labeled_at >= ?", (run["started_at"],))["n"]
    return max(0, cap - done)


def cmd_pending_labels(a, stdin_text=None):
    conn = ST.connect()
    run = _run_row(conn)
    if ST.mark_recent(conn, run):
        conn.commit()
    lim = a.limit if a.limit is not None else prof()["limits"]["labels"]
    n = int(prof()["limits"].get("jd_excerpt", 1500))
    room = _backlog_room(conn, run)
    out = []
    # v1.13: jobs labeled before their ad arrived (relabel=1, set by store.queue_relabel) come first,
    # with the ad; their old labels stay until apply-labels replaces them.
    # v1.2 #4: then recent jobs, then the rest outside the backlog, then the backlog.
    for j in ST.rows(conn, "SELECT * FROM jobs WHERE status='open' AND passes=1 AND (labels_json IS NULL "
                           "OR (COALESCE(relabel,0)=1 AND has_jd=1)) "
                           "ORDER BY CASE WHEN labels_json IS NOT NULL THEN 0 ELSE 1 END, "
                           "CASE WHEN recent_at IS NOT NULL THEN 0 ELSE 1 END, backlog, %s, %s, "
                           "first_seen DESC LIMIT ?" % (FAMILY_ORDER, TIER_ORDER), (lim,)):
        if room is not None and j["backlog"] and not j["labels_json"]:
            if room <= 0:
                break   # backlog first labels sort last: nothing after this row is outside the backlog
            room -= 1
        jd = ST.read_jd(j["job_key"]) if j["has_jd"] else ""
        out.append({"job_key": j["job_key"], "title": j["title"], "company": j["company"], "location": j["location"],
                    "tier": j["tier"], "family": j["family"], "jd_excerpt": jd[:n],
                    "applied_before": ST.applied_before(conn, j["company_norm"]),
                    "level": j["level"], "function": j["function"], "workplace": j["workplace"],
                    "backlog": bool(j["backlog"]), "relabel": bool(j["labels_json"])})
    return out


def _num01(v, field):
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError("%s must be a number 0-1" % field)
    if not (0.0 <= f <= 1.0):
        raise ValueError("%s must be within 0-1" % field)
    return f


def cmd_apply_labels(a, stdin_text=None):
    data = _payload(a, stdin_text)
    if isinstance(data, dict):
        data = data.get("labels") or [data]
    if not isinstance(data, list):
        raise CliError("expected a JSON list of labels")
    conn = ST.connect()
    _keep_payload(ST.active_run_id(), "labels", data)
    done, rejected, zeroed = [], [], 0
    for i, it in enumerate(data):
        try:
            if not isinstance(it, dict):
                raise ValueError("not an object")
            jk = str(it.get("job_key") or "")
            job = ST.one(conn, "SELECT job_key, has_jd FROM jobs WHERE job_key=?", (jk,))
            if not job:
                raise ValueError("unknown job_key")
            role = str(it.get("role") or "").strip().upper()
            if role not in S.ROLES:
                raise ValueError("role must be one of %s" % "|".join(S.ROLES))
            bl = it.get("blockers")
            if bl is None:
                bl = []
            elif isinstance(bl, str):
                bl = [bl]  # contract v1.1 #16: never iterate a string into characters
            elif not isinstance(bl, list):
                raise ValueError("blockers must be a list of strings")
            labels = {
                "role": role,
                "level": T.ws_norm(T.scrub_text(it.get("level")))[:30],
                "function": T.ws_norm(T.scrub_text(it.get("function")))[:30],
                "stack_match": _num01(it.get("stack_match", 0), "stack_match"),
                "domain_match": _num01(it.get("domain_match", 0), "domain_match"),
                "blockers": [T.ws_norm(T.scrub_text(b))[:120] for b in bl if T.ws_norm(T.scrub_text(b))][:6],
                # v1.13: whether the job had an ad when it was labeled. Without one, stack_match is
                # 0 (rubric section 2): the ad's technologies are unknown, so none can match.
                "had_jd": bool(job["has_jd"]),
            }
            if not job["has_jd"] and labels["stack_match"]:
                labels["stack_match"] = 0.0
                zeroed += 1
            conn.execute("UPDATE jobs SET labels_json=?, labeled_at=?, title_en=?, why=?, relabel=0 WHERE job_key=?",
                         (json.dumps(labels, ensure_ascii=False, sort_keys=True), ST.iso(),
                          T.ws_norm(T.scrub_text(it.get("title_en")))[:200] or None,
                          T.ws_norm(T.scrub_text(it.get("why")))[:300], jk))
            done.append(ST.refresh_fit(conn, jk))
        except ValueError as e:
            rejected.append({"index": i, "job_key": it.get("job_key") if isinstance(it, dict) else None,
                             "reason": str(e)})
    conn.commit()
    return {"labeled": len(done), "rejected": rejected, "jobs": done, "stack_zeroed_no_ad": zeroed}


def cmd_ledger(a, stdin_text=None):
    secs = [s.strip() for s in (a.sections or "2,3,5").split(",") if s.strip()]
    try:
        text = S.ledger_text(secs)
    except OSError as e:
        raise CliError("cannot read the ledger %s: %s" % (S.ledger_path(), e))
    if a.raw:
        return {"__raw__": text}
    return {"path": S.ledger_path(), "sections": secs, "chars": len(text), "text": text}


def cmd_pending_verify(a, stdin_text=None):
    conn = ST.connect()
    p = prof()
    lim = a.limit if a.limit is not None else p["limits"]["verify"]
    per = int(p["limits"].get("requirements_per_job", 30))
    out = []
    if ST.mark_recent(conn, _run_row(conn)):
        conn.commit()
    # Recent jobs first (a lookback digest lists them); jobs the user already applied to last.
    # v1.10 #5: a job queued by `requeue-verify` (reverify=1) is handed out like an unchecked one; its
    # old verify_json stays until apply-verify replaces it, so its score never jumps meanwhile.
    # v1.13: a job waiting for new labels from its ad (relabel=1) waits here too: its fit0 is blind.
    for j in ST.rows(conn, "SELECT * FROM jobs WHERE status='open' AND passes=1 AND labels_json IS NOT NULL "
                           "AND COALESCE(relabel,0)=0 "
                           "AND has_jd=1 AND (verify_json IS NULL OR reverify=1) AND verify_skipped=0 AND fit0 >= ? "
                           "ORDER BY CASE WHEN app_key IS NOT NULL THEN 1 ELSE 0 END, "
                           "CASE WHEN recent_at IS NOT NULL THEN 0 ELSE 1 END, backlog, fit0 DESC, first_seen DESC",
                     (p["thresholds"]["look"],)):
        if len(out) >= lim:
            break
        reqs = S.requirements_from_jd(ST.read_jd(j["job_key"]), per)
        if not reqs:
            conn.execute("UPDATE jobs SET verify_skipped=1, reverify=0 WHERE job_key=?", (j["job_key"],))
            continue
        out.append({"job_key": j["job_key"], "title": j["title_en"] or j["title"], "company": j["company"],
                    "requirements": reqs, "fit0": j["fit0"], "jd_path": ST.jd_path(j["job_key"]),
                    "recheck": bool(j["verify_json"])})
    conn.commit()
    return out


def cmd_apply_verify(a, stdin_text=None):
    data = _payload(a, stdin_text)
    if isinstance(data, dict):
        data = data.get("jobs") or [data]
    if not isinstance(data, list):
        raise CliError("expected a JSON list of {job_key, items}")
    try:
        s2 = S.section2_norm()
    except (OSError, ValueError) as e:
        raise CliError("cannot audit without ledger section 2: %s" % e)
    bans = S.load_capability_bans()     # v1.10 #1: capability bans only, never section-3 wording rules
    min_q = int(prof()["limits"].get("min_quote_chars", 12))
    per = int(prof()["limits"].get("requirements_per_job", 30))
    conn = ST.connect()
    _keep_payload(ST.active_run_id(), "verify", data)
    jobs, rejected = [], []
    for i, ent in enumerate(data):
        jk = ent.get("job_key") if isinstance(ent, dict) else None
        if not jk or not ST.one(conn, "SELECT 1 AS x FROM jobs WHERE job_key=?", (jk,)):
            rejected.append({"index": i, "job_key": jk, "reason": "unknown job_key"})
            continue
        items = ent.get("items")
        if not isinstance(items, list) or not items:
            rejected.append({"index": i, "job_key": jk, "reason": "no items"})
            continue
        # Contract v1.1 #3: the share is over the FULL list pending-verify hands out (same parser,
        # same job ad); a requirement that was not submitted counts as absent.
        full = S.requirements_from_jd(ST.read_jd(jk), per) if ST.one(
            conn, "SELECT has_jd FROM jobs WHERE job_key=?", (jk,))["has_jd"] else []
        res = S.audit_items(items, s2, bans, min_q, full_reqs=full)
        verify = {"items": res["items"], "share_confirmed": res["share_confirmed"],
                  "hard_gate_missing": res["hard_gate_missing"], "audited_at": ST.iso(),
                  "requirements": len(res["items"]), "not_submitted": res["not_submitted"]}
        conn.execute("UPDATE jobs SET verify_json=?, verified_at=?, share_confirmed=?, hard_gate_missing=?, match=?, "
                     "gap=?, reverify=0 WHERE job_key=?",
                     (json.dumps(verify, ensure_ascii=False), verify["audited_at"], res["share_confirmed"],
                      1 if res["hard_gate_missing"] else 0, res["match"], res["gap"], jk))
        f = ST.refresh_fit(conn, jk)
        jobs.append({"job_key": jk, "fit0": f.get("fit0"), "fit": f.get("fit"), "bucket": f.get("bucket"),
                     "share_confirmed": res["share_confirmed"], "hard_gate_missing": res["hard_gate_missing"],
                     "downgraded": res["downgraded"], "not_submitted": res["not_submitted"],
                     "unmatched": res["unmatched"], "match": res["match"], "gap": res["gap"],
                     "items": res["items"]})
    conn.commit()
    return {"jobs": jobs, "rejected": rejected, "bans_loaded": len(bans), "capability_bans": len(bans)}


# ---------------------------------------------------------------------------------------------
# Tracker
# ---------------------------------------------------------------------------------------------

_JK = re.compile(r"^[0-9a-f]{16}$")


def _status_docs(obj, stem: str | None = None):
    """Yield (job_key, data) from whatever shape an ArtifactData `list` saved."""
    if isinstance(obj, list):
        for x in obj:
            yield from _status_docs(x)
        return
    if not isinstance(obj, dict):
        return
    for key in ("documents", "docs", "items", "results", "rows", "records"):
        if isinstance(obj.get(key), list):
            for x in obj[key]:
                yield from _status_docs(x)
            return
    coll = obj.get("collection")
    if coll is not None and str(coll) != "status":
        return
    if "jobs" in obj and "seq" in obj:
        return  # a runs/ doc
    data = None
    for key in ("data", "value", "doc", "fields"):
        if isinstance(obj.get(key), dict):
            data = obj[key]
            break
    if data is None:
        data = obj
    did = None
    for key in ("doc_id", "id", "key", "_id", "docId", "name"):
        if obj.get(key):
            did = str(obj[key])
            break
    did = (did or stem or "").split("/")[-1]
    if _JK.match(did) and _is_status_doc(data):
        yield did, data
        return
    if did == "" or not _JK.match(did):
        for k, v in obj.items():
            if _JK.match(str(k)) and isinstance(v, dict) and _is_status_doc(v):
                yield str(k), v


def _is_status_doc(d: dict) -> bool:
    """A status doc has a status, or (v1.13) only an ad the user pasted on a row the user never gave one."""
    return isinstance(d.get("status"), str) or isinstance(d.get("ad"), str)


PASTED_AD_MIN = 200       # a shorter text is not taken as the job's ad
PASTED_AD_MAX = 20000     # the page's cap; store._clean_desc cuts to description_chars as well


def _pull_ad(conn, job_key: str, text: str) -> str:
    """v1.13: the ad the user pasted on the tracker (field `ad` of status/<job_key>). Untrusted text like
    every ad: cleaned by store._clean_desc (URL queries and tokens scrubbed, cut to
    description_chars) and stored by store._store_jd, the one function that stores a job's ad (it
    queues the relabel and the strict check), then refresh_fit. A run never writes `status`, so the
    page keeps the field: meta pasted_ads holds the hash of each paste already read, and the same
    text is never imported twice. -> stored | unchanged | too_short | kept_longer | unknown"""
    seen = {}
    try:
        seen = json.loads(ST.get_meta(conn, "pasted_ads") or "{}")
    except ValueError:
        pass
    seen = seen if isinstance(seen, dict) else {}
    h = T.sha16(text)
    if seen.get(job_key) == h:
        return "unchanged"
    job = ST.one(conn, "SELECT * FROM jobs WHERE job_key=?", (job_key,))
    if not job:
        return "unknown"
    desc = ST._clean_desc(text[:PASTED_AD_MAX])
    if len(desc) < PASTED_AD_MIN:
        result = "too_short"
    elif ST._store_jd(conn, job, desc):
        if job.get("labels_json"):
            ST.refresh_fit(conn, job_key)
        result = "stored"
    else:
        result = "kept_longer"     # the stored ad is at least as long
    seen[job_key] = h
    ST.set_meta(conn, "pasted_ads", json.dumps(seen, sort_keys=True))
    return result


def cmd_tracker_pull(a, stdin_text=None):
    if a.dir:
        _runs_subdir(a.dir)   # v1.13: the pull folder lives in a run's folder (SKILL R7b: RUN_DIR/pull)
    if not a.dir or not os.path.isdir(a.dir):
        # Contract v1.1 #15: nothing saved (no tracker yet, or an empty list) is zero docs.
        return {"files": 0, "docs": 0, "updated": 0, "unknown": [], "invalid": 0}
    conn = ST.connect()
    files = sorted(glob.glob(os.path.join(a.dir, "**", "*.json"), recursive=True))
    found, updated, unknown, invalid = 0, 0, [], 0
    ads = {"stored": [], "unchanged": 0, "too_short": 0, "kept_longer": 0, "unknown": 0}
    for f in files:
        obj = ST.read_json(f)
        if obj is None:
            continue
        stem = os.path.splitext(os.path.basename(f))[0]
        for jk, data in _status_docs(obj, stem):
            found += 1
            ad = data.get("ad")
            if isinstance(ad, str) and ad.strip():
                r = _pull_ad(conn, jk, ad)
                if r == "stored":
                    ads["stored"].append(jk)
                else:
                    ads[r] += 1
            st = str(data.get("status") or "").strip().lower()
            if not st and isinstance(ad, str):
                continue   # v1.13: only an ad, on a row the user never gave a status
            if st not in ST.MANUAL_STATUSES:
                invalid += 1
                continue
            job = ST.one(conn, "SELECT status_manual, status_note, status_updated_at FROM jobs WHERE job_key=?", (jk,))
            if not job:
                unknown.append(jk)
                continue
            upd = ST.iso_or_none(data.get("updated_at")) or ST.iso()
            note = T.ws_norm(data.get("note"))[:500]
            if job["status_updated_at"] and upd < job["status_updated_at"]:
                continue
            if (job["status_manual"], job["status_note"] or "") != (st, note):
                conn.execute("UPDATE jobs SET status_manual=?, status_note=?, status_updated_at=? WHERE job_key=?",
                             (st, note, upd, jk))
                updated += 1
    conn.commit()
    return {"files": len(files), "docs": found, "updated": updated, "unknown": unknown[:50], "invalid": invalid,
            "ads": ads}


EXPORTABLE = "status='open' AND passes=1 AND bucket IS NOT NULL"
# v1.13: an ORDER BY term: strictly checked jobs before unchecked ones (inside a bucket). An unchecked
# job keeps min(fit0, 74) with no strict-check penalty, so by fit alone it outranks checked jobs.
CHECKED_FIRST = "CASE WHEN verify_json IS NOT NULL THEN 0 ELSE 1 END"


def cmd_tracker_export(a, stdin_text=None):
    flag = _need_run()
    run_id = flag["run_id"]
    conn = ST.connect()
    p = prof()
    max_bytes = int(a.max_bytes or os.environ.get("JOBSCAN_DOC_BYTES") or p["limits"].get("doc_bytes", 200000))
    run = ST.one(conn, "SELECT * FROM runs WHERE run_id=?", (run_id,)) or {"first_run": 0}
    ST.mark_recent(conn, run)
    ST.relink_applications(conn)
    rows_out, marks = [], []
    counts = {"strong": 0, "look": 0, "stretch": 0, "open": 0}
    # Exported: every open, passing, scored job, plus (v1.3 #5) every job the user already applied to,
    # whatever its score or state: Already sent holds every application.
    for j in ST.rows(conn, "SELECT * FROM jobs WHERE (%s) OR app_key IS NOT NULL ORDER BY fit DESC, first_seen"
                     % EXPORTABLE):
        if j["status"] == "open" and j["passes"] and j["bucket"]:
            counts["open"] += 1
            counts[j["bucket"]] = counts.get(j["bucket"], 0) + 1
        if j["app_key"]:
            counts["sent"] = counts.get("sent", 0) + 1
        if j["recent_at"]:
            counts["recent"] = counts.get("recent", 0) + 1
        row = ST.job_row(conn, j)
        h = T.sha16(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if j["exported_state"] != h:
            rows_out.append(ST.add_mail_age(row))   # v1.13: days_since_mail stays out of the hash
            marks.append((j["job_key"], h))
    # Contract v1.1 #14: a job that was exported and has since fallen out (fit below 45, or filtered
    # out) is exported ONCE more with bucket "below"; `closed` lists only postings that really closed.
    below_marks = []
    for j in ST.rows(conn, "SELECT * FROM jobs WHERE status='open' AND exported_state IS NOT NULL "
                           "AND exported_state NOT IN ('closed','below') AND NOT (%s) AND app_key IS NULL "
                           "ORDER BY job_key" % EXPORTABLE):
        row = ST.job_row(conn, j)
        row["bucket"] = "below"
        rows_out.append(row)
        below_marks.append(j["job_key"])
        counts["below"] = counts.get("below", 0) + 1
    # `closed`: postings that really closed, plus jobs archived after 30 days unseen (the page
    # archives both). A job the user applied to stays a sent row (flag "closed") instead.
    closed = [r["job_key"] for r in ST.rows(
        conn, "SELECT job_key FROM jobs WHERE status IN ('closed','archived') AND exported_state IS NOT NULL "
              "AND exported_state!='closed' AND app_key IS NULL ORDER BY job_key")]
    # v1.5 rebuild: app_ rows from before it leave the page, except one an application still has
    # (it is exported again below and stays).
    live = {"app_" + x["app_key"] for x in ST.visible_applications(conn) if not x["job_key"]}
    closed += [k for k in ST.retired_app_keys(conn) if k not in live]
    # v1.3 #5: an application that matches no job is a row of its own (job_key "app_" + app_key). One
    # already on the tracker that now matches a job is sent once more flagged "merged" (the job row,
    # flagged "sent", takes its place).
    app_marks = []
    for x in ST.visible_applications(conn):
        if x["job_key"]:
            continue
        counts["sent"] = counts.get("sent", 0) + 1
        row = ST.app_row(x)
        h = T.sha16(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if x["exported_state"] != h:
            rows_out.append(ST.add_mail_age(row))   # v1.13: days_since_mail stays out of the hash
            app_marks.append((x["app_id"], h))
    # v1.6: a job row a repair merged into another job is sent once more, flagged "merged" (the page
    # hides it); the job it merged into carries everything.
    merged_jobs = ST.merged_job_keys(conn)
    for k in sorted(merged_jobs):
        rows_out.append({"job_key": k, "title": "", "company": "", "flags": ["merged"], "merged_into": merged_jobs[k]})
    for x in ST.rows(conn, "SELECT * FROM applications WHERE exported_state IS NOT NULL AND exported_state!='merged' "
                           "AND (job_key IS NOT NULL OR source!='mail') ORDER BY app_id"):
        rows_out.append(dict(ST.app_row(x), flags=["sent", "merged"], merged_into=x["job_key"]))
        app_marks.append((x["app_id"], "merged"))
    prior = ST.rows(conn, "SELECT * FROM exports WHERE run_id=? AND state='written' ORDER BY seq", (run_id,))
    written = []
    if rows_out or closed or not prior:
        base = {"run_id": run_id, "seq": 0, "created_at": ST.iso(), "baseline": bool(run["first_run"]),
                "schedule": _schedule_for_page(),
                "jobs": [], "closed": [], "health": ST.health_map(conn),
                "counts": dict(counts, new=len(rows_out))}
        docs = R.chunk_docs(base, rows_out, closed, max_bytes)
        seq0 = (ST.one(conn, "SELECT MAX(seq) AS m FROM exports") or {}).get("m") or 0
        part0 = (ST.one(conn, "SELECT COUNT(*) AS n FROM exports WHERE run_id=?", (run_id,)) or {}).get("n") or 0
        for i, d in enumerate(docs):
            d["seq"] = seq0 + 1 + i
            if R.doc_size(d) > max_bytes:  # chunk_docs measured with wider placeholders; never expected
                raise CliError("tracker doc would exceed %d bytes" % max_bytes)
            doc_id = "%s-%d" % (run_id, part0 + 1 + i)
            path = os.path.join(ST.run_dir(run_id, "tracker"), doc_id + ".json")
            ST.write_json(path, d)
            conn.execute("INSERT INTO exports(seq,run_id,doc_id,file_path,created_at,jobs,closed,state) "
                         "VALUES(?,?,?,?,?,?,?,'written')",
                         (d["seq"], run_id, doc_id, path, d["created_at"], len(d["jobs"]), len(d["closed"])))
            written.append(doc_id)
        t = ST.iso()
        for jk, h in marks:
            conn.execute("UPDATE jobs SET exported_prev=CASE WHEN exported_run=? THEN exported_prev ELSE exported_state END, "
                         "exported_state=?, exported_run=?, exported_at=? WHERE job_key=?", (run_id, h, run_id, t, jk))
        for jk in closed:
            conn.execute("UPDATE jobs SET exported_prev=CASE WHEN exported_run=? THEN exported_prev ELSE exported_state END, "
                         "exported_state='closed', exported_run=?, exported_at=? WHERE job_key=?", (run_id, run_id, t, jk))
        for jk in below_marks:
            conn.execute("UPDATE jobs SET exported_prev=CASE WHEN exported_run=? THEN exported_prev ELSE exported_state END, "
                         "exported_state='below', exported_run=?, exported_at=? WHERE job_key=?", (run_id, run_id, t, jk))
        for aid, h in app_marks:
            conn.execute("UPDATE applications SET exported_prev=CASE WHEN exported_run=? THEN exported_prev "
                         "ELSE exported_state END, exported_state=?, exported_run=?, exported_at=? WHERE app_id=?",
                         (run_id, h, run_id, t, aid))
    conn.commit()
    allx = ST.rows(conn, "SELECT * FROM exports WHERE run_id=? AND state='written' ORDER BY seq", (run_id,))
    return {"docs": [{"collection": "runs", "doc_id": x["doc_id"], "file_path": x["file_path"], "seq": x["seq"]}
                     for x in allx],
            "rows": len(rows_out), "below": len(below_marks), "closed": len(closed), "new_docs": written,
            "sent": counts.get("sent", 0), "app_rows": len([m for m in app_marks if m[1] != "merged"]),
            "recent": counts.get("recent", 0)}


def _rollback_exports(conn, run_id: str) -> int:
    n = conn.execute("UPDATE jobs SET exported_state=exported_prev, exported_run=NULL WHERE exported_run=?",
                     (run_id,)).rowcount
    n += conn.execute("UPDATE applications SET exported_state=exported_prev, exported_run=NULL WHERE exported_run=?",
                      (run_id,)).rowcount
    conn.execute("UPDATE exports SET state='rolled_back' WHERE run_id=?", (run_id,))
    return n


# ---------------------------------------------------------------------------------------------
# Digest
# ---------------------------------------------------------------------------------------------

_MANUAL_PIPE = ('applied', 'interviewing', 'rejected', 'offer')
# A job the user settled on the tracker (skipped, or marked applied and later) is never offered again.
NOT_SETTLED = "COALESCE(status_manual,'') NOT IN ('skipped','applied','interviewing','rejected','offer')"


def _sent_changes(conn) -> list:
    """Applications that changed since the last digest that was sent (v1.3 #5: ALREADY SENT on a
    normal run). The tracker's manual status wins: a change it contradicts is not reported."""
    out = []
    for app in ST.rows(conn, "SELECT * FROM applications WHERE digested=0 AND source='mail' "
                             "ORDER BY COALESCE(status_at, first_sent_at, updated_at) DESC, app_id DESC"):
        manual = None
        if app.get("job_key"):
            j = ST.one(conn, "SELECT status_manual FROM jobs WHERE job_key=?", (app["job_key"],))
            if j and j["status_manual"] in _MANUAL_PIPE:
                manual = j["status_manual"]
        else:
            # The company under any web-domain spelling (v1.12), the application's own spelling first;
            # within one spelling, rowid order is the order the company_norm index gave before.
            where, args = ST.same_company_sql(app["company_norm"])
            for j in ST.rows(conn, "SELECT title_norm, status_manual FROM jobs WHERE %s AND status_manual "
                                   "IN ('applied','interviewing','rejected','offer') "
                                   "ORDER BY CASE WHEN company_norm=? THEN 0 ELSE 1 END, rowid" % where,
                             args + (app["company_norm"],)):
                if not app["role_norm"] or ST.roles_match(app["role_norm"], j["title_norm"] or ""):
                    manual = j["status_manual"]
                    break
        if manual and manual != app["status"]:
            continue
        out.append({"app_id": app["app_id"], "company": app["company"], "role": app["role"] or None,
                    "status": app["status"], "day": ST.short_date(app.get("status_at") or app.get("first_sent_at"))})
    return out


_pipeline_changes = _sent_changes   # v1.1 name


def _sources(conn, run_id) -> dict:
    pid = _pass_id(run_id)
    ats = ST.rows(conn, "SELECT * FROM health WHERE kind='ats' ORDER BY source")
    current = [h for h in ats if h["last_pass"] == pid] or []
    failed = [{"company": h["source"], "error": h["error"] or "failed", "streak": h["streak"] or 0}
              for h in current if not h["ok"]]
    out = {"boards_total": len(current), "boards_ok": len([h for h in current if h["ok"]]), "failed": failed}
    al = ST.one(conn, "SELECT * FROM health WHERE source='linkedin_alerts' AND last_pass=?", (pid,))
    if al:
        m = re.match(r"(\d+)", al["note"] or "")
        out["alerts"] = {"jobs": al["count"] or 0, "emails": int(m.group(1)) if m else 0}
        if not al["ok"]:
            out["failed"].append({"company": "LinkedIn alerts", "error": al["error"] or "parser",
                                  "streak": al["streak"] or 0})
    return out


def _now_checked(conn, run_id) -> dict | None:
    """v1.13: jobs an earlier digest listed before their strict check (digested_at < verified_at),
    checked since the last digest that was sent, so a job is reported once: the count and the best
    of them by fit. Open, passing, scored, not sent and not settled on the tracker."""
    last = ST.one(conn, "SELECT MAX(finished_at) AS t FROM runs WHERE status='success' AND digest_sent=1 "
                        "AND run_id!=?", (run_id or "",)) or {}
    found = ST.rows(conn, "SELECT * FROM jobs WHERE %s AND app_key IS NULL AND %s AND digested_at IS NOT NULL "
                          "AND verified_at IS NOT NULL AND verified_at > digested_at AND verified_at > ? "
                          "ORDER BY fit DESC, first_seen" % (EXPORTABLE, NOT_SETTLED), (last.get("t") or "",))
    if not found:
        return None
    top = found[0]
    return {"count": len(found), "title": top["title_en"] or top["title"], "company": top["company"],
            "fit": top["fit"], "job_key": top["job_key"]}


def _age_days(posted_at) -> int | None:
    d = ST.local_date_of(posted_at)
    return max(0, (ST.local().date() - d).days) if d else None


def cmd_digest(a, stdin_text=None):
    conn = ST.connect()
    p = prof()
    lim = p["limits"]
    flag = current_flag()
    run_id = flag["run_id"] if flag else None
    run = ST.one(conn, "SELECT * FROM runs WHERE run_id=?", (run_id,)) if run_id else None
    lookback = int(run["lookback_days"]) if run and run.get("lookback_days") else 0
    ST.relink_applications(conn)
    total_apps = len(ST.visible_applications(conn))
    covered = []
    if lookback:
        # v1.2 #5: recent jobs by bucket then fit, including ones digested before; never a job the user
        # already applied to (v1.3 #5).
        ST.mark_recent(conn, run)
        cutoff = ST.recent_cutoff(run)
        recent = ST.rows(conn, "SELECT * FROM jobs WHERE %s AND app_key IS NULL AND %s AND posted_at IS NOT NULL "
                               "AND posted_at >= ? ORDER BY CASE bucket WHEN 'strong' THEN 0 WHEN 'look' THEN 1 "
                               "ELSE 2 END, %s, fit DESC, posted_at DESC, first_seen"
                               % (EXPORTABLE, NOT_SETTLED, CHECKED_FIRST), (cutoff,))
        jobs = [j for j in recent if j["bucket"] in ("strong", "look")]
        covered = [j["job_key"] for j in jobs]   # all on the tracker: none is repeated as new tomorrow
        rows_ = []
        for j in jobs:
            r = ST.job_row(conn, j)
            r["age_days"] = _age_days(j["posted_at"])
            rows_.append(r)
        apps = [x for x in ST.visible_applications(conn) if x["first_sent_at"] and x["first_sent_at"] >= cutoff]
        apps.sort(key=lambda x: (x["first_sent_at"], x["app_id"]), reverse=True)
        sent = {"mode": "recent", "days": lookback, "total": total_apps,
                "cap": int(lim.get("sent_recent_lines", 6)),
                "items": [{"company": x["company"], "role": x["role"] or None, "status": x["status"],
                           "day": ST.short_date(x["first_sent_at"])} for x in apps]}
        pipe = []
        reported = [x["app_id"] for x in apps if not x.get("digested")]   # not repeated as changes tomorrow
    else:
        # v1.13: within a bucket, strictly checked jobs first, then by fit (rubric section 5).
        jobs = ST.rows(conn, "SELECT * FROM jobs WHERE %s AND backlog=0 AND digested_at IS NULL AND app_key IS NULL "
                             "AND %s AND bucket IN ('strong','look') ORDER BY %s, fit DESC, first_seen"
                             % (EXPORTABLE, NOT_SETTLED, CHECKED_FIRST))
        rows_ = [dict(ST.job_row(conn, j), age_days=_age_days(j["posted_at"])) for j in jobs]   # v1.13: "· 2d"
        pipe = _sent_changes(conn)
        reported = [x["app_id"] for x in pipe]
        sent = {"mode": "changes", "total": total_apps, "items": pipe, "cap": int(lim.get("sent_change_lines", 4))}
    notes = []
    if ST.is_baseline(conn):
        n = (ST.one(conn, "SELECT COUNT(*) AS n FROM jobs WHERE backlog=1 AND passes=1 AND status='open'") or {})["n"]
        m = (ST.one(conn, "SELECT COUNT(*) AS n FROM jobs WHERE backlog=1 AND %s" % EXPORTABLE) or {})["n"]
        notes.append("Baseline run: %d matched filters · %d added to the tracker backlog (not listed here)." % (n, m))
    lf = ST.read_json(ST.spath("LAST_FAILURE"))
    # A run that finished without sending its digest does not clear the notice: nobody saw it.
    last_ok = ST.one(conn, "SELECT finished_at FROM runs WHERE status='success' AND COALESCE(digest_sent, 1)=1 "
                           "ORDER BY finished_at DESC LIMIT 1")
    if isinstance(lf, dict) and lf.get("at") and (not last_ok or lf["at"] > (last_ok["finished_at"] or "")):
        notes.append("Previous run failed: %s" % (lf.get("error") or "unknown error"))
    data = {"date": ST.local(), "strong": [r for r in rows_ if r["bucket"] == "strong"],
            "look": [r for r in rows_ if r["bucket"] == "look"], "sent": sent, "notes": notes,
            "sources": _sources(conn, run_id), "tracker_url": tracker_url(),
            "backlog": (ST.one(conn, "SELECT COUNT(*) AS n FROM jobs WHERE backlog=1") or {})["n"]}
    if not lookback:
        data["checked"] = _now_checked(conn, run_id)   # v1.13: "Now checked: K you saw before — …"
    if lookback:
        data.update(mode="lookback", days=lookback, k=len(recent))
        waiting = (ST.one(conn, "SELECT COUNT(*) AS n FROM jobs WHERE status='open' AND passes=1 AND labels_json IS NULL "
                                "AND app_key IS NULL AND %s AND posted_at IS NOT NULL AND posted_at >= ?" % NOT_SETTLED,
                                (cutoff,)) or {})["n"]
        if waiting:   # right after the line that counts the window's roles
            data["after_head"] = ["Still to score: %d %sfrom those days (on the tracker after the next runs)."
                                  % (waiting, "more " if recent else "")]
    # v1.13: just before "Sources:", a missed scheduled run since the previous digest and, on
    # Sundays, applications waiting on mail 14+ days and the board candidates (database only).
    data.setdefault("pre_sources", []).extend(_ops().digest_lines(conn, _feeds_or_none()))
    res = R.render_digest(data, int(lim.get("digest_lines", 25)), int(lim.get("strong", 8)), int(lim.get("look", 5)))
    if run_id:
        # run-finish --digest-sent 1 marks these: the jobs listed (a lookback digest: every recent job
        # it counted, so tomorrow's digest does not repeat them as new) and the changes reported.
        keys = list(dict.fromkeys(res["job_keys"] + covered))
        conn.execute("UPDATE runs SET digest_json=? WHERE run_id=?",
                     (json.dumps({"job_keys": keys, "app_ids": reported}), run_id))
    conn.commit()
    return {"subject": res["subject"], "body": res["body"], "counts": res["counts"], "to": p.get("recipient")}


DIGEST_HASH = "digest_sha256.json"


def cmd_digest_hashed(a, stdin_text=None):
    """`digest` (v1.13): cmd_digest's output, plus runs/<run>/digest_sha256.json with the sha256 of
    the subject and body it returned. The guard allows send_message only with exactly these, so the
    email is always what code rendered, never text from mail. A later digest call replaces it."""
    out = cmd_digest(a, stdin_text)
    flag = current_flag()
    if flag and isinstance(out, dict):
        ST.write_json(os.path.join(ST.run_dir(flag["run_id"]), DIGEST_HASH),
                      {"run_id": flag["run_id"], "subject_sha256": T.digest_sha256(out.get("subject") or ""),
                       "body_sha256": T.digest_sha256(out.get("body") or ""), "created_at": ST.iso()})
    return out


# ---------------------------------------------------------------------------------------------
# Run end, status, switches
# ---------------------------------------------------------------------------------------------

def _fence(flag: dict | None, run: dict | None) -> str | None:
    """Contract v1.1 #6: a SCHEDULED run's end writes STATE/fence.json {session_id, until: now+45m}
    (atomic); the guard then denies every tool call from that session. Manual runs write none."""
    mode = (flag or {}).get("mode") or (run or {}).get("mode")
    if mode != "scheduled":
        return None
    sid = (flag or {}).get("session_id") or (run or {}).get("session_id")
    path = ST.spath("fence.json")
    rid = (flag or {}).get("run_id") or (run or {}).get("run_id")
    ST.write_json(path, {"session_id": sid, "run_id": rid,
                         "until": ST.iso(ST.now() + dt.timedelta(minutes=ttl_minutes()))})
    return path


# 1.0.1: a session id as the guard accepts it (guard._SID_OK); it names a file in STATE/postrun/.
_SID_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}")


def _run_sessions(run_id, flag: dict | None, run: dict | None) -> list:
    """Every session a run held: the flag's and the database row's session_id, the guard's binding
    (runs/<run>/guard/session) and its members (guard/member_<sid>)."""
    sids = set()
    for s in ((flag or {}).get("session_id"), (run or {}).get("session_id")):
        if isinstance(s, str) and _SID_OK.fullmatch(s):
            sids.add(s)
    if _valid_run_id(run_id):
        gdir = ST.spath("runs", run_id, "guard")
        s = ST.read_text(os.path.join(gdir, "session")).strip()
        if _SID_OK.fullmatch(s):
            sids.add(s)
        try:
            names = os.listdir(gdir)
        except OSError:
            names = []
        sids.update(n[7:] for n in names if n.startswith("member_") and _SID_OK.fullmatch(n[7:]))
    return sorted(sids)


def _postrun_fence(run_id, flag: dict | None, run: dict | None) -> dict | None:
    """1.0.1: at every run end (manual or scheduled, finish or fail, or a stale flag replaced), write
    STATE/postrun/<sid>.json for each session the run held. The mail and ad text the run read stays
    in those sessions' context, so the guard keeps them off mail, file writes, publishing and
    job-scan's settings until `until` (jsconf.POSTRUN_HOURS). The user lifts it with `unfence`."""
    sids = _run_sessions(run_id, flag, run)
    if not sids:
        return None
    until = ST.iso(ST.now() + dt.timedelta(hours=jsconf.POSTRUN_HOURS))
    mode = (flag or {}).get("mode") or (run or {}).get("mode")
    for sid in sids:
        path = ST.spath(jsconf.POSTRUN_DIR, sid + ".json")
        doc = {"session_id": sid, "run_id": run_id, "mode": mode, "ended_at": ST.iso(), "until": until}
        for attempt in range(3):   # the guard removes the folder once it is empty: create it again
            try:
                ST.write_json(path, doc)
                break
            except FileNotFoundError:
                if attempt == 2:
                    raise
    return {"sessions": sids, "until": until}


def cmd_unfence(a, stdin_text=None):
    """1.0.1: lift every post-run fence (STATE/postrun/). Only the user, at an interactive terminal:
    they type `unfence` at the prompt (jsconf.terminal_answer). Claude's Bash has no terminal, so
    from Claude this always refuses; the guard also denies the command to Claude in every session it
    sees. With nothing fenced there is nothing to confirm."""
    pdir = ST.spath(jsconf.POSTRUN_DIR)
    removed = []
    try:
        names = sorted(os.listdir(pdir))
    except OSError:
        names = []
    fenced = [n[:-5] for n in names if n.endswith(".json")]
    if fenced:
        try:
            typed = jsconf.terminal_answer(
                "job-scan: %d Claude Code session(s) that read job mail and ads are fenced off mail, file "
                "writes, publishing and job-scan's settings. Type unfence and press Enter to lift the fence "
                "(anything else keeps it): " % len(fenced))
        except jsconf.NoTerminal:
            raise CliError("lifting job-scan's post-run fence is the user's own step, confirmed at an "
                           "interactive terminal: the user runs this themselves in their own terminal, not "
                           'through Claude: python3 "%s" unfence' % os.path.abspath(__file__))
        if typed.strip().lower() != "unfence":
            raise CliError("not confirmed: the post-run fence stays")
    for n in names:
        p = os.path.join(pdir, n)
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        if ST.remove(p) and n.endswith(".json"):
            removed.append(n[:-5])
    try:
        os.rmdir(pdir)
    except OSError:
        pass
    return {"removed": removed}


def _remove_bodies() -> None:
    """Mail bodies exist for R5 extraction inside one run; at its end no run keeps any."""
    for d in _run_subdirs("bodies"):
        shutil.rmtree(d, ignore_errors=True)


def cmd_run_finish(a, stdin_text=None):
    conn = ST.connect()
    flag = ST.read_json(ST.flag_path())
    today = ST.today_local()
    stamp = ST.spath("done", today + ".stamp")
    if not (isinstance(flag, dict) and flag.get("run_id")):
        last = ST.one(conn, "SELECT * FROM runs WHERE status='success' AND local_date=? ORDER BY finished_at DESC "
                            "LIMIT 1", (today,))
        if last:
            return {"ok": True, "run_id": last["run_id"], "already_finished": True, "done_stamp": stamp}
        raise CliError("no active run to finish")
    run_id = flag["run_id"]
    run = ST.one(conn, "SELECT * FROM runs WHERE run_id=?", (run_id,)) or {}
    t = ST.iso()
    conn.execute("UPDATE runs SET status='success', finished_at=?, digest_sent=?, tracker=? WHERE run_id=?",
                 (t, a.digest_sent, a.tracker, run_id))
    baseline_now = False
    if not ST.baseline_done(conn):
        ST.set_meta(conn, "baseline_done", run_id)
        baseline_now = True
    backfill_now = False
    if run.get("backfill") and ST.get_meta(conn, "apps_backfill_done") is None:
        # v1.3 #4: the 90-day read ends after lifecycle.apps_backfill_runs successful runs (1).
        n = int(ST.get_meta(conn, "apps_backfill_runs") or 0) + 1
        ST.set_meta(conn, "apps_backfill_runs", n)
        if n >= int(prof()["lifecycle"].get("apps_backfill_runs", 1)):
            ST.set_meta(conn, "apps_backfill_done", run_id)
            backfill_now = True
    marked = 0
    if a.digest_sent == 1 and run.get("digest_json"):
        dj = json.loads(run["digest_json"])
        for jk in dj.get("job_keys") or []:
            marked += conn.execute("UPDATE jobs SET digested_at=? WHERE job_key=? AND digested_at IS NULL",
                                   (t, jk)).rowcount
        for aid in dj.get("app_ids") or []:
            conn.execute("UPDATE applications SET digested=1 WHERE app_id=?", (aid,))
    rolled = _rollback_exports(conn, run_id) if a.tracker == 0 else 0
    if a.tracker == 1 and ST.retired_app_keys(conn):
        ST.set_meta(conn, "retire_app_keys", None)   # the tracker got the `closed` list
    if a.tracker == 1 and ST.merged_job_keys(conn):
        ST.set_meta(conn, "merged_job_keys", None)   # the tracker got the merged rows
    retry = False
    if a.digest_sent == 0:
        # The digest email did not go out (a failed or denied send): the next digest says so, and
        # the run leaves no done stamp, so a later scheduled slot today still runs and sends one
        # (run.sh sees a failure). A manual run is no exception: its unsent digest must not cost
        # the user the day's scheduled one.
        ST.write_json(ST.spath("LAST_FAILURE"), {"run_id": run_id, "at": t, "error": "digest not sent",
                                                  "mode": flag.get("mode")})
        retry = True
    if not retry:
        ST.write_json(stamp, {"run_id": run_id, "mode": flag.get("mode"), "finished_at": t})
    conn.commit()
    # v1.13: kept captures (needs_body, unparsed) end with a successful run too, this run's and any
    # an abandoned run left; their messages stay unprocessed, so seen-messages hands them out again.
    for d in _run_subdirs("capture"):
        shutil.rmtree(d, ignore_errors=True)
    _remove_bodies()
    _remove_in_dirs()
    fence = _fence(flag, run)
    post = _postrun_fence(run_id, flag, run)
    ST.remove(ST.flag_path())
    return {"ok": True, "run_id": run_id, "done_stamp": None if retry else stamp, "baseline_completed": baseline_now,
            "apps_backfill_completed": backfill_now, "digest_marked": marked, "tracker_rolled_back": rolled,
            "fence": fence, "post_run_fence": post}


def cmd_run_fail(a, stdin_text=None):
    conn = ST.connect()
    flag = ST.read_json(ST.flag_path())
    run_id = flag.get("run_id") if isinstance(flag, dict) else None
    if not run_id:
        last = ST.one(conn, "SELECT run_id FROM runs WHERE status IN ('active','expired') ORDER BY started_at DESC LIMIT 1")
        run_id = last["run_id"] if last else None
    t = ST.iso()
    err = T.ws_norm(T.scrub_text(a.error))[:500] or "unspecified error"
    rolled = 0
    run = ST.one(conn, "SELECT * FROM runs WHERE run_id=?", (run_id,)) if run_id else None
    if run_id:
        conn.execute("UPDATE runs SET status='failed', finished_at=?, error=? WHERE run_id=? AND status!='success'",
                     (t, err, run_id))
        rolled = _rollback_exports(conn, run_id)
    flag = flag if isinstance(flag, dict) else None
    path = ST.spath("LAST_FAILURE")
    ST.write_json(path, {"run_id": run_id, "at": t, "error": err,
                         "mode": (flag or {}).get("mode") or (run or {}).get("mode")})
    conn.commit()
    capture_removed = False
    if _valid_run_id(run_id):   # v1.13: rmtree only ever inside STATE/runs
        # Contract v1.1 #13: raw Gmail captures never outlive a failed run. Only a capture folder
        # _run_subdirs vouches for (no symlinked run folder or capture/, real path inside runs/).
        cap = ST.spath("runs", run_id, "capture")
        if cap in _run_subdirs("capture") and os.path.isdir(cap):
            shutil.rmtree(cap, ignore_errors=True)
            capture_removed = not os.path.exists(cap)
    _remove_bodies()
    _remove_in_dirs()
    fence = _fence(flag, run)
    post = _postrun_fence(run_id, flag, run)
    ST.remove(ST.flag_path())
    return {"ok": True, "run_id": run_id, "last_failure": path, "tracker_rolled_back": rolled,
            "capture_removed": capture_removed, "fence": fence, "post_run_fence": post}


def cmd_status(a, stdin_text=None):
    conn = ST.connect()
    last = ST.one(conn, "SELECT run_id, mode, status, started_at, finished_at, error FROM runs "
                        "ORDER BY started_at DESC LIMIT 1")
    ok = ST.one(conn, "SELECT run_id, mode, started_at, finished_at FROM runs WHERE status='success' "
                      "ORDER BY finished_at DESC LIMIT 1")
    c = {}
    for k, sql in (("jobs", "SELECT COUNT(*) AS n FROM jobs"),
                   ("open", "SELECT COUNT(*) AS n FROM jobs WHERE status='open'"),
                   ("passing", "SELECT COUNT(*) AS n FROM jobs WHERE status='open' AND passes=1"),
                   ("pending_labels", "SELECT COUNT(*) AS n FROM jobs WHERE status='open' AND passes=1 AND labels_json IS NULL"),
                   ("strong", "SELECT COUNT(*) AS n FROM jobs WHERE status='open' AND passes=1 AND bucket='strong'"),
                   ("look", "SELECT COUNT(*) AS n FROM jobs WHERE status='open' AND passes=1 AND bucket='look'"),
                   ("stretch", "SELECT COUNT(*) AS n FROM jobs WHERE status='open' AND passes=1 AND bucket='stretch'"),
                   ("backlog", "SELECT COUNT(*) AS n FROM jobs WHERE backlog=1"),
                   ("postings", "SELECT COUNT(*) AS n FROM postings"),
                   ("applications", "SELECT COUNT(*) AS n FROM applications WHERE source='mail'"),
                   ("applications_seed", "SELECT COUNT(*) AS n FROM applications WHERE source='seed'"),
                   ("sent_jobs", "SELECT COUNT(*) AS n FROM jobs WHERE app_key IS NOT NULL"),
                   ("recent", "SELECT COUNT(*) AS n FROM jobs WHERE recent_at IS NOT NULL"),
                   ("dated", "SELECT COUNT(*) AS n FROM jobs WHERE status='open' AND passes=1 AND posted_at IS NOT NULL"),
                   ("messages", "SELECT COUNT(*) AS n FROM messages"),
                   ("boards_failing", "SELECT COUNT(*) AS n FROM health WHERE kind='ats' AND ok=0")):
        c[k] = (ST.one(conn, sql) or {}).get("n", 0)
    return {"last_run": last, "last_success": ok, "active_run": ST.active_flag(),
            "paused_until": ST.get_meta(conn, "paused_until"),
            "last_failure": ST.read_json(ST.spath("LAST_FAILURE")), "tracker_url": tracker_url(),
            # v1.13: STATE/MISSED {date, reason, at} when newer than the last success, else null
            "missed": _ops().missed_since_success(conn),
            "baseline_done": ST.baseline_done(conn), "apps_backfill_done": ST.get_meta(conn, "apps_backfill_done"),
            "counts": c, "state_dir": ST.state_dir(), "config": _config_check(),
            "https": _https_check(conn)}


def _https_check(conn) -> dict:
    """status: can this Python read the boards over HTTPS? Offline: this Python's CA store, and the
    boards' last errors. {"ok": bool, "fix": the one line naming the fix, or None}."""
    try:
        feeds = _b1("feeds")
        cert_error = getattr(feeds, "CERT_ERROR", R.CERT_ERROR)
        cert_fix = getattr(feeds, "CERT_FIX", "")
        fix = feeds.ssl_trust_problem() if hasattr(feeds, "ssl_trust_problem") else None
    except CliError:
        return {"ok": None, "fix": None}
    if not fix:
        n = (ST.one(conn, "SELECT COUNT(*) AS n FROM health WHERE kind='ats' AND ok=0 AND error=?",
                    (cert_error,)) or {}).get("n", 0)
        if n:
            fix = "%d board%s failed the HTTPS certificate check on the last read: %s" % (
                n, "" if n == 1 else "s", cert_fix)
    return {"ok": not fix, "fix": fix}


def _config_warnings(p: dict) -> list:
    """Keys a run does without, with a default in their place: status lists them, and the config
    stays ok (a config from before the key was added still runs)."""
    w = []
    loc = T.load_config("locations.json")
    if not isinstance(loc.get("region"), dict):
        w.append("locations.json has no \"region\" block (the legacy format, read as Israel): add one "
                 "(docs/CONFIG.md)")
    if not p.get("work_week"):
        w.append("profile.json has no work_week: Mon-Fri is in use")
    mail = p.get("mail") if isinstance(p.get("mail"), dict) else {}
    if not isinstance(mail.get("exclude_sender_domains"), list):
        w.append("profile.json has no mail.exclude_sender_domains: only the default (%s) is excluded from "
                 "the recruiter and interview queries; add your employer's domain"
                 % ", ".join(_b1("alerts").DEFAULT_RECRUITER_EXCLUDE))
    if not isinstance(mail.get("recruiter_terms"), list):
        w.append("profile.json has no mail.recruiter_terms: the recruiter query uses the default words (%s)"
                 % ", ".join(_b1("alerts").DEFAULT_RECRUITER_TERMS))
    return w


def _config_check() -> dict:
    """The config directory and whether a run could start from it (status only; reads, never writes).
    `warnings`: defaults in use for missing keys; they never make the config fail."""
    out = {"dir": T.config_dir(), "ok": False, "error": None, "warnings": []}
    try:
        p = prof()
        for name in ("watchlist.json", "titles.json", "locations.json"):
            if not os.path.isfile(os.path.join(T.config_dir(), name)):
                raise T.ConfigError("missing config file %s" % os.path.join(T.config_dir(), name))
        T.region()   # locations.json loads and names a search region
    except T.ConfigError as e:
        out["error"] = "no config: %s" % e
        return out
    if not jsconf.recipient(p):
        out["error"] = ("no config: profile.json has no usable \"recipient\" (unset, not one address, a "
                        "placeholder, or the sample profile's own): run /job-scan setup")
        return out
    if not os.path.isfile(S.ledger_path()):
        if os.environ.get("JOBSCAN_LEDGER"):
            src = "JOBSCAN_LEDGER"
        elif p.get("ledger_path") and os.path.abspath(S.ledger_path()) != \
                os.path.abspath(jsconf.config_path(None, "ledger.md")):
            src = "profile.json ledger_path"
        else:
            src = "the default place; run /job-scan setup to draft it from your CV"
        out["error"] = "no ledger at %s (%s)" % (S.ledger_path(), src)
        return out
    out["warnings"] = _config_warnings(p)
    out["ok"] = True
    return out


def cmd_pause(a, stdin_text=None):
    try:
        d = dt.date.fromisoformat(str(a.until))
    except ValueError:
        raise CliError("--until must be YYYY-MM-DD")
    today = ST.today_local()
    if d.isoformat() < today:
        raise CliError("--until %s is in the past (today is %s): nothing would be paused; give a date "
                       "from today on" % (d.isoformat(), today))
    conn = ST.connect()
    ST.set_meta(conn, "paused_until", d.isoformat())
    conn.commit()
    return {"paused_until": d.isoformat()}


def cmd_resume(a, stdin_text=None):
    conn = ST.connect()
    ST.set_meta(conn, "paused_until", None)
    conn.commit()
    return {"paused_until": None}


def cmd_set_tracker(a, stdin_text=None):
    u = str(a.url or "").strip()
    if not jsconf.is_tracker_url(u):   # 1.0.1: the published tracker Artifact, nothing else
        raise CliError("--url must be the tracker's claude.ai Artifact URL: https://claude.ai/artifact/<id> "
                       "or https://claude.ai/code/artifact/<id>")
    ST.ensure_dir(ST.state_dir())
    ST.write_file(ST.spath("tracker_url"), u + "\n")
    return {"tracker_url": u}


def cmd_tailor_input(a, stdin_text=None):
    conn = ST.connect()
    job = ST.one(conn, "SELECT * FROM jobs WHERE job_key=?", (a.job_key,))
    if not job:
        raise CliError("unknown job_key %s" % a.job_key)
    gh = ST.one(conn, "SELECT source_key FROM postings WHERE job_key=? AND source='greenhouse' "
                      "ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END LIMIT 1", (a.job_key,))
    if gh:
        m = re.match(r"^gh:([^:]+):(\d+)$", gh["source_key"])
        if m:
            return {"kind": "url", "value": "https://job-boards.greenhouse.io/%s/jobs/%s" % (m.group(1), m.group(2)),
                    "job_key": a.job_key}
    jd = ST.read_jd(a.job_key)
    if jd.strip():
        head = "%s — %s\n%s\n\n" % (job["title"], job["company"], job["location"] or "")
        return {"kind": "text", "value": head + jd, "job_key": a.job_key}
    import jsetup
    all_links = ST.job_links(conn, a.job_key)
    # Never hand out a LinkedIn link (job-scan never opens LinkedIn pages; tailor-prep's rule too).
    plain = [x for x in all_links if jsetup._plain_url(x.get("url")) and not jsetup.is_linkedin(x.get("url"))]
    # 1.0.1: a link a shell would trip on (quotes, $, ;, |, & ...) is never handed on.
    links = [x for x in plain if jsetup.handoff_url_ok(x.get("url"))]
    if links:
        return {"kind": "url", "value": links[0]["url"], "job_key": a.job_key,
                "note": "no stored job-ad text; paste the ad if the link needs a login"}
    if all_links:
        return {"kind": "paste", "value": None, "job_key": a.job_key,
                "note": (jsetup.UNSAFE_LINK_NOTE if plain else jsetup.LINKEDIN_NOTE) % a.job_key}
    raise CliError("job %s has neither a job-ad text nor a link" % a.job_key)


# v1.13 link-prep: which job a tailored CV or a prep page is for (outside runs; the guard denies it).
PREP_URL = "https://claude.ai/"
MAX_PREP_URLS = 10
_CV_NAME_BAD = re.compile(r"[/\\\x00-\x1f\x7f]")
_PREP_URL_BAD = re.compile(r"[\s\x00-\x1f\x7f?#\\\"'<>`]")


def cvs_dir() -> str:
    """Where tailored CVs live (in sub-folders allowed): env JOBSCAN_CVS, else profile.json cv_dir
    (relative paths resolve against the config directory), else <config dir>/cvs."""
    env = os.environ.get("JOBSCAN_CVS")
    return os.path.expanduser(env) if env else jsconf.config_path(prof().get("cv_dir"), "cvs")


def _cv_exists(name: str) -> bool:
    """A file called exactly `name` somewhere under the CVs folder (hidden folders skipped)."""
    for root, dirs, files in os.walk(cvs_dir()):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        if name in files and os.path.isfile(os.path.join(root, name)):
            return True
    return False


def cmd_link_prep(a, stdin_text=None):
    """Link a tailored CV (its file name, which must exist under cvs_dir()) and/or claude.ai
    prep pages to a job. --cv replaces the CV, each --url is added once, --clear drops the job's
    links first (alone: removes them). The tracker shows them after the next run's tracker-export."""
    urls = list(dict.fromkeys(a.url or []))
    if a.show:
        # Read-only: TAILOR step 6 checks the link cv-tailor made (its `Linked: <K>` line).
        if a.cv is not None or urls or a.clear:
            raise CliError("--show takes no --cv, --url or --clear")
        conn = ST.connect()
        try:
            job = ST.one(conn, "SELECT job_key, company, title FROM jobs WHERE job_key=?", (a.job_key,))
            if not job:
                raise CliError("unknown job_key %s" % a.job_key)
            return {"ok": True, "job_key": a.job_key, "company": job["company"], "title": job["title"],
                    "prep": ST.prep_link(conn, a.job_key)}
        finally:
            conn.close()
    if not (a.cv or urls or a.clear):
        raise CliError("give --cv <file name>, --url <https://claude.ai/...>, --clear or --show")
    if a.cv is not None and (not a.cv or _CV_NAME_BAD.search(a.cv) or a.cv.startswith(".") or len(a.cv) > 200):
        raise CliError("--cv takes the CV file's bare name, no folder (e.g. Dana_Example_Acme.pdf)")
    for u in urls:
        if (not u.startswith(PREP_URL) or len(u) <= len(PREP_URL) or len(u) > 300
                or _PREP_URL_BAD.search(u)):
            raise CliError("--url takes a %s... page with no query string or fragment" % PREP_URL)
    if a.cv and not _cv_exists(a.cv):
        raise CliError("no file named %s under %s" % (a.cv, cvs_dir()))
    conn = ST.connect()
    job = ST.one(conn, "SELECT job_key, company, title FROM jobs WHERE job_key=?", (a.job_key,))
    if not job:
        raise CliError("unknown job_key %s" % a.job_key)
    cur = None if a.clear else ST.prep_link(conn, a.job_key)
    cv = a.cv or (cur or {}).get("cv")
    urls = list(dict.fromkeys(((cur or {}).get("urls") or []) + urls))
    if len(urls) > MAX_PREP_URLS:
        raise CliError("a job keeps at most %d prep pages; --clear first" % MAX_PREP_URLS)
    if ST.prep_link(conn, a.job_key) != ({"cv": cv, "urls": urls} if (cv or urls) else None):
        if cv or urls:
            conn.execute("INSERT OR REPLACE INTO prep_links(job_key, cv, urls_json, updated_at) VALUES(?,?,?,?)",
                         (a.job_key, cv, json.dumps(urls), ST.iso()))
        else:
            conn.execute("DELETE FROM prep_links WHERE job_key=?", (a.job_key,))
        conn.commit()
    return {"ok": True, "job_key": a.job_key, "company": job["company"], "title": job["title"],
            "prep": ST.prep_link(conn, a.job_key), "note": "on the tracker after the next run"}


# ---------------------------------------------------------------------------------------------
# Strict-check maintenance (v1.10 #5): used outside runs, never by a run
# ---------------------------------------------------------------------------------------------

def cmd_requeue_verify(a, stdin_text=None):
    """Queue open, already-checked jobs for a fresh strict check: reverify=1. pending-verify then
    hands them out like unchecked jobs; their old verify_json (and score) stays until apply-verify
    replaces it, which clears the flag."""
    if bool(a.all) == bool(a.job_keys):
        raise CliError("pass exactly one of --all or --job-keys k1,k2")
    conn = ST.connect()
    p = prof()
    if a.all:
        # Only jobs pending-verify will hand out again (passing, labeled, with an ad, fit0 at the look
        # threshold); the rest are reported, so the queue always drains (v1.10.1).
        keys, skipped = [], []
        for r in ST.rows(conn, "SELECT job_key, passes, labels_json, has_jd, fit0 FROM jobs WHERE status='open' "
                               "AND verify_json IS NOT NULL ORDER BY job_key"):
            if r["passes"] and r["labels_json"] and r["has_jd"] and (r["fit0"] or 0) >= p["thresholds"]["look"]:
                keys.append(r["job_key"])
            else:
                skipped.append({"job_key": r["job_key"], "reason": "fit0 below look or not eligible: run reaudit instead"})
    else:
        keys, skipped = [], []
        for k in dict.fromkeys(x.strip() for x in a.job_keys.split(",") if x.strip()):
            j = ST.one(conn, "SELECT status, verify_json FROM jobs WHERE job_key=?", (k,)) if _JK.match(k) else None
            if not j:
                skipped.append({"job_key": k, "reason": "unknown job_key"})
            elif j["status"] != "open":
                skipped.append({"job_key": k, "reason": "not open"})
            elif not j["verify_json"]:
                skipped.append({"job_key": k, "reason": "never checked: pending-verify hands it out already"})
            else:
                keys.append(k)
    for k in keys:
        conn.execute("UPDATE jobs SET reverify=1 WHERE job_key=?", (k,))
    conn.commit()
    eligible = [r["job_key"] for r in ST.rows(
        conn, "SELECT job_key FROM jobs WHERE reverify=1 AND status='open' AND passes=1 AND labels_json IS NOT NULL "
              "AND has_jd=1 AND verify_skipped=0 AND fit0 >= ?", (p["thresholds"]["look"],)) if r["job_key"] in keys]
    queued = ST.one(conn, "SELECT COUNT(*) AS n FROM jobs WHERE reverify=1")["n"]
    return {"requeued": len(keys), "job_keys": keys, "skipped": skipped,
            "eligible_for_pending_verify": len(eligible), "queued_total": queued}


def _claimed_items(job_keys) -> dict:
    """{job_key: items} from the newest kept apply-verify payload that names each job
    (STATE/runs/<run_id>/extract/verify-NNN.json; run ids sort by time). Items audited before v1.10
    lost the quote of a confirmed claim that the audit downgraded; this is where it still is."""
    out = {}
    for path in sorted(glob.glob(ST.spath("runs", "*", "extract", "verify-*.json"))):
        data = ST.read_json(path)
        if isinstance(data, dict):
            data = data.get("jobs") or [data]
        for ent in data if isinstance(data, list) else []:
            if isinstance(ent, dict) and ent.get("job_key") in job_keys and isinstance(ent.get("items"), list):
                out[ent["job_key"]] = ent["items"]
    return out


def _labels_before_ad(conn, j: dict, labels: dict) -> bool:
    """v1.13: were this job's labels made before its first ad arrived? labels.had_jd says so when
    present (apply-labels records it). Older labels are judged by time: an ad that came with a
    posting first seen at or before labeled_at existed then; otherwise an ad file (written once per
    longer ad by store._store_jd) newer than labeled_at arrived after the labels (a pasted ad,
    a posting that gained a description later)."""
    if not j["has_jd"] or not j.get("labeled_at"):
        return False
    if "had_jd" in labels:
        return not labels["had_jd"]
    early = (ST.one(conn, "SELECT MIN(first_seen) AS t FROM postings WHERE job_key=? AND desc_len>0",
                    (j["job_key"],)) or {}).get("t")
    if early and early <= j["labeled_at"]:
        return False
    try:
        ad_at = ST.iso(dt.datetime.fromtimestamp(os.path.getmtime(ST.jd_path(j["job_key"])), dt.timezone.utc))
    except OSError:
        return False
    return ad_at > j["labeled_at"]


def _bucket_counts(rows_) -> dict:
    out = {"strong": 0, "look": 0, "stretch": 0, "none": 0}
    for b in rows_:
        out[b or "none"] = out.get(b or "none", 0) + 1
    return out


def cmd_reaudit(a, stdin_text=None):
    """Re-run the CURRENT audit rules (quote verbatim in section 2 without its negative tables,
    capability bans with alternatives, open5 = absent) on every job's stored strict-check items:
    their claimed verdict (verdict_in), claimed quote, hard_gate and req. Writes only jobs whose
    result changed, then refreshes their fit.
    v1.13: (a) a stored item whose requirement the current extraction rejects for the job's own ad
    (scoring.requirement_split: offer text, headings, equal-opportunity and encouragement lines,
    company-history years) leaves the check; nothing is ever added, and a job whose every item would
    go keeps them all. (b) A labeled job without an ad gets stack_match 0 (rubric section 2).
    (c) An open, passing job labeled before its ad arrived is queued for new labels (relabel=1); its
    labels and score stay until then."""
    try:
        s2 = S.section2_norm()
    except (OSError, ValueError) as e:
        raise CliError("cannot audit without ledger section 2: %s" % e)
    caps = S.load_capability_bans()
    min_q = int(prof()["limits"].get("min_quote_chars", 12))
    conn = ST.connect()
    shown = {r["job_key"]: r["bucket"] for r in ST.rows(conn, "SELECT job_key, bucket FROM jobs WHERE status='open' "
                                                              "AND passes=1 AND labels_json IS NOT NULL")}
    after = dict(shown)
    jobs = ST.rows(conn, "SELECT job_key, company, title, status, verify_json, share_confirmed, fit, fit0, bucket, "
                         "has_jd FROM jobs WHERE verify_json IS NOT NULL ORDER BY job_key")
    stored = {}
    for j in jobs:
        try:
            v = json.loads(j["verify_json"])
        except ValueError:
            v = None
        if isinstance(v, dict) and isinstance(v.get("items"), list) and v["items"]:
            stored[j["job_key"]] = v
    need = {k for k, v in stored.items()
            if any(isinstance(it, dict) and it.get("verdict_in") == "confirmed" and "quote_in" not in it
                   and not it.get("quote") for it in v["items"])}
    payloads = _claimed_items(need) if need else {}
    changes, items_changed, recovered, unrecovered = [], 0, 0, 0
    dropped_total, drop_reasons, kept_all = 0, {}, []
    for j in jobs:
        v = stored.get(j["job_key"])
        if v is None:
            continue
        old_items = [it for it in v["items"] if isinstance(it, dict)]
        claimed = {}
        if j["job_key"] in payloads:
            aligned, _ = S.align_items([it.get("req") or "" for it in old_items], payloads[j["job_key"]])
            claimed = {i: x for i, x in enumerate(aligned) if not x.get("_not_submitted")}
        # v1.13 (a): requirements the current extraction rejects for this job's own ad leave the check.
        gone = {}
        jd = ST.read_jd(j["job_key"]) if j["has_jd"] else ""
        if jd.strip():
            kept_reqs, rejected = S.requirement_split(jd)
            kept_keys = {S._req_key(x) for x in kept_reqs}
            for i, it in enumerate(old_items):
                why = S.rejected_requirement(it.get("req") or "", kept_keys, rejected)
                if why:
                    gone[i] = why
            if gone and len(gone) == len(old_items):   # never empty a check: keep it as it is
                kept_all.append(j["job_key"])
                gone = {}
        items_in, kept_old, removed = [], [], []
        for i, it in enumerate(old_items):
            if i in gone:
                removed.append({"req_short": it.get("req_short") or "", "req": (it.get("req") or "")[:160],
                                "verdict": it.get("verdict"), "reason": gone[i]})
                drop_reasons[gone[i]] = drop_reasons.get(gone[i], 0) + 1
                continue
            kept_old.append(it)
            req = it.get("req") or ""
            if it.get("verdict_in") is None:
                items_in.append({"req": req, "req_short": it.get("req_short") or req[:60], "_not_submitted": True})
                continue
            quote = it.get("quote_in") if "quote_in" in it else it.get("quote")
            if not quote and it.get("verdict_in") == "confirmed" and "quote_in" not in it:
                c = claimed.get(i) or {}
                quote = c.get("quote") if str(c.get("verdict") or "").lower() == "confirmed" else ""
                if quote:
                    recovered += 1
                else:
                    unrecovered += 1
            items_in.append({"req": req, "req_short": it.get("req_short") or "", "verdict": it.get("verdict_in"),
                             "quote": quote or "", "hard_gate": bool(it.get("hard_gate")),
                             "heading": it.get("heading") or ""})
        res = S.audit_items(items_in, s2, caps, min_q)
        if not removed and res["items"] == old_items and res["share_confirmed"] == v.get("share_confirmed") \
                and bool(res["hard_gate_missing"]) == bool(v.get("hard_gate_missing")):
            continue
        diff = [{"req_short": n["req_short"], "before": o.get("verdict"), "after": n["verdict"], "reason": n["reason"]}
                for o, n in zip(kept_old, res["items"]) if o.get("verdict") != n["verdict"]]
        items_changed += len(diff)
        dropped_total += len(removed)
        ch = {"job_key": j["job_key"], "company": j["company"], "title": j["title"], "status": j["status"],
              "share_before": v.get("share_confirmed"), "share_after": res["share_confirmed"],
              "hard_gate_before": bool(v.get("hard_gate_missing")), "hard_gate_after": res["hard_gate_missing"],
              "fit_before": j["fit"], "bucket_before": j["bucket"], "items": diff, "items_dropped": removed}
        nv = dict(v, items=res["items"], share_confirmed=res["share_confirmed"],
                  hard_gate_missing=res["hard_gate_missing"], reaudited_at=ST.iso())
        if removed:   # v1.13: the check now covers fewer lines; what left it, and why, stays on record
            nv.update(requirements=len(res["items"]), not_submitted=res["not_submitted"],
                      non_requirements=(v.get("non_requirements") or []) + [
                          {"req": x["req"], "verdict": x["verdict"], "reason": x["reason"]} for x in removed])
        if a.dry_run:
            fa = S.final_fit(j["fit0"], bool(j["has_jd"]), nv)
            ch.update(fit_after=fa, bucket_after=S.bucket(fa))
        else:
            conn.execute("UPDATE jobs SET verify_json=?, share_confirmed=?, hard_gate_missing=?, match=?, gap=? "
                         "WHERE job_key=?", (json.dumps(nv, ensure_ascii=False), res["share_confirmed"],
                                             1 if res["hard_gate_missing"] else 0, res["match"], res["gap"],
                                             j["job_key"]))
            f = ST.refresh_fit(conn, j["job_key"])
            ch.update(fit_after=f.get("fit"), bucket_after=f.get("bucket"))
        if j["job_key"] in after:
            after[j["job_key"]] = ch["bucket_after"]
        changes.append(ch)
    # v1.13 (b, c): labels. A job without an ad has stack_match 0; a job labeled before its ad came is
    # labeled again (pending-labels hands it out first). Labels are never otherwise changed here.
    label_changes, zeroed, queued = [], 0, []
    for j in ST.rows(conn, "SELECT job_key, company, title, title_en, status, passes, has_jd, labels_json, labeled_at, "
                           "COALESCE(relabel,0) AS relabel, family, level, verify_json, fit, bucket FROM jobs "
                           "WHERE labels_json IS NOT NULL AND labels_json!='' ORDER BY job_key"):
        try:
            labels = json.loads(j["labels_json"])
        except ValueError:
            continue
        if not isinstance(labels, dict):
            continue
        if not j["has_jd"] and S._clamp01(labels.get("stack_match")) > 0:
            new = dict(labels, stack_match=0.0, had_jd=False)
            zeroed += 1
            lc = {"job_key": j["job_key"], "company": j["company"], "title": j["title"],
                  "stack_before": labels.get("stack_match"), "fit_before": j["fit"], "bucket_before": j["bucket"]}
            if a.dry_run:
                f0 = S.fit0(new, {"family": j["family"], "level": j["level"], "title": j["title_en"] or j["title"]})
                fa = S.final_fit(f0, False, json.loads(j["verify_json"]) if j["verify_json"] else None)
                lc.update(fit_after=fa, bucket_after=S.bucket(fa))
            else:
                conn.execute("UPDATE jobs SET labels_json=? WHERE job_key=?",
                             (json.dumps(new, ensure_ascii=False, sort_keys=True), j["job_key"]))
                f = ST.refresh_fit(conn, j["job_key"])
                lc.update(fit_after=f.get("fit"), bucket_after=f.get("bucket"))
            if j["job_key"] in after:
                after[j["job_key"]] = lc["bucket_after"]
            label_changes.append(lc)
        elif j["status"] == "open" and j["passes"] and not j["relabel"] and _labels_before_ad(conn, j, labels):
            queued.append(j["job_key"])
            if not a.dry_run:
                ST.queue_relabel(conn, j["job_key"])
    if not a.dry_run:
        conn.commit()
    return {"dry_run": bool(a.dry_run), "jobs_checked": len(stored), "jobs_changed": len(changes),
            "jobs_rescored": sum(1 for c in changes if c["share_before"] != c["share_after"]
                                 or c["hard_gate_before"] != c["hard_gate_after"]),
            "items_changed": items_changed, "quotes_recovered": recovered, "quotes_missing": unrecovered,
            "capability_bans": len(caps),
            "items_dropped": dropped_total, "jobs_with_items_dropped": sum(1 for c in changes if c["items_dropped"]),
            "drop_reasons": drop_reasons, "checks_kept_whole": kept_all,
            "stack_zeroed": zeroed, "relabel_queued": len(queued), "relabel_job_keys": queued,
            "buckets_before": _bucket_counts(shown.values()), "buckets_after": _bucket_counts(after.values()),
            "changes": changes, "label_changes": label_changes}


def cmd_applications(a, stdin_text=None):
    """v1.3 #6: the applications the user's mail confirms, newest first; --days N keeps those sent in the
    last N days. Each item: app_key, company, role, status, sent_at, status_at, job_key/title/url of
    the matched job (else the LinkedIn job link, if known), evidence_short and evidence."""
    conn = ST.connect()
    ST.relink_applications(conn)
    conn.commit()
    apps = ST.visible_applications(conn)
    if a.days is not None:
        if not (1 <= a.days <= 366):
            raise CliError("--days must be a whole number from 1 to 366")
        cutoff = ST.local_midnight_utc(ST.local().date() - dt.timedelta(days=a.days))
        apps = [x for x in apps if x["first_sent_at"] and x["first_sent_at"] >= cutoff]
    apps.sort(key=lambda x: (x["first_sent_at"] or "", x["app_id"]), reverse=True)
    return [ST.app_summary(conn, x) for x in apps]


def cmd_refilter(a, stdin_text=None):
    conn = ST.connect()
    res = ST.refilter(conn)
    conn.commit()
    return res


# ---------------------------------------------------------------------------------------------
# v1.13: missed scheduled runs, board suggestions (scripts/ops.py). Neither is a run subcommand:
# the guard's allow-list denies both during a run.
# ---------------------------------------------------------------------------------------------

def _ops():
    import ops as OPS
    return OPS


def _feeds_or_none():
    try:
        return __import__("feeds")
    except ImportError:
        return None


def cmd_record_missed(a, stdin_text=None):
    """run.sh only, outside any run: a scheduled slot ended with no run at all (no network, a launch
    failure, a session that timed out without starting a run). Writes STATE/MISSED {date, reason,
    at}; nothing when today's done stamp exists."""
    return _ops().record_missed(a.reason)


def cmd_suggest_boards(a, stdin_text=None):
    """Maintenance, outside runs: companies with 2+ open scored LinkedIn-only jobs that no watchlist
    board covers. Suggest only. --probe tries the public Greenhouse/Lever/Ashby/Workable boards of
    slugs made from the company name (network); without it, database and config only."""
    if a.limit is not None and not (1 <= a.limit <= 100):
        raise CliError("--limit must be a whole number from 1 to 100")
    feeds = _b1("feeds")
    conn = ST.connect()
    try:
        return _ops().suggest_boards(conn, feeds, limit=a.limit or 20, do_probe=bool(a.probe))
    finally:
        conn.close()


# ---------------------------------------------------------------------------------------------
# Guided setup, CV import, the approval-gated ledger save and the tailor hand-off
# (scripts/jsetup.py). None is a run subcommand: the guard's allow-list denies all of them during
# a run. Thin wrappers only; CONTRACT.md "Setup subcommands".
# ---------------------------------------------------------------------------------------------

def _setup(name: str, *args, **kw):
    import jsetup
    try:
        return getattr(jsetup, name)(*args, **kw)
    except jsetup.SetupError as e:
        raise CliError(str(e))


def _stdin_text(stdin_text) -> str:
    return stdin_text if stdin_text is not None else sys.stdin.buffer.read().decode("utf-8")


def cmd_setup_show(a, stdin_text=None):
    out = _setup("show")
    try:
        out["tracker_url"] = tracker_url()
    except Exception:
        out["tracker_url"] = None
    return out


def cmd_setup_init(a, stdin_text=None):
    return _setup("init")


def cmd_setup_apply(a, stdin_text=None):
    # 1.0.1: changing a recipient already set is confirmed only by the user re-typing the new address
    # at the controlling terminal (jsetup._confirm_recipient_change); --confirm-recipient-change
    # <new address> is the documented way to ask for it and, alone, the whole answer
    # ({"recipient": <it>}). It confirms nothing by itself; the guard also denies it to Claude.
    confirm = a.confirm_recipient_change
    if confirm is not None and not a.stdin and not a.file:
        answers = {"recipient": confirm}
    else:
        answers = _payload(a, stdin_text)
    out = _setup("apply", answers, confirm_recipient=confirm)
    try:
        out["config"] = _config_check()
    except Exception as e:   # the files were written; report, never hide, a check that cannot run
        out["config"] = {"ok": False, "error": "%s: %s" % (e.__class__.__name__, e)}
    return out


def cmd_title_check(a, stdin_text=None):
    return _setup("title_check", a.title)


def cmd_board_probe(a, stdin_text=None):
    return _setup("board_probe", a.company, _b1("feeds"))


def cmd_cv_import(a, stdin_text=None):
    if bool(a.path) == bool(a.stdin):
        raise CliError("give exactly one of --path FILE or --stdin")
    if a.path:
        return _setup("cv_import", path=a.path)
    return _setup("cv_import", text=_stdin_text(stdin_text))


def cmd_ledger_stage(a, stdin_text=None):
    if bool(a.file) == bool(a.stdin):
        raise CliError("give exactly one of --stdin (the draft as Markdown) or --file F")
    if a.file:
        text = _read_in_file(a.file)
    else:
        text = _stdin_text(stdin_text)
    return _setup("ledger_stage", text)


def cmd_ledger_lint(a, stdin_text=None):
    if a.cv and a.no_cv:
        raise CliError("give --cv or --no-cv, not both")
    return _setup("ledger_lint", file=a.file, draft=bool(a.draft),
                  cv=True if a.cv else (False if a.no_cv else None))


def cmd_ledger_save(a, stdin_text=None):
    return _setup("ledger_save", a.approve, replace=bool(a.replace))


def cmd_tailor_prep(a, stdin_text=None):
    return _setup("tailor_prep", a.job_key, cvs_dir(), _stdin_text(stdin_text) if a.stdin else None)


# ---------------------------------------------------------------------------------------------
# Parser and entry point
# ---------------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="jobscan.py", description="job-scan state and scoring CLI (JSON on stdout)")
    sub = p.add_subparsers(dest="cmd", metavar="<command>", parser_class=_Parser)
    sub.required = True

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        return sp

    def payload(sp):
        sp.add_argument("--stdin", action="store_true", help="read the JSON payload from stdin")
        sp.add_argument("--file", help="read the JSON payload from a file")

    sp = add("run-start", cmd_run_start, "start (or resume) a run")
    sp.add_argument("--mode", choices=("manual", "scheduled"), required=True)
    # nargs="?": an unquoted, empty ${CLAUDE_SESSION_ID} leaves a bare --session-id behind.
    sp.add_argument("--session-id", dest="session_id", nargs="?", const=None, default=None)
    sp.add_argument("--lookback-days", dest="lookback_days", type=int, default=None,
                    help="manual runs: jobs posted in the last N days (1-31)")
    add("collect-ats", cmd_collect_ats, "fetch and ingest every watchlist board")
    sp = add("seen-messages", cmd_seen_messages, "which Gmail ids are not processed yet")
    sp.add_argument("--ids", required=True)
    sp = add("ingest-capture", cmd_ingest_capture, "parse the run's captured Gmail threads")
    sp.add_argument("--dir", help=argparse.SUPPRESS)
    sp.add_argument("--run-id", dest="run_id", help=argparse.SUPPRESS)
    sp = add("ingest", cmd_ingest, "ingest postings written by Claude")
    sp.add_argument("--source", required=True)
    payload(sp)
    sp = add("pending-labels", cmd_pending_labels, "jobs waiting for labels")
    sp.add_argument("--limit", type=int)
    sp = add("apply-labels", cmd_apply_labels, "store labels and compute fit0")
    payload(sp)
    sp = add("ledger", cmd_ledger, "plain text of ledger sections")
    sp.add_argument("--sections", default="2,3,5")
    sp.add_argument("--raw", action="store_true", help="print the text itself instead of JSON")
    sp = add("pending-verify", cmd_pending_verify, "top jobs that need the strict check")
    sp.add_argument("--limit", type=int)
    sp = add("apply-verify", cmd_apply_verify, "audit verdicts and compute the final fit")
    payload(sp)
    sp = add("tracker-pull", cmd_tracker_pull, "read status docs saved from the tracker")
    sp.add_argument("--dir", default=None)
    sp = add("tracker-export", cmd_tracker_export, "write this run's runs/ documents")
    sp.add_argument("--max-bytes", dest="max_bytes", type=int, help=argparse.SUPPRESS)
    add("digest", cmd_digest_hashed, "render the daily digest email")
    sp = add("run-finish", cmd_run_finish, "mark the run successful")
    sp.add_argument("--digest-sent", dest="digest_sent", type=int, choices=(0, 1))
    sp.add_argument("--tracker", type=int, choices=(0, 1))
    sp = add("run-fail", cmd_run_fail, "mark the run failed")
    sp.add_argument("--error", required=True)
    add("status", cmd_status, "state summary")
    sp = add("pause", cmd_pause, "skip scheduled runs until a date")
    sp.add_argument("--until", required=True)
    add("resume", cmd_resume, "clear a pause")
    sp = add("set-tracker", cmd_set_tracker, "store the published tracker URL")
    sp.add_argument("--url", required=True)
    sp = add("tailor-input", cmd_tailor_input, "what to hand a CV-tailoring skill for a job")
    sp.add_argument("--job-key", dest="job_key", required=True)
    sp = add("link-prep", cmd_link_prep, "link a tailored CV or a claude.ai prep page to a job (outside runs)")
    sp.add_argument("--job-key", dest="job_key", required=True)
    sp.add_argument("--cv", default=None, help="the CV file's name, no folder (found under profile.json cv_dir)")
    sp.add_argument("--url", action="append", default=None, help="a https://claude.ai/... prep page (repeatable)")
    sp.add_argument("--clear", action="store_true", help="drop the job's links first")
    sp.add_argument("--show", action="store_true", help="print the job's current links; changes nothing")
    add("refilter", cmd_refilter, "re-run the title/location filters after a config edit")
    sp = add("applications", cmd_applications, "applications the user's mail confirms (Already sent)")
    sp.add_argument("--days", type=int, default=None)
    sp = add("requeue-verify", cmd_requeue_verify, "queue checked open jobs for a fresh strict check")
    sp.add_argument("--all", action="store_true")
    sp.add_argument("--job-keys", dest="job_keys", default=None, help="comma-separated job keys")
    sp = add("reaudit", cmd_reaudit, "re-run the current audit rules on every stored strict check")
    sp.add_argument("--dry-run", dest="dry_run", action="store_true", help="report, write nothing")
    sp = add("record-missed", cmd_record_missed, "run.sh only: record a scheduled slot that ended with no run")
    sp.add_argument("--reason", required=True)
    sp = add("suggest-boards", cmd_suggest_boards, "companies with 2+ open scored LinkedIn-only jobs and no board")
    sp.add_argument("--limit", type=int, default=None)
    sp.add_argument("--probe", action="store_true", help="also try their Greenhouse/Lever/Ashby/Workable boards "
                                                         "(network)")
    # Setup, CV and ledger, tailor hand-off (outside runs only; scripts/jsetup.py)
    add("setup-show", cmd_setup_show, "setup: what the config holds and which answers are missing (reads only)")
    add("setup-init", cmd_setup_init, "setup: create the config directory and only the files it lacks")
    # allow_abbrev=False: the guard recognises --confirm-recipient-change by name; no shorter spelling.
    sp = sub.add_parser("setup-apply", help="setup: save one group of answers (JSON object)", allow_abbrev=False)
    sp.set_defaults(fn=cmd_setup_apply)
    payload(sp)
    sp.add_argument("--confirm-recipient-change", dest="confirm_recipient_change", default=None,
                    metavar="ADDRESS", help="change the digest recipient to ADDRESS; asks the user to "
                    "type it again at the terminal (the user runs this in their own terminal)")
    add("unfence", cmd_unfence, "lift the post-run fence (the user runs this in a terminal)")
    sp = add("title-check", cmd_title_check, "setup: how each target title is classified")
    sp.add_argument("--title", action="append", required=True, help="repeatable")
    sp = add("board-probe", cmd_board_probe, "setup: guess public boards from company names (network, writes nothing)")
    sp.add_argument("--company", action="append", required=True, help="repeatable, at most 20")
    sp = add("cv-import", cmd_cv_import, "setup: copy a CV into <config>/cv-source/ and extract its text")
    sp.add_argument("--path", default=None, help="a .docx, .txt, .md or .pdf file")
    sp.add_argument("--stdin", action="store_true", help="the CV text itself (a PDF's transcription, or pasted)")
    sp = add("ledger-stage", cmd_ledger_stage, "setup: stage a drafted ledger and print its sha12")
    sp.add_argument("--stdin", action="store_true", help="the draft as Markdown on stdin")
    sp.add_argument("--file", default=None, help="the draft as a Markdown file")
    sp = add("ledger-lint", cmd_ledger_lint, "check a ledger against references/ledger-format.md")
    sp.add_argument("--file", default=None, help="a ledger file (default: the configured ledger)")
    sp.add_argument("--draft", action="store_true", help="the staged draft")
    sp.add_argument("--cv", action="store_true", help="require the imported CV and check every section-2 number "
                    "against it (the default checks against it whenever setup imported one)")
    sp.add_argument("--no-cv", dest="no_cv", action="store_true", help="skip the check against the imported CV")
    sp = add("ledger-save", cmd_ledger_save, "setup: save the staged draft as the ledger (after explicit approval)")
    sp.add_argument("--approve", required=True, help="the sha12 of the draft the user approved")
    sp.add_argument("--replace", action="store_true", help="replace an existing ledger (keeps a .bak)")
    sp = add("tailor-prep", cmd_tailor_prep, "what to hand cv-tailor for a job (writes the ad file; outside runs)")
    sp.add_argument("--job-key", dest="job_key", required=True)
    sp.add_argument("--stdin", action="store_true", help="the ad text the user pasted")
    return p


def dispatch(argv: list, stdin_text: str | None = None):
    """Run one command in-process and return its JSON-able result (raises CliError)."""
    try:
        argv = jsconf.apply_cli_dirs(list(argv))
    except ValueError as e:
        raise CliError(str(e))
    a = build_parser().parse_args(argv)
    touch_run(a.cmd)
    return a.fn(a, stdin_text)


def _emit(obj) -> None:
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.flush()


def main(argv=None) -> int:
    os.umask(0o077)
    try:
        res = dispatch(sys.argv[1:] if argv is None else argv)
    except CliError as e:
        _emit({"error": str(e)})
        return 1
    except T.ConfigError as e:          # no config directory yet: one clear line, no traceback
        _emit({"error": "no config: %s" % e})
        return 1
    except Exception as e:  # never a bare traceback on stdout: the caller parses JSON
        traceback.print_exc(file=sys.stderr)
        _emit({"error": "%s: %s" % (e.__class__.__name__, e)})
        return 1
    if isinstance(res, dict) and "__raw__" in res:
        sys.stdout.buffer.write(res["__raw__"].encode("utf-8"))
        sys.stdout.flush()
        return 0
    _emit(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
