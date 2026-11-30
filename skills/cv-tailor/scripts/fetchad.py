#!/usr/bin/env python3
"""fetchad.py - save a job ad's own text to <work>/jd.txt, verbatim with the HTML stripped.

The ad that every later phase measures against (coverage, ats.py --jd, the map's "verbatim from
the ad" column) must be the employer's words, never a summary of them. A model-written summary
of a 3.7k-character Greenhouse ad once replaced it, and coverage then scored the CV against 976
characters of paraphrase. This script writes the ad's text deterministically.

    python3 fetchad.py --out <abs work/jd.txt> --url-file <abs file holding the URL>
    python3 fetchad.py --out <abs work/jd.txt> --url <ad URL>
    python3 fetchad.py --out <abs work/jd.txt> --board <board> --gh-jid <id>
    python3 fetchad.py --out <abs work/jd.txt> --json-file <abs Greenhouse job JSON>
    python3 fetchad.py --out <abs work/jd.txt> --html-file <abs saved page>

--url-file is the route the skill uses: the model writes the URL into a file with the Write tool,
so a URL is never typed into a shell command (a URL can hold quotes or $( ), and job URLs come
from emails and ads).

ROUTES
  Greenhouse      job-boards[.eu].greenhouse.io/<board>/jobs/<id>, boards.greenhouse.io/<board>/
                  jobs/<id>, ...embed/job_app?for=<board>&token=<id>, a boards-api URL, or
                  --board with --gh-jid (a company page's ?gh_jid=<id> names no board: pass
                  --board). Reads boards-api[.eu].greenhouse.io/v1/boards/<board>/jobs/<id> (only
                  those two hosts) and writes its title, company and location lines, its URL,
                  then the `content` HTML as text.
  Greenhouse JSON --json-file: the same API answer saved by the user.
  Any other URL   the page's schema.org JobPosting (application/ld+json) description when it has
                  one, else the page's visible text. A careers page that is a JavaScript shell has
                  neither: exit 3, and the skill asks the user to paste the ad.
  LinkedIn        never fetched (it needs a login): exit 3.

WHAT IS FETCHED (and what is refused before any connection)
  https only; a host name (no IP address, no localhost, .local or .internal); no user name or
  password in the URL; port 443; no character outside letters, digits and - . _ ~ : / ? # @ & + ,
  ; = %  (so no quote, $, backtick, backslash, bracket, brace, parenthesis, ! * | < > or space);
  at most 2048 characters. Every address the host resolves to must be a public unicast address
  (no loopback, private, link-local, shared, multicast or reserved range), and the connection
  goes to the address that was checked, so a second DNS answer cannot redirect it. Each redirect
  (at most 5) is checked the same way. At most 5 MB, 90 s for the whole fetch. Proxy settings are
  not used. A Python whose own certificate store is empty (python.org's macOS build before its
  "Install Certificates" step) uses the system's CA bundle.

HTML is stripped to text: block elements end a line, <li> becomes '- ', <br> a line break,
entities decoded in text only (an escaped '&lt;template&gt;' in an ad stays the text
'<template>'), script and style dropped. No word is added, removed or reworded. The HTML is read
by htmlscan.py, which reads every character a bounded number of times, so no page, however
malformed, takes more than linear time; a saved file is held to the same 5 MB.

EXIT CODES
  0 written: prints {"path", "chars", "lines", "route", "title"}
  2 usage (a relative --out, a missing file, a Greenhouse page with no board, a URL refused above)
  3 not an ad: no description, a shell page, too little text, a LinkedIn URL, or an answer whose
    JSON is not shaped like a job (a field of the wrong type): ask the user to paste the ad,
    never reconstruct it
  4 the fetch failed (network, HTTP, certificate, a refused address or redirect): ask the user to
    paste the ad, or to save the page (or the Greenhouse API answer) from their browser and pass
    it with --html-file (or --json-file)
"""
from __future__ import annotations

import argparse
import collections
import html
import http.client
import ipaddress
import json
import os
import re
import shlex
import signal
import socket
import ssl
import sys
import threading
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import htmlscan  # noqa: E402

UA = "cv-tailor-fetchad/1.0.1"
TIMEOUT = 25             # one socket operation
DEADLINE = 90            # the whole fetch, redirects included
PARSE_SECONDS = 60       # the CLI's backstop on top of DEADLINE (the parse itself is linear)
MAX_REDIRECTS = 5
MAX_URL = 2048
MIN_CHARS = 400          # below this the "ad" is a title and a button, not a description
MAX_BYTES = 5 * 1024 * 1024
MAX_JSONLD_SCRIPTS = 50
MAX_JSONLD_NODES = 200_000
BLOCK = {"p", "div", "section", "article", "header", "footer", "ul", "ol", "table", "tr", "h1",
         "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "dl", "dt", "dd", "hr", "main",
         "aside", "nav", "form", "fieldset", "figure", "figcaption", "details", "summary"}
SKIP = {"script", "style", "noscript", "template", "svg", "head", "title"}
HIDDEN_RAW = {"iframe", "noembed", "noframes"}          # raw-text elements a browser never shows
GH_HOST = re.compile(r"(^|\.)greenhouse\.io$", re.I)
GH_API_HOSTS = ("boards-api.greenhouse.io", "boards-api.eu.greenhouse.io")
_URL_CHARS = re.compile(r"[A-Za-z0-9\-._~:/?#@&+,;=%]+")
_HOSTNAME = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home.arpa", ".arpa",
                   ".corp", ".home")
_WS_RUN = re.compile(r"[ \t\r\n\f\v]+")
CA_BUNDLES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")


class Usage(Exception):
    pass


class NotAnAd(Exception):
    pass


class FetchFailed(Exception):
    pass


class _Timeout(Exception):
    pass


def q(url: str) -> str:
    """A URL as it may appear in a message: shell-quoted, so a copied line can never run it."""
    return shlex.quote(url if len(url) <= 300 else url[:297] + "...")


# ------------------------------------------------------------------ URL policy
def url_problem(url: str) -> str | None:
    """Why this URL is never fetched, or None. The same rule handoff.py applies to job-scan's
    route: https, a public-looking host name, port 443, no credentials, no shell metacharacter."""
    if not isinstance(url, str) or not url:
        return "no URL"
    if len(url) > MAX_URL:
        return "the URL is over %d characters" % MAX_URL
    if not _URL_CHARS.fullmatch(url):
        return ("the URL holds a character outside letters, digits and - . _ ~ : / ? # @ & + , ; = % "
                "(a quote, $, backtick, bracket, parenthesis, space or similar): never fetched")
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError as e:
        return "the URL does not parse (%s)" % e
    if u.scheme.lower() != "https":
        return "only https:// URLs are fetched"
    if u.username is not None or u.password is not None or "@" in u.netloc:
        return "a URL with a user name or password is never fetched"
    if port not in (None, 443):
        return "only the standard https port is fetched"
    host = (u.hostname or "").lower()
    if not _HOSTNAME.fullmatch(host):
        return "the URL must name a host (letters, digits and dots, no IP address)"
    if host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return "a local host name is never fetched"
    return None


def _public(ip) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None:
            ip = ip.sixtofour
        elif ip.teredo is not None:
            return False
    return bool(ip.is_global) and not (ip.is_multicast or ip.is_private or ip.is_loopback
                                       or ip.is_link_local or ip.is_reserved or ip.is_unspecified)


def resolve(host: str) -> list:
    """[(family, sockaddr)] for host on port 443. FetchFailed unless EVERY address is a public
    unicast address: a name with one private answer is refused whole."""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise FetchFailed("could not resolve %s (%s)" % (host, e))
    out = []
    for fam, _t, _p, _c, sa in infos:
        if fam not in (socket.AF_INET, socket.AF_INET6):
            continue
        try:
            ip = ipaddress.ip_address(sa[0].split("%", 1)[0])
        except ValueError:
            raise FetchFailed("%s resolves to %r, not an IP address" % (host, sa[0]))
        if not _public(ip):
            raise FetchFailed("%s resolves to %s, which is not a public address: never fetched" % (host, ip))
        out.append((fam, sa))
    if not out:
        raise FetchFailed("%s has no address" % host)
    return out


def tls_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not ctx.cert_store_stats().get("x509_ca"):
        for f in CA_BUNDLES:
            if os.path.isfile(f):
                try:
                    ctx.load_verify_locations(cafile=f)
                except (ssl.SSLError, OSError):
                    continue
    return ctx


class _PinnedHTTPS(http.client.HTTPSConnection):
    """HTTPS to one address that resolve() checked; the certificate is still verified against the
    host name (SNI and check_hostname), so pinning the address costs nothing in authenticity."""

    def __init__(self, host: str, addr: tuple, context: ssl.SSLContext):
        http.client.HTTPSConnection.__init__(self, host, 443, timeout=TIMEOUT, context=context)
        self._addr = addr

    def connect(self):
        fam, sa = self._addr
        sock = socket.socket(fam, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(sa)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _request(url: str, deadline: float, ctx: ssl.SSLContext) -> tuple:
    """(status, location, body) for one GET, after the URL and every address passed the policy."""
    why = url_problem(url)
    if why:
        raise FetchFailed("%s: %s" % (q(url), why))
    u = urllib.parse.urlsplit(url)
    host = u.hostname.lower()
    target = (u.path or "/") + ("?" + u.query if u.query else "")
    last = None
    for addr in resolve(host):
        conn = _PinnedHTTPS(host, addr, ctx)
        try:
            conn.request("GET", target, headers={"User-Agent": UA, "Accept": "application/json, text/html"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                return r.status, r.getheader("Location"), b""
            if r.status != 200:
                return r.status, None, b""
            chunks, size = [], 0
            while True:
                if time.monotonic() > deadline:
                    raise FetchFailed("%s took longer than %d s" % (q(url), DEADLINE))
                b = r.read(65536)
                if not b:
                    break
                chunks.append(b)
                size += len(b)
                if size > MAX_BYTES:
                    raise FetchFailed("%s is over 5 MB" % q(url))
            return 200, None, b"".join(chunks)
        except FetchFailed:
            raise
        except (OSError, ssl.SSLError, http.client.HTTPException) as e:
            last = e
        finally:
            conn.close()
    raise FetchFailed("could not fetch %s (%s)" % (q(url), getattr(last, "reason", None) or last))


def _get(url: str) -> bytes:
    """GET url under the policy above, re-checking every redirect hop before it is followed."""
    deadline = time.monotonic() + DEADLINE
    ctx = tls_context()
    for _hop in range(MAX_REDIRECTS + 1):
        status, location, body = _request(url, deadline, ctx)
        if status == 200:
            return body
        if location is None:
            raise FetchFailed("HTTP %d from %s" % (status, q(url)))
        url = urllib.parse.urljoin(url, location.strip())
    raise FetchFailed("more than %d redirects" % MAX_REDIRECTS)


# ------------------------------------------------------------------ text
def html_to_text(fragment: str) -> str:
    """Visible text of an HTML fragment, one block per line, words unchanged."""
    out: list = []
    skip = 0
    for tok in htmlscan.tokens(fragment):
        kind = tok[0]
        if kind == "text":
            if not skip:
                out.append(_WS_RUN.sub(" ", html.unescape(tok[1])))
        elif kind == "raw":
            name, content = tok[1], tok[2]
            if not skip and name not in SKIP and name not in HIDDEN_RAW:
                text = html.unescape(content) if name in htmlscan.RCDATA else content
                out.append(_WS_RUN.sub(" ", text))
        elif kind == "start":
            tag, closing = tok[1], tok[3]
            if closing:
                if tag == "br":                    # only <br/> acts when self-closed
                    out.append("\n")
            elif tag in SKIP:
                skip += 1
            elif tag == "br":
                out.append("\n")
            elif tag == "li":
                out.append("\n")
                out.append("- ")
            elif tag in ("td", "th"):
                out.append(" | ")
            elif tag in BLOCK:
                out.append("\n")
        elif kind == "end":
            tag = tok[1]
            if tag in SKIP:
                skip = max(0, skip - 1)
            elif tag in BLOCK:
                out.append("\n")
    raw = "".join(out).replace("\xa0", " ")
    lines = []
    for ln in raw.split("\n"):
        ln = re.sub(r"[ \t\r\f\v]+", " ", ln).strip()
        ln = re.sub(r"^\|\s*", "", ln)
        if ln == "-":
            continue
        if ln or (lines and lines[-1]):
            lines.append(ln)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines) + ("\n" if lines else "")


# ------------------------------------------------------------------ Greenhouse
def greenhouse_ids(url: str) -> tuple:
    """(board, job id, api host) for a Greenhouse URL; board None when the URL names none. The
    api host is only ever boards-api.greenhouse.io or boards-api.eu.greenhouse.io."""
    u = urllib.parse.urlparse(url)
    host = (u.hostname or "").lower()
    qs = urllib.parse.parse_qs(u.query)
    parts = [p for p in u.path.split("/") if p]
    api = GH_API_HOSTS[1] if ".eu." in "." + host else GH_API_HOSTS[0]
    if GH_HOST.search(host):
        if host in GH_API_HOSTS:
            # /v1/boards/<board>/jobs/<id>
            if len(parts) >= 5 and parts[1] == "boards" and parts[3] == "jobs":
                return parts[2], parts[4], host
        if "embed" in parts and qs.get("for") and qs.get("token"):
            return qs["for"][0], qs["token"][0], api
        if len(parts) >= 3 and parts[1] == "jobs" and parts[2].isdigit():
            return parts[0], parts[2], api
        if qs.get("gh_jid"):
            return (parts[0] if parts else None), qs["gh_jid"][0], api
        return None, None, api
    if qs.get("gh_jid"):
        return None, qs["gh_jid"][0], api
    return None, None, None


def api_url(board: str, jid: str, host: str = GH_API_HOSTS[0]) -> str:
    if host not in GH_API_HOSTS:
        raise Usage("the Greenhouse API host must be %s" % " or ".join(GH_API_HOSTS))
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", board or "") or not re.fullmatch(r"\d{1,20}", jid or ""):
        raise Usage("a Greenhouse board is letters, digits, '-', '_' or '.', and a job id is digits "
                    "(board %r, id %r)" % (board, jid))
    return "https://%s/v1/boards/%s/jobs/%s" % (host, board, jid)


def _s(x) -> str:
    """A field of an untrusted JSON answer as one line of text: a string or a number as written,
    anything else (null, a list, an object, true/false) as ''."""
    if isinstance(x, str):
        return x.strip()
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return str(x)
    return ""


def from_greenhouse(data: dict) -> tuple:
    """(text, title) from a boards-api job object. Every field is untrusted: a field of the wrong
    type is left out, never a traceback (a content that is not text is NotAnAd)."""
    if not isinstance(data, dict) or not data.get("content"):
        raise NotAnAd("the Greenhouse answer has no job description (`content`)")
    if not isinstance(data["content"], str):
        raise NotAnAd("the Greenhouse answer's `content` is not text")
    body = html_to_text(html.unescape(data["content"]))
    title = _s(data.get("title"))
    loc = data.get("location")
    loc = _s(loc.get("name")) if isinstance(loc, dict) else _s(loc)
    head = [title] if title else []
    meta = " | ".join(x for x in (_s(data.get("company_name")), loc) if x)
    if meta:
        head.append(meta)
    if _s(data.get("absolute_url")):
        head.append(_s(data["absolute_url"]))
    return ("\n".join(head) + "\n\n" if head else "") + body, title


# ------------------------------------------------------------------ any page
# An entity-escaped markup tag: a JobPosting description written as escaped HTML, all of it.
_ESCAPED_MARKUP = re.compile(r"&lt;/?(?:p|br|li|ul|ol|div|span|strong|b|em|i|u|h[1-6]|a|table|tr|td)\b",
                             re.I)
# A raw tag. [^<>] (not [^>]) keeps the scan linear: a run of '<' with no '>' is read once.
_RAW_TAG = re.compile(r"<\s*/?[A-Za-z][^<>]*>")


def jsonld_description(desc: str) -> str:
    """A JobPosting description as text. It is usually HTML already: parse it as is, so an
    entity in it (&lt;template&gt; in a Vue ad) stays text and never becomes a tag that hides the
    rest of the ad. A description whose escaped common markup tags (&lt;p&gt;...) outnumber its
    raw tags is the escaped-HTML variant, and is unescaped once first: decided by tags, never by
    a bare '<' ('p99 latency < 50ms' left raw by a sloppy generator) or a few raw tags mixed in."""
    escaped = len(_ESCAPED_MARKUP.findall(desc))
    if escaped and escaped > len(_RAW_TAG.findall(desc)):
        desc = html.unescape(desc)
    return html_to_text(desc)


def _body(page: str, low: str):
    """The text between the first <body ...> and the last </body>, or None (linear scans)."""
    i = 0
    while True:
        i = low.find("<body", i)
        if i < 0:
            return None
        c = low[i + 5:i + 6]
        if c in (">", "/") or (c and c in " \t\n\r\f"):
            break
        i += 5
    j = low.find(">", i)
    k = low.rfind("</body>")
    if j < 0 or k <= j:
        return None
    return page[j + 1:k]


def _jobposting(blob):
    """The first JobPosting object in a JSON-LD value, breadth first, visiting at most
    MAX_JSONLD_NODES values."""
    todo = collections.deque(blob if isinstance(blob, list) else [blob])
    seen = 0
    while todo:
        o = todo.popleft()
        seen += 1
        if seen > MAX_JSONLD_NODES:
            return None
        if isinstance(o, dict):
            t = o.get("@type")
            if (t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t)) \
                    and isinstance(o.get("description"), str) and o["description"].strip():
                return o
            todo.extend(v for v in o.values() if isinstance(v, (dict, list)))
        elif isinstance(o, list):
            todo.extend(o)
    return None


def from_page(page: str) -> tuple:
    """(text, title, route) from a careers page: its JobPosting JSON-LD, else its visible text."""
    page = page[:MAX_BYTES]
    scripts, title, want = [], None, False
    for tok in htmlscan.tokens(page):
        if tok[0] == "start" and tok[1] == "script":
            t = next((v for k, v in tok[2] if k == "type"), "")
            want = t.strip().lower() == "application/ld+json"
        elif tok[0] == "raw" and tok[1] == "script":
            if want and len(scripts) < MAX_JSONLD_SCRIPTS:
                scripts.append(tok[2])
            want = False
        elif tok[0] == "raw" and tok[1] == "title" and title is None:
            title = html.unescape(tok[2]).strip()
    for text in scripts:
        try:
            blob = json.loads(text.strip())
        except (ValueError, RecursionError):
            continue
        o = _jobposting(blob)
        if o is not None:
            t = _s(o.get("title"))
            body = jsonld_description(o["description"])
            return ((t + "\n\n") if t else "") + body, t, "json-ld"
    body = _body(page, htmlscan.ascii_lower(page))
    return html_to_text(body if body is not None else page), title or "", "page-text"


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _read_capped(path: str) -> bytes:
    with open(path, "rb") as fh:
        data = fh.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Usage("%s is over 5 MB; a job ad page is far smaller" % path)
    return data


def _looks_like_ad(text: str) -> bool:
    return len(text) >= MIN_CHARS and len([ln for ln in text.splitlines() if len(ln.split()) >= 4]) >= 4


def read_url_file(path: str) -> str:
    """The one URL in a file the model wrote with the Write tool (surrounding whitespace ignored)."""
    data = _read_capped(path)
    try:
        text = data.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        raise Usage("the URL file is not UTF-8 text")
    if not text or len(text.split()) != 1:
        raise Usage("the URL file must hold exactly one URL")
    return text


def acquire(a) -> tuple:
    """(text, title, route)."""
    if a.json_file:
        data = json.loads(_decode(_read_capped(a.json_file)))
        t, title = from_greenhouse(data)
        return t, title, "greenhouse-json"
    if a.html_file:
        return from_page(_decode(_read_capped(a.html_file)))
    if a.gh_jid:
        if not a.board:
            raise Usage("--gh-jid needs --board <board>")
        url = api_url(a.board, a.gh_jid)
    else:
        why = url_problem(a.url or "")
        if why:
            raise Usage("refused %s: %s" % (q(a.url or ""), why))
        u = urllib.parse.urlparse(a.url)
        if re.search(r"(^|\.)linkedin\.com$", u.hostname or "", re.I):
            raise NotAnAd("LinkedIn job pages need a login and are never fetched: paste the ad")
        board, jid, host = greenhouse_ids(a.url)
        board = board or a.board
        if jid and not board:
            raise Usage("this page names Greenhouse job %s but not its board: pass --board <board> "
                        "--gh-jid %s" % (jid, jid))
        url = api_url(board, jid, host) if jid else None
        if url is None:
            return from_page(_decode(_get(a.url)))
    raw = _get(url)
    try:
        data = json.loads(_decode(raw))
    except ValueError:
        raise NotAnAd("%s did not answer with JSON" % q(url))
    t, title = from_greenhouse(data)
    return t, title, "greenhouse-api"


def _alarm(seconds: int):
    """A wall-clock backstop for the CLI (main thread only): _Timeout after `seconds`."""
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        return None

    def ring(_sig, _frm):
        raise _Timeout()
    old = signal.signal(signal.SIGALRM, ring)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    return (old if old is not None else signal.SIG_DFL,)


def _alarm_off(armed) -> None:
    if armed is not None:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, armed[0])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, help="absolute path of <work>/jd.txt")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--url-file", dest="url_file",
                     help="absolute path of a file holding the ad URL (written with the Write tool)")
    src.add_argument("--url")
    src.add_argument("--gh-jid", dest="gh_jid")
    src.add_argument("--json-file", dest="json_file")
    src.add_argument("--html-file", dest="html_file")
    ap.add_argument("--board", help="the Greenhouse board, with --gh-jid or a ?gh_jid= company page URL")
    a = ap.parse_args(argv)
    old = None
    try:
        if not os.path.isabs(a.out):
            raise Usage("--out must be an absolute path")
        if not os.path.isdir(os.path.dirname(a.out)):
            raise Usage("--out: the folder does not exist: %s" % os.path.dirname(a.out))
        for f in (a.json_file, a.html_file, a.url_file):
            if f and not (os.path.isabs(f) and os.path.isfile(f)):
                raise Usage("no such file (absolute path needed): %s" % f)
        if a.url_file:
            a.url = read_url_file(a.url_file)
        old = _alarm(DEADLINE + PARSE_SECONDS)
        text, title, route = acquire(a)
        _alarm_off(old)
        old = None
        if not _looks_like_ad(text):
            raise NotAnAd("only %d characters of text came back (%s): a shell page or no "
                          "description; ask the user to paste the ad" % (len(text), route))
    except Usage as e:
        print("fetchad.py: %s" % e, file=sys.stderr)
        return 2
    except NotAnAd as e:
        print("fetchad.py: not an ad: %s" % e, file=sys.stderr)
        return 3
    except FetchFailed as e:
        print("fetchad.py: fetch failed: %s. Ask the user to paste the ad, or to save the page (or the "
              "Greenhouse API answer) from their browser and re-run with --html-file (or --json-file) "
              "<that file>" % e, file=sys.stderr)
        return 4
    except _Timeout:
        print("fetchad.py: not an ad: reading the page took longer than %d s; ask the user to paste "
              "the ad" % (DEADLINE + PARSE_SECONDS), file=sys.stderr)
        return 3
    except (TypeError, AttributeError, KeyError, RecursionError) as e:
        # An answer of a shape no route expects (untrusted JSON): not an ad, never a traceback.
        print("fetchad.py: not an ad: the answer is not shaped like a job ad (%s: %s); ask the user "
              "to paste the ad" % (type(e).__name__, e), file=sys.stderr)
        return 3
    except (OSError, ValueError) as e:
        print("fetchad.py: %s" % e, file=sys.stderr)
        return 2
    finally:
        _alarm_off(old)
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(json.dumps({"path": a.out, "chars": len(text), "lines": text.count("\n"), "route": route,
                      "title": title}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
