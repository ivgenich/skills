#!/usr/bin/env python3
"""pagecheck.py - refuse a CV page that could run code, or load anything other than its own
local files, when Chrome prints it.

The page is model-written HTML, and part of what the model writes comes from a job ad. A tag the
ad smuggled into a draft would otherwise run inside headless Chrome, or pull a local file into
the PDF the user sends. render.mjs runs this check before it starts Chrome (and refuses to print
on any finding), ship.py runs it as its first step, and Chrome then prints a copy of the page
whose Content-Security-Policy allows no script and no network, with every host name unresolvable.

    python3 pagecheck.py <abs page.html> [--json]

REFUSED
  * a page that is not UTF-8 text, holds a control character other than tab, newline, carriage
    return or form feed, declares a charset other than UTF-8, or is over 5 MB
  * the elements script, iframe, frame, frameset, object, embed, applet, portal, fencedframe,
    base, link, svg and math, anywhere in the file (comments included)
  * a <meta http-equiv> refresh or set-cookie
  * every on...= event-handler attribute
  * a link (a / area href, cite, ping, action, formaction, longdesc) that is not https:, http:,
    mailto:, tel: or a #fragment; javascript: and file: links included
  * a loaded resource (src, srcset, poster, data, background, href on anything but a link, CSS
    url()) that is not a data: image or font, a #fragment, or a relative path inside the page's
    own folder (letters, digits, '_', '-', '.', '/'; no '..', no leading '/' or '.')
  * in a <style> block or a style attribute: @import, expression(), image-set(), src(),
    -moz-binding, behavior, and javascript: (CSS escapes and comments are undone first)

The template's own page (local fonts, a mailto: and an https: profile link) passes.

EXIT CODES
  0 nothing found · 1 refused, one finding per line · 2 usage (a relative or unreadable path)
"""
from __future__ import annotations

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import htmlscan  # noqa: E402

MAX_BYTES = 5 * 1024 * 1024
FORBIDDEN = ("script", "iframe", "frame", "frameset", "object", "embed", "applet", "portal",
             "fencedframe", "base", "link", "svg", "math")
LINK_ATTRS = ("cite", "ping", "action", "formaction", "longdesc")
LOAD_ATTRS = ("src", "srcset", "imagesrcset", "poster", "data", "background", "codebase", "archive",
              "classid", "manifest", "lowsrc", "dynsrc", "xlink:href", "profile", "icon", "usemap")
LINK_SCHEMES = ("https", "http", "mailto", "tel")
CSS_BANNED = ("@import", "expression(", "image-set(", "src(", "-moz-binding", "behavior",
              "behaviour", "javascript:", "vbscript:")

_CTRL = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")
_FORBIDDEN_RAW = re.compile(r"<(%s)(?=[\t\n\f\r />]|\Z)" % "|".join(FORBIDDEN))
_SCHEME = re.compile(r"([a-z][a-z0-9+.\-]*):")
_LOCAL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.\-]*)*(?:#[A-Za-z0-9_\-]*)?")
_DATA = re.compile(r"data:(?:image/(?:png|jpe?g|gif|webp|avif|bmp|svg\+xml)|font/(?:woff2?|ttf|otf|sfnt)"
                   r"|application/(?:font-woff2?|x-font-(?:ttf|woff|otf)|vnd\.ms-fontobject))[;,]", re.I)
_CHARSET = re.compile(r"charset\s*=\s*[\"']?\s*([A-Za-z0-9._:-]+)", re.I)
_CSS_HEX = re.compile(r"\\([0-9a-fA-F]{1,6})[ \t\r\n\f]?")
_CSS_ESC = re.compile(r"\\(.)", re.S)


def _short(v: str) -> str:
    v = v if len(v) <= 80 else v[:77] + "..."
    return json.dumps(v)


def _url(v: str) -> str:
    """A URL attribute as a browser reads it: leading and trailing spaces and C0 controls cut,
    every tab, newline and carriage return removed."""
    return re.sub(r"[\t\n\r]", "", v).strip("\x00\x01\x02\x03\x04\x05\x06\x07\x08\x0b\x0c\x0e\x0f"
                                              "\x10\x11\x12\x13\x14\x15\x16\x17\x18\x19\x1a\x1b"
                                              "\x1c\x1d\x1e\x1f \t\n\r\f")


def link_ok(v: str) -> bool:
    u = _url(v)
    if not u or u.startswith("#"):
        return True
    m = _SCHEME.match(u.lower())
    return bool(m) and m.group(1) in LINK_SCHEMES


def load_ok(v: str) -> bool:
    u = _url(v)
    if not u or u.startswith("#"):
        return True
    return bool(_DATA.match(u) or _LOCAL.fullmatch(u))


def _srcset_ok(v: str) -> bool:
    if "data:" in v.lower():
        return False            # a data: URI holds commas; srcset never needs one on a CV
    return all(load_ok(c.split()[0]) for c in v.split(",") if c.strip())


def _css_decode(css: str) -> str:
    """CSS comments removed (linear scan), then escapes decoded: '\\75 rl(' reads 'url('."""
    out, i = [], 0
    while True:
        j = css.find("/*", i)
        if j < 0:
            out.append(css[i:])
            break
        out.append(css[i:j])
        k = css.find("*/", j + 2)
        if k < 0:
            break
        out.append(" ")
        i = k + 2
    css = "".join(out)

    def hexchr(m):
        cp = int(m.group(1), 16)
        return chr(cp) if 0 < cp <= 0x10FFFF and not 0xD800 <= cp <= 0xDFFF else "�"
    return _CSS_ESC.sub(r"\1", _CSS_HEX.sub(hexchr, css))


def css_problems(css: str, where: str) -> list:
    css = _css_decode(css)
    low = htmlscan.ascii_lower(css)
    probs = ["%s holds %s" % (where, b) for b in CSS_BANNED if b in low]
    f = htmlscan._Finder(css)          # every search starts further on: linear, never rescans
    i = 0
    while True:
        j = low.find("url(", i)
        if j < 0:
            break
        k = j + 4
        while k < len(css) and css[k] in " \t\r\n\f":
            k += 1
        if k < len(css) and css[k] in "\"'":
            e = f.find(css[k], k + 1)
            val = css[k + 1:e] if e >= 0 else css[k + 1:]
        else:
            e = f.find(")", k)
            val = (css[k:e] if e >= 0 else css[k:]).strip()
        if not load_ok(val):
            probs.append("%s loads url(%s): only a data: image or font, or a relative path inside "
                         "the page's folder, may load" % (where, _short(val)))
        if e < 0:
            break                    # the argument runs to the end: nothing after it is CSS
        i = e + 1                    # search on after this argument, never inside it again
    return probs


def check_text(page: str) -> list:
    """Every finding for one page's text, in source order; [] when it may be printed."""
    probs = []
    m = _CTRL.search(page)
    if m:
        probs.append("the page holds the control character U+%04X; a CV page is plain text"
                     % ord(m.group(0)))
    low = htmlscan.ascii_lower(page)
    for name in sorted({m.group(1) for m in _FORBIDDEN_RAW.finditer(low)}):
        probs.append("<%s> appears in the page (comments included); a printed CV never needs it" % name)
    for tok in htmlscan.tokens(page):
        if tok[0] == "raw" and tok[1] == "style":
            probs += css_problems(tok[2], "a <style> block")
        if tok[0] != "start":
            continue
        _, tag, attrs, _sc = tok
        for name, value in attrs:
            where = "<%s %s=%s>" % (tag, name, _short(value))
            if name.startswith("on"):
                probs.append("%s: event-handler attributes are refused" % where)
            elif name == "style":
                probs += css_problems(value, "the style attribute on <%s>" % tag)
            elif name == "href" and tag in ("a", "area"):
                if not link_ok(value):
                    probs.append("%s: a link is https:, http:, mailto:, tel: or #fragment" % where)
            elif name in LINK_ATTRS:
                if not link_ok(value):
                    probs.append("%s: only https:, http:, mailto:, tel: or #fragment" % where)
            elif name in ("srcset", "imagesrcset"):
                if not _srcset_ok(value):
                    probs.append("%s: only relative paths inside the page's folder" % where)
            elif name in LOAD_ATTRS or name == "href" or name.endswith(":href"):
                if not load_ok(value):
                    probs.append("%s loads something other than a data: image or font or a "
                                 "relative path inside the page's folder" % where)
            elif name == "srcdoc":
                probs.append("%s: srcdoc is refused" % where)
        if tag == "meta":
            a = {k: v for k, v in reversed(attrs)}
            equiv = a.get("http-equiv", "").strip().lower()
            if equiv in ("refresh", "set-cookie"):
                probs.append("<meta http-equiv=%s> is refused" % _short(equiv))
            cs = a.get("charset")
            if cs is None and equiv == "content-type":
                m = _CHARSET.search(a.get("content", ""))
                cs = m.group(1) if m else None
            if cs is not None and cs.strip().lower() not in ("utf-8", "utf8"):
                probs.append("<meta> declares the charset %s; the page must be UTF-8" % _short(cs))
    return probs


def check_file(path: str) -> list:
    """Findings for the page at path. Raises OSError when it cannot be read."""
    with open(path, "rb") as fh:
        data = fh.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return ["the page is over 5 MB"]
    try:
        page = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        return ["the page is not UTF-8 text (%s)" % e.reason]
    return check_text(page)


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    if len(args) != 1 or args[0].startswith("-"):
        print("usage: pagecheck.py <abs page.html> [--json]", file=sys.stderr)
        return 2
    path = args[0]
    if not os.path.isabs(path):
        print("pagecheck.py: the page must be an absolute path: %s" % path, file=sys.stderr)
        return 2
    try:
        probs = check_file(path)
    except OSError as e:
        print("pagecheck.py: cannot read %s: %s" % (path, e.strerror or e), file=sys.stderr)
        return 2
    if as_json:
        print(json.dumps({"page": path, "ok": not probs, "problems": probs}, indent=1))
    elif probs:
        print("pagecheck REFUSED %s: Chrome will not print this page" % os.path.basename(path))
        for p in probs:
            print("  - " + p)
        print("  Remove these from the page (the template needs none of them) and render again.")
    else:
        print("pagecheck ok: no script, no event handler, nothing loaded from outside the page's folder")
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
