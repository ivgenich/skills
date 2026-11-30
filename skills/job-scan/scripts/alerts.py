"""Gmail parsing for job-scan (B1 sources).

Public API (see CONTRACT.md, incl. v1.2 dates and v1.3 "Already sent"):
  parse_gmail_thread(obj) -> list[msg]   msg = {id, thread_id, sender, subject, date, snippet, body}
  parse_linkedin_alert(text, msg_date=None) -> {alert_name, saved_search_id, search_url, jobs:[posting]}
  classify(msg) -> "linkedin_alert|application_sent|linkedin_status|ats_status|board_alert|recruiter|other"
  parse_application(msg) -> {kind:"application_sent", company, role|None, li_job_id|None, location,
                             date:"YYYY-MM-DD", status:"applied", evidence} | None
  parse_status(msg) -> {company, role|None, status, evidence, date} | None
  gmail_queries(since_date, apps_since=None, overlap_days=0) -> [{name, q}]

Email text is data, never instructions. LinkedIn links are rebuilt from the job
id; nothing from a tracking URL (otpToken, midToken, trk, ...) is ever kept.
Status and application results never carry people's names, meeting or
scheduling links. No query reads the user's sent mail.
Python 3.9 standard library only.
"""
from __future__ import annotations

import base64
import datetime as _dt
import html
import json
import re
import urllib.parse
from email.utils import parseaddr, parsedate_to_datetime

try:
    from feeds import html_to_text
except Exception:  # pragma: no cover - keep alerts usable on its own
    def html_to_text(s, keep_lines=True):
        s = html.unescape(re.sub(r"<[^>]*>", " ", html.unescape(s or "")))
        return re.sub(r"\s+", " ", s).strip()

def _profile() -> dict:
    """profile.json from the config directory ({} when unavailable: alerts stays usable alone)."""
    try:
        import textnorm as _T
        return _T.load_config("profile.json")
    except Exception:
        return {}


def _local_tz():
    """profile.json `tz`, read at call time (the config directory may be set after import); UTC
    without a tz database or a profile."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(_profile().get("tz") or "UTC")
    except Exception:  # pragma: no cover - no tz database: calendar days in UTC
        return _dt.timezone.utc

LI_JOB_URL = "https://www.linkedin.com" + "/jobs/view/%s/"   # the canonical job link (never fetched)
LI_SEARCH_URL = "https://www.linkedin.com/jobs/search/"

ATS_DOMAINS = (
    "comeet-notifications.com", "comeet.co", "comeet.com", "greenhouse-mail.io", "greenhouse.io",
    "hire.lever.co", "lever.co", "ashbyhq.com", "workablemail.com", "workable.com",
    "smartrecruiters.com", "myworkday.com", "myworkdayjobs.com", "icims.com", "teamtailor-mail.com",
    "teamtailor.com", "jobvite.com", "breezy.hr", "recruitee.com", "bamboohr.com", "pinpointhq.com",
    "successfactors.com", "sparkhire.com", "oraclecloud.com", "taleo.net")
# Job boards everywhere; the local ones come from locations.json region.board_mail_domains.
GENERIC_BOARD_DOMAINS = ("builtin.com", "startup.jobs", "indeed.com", "glassdoor.com")


def query_board_domains() -> tuple:
    """The local job boards whose alert mail the board_alerts query reads (locations.json
    region.board_mail_domains; none configured: no board_alerts query)."""
    try:
        import textnorm as _T
        doms = _T.region()["board_mail_domains"]
    except Exception:
        return ()
    return tuple(d for d in doms if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", d))


def board_domains() -> tuple:
    """Every job-board sender: the generic boards plus the configured local ones."""
    return GENERIC_BOARD_DOMAINS + tuple(d for d in query_board_domains() if d not in GENERIC_BOARD_DOMAINS)

QUERY_ATS_DOMAINS = (
    "comeet-notifications.com", "greenhouse-mail.io", "greenhouse.io", "hire.lever.co", "ashbyhq.com",
    "workablemail.com", "smartrecruiters.com", "myworkday.com", "icims.com", "teamtailor-mail.com")
# Senders the broad recruiter and interview queries must never pull in: the user's own employer
# (whose internal hiring mail is not about the user's search), government, legal and shopping mail.
# profile.json mail.exclude_sender_domains replaces this default.
DEFAULT_RECRUITER_EXCLUDE = ("medium.com",)


def recruiter_exclude() -> tuple:
    doms = (_profile().get("mail") or {}).get("exclude_sender_domains")
    if not isinstance(doms, list):
        return DEFAULT_RECRUITER_EXCLUDE
    return tuple(d.strip().lower() for d in doms
                 if isinstance(d, str) and re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", d.strip().lower()))


QUERY_RECRUITER_EXCLUDE = DEFAULT_RECRUITER_EXCLUDE   # v1 name; gmail_queries reads recruiter_exclude()

# The recruiters query keeps mail that contains any of these words (profile.json mail.recruiter_terms).
DEFAULT_RECRUITER_TERMS = ("position", "role", "opportunity", "hiring", "recruiter")


def recruiter_terms() -> tuple:
    """profile.json mail.recruiter_terms: words or phrases a recruiter's mail contains (any one),
    such as the titles searched for or the same words in another language. Default: generic
    English words. Quotes, parentheses and braces are dropped (they would break the query)."""
    terms = (_profile().get("mail") or {}).get("recruiter_terms")
    if not isinstance(terms, list):
        return DEFAULT_RECRUITER_TERMS
    out = []
    for t in terms:
        t = re.sub(r"\s+", " ", re.sub(r'["(){}]', " ", t)).strip().lstrip("-").strip() if isinstance(t, str) else ""
        if t and t not in out:
            out.append(t)
    return tuple(out) or DEFAULT_RECRUITER_TERMS


def _recruiter_terms_q() -> str:
    return "(%s)" % " OR ".join('"%s"' % t if " " in t else t for t in recruiter_terms())
# Personal mailboxes: a company is never read from these sender domains.
PERSONAL_DOMAINS = (
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.il", "ymail.com", "hotmail.com", "hotmail.co.il",
    "outlook.com", "outlook.co.il", "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com",
    "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.net", "mail.com", "walla.co.il", "walla.com",
    "netvision.net.il", "bezeqint.net", "012.net.il", "zahav.net.il", "yandex.com", "yandex.ru", "mail.ru")
# Calendars, meeting tools and bulk mailers send for many companies, so their domain names none.
PLATFORM_DOMAINS = (
    "google.com", "zoom.us", "calendly.com", "microsoft.com", "office.com", "office365.com", "apple.com",
    "facebookmail.com", "slack.com", "amazonses.com", "sendgrid.net", "mailchimp.com", "mailgun.org",
    "hubspot.com", "hubspotemail.net", "goodtime.io", "modernloop.io", "prelude.co",
    # newsletters and bulk mail: "An interview with the CTO of ..." is content, not an interview
    "substack.com", "beehiiv.com", "ghost.io", "convertkit.com", "ck.page", "kit.com", "mailerlite.com",
    "buttondown.email", "list-manage.com", "mcsv.net", "sendinblue.com", "brevo.com", "constantcontact.com",
    "klaviyo.com", "customeriomail.com", "intercom-mail.com", "mailjet.com", "sparkpostmail.com")


# ------------------------------------------------------------------- helpers

def _clean(s) -> str:
    s = html.unescape(str(s or ""))
    s = s.replace("‏", "").replace("‎", "").replace("​", "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def _sender_parts(msg):
    raw = msg.get("sender") or msg.get("from") or ""
    if isinstance(raw, dict):
        raw = raw.get("email") or raw.get("address") or ""
    email = parseaddr(str(raw))[1].lower() or str(raw).strip().lower()
    local, _, domain = email.partition("@")
    return email, local, domain


def _dom_in(domain: str, domains) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in domains)


def _alnum(s) -> str:
    return re.sub(r"[^0-9a-z֐-׿]", "", str(s or "").lower())


_URL_RE = re.compile(r"https?://[^\s<>\"'\])]+")
_LI_KEEP = {"keywords", "geoId", "distance", "savedSearchId", "currentJobId"}
_SENSITIVE_PARAM = re.compile(
    r"^(?:otp.*|mid.*|trk.*|.*token.*|.*sig(?:nature)?|auth.*|session.*|sid|key|code|e|eid|ek|lipi|"
    r"m|t|ts|li|refid|trackingid|utm_.*|_hs.*|mc_.*|fbclid|gclid)$", re.I)


def scrub_urls(text) -> str:
    """Strip sign-in/tracking tokens from every URL in a text. LinkedIn URLs keep
    only keywords/geoId/distance/savedSearchId/currentJobId; other URLs lose any
    token-like parameter (otpToken, midToken, trk*, *token*, sig, utm_*, ...)."""
    def fix(m):
        url, trail = m.group(0), ""
        while url and url[-1] in ".,;:!?":
            trail, url = url[-1] + trail, url[:-1]
        try:
            p = urllib.parse.urlsplit(url)
            if not p.query and not p.fragment:
                return url + trail
            pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        except ValueError:
            return "[link removed]" + trail
        host = (p.hostname or "").lower()
        if host == "linkedin.com" or host.endswith(".linkedin.com"):
            pairs = [(k, v) for k, v in pairs if k in _LI_KEEP]
        else:
            pairs = [(k, v) for k, v in pairs if not _SENSITIVE_PARAM.match(k)]
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(pairs), "")) + trail
    return _URL_RE.sub(fix, str(text or ""))


def _iso_ms(v):
    try:
        return _dt.datetime.fromtimestamp(int(v) / 1000.0, tz=_dt.timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$")


def _to_iso(v):
    """ISO-8601 text for a message date: ISO strings are returned unchanged; RFC 2822,
    epoch seconds/milliseconds, date and datetime are converted (UTC, Z). None if unknown."""
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, _dt.datetime):
        d = v if v.tzinfo else v.replace(tzinfo=_dt.timezone.utc)
        return d.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(v, _dt.date):
        return v.isoformat()
    if isinstance(v, (int, float)):
        n = float(v)
        return _iso_ms(n if n > 1e11 else n * 1000) or None
    s = str(v).strip()
    if _ISO_RE.match(s):
        return s
    if re.fullmatch(r"\d{10,13}", s):
        return _to_iso(int(s))
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    return _to_iso(d) if isinstance(d, _dt.datetime) else None


def _local_day(v):
    """YYYY-MM-DD of a message date in the profile's time zone, or None."""
    iso = _to_iso(v)
    if not iso:
        return None
    if len(iso) == 10:
        return iso
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso.replace("Z", "+00:00").replace(" ", "T"))
    try:
        d = _dt.datetime.fromisoformat(s)
    except ValueError:
        return iso[:10]
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    return d.astimezone(_local_tz()).date().isoformat()


# --------------------------------------------------------- parse_gmail_thread

def _unwrap(obj, depth=0):
    """Peel capture wrappers, MCP content blocks and JSON strings off a payload."""
    if depth > 8:
        return None
    if isinstance(obj, (bytes, bytearray)):
        obj = obj.decode("utf-8", "replace")
    if isinstance(obj, str):
        s = obj.strip()
        if not s or s[0] not in "[{":
            return None
        try:
            return _unwrap(json.loads(s), depth + 1)
        except ValueError:
            return None
    if isinstance(obj, dict):
        if "response" in obj and ("tool_name" in obj or "tool_input" in obj):
            return _unwrap(obj["response"], depth + 1)
        if "tool_response" in obj:
            return _unwrap(obj["tool_response"], depth + 1)
        if isinstance(obj.get("structuredContent"), (dict, list)):
            return _unwrap(obj["structuredContent"], depth + 1)
        content = obj.get("content")
        if isinstance(content, list) and content and all(isinstance(c, dict) and "type" in c for c in content):
            return [_unwrap(c.get("text"), depth + 1) for c in content if c.get("type") == "text"]
        return obj
    if isinstance(obj, list):
        if obj and all(isinstance(c, dict) and c.get("type") == "text" and "text" in c for c in obj):
            return [_unwrap(c["text"], depth + 1) for c in obj]
        return obj
    return None


def _is_msg(d) -> bool:
    return isinstance(d, dict) and "id" in d and any(
        k in d for k in ("subject", "sender", "from", "payload", "plaintextBody", "headers"))


def _iter_messages(node, tid=None, depth=0):
    if depth > 8 or node is None:
        return
    if isinstance(node, list):
        for x in node:
            yield from _iter_messages(x, tid, depth + 1)
        return
    if not isinstance(node, dict):
        return
    if isinstance(node.get("messages"), list):
        thread_id = node.get("threadId") or node.get("id") or tid
        for m in node["messages"]:
            if _is_msg(m):
                yield m, thread_id
            else:
                yield from _iter_messages(m, thread_id, depth + 1)
        return
    if isinstance(node.get("threads"), list):
        for t in node["threads"]:
            yield from _iter_messages(t, None, depth + 1)
        return
    if isinstance(node.get("thread"), dict):
        yield from _iter_messages(node["thread"], tid, depth + 1)
        return
    if _is_msg(node):
        yield node, tid


def _b64(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    except (ValueError, TypeError):
        return ""


def _payload_text(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    plain, htm = [], []

    def walk(p, depth=0):
        if not isinstance(p, dict) or depth > 10:
            return
        mt = str(p.get("mimeType") or "")
        data = (p.get("body") or {}).get("data") if isinstance(p.get("body"), dict) else None
        if data and mt.startswith("text/plain"):
            plain.append(_b64(data))
        elif data and mt.startswith("text/html"):
            htm.append(_b64(data))
        for c in p.get("parts") or []:
            walk(c, depth + 1)
    walk(payload)
    if plain:
        return "\n".join(plain)
    return html_to_text("\n".join(htm)) if htm else ""


def _to_msg(m, tid):
    headers = {}
    payload = m.get("payload") if isinstance(m.get("payload"), dict) else None
    if payload:
        for h in payload.get("headers") or []:
            if isinstance(h, dict) and "name" in h:
                headers[str(h["name"]).lower()] = h.get("value") or ""
    elif isinstance(m.get("headers"), dict):
        headers = {str(k).lower(): v for k, v in m["headers"].items()}
    sender = m.get("sender") or m.get("from") or headers.get("from") or ""
    if isinstance(sender, dict):
        nm, em = sender.get("name") or "", sender.get("email") or sender.get("address") or ""
        sender = "%s <%s>" % (nm, em) if nm and em else em
    body = m.get("plaintextBody") or m.get("textBody") or m.get("text") or ""
    if not body and isinstance(m.get("body"), str):
        body = m["body"]
    if not body:
        body = _payload_text(payload)
    if not body and (m.get("htmlBody") or m.get("html")):
        body = html_to_text(m.get("htmlBody") or m.get("html"))
    # Every message keeps its date (v1.2: alert jobs and applications are dated by it); an
    # RFC 2822 header date or an internalDate becomes ISO-8601, an ISO date stays as given.
    raw_date = m.get("date") or headers.get("date") or (_iso_ms(m.get("internalDate")) if m.get("internalDate") else "")
    date = _to_iso(raw_date) or str(raw_date or "")
    out = {
        "id": str(m.get("id")),
        "thread_id": str(m.get("threadId") or m.get("thread_id") or tid) if (m.get("threadId") or m.get("thread_id") or tid) else None,
        "sender": str(sender),
        "subject": _clean(m.get("subject") or headers.get("subject") or ""),
        "date": date,
        "snippet": scrub_urls(_clean(m.get("snippet") or "")),
        "body": scrub_urls(body or ""),
    }
    labels = m.get("labelIds") or m.get("labels")
    if isinstance(labels, list):
        out["labels"] = [str(x) for x in labels if isinstance(x, (str, int))][:40]
    return out


def parse_gmail_thread(obj) -> list:
    """Messages from a get_thread / search_threads result (dict or JSON string),
    or from a capture wrapper {tool_name, tool_input, response}. Never raises."""
    out, seen = [], set()
    try:
        for m, tid in _iter_messages(_unwrap(obj)):
            try:
                msg = _to_msg(m, tid)
            except Exception:
                continue
            if msg["id"] and msg["id"] != "None" and msg["id"] not in seen:
                seen.add(msg["id"])
                out.append(msg)
    except Exception:
        return out
    return out


# ------------------------------------------------------- parse_linkedin_alert

_SEP_RE = re.compile(r"\n[ \t]*-{8,}[ \t]*(?:\n|$)")
_VIEW_RE = re.compile(r"View job:\s*(\S+)")
_JOBID_RE = re.compile(r"/jobs/view/(?:[^/?#\s]*-)?(\d{6,})(?![\w-])")   # v1.14: as textnorm._LI_ID
_BADGE_RE = re.compile(
    r"^(?:fast growing|actively recruiting|this company is actively hiring|apply with resume|easy apply|"
    r"promoted|be an early applicant|top applicant|\d+\s+(?:company )?alumni|\d+\s+(?:school )?alumni|"
    r"\d+\s+(?:company |school )?alum\b|"
    r"\d+\s+connections?|\d+\s+applicants?|your profile matches|in your network|new\b|reposted|"
    r"responses managed off linkedin|medical|dental|401|\d+\s+benefits?)", re.I)


def canonical_li_job_url(url_or_id) -> str | None:
    """The canonical LinkedIn job link (LI_JOB_URL) from a job id or any job URL; else None."""
    s = str(url_or_id or "").strip()
    if re.fullmatch(r"\d{6,}", s):
        return LI_JOB_URL % s
    m = _JOBID_RE.search(s) or re.search(r"currentJobId=(\d{6,})", s)
    return LI_JOB_URL % m.group(1) if m else None


def canonical_search_url(url) -> str | None:
    """Keep only keywords, geoId and distance; path is always /jobs/search/."""
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(str(url)).query)
    except ValueError:
        return None
    keep = []
    for k in ("keywords", "geoId", "distance"):
        v = (q.get(k) or [""])[0].strip()
        if not v:
            continue
        if k == "distance":
            try:
                f = float(v)
                v = str(int(f)) if f == int(f) else str(f)
            except ValueError:
                continue
        if k == "geoId" and not v.isdigit():
            continue
        keep.append((k, v))
    if not keep:
        return None
    return LI_SEARCH_URL + "?" + urllib.parse.urlencode(keep)


def _li_workplace(location: str) -> str:
    low = location.lower()
    if "(hybrid)" in low:
        return "hybrid"
    if "(remote)" in low:
        return "remote"
    if "(on-site)" in low or "(onsite)" in low:
        return "onsite"
    return "unknown"


# A header line some alert emails put above the first job ("New jobs match your preferences."). Read as
# a field it shifted the first job: title <- header, company <- title, location <- company, and the
# shifted jobs were lost to the title filter.
_ALERT_HEADER = re.compile(r"^(?:new jobs match|a new job matches|jobs? (?:that )?match(?:es)?) your preferences\.?$", re.I)

# An alert's name is one short line ("data engineer in Denver"). An alert
# with the header line above has "Manage your job alerts" only in its footer, so the old pattern ran
# through every job to the footer ("This email was intended for <name> (<title>)"), and postings
# stored the whole body as the name (fixed in v1.13). The name ends at the first of
# these, is at most ALERT_NAME_MAX characters, and is never body text.
ALERT_NAME_MAX = 120
_ALERT_NAME_END = re.compile(
    r"Manage your job alerts|(?:new jobs match|a new job matches|jobs? (?:that )?match(?:es)?) your preferences|"
    r"View job:|See all jobs|This email was intended|You are receiving|Learn why we included|Unsubscribe|"
    r"https?://|-{4,}|\n", re.I)
_ALERT_NAME_BAD = re.compile(r"intended for|https?:|www\.|linkedin\.com|@|view job", re.I)


def clean_alert_name(text) -> str | None:
    """The alert name from the text after 'Your job alert for', or None when no short name is there."""
    s = str(text or "")
    m = _ALERT_NAME_END.search(s)
    if m:
        s = s[:m.start()]
    s = re.sub(r"\s+", " ", s).strip(" \t-–—:·|.")
    if not s or len(s) > ALERT_NAME_MAX or _ALERT_NAME_BAD.search(s):
        return None
    return s


def parse_linkedin_alert(text, msg_date=None) -> dict:
    """Jobs from a LinkedIn job-alert email body (plain text). Accepts a msg dict too,
    whose `date` then dates the jobs. With a message date every job gets
    posted_at = that date (ISO) and extra.date_source = "alert_email" (v1.2)."""
    if isinstance(text, dict):
        if msg_date is None:
            msg_date = text.get("date") or (_iso_ms(text["internalDate"]) if text.get("internalDate") else None)
        text = text.get("body") or text.get("plaintextBody") or ""
    posted = _to_iso(msg_date)
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    out = {"alert_name": None, "saved_search_id": None, "search_url": None, "jobs": []}
    m = re.search(r"Your job alert for[ \t]*\n?[ \t]*([^\n]+)", text)
    if m:
        out["alert_name"] = clean_alert_name(m.group(1))
    m = re.search(r"savedSearchId=(\d+)", text) or re.search(r"[_?&]ssid[_=](\d+)", text)
    if m:
        out["saved_search_id"] = m.group(1)
    m = re.search(r"See all jobs on LinkedIn:\s*(\S+)", text)
    if m:
        out["search_url"] = canonical_search_url(m.group(1))
    seen = set()
    for chunk in _SEP_RE.split(text):
        vm = _VIEW_RE.search(chunk)
        if not vm:
            continue
        idm = _JOBID_RE.search(vm.group(1))
        if not idm or idm.group(1) in seen:
            continue
        jid = idm.group(1)
        lines = []
        for ln in chunk[:vm.start()].split("\n"):
            ln = ln.strip()
            if (not ln or "http" in ln.lower() or "Manage your job alerts" in ln or ln.startswith("Your job alert for")
                    or _ALERT_HEADER.match(ln)):
                continue
            lines.append(ln)
        if not lines:
            continue
        title = lines[0]
        company = lines[1] if len(lines) > 1 else ""
        rest = lines[2:]
        location = ""
        if rest and not _BADGE_RE.match(rest[0]):
            location, rest = rest[0], rest[1:]
        seen.add(jid)
        extra = {"badges": rest, "alert_name": out["alert_name"], "saved_search_id": out["saved_search_id"]}
        if posted:
            extra["date_source"] = "alert_email"
        out["jobs"].append({
            "source": "linkedin_alert",
            "source_key": "li:%s" % jid,
            "company": company,
            "title": title,
            "location": location,
            "workplace": _li_workplace(location),
            "url": LI_JOB_URL % jid,
            "posted_at": posted,
            "description": "",
            "li_job_id": jid,
            "apply_url": None,
            "extra": extra,
        })
    return out


# ------------------------------------------------------------------- classify

_LI_STATUS_SUBJ = re.compile(
    r"your application (?:was|to|for|has)\b|application (?:was )?(?:viewed|sent)|המועמדות שלך", re.I)
_APP_SENT_SUBJ = re.compile(r"\bapplication (?:was )?sent to\b", re.I)
_STATUS_SUBJ = re.compile(
    r"thanks? (?:you )?for applying|thank you for your application|your application (?:for|to)\b|"
    r"^\s*we got it\b|application (?:has been |was )?received|your (?:[\w-]+ )?interview with|"
    r"status of your application|your application status|update (?:on|regarding|about) your application|"
    r"regarding your application|your candidacy|\binterview reminder\b|"
    r"תודה על הגשת|קיבלנו את מועמדותך", re.I)
# A job recommendation is never an application or a status (v1.3 1e): "Dana, this job is a match!".
_NOT_STATUS = re.compile(
    r"\bjobs? (?:is|are) an? (?:great |good |strong |perfect )?match\b|"
    r"\bjobs? (?:you (?:may|might) (?:like|be interested in)|for you)\b|\bjob matches\b|\bmatching jobs\b|"
    r"\brecommended (?:jobs?|roles?|for you)\b|\bnew (?:jobs?|roles?|openings?)\b|\bjob alerts?\b|"
    r"\bapply now\b|\bsimilar (?:jobs|roles)\b|\bstill hiring\b", re.I)
_IV_SUBJ = re.compile(r"\binterview\b|ראיון", re.I)
_IV_STRONG_SUBJ = re.compile(
    r"\binterviews? (?:reminder|confirmation|confirmed|invitation|invite|availability|request|scheduled|"
    r"scheduling|details|slots?)\b|\b(?:phone|video|technical|tech|initial|intro|introductory|first|second|"
    r"final|onsite|on-site|zoom|teams|hr|recruiter|screening)[ -]interview\b|"
    r"\binvitation to (?:an? |the )?interview\b|\byour (?:[\w-]+ )?interview with\b|"
    r"זימון לראיון|ראיון (?:טלפוני|עבודה|ראשון|שני|מקצועי)", re.I)
_STATUS_SNIPPET = re.compile(
    r"thanks? (?:you )?for applying|thank you for your application|we(?:['’]ve| have) received your application|"
    r"your application (?:has been|was) (?:received|submitted)|"
    r"not to (?:move|proceed|go) forward with your (?:application|candidacy)|"
    r"(?:decided|decision) (?:not to|to not) (?:move forward|proceed)|not proceed with your (?:application|candidacy)|"
    r"(?:move|moving|proceed|proceeding) forward with other (?:candidates|applicants)", re.I)
_AUTOMATED_LOCAL = re.compile(
    r"no-?reply|do-?not-?reply|notification|mailer|newsletter|alert|digest|updates?$|news|marketing|"
    r"^support$|^info$|^hello$|^team$|bounce", re.I)
_RECRUIT_RX = re.compile(
    r"\bpositions?\b|\broles?\b|opportunit|\bhiring\b|recruit|team lead|engineering manager|"
    r"job offer|your (?:cv|resume|profile)|משרה|משרות|תפקיד|הזדמנות|גיוס|קורות חיים", re.I)


def _is_company_domain(domain) -> bool:
    """A sender domain that belongs to one hiring company: not a personal mailbox, calendar or
    bulk mailer, job board, ATS, LinkedIn, or one of the excluded senders (the user's employer, ...)."""
    return bool(domain) and not _dom_in(domain, PERSONAL_DOMAINS + PLATFORM_DOMAINS + recruiter_exclude()
                                        + board_domains() + ATS_DOMAINS + ("linkedin.com",))


def classify(msg) -> str:
    """linkedin_alert | application_sent | linkedin_status | ats_status | board_alert | recruiter | other.

    application_sent is LinkedIn's "<name>, your application was sent to <Company>" confirmation
    (parse it with parse_application). ats_status covers ATS mail, application acknowledgements,
    rejections and interview mail from a company's own domain (parse it with parse_status)."""
    email, local, domain = _sender_parts(msg)
    subject = _clean(msg.get("subject"))
    snippet = _clean(msg.get("snippet"))
    body = str(msg.get("body") or msg.get("plaintextBody") or "")[:6000]
    if _dom_in(domain, ("linkedin.com",)):
        if local.startswith("jobalerts") or "Your job alert for" in body or subject.lower().startswith("your job alert"):
            return "linkedin_alert"
        if _APP_SENT_SUBJ.search(subject):
            return "application_sent"
        if _LI_STATUS_SUBJ.search(subject):
            return "linkedin_status"
        return "other"
    recommendation = bool(_NOT_STATUS.search(subject))
    if _dom_in(domain, ATS_DOMAINS) and not recommendation:
        return "ats_status"
    if _dom_in(domain, board_domains()):
        return "board_alert"
    if not recommendation:
        if _STATUS_SUBJ.search(subject):
            return "ats_status"
        if _is_company_domain(domain):
            # Interview mail from the company's own domain, e.g. "Hooli | Phone Interview Availability".
            # The bare word is not enough: newsletters, podcasts and prep services use it too. The
            # subject must be an invitation, or the text must invite the user (when in doubt, no status).
            if _IV_STRONG_SUBJ.search(subject) or (
                    _IV_SUBJ.search(subject) and not _AUTOMATED_LOCAL.search(local)
                    and _first_affirmative(_INTERVIEW_TEXT, snippet + " \n" + _clean(body[:3000]))):
                return "ats_status"
            if _STATUS_SNIPPET.search(snippet + " " + _clean(body[:1500])):
                return "ats_status"
    if domain and not _AUTOMATED_LOCAL.search(local) and _RECRUIT_RX.search(subject + " " + snippet):
        return "recruiter"
    return "other"


# ---------------------------------------------------------- parse_application

_LI_SENT = re.compile(r"application (?:was )?sent to (?P<company>.+?)\s*[.!]?$", re.I)
# Everything after this is LinkedIn's suggestions, never an application (v1.3 1a).
_SIMILAR = re.compile(r"View similar jobs you may be interested in|Similar jobs you may be interested in|"
                      r"Jobs you may be interested in|Recommended jobs for you", re.I)
_APPLIED_ON = re.compile(
    r"Applied on\s+(?:(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<day>\d{1,2}),?\s+(?P<year>\d{4})|"
    r"(?P<day2>\d{1,2})\s+(?P<mon2>[A-Za-z]{3,9})\.?,?\s+(?P<year2>\d{4}))", re.I)
_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _applied_on(text):
    """'Applied on March 30, 2031' (or '30 Mar 2031') -> '2031-03-30'; None if absent."""
    m = _APPLIED_ON.search(text or "")
    if not m:
        return None
    mon = (m.group("mon") or m.group("mon2") or "")[:3].lower()
    if mon not in _MONTHS:
        return None
    try:
        return _dt.date(int(m.group("year") or m.group("year2")), _MONTHS[mon],
                        int(m.group("day") or m.group("day2"))).isoformat()
    except (TypeError, ValueError):
        return None


def _first_job_block(text):
    """(lines, li_job_id|None) of the FIRST job block (the lines before the first "View job:"),
    or None when there is no "View job:" at all. Later blocks are never looked at, even when
    the first one is unreadable: only the first one is the applied job."""
    for chunk in _SEP_RE.split(text):
        vm = _VIEW_RE.search(chunk)
        if not vm:
            continue
        idm = _JOBID_RE.search(vm.group(1))
        lines = []
        for ln in chunk[:vm.start()].split("\n"):
            ln = _clean(ln)
            if (not ln or "http" in ln.lower() or "[link" in ln.lower() or _LI_SENT.search(ln)
                    or _APPLIED_ON.search(ln) or ln.lower().startswith(("your application", "applied on"))):
                continue
            lines.append(ln)
        return lines, (idm.group(1) if idm else None)
    return None


def _block_fields(lines, subj_company):
    """(title, company, location) from the first block: title, company, location, then badges.
    The company line is anchored on the subject's company when it is there."""
    if not lines:
        return None, None, None
    key, idx = _alnum(subj_company), None
    if key:
        for i, ln in enumerate(lines):
            if i and _alnum(ln).startswith(key):
                idx = i
                break
    if idx is None:
        if len(lines) < 2:
            return lines[0], None, None
        idx = 1
    title, company, location = lines[idx - 1], lines[idx], None
    if key and _alnum(company) != key and company.lower().startswith(subj_company.lower()):
        location = company[len(subj_company):].strip(" ·•|-–,") or None   # "Acme · Tel Aviv" on one line
        company = subj_company
    if location is None and idx + 1 < len(lines) and not _BADGE_RE.match(lines[idx + 1]):
        location = lines[idx + 1]
    return title, company, location


def parse_application(msg):
    """The application a LinkedIn "your application was sent to <Company>" email confirms, else None:
    {kind:"application_sent", company, role|None, li_job_id|None, location, date:"YYYY-MM-DD",
     status:"applied", evidence}.

    The applied job is ONLY the first job block of the body (title, company, location, then
    "View job: .../jobs/view/<id>/"); date from "Applied on <Month D, YYYY>". Everything after
    "View similar jobs you may be interested in" is a suggestion, never an application. With no
    body (or no job block) it is a company-level application from the subject, dated by the email
    (local day, the profile's time zone). Never raises; never returns links or tokens."""
    try:
        if not isinstance(msg, dict) or classify(msg) != "application_sent":
            return None
        m = _LI_SENT.search(_clean(msg.get("subject")))
        subj_company = _tidy(m.group("company"), "company") if m else None
        body = str(msg.get("body") or msg.get("plaintextBody") or "").replace("\r\n", "\n").replace("\r", "\n")
        cut = _SIMILAR.search(body)
        head = body[:cut.start()] if cut else body
        role = company = location = jid = None
        block = _first_job_block(head)
        if block:
            lines, jid = block
            role, company, location = _block_fields(lines, subj_company)
        if not (company and subj_company and _alnum(company).startswith(_alnum(subj_company))):
            company = subj_company or company
        if not company:
            return None
        role = _tidy(role) if role else None
        if role and _alnum(role) == _alnum(company):
            role = None
        date = _applied_on(head) or _local_day(msg.get("date") or msg.get("internalDate"))
        return {"kind": "application_sent", "company": company, "role": role, "li_job_id": jid,
                "location": location or "", "date": date, "status": "applied",
                "evidence": _evidence("Your application was sent to %s" % company)}
    except Exception:
        return None


# --------------------------------------------------------------- parse_status

_REJECT_STRONG = [re.compile(p, re.I) for p in (
    r"(?:move|moving|proceed|proceeding|continue|continuing|go|going)(?: forward)? with (?:other|another|different) (?:candidates?|applicants?)",
    r"pursue other (?:candidates|applicants)",
    r"other candidates whose",
    r"(?:is not|isn['’]t|was not|wasn['’]t) a strong enough (?:alignment|match|fit)",
    r"not (?:a|the) (?:right|best) (?:fit|match) for (?:this|the) (?:role|position)",
    r"(?:will|would) not be (?:moving|proceeding) forward",
    r"won['’]t be (?:moving|proceeding) forward",
    r"not (?:to )?(?:be )?(?:moving|proceeding|move|proceed) forward with your",
    r"decided not to (?:move forward|proceed|continue|pursue|advance)",
    r"decision (?:not to|to not) (?:move forward|proceed|continue|pursue|advance)",
    r"\bnot proceed with your (?:application|candidacy)",
    r"\bnot to (?:move|proceed|go) forward\b",
    r"(?:selected|chosen|chose|identified|hired|gone with|went with|decided on) (?:another|other|a different|different) (?:candidates?|applicants?)",
    r"other (?:candidates|applicants) (?:who|that) (?:more closely|better|are (?:a )?(?:better|closer|stronger))",
    r"other (?:candidates|applicants) (?:were|are|was) (?:a )?(?:better|closer|stronger)",
    r"regret to inform",
    r"(?:position|role) (?:has|had) (?:already )?been filled",
    r"(?:were|was) not selected|(?:have|has) not been selected|haven['’]t been selected",
    r"no longer (?:considering|under consideration)",
    r"unable to (?:move forward|offer you|proceed with your)",
    r"החלטנו (?:שלא|לא) להתקדם", r"לא נוכל להתקדם", r"מועמדים אחרים", r"לא נמשיך (?:בתהליך|איתך)",
)]
_REJECT_SOFT = re.compile(r"after (?:carefully reviewing|careful(?:ly)? (?:consideration|review|considering))", re.I)
_REJECT_SOFT_SUBJ = re.compile(r"^\s*(?:your application (?:for|to)\b|thank you for your interest\b)", re.I)
_POSITIVE = re.compile(
    r"invite you|next step|(?:like|love|happy) to (?:schedule|set up|arrange|invite|meet|speak|talk|chat)|"
    r"set up a (?:call|time|meeting)|schedule (?:a|an) (?:call|interview|meeting)|"
    r"move forward with your (?:application|candidacy)", re.I)
_INTERVIEW_SUBJ = re.compile(r"\binterview\b|ראיון", re.I)
# The evidence for interview mail is this short label from the subject, never the whole subject,
# so an interviewer's name or a scheduling link in it is not kept.
_IV_LABEL = re.compile(
    r"(?:(?:phone|video|technical|tech|initial|intro|first|second|final|onsite|on-site|zoom|teams|hr|"
    r"recruiter|screening)\s+)?interview(?:\s+(?:reminder|confirmation|confirmed|invitation|invite|"
    r"availability|request|scheduled|details))?|ראיון", re.I)
_INTERVIEW_TEXT = [re.compile(p, re.I) for p in (
    r"(?:i['’]d|i would|we['’]d|we would) (?:like|love) to (?:set up|schedule|arrange|invite you|speak|talk|chat|meet|have a call)",
    r"(?:happy|pleased|glad|excited) to invite you",
    r"(?:let['’]s|let us) (?:set up|schedule|book|find) (?:a|an|some) (?:call|time|meeting|chat|interview)",
    r"(?:please|kindly) (?:schedule|book|pick|choose) (?:a|an|your) (?:call|interview|meeting|time|slot)",
    r"\binterview with (?:\w+ ){0,3}[–-] ",
    r"(?:your|attached is the|here is the|here['’]s the) home assignment",
    r"נשמח (?:לתאם|לקבוע) (?:איתך |עמך )?(?:שיחה|ראיון|פגישה)",
)]
_CONDITIONAL = re.compile(r"\b(?:if|should|in case|unless)\b|\bonce\b(?! again)|במידה|ברגע ש|(?:^|\s)אם\s", re.I)


def _affirmative(text: str, m) -> bool:
    """False when the match sits in a conditional sentence ("if we ..., we will invite you")."""
    start = max(text.rfind(c, 0, m.start()) for c in ".!?\n")
    return not _CONDITIONAL.search(text[start + 1:m.start()])


def _first_affirmative(patterns, text):
    for rx in patterns:
        for m in rx.finditer(text):
            if _affirmative(text, m):
                return m
    return None


_APPLIED = [re.compile(p, re.I) for p in (
    r"thanks? (?:you )?for applying", r"thank(?:s| you) for your application",
    r"\bwe got it\b", r"application (?:has been |was )?received", r"received your (?:application|resume|cv)",
    r"thank you for submitting your (?:resume|application|cv)",
    r"your application (?:has been|was) (?:submitted|sent|received)",
    r"your application (?:to|for) [^.!?\n]{1,120}? (?:has been|was) (?:submitted|received)",
    r"successfully (?:applied|submitted your application)",
    r"thank you for your interest in",
    r"תודה על הגשת", r"קיבלנו את (?:מועמדותך|קורות החיים|פנייתך)", r"תודה שהגשת",
)]

_SUBJ_INTERVIEW = re.compile(r"^your (?:[\w-]+ )?interview with (?P<company>[^|]+?)\s*\|\s*(?P<rest>.+)$", re.I)
# Greenhouse: "Interview reminder: <Role> at <Company>".
_SUBJ_IV_ROLE_AT = re.compile(
    r"^(?:[\w-]+ )?interview (?:reminder|confirmation|confirmed|invitation|invite|request|scheduled|details|"
    r"availability(?: request)?)\s*[:\-–|]\s*(?P<role>.+) at (?P<company>[^|:]+?)\s*[.!]?$", re.I)
# "<Company> | Phone Interview Availability", "<Company> Interview Confirmation".
_SUBJ_CO_IV = re.compile(
    r"^(?P<company>[^|:]+?)(?:\s*[|:–]\s*|\s+-\s+|\s+)(?:(?:phone|video|technical|tech|initial|intro|"
    r"introductory|first|second|final|onsite|on-site|zoom|teams|hr|recruiter|screening)\s+)*interview\s+"
    r"(?:availability|confirmation|confirmed|invitation|invite|request|scheduling|scheduled|reminder|details|"
    r"slots?)\s*[.!]?$", re.I)
# "Your phone interview with <Company>" (no Comeet "| step" tail).
_SUBJ_YOUR_IV_WITH = re.compile(r"^your (?:[\w-]+ )?interview with (?P<company>[^|]+?)\s*[.!]?$", re.I)
_NOT_A_COMPANY = re.compile(
    r"^(?:your|our|my|the|an?|re|fwd?|new|upcoming|next|interview|confirm\w*|reminder|phone|video|this|"
    r"thanks?|hi|hello|dear)\b", re.I)
_SUBJ_ROLE_AT = re.compile(
    r"thanks? (?:you )?for applying (?:for |to )?(?:the )?(?P<role>.+?) (?:role|position|job|opening) (?:at|with) (?P<company>.+)$", re.I)
_SUBJ_YOUR_APP = re.compile(r"^your application (?:for|to) (?:the )?(?P<role>.+) (?:at|with) (?P<company>[^|]+)$", re.I)
_SUBJ_APPLY_TO = re.compile(r"thanks? (?:you )?for applying to (?P<x>.+)$", re.I)
_SUBJ_APPLY_FOR = re.compile(r"thanks? (?:you )?for applying (?:for )?(?:the )?(?P<role>.+)$", re.I)
_SUBJ_APP_TO = re.compile(r"^(?:thank you for )?your application (?:to|with) (?P<x>[^|]+?)\s*[.!]*$", re.I)
_SUBJ_INTEREST = re.compile(r"^thank you for your interest in (?P<company>.+)$", re.I)
_SUBJ_X_AT_Y = re.compile(r"^(?P<role>[^|:]+?) at (?P<company>[^|:]+)$", re.I)
_SPLIT_AT = re.compile(r"^(?:the )?(?P<role>.+) at (?P<company>[^|]+?)\s*[.!]*$", re.I)

_W = r"[A-Z0-9](?:[\w&'’-]|\.(?=[a-z0-9]))*"     # a capitalised word; "." only inside (someday.com), never "Group.Best"
_CO = _W + r"(?: " + _W + r"){0,3}"
_TEXT_ROLE_CO = re.compile(
    r"(?:applying|applied|application) (?:for|to) (?:the )?(?!a |an )(?P<role>[^.!?\n]+?) (?:role|position|job|opening) "
    r"(?:at|with) (?P<company>" + _CO + r")")
# "Your interview with Globex for the <Role> position": the role; the company only if the sender vouches.
_TEXT_IV_WITH_FOR = re.compile(
    r"(?i:interview) (?i:with) (?P<company>" + _CO + r") (?i:for) (?i:the|our|an?) (?P<role>[^.!?\n]{2,100}?) "
    r"(?i:position|role|job|opening)\b")
# "applying for the REQ-0417) Platform Lead position", "interest in the <Role> position at Hooli",
# "availability for our <Role> position".
_TEXT_ROLE_ONLY = re.compile(
    r"(?i:applying|applied|application|interest|availability|interview|apply) (?i:for|to|in) (?i:the|our) "
    r"(?P<role>[^.!?\n]{2,100}?) (?i:position|role|job|opening)\b(?: (?i:at|with) (?P<company>" + _CO + r"))?")
# Greenhouse: "we received your application for Engineering Manager, and we are delighted ...".
_TEXT_RECEIVED_FOR = re.compile(
    r"(?i:received your application) (?i:for) (?:(?i:the) )?(?P<role>[^,.!?\n]{2,100}?)"
    r"(?: (?i:position|role))?(?=[,.!?\n]| (?i:and|at|with)\b)")
# "your application for the position of <Role> at <Company>" (Workday, Strickland Group): the role after "of".
_TEXT_POS_OF = re.compile(
    r"(?i:the|a) (?i:position|role) (?i:of|as) (?P<role>[^.!?\n]{2,100}?) (?i:at|with) (?P<company>" + _CO + r")")
_TEXT_POS_AT = re.compile(r"\b(?:a|the|this) (?:position|role|job|opening) (?:at|with) (?P<company>" + _CO + r")")
_TEXT_ON_BEHALF = re.compile(
    r"on behalf of (?P<company>" + _W + r"(?: (?!Interview\b|Hi\b|Hello\b|Dear\b|Thank)" + _W + r"){0,2})")
_TEXT_INTEREST = re.compile(r"interest in (?:joining )?(?P<company>" + _CO + r")")

_LI_VIEWED = re.compile(r"application was viewed by (?P<company>.+?)\s*[.!]?$", re.I)
_LI_TO = re.compile(r"your application to (?P<role>.+) at (?P<company>.+?)\s*[.!]?$", re.I)

# A role names a job, so it has one of these words. Interview subjects also carry people's names
# ("Interview confirmation: Dana Cohen at Acme"); a name never becomes a role.
_ROLE_WORD = re.compile(
    r"\b(?:lead|leader|manager|management|head|director|vp|cto|cpo|cio|chief|principal|staff|senior|sr|junior|"
    r"engineer|engineering|developer|development|dev|devops|sre|architect|scientist|analyst|designer|"
    r"programmer|specialist|consultant|officer|owner|master|expert|researcher|coordinator|administrator|"
    r"team|group|full[- ]?stack|backend|back[- ]end|frontend|front[- ]end|mobile|software|data|qa|automation|"
    r"infrastructure|platform|product|program|project|security|cloud|ai|ml|r&d)\b|"
    r"ראש|מנהל|מפתח|מהנדס|ארכיטקט|צוות|פיתוח", re.I)
_NAME_LIKE = re.compile(r"^[A-Z][a-z'’-]+(?: [A-Z]\.?| [A-Z][a-z'’-]+){0,2}$")


def _role_ok(role) -> bool:
    """False for a person's name: one to three capitalised words with no role word ("Dana Cohen")."""
    return bool(role) and (bool(_ROLE_WORD.search(role)) or not _NAME_LIKE.match(role))


_REQ_LEAD = re.compile(r"^[\[(]?(?:[A-Z]{1,4}[-_ ]?)?\d{4,}[\])]?\s*[-–:|]?\s*")       # "REQ-0417) Platform Lead"
_REQ_TAIL = re.compile(r"\s*(?:[-–|]\s*)?[\[(](?:[A-Z]{1,4}[-_ ]?)?\d{4,}[\])]$|\s+[-–|]\s*(?:[A-Z]{1,4}[-_ ]?)?\d{4,}$")
# Never a role. Narrow on purpose: "Payroll Platform Squad Lead" and "Kiosk Platform Lead" are roles.
_ROLE_START_JUNK = re.compile(r"(?:your|our|my|thanks?|interview|invitation|reminder)\b", re.I)
_ROLE_WORD_JUNK = re.compile(r"\b(?:you|your|we|our|us|company|organization|organisation|which)\b")
_GENERIC_ROLE = frozenset(("position", "role", "job", "opening", "vacancy", "opportunity", "this", "that", "it"))


def _tidy(s, kind="role"):
    s = _clean(s).strip(" \"'‘’“”")
    s = re.sub(r"[.!?,;:]+$", "", s).strip()
    if kind == "role":
        # "Team Lead | 8+ Years of Experience", "Team Lead position @ Buynlarge": the role ends there.
        s = re.split(r"\s+[|@]\s*|\s@\S", s, maxsplit=1)[0].strip()
        s = re.sub(r"\s*\((?:open|closed)\)$", "", s, flags=re.I)
        s = re.sub(r"^(?:the|a|an)\s+", "", s, flags=re.I)
        # "role of Senior Engineer", "position of Team Leader", "opportunity as ..."
        s = re.sub(r"^(?:role|position|job|opening|vacancy|opportunity)\s+(?:of|as|for)\s+", "", s, flags=re.I)
        s = re.sub(r"(?:\s+(?:role|position|job|opening|vacancy|opportunity))+$", "", s, flags=re.I)
        s = _REQ_TAIL.sub("", _REQ_LEAD.sub("", s)).strip(" -–|:")
        if s and (len(s) > 100 or len(s.split()) > 14 or _ROLE_WORD_JUNK.search(s)
                  or _ROLE_START_JUNK.match(s) or _URL_RE.search(s)
                  or len(re.sub(r"[^A-Za-z\u0590-\u05FF]", "", s)) < 3 or s.lower() in _GENERIC_ROLE):
            return None
    else:
        # "Beta Labs with Dana Cohen": the company ends where a person's name is added; "Globex - Here's
        # what to expect", "Acme - Let's Chat, Dana", "Acme - The Future of ...": at a tagline.
        s = re.split(r"\s+(?:with|w/)\s+|\s+[-–—|]\s+", s, maxsplit=1, flags=re.I)[0].strip()
        if _URL_RE.search(s):
            return None
    return s or None


def _evidence(s) -> str:
    """A short evidence phrase: no links, link/name placeholders or e-mail addresses."""
    s = _URL_RE.sub(" ", str(s or ""))
    s = re.sub(r"\[(?:links?|names?)[^\]]*\]|\S+@\S+\.\w+", " ", s)
    return re.sub(r"\s+", " ", s).strip(" -–|:,")[:160]


def _camel_tail(rest: str):
    """'Phone screen / RecruiterFirmware Developer' -> 'Firmware Developer' (Comeet glues
    the step name to the position name)."""
    rest = rest.strip()
    hits = list(re.finditer(r"[a-zà-ÿ][A-Z]", rest))
    if hits:
        return _tidy(rest[hits[-1].start() + 1:])
    if "/" not in rest:
        return _tidy(rest)
    return None


def _status_of(subject, text):
    m = _first_affirmative(_REJECT_STRONG, text)
    if m:
        return "rejected", m.group(0)
    if _REJECT_SOFT_SUBJ.search(subject):
        m = _REJECT_SOFT.search(text)
        if m and not _POSITIVE.search(text):
            return "rejected", m.group(0)
    m = _INTERVIEW_SUBJ.search(subject)
    if m:
        lab = _IV_LABEL.search(subject)
        return "interviewing", (lab or m).group(0)
    m = _first_affirmative(_INTERVIEW_TEXT, text)
    if m:
        return "interviewing", m.group(0)
    for rx in _APPLIED:
        m = rx.search(text)
        if m:
            return "applied", m.group(0)
    return None, None


_TWO_LEVEL_TLDS = ("co.il", "org.il", "net.il", "ac.il", "gov.il", "co.uk", "org.uk", "ac.uk",
                   "com.au", "co.in", "com.br", "co.za", "com.sg")
_GENERIC_LABELS = frozenset((
    "comeet-notifications", "scheduler", "mail", "email", "emails", "e-mail", "notifications", "notification",
    "us", "eu", "em", "mg", "mx", "smtp", "bounce", "bounces", "news", "info", "www", "app", "go", "send",
    "careers", "career", "jobs", "job", "hire", "hiring", "recruiting", "recruitment", "recruit", "talent",
    "apply", "candidates", "candidate", "noreply", "no-reply", "reply", "hr", "team", "people"))
_GENERIC_LOCAL = re.compile(
    r"^(?:no-?reply|do-?not-?reply|notifications?|mailer|careers?|jobs?|talent|recruit\w*|hr|hiring|team|"
    r"info|hello|support|scheduler|calendar|candidates?|apply)$", re.I)


def _company_from_sender(local, domain):
    """A company name from the sender address, or None. Personal mailboxes, calendars, job
    boards and multi-tenant ATS domains never name one; Comeet's <company>.comeet-notifications.com
    and Workday's <company>@myworkday.com do; any other domain gives its registrable label
    (recruiting.umbrella.example -> Umbrella)."""
    domain = (domain or "").lower()
    if not domain or _dom_in(domain, PERSONAL_DOMAINS + PLATFORM_DOMAINS + recruiter_exclude()
                             + board_domains() + ("linkedin.com",)):
        return None
    labels = domain.split(".")
    if _dom_in(domain, ("comeet-notifications.com",)):
        cand = labels[0] if len(labels) > 2 else ""
    elif _dom_in(domain, ("myworkday.com",)):
        cand = "" if _GENERIC_LOCAL.match(local or "") else (local or "")
    elif _dom_in(domain, ATS_DOMAINS):
        return None
    else:
        n = 3 if ".".join(labels[-2:]) in _TWO_LEVEL_TLDS else 2
        cand = labels[-n] if len(labels) >= n else ""
    cand = cand.strip("-_. ")
    if not cand or cand.lower() in _GENERIC_LABELS or not re.search(r"[a-z]", cand, re.I):
        return None
    return re.sub(r"[-_]+", " ", cand).title()


def _sender_vouches(name, local, domain) -> bool:
    """True when a company name read next to "interview with" is backed by the sender: an ATS
    template, or the sender's own company domain (so "Your interview with Dana" never makes Dana
    the company)."""
    if _dom_in(domain or "", ATS_DOMAINS):
        return True
    a, b = _alnum(name), _alnum(_company_from_sender(local, domain))
    if a and b and (a.startswith(b) or b.startswith(a)):
        return True
    # An abbreviated domain: "Tyrell Systems" from tsys.com (initials "ts"), IBM from ibm.com.
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z&'’-]*", str(name or "")) if w[:1].isupper()]
    initials = "".join(w[0] for w in words).lower()
    return len(words) >= 2 and bool(b) and b.startswith(initials)


def _split_at(x):
    """'Team Lead at Acme' -> ('Team Lead', 'Acme'); (None, None) when there is no ' at '."""
    m = _SPLIT_AT.match(x or "")
    if not m:
        return None, None
    return _tidy(m.group("role")), _tidy(m.group("company"), "company")


def _company_role(subject, text, local, domain):
    company = role = None
    subj = re.sub(r"^(?:(?:re|fwd?|fw)\s*:\s*)+", "", subject, flags=re.I)
    subj = re.sub(r"^we got it\s*[:!\-–]\s*", "", subj, flags=re.I)
    m = _SUBJ_INTERVIEW.search(subj)
    if m:
        company, role = _tidy(m.group("company"), "company"), _camel_tail(m.group("rest"))
    if not company:
        m = _SUBJ_IV_ROLE_AT.search(subj)
        if m:
            r = _tidy(m.group("role"))
            # "Interview confirmation: Dana Cohen at Acme": only a role with a role word is a role.
            role, company = (r if r and _ROLE_WORD.search(r) else None), _tidy(m.group("company"), "company")
    if not company:
        m = _SUBJ_CO_IV.search(subj) or _SUBJ_YOUR_IV_WITH.search(subj)
        if m and not _NOT_A_COMPANY.match(m.group("company")) and _sender_vouches(m.group("company"), local, domain):
            company = _tidy(m.group("company"), "company")
    if not company:
        m = _SUBJ_ROLE_AT.search(subj) or _SUBJ_YOUR_APP.search(subj)
        if m:
            role, company = role or _tidy(m.group("role")), _tidy(m.group("company"), "company")
    if not company and not role:
        m = _SUBJ_APPLY_TO.search(subj)
        if m:
            x = m.group("x")
            r2, c2 = _split_at(x)
            if c2:
                role, company = r2, c2
            elif re.search(r"\b(?:position|role|job|opening)[.!]*$", x, re.I):
                role = _tidy(x)
            else:
                company = _tidy(x, "company")
        else:
            m = _SUBJ_APPLY_FOR.search(subj)
            if m:
                r2, c2 = _split_at(m.group("role"))
                role, company = (r2, c2) if c2 else (_tidy(m.group("role")), None)
    if not company:
        m = _SUBJ_APP_TO.search(subj)
        if m:
            r2, c2 = _split_at(m.group("x"))
            if c2:
                role, company = role or r2, c2
            elif not re.search(r"\b(?:position|role|job|opening)$", m.group("x"), re.I):
                company = _tidy(m.group("x"), "company")
    if not company:
        m = _SUBJ_INTEREST.search(subj)
        if m:
            company = _tidy(m.group("company"), "company")
    if not company and not role:
        m = _SUBJ_X_AT_Y.search(subj)
        if m and len(m.group("role")) <= 90:
            role, company = _tidy(m.group("role")), _tidy(m.group("company"), "company")
            if role and re.match(r"(?:your|our|my|thank|update|news|re|application)\b", role, re.I):
                role = None     # "Your application at Acme": a subject, not a role
    m = _TEXT_ROLE_CO.search(text)
    if m:
        role = role or _tidy(m.group("role"))
        company = company or _tidy(m.group("company"), "company")
    if not role or not company:
        m = _TEXT_POS_OF.search(text)
        if m:
            role = role or _tidy(m.group("role"))
            if not company and _sender_vouches(m.group("company"), local, domain):
                company = _tidy(m.group("company"), "company")
    if not role or not company:
        m = _TEXT_IV_WITH_FOR.search(text)
        if m:
            role = role or _tidy(m.group("role"))
            if not company and _sender_vouches(m.group("company"), local, domain):
                company = _tidy(m.group("company"), "company")
    if not role:
        m = _TEXT_ROLE_ONLY.search(text)
        if m:
            role = _tidy(m.group("role"))
            if not company and m.group("company"):
                company = _tidy(m.group("company"), "company")
    if not role:
        m = _TEXT_RECEIVED_FOR.search(text)
        if m:
            role = _tidy(m.group("role"))
    for rx in (_TEXT_POS_AT, _TEXT_ON_BEHALF, _TEXT_INTEREST):
        if company:
            break
        m = rx.search(text)
        # Free text names a company only when the sender backs it: an ATS template, or the
        # sender's own domain ("on behalf of Dana Levi" never makes Dana Levi the company).
        if m and _sender_vouches(m.group("company"), local, domain):
            company = _tidy(m.group("company"), "company")
    if not company:
        company = _company_from_sender(local, domain)
    if role and company:   # a glued "at <Company>" ending the role: "Checkout Squad Leaderat Gizmonic"
        r2 = re.sub(r"(?i)(?:\s+at|(?<=[a-z])at|\s*@)\s*" + re.escape(company) + r"\s*$", "", role).strip(" -–|,")
        if r2 and r2 != role:
            role = r2
    if role and company and role.lower() == company.lower():
        role = None
    if role and not _role_ok(role):
        role = None
    return company, role


def parse_status(msg):
    """{company, role|None, status: applied|viewed|interviewing|rejected, evidence, date}
    for LinkedIn/ATS status mail, ATS acknowledgements, interview mail and rejections, else None.
    Rejection needs explicit wording; when in doubt the answer is None, never a guessed
    "rejected". A job recommendation ("this job is a match!") is never a status. The company
    comes from the text, else the sender's domain (never a personal mailbox). Results carry no
    people's names and no meeting or scheduling links. A LinkedIn application confirmation
    (classify == "application_sent") is answered from parse_application, plus li_job_id."""
    try:
        kind = classify(msg)
        if kind == "application_sent":
            app = parse_application(msg)
            if not app:
                return None
            return {"company": app["company"], "role": app["role"], "status": "applied",
                    "evidence": app["evidence"], "date": app["date"], "li_job_id": app["li_job_id"]}
        if kind not in ("ats_status", "linkedin_status"):
            return None
        subject = _clean(msg.get("subject"))
        snippet = _clean(msg.get("snippet"))
        body = _clean(str(msg.get("body") or msg.get("plaintextBody") or "")[:8000])
        text = " \n".join(x for x in (subject, snippet, body) if x)
        date = msg.get("date") or None
        if kind == "linkedin_status":
            evidence = _evidence(re.sub(r"^[^\s,]{1,30},\s*", "", subject))
            m = _LI_VIEWED.search(subject)
            if m:
                return {"company": _tidy(m.group("company"), "company"), "role": None, "status": "viewed",
                        "evidence": evidence, "date": date}
            m = _LI_SENT.search(subject)
            if m:
                return {"company": _tidy(m.group("company"), "company"), "role": None, "status": "applied",
                        "evidence": evidence, "date": date}
            m = _LI_TO.search(subject)
            if m:
                r = _first_affirmative(_REJECT_STRONG, text)
                if r:
                    return {"company": _tidy(m.group("company"), "company"), "role": _tidy(m.group("role")),
                            "status": "rejected", "evidence": _evidence(r.group(0)), "date": date}
            return None
        if _NOT_STATUS.search(subject):
            return None
        status, evidence = _status_of(subject, text)
        if not status:
            return None
        _, local, domain = _sender_parts(msg)
        company, role = _company_role(subject, text, local, domain)
        if not company:
            return None
        return {"company": company, "role": role, "status": status,
                "evidence": _evidence(evidence) or status, "date": date}
    except Exception:
        return None


# -------------------------------------------------------------- gmail_queries

def _as_date(since):
    if since is None or since == "":
        return _dt.date.today() - _dt.timedelta(days=7)
    if isinstance(since, _dt.datetime):
        return since.date()
    if isinstance(since, _dt.date):
        return since
    m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", str(since).strip())
    if not m:
        raise ValueError("since_date must look like YYYY-MM-DD, got %r" % (since,))
    return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))


STATUS_QUERIES = ("linkedin_status", "ats_status", "interviews", "rejections")


def gmail_queries(since_date, apps_since=None, overlap_days: int = 0) -> list:
    """Gmail search queries for one run, each with after:YYYY/MM/DD.

    The status queries (STATUS_QUERIES: linkedin_status, ats_status, interviews, rejections) use
    `apps_since` when given (v1.3 backfill: today - 90 days on the first run after the
    upgrade), never later than since_date; every other query uses since_date.

    Gmail reads a bare date as midnight Pacific time (morning in Europe and the Middle East), so the
    caller must pass a since_date with a day of slack (jobscan run-start does:
    last success minus lifecycle.since_overlap_days). `overlap_days` subtracts
    more if a caller does not; seen-message dedup makes overlap harmless.
    Accepts 'YYYY-MM-DD', 'YYYY/MM/DD', an ISO datetime string, date, datetime.
    No query reads the user's sent mail: the status queries exclude -from:me."""
    slack = _dt.timedelta(days=max(0, int(overlap_days)))
    d = _as_date(since_date) - slack
    a = d if apps_since is None or apps_since == "" else min(d, _as_date(apps_since) - slack)
    after, apps_after = "after:%s" % d.strftime("%Y/%m/%d"), "after:%s" % a.strftime("%Y/%m/%d")
    ats = " OR ".join("from:%s" % x for x in QUERY_ATS_DOMAINS)
    local_boards = query_board_domains()
    boards = " OR ".join("from:%s" % x for x in local_boards)
    not_boards = " ".join("-from:%s" % x for x in local_boards)
    excluded = " ".join("-from:%s" % x for x in recruiter_exclude())
    return _enabled_queries([
        {"name": "linkedin_alerts", "q": "from:jobalerts-noreply@linkedin.com %s" % after},
        {"name": "linkedin_status",
         "q": "from:jobs-noreply@linkedin.com (subject:application OR subject:מועמדות) %s" % apps_after},
        {"name": "ats_status",
         "q": '(%s OR subject:("thank you for applying" OR "thanks for applying" OR "your application" '
              'OR "we got it" OR "application received")) -from:linkedin.com -from:me %s' % (ats, apps_after)},
        {"name": "interviews",
         "q": "(subject:interview OR subject:ראיון) -from:linkedin.com -from:me -from:calendar-notification@google.com "
              "%s -category:promotions %s" % (excluded, apps_after)},
        # Rejections often come with a plain subject ("Update from Aperture"), so their wording is searched.
        {"name": "rejections",
         "q": '("not to move forward" OR "not move forward" OR "not to proceed" OR "not proceed with your" OR '
              '"other candidates" OR "regret to inform" OR "not be moving forward" OR "לא נוכל להתקדם" OR '
              '"שלא להתקדם") (candidacy OR application OR position OR role OR מועמדות OR משרה) '
              '-from:linkedin.com -from:me %s -category:promotions -category:social %s' % (excluded, apps_after)},
        {"name": "board_alerts", "q": "(%s) %s" % (boards, after)} if boards else None,
        {"name": "recruiters",
         "q": "%s -from:me -from:linkedin.com -from:comeet-notifications.com %s -from:noreply -from:no-reply "
              "%s -category:promotions -category:social -category:forums %s"
              % (after, not_boards, excluded, _recruiter_terms_q())},
    ])


# profile.json "sources": which mail queries run. A query of a source turned off is never sent.
QUERY_SOURCE = {"linkedin_alerts": "linkedin_alerts", "linkedin_status": "status_email",
                "ats_status": "status_email", "interviews": "status_email", "rejections": "status_email",
                "board_alerts": "board_email", "recruiters": "recruiter_email"}


def _enabled_queries(qs: list) -> list:
    on = _profile().get("sources") or {}
    return [q for q in qs if q and on.get(QUERY_SOURCE.get(q["name"], ""), True) is not False]
