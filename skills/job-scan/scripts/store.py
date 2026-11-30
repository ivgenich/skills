"""store - SQLite state for job-scan: postings, jobs, applications, messages, health, runs, exports.

All paths derive from STATE (env JOBSCAN_STATE_DIR, see jsconf.py). Directories are created on demand with
mode 700 and files with mode 600. Every write path is idempotent: a re-run of the same input adds
no rows, and per-run counters (miss counts, failure streaks) advance at most once per pass.

v1.2 (lookback runs): postings carry a substitute date (extra.date_source), a job's posted_at is the
EARLIEST known one, and a lookback run marks recent jobs (out of the backlog, flag "recent").
v1.3 (already sent): one `applications` row per application (company + role), built from Gmail mail
to the user only, forward-only status, matched to a job by LinkedIn id or title. Applications never hold
mail bodies, links or people's names: evidence is a kind, a date and a synthesised short subject.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import json
import os
import re
import sqlite3
from functools import lru_cache

import scoring as S
import textnorm as T

import jsconf

SOURCES = ("greenhouse", "lever", "ashby", "workable", "comeet", "workday", "smartrecruiters",
           "linkedin_alert", "linkedin_live", "board_email", "recruiter_email")
# Company boards: a posting missing from two successful fetches of its board closes (mark_missing),
# so these jobs never wait for the age-out or the archive. v1.14 adds Workday and SmartRecruiters.
ATS_SOURCES = ("greenhouse", "lever", "ashby", "workable", "comeet", "workday", "smartrecruiters")
# linkedin_live: rows written by versions that read LinkedIn's search pages. Nothing ingests it any
# more (LinkedIn is read only through its alert emails); the name stays so old databases still load.
LI_SOURCES = ("linkedin_alert", "linkedin_live")
INGEST_SOURCES = tuple(s for s in ("greenhouse", "lever", "ashby", "workable", "comeet", "workday",
                                   "smartrecruiters", "linkedin_alert", "board_email", "recruiter_email"))
MAIL_SOURCES = ("board_email", "recruiter_email")
SK_RX = {
    "greenhouse": r"^gh:[^:\s]+:\S+$", "lever": r"^lv:[^:\s]+:\S+$", "ashby": r"^ab:[^:\s]+:\S+$",
    "workable": r"^wk:[^:\s]+:\S+$", "comeet": r"^cm:[^:\s]+:\S+$",
    # v1.14: wd:<tenant>/<wdN>/<site>:<jobId> (the slug keeps its slashes) and sr:<company id>:<postingId>
    "workday": r"^wd:[^:\s]+:\S+$", "smartrecruiters": r"^sr:[^:\s]+:\S+$",
    "linkedin_alert": r"^li:\d+$", "linkedin_live": r"^li:\d+$",
    "board_email": r"^mail:[^:\s]+:\d+$", "recruiter_email": r"^mail:[^:\s]+:\d+$",
}
WORKPLACES = ("onsite", "hybrid", "remote", "unknown")
RANK = {"applied": 1, "viewed": 2, "interviewing": 3, "rejected": 4, "offer": 4}
MANUAL_STATUSES = ("new", "shortlist", "applied", "interviewing", "rejected", "offer", "skipped")
STATUS_KINDS = ("linkedin_status", "ats_status", "application_sent")
# Parser generation a message was processed with. NULL = before v1.2/v1.3: a lookback run re-reads
# such LinkedIn alerts (to date their jobs) and the apps backfill re-reads such status mail.
CURRENT_GEN = 3
EVIDENCE_LABELS = {
    "linkedin_apply": "LinkedIn Easy Apply", "linkedin_viewed": "Viewed on LinkedIn",
    "ats_confirmation": "Application confirmation", "interview": "Interview mail",
    "rejection": "Rejection mail", "offer": "Offer mail", "status": "Status mail", "seed": "Applied list",
}
NO_ROLE = "(role not stated)"
IGNORED_SUBJECT = "Other mail"     # stored subject of ignored mail (no names, no addresses)
OWN_SUBJECT = "Own message"        # the user's own reply inside a fetched thread: never read

# Columns added after v1.1. connect() adds whichever an existing database lacks (ALTER TABLE), so a
# live state.db upgrades in place; a fresh one gets them the same way.
NEW_COLUMNS = {
    "runs": (("lookback_days", "INTEGER"), ("apps_since", "TEXT"), ("backfill", "INTEGER DEFAULT 0")),
    "jobs": (("sent_at", "TEXT"), ("app_status", "TEXT"), ("app_key", "TEXT"), ("recent_at", "TEXT")),
    "applications": (("app_key", "TEXT"), ("li_job_id", "TEXT"), ("job_key", "TEXT"), ("first_sent_at", "TEXT"),
                     ("status_at", "TEXT"), ("evidence_json", "TEXT"), ("msg_ids", "TEXT"),
                     ("exported_state", "TEXT"), ("exported_prev", "TEXT"), ("exported_run", "TEXT"),
                     ("exported_at", "TEXT")),
    "messages": (("gen", "INTEGER"),),
    "events": (("kind", "TEXT"), ("li_job_id", "TEXT")),
}


# ---------------------------------------------------------------------------------------------
# Paths, files, time
# ---------------------------------------------------------------------------------------------

def state_dir() -> str:
    return jsconf.state_dir()


def spath(*parts) -> str:
    return os.path.join(state_dir(), *parts)


def ensure_dir(path: str) -> str:
    if not os.path.isdir(path):
        os.makedirs(path, mode=0o700, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def write_file(path: str, text: str) -> str:
    """Atomic (temp file + rename), mode 600: a concurrent reader such as the guard reading
    run.flag sees the old file or the new one, never half of one."""
    ensure_dir(os.path.dirname(path))
    tmp = "%s.tmp-%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        remove(tmp)
        raise
    return path


def write_json(path: str, obj) -> str:
    return write_file(path, json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def read_text(path: str, default: str = "") -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return default


def remove(path: str) -> bool:
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def tz():
    name = T.load_config("profile.json").get("tz") or "UTC"
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return None


def parse_iso(s) -> dt.datetime | None:
    """ISO-8601 (with Z, offsets, any fraction length, or a bare date) or RFC 2822 -> aware UTC."""
    if s is None or s == "":
        return None
    if isinstance(s, dt.datetime):
        d = s
    else:
        txt = str(s).strip()
        d = None
        m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?)(\.\d+)?)?\s*(Z|[+-]\d{2}:?\d{2})?$", txt)
        if m:
            date, time_, frac, off = m.groups()
            core = date + ("T" + (time_ if time_.count(":") == 2 else time_ + ":00") if time_ else "T00:00:00")
            if frac:
                core += (frac + "000000")[:7]
            if off and off != "Z":
                off = off if ":" in off else off[:3] + ":" + off[3:]
                core += off
            else:
                core += "+00:00"
            try:
                d = dt.datetime.fromisoformat(core)
            except ValueError:
                d = None
        if d is None:
            try:
                d = email.utils.parsedate_to_datetime(txt)
            except (TypeError, ValueError, IndexError):
                return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc)


def now() -> dt.datetime:
    fake = os.environ.get("JOBSCAN_NOW")
    if fake:
        d = parse_iso(fake)
        if d:
            return d
    return dt.datetime.now(dt.timezone.utc)


def iso(d: dt.datetime | None = None) -> str:
    d = d or now()
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local(d: dt.datetime | None = None) -> dt.datetime:
    d = d or now()
    z = tz()
    return d.astimezone(z) if z else d.astimezone()


def today_local() -> str:
    return local().strftime("%Y-%m-%d")


def iso_or_none(s) -> str | None:
    d = parse_iso(s)
    return iso(d) if d else None


def local_midnight_utc(day: dt.date) -> str:
    """The start of a local (profile time zone) calendar day, as a UTC ISO string."""
    z = tz()
    m = dt.datetime(day.year, day.month, day.day, tzinfo=z) if z else dt.datetime(day.year, day.month,
                                                                                    day.day).astimezone()
    return iso(m)


def local_date_of(s) -> dt.date | None:
    d = parse_iso(s)
    return local(d).date() if d else None


_AGO_UNITS = (("second", "seconds"), ("sec", "seconds"), ("minute", "minutes"), ("min", "minutes"),
              ("hour", "hours"), ("hr", "hours"), ("day", "days"), ("week", "weeks"), ("wk", "weeks"),
              ("month", "months"), ("mo", "months"), ("year", "years"), ("yr", "years"))
_AGO_RX = re.compile(r"(?<![\w])(?:(\d{1,3})\s*\+?|an?|one)\s*(%s)s?\.?\s+ago\b"
                     % "|".join(u for u, _ in _AGO_UNITS))
_HE_UNITS = {"שנייה": ("seconds", 1), "שניות": ("seconds", None), "דקה": ("minutes", 1), "דקות": ("minutes", None),
             "שעה": ("hours", 1), "שעתיים": ("hours", 2), "שעות": ("hours", None), "יום": ("days", 1),
             "יומיים": ("days", 2), "ימים": ("days", None), "שבוע": ("weeks", 1), "שבועיים": ("weeks", 2),
             "שבועות": ("weeks", None), "חודש": ("months", 1), "חודשיים": ("months", 2),
             "חודשים": ("months", None), "שנה": ("years", 1), "שנתיים": ("years", 2), "שנים": ("years", None)}
_HE_AGO_RX = re.compile(r"לפני\s+(?:(\d{1,3})\s*\+?\s*)?([א-ת]+)")


def _delta(unit: str, n: int) -> dt.timedelta:
    if unit == "months":
        return dt.timedelta(days=30 * n)
    if unit == "years":
        return dt.timedelta(days=365 * n)
    return dt.timedelta(**{unit: n})


def parse_posted_ago(text, ref: dt.datetime | None = None) -> dt.datetime | None:
    """A LinkedIn card's relative age ("Just now", "4 hours ago", "1 week ago", "Reposted 3 days ago",
    "30+ days ago", Hebrew "לפני 3 ימים") -> an aware UTC datetime counted back from `ref` (the run
    time). Anything else -> None: a date is never guessed (contract v1.2 #2)."""
    s = T.ws_norm(text).lower()
    if not s or len(s) > 120:
        return None
    ref = ref or now()
    if re.search(r"\bjust now\b|\bmoments? ago\b|\bfew seconds ago\b|^now$|הרגע|^עכשיו$", s):
        return ref
    if re.search(r"\byesterday\b|^אתמול$", s):
        return ref - dt.timedelta(days=1)
    if re.search(r"^today$|^היום$", s):
        return ref
    m = _AGO_RX.search(s)
    if m:
        n = int(m.group(1)) if m.group(1) else 1
        unit = dict(_AGO_UNITS)[m.group(2)]
        return ref - _delta(unit, n)
    m = _HE_AGO_RX.search(s)
    if m and m.group(2) in _HE_UNITS:
        unit, fixed = _HE_UNITS[m.group(2)]
        n = int(m.group(1)) if m.group(1) else (fixed or 0)
        if n:
            return ref - _delta(unit, n)
    return None


# ---------------------------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS runs(
  run_id TEXT PRIMARY KEY, mode TEXT, status TEXT, started_at TEXT, finished_at TEXT, expires_at TEXT,
  session_id TEXT, since TEXT, first_run INTEGER DEFAULT 0, error TEXT, digest_sent INTEGER,
  tracker INTEGER, digest_json TEXT, local_date TEXT);
CREATE TABLE IF NOT EXISTS jobs(
  job_key TEXT PRIMARY KEY, company TEXT, company_norm TEXT, title TEXT, title_norm TEXT, title_en TEXT,
  location TEXT, city TEXT, tier TEXT, workplace TEXT, family TEXT, level TEXT, function TEXT,
  family_reason TEXT, passes INTEGER DEFAULT 0, drop_reason TEXT, agency INTEGER DEFAULT 0,
  backlog INTEGER DEFAULT 0, repost INTEGER DEFAULT 0, status TEXT DEFAULT 'open', closed_at TEXT,
  first_seen TEXT, last_seen TEXT, posted_at TEXT, first_run_id TEXT, last_run_id TEXT,
  has_jd INTEGER DEFAULT 0, jd_len INTEGER DEFAULT 0,
  labels_json TEXT, labeled_at TEXT, why TEXT, fit0 REAL, fit INTEGER, bucket TEXT,
  verify_json TEXT, verified_at TEXT, verify_skipped INTEGER DEFAULT 0, share_confirmed REAL,
  hard_gate_missing INTEGER, match TEXT, gap TEXT,
  status_manual TEXT, status_note TEXT, status_updated_at TEXT, digested_at TEXT,
  exported_state TEXT, exported_prev TEXT, exported_run TEXT, exported_at TEXT);
CREATE TABLE IF NOT EXISTS postings(
  source_key TEXT PRIMARY KEY, job_key TEXT, source TEXT, board TEXT, company TEXT, title TEXT,
  location TEXT, workplace TEXT, url TEXT, apply_url TEXT, posted_at TEXT, li_job_id TEXT,
  extra_json TEXT, desc_len INTEGER DEFAULT 0, first_seen TEXT, last_seen TEXT, last_run_id TEXT,
  status TEXT DEFAULT 'open', miss_count INTEGER DEFAULT 0, miss_pass TEXT, closed_at TEXT);
CREATE INDEX IF NOT EXISTS postings_job ON postings(job_key);
CREATE INDEX IF NOT EXISTS postings_li ON postings(li_job_id);
CREATE INDEX IF NOT EXISTS postings_board ON postings(board);
CREATE TABLE IF NOT EXISTS messages(
  msg_id TEXT PRIMARY KEY, thread_id TEXT, kind TEXT, sender TEXT, subject TEXT, date TEXT,
  processed_at TEXT, run_id TEXT, result TEXT, body_path TEXT, extracted INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS messages_thread ON messages(thread_id);
CREATE TABLE IF NOT EXISTS applications(
  app_id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT, company_norm TEXT, role TEXT, role_norm TEXT,
  status TEXT, rank INTEGER, source TEXT, evidence TEXT, date TEXT, updated_at TEXT, changed_run TEXT,
  digested INTEGER DEFAULT 1, UNIQUE(company_norm, role_norm));
CREATE TABLE IF NOT EXISTS events(
  msg_id TEXT, status TEXT, company TEXT, company_norm TEXT, role TEXT, evidence TEXT, date TEXT,
  app_id INTEGER, advanced INTEGER, run_id TEXT, created_at TEXT, PRIMARY KEY(msg_id, status));
CREATE TABLE IF NOT EXISTS health(
  source TEXT PRIMARY KEY, kind TEXT, ok INTEGER, http INTEGER, count INTEGER, error TEXT,
  streak INTEGER DEFAULT 0, prev_streak INTEGER DEFAULT 0, last_pass TEXT, last_ok_at TEXT,
  last_at TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS exports(
  seq INTEGER PRIMARY KEY, run_id TEXT, doc_id TEXT UNIQUE, file_path TEXT, created_at TEXT,
  jobs INTEGER, closed INTEGER, state TEXT DEFAULT 'written');
CREATE TABLE IF NOT EXISTS prep_links(
  job_key TEXT PRIMARY KEY, cv TEXT, urls_json TEXT, updated_at TEXT);
"""


def connect() -> sqlite3.Connection:
    root = ensure_dir(state_dir())
    try:
        if os.stat(root).st_mode & 0o077:
            os.chmod(root, 0o700)
    except OSError:
        pass
    path = spath("state.db")
    new = not os.path.exists(path)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    if new:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    conn.executescript(SCHEMA)
    if get_meta(conn, "schema") is None:
        set_meta(conn, "schema", "1")
    _ensure_columns(conn)
    _migrate_v13(conn)
    _migrate_v14(conn)
    _migrate_v15(conn)
    _migrate_v16(conn)
    _migrate_v18(conn)
    _migrate_v19(conn)
    _migrate_v20(conn)
    _migrate_v22(conn)
    _migrate_v21(conn)
    _migrate_v23(conn)
    load_seed(conn)
    _fill_app_keys(conn)
    conn.commit()
    return conn


def _ensure_columns(conn) -> None:
    for table, cols in NEW_COLUMNS.items():
        have = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()}
        for name, decl in cols:
            if name not in have:
                try:
                    conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, decl))
                except sqlite3.OperationalError as e:  # a concurrent process added it first
                    if "duplicate column" not in str(e).lower():
                        raise
    conn.execute("CREATE INDEX IF NOT EXISTS applications_li ON applications(li_job_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS applications_job ON applications(job_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS jobs_company ON jobs(company_norm)")


def _migrate_v13(conn) -> None:
    """Once per database: applications made from mail by the v1.1 parser (company-level LinkedIn
    events, raw evidence text) are rebuilt from scratch. Seed rows are reloaded from the config, and
    the status mail they came from is re-read by the first run's 90-day backfill (its messages have
    gen NULL, so seen-messages reports them unseen during that run)."""
    if get_meta(conn, "apps_v13") is not None:
        return
    legacy = (one(conn, "SELECT COUNT(*) AS n FROM events") or {}).get("n", 0) + (
        one(conn, "SELECT COUNT(*) AS n FROM applications WHERE source!='seed'") or {}).get("n", 0)
    if legacy:
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM applications")
        conn.execute("UPDATE jobs SET sent_at=NULL, app_status=NULL, app_key=NULL")
        set_meta(conn, "seed_loaded", None)
    set_meta(conn, "apps_v13", iso())


def _migrate_v14(conn) -> None:
    """Once per database: ignored mail ('other') keeps only its sender's domain and a fixed subject.
    v1.1 stored calendar invitations with interviewers' names and the user's address in the subject."""
    if get_meta(conn, "msgs_v14") is not None:
        return
    for m in rows(conn, "SELECT msg_id, sender FROM messages WHERE kind='other'"):
        conn.execute("UPDATE messages SET sender=?, subject=? WHERE msg_id=?",
                     (_sender_domain(m["sender"]), IGNORED_SUBJECT, m["msg_id"]))
    set_meta(conn, "msgs_v14", iso())


def _migrate_v15(conn) -> None:
    """Once per database that ran v1.3 code: applications are rebuilt with the v1.5 name rules. The
    v1.3 name rules kept junk such as "Planet Express - Here's what to expect" and "role of ...".
    Mail applications and events are deleted, their status mail is marked for re-reading (gen NULL),
    the next two runs backfill again, and the app_ rows the tracker shows are retired by the next
    export (meta retire_app_keys)."""
    if get_meta(conn, "apps_v15") is not None:
        return
    shown = [r["app_key"] for r in rows(conn, "SELECT app_key FROM applications WHERE exported_state IS NOT NULL "
                                              "AND exported_state!='merged' AND app_key IS NOT NULL")]
    if one(conn, "SELECT 1 AS x FROM applications WHERE source='mail' LIMIT 1") or shown:
        keep = _json_list(get_meta(conn, "retire_app_keys"))
        set_meta(conn, "retire_app_keys", json.dumps(sorted(set(keep) | {"app_" + k for k in shown})))
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM applications")
        conn.execute("UPDATE jobs SET sent_at=NULL, app_status=NULL, app_key=NULL")
        conn.execute("UPDATE messages SET gen=NULL WHERE kind IN (%s)" % ",".join("'%s'" % k for k in STATUS_KINDS))
        for k in ("seed_loaded", "apps_backfill_done", "apps_backfill_runs"):
            set_meta(conn, k, None)
    set_meta(conn, "apps_v15", iso())


_ALERT_HEADER_TITLE = re.compile(r"^(?:new jobs match|a new job matches|jobs? (?:that )?match(?:es)?) your preferences\.?$",
                                 re.I)
_BADGE_WORDS = re.compile(r"(?i)applicant|growing|hiring|connection|alum|apply|promoted|actively|early|school|reposted|"
                          r"viewed|verified|benefit|salary|\$|₪")


def _migrate_v16(conn) -> None:
    """Once per database: LinkedIn-alert jobs whose fields a header line shifted ("New jobs match your
    preferences." read as the title) are repaired in place, from their own postings: title <- company,
    company <- location, location <- the first badge when it is not a badge. The filters then run
    again, so roles the shift hid reach the tracker after the next run scores them."""
    if get_meta(conn, "alerts_v16") is not None:
        return
    for job in rows(conn, "SELECT * FROM jobs"):
        if not _ALERT_HEADER_TITLE.match((job["title"] or "").strip()):
            continue
        fixed = None
        for p in rows(conn, "SELECT * FROM postings WHERE job_key=? ORDER BY first_seen", (job["job_key"],)):
            if not _ALERT_HEADER_TITLE.match((p["title"] or "").strip()):
                continue
            try:
                ex = json.loads(p["extra_json"] or "{}")
            except ValueError:
                ex = {}
            badges = [b for b in (ex.get("badges") or []) if isinstance(b, str)]
            loc = badges[0] if badges and not _BADGE_WORDS.search(badges[0]) else ""
            if loc:
                ex["badges"] = badges[1:]
            title, company = (p["company"] or "").strip(), (p["location"] or "").strip()
            if not title:
                continue
            conn.execute("UPDATE postings SET title=?, company=?, location=?, workplace=?, extra_json=? WHERE source_key=?",
                         (title, company, loc, p["workplace"] or "unknown", json.dumps(ex, ensure_ascii=False),
                          p["source_key"]))
            fixed = fixed or (title, company, loc, p["workplace"] or "unknown", p["source_key"])
        if not fixed:   # a later, clean sighting already corrected the posting: the job takes its fields
            p = one(conn, "SELECT * FROM postings WHERE job_key=? AND title IS NOT NULL AND title!='' "
                          "ORDER BY last_seen DESC LIMIT 1", (job["job_key"],))
            if p and not _ALERT_HEADER_TITLE.match((p["title"] or "").strip()):
                fixed = (p["title"].strip(), (p["company"] or "").strip(), (p["location"] or "").strip(),
                         p["workplace"] or "unknown", p["source_key"])
        if not fixed:
            continue
        title, company, loc, workplace, sk = fixed
        agency = T.job_key_for(company, title, sk)[1]
        twin = None if agency else one(conn, "SELECT * FROM jobs WHERE company_norm=? AND title_norm=? AND job_key!=? "
                                             "ORDER BY first_seen LIMIT 1",
                                       (T.norm_company(company), T.norm_title(title), job["job_key"]))
        if twin:
            # The same role under another LinkedIn listing: one job. Its postings move over; a row the
            # tracker already shows is retired by the next export (meta merged_job_keys).
            conn.execute("UPDATE postings SET job_key=? WHERE job_key=?", (twin["job_key"], job["job_key"]))
            conn.execute("UPDATE jobs SET posted_at=CASE WHEN posted_at IS NULL OR (? IS NOT NULL AND ? < posted_at) "
                         "THEN COALESCE(?, posted_at) ELSE posted_at END, first_seen=MIN(first_seen, ?) WHERE job_key=?",
                         (job["posted_at"], job["posted_at"], job["posted_at"], job["first_seen"], twin["job_key"]))
            if job["exported_state"]:
                merged = {k: v for k, v in (_json_dict(get_meta(conn, "merged_job_keys"))).items()}
                merged[job["job_key"]] = twin["job_key"]
                set_meta(conn, "merged_job_keys", json.dumps(merged, sort_keys=True))
            conn.execute("UPDATE applications SET job_key=NULL WHERE job_key=?", (job["job_key"],))
            conn.execute("DELETE FROM jobs WHERE job_key=?", (job["job_key"],))
            continue
        c = classify_job(title, loc, workplace)
        conn.execute(
            "UPDATE jobs SET title=?, title_norm=?, company=?, company_norm=?, location=?, city=?, tier=?, workplace=?, "
            "family=?, level=?, function=?, family_reason=?, passes=?, drop_reason=?, agency=? WHERE job_key=?",
            (title, T.norm_title(title), company, T.norm_company(company), loc, c["loc"]["city"], c["loc"]["tier"],
             workplace if workplace != "unknown" else c["loc"]["workplace"], c["fam"]["family"], c["fam"]["level"],
             c["fam"]["function"], c["fam"]["reason"], 1 if c["passes"] else 0, c["drop"], 1 if agency else 0,
             job["job_key"]))
    set_meta(conn, "alerts_v16", iso())


def _migrate_v18(conn) -> None:
    """Once per database (v1.8): location left the fit score, so every labeled job's fit0/fit/bucket is
    recomputed from its stored labels and strict-check result. Jobs without labels are not touched."""
    if get_meta(conn, "fit_v18") is not None:
        return
    for r in rows(conn, "SELECT job_key FROM jobs WHERE labels_json IS NOT NULL AND labels_json != '' ORDER BY job_key"):
        refresh_fit(conn, r["job_key"])
    set_meta(conn, "fit_v18", iso())


def _migrate_v19(conn) -> None:
    """Once per database (v1.10): jobs.reverify, set by `requeue-verify` so pending-verify hands an
    already-checked job out again; apply-verify clears it. The old verify_json stays meanwhile."""
    if get_meta(conn, "verify_v19") is not None:
        return
    have = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if "reverify" not in have:
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN reverify INTEGER DEFAULT 0")
        except sqlite3.OperationalError as e:  # a concurrent process added it first
            if "duplicate column" not in str(e).lower():
                raise
    set_meta(conn, "verify_v19", iso())


def _migrate_v20(conn) -> None:
    """Once per database (v1.11): jobs.li_checked_at. Older versions read LinkedIn's public job
    page; the column stays so existing databases keep their schema, and nothing writes it now."""
    if get_meta(conn, "li_v20") is not None:
        return
    have = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if "li_checked_at" not in have:
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN li_checked_at TEXT")
        except sqlite3.OperationalError as e:  # a concurrent process added it first
            if "duplicate column" not in str(e).lower():
                raise
    set_meta(conn, "li_v20", iso())


def _migrate_v21(conn) -> None:
    """Once per database (v1.13): jobs.relabel, set when a labeled job's first ad arrives
    (queue_relabel, from _store_jd) so pending-labels hands it out again with the ad; apply-labels
    clears it. The old labels (and so the bucket) stay meanwhile."""
    if get_meta(conn, "relabel_v21") is not None:
        return
    have = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if "relabel" not in have:
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN relabel INTEGER DEFAULT 0")
        except sqlite3.OperationalError as e:  # a concurrent process added it first
            if "duplicate column" not in str(e).lower():
                raise
    set_meta(conn, "relabel_v21", iso())


def _migrate_v23(conn) -> None:
    """Once per database (v2.0): the remote-in-the-search-region tier is `remote_local` (it was
    `remote_il` while the scan was tied to one country)."""
    if get_meta(conn, "tier_v23") is not None:
        return
    conn.execute("UPDATE jobs SET tier='remote_local' WHERE tier='remote_il'")
    set_meta(conn, "tier_v23", iso())


_ALERT_NAME_KEYS = ("alert_name", "alert")
_ALERT_HEADER_CUT = re.compile(r"\s*(?:new jobs match|a new job matches|jobs? (?:that )?match(?:es)?) your preferences",
                               re.I)


def _migrate_v22(conn) -> None:
    """Once per database (v1.13): LinkedIn-alert postings whose alert name (extra.alert_name and
    extra.alert) is email body text get a real name back. The old pattern ran through every job to
    the footer ("This email was intended for <name> (<title>)").
    The new name is the clean one other postings of the same saved search carry, else the text
    before the "New jobs match your preferences" header, else "". Uses alerts.clean_alert_name;
    without alerts.py the migration waits for a later connect()."""
    if get_meta(conn, "alerts_v22") is not None:
        return
    try:
        import alerts as _alerts
        clean = _alerts.clean_alert_name
    except Exception:
        return
    posts, by_search = [], {}
    for p in rows(conn, "SELECT source_key, extra_json FROM postings WHERE source='linkedin_alert'"):
        ex = _json_dict(p["extra_json"])
        posts.append((p["source_key"], ex))
        ss = str(ex.get("saved_search_id") or "")
        for k in _ALERT_NAME_KEYS:
            v = ex.get(k)
            if ss and isinstance(v, str) and v and clean(v) == v:
                names = by_search.setdefault(ss, {})
                names[v] = names.get(v, 0) + 1
    for sk, ex in posts:
        changed = False
        for k in _ALERT_NAME_KEYS:
            v = ex.get(k)
            if v is None or v == "" or (isinstance(v, str) and clean(v) == v):
                continue
            names = by_search.get(str(ex.get("saved_search_id") or "")) or {}
            if names:
                new = sorted(names.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            else:
                m = _ALERT_HEADER_CUT.search(v) if isinstance(v, str) else None
                new = (clean(v[:m.start()]) if m else None) or ""
            ex[k] = new
            changed = True
        if changed:
            conn.execute("UPDATE postings SET extra_json=? WHERE source_key=?", (json.dumps(ex, ensure_ascii=False), sk))
    set_meta(conn, "alerts_v22", iso())


def _json_dict(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def merged_job_keys(conn) -> dict:
    """{old job_key: job_key it merged into} for rows the tracker shows that a repair merged away."""
    return {k: v for k, v in _json_dict(get_meta(conn, "merged_job_keys")).items() if isinstance(k, str)}


def retired_app_keys(conn) -> list:
    """app_ rows the tracker still shows from before the v1.5 rebuild (see _migrate_v15)."""
    return [k for k in _json_list(get_meta(conn, "retire_app_keys")) if isinstance(k, str)]


def _fill_app_keys(conn) -> None:
    for a in rows(conn, "SELECT app_id, company_norm, role_norm FROM applications WHERE app_key IS NULL"):
        conn.execute("UPDATE applications SET app_key=? WHERE app_id=?",
                     (app_key_for(a["company_norm"], a["role_norm"] or ""), a["app_id"]))


def get_meta(conn, key: str, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_meta(conn, key: str, value) -> None:
    if value is None:
        conn.execute("DELETE FROM meta WHERE key=?", (key,))
    else:
        conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, str(value)))


def rows(conn, sql: str, args=()) -> list:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def one(conn, sql: str, args=()):
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


# ---------------------------------------------------------------------------------------------
# Runs and the run flag
# ---------------------------------------------------------------------------------------------

def flag_path() -> str:
    return spath("run.flag")


def active_flag() -> dict | None:
    """The run.flag contents if it exists and has not expired."""
    f = read_json(flag_path())
    if not isinstance(f, dict) or not f.get("run_id"):
        return None
    exp = parse_iso(f.get("expires_at"))
    if exp is not None and exp <= now():
        return None
    return f


def active_run_id() -> str | None:
    f = active_flag()
    return f["run_id"] if f else None


def baseline_done(conn) -> bool:
    return get_meta(conn, "baseline_done") is not None


def is_baseline(conn) -> bool:
    """True while no run has ever finished successfully: everything ingested now is backlog."""
    return not baseline_done(conn)


def run_dir(run_id: str, *sub) -> str:
    return ensure_dir(spath("runs", run_id, *sub))


# ---------------------------------------------------------------------------------------------
# Applications (seed + mail), forward-only (contract v1.3 #1-#3)
# ---------------------------------------------------------------------------------------------

def app_key_for(company_norm: str, role_norm: str) -> str:
    """sha1(company_norm + "|" + role_norm)[:16]; role_norm is "" when the role is unknown."""
    return T.sha16("%s|%s" % (company_norm or "", role_norm or ""))


@lru_cache(maxsize=4096)
def company_forms(company_norm) -> tuple:
    """Every company_norm that textnorm.company_match_key reads as this one's company (contract
    v1.12): the name and its web-domain spellings ("vandelay9", "www.vandelay9", "vandelay9.com",
    "www.vandelay9.io", ...). Only the comparison changes; stored names and keys stay as they are."""
    if company_norm is None:
        return ()
    key = T.company_match_key(company_norm)
    if not key:
        return (company_norm,)
    forms = {company_norm, key, "www." + key}
    for suffix in T.WEB_SUFFIXES:
        forms.update((key + suffix, "www." + key + suffix))
    return tuple(sorted(f for f in forms if T.company_match_key(f) == key))


def _in_sql(col: str, values) -> tuple:
    """(sql, args) for `col IN (?, ...)`; an empty list matches nothing."""
    values = tuple(values)
    if not values:
        return "0", ()
    return "%s IN (%s)" % (col, ",".join("?" * len(values))), values


def same_company_sql(company_norm, col: str = "company_norm") -> tuple:
    """(sql, args): `col` names company_norm's company under company_match_key (contract v1.12). An
    IN list of company_forms, so the company_norm index still serves the query, and a name without
    a domain spelling in the data matches exactly the rows `col = company_norm` matched."""
    return _in_sql(col, company_forms(company_norm))


# Links (meeting, scheduling, tracking) and e-mail addresses (a person's name) never enter an
# application, nor the placeholders a sanitised fixture uses for them.
_NO_LINKS = re.compile(r"(?i)(?:https?://|www\.)\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\[(?:links?|names?|e-?mail) removed\]")
MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def safe_text(s, n: int = 120) -> str:
    """Text an application may keep: tokens scrubbed, every link and e-mail address removed,
    whitespace collapsed, capped at n characters."""
    return T.ws_norm(_NO_LINKS.sub(" ", T.scrub_text(s or "")))[:n].strip(" -|·,;:")


def _json_list(s) -> list:
    try:
        v = json.loads(s) if s else []
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def short_date(s) -> str:
    """'2031-03-30' or an ISO timestamp -> '30 Mar' (local calendar day); '' when unknown."""
    if not s:
        return ""
    d = local_date_of(s) if "T" in str(s) else None
    if d is None:
        try:
            d = dt.date.fromisoformat(str(s)[:10])
        except ValueError:
            return ""
    return "%d %s" % (d.day, MON[d.month - 1])


def load_seed(conn) -> None:
    seed = T.load_config("applied_seed.json") if os.path.exists(
        os.path.join(T.config_dir(), "applied_seed.json")) else {"companies": []}
    stamp = get_meta(conn, "seed_loaded")
    sig = json.dumps(seed.get("companies", []), sort_keys=True)
    if stamp == T.sha16(sig):
        return
    for c in seed.get("companies", []):
        name = c.get("company") or ""
        cn = T.norm_company(name)
        st = str(c.get("status") or "applied").lower()
        if not cn or st not in RANK:
            continue
        rn = T.norm_title(c.get("role")) if c.get("role") else ""
        cur = one(conn, "SELECT * FROM applications WHERE company_norm=? AND role_norm=?", (cn, rn))
        if cur is None:
            ev = [{"kind": "seed", "date": None, "subject_short": "Applied list"}]
            conn.execute("INSERT INTO applications(company,company_norm,role,role_norm,status,rank,source,"
                         "evidence,date,updated_at,digested,app_key,evidence_json,msg_ids) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?,'[]')",
                         (name, cn, c.get("role") or "", rn, st, RANK[st], "seed", "applied_seed.json",
                          seed.get("as_of"), iso(), app_key_for(cn, rn), json.dumps(ev)))
        elif RANK[st] > (cur["rank"] or 0):
            conn.execute("UPDATE applications SET status=?, rank=?, updated_at=? WHERE app_id=?",
                         (st, RANK[st], iso(), cur["app_id"]))
    set_meta(conn, "seed_loaded", T.sha16(sig))


def roles_match(a: str, b: str) -> bool:
    return title_score(a, b) > 0


_TOK = re.compile(r"\w+")


def title_score(a: str, b: str) -> float:
    """How well two normalised titles match (contract v1.3 #3): 0 = no match; otherwise equal >
    one contains the other > token Jaccard >= 0.6, higher is better."""
    if not a or not b:
        return 0.0
    if a == b:
        return 3.0
    ta, tb = set(_TOK.findall(a)), set(_TOK.findall(b))
    if not ta or not tb:
        return 0.0
    if ta == tb:
        return 2.9
    jac = len(ta & tb) / len(ta | tb)
    short, long_ = sorted((a, b), key=len)
    if (len(short) >= 8 and short in long_) or (min(len(ta), len(tb)) >= 2 and (ta <= tb or tb <= ta)):
        return 2.0 + jac
    if jac >= 0.6:
        return 1.0 + jac
    return 0.0


def evidence_kind(ev: dict, msg: dict | None = None) -> str:
    k = str(ev.get("kind") or "").strip().lower()
    status = str(ev.get("status") or "").strip().lower()
    if k == "application_sent":
        return "linkedin_apply"
    if status == "viewed":
        return "linkedin_viewed"
    if status == "interviewing":
        return "interview"
    if status == "rejected":
        return "rejection"
    if status == "offer":
        return "offer"
    if "linkedin.com" in str((msg or {}).get("sender") or "").lower():
        return "linkedin_apply"
    return "ats_confirmation"


def subject_short(kind: str, company: str, role: str) -> str:
    """Synthesised from parsed fields, never copied from the mail: a subject line may name a person."""
    what = ("%s at %s" % (role, company)) if role else company
    return safe_text("%s: %s" % (EVIDENCE_LABELS.get(kind, "Status mail"), what), 140)


# The same company under a longer or shorter name, cut at a word boundary: "Wernham & Hogg" (an ATS mail)
# and "Wernham & Hogg Israel R&D Center" (LinkedIn), "Globex" and "Globex Studio"; never "Contoso" and "Contosonic".
# Read on match keys (contract v1.12), so "wernham & hogg.com" counts as "wernham & hogg".
def _same_co_prefix(k: str, key: str) -> bool:
    return k != key and len(k) >= 3 and (k.startswith(key + " ") or key.startswith(k + " "))


def _match_app(conn, where: str, args: tuple, rn: str, li: str | None):
    if rn:
        a = one(conn, "SELECT * FROM applications WHERE %s AND role_norm=? ORDER BY app_id LIMIT 1" % where,
                args + (rn,))
        if a:
            return a
        best = (0.0, None)
        for a in rows(conn, "SELECT * FROM applications WHERE %s AND role_norm!='' ORDER BY app_id" % where, args):
            if li and a.get("li_job_id") and a["li_job_id"] != li:
                continue  # a different LinkedIn job at the same company
            s = title_score(a["role_norm"], rn)
            if s > best[0]:
                best = (s, a)
        return best[1]
    # A company-level event (no role) attaches to the newest application at that company.
    return one(conn, "SELECT * FROM applications WHERE %s ORDER BY "
                     "CASE WHEN first_sent_at IS NULL THEN 1 ELSE 0 END, first_sent_at DESC, app_id DESC LIMIT 1" % where,
               args)


def _find_app(conn, cn: str, rn: str, li: str | None):
    if li:
        a = one(conn, "SELECT * FROM applications WHERE li_job_id=? ORDER BY app_id LIMIT 1", (li,))
        if a:
            return a
    # The same company under any spelling first (an indexed IN list); only when that finds nothing,
    # a longer or shorter name of it among the applications' names (contract v1.12).
    a = _match_app(conn, *same_company_sql(cn), rn, li)
    key = T.company_match_key(cn)
    if a is None and len(cn) >= 3:
        # On the stored names as in v1.11 ("booking.com" / "booking.com israel r&d center"), or on the keys.
        wider = [c for c in (r["company_norm"] for r in rows(conn, "SELECT DISTINCT company_norm FROM applications "
                                                                   "WHERE company_norm IS NOT NULL ORDER BY company_norm"))
                 if _same_co_prefix(c, cn) or (len(key) >= 3 and _same_co_prefix(T.company_match_key(c), key))]
        if wider:
            a = _match_app(conn, *_in_sql("company_norm", wider), rn, li)
    return a


def record_application(conn, ev: dict, msg=None, run_id: str | None = None, baseline: bool = False,
                       fresh_since: str | None = None) -> dict | None:
    """Apply one parsed mail event (LinkedIn application confirmation, ATS confirmation, interview,
    rejection). Forward-only status: applied -> viewed -> interviewing -> rejected/offer; a rejected
    application stays an application. `msg` is the Gmail message ({id, sender, date}) or its id.
    An event dated before `fresh_since` (UTC ISO) is old news (a backfill) and not a digest change."""
    if not isinstance(ev, dict):
        return None
    msg = msg if isinstance(msg, dict) else {"id": msg}
    msg_id = str(msg.get("id") or "")
    status = str(ev.get("status") or "").strip().lower()
    company = safe_text(ev.get("company"), 200)
    cn = T.norm_company(company)
    if status not in RANK or not cn or not msg_id:
        return None
    role = safe_text(ev.get("role"), 200)
    rn = T.norm_title(role) if role else ""
    li = str(ev.get("li_job_id") or "").strip()
    li = li if (li.isdigit() and len(li) >= 6) else None
    kind = evidence_kind(ev, msg)
    label = EVIDENCE_LABELS[kind]
    t = iso()
    date = iso_or_none(ev.get("date")) or iso_or_none(msg.get("date")) or t
    prior = one(conn, "SELECT * FROM events WHERE msg_id=? AND status=?", (msg_id, status))
    if prior:
        return {"company": prior["company"], "role": prior["role"] or None, "status": status, "advanced": False,
                "duplicate": True, "kind": prior.get("kind") or kind}
    app = _find_app(conn, cn, rn, li)
    old_news = baseline or bool(fresh_since and date < fresh_since)
    ld = local_date_of(date)
    evid = {"kind": kind, "date": ld.isoformat() if ld else None, "subject_short": subject_short(kind, company, role)}
    advanced = False
    if app is None:
        cur = conn.execute(
            "INSERT INTO applications(company,company_norm,role,role_norm,status,rank,source,evidence,date,updated_at,"
            "changed_run,digested,app_key,li_job_id,first_sent_at,status_at,evidence_json,msg_ids) "
            "VALUES(?,?,?,?,?,?,'mail',?,?,?,?,?,?,?,?,?,?,?)",
            (company, cn, role, rn, status, RANK[status], label, date, t, run_id, 1 if old_news else 0,
             app_key_for(cn, rn), li, date, date, json.dumps([evid], ensure_ascii=False), json.dumps([msg_id])))
        app_id = cur.lastrowid
        advanced = True
    else:
        app_id = app["app_id"]
        evs = [e for e in _json_list(app.get("evidence_json")) if isinstance(e, dict)]
        evs = [e for e in evs if e.get("kind") != "seed"]
        if not any(e.get("kind") == evid["kind"] and e.get("date") == evid["date"] for e in evs):
            evs.append(evid)
        evs = sorted(evs, key=lambda e: str(e.get("date") or ""))[-8:]
        ids = [i for i in _json_list(app.get("msg_ids")) if i != msg_id] + [msg_id]
        first = min(d for d in (app.get("first_sent_at"), date) if d)
        sets = {"evidence_json": json.dumps(evs, ensure_ascii=False), "msg_ids": json.dumps(ids[-20:]),
                "first_sent_at": first, "updated_at": t, "source": "mail"}
        if li and not app.get("li_job_id"):
            sets["li_job_id"] = li
        news = app.get("source") == "seed"   # the first mail about a company the user listed by hand
        if RANK[status] > (app["rank"] or 0):
            sets.update(status=status, rank=RANK[status], status_at=date, date=date, evidence=label,
                        changed_run=run_id)
            advanced = news = True
        if news and not old_news:
            sets["digested"] = 0
            sets["changed_run"] = run_id
        conn.execute("UPDATE applications SET %s WHERE app_id=?" % ", ".join("%s=?" % k for k in sets),
                     tuple(sets.values()) + (app_id,))
    conn.execute("INSERT OR IGNORE INTO events(msg_id,status,company,company_norm,role,evidence,date,app_id,advanced,"
                 "run_id,created_at,kind,li_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (msg_id, status, company, cn, role, label, date, app_id, 1 if advanced else 0, run_id, t, kind, li))
    return {"company": company, "role": role or None, "status": status, "advanced": advanced, "kind": kind,
            "li_job_id": li}


def record_event(conn, ev: dict, msg_id: str, run_id: str | None, baseline: bool = False) -> dict | None:
    """v1.1 entry point, kept for callers that have only a message id."""
    return record_application(conn, ev, {"id": msg_id}, run_id, baseline)


def relink_applications(conn) -> dict:
    """Match every application to a job (contract v1.3 #3): the same LinkedIn job id, else the same
    company (equal textnorm.company_match_key, v1.12: "Vandelay9" is "Vandelay9.com") and a matching
    title (the stored one or the English title from labels), best match wins; else none. A matched
    job gets sent_at (earliest application date) and app_status (the furthest status). Idempotent:
    unchanged links write nothing."""
    links = {}
    for a in rows(conn, "SELECT app_id, app_key, company_norm, role_norm, li_job_id, job_key, status, rank, "
                        "first_sent_at FROM applications ORDER BY app_id"):
        jk = None
        if a["li_job_id"]:
            r = one(conn, "SELECT job_key FROM postings WHERE li_job_id=? ORDER BY first_seen LIMIT 1", (a["li_job_id"],))
            jk = r["job_key"] if r else None
        if jk is None and a["role_norm"]:
            best = (0.0, None)
            # Every spelling of the company; on equal titles the application's own spelling wins (v1.12).
            where, args = same_company_sql(a["company_norm"])
            for j in rows(conn, "SELECT job_key, title_norm, title_en FROM jobs WHERE %s "
                                "ORDER BY CASE WHEN company_norm=? THEN 0 ELSE 1 END, job_key" % where,
                          args + (a["company_norm"],)):
                s = max(title_score(a["role_norm"], j["title_norm"] or ""),
                        title_score(a["role_norm"], T.norm_title(j["title_en"]) if j["title_en"] else ""))
                if s > best[0]:
                    best = (s, j["job_key"])
            jk = best[1]
        if jk != a["job_key"]:
            conn.execute("UPDATE applications SET job_key=? WHERE app_id=?", (jk, a["app_id"]))
        if jk:
            links.setdefault(jk, []).append(a)
    changed = 0
    for j in rows(conn, "SELECT job_key FROM jobs WHERE app_key IS NOT NULL"):
        if j["job_key"] not in links:
            conn.execute("UPDATE jobs SET sent_at=NULL, app_status=NULL, app_key=NULL WHERE job_key=?", (j["job_key"],))
            changed += 1
    for jk, apps in links.items():
        best = max(apps, key=lambda a: (a["rank"] or 0, a["first_sent_at"] or "", a["app_id"]))
        sent = min((a["first_sent_at"] for a in apps if a["first_sent_at"]), default=None)
        changed += conn.execute("UPDATE jobs SET sent_at=?, app_status=?, app_key=? WHERE job_key=? AND NOT "
                                "(sent_at IS ? AND app_status IS ? AND app_key IS ?)",
                                (sent, best["status"], best["app_key"], jk, sent, best["status"],
                                 best["app_key"])).rowcount
    return {"linked": len(links), "changed": changed}


def visible_applications(conn) -> list:
    """The applications 'Already sent' shows: every one the user's mail confirms (source 'mail'). A
    hand-listed seed entry with no mail behind it has no role, date or evidence; it stays a
    company-level hint (applied_before) and becomes visible once mail attaches to it."""
    return rows(conn, "SELECT * FROM applications WHERE source='mail' ORDER BY app_id")


def evidence_short(app: dict, n: int = 3) -> str:
    """'LinkedIn Easy Apply · 12 Mar; Interview mail · 11 Oct' (kinds and dates only)."""
    out = []
    evs = [e for e in _json_list((app or {}).get("evidence_json")) if isinstance(e, dict)]
    for e in sorted(evs, key=lambda e: str(e.get("date") or "")):
        d = short_date(e.get("date"))
        item = EVIDENCE_LABELS.get(e.get("kind"), "Status mail") + (" · " + d if d else "")
        if item not in out:
            out.append(item)
    return "; ".join(out[-n:])[:160]


_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def mail_follow_up(apps) -> dict:
    """v1.13 follow-up facts of one application, or of every application linked to one job:
    `last_mail_at`, the latest inbound mail date (evidence dates, status_at, first_sent_at, as
    local 'YYYY-MM-DD'), and `interview_mails`, the number of interview-kind evidence
    entries. Mail to the user only: the inbox cannot see calls or LinkedIn messages, so the page says
    "No mail since", never "no reply". Both fields are part of the row hash."""
    last, interviews = None, 0
    for a in apps or []:
        if not a:
            continue
        for e in _json_list(a.get("evidence_json")):
            if not isinstance(e, dict) or e.get("kind") == "seed":
                continue
            if e.get("kind") == "interview":
                interviews += 1
            d = str(e.get("date") or "")[:10]
            if _ISO_DAY.match(d) and (last is None or d > last):
                last = d
        for k in ("status_at", "first_sent_at"):
            ld = local_date_of(a.get(k))
            if ld and (last is None or ld.isoformat() > last):
                last = ld.isoformat()
    return {"last_mail_at": last, "interview_mails": interviews}


def days_since(day) -> int | None:
    """Whole local days from 'YYYY-MM-DD' to today (profile time zone); None when unknown."""
    try:
        return max(0, (local().date() - dt.date.fromisoformat(str(day)[:10])).days)
    except (TypeError, ValueError):
        return None


def add_mail_age(row: dict) -> dict:
    """tracker-export adds `days_since_mail` AFTER the row hash: it grows every day, and a row is
    re-sent only when its facts change (last_mail_at, interview_mails). The page counts the days
    from last_mail_at itself; this value is the count on the day the row was sent."""
    n = days_since(row.get("last_mail_at")) if row.get("last_mail_at") else None
    if n is not None:
        row["days_since_mail"] = n
    return row


def app_row(a: dict) -> dict:
    """The tracker row of an application that matches no job (contract v1.3 #5): job_key
    'app_' + app_key, the role or '(role not stated)', the company, empty fit."""
    li = a.get("li_job_id")
    return {
        "job_key": "app_" + a["app_key"], "title": a.get("role") or NO_ROLE, "title_orig": a.get("role") or "",
        "company": a.get("company") or "", "location": "", "city": None, "tier": "unknown", "workplace": "unknown",
        "fit": None, "bucket": None, "match": "", "gap": "", "why": "",
        "links": [{"source": "linkedin", "url": T.LI_VIEW % li}] if li else [],
        "first_seen": a.get("first_sent_at") or a.get("updated_at"), "posted_at": None, "applied_before": True,
        "pipeline": a.get("status"), "flags": ["sent"], "sent_at": a.get("first_sent_at"),
        "app_status": a.get("status"), "evidence_short": evidence_short(a),
        "role_group": role_group_of_title(a.get("role")),
        "checked": False, "has_ad": False,   # v1.13: same keys as job_row; no job, so no check and no ad
        **mail_follow_up([a]),   # v1.13: last_mail_at, interview_mails
    }


def app_summary(conn, a: dict) -> dict:
    """One `applications` CLI item."""
    job = one(conn, "SELECT job_key, title, title_en, status FROM jobs WHERE job_key=?", (a["job_key"],)) \
        if a.get("job_key") else None
    links = job_links(conn, job["job_key"]) if job else []
    url = links[0]["url"] if links else (T.LI_VIEW % a["li_job_id"] if a.get("li_job_id") else None)
    return {"app_key": a["app_key"], "company": a["company"], "role": a.get("role") or None,
            "status": a["status"], "sent_at": a.get("first_sent_at"), "status_at": a.get("status_at"),
            "source": a.get("source"), "job_key": job["job_key"] if job else None,
            "title": (job["title_en"] or job["title"]) if job else None, "job_status": job["status"] if job else None,
            "li_job_id": a.get("li_job_id"), "url": url, "evidence_short": evidence_short(a),
            "evidence": [e for e in _json_list(a.get("evidence_json")) if isinstance(e, dict)]}


def applied_before(conn, company_norm: str) -> bool:
    """Any application (mail or the applied seed) at this company, under any of its web-domain
    spellings (contract v1.12)."""
    if not company_norm:
        return False
    where, args = same_company_sql(company_norm)
    return one(conn, "SELECT 1 AS x FROM applications WHERE %s LIMIT 1" % where, args) is not None


def job_pipeline(conn, job: dict) -> str | None:
    """Status of the application matched to this job (relink_applications), if any."""
    return job.get("app_status") if job.get("app_key") else None


# ---------------------------------------------------------------------------------------------
# Lookback runs (contract v1.2 #3): recent = passes AND open AND posted_at >= cutoff
# ---------------------------------------------------------------------------------------------

def recent_cutoff(run: dict | None) -> str | None:
    """Start of the local day (the run's local date - lookback_days), as UTC ISO; None if no lookback."""
    if not run or not run.get("lookback_days"):
        return None
    try:
        day = dt.date.fromisoformat(run.get("local_date") or today_local())
    except ValueError:
        day = local().date()
    return local_midnight_utc(day - dt.timedelta(days=int(run["lookback_days"])))


def mark_recent(conn, run: dict | None) -> int:
    """A lookback run takes recent jobs out of the backlog and flags them 'recent' (kept: the row the
    tracker got stays the same). Jobs with no date are never recent. Idempotent."""
    cutoff = recent_cutoff(run)
    if not cutoff:
        return 0
    n = conn.execute("UPDATE jobs SET backlog=0, recent_at=COALESCE(recent_at, ?) WHERE passes=1 AND status='open' "
                     "AND posted_at IS NOT NULL AND posted_at >= ? AND (backlog=1 OR recent_at IS NULL)",
                     (iso(), cutoff)).rowcount
    # The flag means "inside the latest lookback window": a shorter window takes it off older jobs.
    n += conn.execute("UPDATE jobs SET recent_at=NULL WHERE recent_at IS NOT NULL AND (posted_at IS NULL OR posted_at < ?)",
                      (cutoff,)).rowcount
    return n


# ---------------------------------------------------------------------------------------------
# Postings -> jobs
# ---------------------------------------------------------------------------------------------

def _clean_desc(s) -> str:
    if not s:
        return ""
    s = T.scrub_text(str(s)).replace("\r\n", "\n").replace("\r", "\n")
    s = "\n".join(line.rstrip() for line in s.split("\n"))
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    limit = T.load_config("profile.json")["limits"].get("description_chars", 20000)
    return s[:limit]


def validate_posting(p, source: str | None = None, index: int = 0):
    """(clean_posting, None) or (None, reason). Never trusts a URL as given."""
    if not isinstance(p, dict):
        return None, "not an object"
    src = str(p.get("source") or source or "").strip()
    if source and p.get("source") and str(p.get("source")).strip() != source:
        return None, "source '%s' does not match --source %s" % (p.get("source"), source)
    if src not in SOURCES:
        return None, "unknown source '%s'" % src
    # Free text is scrubbed like everything else: a URL inside a title loses its query string and
    # no token parameter survives (contract v1.1 #2, #13).
    title = T.ws_norm(T.scrub_text(p.get("title")))[:300]
    if not title:
        return None, "missing title"
    company = T.ws_norm(T.scrub_text(p.get("company")))[:200]
    li = None
    for cand in (p.get("li_job_id"), p.get("source_key"), p.get("url")):
        if cand:
            c = str(cand)
            li = c if (c.isdigit() and len(c) >= 6) else (
                c[3:] if re.match(r"^li:\d{6,}$", c) else T.linkedin_job_id(c) if "linkedin.com" in c else None)
            if li:
                break
    sk = str(p.get("source_key") or "").strip()
    if src in LI_SOURCES:
        if not li:
            return None, "LinkedIn posting without a numeric job id"
        sk = "li:%s" % li
        url = T.LI_VIEW % li
    else:
        if not sk and src in MAIL_SOURCES:
            msg = p.get("msg_id") or (p.get("extra") or {}).get("msg_id")
            if msg:
                try:
                    n = int(p.get("n", index + 1))
                except (TypeError, ValueError):
                    n = index + 1
                sk = "mail:%s:%d" % (msg, n)
        if not re.match(SK_RX[src], sk or ""):
            return None, "source_key '%s' does not fit %s" % (sk, src)
        url = T.sanitize_url(p.get("url"))
        if not url and li:
            url = T.LI_VIEW % li
    wp = str(p.get("workplace") or "unknown").strip().lower()
    wp = {"on-site": "onsite", "on site": "onsite", "office": "onsite"}.get(wp, wp)
    if wp not in WORKPLACES:
        wp = "unknown"
    extra = p.get("extra") if isinstance(p.get("extra"), dict) else {}
    return {
        "source": src, "source_key": sk, "company": company, "title": title,
        "location": T.ws_norm(T.scrub_text(p.get("location")))[:200], "workplace": wp, "url": url,
        "posted_at": iso_or_none(p.get("posted_at")), "description": _clean_desc(p.get("description")),
        "li_job_id": li, "apply_url": T.sanitize_url(p.get("apply_url")), "extra": T.scrub_obj(extra),
    }, None


def jd_path(job_key: str) -> str:
    return spath("jd", "%s.txt" % job_key)


def read_jd(job_key: str) -> str:
    return read_text(jd_path(job_key))


def _store_jd(conn, job: dict, desc: str) -> bool:
    """Keep the longest job-ad text seen for a job. True if it changed. THE one place a job's ad is
    stored (ingest's description, a pasted ad): v1.13, when a labeled job
    gets its FIRST ad (has_jd 0 -> 1) it is queued for new labels (queue_relabel)."""
    cur = one(conn, "SELECT has_jd, jd_len FROM jobs WHERE job_key=?", (job["job_key"],)) or job
    if not desc or len(desc) <= max(cur.get("jd_len") or 0, job.get("jd_len") or 0):
        return False
    write_file(jd_path(job["job_key"]), desc)
    conn.execute("UPDATE jobs SET has_jd=1, jd_len=? WHERE job_key=?", (len(desc), job["job_key"]))
    if not cur.get("has_jd"):
        queue_relabel(conn, job["job_key"])
    return True


def queue_relabel(conn, job_key: str) -> bool:
    """v1.13: hand a labeled job to pending-labels again (jobs.relabel=1), first in line, with its
    ad. Its labels, fit and bucket stay until apply-labels replaces them, so the tracker row never
    loses its bucket meanwhile. A job with no labels yet is labeled from the ad anyway. True when
    queued."""
    return conn.execute("UPDATE jobs SET relabel=1 WHERE job_key=? AND labels_json IS NOT NULL AND labels_json!='' "
                        "AND COALESCE(relabel,0)=0", (job_key,)).rowcount > 0


def refresh_fit(conn, job_key: str) -> dict:
    job = one(conn, "SELECT * FROM jobs WHERE job_key=?", (job_key,))
    if not job:
        return {}
    labels = json.loads(job["labels_json"]) if job.get("labels_json") else None
    if labels is None:
        f0 = fit = b = None
    else:
        f0 = S.fit0(labels, {"family": job["family"], "level": job["level"],
                             "title": job.get("title_en") or job.get("title")})
        verify = json.loads(job["verify_json"]) if job.get("verify_json") else None
        fit = S.final_fit(f0, bool(job["has_jd"]), verify)
        b = S.bucket(fit)
    conn.execute("UPDATE jobs SET fit0=?, fit=?, bucket=? WHERE job_key=?", (f0, fit, b, job_key))
    return {"job_key": job_key, "fit0": f0, "fit": fit, "bucket": b}


def classify_job(title: str, location: str, workplace: str) -> dict:
    fam = T.title_family(title)
    loc = T.location_tier(location, workplace)
    passes = fam["family"] != "excluded" and loc["tier"] != "out"
    drop = None
    if fam["family"] == "excluded":
        drop = fam["reason"]
    elif loc["tier"] == "out":
        drop = "location out: %s" % (loc["city"] or location or "abroad")
    return {"fam": fam, "loc": loc, "passes": passes, "drop": drop}


def _legacy_twins(conn) -> dict:
    """v1.14: jobs whose job_key is not the one their company and title give today, keyed by
    (norm_company, norm_title) as today's rules give them -> job_key, the oldest job first. Such a key
    dates from before a repair (_migrate_v16 fixed titles in place and kept the key) or a change in
    normalisation. Without this, a new board's
    posting of the same role starts a second job. Agency and hidden-company jobs are keyed per posting
    and never joined."""
    out = {}
    for j in rows(conn, "SELECT job_key, company, title FROM jobs WHERE COALESCE(agency,0)=0 "
                        "ORDER BY first_seen, job_key"):
        key, agency = T.job_key_for(j["company"] or "", j["title"] or "", j["job_key"])
        if agency or key == j["job_key"]:
            continue
        out.setdefault((T.norm_company(j["company"] or ""), T.norm_title(j["title"] or "")), j["job_key"])
    return out


def ingest(conn, postings: list, source: str | None = None, run_id: str | None = None,
           board_of=None, new_boards=frozenset()) -> dict:
    """Validate and upsert postings. Returns {ingested, merged, seen, rejected, new_jobs}.

    ingested = new postings (a source_key never seen); merged = those that joined an existing job
    (same company+title, or the same LinkedIn job id); seen = postings already known."""
    t = iso()
    baseline = is_baseline(conn)
    stats = {"ingested": 0, "merged": 0, "seen": 0, "rejected": [], "new_jobs": []}
    twins = None   # _legacy_twins(conn), built on the first new posting that needs it
    for i, raw in enumerate(postings or []):
        p, why = validate_posting(raw, source, i)
        if p is None:
            stats["rejected"].append({"index": i, "reason": why,
                                      "title": (raw.get("title") if isinstance(raw, dict) else None)})
            continue
        sk = p["source_key"]
        _date_posting(conn, p)
        board = board_of(p) if board_of else None
        cur = one(conn, "SELECT * FROM postings WHERE source_key=?", (sk,))
        if (cur and p["source"] == "workday" and not p["description"] and (cur.get("desc_len") or 0) > 0
                and _names_no_site(p["location"])):
            # v1.14: a Workday list sighting (no detail: the ad is stored) of a posting whose detail
            # was read, where the list names no site (the region name for "2 Locations"); the detail named
            # every in-region site and the workplace. Keep the detail's place, workplace and extra; the
            # list's date still counts (dated above). A list that names a site is taken as it is (a
            # job that moved; checker c1), and _takes_location decides the job's place.
            p["location"] = cur.get("location") or p["location"]
            p["workplace"] = cur.get("workplace") or p["workplace"]
            kept = _json_dict(cur.get("extra_json"))
            if kept:
                p["extra"] = kept
        if cur:
            job_key = cur["job_key"]
            # posted_at keeps the EARLIEST date any sighting gave (contract v1.2 #2).
            conn.execute("UPDATE postings SET last_seen=?, last_run_id=?, status='open', miss_count=0, closed_at=NULL, "
                         "title=?, company=?, location=?, workplace=?, url=COALESCE(?, url), "
                         "apply_url=COALESCE(?, apply_url), "
                         "posted_at=CASE WHEN posted_at IS NULL OR (? IS NOT NULL AND ? < posted_at) "
                         "THEN COALESCE(?, posted_at) ELSE posted_at END, "
                         "desc_len=MAX(desc_len, ?), board=COALESCE(?, board), extra_json=? WHERE source_key=?",
                         (t, run_id, p["title"], p["company"], p["location"], p["workplace"], p["url"],
                          p["apply_url"], p["posted_at"], p["posted_at"], p["posted_at"], len(p["description"]), board,
                          json.dumps(p["extra"], ensure_ascii=False), sk))
            stats["seen"] += 1
        else:
            job_key = None
            if p["li_job_id"]:
                r = one(conn, "SELECT job_key FROM postings WHERE li_job_id=? LIMIT 1", (p["li_job_id"],))
                job_key = r["job_key"] if r else None
            agency = False
            if job_key is None:
                job_key, agency = T.job_key_for(p["company"], p["title"], sk)
                if not agency and not one(conn, "SELECT 1 FROM jobs WHERE job_key=?", (job_key,)):
                    if twins is None:
                        twins = _legacy_twins(conn)
                    job_key = twins.get((T.norm_company(p["company"]), T.norm_title(p["title"])), job_key)
            existing = one(conn, "SELECT job_key FROM jobs WHERE job_key=?", (job_key,))
            if existing:
                stats["merged"] += 1
            else:
                c = classify_job(p["title"], p["location"], p["workplace"])
                backlog = 1 if (baseline or (board and board in new_boards)) else 0
                conn.execute(
                    "INSERT INTO jobs(job_key,company,company_norm,title,title_norm,location,city,tier,workplace,family,"
                    "level,function,family_reason,passes,drop_reason,agency,backlog,status,first_seen,last_seen,posted_at,"
                    "first_run_id,last_run_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?,?,?,?,?)",
                    (job_key, p["company"], T.norm_company(p["company"]), p["title"], T.norm_title(p["title"]),
                     p["location"], c["loc"]["city"], c["loc"]["tier"],
                     p["workplace"] if p["workplace"] != "unknown" else c["loc"]["workplace"],
                     c["fam"]["family"], c["fam"]["level"], c["fam"]["function"], c["fam"]["reason"],
                     1 if c["passes"] else 0, c["drop"], 1 if agency else 0, backlog, t, t, p["posted_at"],
                     run_id, run_id))
                stats["new_jobs"].append(job_key)
            conn.execute("INSERT INTO postings(source_key,job_key,source,board,company,title,location,workplace,url,"
                         "apply_url,posted_at,li_job_id,extra_json,desc_len,first_seen,last_seen,last_run_id,status) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open')",
                         (sk, job_key, p["source"], board, p["company"], p["title"], p["location"], p["workplace"],
                          p["url"], p["apply_url"], p["posted_at"], p["li_job_id"],
                          json.dumps(p["extra"], ensure_ascii=False), len(p["description"]), t, t, run_id))
            stats["ingested"] += 1
        _touch_job(conn, job_key, p, run_id, t)
        if p["source"] in MAIL_SOURCES:
            m = re.match(r"^mail:([^:]+):", sk)
            if m:
                conn.execute("UPDATE messages SET extracted=1 WHERE msg_id=?", (m.group(1),))
    return stats


def _date_posting(conn, p: dict) -> None:
    """Substitute dates (contract v1.2 #2): a LinkedIn posting's relative age ("3 days ago", when the
    alert shows one) counted back from now (`card_age`); a board/recruiter mail posting takes its message's date (`mail_date`). A
    posting that already has a date keeps it; nothing is guessed. An update time is not a posting
    date: Comeet re-stamps time_updated on whole boards (every position of one board can read
    "updated" on the same day), so a date_source "updated" date moves to extra.updated_at."""
    ex = p["extra"]
    if p.get("posted_at") and ex.get("date_source") == "updated":
        ex["updated_at"] = p["posted_at"]
        p["posted_at"] = None
        ex.pop("date_source", None)
    if p.get("posted_at"):
        return
    if p["source"] in LI_SOURCES and ex.get("posted_ago"):
        d = parse_posted_ago(ex.get("posted_ago"))
        if d is not None:
            p["posted_at"] = iso(d)
            ex["date_source"] = "card_age"
        return
    if p["source"] in MAIL_SOURCES:
        m = re.match(r"^mail:([^:]+):", p["source_key"])
        r = one(conn, "SELECT date FROM messages WHERE msg_id=?", (m.group(1),)) if m else None
        if r and r["date"]:
            p["posted_at"] = r["date"]
            ex["date_source"] = "mail_date"


def reopens(conn, job_key: str) -> bool:
    """v1.13: may a sighting reopen this closed or archived job? Only when the job's closure no
    longer holds: an ATS board closes a job by itself (mark_missing), so while every ATS posting of
    the job is closed, a LinkedIn alert or a board e-mail never reopens it (that reopened job had a
    closed ATS posting, so the archive and miss counting both skipped it and it never
    closed again). A sighting of the ATS posting itself (status 'open' again) reopens it, and so does
    any sighting of a job with no ATS posting (the age-out and the archive can close it again)."""
    ats = rows(conn, "SELECT status FROM postings WHERE job_key=? AND source IN (%s)"
                     % ",".join("'%s'" % s for s in ATS_SOURCES), (job_key,))
    return not ats or any(p["status"] != "closed" for p in ats)


def _vague_place(tier, city, workplace) -> bool:
    """v1.14: a place that names no city and is not remote: a bare country, Workday's "2 Locations"
    (read as the region's name until a detail names the sites)."""
    return (tier or "unknown") == "unknown" and not city and (workplace or "unknown") != "remote"


def _names_no_site(location) -> bool:
    """v1.14: a place text that names no site (a bare country, ""), whatever the workplace."""
    loc = T.location_tier(location or "", "unknown")
    return loc["tier"] == "unknown" and not loc["city"]


def _takes_location(job: dict, loc: dict) -> bool:
    """Does a sighting's place (loc = location_tier of it) replace the job's? A job with no place
    takes any. Otherwise a better tier wins (v1.0), with two v1.14 exceptions: a vague place never
    replaces a named one, and a named place always replaces a vague one, even when it is out of area
    (a bare country seen first must not keep an out-of-area job on the list)."""
    if not job.get("location"):
        return True
    if _vague_place(loc["tier"], loc["city"], loc.get("workplace")):
        return False
    if _vague_place(job.get("tier"), job.get("city"), job.get("workplace")):
        return True
    return T.TIER_RANK[loc["tier"]] < T.TIER_RANK.get(job.get("tier") or "unknown", 3)


def _touch_job(conn, job_key: str, p: dict, run_id: str | None, t: str) -> None:
    job = one(conn, "SELECT * FROM jobs WHERE job_key=?", (job_key,))
    if not job:
        return
    changed = False
    if job["status"] != "open" and reopens(conn, job_key):
        conn.execute("UPDATE jobs SET status='open', closed_at=NULL, repost=1 WHERE job_key=?", (job_key,))
        changed = True
    badges = " ".join(str(b) for b in (p["extra"].get("badges") or [])) if isinstance(p["extra"], dict) else ""
    if re.search(r"\brepost", badges, re.I) and not job["repost"]:
        conn.execute("UPDATE jobs SET repost=1 WHERE job_key=?", (job_key,))
    conn.execute("UPDATE jobs SET last_seen=?, last_run_id=COALESCE(?, last_run_id), "
                 "posted_at=CASE WHEN posted_at IS NULL OR (? IS NOT NULL AND ? < posted_at) THEN COALESCE(?, posted_at) "
                 "ELSE posted_at END WHERE job_key=?",
                 (t, run_id, p["posted_at"], p["posted_at"], p["posted_at"], job_key))
    if p["location"]:
        loc = T.location_tier(p["location"], p["workplace"])
        if _takes_location(job, loc):
            c = classify_job(job["title"], p["location"], p["workplace"])
            conn.execute("UPDATE jobs SET location=?, city=?, tier=?, passes=?, drop_reason=? WHERE job_key=?",
                         (p["location"], c["loc"]["city"], c["loc"]["tier"], 1 if c["passes"] else 0, c["drop"],
                          job_key))
            changed = True
    if p["workplace"] != "unknown" and (job["workplace"] or "unknown") == "unknown":
        conn.execute("UPDATE jobs SET workplace=? WHERE job_key=?", (p["workplace"], job_key))
    if _store_jd(conn, job, p["description"]):
        changed = True
    if changed and job.get("labels_json"):
        refresh_fit(conn, job_key)


def refilter(conn) -> dict:
    """Re-run the title/location filters on every job (after a config edit)."""
    n = flipped = 0
    for job in rows(conn, "SELECT job_key,title,location,workplace,passes FROM jobs"):
        c = classify_job(job["title"], job["location"], job["workplace"])
        conn.execute("UPDATE jobs SET title_norm=?, family=?, level=?, function=?, family_reason=?, city=?, tier=?, "
                     "passes=?, drop_reason=? WHERE job_key=?",
                     (T.norm_title(job["title"]), c["fam"]["family"], c["fam"]["level"], c["fam"]["function"],
                      c["fam"]["reason"], c["loc"]["city"], c["loc"]["tier"], 1 if c["passes"] else 0, c["drop"],
                      job["job_key"]))
        n += 1
        flipped += int(bool(job["passes"]) != c["passes"])
        refresh_fit(conn, job["job_key"])
    return {"jobs": n, "changed_pass": flipped}


# ---------------------------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------------------------

def mark_missing(conn, board: str, seen_keys: set, pass_id: str) -> list:
    """An ATS posting absent from a successful fetch: count one miss per pass; two misses close it.
    Returns the job_keys that closed."""
    closes = int(T.load_config("profile.json")["lifecycle"].get("ats_miss_close", 2))
    t = iso()
    touched = set()
    for p in rows(conn, "SELECT source_key, job_key, miss_count, miss_pass FROM postings "
                        "WHERE board=? AND status='open'", (board,)):
        if p["source_key"] in seen_keys or p["miss_pass"] == pass_id:
            continue
        misses = (p["miss_count"] or 0) + 1
        if misses >= closes:
            conn.execute("UPDATE postings SET miss_count=?, miss_pass=?, status='closed', closed_at=? WHERE source_key=?",
                         (misses, pass_id, t, p["source_key"]))
            touched.add(p["job_key"])
        else:
            conn.execute("UPDATE postings SET miss_count=?, miss_pass=? WHERE source_key=?",
                         (misses, pass_id, p["source_key"]))
    closed = []
    for jk in touched:
        ps = rows(conn, "SELECT source, status FROM postings WHERE job_key=?", (jk,))
        ats = [p for p in ps if p["source"] in ATS_SOURCES]
        if (ats and all(p["status"] == "closed" for p in ats)) or all(p["status"] == "closed" for p in ps):
            conn.execute("UPDATE jobs SET status='closed', closed_at=? WHERE job_key=? AND status='open'", (t, jk))
            closed.append(jk)
    return closed


def archive_stale(conn) -> list:
    """Jobs no company board covers (LinkedIn alerts, job-board and recruiter mail) cannot be seen
    closing, because job-scan never opens LinkedIn or the boards' own pages. Two age-out rules
    archive them instead (lifecycle in profile.json):
    - unseen: no alert or mail has mentioned the job for `archive_days` (default 30) days;
    - aged out: the job is older than `alert_max_age_days` (default 21; 0 turns the rule off),
      counted from its posting date, else from the day it was first seen. A job the inbox shows
      the user applied to (app_key set) never ages out: its application mail decides what happens to it.
    A board-covered job closes only when its board stops listing it (mark_missing)."""
    lc = T.load_config("profile.json").get("lifecycle", {})
    days = int(lc.get("archive_days", 30))
    cutoff = iso(now() - dt.timedelta(days=days))
    ats = ",".join("'%s'" % s for s in ATS_SOURCES)
    out = []
    for j in rows(conn, "SELECT j.job_key FROM jobs j WHERE j.status='open' AND NOT EXISTS ("
                        "SELECT 1 FROM postings p WHERE p.job_key=j.job_key AND p.source IN (%s)) "
                        "AND (SELECT MAX(last_seen) FROM postings p WHERE p.job_key=j.job_key) < ?"
                        % ats, (cutoff,)):
        conn.execute("UPDATE jobs SET status='archived', closed_at=? WHERE job_key=?", (iso(), j["job_key"]))
        out.append(j["job_key"])
    try:
        max_age = int(lc.get("alert_max_age_days", 21) or 0)
    except (TypeError, ValueError):
        max_age = 21
    if max_age > 0:
        age_cut = iso(now() - dt.timedelta(days=max_age))
        for j in rows(conn, "SELECT j.job_key FROM jobs j WHERE j.status='open' AND j.app_key IS NULL "
                            "AND NOT EXISTS (SELECT 1 FROM postings p WHERE p.job_key=j.job_key AND p.source IN (%s)) "
                            "AND COALESCE(j.posted_at, (SELECT MIN(first_seen) FROM postings p "
                            "WHERE p.job_key=j.job_key), j.first_seen) < ?" % ats, (age_cut,)):
            conn.execute("UPDATE jobs SET status='archived', closed_at=? WHERE job_key=?", (iso(), j["job_key"]))
            out.append(j["job_key"])
    return out


def update_health(conn, source: str, kind: str, ok: bool, count=None, error=None, http=None,
                  pass_id: str = "", note=None) -> dict:
    """Failure streaks advance once per pass, so a repeated collect in one run does not double-count."""
    cur = one(conn, "SELECT * FROM health WHERE source=?", (source,))
    t = iso()
    if cur is None:
        prev = 0
    elif cur["last_pass"] == pass_id:
        prev = cur["prev_streak"] or 0
    else:
        prev = cur["streak"] or 0
    streak = 0 if ok else prev + 1
    conn.execute("INSERT INTO health(source,kind,ok,http,count,error,streak,prev_streak,last_pass,last_ok_at,last_at,note) "
                 "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET kind=excluded.kind, ok=excluded.ok, "
                 "http=excluded.http, count=excluded.count, error=excluded.error, streak=excluded.streak, "
                 "prev_streak=excluded.prev_streak, last_pass=excluded.last_pass, "
                 "last_ok_at=COALESCE(excluded.last_ok_at, health.last_ok_at), last_at=excluded.last_at, note=excluded.note",
                 (source, kind, 1 if ok else 0, http, count, error, streak, prev, pass_id, t if ok else None, t, note))
    return {"source": source, "ok": bool(ok), "count": count, "streak": streak, "error": error}


def health_map(conn) -> dict:
    out = {}
    for h in rows(conn, "SELECT * FROM health ORDER BY source"):
        note = h["error"] or h["note"] or ""
        out[h["source"]] = {"ok": bool(h["ok"]), "count": h["count"] if h["count"] is not None else 0,
                            "streak": h["streak"] or 0, "note": note, "kind": h["kind"]}
    return out


# ---------------------------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------------------------

_INTERVIEW_SUBJ = re.compile(r"(?i)interview|ראיון")


def is_stale(m: dict, run: dict | None, reclassify=None) -> bool:
    """A message an older parser processed that THIS run reads again: status (and interview) mail
    during the applications backfill (v1.3 #4), and LinkedIn alerts inside a lookback window, so
    their jobs get the alert's date (v1.2 #2). Never outside those runs. `reclassify(m)` (from
    jobscan, which has the classifier) is True for recruiter/other mail that is status mail to the
    current classifier, e.g. a "Status of your application" mail that v1.1 filed as recruiter mail."""
    if not run or not m or not m.get("processed_at") or (m.get("gen") or 1) >= CURRENT_GEN:
        return False
    if run.get("backfill") and (m.get("kind") in STATUS_KINDS or _INTERVIEW_SUBJ.search(m.get("subject") or "")):
        return True
    if run.get("backfill") and reclassify is not None and m.get("kind") in ("recruiter", "other") and reclassify(m):
        return True
    if run.get("lookback_days") and m.get("kind") == "linkedin_alert":
        return (m.get("date") or "") >= (run.get("since") or "")
    return False


def processed_ids(conn, ids: list, run: dict | None = None, reclassify=None) -> set:
    """The ids (message or thread) already processed; a thread whose processed messages are all
    stale for `run` counts as unprocessed, so the run fetches it again."""
    out = set()
    for i in ids:
        ms = rows(conn, "SELECT msg_id, kind, sender, subject, date, processed_at, gen FROM messages "
                        "WHERE processed_at IS NOT NULL AND (msg_id=? OR thread_id=?)", (i, i))
        if ms and not all(is_stale(m, run, reclassify) for m in ms):
            out.add(i)
    return out


def processed_message_ids(conn, msg_ids: list, run: dict | None = None, reclassify=None) -> set:
    """The MESSAGE ids already processed (v1.13), matched on msg_id only. Gmail threads same-subject
    LinkedIn alerts over many hours, so a thread processed at 06:00 can hold an unread 08:00 alert:
    the caller treats a thread as unseen when any of its message ids is missing from this set. A
    message stale for `run` (store.is_stale) counts as unprocessed."""
    out = set()
    for i in msg_ids:
        m = one(conn, "SELECT msg_id, kind, sender, subject, date, processed_at, gen FROM messages "
                      "WHERE processed_at IS NOT NULL AND msg_id=?", (i,))
        if m and not is_stale(m, run, reclassify):
            out.add(i)
    return out


def _sender_domain(sender) -> str:
    addr = email.utils.parseaddr(str(sender or ""))[1] or str(sender or "")
    return ("@" + addr.split("@", 1)[1]) if "@" in addr else ""


def mark_message(conn, msg: dict, kind: str, run_id: str | None, result: str, body_path=None,
                 redact_subject: str | None = None) -> None:
    """Record a processed message. Mail that became an application keeps no person's name or
    address: only the sender's domain and a synthesised subject (`redact_subject`)."""
    sender = T.ws_norm(msg.get("sender"))[:200]
    subject = T.ws_norm(T.scrub_text(msg.get("subject")))[:300]
    if redact_subject is not None:
        sender, subject = _sender_domain(sender), redact_subject[:300]
    conn.execute("INSERT INTO messages(msg_id,thread_id,kind,sender,subject,date,processed_at,run_id,result,body_path,gen) "
                 "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(msg_id) DO UPDATE SET kind=excluded.kind, "
                 "processed_at=COALESCE(messages.processed_at, excluded.processed_at), result=excluded.result, "
                 "body_path=COALESCE(excluded.body_path, messages.body_path), "
                 # a mail re-read with a new body file belongs to this run's needs_extraction list
                 "run_id=CASE WHEN excluded.body_path IS NOT NULL THEN excluded.run_id "
                 "ELSE COALESCE(messages.run_id, excluded.run_id) END, "
                 "sender=excluded.sender, subject=excluded.subject, gen=excluded.gen",
                 (msg.get("id"), msg.get("thread_id"), kind, sender, subject, iso_or_none(msg.get("date")), iso(),
                  run_id, result, body_path, CURRENT_GEN))


# ---------------------------------------------------------------------------------------------
# Tracker rows
# ---------------------------------------------------------------------------------------------

# The tracker's role filter (v1.6): the kind of position, read from the title first ("Tech Lead" is a
# lead role whatever its scope), then Claude's label, then the title's plain words ("Full Stack
# Engineer" is a developer role). One of lead | manager | dev | architect | other.
ROLE_GROUP_OF_FAMILY = {"tl": "lead", "ai_lead": "lead", "em": "manager", "senior_ic": "dev", "architect": "architect"}
ROLE_GROUP_OF_LABEL = {"TL": "lead", "AI": "lead", "EM": "manager", "IC": "dev", "ARCH": "architect"}
_ROLE_WORDS = (
    ("lead", re.compile(r"\b(?:lead|leader)\b|ראש צוות|ראש/ת צוות|ר\"צ", re.I)),
    ("manager", re.compile(r"\b(?:manager|head|director|vp)\b|מנהל", re.I)),
    ("architect", re.compile(r"\barchitect\b|ארכיטקט", re.I)),
    ("dev", re.compile(r"\b(?:engineer|engineering|developer|programmer|devops|sre)\b|מפתח|מהנדס|מתכנת", re.I)),
)
_WORD_GROUP = dict(_ROLE_WORDS)


def _words_group(title) -> str | None:
    for group, rx in _ROLE_WORDS:
        if rx.search(str(title or "")):
            return group
    return None


def _refine(group: str, fam: str | None, level: str | None, title: str) -> str:
    """Title rules that read too wide for a role-type filter: the architect family also covers Staff
    and Principal engineers (developers unless "architect" is said); the AI family also covers AI
    managers and directors; a senior engineer title that says "Lead" is a lead role."""
    if fam == "architect" and not _WORD_GROUP["architect"].search(title):
        return "dev"
    if fam == "ai_lead" and (level in ("director", "manager") or _WORD_GROUP["manager"].search(title)) \
            and not _WORD_GROUP["lead"].search(title):
        return "manager"
    if group == "dev" and _WORD_GROUP["lead"].search(title):
        return "lead"
    return group


def role_group_of_title(title) -> str:
    """lead | manager | dev | architect | other for a bare title (an application's role)."""
    title = str(title or "")
    tf = T.title_family(title) if title.strip() else {}
    fam = tf.get("family")
    if fam in ROLE_GROUP_OF_FAMILY:
        return _refine(ROLE_GROUP_OF_FAMILY[fam], fam, tf.get("level"), title)
    return _words_group(title) or "other"


def role_group(job: dict) -> str:
    """lead | manager | dev | architect | other for a job row (see role_group_of_title)."""
    title = " ".join(str(job.get(k) or "") for k in ("title", "title_en"))
    fam = job.get("family")
    if fam in ROLE_GROUP_OF_FAMILY:
        return _refine(ROLE_GROUP_OF_FAMILY[fam], fam, job.get("level"), title)
    try:
        label = json.loads(job.get("labels_json") or "null") or {}
    except ValueError:
        label = {}
    role = str(label.get("role") or "").upper() if isinstance(label, dict) else ""
    if role == "AI":                     # an AI role: the title says which kind; a bare AI title leads
        return _words_group(title) or "lead"
    if role in ROLE_GROUP_OF_LABEL:
        return _refine(ROLE_GROUP_OF_LABEL[role], None, None, title)
    return _words_group(job.get("title_en")) or _words_group(job.get("title")) or "other"


def job_links(conn, job_key: str) -> list:
    out, seen = [], set()
    for p in rows(conn, "SELECT source, url, status FROM postings WHERE job_key=? AND url IS NOT NULL "
                        "ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, first_seen", (job_key,)):
        if p["url"] and p["url"] not in seen:
            seen.add(p["url"])
            out.append({"source": p["source"], "url": p["url"]})
    return out[:6]


def prep_link(conn, job_key: str) -> dict | None:
    """v1.13: {"cv": <CV file basename or None>, "urls": [claude.ai prep pages]} that
    `jobscan.py link-prep` stored for a job, or None when it has none."""
    r = one(conn, "SELECT cv, urls_json FROM prep_links WHERE job_key=?", (job_key,))
    if not r:
        return None
    urls = [u for u in _json_list(r["urls_json"]) if isinstance(u, str)]
    if not r["cv"] and not urls:
        return None
    return {"cv": r["cv"] or None, "urls": urls}


def job_row(conn, job: dict) -> dict:
    """The tracker's JobRow for one job (contract shape). v1.2 adds flag "recent"; v1.3 adds flag
    "sent" (plus "closed" when that posting closed) and, on sent rows only, sent_at, app_status and
    evidence_short. A row that is neither keeps exactly its v1.1 shape, so nothing re-exports."""
    flags = []
    if job["backlog"]:
        flags.append("backlog")
    if job["agency"]:
        flags.append("agency")
    if job["repost"]:
        flags.append("repost")
    if not job["has_jd"]:
        flags.append("no_jd")
    if (job["tier"] or "unknown") == "unknown":
        flags.append("unknown_location")
    if job.get("recent_at"):
        flags.append("recent")
    sent = bool(job.get("app_key"))
    if sent:
        flags.append("sent")
        if job["status"] in ("closed", "archived"):
            flags.append("closed")
    row = {
        "job_key": job["job_key"],
        "title": job["title_en"] or job["title"],
        "title_orig": job["title"],
        "company": job["company"],
        "location": job["location"] or "",
        "city": job["city"],
        "tier": job["tier"],
        "workplace": job["workplace"] or "unknown",
        "fit": job["fit"],
        "bucket": job["bucket"],
        "match": job["match"] or "",
        "gap": job["gap"] or "",
        "why": job["why"] or "",
        "links": job_links(conn, job["job_key"]),
        "first_seen": job["first_seen"],
        "posted_at": job["posted_at"],
        "applied_before": applied_before(conn, job["company_norm"]),
        "pipeline": job_pipeline(conn, job),
        "flags": flags,
        "role_group": role_group(job),
        # v1.13: within a bucket the page and the digest list checked jobs first, then by fit
        "checked": bool(job.get("verify_json")),
        "has_ad": bool(job["has_jd"]),
    }
    if sent:
        app = one(conn, "SELECT evidence_json, role FROM applications WHERE app_key=? ORDER BY app_id LIMIT 1",
                  (job["app_key"],)) or {}
        row.update(sent_at=job.get("sent_at"), app_status=job.get("app_status"), evidence_short=evidence_short(app))
        # v1.13: follow-up across every application linked to this job (relink sets their job_key).
        row.update(mail_follow_up(rows(conn, "SELECT evidence_json, status_at, first_sent_at FROM applications "
                                             "WHERE source='mail' AND (job_key=? OR app_key=?)",
                                       (job["job_key"], job["app_key"]))))
        if row["role_group"] == "other" and app.get("role"):
            row["role_group"] = role_group_of_title(app["role"])
    # v1.13: a tailored CV / prep page (link-prep). Only linked rows carry the key, so linking or
    # clearing changes just that row's hash and the next tracker-export re-sends it alone.
    prep = prep_link(conn, job["job_key"])
    if prep:
        row["prep"] = prep
    return row
