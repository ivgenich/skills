"""htmlscan - a linear-time HTML tokenizer for the cv-tailor scripts (standard library only).

Not a CLI. fetchad.py reads untrusted careers pages with it and pagecheck.py reads the CV page
with it before Chrome prints that page.

Why not html.parser: it rescans an unterminated tag from every '<' that follows ('<a b=' repeated
8,000 times, 40 KB, takes about 10 s on Python 3.10 and grows with the square of the length), so
one hostile page could pin the CPU; and on Python 3.9 and 3.10 it ends comments and <![CDATA[
sections where a browser does not, so markup a browser renders could hide from a check. This
tokenizer looks at every character a bounded number of times, and follows the HTML standard's
rules for the things that decide where markup starts and ends:

  * a comment is '<!--' up to the first '-->' or '--!>'; '<!-->' and '<!--->' are empty comments
  * '<!...>', '<?...>' and '</' followed by a non-letter are bogus comments up to the next '>'
    (so '<![CDATA[ ... ]]>' ends at its first '>', as in a browser)
  * a start or end tag runs to the first '>' outside a quoted attribute value; a tag name starts
    with an ASCII letter, and only ASCII whitespace separates names and attributes
  * script, style, xmp, iframe, noembed, noframes (raw text) and title, textarea (escapable raw
    text) run to the first '</name' followed by whitespace, '/' or '>'; plaintext runs to the end
  * a tag, comment or raw-text element that never ends drops the rest of the input, as a
    browser does (it never becomes text, and nothing after it is read as markup)

tokens(html, max_tokens) yields
  ("text", raw)                         text between markup; entities NOT decoded
  ("start", name, attrs, self_closing)  name lower-cased; attrs [(name lower-cased, value with
                                        entities decoded)] in source order, duplicates kept
  ("raw", name, content)                a raw-text element's content, between its start and end
                                        tokens; entities NOT decoded
  ("end", name)
  ("comment", text) and ("decl", text)
and stops after max_tokens tokens.
"""
from __future__ import annotations

import html as _html
import re

MAX_TOKENS = 2_000_000
RAW = frozenset({"script", "style", "xmp", "iframe", "noembed", "noframes", "title", "textarea"})
RCDATA = frozenset({"title", "textarea"})       # raw text whose character references are decoded
_LOWER = {c: c + 32 for c in range(65, 91)}

_NAME = re.compile(r"[^\t\n\f\r />]*")
_SEP = re.compile(r"[\t\n\f\r /]*")
_ANAME = re.compile(r"[^\t\n\f\r />][^\t\n\f\r />=]*")
_EQ = re.compile(r"[\t\n\f\r ]*=[\t\n\f\r ]*")
_UNQUOTED = re.compile(r"[^\t\n\f\r >]*")


def ascii_lower(s: str) -> str:
    """s with A-Z lower-cased and every other character kept, so offsets stay the same
    (str.lower() can change the length: 'I with a dot' lower-cases to two characters)."""
    return s.lower() if s.isascii() else s.translate(_LOWER)


class _Finder:
    """str.find for starts that never move backwards: each needle's last answer is reused while
    it still lies ahead, so a needle that is not there is searched for once, not once per call."""

    def __init__(self, s: str):
        self.s = s
        self.memo: dict = {}

    def find(self, sub: str, start: int) -> int:
        hit = self.memo.get(sub)
        if hit is not None and (hit == -1 or hit >= start):
            return hit
        hit = self.s.find(sub, start)
        self.memo[sub] = hit
        return hit


def _tag(s: str, f: _Finder, i: int, n: int):
    """The tag whose name starts at s[i]: (name, attrs, self_closing, index after '>'), or None
    when the input ends inside it."""
    m = _NAME.match(s, i)
    name = ascii_lower(m.group(0))
    k = m.end()
    attrs = []
    while True:
        m = _SEP.match(s, k)
        k = m.end()
        if k >= n:
            return None
        if s[k] == ">":
            return name, attrs, m.group(0).endswith("/"), k + 1
        m = _ANAME.match(s, k)
        aname = ascii_lower(m.group(0))
        k = m.end()
        value = ""
        m = _EQ.match(s, k)
        if m:
            k = m.end()
            if k >= n:
                return None
            q = s[k]
            if q in "\"'":
                e = f.find(q, k + 1)
                if e < 0:
                    return None
                value = s[k + 1:e]
                k = e + 1
            else:
                m = _UNQUOTED.match(s, k)
                value = m.group(0)
                k = m.end()
        attrs.append((aname, _html.unescape(value) if "&" in value else value))


def _letter(c: str) -> bool:
    return c.isascii() and c.isalpha()


def tokens(s: str, max_tokens: int = MAX_TOKENS):
    n = len(s)
    low = ascii_lower(s)
    f, fl = _Finder(s), _Finder(low)
    i = count = 0
    while i < n:
        count += 1
        if count > max_tokens:
            return
        lt = s.find("<", i)
        if lt < 0:
            yield ("text", s[i:])
            return
        if lt > i:
            yield ("text", s[i:lt])
        i = lt
        c = s[i + 1:i + 2]
        if s.startswith("<!--", i):
            j = i + 4
            if s.startswith(">", j) or s.startswith("->", j):
                yield ("comment", "")
                i = j + (1 if s[j] == ">" else 2)
                continue
            e1, e2 = f.find("-->", j), f.find("--!>", j)
            ends = [e for e in (e1, e2) if e >= 0]
            if not ends:
                yield ("comment", s[j:])
                return
            e = min(ends)
            yield ("comment", s[j:e])
            i = e + (3 if e == e1 else 4)
            continue
        if c in ("!", "?") or (c == "/" and not _letter(s[i + 2:i + 3]) and s[i + 2:i + 3] not in (">", "")):
            j = f.find(">", i + 2)
            if j < 0:
                yield ("decl", s[i + 2:])
                return
            yield ("decl", s[i + 2:j])
            i = j + 1
            continue
        if c == "/" and s[i + 2:i + 3] == ">":
            i += 3                                   # '</>' is dropped
            continue
        if c == "/":
            t = _tag(s, f, i + 2, n) if _letter(s[i + 2:i + 3]) else None
            if t is None:
                if i + 2 >= n:
                    yield ("text", s[i:])
                return
            yield ("end", t[0])
            i = t[3]
            continue
        if not _letter(c):
            yield ("text", "<")
            i += 1
            continue
        t = _tag(s, f, i + 1, n)
        if t is None:
            return
        name, attrs, closing, i = t
        yield ("start", name, attrs, closing)
        if name == "plaintext":
            yield ("raw", name, s[i:])
            return
        if name in RAW:
            needle = "</" + name
            j = i
            while True:
                e = fl.find(needle, j)
                if e < 0:
                    yield ("raw", name, s[i:])
                    return
                after = low[e + len(needle):e + len(needle) + 1]
                if after in ("", ">", "/") or after in "\t\n\f\r ":
                    break
                j = e + 1
                fl.memo.pop(needle, None)            # the next search starts past this one
            yield ("raw", name, s[i:e])
            t = _tag(s, f, e + 2, n)
            if t is None:
                return
            yield ("end", name)
            i = t[3]
