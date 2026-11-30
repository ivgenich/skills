#!/usr/bin/env python3
"""fetchad.py - save a job ad's own text to <work>/jd.txt, verbatim with the HTML stripped.

The ad that every later phase measures against (coverage, ats.py --jd, the map's "verbatim from
the ad" column) must be the employer's words, never a summary of them. A model-written summary
of a 3.7k-character Greenhouse ad once replaced it, and coverage then scored the CV against 976
characters of paraphrase. This script writes the ad's text deterministically.

    python3 fetchad.py --out <abs work/jd.txt> --url <ad URL>
    python3 fetchad.py --out <abs work/jd.txt> --board <board> --gh-jid <id>
    python3 fetchad.py --out <abs work/jd.txt> --json-file <abs Greenhouse job JSON>
    python3 fetchad.py --out <abs work/jd.txt> --html-file <abs saved page> [--source-url <url>]

ROUTES
  Greenhouse      job-boards[.eu].greenhouse.io/<board>/jobs/<id>, boards.greenhouse.io/<board>/
                  jobs/<id>, ...embed/job_app?for=<board>&token=<id>, a boards-api URL, or
                  --board with --gh-jid (a company page's ?gh_jid=<id> names no board: pass
                  --board). Reads boards-api.greenhouse.io/v1/boards/<board>/jobs/<id> and writes
                  its title, company and location lines, its URL, then the `content` HTML as text.
  Greenhouse JSON --json-file: the same API answer saved by hand (curl -sL <api url> -o <file>),
                  for a Python that cannot verify HTTPS certificates.
  Any other URL   the page's schema.org JobPosting (application/ld+json) description when it has
                  one, else the page's visible text. A careers page that is a JavaScript shell has
                  neither: exit 3, and the skill asks the user to paste the ad.
  LinkedIn        never fetched (it needs a login): exit 3.

HTML is stripped to text: block elements end a line, <li> becomes '- ', <br> a line break,
entities decoded in text only (an escaped '&lt;template&gt;' in an ad stays the text
'<template>'), script and style dropped. No word is added, removed or reworded.

EXIT CODES
  0 written: prints {"path", "chars", "lines", "route", "title"}
  2 usage (a relative --out, a missing file, a Greenhouse page with no board)
  3 not an ad: no description, a shell page, too little text, a LinkedIn URL, or an answer whose
    JSON is not shaped like a job (a field of the wrong type): ask the user to paste the ad,
    never reconstruct it
  4 the fetch failed (network, HTTP or certificate error): the message names the API URL to save
    with curl and pass back as --json-file
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

UA = "cv-tailor-fetchad/1.0"
TIMEOUT = 25
MIN_CHARS = 400          # below this the "ad" is a title and a button, not a description
MAX_BYTES = 5 * 1024 * 1024
BLOCK = {"p", "div", "section", "article", "header", "footer", "ul", "ol", "table", "tr", "h1",
         "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "dl", "dt", "dd", "hr", "main",
         "aside", "nav", "form", "fieldset", "figure", "figcaption", "details", "summary"}
SKIP = {"script", "style", "noscript", "template", "svg", "head", "title"}
GH_HOST = re.compile(r"(^|\.)greenhouse\.io$", re.I)


class Usage(Exception):
    pass


class NotAnAd(Exception):
    pass


class FetchFailed(Exception):
    pass


class _Text(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.out: list = []
        self.skip = 0

    def _nl(self):
        self.out.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        elif tag == "br":
            self._nl()
        elif tag == "li":
            self._nl()
            self.out.append("- ")
        elif tag in ("td", "th"):
            self.out.append(" | ")
        elif tag in BLOCK:
            self._nl()

    def handle_startendtag(self, tag, attrs):
        if tag == "br":
            self._nl()

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK:
            self._nl()

    def handle_data(self, data):
        # Source newlines are HTML whitespace, not line breaks: only tags break lines.
        if not self.skip:
            self.out.append(re.sub(r"[ \t\r\n\f\v]+", " ", data))


def html_to_text(fragment: str) -> str:
    """Visible text of an HTML fragment, one block per line, words unchanged."""
    p = _Text()
    p.feed(fragment)
    p.close()
    raw = "".join(p.out).replace("\xa0", " ")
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
    """(board, job id, api host) for a Greenhouse URL; board None when the URL names none."""
    u = urllib.parse.urlparse(url)
    host = (u.hostname or "").lower()
    q = urllib.parse.parse_qs(u.query)
    parts = [p for p in u.path.split("/") if p]
    api = "boards-api.eu.greenhouse.io" if ".eu." in "." + host else "boards-api.greenhouse.io"
    if GH_HOST.search(host):
        if host.startswith("boards-api"):
            # /v1/boards/<board>/jobs/<id>
            if len(parts) >= 5 and parts[1] == "boards" and parts[3] == "jobs":
                return parts[2], parts[4], host
        if "embed" in parts and q.get("for") and q.get("token"):
            return q["for"][0], q["token"][0], api
        if len(parts) >= 3 and parts[1] == "jobs" and parts[2].isdigit():
            return parts[0], parts[2], api
        if q.get("gh_jid"):
            return (parts[0] if parts else None), q["gh_jid"][0], api
        return None, None, api
    if q.get("gh_jid"):
        return None, q["gh_jid"][0], api
    return None, None, None


def api_url(board: str, jid: str, host: str = "boards-api.greenhouse.io") -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", board or "") or not re.fullmatch(r"\d+", jid or ""):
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


_RAW_TAG = re.compile(r"<\s*/?[A-Za-z][^>]*>")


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


def from_page(page: str) -> tuple:
    """(text, title, route) from a careers page: its JobPosting JSON-LD, else its visible text."""
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                         page, re.S | re.I):
        try:
            blob = json.loads(m.group(1).strip())
        except (ValueError, RecursionError):
            continue
        stack = blob if isinstance(blob, list) else [blob]
        while stack:
            o = stack.pop(0)
            if isinstance(o, dict):
                t = o.get("@type")
                if (t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t)) \
                        and isinstance(o.get("description"), str) and o["description"].strip():
                    title = _s(o.get("title"))
                    body = jsonld_description(o["description"])
                    return ((title + "\n\n") if title else "") + body, title, "json-ld"
                stack.extend(v for v in o.values() if isinstance(v, (dict, list)))
            elif isinstance(o, list):
                stack.extend(o)
    tm = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    body = re.search(r"<body\b[^>]*>(.*)</body>", page, re.S | re.I)
    return html_to_text(body.group(1) if body else page), html.unescape(tm.group(1)).strip() if tm else "", "page-text"


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, text/html"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise FetchFailed("HTTP %d from %s" % (e.code, url))
    except (urllib.error.URLError, OSError) as e:
        raise FetchFailed("could not fetch %s (%s)" % (url, getattr(e, "reason", e)))
    if len(data) > MAX_BYTES:
        raise FetchFailed("%s is over 5 MB" % url)
    return data


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _looks_like_ad(text: str) -> bool:
    return len(text) >= MIN_CHARS and len([ln for ln in text.splitlines() if len(ln.split()) >= 4]) >= 4


def acquire(a) -> tuple:
    """(text, title, route)."""
    if a.json_file:
        with open(a.json_file, encoding="utf-8") as fh:
            data = json.load(fh)
        t, title = from_greenhouse(data)
        return t, title, "greenhouse-json"
    if a.html_file:
        with open(a.html_file, "rb") as fh:
            return from_page(_decode(fh.read()))
    if a.gh_jid:
        if not a.board:
            raise Usage("--gh-jid needs --board <board>")
        url = api_url(a.board, a.gh_jid)
    else:
        u = urllib.parse.urlparse(a.url or "")
        if u.scheme not in ("http", "https") or not u.hostname:
            raise Usage("--url takes an http(s) URL")
        if re.search(r"(^|\.)linkedin\.com$", u.hostname, re.I):
            raise NotAnAd("LinkedIn job pages need a login and are never fetched: paste the ad")
        board, jid, host = greenhouse_ids(a.url)
        board = board or a.board
        if jid and not board:
            raise Usage("this page names Greenhouse job %s but not its board: pass --board <board> "
                        "--gh-jid %s" % (jid, jid))
        url = api_url(board, jid, host) if jid else None
        if url is None:
            return from_page(_decode(_get(a.url)))
    try:
        raw = _get(url)
    except FetchFailed as e:
        raise FetchFailed("%s. Save the API answer with: curl -sL '%s' -o <work>/old/greenhouse.json "
                          "and re-run with --json-file <that file>" % (e, url))
    try:
        data = json.loads(_decode(raw))
    except ValueError:
        raise NotAnAd("%s did not answer with JSON" % url)
    t, title = from_greenhouse(data)
    return t, title, "greenhouse-api"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, help="absolute path of <work>/jd.txt")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--url")
    src.add_argument("--gh-jid", dest="gh_jid")
    src.add_argument("--json-file", dest="json_file")
    src.add_argument("--html-file", dest="html_file")
    ap.add_argument("--board", help="the Greenhouse board, with --gh-jid or a ?gh_jid= company page URL")
    a = ap.parse_args(argv)
    try:
        if not os.path.isabs(a.out):
            raise Usage("--out must be an absolute path")
        if not os.path.isdir(os.path.dirname(a.out)):
            raise Usage("--out: the folder does not exist: %s" % os.path.dirname(a.out))
        for f in (a.json_file, a.html_file):
            if f and not (os.path.isabs(f) and os.path.isfile(f)):
                raise Usage("no such file (absolute path needed): %s" % f)
        text, title, route = acquire(a)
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
        print("fetchad.py: fetch failed: %s" % e, file=sys.stderr)
        return 4
    except (TypeError, AttributeError, KeyError, RecursionError) as e:
        # An answer of a shape no route expects (untrusted JSON): not an ad, never a traceback.
        print("fetchad.py: not an ad: the answer is not shaped like a job ad (%s: %s); ask the user "
              "to paste the ad" % (type(e).__name__, e), file=sys.stderr)
        return 3
    except (OSError, ValueError) as e:
        print("fetchad.py: %s" % e, file=sys.stderr)
        return 2
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(json.dumps({"path": a.out, "chars": len(text), "lines": text.count("\n"), "route": route,
                      "title": title}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
