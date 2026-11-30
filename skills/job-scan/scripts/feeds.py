"""ATS feed fetchers for job-scan (B1 sources).

Public API (see CONTRACT.md):
  load_watchlist(path=None) -> list[Board]
  fetch_board(board, timeout=20, want_detail=None) -> (postings, health)
  fetch_all(boards, timeout=20, want_detail=None) -> (postings, {company: health})
  html_to_text(s) -> str

Python 3.9 standard library only. Nothing here raises on a network or parse
error: failures come back in `health`.

Sources: Greenhouse, Lever, Ashby, Workable and Comeet answer one request per
board with every job and its ad. Workday and SmartRecruiters (v1.14) page
through the board's list for the search region (Workday: the region's country or
place facet; SmartRecruiters: its country code) without ads, then fetch the ad of each posting `want_detail` asks
for, at most DETAIL_CAP per board and within DETAIL_BUDGET_S per fetch_all
call; the others come back with description "" and get theirs on a later run.
A board counts as read (health ok) only when its whole region list was read,
because store.mark_missing closes what a successful read lacks.

Dates (CONTRACT v1.2): posted_at is the board's publish date with
extra.date_source = "published" (Greenhouse first_published, Lever createdAt,
Ashby publishedAt, Workable published_on, SmartRecruiters releasedDate,
Workday's detail startDate). Comeet exposes no publish date, so it gets
time_updated with date_source = "updated" (Greenhouse falls back to
updated_at the same way when first_published is missing). A Workday posting
read without its detail is dated from the list's "Posted N Days Ago" counted
back from today (date_source "card_age"; "Posted 30+ Days Ago" gives none).
"""
from __future__ import annotations

import datetime as _dt
import html
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import textnorm as T

# A plain, honest client name with no personal contact details; profile.json http.user_agent
# replaces it. Requests go only to the documented public job-board JSON APIs below.
UA = "job-scan/1.0 (reads public job-board APIs; polite, rate-limited)"
SKILL_DIR = Path(__file__).resolve().parent.parent

MAX_DESC = 20000           # description cap (chars)
MAX_BYTES = 40 * 1024 * 1024
# 1.0.1: a gzip/deflate response may not inflate past what a plain response may be (MAX_BYTES), so a
# compressed "bomb" fails the board instead of exhausting memory.
MAX_DECODED = MAX_BYTES
MAX_PARALLEL = 4           # fetch_all worker cap
HOST_GAP_S = 1.0           # min seconds between two requests to one host (tests set 0)


def _http_conf() -> dict:
    try:
        import textnorm as _T
        return _T.load_config("profile.json").get("http") or {}
    except Exception:
        return {}


def host_gap() -> float:
    """Seconds between two requests to one host: HOST_GAP_S, raised (never lowered below 0.5 s
    unless HOST_GAP_S itself is lower, as in tests) by profile.json http.host_gap_s."""
    try:
        v = float(_http_conf().get("host_gap_s", HOST_GAP_S))
    except (TypeError, ValueError):
        v = HOST_GAP_S
    return HOST_GAP_S if HOST_GAP_S < 0.5 else max(0.5, min(v, 30.0))


def user_agent() -> str:
    ua = _http_conf().get("user_agent")
    return ua.strip() if isinstance(ua, str) and ua.strip() and "\n" not in ua else UA

GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
LEVER_API = "https://api.lever.co/v0/postings/{slug}?mode=json"
LEVER_EU_API = "https://api.eu.lever.co/v0/postings/{slug}?mode=json"
ASHBY_API = "https://api.ashbyhq.com/posting-api/job-board/{slug}"
WORKABLE_API = "https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"
COMEET_API = "https://www.comeet.co/careers-api/2.0/company/{uid}/positions?token={token}&details=true"
# v1.14. Workday: board slug "<tenant>/<wdN>/<site>"; the list is a POST, the detail a GET of the
# posting's externalPath under the same cxs root; the public page drops the "/wday/cxs/<tenant>".
WORKDAY_HOST = "{tenant}.{wd}.myworkdayjobs.com"
WORKDAY_LIST = "https://{host}/wday/cxs/{tenant}/{site}/jobs"
WORKDAY_DETAIL = "https://{host}/wday/cxs/{tenant}/{site}{path}"
WORKDAY_PAGE = "https://{host}/{site}{path}"
WORKDAY_LIMIT = 20         # the cxs API's page size (it rejects more)
WORKDAY_MAX_PAGES = 60     # 1200 region jobs; a bigger list fails the board instead of being read in part
SMARTRECRUITERS_LIST = ("https://api.smartrecruiters.com/v1/companies/{slug}/postings"
                        "?limit={limit}&offset={offset}{country}")
SMARTRECRUITERS_DETAIL = "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{pid}"
SMARTRECRUITERS_PAGE = "https://jobs.smartrecruiters.com/{slug}/{pid}"
SMARTRECRUITERS_LIMIT = 100
SMARTRECRUITERS_MAX_PAGES = 20

# Workday and SmartRecruiters list jobs without their ad: one detail request per posting brings it.
DETAIL_CAP = 40            # detail requests per board per fetch
DETAIL_BUDGET_S = 150.0    # one deadline for every detail request of a fetch_all call (or a lone fetch_board)
DETAIL_STOP_AFTER = 3      # consecutive failed details end that board's detail requests for this run
MAX_LOCATION = 200         # a Workday detail's in-region sites join up to this (store keeps 200 chars)

BOARD_DEFAULTS = {"company": "", "ats": "", "slug": "", "uid": None, "token": None,
                  "eu": False, "domain": "", "verified": "", "note": ""}


# --------------------------------------------------------------------------- text

_SCRIPT_RE = re.compile(r"(?is)<(script|style|head|noscript)\b.*?</\1\s*>")
_LI_RE = re.compile(r"(?i)<li\b[^>]*>")
_BLOCK_RE = re.compile(
    r"(?i)<\s*(?:br|hr)\s*/?>|</\s*(?:p|div|ul|ol|h[1-6]|tr|table|section|article|"
    r"blockquote|header|footer|dt|dd|pre)\s*>|<\s*(?:p|div|ul|ol|h[1-6]|tr|table|section|"
    r"article|blockquote|dt|dd|pre)\b[^>]*>")
_TAG_RE = re.compile(r"<[^>]*>|<[a-zA-Z/!][^>]*$")   # the 2nd branch drops a tag cut off at the end
_HSPACE_RE = re.compile(r"[ \t\f\v\u00a0\u2000-\u200b\u202f\u205f\u3000]+")


def html_to_text(s, keep_lines: bool = True) -> str:
    """Unescape, strip tags, collapse whitespace.

    Block tags become line breaks and <li> becomes a "- " bullet so that the
    requirement bullets of a job ad survive (reqparse.parse_requirements
    reads bullets line by line). Runs of spaces collapse to one space and runs
    of blank lines to one blank line. keep_lines=False returns a single line.
    """
    if not s:
        return ""
    s = str(s)
    # Greenhouse ships entity-escaped HTML ("&lt;p&gt;"); one unescape exposes the tags.
    if "&lt;" in s or "&gt;" in s:
        s = html.unescape(s)
    s = _SCRIPT_RE.sub(" ", s)
    s = _LI_RE.sub("\n- ", s)
    s = _BLOCK_RE.sub("\n", s)
    s = _TAG_RE.sub(" ", s)
    s = html.unescape(s)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    if not keep_lines:
        return re.sub(r"\s+", " ", s).strip()
    lines = [_HSPACE_RE.sub(" ", ln).strip() for ln in s.split("\n")]
    out, blank = [], False
    for ln in lines:
        if ln in ("-", "- "):          # bullet with no text
            continue
        if not ln:
            if out and not blank:
                out.append("")
            blank = True
            continue
        out.append(ln)
        blank = False
    return "\n".join(out).strip()


def _cap(text: str) -> str:
    text = text or ""
    return text if len(text) <= MAX_DESC else text[:MAX_DESC].rstrip()


def _strip_query(url) -> str:
    """Drop query string and fragment; '' for anything that is not http(s)."""
    if not url or not isinstance(url, str):
        return ""
    try:
        p = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.netloc:
        return ""
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def _slugify(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return s or "job"


def _workplace(*texts) -> str:
    blob = " ".join(t for t in texts if isinstance(t, str)).lower()
    if not blob:
        return "unknown"
    if "hybrid" in blob:
        return "hybrid"
    if re.search(r"\bremote\b|work from home|\bwfh\b", blob):
        return "remote"
    if re.search(r"on-?site|in[- ]office|office[- ]based|\bonsite\b", blob):
        return "onsite"
    return "unknown"


def _wp_token(value) -> str:
    """Map an ATS workplace enum (OnSite, on-site, Hybrid, remote, ...) to the contract set."""
    v = re.sub(r"[^a-z]", "", str(value or "").lower())
    if v in ("onsite", "inoffice", "office"):
        return "onsite"
    if v == "hybrid":
        return "hybrid"
    if v == "remote":
        return "remote"
    return "unknown"


def _iso_from_ms(ms):
    try:
        return _dt.datetime.fromtimestamp(int(ms) / 1000.0, tz=_dt.timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _dated(extra: dict, posted_at, date_source: str):
    """posted_at (or None); when there is a date, extra.date_source records its kind
    (v1.2: "published" for a publish/creation date, "updated" for a last-update time)."""
    if posted_at:
        extra["date_source"] = date_source
        return posted_at
    return None


# Comeet's careers API exposes no creation/publish date (its responses carry only
# time_updated), so these keys are a forward-compatible guess; time_updated is the fallback.
COMEET_CREATED_KEYS = ("time_created", "time_published", "created_at", "published_at",
                       "date_created", "date_published")


# ------------------------------------------------------------- the region test

def region_status(texts, countries=()) -> str:
    """'in' | 'out' | 'unknown' for a posting's location strings and country codes, against the
    search region of locations.json (textnorm.region_status)."""
    return T.region_status(texts, countries)


def _region_name() -> str:
    """The region's own name, the place of a posting the region filter vouches for but whose text
    names no site of it (Workday's "2 Locations")."""
    return T.region()["name"] or "Unknown"


# --------------------------------------------------------------------------- HTTP

class _HostGate:
    """At most one in-flight request per host, and HOST_GAP_S between them."""

    def __init__(self):
        self._mu = threading.Lock()
        self._locks = {}
        self._last = {}

    def lock_for(self, host: str):
        with self._mu:
            return self._locks.setdefault(host, threading.Lock())

    def wait(self, host: str):
        gap = host_gap() - (time.monotonic() - self._last.get(host, -1e9))
        if gap > 0:
            time.sleep(gap)

    def done(self, host: str):
        self._last[host] = time.monotonic()


_GATE = _HostGate()


class ResponseTooLarge(ValueError):
    """A compressed response that inflates past MAX_DECODED (1.0.1)."""


_GZIP_WBITS = 16 + zlib.MAX_WBITS


def _inflate(raw: bytes, wbits: int, cap: int) -> bytes:
    """Decompress gzip (every member, zero padding between them skipped) or zlib data, stopping
    as soon as the output would pass `cap` bytes (ResponseTooLarge). A truncated or malformed
    stream raises zlib.error, like gzip.decompress would raise its own error."""
    out = bytearray()
    data = raw
    while True:
        d = zlib.decompressobj(wbits)
        out += d.decompress(data, cap + 1 - len(out))
        if len(out) > cap or d.unconsumed_tail:
            raise ResponseTooLarge("the response is over %d MB once decompressed" % (cap // (1024 * 1024)))
        if not d.eof:
            raise zlib.error("truncated compressed stream")
        data = d.unused_data.lstrip(b"\x00") if wbits == _GZIP_WBITS else b""
        if not data:
            return bytes(out)


def _decode(raw: bytes, encoding: str, charset: str) -> str:
    enc = (encoding or "").lower()
    try:
        if "gzip" in enc or raw[:2] == b"\x1f\x8b":
            raw = _inflate(raw, _GZIP_WBITS, MAX_DECODED)
        elif "deflate" in enc:
            raw = _inflate(raw, zlib.MAX_WBITS, MAX_DECODED)
    except (OSError, zlib.error, EOFError):
        pass
    try:
        return raw.decode(charset or "utf-8", errors="replace")
    except LookupError:  # unknown charset name in the header
        return raw.decode("utf-8", errors="replace")


def _redirect_refusal(url: str) -> str | None:
    """1.0.1: why a redirect to `url` is refused, else None. Only https, and never to a loopback,
    private, link-local or other non-global address (a literal one, or what the host name resolves
    to now). An unresolvable name is let through: the request itself then fails."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        port = parts.port or 443
    except ValueError:
        return "a malformed URL"
    if parts.scheme.lower() != "https":
        return "a non-https URL"
    if not host:
        return "a URL with no host"
    if host.lower() == "localhost" or host.lower().endswith(".localhost"):
        return "a local address"
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        except (OSError, UnicodeError):
            return None
        addrs = []
        for info in infos:
            try:
                addrs.append(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
            except ValueError:
                continue
    for ip in addrs:
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast:
            return "a loopback, private or link-local address"
    return None


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follows a board's redirect only to https and a public address (1.0.1)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        why = _redirect_refusal(newurl)
        if why:
            try:
                fp.close()
            except Exception:
                pass
            raise urllib.error.URLError("redirect to %s refused" % why)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SafeRedirect)


def _use_safe_opener() -> None:
    """urlopen goes through _OPENER (redirects checked by _SafeRedirect). Installed as the process's
    opener rather than called directly, so a test that replaces urllib.request.urlopen still sees
    every request."""
    if getattr(urllib.request, "_opener", None) is not _OPENER:
        urllib.request.install_opener(_OPENER)


# HTTPS certificate verification failing. Usually not one board's fault: a python.org macOS Python
# whose "Install Certificates.command" was never run has no CA certificates at all, so every board
# fails on every run. CERT_ERROR is the per-board error; CERT_FIX the one line that names the fix.
CERT_ERROR = "ssl: certificate verify failed"
CERT_FIX = ("this Python cannot verify HTTPS certificates (CERTIFICATE_VERIFY_FAILED), so no board "
            "can be read: run \"Install Certificates.command\" in its /Applications/Python 3.x folder, "
            "or run job-scan with /usr/bin/python3")


def _is_cert_error(e) -> bool:
    for x in (e, getattr(e, "reason", None)):
        if isinstance(x, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(x or ""):
            return True
    return False


def ssl_trust_problem() -> str | None:
    """CERT_FIX when this Python has no CA certificates to verify HTTPS with (no default CA file or
    folder and none loaded from the system store), else None. Offline: reads no network."""
    try:
        paths = ssl.get_default_verify_paths()
        if paths.cafile or paths.capath:
            return None
        if ssl.create_default_context().cert_store_stats().get("x509_ca", 0) > 0:
            return None
    except Exception:
        return None
    return CERT_FIX


def http_get(url: str, timeout: float = 20, accept: str = "application/json"):
    """GET -> (status:int|None, text:str, error:str|None). Never raises."""
    return _request(url, timeout, {"Accept": accept})


def http_post_json(url: str, payload, timeout: float = 20):
    """POST `payload` as a JSON body (Workday's job list is a POST) -> (status:int|None, text:str,
    error:str|None). Same pacing, headers and never-raise contract as http_get."""
    try:
        data = json.dumps(payload).encode("utf-8")
    except (TypeError, ValueError) as e:
        return None, "", ("network: bad payload: %s" % e)[:200]
    return _request(url, timeout, {"Accept": "application/json", "Content-Type": "application/json"}, data)


def _request(url: str, timeout: float, headers: dict, data=None):
    """One request through the host gate -> (status, text, error). Never raises."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return None, "", "network: bad url"
    lock = _GATE.lock_for(host)
    with lock:
        _GATE.wait(host)
        try:
            req = urllib.request.Request(url, data=data, headers=dict(headers, **{
                "User-Agent": user_agent(), "Accept-Encoding": "gzip", "Accept-Language": "en-US,en;q=0.9"}))
            _use_safe_opener()
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(MAX_BYTES)
                status = getattr(resp, "status", None) or resp.getcode()
                text = _decode(raw, resp.headers.get("Content-Encoding", ""),
                               resp.headers.get_content_charset() or "utf-8")
            return int(status), text, None
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = _decode(e.read(200000) or b"", e.headers.get("Content-Encoding", "") if e.headers else "", "utf-8")
            except Exception:
                pass
            return int(e.code), body, "http %d" % e.code
        except ResponseTooLarge as e:
            return None, "", ("network: %s" % e)[:200]
        except Exception as e:  # URLError, timeout, ssl, http.client, ValueError ...
            if _is_cert_error(e):
                return None, "", CERT_ERROR
            reason = getattr(e, "reason", None) or e
            return None, "", ("network: %s: %s" % (type(e).__name__, reason))[:200]
        finally:
            _GATE.done(host)


def _load_json(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------- the posting

def _posting(source, source_key, company, title, location, workplace, url,
             posted_at=None, description="", apply_url=None, extra=None) -> dict:
    return {
        "source": source,
        "source_key": source_key,
        "company": (company or "").strip(),
        "title": re.sub(r"\s+", " ", title or "").strip(),
        "location": re.sub(r"\s+", " ", location or "").strip(),
        "workplace": workplace if workplace in ("onsite", "hybrid", "remote") else "unknown",
        "url": _strip_query(url),
        "posted_at": posted_at or None,
        "description": _cap(description),
        "li_job_id": None,
        "apply_url": apply_url or None,
        "extra": extra or {},
    }


def _pick_location(primary: str, others) -> tuple:
    """Prefer the primary location unless it is outside the region and an in-region one exists."""
    primary = (primary or "").strip()
    alts = []
    for o in others:
        o = o.strip() if isinstance(o, str) else ""
        if o and o != primary and o not in alts:
            alts.append(o)
    if primary and region_status([primary]) != "out":
        return primary, alts
    for o in alts:
        if region_status([o]) == "in":
            rest = [a for a in alts if a != o]
            return o, ([primary] + rest) if primary else rest
    if primary:
        return primary, alts
    return (alts[0], alts[1:]) if alts else ("", [])


# --------------------------------------------------------------------- Greenhouse

def parse_greenhouse(data, board) -> tuple:
    """-> (postings, raw_item_count). Raises on a payload that is not a board feed."""
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError("no jobs[] in greenhouse payload")
    slug = board.get("slug", "")
    out = []
    for j in data["jobs"]:
        try:
            jid = str(j["id"])
            title = j.get("title") or ""
            if not title.strip():
                continue
            loc = (j.get("location") or {}).get("name") or ""
            offices = [o.get("location") or o.get("name") or "" for o in (j.get("offices") or []) if isinstance(o, dict)]
            location, alts = _pick_location(loc, offices)
            meta_wp = ""
            for m in j.get("metadata") or []:
                if isinstance(m, dict) and re.search(r"workplace|remote|location type|work type", str(m.get("name", "")), re.I):
                    v = m.get("value")
                    meta_wp = " ".join(v) if isinstance(v, list) else str(v or "")
            wp = _wp_token(meta_wp) if _wp_token(meta_wp) != "unknown" else _workplace(loc, title)
            extra = {"departments": [d.get("name") for d in (j.get("departments") or []) if isinstance(d, dict) and d.get("name")],
                     "updated_at": j.get("updated_at"),
                     "company_published": j.get("company_name") or None,
                     "region": region_status([location] + alts)}
            if alts:
                extra["locations"] = alts
            apply_url = j.get("absolute_url") or None
            posted = (_dated(extra, j.get("first_published"), "published")
                      or _dated(extra, j.get("updated_at"), "updated"))
            out.append(_posting(
                "greenhouse", "gh:%s:%s" % (slug, jid), board.get("company") or j.get("company_name"),
                title, location, wp, "https://job-boards.greenhouse.io/%s/jobs/%s" % (slug, jid),
                posted_at=posted,
                description=html_to_text(j.get("content") or ""),
                apply_url=apply_url, extra=extra))
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
    return out, len(data["jobs"])


# -------------------------------------------------------------------------- Lever

def parse_lever(data, board) -> tuple:
    if not isinstance(data, list):
        raise ValueError("lever payload is not a list")
    slug = board.get("slug", "")
    host = "jobs.eu.lever.co" if board.get("eu") else "jobs.lever.co"
    out = []
    for j in data:
        try:
            jid = str(j["id"])
            title = j.get("text") or ""
            if not title.strip():
                continue
            cats = j.get("categories") or {}
            loc = cats.get("location") or ""
            location, alts = _pick_location(loc, [x for x in (cats.get("allLocations") or []) if x != loc])
            parts = [html_to_text(j.get("description") or "") or (j.get("descriptionPlain") or "")]
            for lst in j.get("lists") or []:
                if isinstance(lst, dict):
                    head = html_to_text(lst.get("text") or "", keep_lines=False)
                    body = html_to_text(lst.get("content") or "")
                    parts.append((head + "\n" if head else "") + body)
            parts.append(html_to_text(j.get("additional") or ""))
            wp = _wp_token(j.get("workplaceType"))
            if wp == "unknown":
                wp = _workplace(loc, cats.get("commitment") or "")
            url = j.get("hostedUrl") or "https://%s/%s/%s" % (host, slug, jid)
            extra = {"team": cats.get("team"), "department": cats.get("department"),
                     "commitment": cats.get("commitment"), "country": j.get("country"),
                     "region": region_status([location] + alts, [j.get("country")] if j.get("country") else ())}
            if alts:
                extra["locations"] = alts
            out.append(_posting(
                "lever", "lv:%s:%s" % (slug, jid), board.get("company"), title, location, wp, url,
                posted_at=_dated(extra, _iso_from_ms(j.get("createdAt")), "published"),
                description="\n\n".join(p for p in parts if p),
                apply_url=_strip_query(j.get("applyUrl")) or None, extra=extra))
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
    return out, len(data)


# -------------------------------------------------------------------------- Ashby

def parse_ashby(data, board) -> tuple:
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError("no jobs[] in ashby payload")
    slug = board.get("slug", "")
    out = []
    for j in data["jobs"]:
        try:
            if j.get("isListed") is False:
                continue
            jid = str(j["id"])
            title = j.get("title") or ""
            if not title.strip():
                continue
            loc = j.get("location") or ""
            secondary = []
            for s in j.get("secondaryLocations") or []:
                if isinstance(s, dict) and s.get("location"):
                    secondary.append(s["location"])
                elif isinstance(s, str):
                    secondary.append(s)
            countries = []
            addr = ((j.get("address") or {}).get("postalAddress") or {}) if isinstance(j.get("address"), dict) else {}
            if addr.get("addressCountry"):
                countries.append(addr["addressCountry"])
            location, alts = _pick_location(loc, secondary)
            wp = _wp_token(j.get("workplaceType"))
            if wp == "unknown":
                wp = "remote" if j.get("isRemote") else _workplace(loc)
            desc = html_to_text(j.get("descriptionHtml") or "") or (j.get("descriptionPlain") or "")
            loc_texts = [location] + alts + [addr.get("addressLocality") or "", addr.get("addressRegion") or ""]
            reg = region_status(loc_texts + countries)
            extra = {"department": j.get("department"), "team": j.get("team"),
                     "employment_type": j.get("employmentType"), "region": reg}
            if alts:
                extra["locations"] = alts
            out.append(_posting(
                "ashby", "ab:%s:%s" % (slug, jid), board.get("company"), title, location, wp,
                j.get("jobUrl") or "https://jobs.ashbyhq.com/%s/%s" % (slug, jid),
                posted_at=_dated(extra, j.get("publishedAt"), "published"), description=desc,
                apply_url=_strip_query(j.get("applyUrl")) or None, extra=extra))
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
    return out, len(data["jobs"])


# ----------------------------------------------------------------------- Workable

def parse_workable(data, board) -> tuple:
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError("no jobs[] in workable payload")
    slug = board.get("slug", "")
    out = []
    for j in data["jobs"]:
        try:
            sc = str(j.get("shortcode") or "").strip()
            title = j.get("title") or ""
            if not sc or not title.strip():
                continue
            locs, codes = [], []
            for l in j.get("locations") or []:
                if not isinstance(l, dict) or l.get("hidden"):
                    continue
                txt = ", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x)
                if txt:
                    locs.append(txt)
                if l.get("countryCode"):
                    codes.append(l["countryCode"])
            primary = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
            location, alts = _pick_location(primary or (locs[0] if locs else ""), [x for x in locs if x != primary])
            wp = _wp_token(j.get("workplace") or j.get("workplace_type"))
            if wp == "unknown":
                wp = "remote" if j.get("telecommuting") else _workplace(location)
            url = j.get("url") or j.get("shortlink") or "https://apply.workable.com/%s/j/%s/" % (slug, sc)
            extra = {"department": j.get("department"), "employment_type": j.get("employment_type"),
                     "region": region_status([location] + alts + [j.get("country") or ""], codes)}
            if alts:
                extra["locations"] = alts
            out.append(_posting(
                "workable", "wk:%s:%s" % (slug, sc), board.get("company") or data.get("name"), title,
                location, wp, url,
                posted_at=_dated(extra, j.get("published_on") or j.get("created_at"), "published"),
                description=html_to_text(j.get("description") or ""),
                apply_url=_strip_query(j.get("application_url")) or None, extra=extra))
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
    return out, len(data["jobs"])


# ------------------------------------------------------------------------- Comeet

_TOKEN_RE = re.compile(r'"token"\s*:\s*"([0-9A-Za-z]{16,64})"')


def parse_comeet(data, board) -> tuple:
    if not isinstance(data, list):
        raise ValueError("comeet payload is not a list")
    uid = board.get("uid") or ""
    slug = board.get("slug") or ""
    out = []
    for p in data:
        try:
            pos = str(p["uid"])
            title = p.get("name") or ""
            if not title.strip() or p.get("is_internal"):
                continue
            loc = p.get("location") or {}
            if not isinstance(loc, dict):
                loc = {"name": str(loc)}
            name, city = (loc.get("name") or "").strip(), (loc.get("city") or "").strip()
            location = name or ", ".join(x for x in (city, loc.get("country")) if x)
            # A country / "ACME <country>" alone tiers as unknown downstream; prefix the city when missing
            if name and city and re.split(r"[-,(]", city)[0].strip().lower() not in name.lower():
                location = "%s, %s" % (city, name)
            wp = _wp_token(p.get("workplace_type"))
            if wp == "unknown" and loc.get("is_remote"):
                wp = "remote"
            details = p.get("details")
            if details is None and isinstance(p.get("custom_fields"), dict):
                details = p["custom_fields"].get("details")
            parts = []
            for d in sorted((x for x in (details or []) if isinstance(x, dict)), key=lambda x: x.get("order") or 0):
                body = html_to_text(d.get("value") or "")
                if body:
                    parts.append(("%s:\n" % d["name"] if d.get("name") else "") + body)
            url = _strip_query(p.get("url_comeet_hosted_page") or p.get("url_recruit_hosted_page")) \
                or "https://www.comeet.com/jobs/%s/%s/%s/%s" % (slug, uid, _slugify(title), pos)
            active = _strip_query(p.get("url_active_page"))
            extra = {"department": p.get("department"), "employment_type": p.get("employment_type"),
                     "experience_level": p.get("experience_level"), "time_updated": p.get("time_updated"),
                     "company_published": p.get("company_name") or None,
                     "region": region_status([location, loc.get("city") or "", loc.get("state") or ""],
                                         [loc.get("country")] if loc.get("country") else ())}
            created = next((p[k] for k in COMEET_CREATED_KEYS if p.get(k)), None)
            posted = (_dated(extra, created, "published") if created
                      else _dated(extra, p.get("time_updated"), "updated"))
            out.append(_posting(
                "comeet", "cm:%s:%s" % (uid, pos), board.get("company") or p.get("company_name"), title,
                location, wp, url, posted_at=posted, description="\n\n".join(parts),
                apply_url=active if active and active != url and "?" not in (p.get("url_active_page") or "") else None,
                extra=extra))
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
    return out, len(data)


def _comeet_fetch(board, timeout, health):
    """Comeet's public careers API with the board's stored uid and token. job-scan never reads the
    hosted careers page itself: a missing or rejected token is a config error to fix by hand (the
    token is printed in the company's public careers page source)."""
    uid, token = board.get("uid") or "", board.get("token") or None
    if not uid or not token:
        health["error"] = "config"
        health["detail"] = "comeet board needs both uid and token in watchlist.json"
        return None
    st, body, err = http_get(COMEET_API.format(uid=uid, token=token), timeout)
    health["http"] = st
    data = _load_json(body) if st == 200 else None
    if isinstance(data, list):
        return parse_comeet(data, board)
    health["error"] = err or ("parser" if st == 200 else "http %s" % st)
    if st in (401, 403):
        health["detail"] = "comeet token rejected: update the board's token in watchlist.json"
    return None


# ------------------------------------------------------ detail requests (v1.14)

_WANT_LOCK = threading.Lock()


def _wants(want_detail, p) -> bool:
    """want_detail(p): None wants every posting; an exception means no. Calls are serialised:
    fetch_all runs boards on worker threads, and the callable need not be thread-safe."""
    if want_detail is None:
        return True
    try:
        with _WANT_LOCK:
            return bool(want_detail(dict(p, extra=dict(p["extra"]))))
    except Exception:
        return False


def _fetch_details(postings, health, want_detail, deadline, fetch_one) -> None:
    """Complete, in place, the postings want_detail asks for with their detail (the ad).

    fetch_one(p) -> (posting, None) | (None, error). Newest postings first, at most DETAIL_CAP,
    none started after `deadline` (time.monotonic()); an HTTP 429 or DETAIL_STOP_AFTER failures in
    a row end this board's details for the run. A posting not fetched keeps description "" and is
    asked for again next run. health["details"]: wanted = fetched + failed + skipped. A failed
    detail never fails the board: its list was read whole."""
    det = health["details"]
    if deadline is None:
        deadline = time.monotonic() + DETAIL_BUDGET_S
    want = [i for i, p in enumerate(postings) if p["extra"].get("region") != "out" and _wants(want_detail, p)]
    det["wanted"] = len(want)
    want.sort(key=lambda i: postings[i]["posted_at"] or "", reverse=True)   # stable: list order on ties
    streak = 0
    for n, i in enumerate(want):
        if n >= DETAIL_CAP or streak >= DETAIL_STOP_AFTER or time.monotonic() >= deadline:
            det["skipped"] = len(want) - n
            return
        try:
            q, err = fetch_one(postings[i])
        except Exception as e:  # a bad detail payload costs one ad, never the board
            q, err = None, ("parser: %s: %s" % (type(e).__name__, e))[:200]
        if q is None:
            det["failed"] += 1
            streak = DETAIL_STOP_AFTER if err == "http 429" else streak + 1
            health.setdefault("details_error", err or "failed")
        else:
            postings[i] = q
            det["fetched"] += 1
            streak = 0


def _short_list(health, got: int, total: int, stubs: int = 0) -> bool:
    """True (health set) when a paged list came back clearly shorter than the total it stated. A
    board read in part must not count as read: store.mark_missing closes what a successful read
    lacks. A posting removed while the pages are read shifts the rest back one place, so a few may
    slip by unseen; such a read (at most 2 + total//100 short) still brings its postings, but is
    marked health["partial"], and collect-ats then closes nothing on that board this run (v1.14
    checker c1: two short reads in a row closed a job the board still listed). `stubs` are items
    Workday lists without a page (some boards list one each): they
    count as read, at most max(2, total//50) of them."""
    read = got + stubs
    if stubs > max(2, total // 50) or read < total - (2 + total // 100):
        health["error"] = "incomplete"
        health["detail"] = ("read %d of the %d jobs the board listed" % (read, total)
                            + (" (%d without a page)" % stubs if stubs else ""))
        return True
    if read < total:
        health["partial"] = True
        health["detail"] = "read %d of the %d jobs the board listed: nothing closes this run" % (read, total)
    return False


# ------------------------------------------------------------------------ Workday

_WD_SLUG_RE = re.compile(r"^([A-Za-z0-9-]+)/(wd\d{1,2})/([A-Za-z0-9_-]+)$")
_WD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{4,39}$")
_WD_POSTED_RE = re.compile(r"^\s*posted\s+(?:(today)|(yesterday)|(\d{1,3})\s*(\+)?\s*days?\s+ago)\s*$", re.I)
_WD_PLACE_PARAM = re.compile(r"locat|countr|city|site|office|region|state|province|area", re.I)
# A country facet is known by its name (Country, locationCountry, Location_Country) or by its
# values: some boards list countries under "locationHierarchy1".
_COUNTRY_NAMES = frozenset((
    "argentina|armenia|australia|austria|bahrain|bangladesh|belgium|bolivia|brazil|bulgaria|canada|"
    "chile|china|colombia|costa rica|croatia|cyprus|czechia|czech republic|denmark|ecuador|egypt|"
    "estonia|finland|france|germany|greece|guatemala|hong kong|hungary|iceland|india|indonesia|ireland|"
    "israel|italy|japan|jordan|kazakhstan|kenya|korea|korea, republic of|south korea|latvia|lebanon|"
    "lithuania|luxembourg|malaysia|malta|mexico|morocco|netherlands|new zealand|nigeria|norway|pakistan|"
    "panama|peru|philippines|poland|portugal|puerto rico|qatar|romania|russia|russian federation|"
    "saudi arabia|serbia|singapore|slovakia|slovenia|south africa|spain|sri lanka|sweden|switzerland|"
    "taiwan|thailand|tunisia|turkey|türkiye|ukraine|united arab emirates|united kingdom|united states|"
    "united states of america|uruguay|vietnam|viet nam").split("|"))


def workday_parts(slug):
    """'<tenant>/<wdN>/<site>' -> (tenant, wdN, site), or None for anything else."""
    m = _WD_SLUG_RE.match(slug) if isinstance(slug, str) else None
    return m.groups() if m else None


def _wd_host(parts) -> str:
    return WORKDAY_HOST.format(tenant=parts[0].lower(), wd=parts[1].lower())


def _wd_facet_values(facets) -> dict:
    """Workday's facet tree -> {facetParameter: [(descriptor, id, count)]}. A facet's values may
    be facets themselves (locationMainGroup holds locationHierarchy1, locations, ...); a leaf
    belongs to the innermost parameter, which the list POST accepts as is."""
    out = {}

    def walk(nodes, param):
        for n in nodes if isinstance(nodes, list) else []:
            if not isinstance(n, dict):
                continue
            if param and n.get("id") and not n.get("facetParameter"):
                out.setdefault(param, []).append((str(n.get("descriptor") or ""), str(n["id"]), n.get("count")))
            if isinstance(n.get("values"), list):
                walk(n["values"], n.get("facetParameter") or param)

    walk(facets, None)
    return out


def workday_region_facet(facets):
    """The selection that lists a Workday board's jobs in the search region: {param, ids, kind,
    values}, or None.

    A country facet whose value reads as in the region wins: it also lists jobs whose first place
    is abroad and in-region sites spelled oddly. Else the place facet (locations, City, State ...)
    whose in-region values cover the most jobs, all those values together.
    One facet only: Workday ANDs facets and ORs the values inside one."""
    best = None
    for param, values in _wd_facet_values(facets).items():
        hit = [(d, i, c) for d, i, c in values if region_status([d]) == "in"]
        if not hit:
            continue
        hits = sum(1 for d, _, _ in values if d.strip().lower() in _COUNTRY_NAMES)
        country = bool(re.search(r"countr", param, re.I)) or (hits >= 3 and hits * 2 >= len(values))
        if not country and not _WD_PLACE_PARAM.search(param):
            continue                       # an in-region-reading job family or company is not a place
        jobs = sum(c for _, _, c in hit if isinstance(c, int))
        rank = (country, jobs, param == "locations")
        if best is None or rank > best[0]:
            best = (rank, {"param": param, "ids": [i for _, i, _ in hit],
                           "kind": "country" if country else "location", "values": [d for d, _, _ in hit]})
    return best[1] if best else None


def workday_job_id(item) -> str:
    """A Workday posting's stable id: its requisition id, never title text while one exists.

    bulletFields usually holds it (JR1000108, JR-000103, R1000101, 1000318) and externalPath ends
    with it ("..._JR1000108", or "..._JR1000107-1" for a re-posted copy of one requisition). Rule:
    the first bulletFields entry that looks like an id (5-40 of [A-Za-z0-9_.-], 3+ digits) and
    appears in externalPath as a whole token (so a date or a place never becomes the id); else the
    path's "_<id>" tail without a "-N" copy suffix; else the path's last segment."""
    path = str(item.get("externalPath") or "")
    for b in item.get("bulletFields") or []:
        b = str(b or "").strip()
        if (_WD_ID_RE.match(b) and len(re.findall(r"\d", b)) >= 3
                and re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(b), path)):
            return b
    last = path.rstrip("/").rsplit("/", 1)[-1]
    tail = re.sub(r"(?<=\d)-\d{1,2}$", "", last.rsplit("_", 1)[1]) if "_" in last else ""
    return tail if re.search(r"\d", tail) else last


def workday_posted_on(text, today=None):
    """The list's age ("Posted Today", "Posted Yesterday", "Posted 3 Days Ago") -> the ISO date it
    points to, counted back from today (UTC). "Posted 30+ Days Ago" (no date) and anything else
    -> None."""
    m = _WD_POSTED_RE.match(text) if isinstance(text, str) else None
    if not m or m.group(4):
        return None
    days = 0 if m.group(1) else 1 if m.group(2) else int(m.group(3))
    return ((today or _dt.datetime.now(_dt.timezone.utc).date()) - _dt.timedelta(days=days)).isoformat()


def parse_workday(items, board, today=None) -> tuple:
    """Workday list items (jobPostings of the region-filtered pages) -> (postings, raw_item_count).

    The region facet selected every item, so each is in the region (extra.region "in") even when
    its locationsText says "2 Locations" or names a place abroad first: then location is the
    region's name and
    the text goes to extra.locations until a detail names the places. The list has no ad. A second
    item with the same jobId (a re-posted copy of the requisition) is dropped."""
    if not isinstance(items, list):
        raise ValueError("workday items are not a list")
    parts = workday_parts(board.get("slug"))
    if not parts:
        raise ValueError("workday slug is not <tenant>/<wdN>/<site>")
    host, site, slug = _wd_host(parts), parts[2], board["slug"]
    day = today or _dt.datetime.now(_dt.timezone.utc).date()
    out, seen = [], set()
    for j in items:
        try:
            path, title = j.get("externalPath"), j.get("title") or ""
            if not isinstance(path, str) or not path.startswith("/") or not title.strip():
                continue
            jid = re.sub(r"[\s:]+", "-", workday_job_id(j))
            if not jid or jid in seen:
                continue
            seen.add(jid)
            text = re.sub(r"\s+", " ", j.get("locationsText") or "").strip()
            location, alts = (text, []) if region_status([text]) == "in" else (_region_name(), [text] if text else [])
            extra = {"region": "in"}
            for k, v in (("posted_on", j.get("postedOn")), ("time_type", j.get("timeType"))):
                if v:
                    extra[k] = v
            if alts:
                extra["locations"] = alts
            out.append(_posting(
                "workday", "wd:%s:%s" % (slug, jid), board.get("company"), title, location,
                _workplace(text, title), WORKDAY_PAGE.format(host=host, site=site, path=path),
                posted_at=_dated(extra, workday_posted_on(j.get("postedOn"), day), "card_age"), extra=extra))
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
    return out, len(items)


def workday_with_detail(p, info) -> dict:
    """Posting p from the list, completed by its detail's jobPostingInfo: the ad, the places (every
    in-region one, the primary first, joined by "; "; the region's name when none reads as in it, since the
    facet vouches for one), the workplace (remoteType, else place and title words) and the publish
    date (startDate)."""
    if not isinstance(info, dict):
        raise ValueError("no jobPostingInfo")
    desc = html_to_text(info.get("jobDescription") or "")
    if not desc:
        raise ValueError("empty ad")
    primary = info.get("location") if isinstance(info.get("location"), str) else ""
    location, alts = _pick_location(primary, [x for x in info.get("additionalLocations") or [] if isinstance(x, str)])
    if region_status([location]) != "in":
        location, alts = _region_name(), [x for x in [location] + alts if x]
    else:
        # Every in-region site goes into location ("Springfield; Riverton"): the scan's
        # location filter takes the best place a location names, so a job also offered in a core
        # city is not dropped for an out-of-area primary.
        for a in [a for a in alts if region_status([a]) == "in"]:
            if len(location) + 2 + len(a) <= MAX_LOCATION:
                location += "; " + a
                alts.remove(a)
    rt = info.get("remoteType") if isinstance(info.get("remoteType"), str) else ""
    wp = _wp_token(rt)
    if wp == "unknown":
        wp = _workplace(rt, location, p["title"])
    extra = {k: v for k, v in p["extra"].items() if k != "locations"}
    if alts:
        extra["locations"] = alts
    for k, v in (("req_id", info.get("jobReqId")), ("time_type", info.get("timeType")), ("remote_type", rt)):
        if v:
            extra[k] = v
    start = info.get("startDate")
    posted = p["posted_at"]
    if isinstance(start, str) and re.match(r"^\d{4}-\d{2}-\d{2}", start):
        posted = _dated(extra, start, "published")
    return _posting("workday", p["source_key"], p["company"], p["title"], location,
                    wp if wp != "unknown" else p["workplace"], p["url"], posted_at=posted,
                    description=desc, extra=extra)


def _wd_detail_url(parts, page_url):
    """The cxs detail URL of a posting, from its public page URL (both end with externalPath)."""
    prefix = WORKDAY_PAGE.format(host=_wd_host(parts), site=parts[2], path="/")
    if not isinstance(page_url, str) or not page_url.startswith(prefix):
        return None
    return WORKDAY_DETAIL.format(host=_wd_host(parts), tenant=parts[0], site=parts[2],
                                 path="/" + page_url[len(prefix):])


def _workday_detail(parts, p, timeout) -> tuple:
    url = _wd_detail_url(parts, p["url"])
    if not url:
        return None, "parser: no detail path"
    st, body, err = http_get(url, timeout)
    if st != 200:
        return None, err or "http %s" % st
    data = _load_json(body)
    return workday_with_detail(p, data.get("jobPostingInfo") if isinstance(data, dict) else None), None


def _workday_fetch(board, timeout, health, want_detail=None, deadline=None):
    """The board's whole region list (facet discovery, then every page; any failed or unparseable
    page fails the board), then the details. Workday states `total` on the first page only."""
    parts = workday_parts(board.get("slug"))
    if not parts:
        health["error"] = "config"
        health["detail"] = "workday slug must be <tenant>/<wdN>/<site>"
        return None
    url = WORKDAY_LIST.format(host=_wd_host(parts), tenant=parts[0], site=parts[2])

    def page(facets, offset):
        st, body, err = http_post_json(url, {"appliedFacets": facets, "limit": WORKDAY_LIMIT,
                                             "offset": offset, "searchText": ""}, timeout)
        health["http"] = st
        if st != 200:
            health["error"] = err or "http %s" % st
            return None
        data = _load_json(body)
        # v1.14 checker c1: no default for jobPostings. A 200 answer without the list (an error
        # object such as {"errorCode": "S22"}) is a failed page, never an empty one.
        if not isinstance(data, dict) or not isinstance(data.get("jobPostings"), list):
            health["error"] = "parser"
            health["detail"] = "workday page at offset %d does not parse" % offset
            return None
        return data

    first = page({}, 0)
    if first is None:
        return None
    sel = workday_region_facet(first.get("facets"))
    if sel is None:
        last = str(board.get("_last_region_facet") or "")
        if last and last in _wd_facet_values(first.get("facets")):
            # The facet that listed this board's region jobs on an earlier good read is still
            # there, with no value in the region: Workday lists only values that have jobs, so the
            # board has none in the region now. An empty success lets mark_missing close the rest.
            health["facet"] = {"param": last, "kind": "empty", "values": []}
            health["detail"] = "no %s value in the search region: no region jobs listed" % last
            return [], 0
        # Otherwise never an empty success: that would close every job of the board.
        health["error"] = "no region facet"
        health["detail"] = "no country or place facet of the board reads as the search region"
        return None
    health["facet"] = {k: sel[k] for k in ("param", "kind", "values")}
    items, total = [], None
    for n in range(WORKDAY_MAX_PAGES + 1):
        if n == WORKDAY_MAX_PAGES:
            health["error"] = "too many pages"
            health["detail"] = "more than %d pages of region jobs" % WORKDAY_MAX_PAGES
            return None
        data = page({sel["param"]: sel["ids"]}, len(items))
        if data is None:
            return None
        got = data.get("jobPostings") or []
        if total is None:
            total = data.get("total")
            if not isinstance(total, int) or isinstance(total, bool) or total < 0 or (total == 0 and got):
                health["error"] = "parser"
                health["detail"] = "first region page states no usable total (%r, %d jobs)" % (total, len(got))
                return None
            if total > WORKDAY_MAX_PAGES * WORKDAY_LIMIT:
                health["error"] = "too many pages"
                health["detail"] = "%d region jobs, more than %d pages" % (total, WORKDAY_MAX_PAGES)
                return None
        if not got:
            break
        items.extend(got)
        if len(items) >= total:
            break
    paths = {x.get("externalPath") for x in items if isinstance(x, dict) and x.get("externalPath")}
    stubs = sum(1 for x in items if isinstance(x, dict) and not x.get("externalPath"))
    if _short_list(health, len(paths), total, stubs):
        return None
    postings, raw = parse_workday(items, board)
    _fetch_details(postings, health, want_detail, deadline, lambda p: _workday_detail(parts, p, timeout))
    return postings, raw


# ---------------------------------------------------------------- SmartRecruiters

_SR_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_SR_SECTIONS = ("companyDescription", "jobDescription", "qualifications", "additionalInformation")


def _label(v):
    return (v.get("label") or None) if isinstance(v, dict) else None


def parse_smartrecruiters(items, board) -> tuple:
    """SmartRecruiters list items (content of the region-country pages) -> (postings, raw_item_count).

    The list has no ad. Workplace comes from the remote and hybrid flags; with neither set the API
    says nothing sure (some boards leave both off on every job), so the title's words decide, else unknown."""
    if not isinstance(items, list):
        raise ValueError("smartrecruiters items are not a list")
    slug = board.get("slug", "")
    out, seen = [], set()
    for j in items:
        try:
            pid = str(j["id"]).strip()
            title = j.get("name") or ""
            if not pid or re.search(r"[\s:]", pid) or pid in seen or not title.strip():
                continue
            seen.add(pid)
            loc = j.get("location") if isinstance(j.get("location"), dict) else {}
            country = str(loc.get("country") or "").strip()
            # fullLocation can carry an empty part: "Springfield, , Country"
            location = (", ".join(x.strip() for x in str(loc.get("fullLocation") or "").split(",") if x.strip())
                        or ", ".join(str(x) for x in (loc.get("city"), loc.get("region"), country.upper()) if x))
            wp = "remote" if loc.get("remote") is True else "hybrid" if loc.get("hybrid") is True else _workplace(title)
            company = j.get("company") if isinstance(j.get("company"), dict) else {}
            extra = {"department": _label(j.get("department")), "employment_type": _label(j.get("typeOfEmployment")),
                     "experience_level": _label(j.get("experienceLevel")), "ref_number": j.get("refNumber") or None,
                     "company_published": company.get("name") or None,
                     "region": region_status([location, str(loc.get("city") or ""), str(loc.get("region") or "")],
                                         [country] if country else ())}
            out.append(_posting(
                "smartrecruiters", "sr:%s:%s" % (slug, pid), board.get("company") or company.get("name"), title,
                location, wp, SMARTRECRUITERS_PAGE.format(slug=urllib.parse.quote(slug, safe=""),
                                                          pid=urllib.parse.quote(pid, safe="")),
                posted_at=_dated(extra, j.get("releasedDate"), "published"), extra=extra))
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
    return out, len(items)


def smartrecruiters_with_detail(p, data) -> dict:
    """Posting p from the list, completed by its detail: the ad is jobAd.sections in the order
    companyDescription, jobDescription, qualifications, additionalInformation, each under its own
    title; an empty section is left out."""
    ad = data.get("jobAd") if isinstance(data, dict) else None
    secs = ad.get("sections") if isinstance(ad, dict) else None
    if not isinstance(secs, dict):
        raise ValueError("no jobAd.sections")
    parts = []
    for key in _SR_SECTIONS:
        s = secs.get(key) if isinstance(secs.get(key), dict) else {}
        body = html_to_text(s.get("text") or "")
        if body:
            head = html_to_text(s.get("title") or "", keep_lines=False)
            parts.append((head + "\n" if head else "") + body)
    if not parts:
        raise ValueError("empty ad")
    return _posting("smartrecruiters", p["source_key"], p["company"], p["title"], p["location"], p["workplace"],
                    p["url"], posted_at=p["posted_at"], description="\n\n".join(parts),
                    apply_url=_strip_query(data.get("applyUrl")) or None, extra=dict(p["extra"]))


def _smartrecruiters_detail(slug, p, timeout) -> tuple:
    pid = p["source_key"].split(":", 2)[2]
    st, body, err = http_get(SMARTRECRUITERS_DETAIL.format(slug=urllib.parse.quote(slug, safe=""),
                                                          pid=urllib.parse.quote(pid, safe="")), timeout)
    if st != 200:
        return None, err or "http %s" % st
    return smartrecruiters_with_detail(p, _load_json(body)), None


def _smartrecruiters_fetch(board, timeout, health, want_detail=None, deadline=None):
    """Every page of the board's region-country list (any failed or unparseable page fails the board),
    then the details."""
    slug = board.get("slug")
    if not isinstance(slug, str) or not _SR_SLUG_RE.match(slug):
        health["error"] = "config"
        health["detail"] = "smartrecruiters slug must be the company identifier"
        return None
    cc = T.region()["smartrecruiters_country"]
    country = "&country=%s" % urllib.parse.quote(cc, safe="") if cc else ""
    items, total = [], None
    for n in range(SMARTRECRUITERS_MAX_PAGES + 1):
        if n == SMARTRECRUITERS_MAX_PAGES:
            health["error"] = "too many pages"
            health["detail"] = "more than %d pages of region jobs" % SMARTRECRUITERS_MAX_PAGES
            return None
        st, body, err = http_get(SMARTRECRUITERS_LIST.format(slug=urllib.parse.quote(slug, safe=""),
                                                            limit=SMARTRECRUITERS_LIMIT, offset=len(items),
                                                            country=country), timeout)
        health["http"] = st
        if st != 200:
            health["error"] = err or "http %s" % st
            return None
        data = _load_json(body)
        got = data.get("content") if isinstance(data, dict) else None
        found = data.get("totalFound") if isinstance(data, dict) else None
        if (not isinstance(got, list) or not isinstance(found, int) or isinstance(found, bool) or found < 0
                or (found == 0 and got)):
            health["error"] = "parser"
            health["detail"] = "smartrecruiters page at offset %d does not parse" % len(items)
            return None
        if total is None:
            total = found
            if total > SMARTRECRUITERS_MAX_PAGES * SMARTRECRUITERS_LIMIT:
                health["error"] = "too many pages"
                health["detail"] = "%d region jobs, more than %d pages" % (total, SMARTRECRUITERS_MAX_PAGES)
                return None
        if not got:
            break
        items.extend(got)
        if len(items) >= total:
            break
    if _short_list(health, len({str(x.get("id")) for x in items if isinstance(x, dict) and x.get("id")}), total):
        return None
    postings, raw = parse_smartrecruiters(items, board)
    _fetch_details(postings, health, want_detail, deadline, lambda p: _smartrecruiters_detail(slug, p, timeout))
    return postings, raw


# ----------------------------------------------------------------------- dispatch

def _simple_fetch(url_tpl, parser):
    def run(board, timeout, health):
        slug = board.get("slug") or ""
        if not slug:
            health["error"] = "config"
            health["detail"] = "board without slug"
            return None
        url = url_tpl(board).format(slug=urllib.parse.quote(slug, safe=""))
        st, body, err = http_get(url, timeout)
        health["http"] = st
        if st != 200:
            health["error"] = err or "http %s" % st
            return None
        data = _load_json(body)
        if data is None:
            health["error"] = "parser" if body.strip() else "empty"
            health["detail"] = "response is not JSON" if body.strip() else "empty body"
            return None
        return parser(data, board)
    return run


_FETCHERS = {
    "greenhouse": _simple_fetch(lambda b: GREENHOUSE_API, parse_greenhouse),
    "lever": _simple_fetch(lambda b: LEVER_EU_API if b.get("eu") else LEVER_API, parse_lever),
    "ashby": _simple_fetch(lambda b: ASHBY_API, parse_ashby),
    "workable": _simple_fetch(lambda b: WORKABLE_API, parse_workable),
    "comeet": _comeet_fetch,
    "workday": _workday_fetch,
    "smartrecruiters": _smartrecruiters_fetch,
}
_DETAIL_ATS = ("workday", "smartrecruiters")   # their fetchers also take (want_detail, deadline)


def fetch_board(board, timeout=20, want_detail=None, *, _deadline=None) -> tuple:
    """-> (postings, health). health = {ok, http, count, error, token_refreshed}
    plus `total` (all parsed postings, before the region filter) and an optional
    `detail`. Postings whose location is clearly outside the search region are dropped;
    in-region and unknown/remote ones are kept. Never raises.

    v1.14: a Workday or SmartRecruiters board asks want_detail(posting) before fetching a
    posting's ad (None: every posting), within DETAIL_CAP and the detail deadline (fetch_all
    passes its shared one as _deadline; a lone call gets DETAIL_BUDGET_S), and its health
    carries details = {wanted, fetched, failed, skipped}."""
    health = {"ok": False, "http": None, "count": 0, "error": None,
              "token_refreshed": False, "total": 0}
    try:
        ats = str(board.get("ats") or "").lower()
        fn = _FETCHERS.get(ats)
        if fn is None:
            health["error"] = "unsupported"
            health["detail"] = "ats %r" % board.get("ats")
            return [], health
        if ats in _DETAIL_ATS:
            health["details"] = {"wanted": 0, "fetched": 0, "failed": 0, "skipped": 0}
            res = fn(board, timeout, health, want_detail,
                     _deadline if _deadline is not None else time.monotonic() + DETAIL_BUDGET_S)
        else:
            res = fn(board, timeout, health)
        if res is None:
            if not health["error"]:
                health["error"] = "parser"
            return [], health
        parsed, raw_items = res
        health["total"] = len(parsed)
        if raw_items > 0 and not parsed:
            health["error"] = "parser"
            health["detail"] = "%d raw items, 0 parsed" % raw_items
            return [], health
        kept = [p for p in parsed if p["extra"].get("region") != "out"]
        health["count"] = len(kept)
        health["ok"] = True
        return kept, health
    except Exception as e:  # a parser bug must not take the run down
        health["ok"] = False
        health["count"] = 0
        health["error"] = "parser"
        health["detail"] = ("%s: %s" % (type(e).__name__, e))[:200]
        return [], health


def _host_of(board) -> str:
    ats = str(board.get("ats") or "").lower()
    if ats == "workday":   # one host per tenant: <tenant>.<wdN>.myworkdayjobs.com
        parts = workday_parts(board.get("slug"))
        return _wd_host(parts) if parts else ats
    return {"greenhouse": "boards-api.greenhouse.io", "ashby": "api.ashbyhq.com",
            "workable": "apply.workable.com", "comeet": "www.comeet.co",
            "smartrecruiters": "api.smartrecruiters.com",
            "lever": "api.eu.lever.co" if board.get("eu") else "api.lever.co"}.get(ats, ats)


def fetch_all(boards, timeout=20, want_detail=None) -> tuple:
    """-> (postings, {company: health}). At most MAX_PARALLEL requests in flight,
    never two at once to one host (see _HostGate). Boards are interleaved by host
    so the workers do not all queue on Greenhouse. want_detail goes to every
    Workday/SmartRecruiters board (see fetch_board); all their detail requests
    share one deadline, DETAIL_BUDGET_S from the start of this call."""
    boards = [b for b in (boards or []) if isinstance(b, dict)]
    by_host = {}
    for i, b in enumerate(boards):
        by_host.setdefault(_host_of(b), []).append(i)
    order, queues = [], [list(v) for v in by_host.values()]
    while any(queues):
        for q in queues:
            if q:
                order.append(q.pop(0))
    results = [None] * len(boards)
    deadline = time.monotonic() + DETAIL_BUDGET_S

    def work(i):
        try:
            return fetch_board(boards[i], timeout, want_detail, _deadline=deadline)
        except Exception as e:  # fetch_board should never raise; belt and braces
            return [], {"ok": False, "http": None, "count": 0, "error": "parser",
                        "token_refreshed": False, "total": 0, "detail": str(e)[:200]}

    with ThreadPoolExecutor(max_workers=max(1, min(MAX_PARALLEL, 4))) as ex:
        futs = {i: ex.submit(work, i) for i in order}
        for i, f in futs.items():
            results[i] = f.result()
    postings, health = [], {}
    for b, (ps, h) in zip(boards, results):
        name = b.get("company") or b.get("slug") or "?"
        if name in health:
            name = "%s (%s)" % (name, b.get("ats"))
        health[name] = h
        postings.extend(ps)
    return postings, health


def watchlist_path() -> Path:
    """watchlist.json in the config directory."""
    import jsconf
    return Path(jsconf.config_dir()) / "watchlist.json"


def load_watchlist(path=None) -> list:
    """Boards from watchlist.json in the config directory ({"boards": [...]}, or a bare list)."""
    if path is None:
        path = watchlist_path()
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    boards = data.get("boards", []) if isinstance(data, dict) else data
    out = []
    for b in boards or []:
        if not isinstance(b, dict):
            continue
        nb = dict(BOARD_DEFAULTS)
        nb.update(b)
        nb["ats"] = str(nb.get("ats") or "").lower()
        nb["eu"] = bool(nb.get("eu"))
        out.append(nb)
    return out


if __name__ == "__main__":  # manual smoke test: python3 feeds.py [--no-details] [company ...]
    import sys
    wl = load_watchlist()
    want = {a.lower() for a in sys.argv[1:] if a != "--no-details"}
    sel = [b for b in wl if not want or b["company"].lower() in want]
    ps, hs = fetch_all(sel, want_detail=(lambda p: False) if "--no-details" in sys.argv else None)
    print(json.dumps({"postings": len(ps), "health": hs}, indent=1, ensure_ascii=False))
