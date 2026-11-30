"""cvlib - shared measurement primitives for the cv-tailor scripts.

Not a CLI. gate.py, ats.py, singleton.py and coverage.py each insert this file's directory on
sys.path and import it, so every script measures the same way and a bug gets fixed once.

Four of the measurement bugs this module exists to make impossible, each of which silently
produced a PASSING wrong answer on a real run:

  1. ``s.count("<strong>")`` on raw HTML counts the literal string ``<strong>`` written inside
     an HTML comment. ``nocomment()`` is applied before every count; nothing here reads ``raw``.
  2. The summary/bullet overlap denominator is the BULLET's content-word set, not the summary's.
     Using the summary roughly halves every reading. ``overlap_pct()`` takes (summary, unit) in
     that order and divides by the unit.
  3. A semicolon test written ``\\w;`` misses the match, because stripping tags turns
     ``CI/CD</span>;`` into ``CI/CD ;``. ``TWO_CLAUSE`` carries the ``\\s*``.
  4. Chrome given a relative path emits a silent near-empty PDF. That one lives in render.mjs.

Plus the substring class: ``RAG`` inside "coverage", ``dash`` inside "dashboards", ``RDS`` inside
"standards", ``Mongo`` inside "Mongolia", ``ecs`` inside "ExecStart" and "specs" - against
``1:1`` needing to match "1:1s" and ``benchmark`` needing to match "benchmarks". One matcher,
``term_regex()``, handles both directions, and gate.py --self-test is its positive control.
"""

from __future__ import annotations

import html as _html
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cvconfig  # noqa: E402

# <strong class="x">, <STRONG> and <strong > must all count. A literal src.count("<strong>")
# reports zero for every one of them, which silently turns R3 (bold in the summary) green.
# <b> counts too: swapping one tag for the other once kept six bold runs in a summary with R3
# at 0. The \b keeps <br>, <body> and <blockquote> out.
STRONG_OPEN = re.compile(r"<(?:strong|b)\b", re.I)
STRONG_CLOSE = re.compile(r"</(?:strong|b)\s*>", re.I)


class LedgerError(Exception):
    """The ledger cannot be read the way the gate needs it. Callers exit 2; never a SKIP."""


class LedgerSectionMissing(LedgerError):
    """The ledger's prohibitions section could not be located by heading."""


class LedgerNotFound(LedgerError):
    """No ledger file at the resolved path."""


# path -> (first_line, last_line) actually parsed as bans, so the gate can print its provenance
# instead of asserting it.
_BANS_PARSED_FROM: dict = {}
# path -> one record per ### family of the prohibitions section: how many entries it yielded
# and whether it carries the prose-only marker. --self-test fails a family that went silent.
_BAN_FAMILIES: dict = {}

# The built-in blocks a scoped ban can name in the ledger's Scope column. Any other Scope token
# names an employer: it must match one of §2's ### role headings, and it is scanned in the role
# block whose org name carries it, wherever that role sits on the page. Keying it to the role
# dated Present instead would move an employer's bans onto the next employer's bullets.
SCOPES = ("page", "project", "current")
# The one Scope that is not a block: 'except-entry:<token>' scans the whole page with every
# project entry whose name carries the token cut out (Source.page_without), so a term can be
# permitted on one entry and banned everywhere else. When no entry carries the token, the whole
# page is scanned: a typo in the token over-reports, it never goes silent.
EXCEPT_ENTRY = "except-entry:"

# What L2 and L3 read as AI vocabulary: generic terms of the field, never anyone's history. Each
# matches with the ban matcher's case rule (a short capitalised term is case-exact, so "AI" and
# "RAG" never fire on "ai" or "rag"), its plural ("agents", "evals", "LLMs") and '-' == ' '
# ("tool calling"). A word inside a longer word never matches: "evaluated" is not "eval",
# "agentic" is listed on its own, "promptly" is not "prompt".
AI_VOCAB = (
    "AI", "LLM", "agent", "agentic", "Claude", "Claude Code", "OpenAI", "Anthropic", "MCP",
    "Model Context Protocol", "eval", "LangChain", "LangGraph", "prompt", "embedding", "RAG",
    "tool-calling", "language model", "GPT", "Codex", "Copilot", "machine learning",
)

HERE = os.path.dirname(os.path.abspath(__file__))
RENDER = os.path.join(HERE, "render.mjs")

# ---------------------------------------------------------------------------
# Scratch
# ---------------------------------------------------------------------------


def scratch_dir() -> str:
    """$CV_TAILOR_SCRATCH, else $TMPDIR/cv-tailor. It holds the CV's extracted text, so a
    folder this creates is private (0700); a folder that already exists is left as it is."""
    d = os.environ.get("CV_TAILOR_SCRATCH") or os.path.join(
        os.environ.get("TMPDIR") or tempfile.gettempdir(), "cv-tailor"
    )
    if not os.path.isdir(d):
        os.makedirs(d, mode=0o700, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    return d


def usage_exit(msg: str):
    """A usage error exits 2, the code every script's epilog documents. sys.exit(<str>) exits
    1, which a caller cannot tell apart from a FAIL verdict."""
    print(msg, file=sys.stderr)
    sys.exit(2)


def require_abs(path: str, what: str) -> str:
    if not os.path.isabs(path):
        usage_exit(
            f"error: {what} must be an ABSOLUTE path, got {path!r}\n"
            f"       relative paths are how the silent 116-character PDF happens.\n"
            f"       try: {os.path.abspath(path)}"
        )
    if not os.path.exists(path):
        usage_exit(f"error: no such file: {path}")
    return path


# ---------------------------------------------------------------------------
# Text normalisation
# ---------------------------------------------------------------------------

_COMMENT = re.compile(r"<!--.*?-->", re.S)
_TAG = re.compile(r"<[^>]+>")


def nocomment(src: str) -> str:
    """Strip HTML comments. Call this before counting ANYTHING in a source file."""
    return _COMMENT.sub("", src)


def strip_tags(fragment: str) -> str:
    """Tags out, entities decoded. A tag becomes a SPACE, never nothing.

    Replacing a tag with nothing welds ``</div><div>`` neighbours into one token, which is how
    a skills row reads as a single word. The space costs one thing: ``(<span>self-review`` comes
    out as ``( self-review``, so a bullet's word count includes the bare paren. Every recorded
    calibration number in the playbook was measured this way; keep it.
    """
    return _html.unescape(_TAG.sub(" ", fragment))


def fold(text: str) -> str:
    """Collapse every whitespace run to one space. A phrase can be absent from the raw text
    and present here - which is exactly how a line-break split hides from a naive check."""
    return re.sub(r"\s+", " ", text).strip()


def words(text: str) -> list[str]:
    return fold(text).split()


# A period that ends an abbreviation, not a sentence: "B.Sc.", "e.g.", "i.e.", a single initial.
# "Node.js." still ends one (a segment of four letters is a name, not an abbreviation).
_ABBREV = re.compile(r"(?:[A-Za-z]{1,3}\.){2,}|[A-Z]\.")
# The lowercase abbreviations a summary uses mid-sentence, which the pattern above cannot read
# ('vs.' and 'etc.' are one segment). "(e.g. Claude Code agents)" and "vs." once ended
# summary sentence 1, so L2 failed a correct summary.
_ABBREV_WORDS = {"e.g.", "i.e.", "vs.", "etc.", "approx.", "incl."}


def sentences(text: str) -> list[str]:
    """Prose split into sentences at '.', '!' or '?' followed by whitespace and a capital or a
    digit. A period closing an abbreviation (B.Sc., e.g., a single initial, or one of the
    lowercase _ABBREV_WORDS) never ends one, also when the abbreviation opens a bracket or a
    quote: '(e.g. Claude Code agents)' stays inside its sentence."""
    text = fold(text)
    out, start = [], 0
    for m in re.finditer(r"[.!?](?=\s+[A-Z0-9])", text):
        word = text[start:m.end()].split()[-1] if text[start:m.end()].split() else ""
        word = word.lstrip("([{\"'“‘")
        if m.group(0) == "." and (_ABBREV.fullmatch(word) or word in _ABBREV_WORDS):
            continue
        out.append(text[start:m.end()].strip())
        start = m.end()
    tail = text[start:].strip()
    if tail:
        out.append(tail)
    return out


def ai_terms(text: str) -> list[str]:
    """The AI_VOCAB terms a text carries, in vocabulary order (L2, L3)."""
    return [t for t in AI_VOCAB
            if term_regex(t, ban_flags(t), hyphen_space=True).search(text)]


def entry_key(name: str) -> str:
    """A project-entry name folded for the except-entry scope: case, hyphens, spaces and
    underscores out, so 'shelf-scout' and 'Shelf Scout' are one key."""
    return re.sub(r"[\s\-‐‑‒–—_]+", "", name.lower())


TOKEN = re.compile(r"[a-z0-9][a-z0-9\-/.+#']*")

STOPWORDS = {
    "about", "across", "after", "also", "among", "another", "around", "because", "been", "before",
    "being", "below", "between", "both", "could", "does", "done", "down", "during", "each",
    "either", "else", "even", "ever", "every", "from", "further", "have", "having", "here", "hers",
    "him", "his", "how", "however", "into", "its", "itself", "just", "like", "made", "make",
    "many", "more", "most", "much", "must", "near", "need", "neither", "nor", "not", "now", "off",
    "once", "only", "onto", "other", "others", "our", "ours", "out", "over", "own", "per",
    "rather", "same", "shall", "should", "since", "some", "such", "than", "that", "their",
    "theirs", "them", "then", "there", "these", "they", "this", "those", "through", "thus", "too",
    "under", "until", "upon", "very", "was", "well", "were", "what", "when", "where", "whether",
    "which", "while", "who", "whom", "whose", "why", "will", "with", "within", "without",
    "would", "you", "your", "yours",
    # Function words of three characters or fewer. Kept separate because content_words() already
    # drops anything under CONTENT_MINLEN, so adding these cannot move a calibrated overlap
    # reading - they matter only to the token diff in singleton.py, where "has" and "are" are
    # noise. Do NOT add a 4+ letter word here without re-checking the overlap calibration.
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "did", "do", "for", "get",
    "got", "had", "has", "if", "in", "is", "it", "may", "no", "of", "on", "one", "or", "so",
    "the", "to", "use", "via", "was", "yet",
}

CONTENT_MINLEN = 4
"""Content words are tokens of 4+ characters, minus stopwords.

Calibrated, not chosen: this is the definition that reproduces the playbook's own recorded
overlap readings for the untailored master (26%) and for one tailored file (33%). Lowering it to
3 reads those two files at 30% and 37%. The cost is that 2-3 character tokens - an acronym, a
version number - are not content words for overlap purposes.
"""


def content_words(text: str, minlen: int = CONTENT_MINLEN) -> set[str]:
    """TOKEN keeps an internal '.' (Node.js, B.Sc), so a sentence-final period has to come off
    here: 'worldwide.' never matched 'worldwide', and R6 and E1 under-read every restatement
    that ended a sentence."""
    out = set()
    for w in TOKEN.findall(text.lower()):
        w = w.rstrip(".,;:'")
        if len(w) >= minlen and w not in STOPWORDS:
            out.add(w)
    return out


def overlap_pct(summary_text: str, unit_text: str) -> float:
    """Content-word overlap, as a percentage of the UNIT's content words.

    Argument order is load-bearing. The denominator is the unit being compared against - one
    bullet, or one prior-role paragraph - never the summary. Dividing by the summary roughly
    halves every reading and turns a failing document into a passing one.
    """
    unit = content_words(unit_text)
    if not unit:
        return 0.0
    return 100.0 * len(content_words(summary_text) & unit) / len(unit)


# ---------------------------------------------------------------------------
# Boundary-safe term matching
# ---------------------------------------------------------------------------

_PLURAL_TAIL = r"(?:['’]s|s|es)?"


def term_regex(term: str, flags: int = re.I, *, singular: bool = False,
               hyphen_space: bool = False) -> re.Pattern:
    """A word-boundary-safe pattern for one literal term.

    ``\\b`` is not enough and ``in`` is a disaster. Both directions have cost a run:

      false positive   RAG in "coverage", dash in "dashboards", RDS in "standards",
                       Mongo in "Mongolia", ecs in "ExecStart" and "specs"
      false negative   1:1 not matching "1:1s", benchmark not matching "benchmarks"

    So: lookarounds on word characters rather than ``\\b`` (which does nothing useful next to
    ``/``, ``#``, ``+`` or ``:``), an optional plural/possessive tail, and internal whitespace
    that matches a newline so a line-broken phrase still matches the folded text.

    ``...`` inside a term becomes a bounded wildcard, because several prohibitions are recorded
    that way (``"Drafted the ... playbook"``).

    Two options exist for the ban scan only (``ban_regex``), off by default so every other
    caller measures exactly as before:
      singular      the last word also matches its singular, so a ban written in the plural
                    catches "a patent" and "vector database" (F3-02: 26 of 26 plural bans
                    passed their own singular).
      hyphen_space  '-' and ' ' inside the term are one class: "fine tuning" is "fine-tuning".
    """
    t = term.strip()
    raw = re.split(r"\s*\.\.\.\s*|\s*…\s*", t)
    parts = [re.escape(p) for p in raw]
    if singular and raw[-1]:
        m = re.search(r"(?:(?<=\s)|(?<=-)|^)([A-Za-z]+)$", raw[-1])
        alt = _both_numbers(m.group(1)) if m else None
        if alt:
            parts[-1] = re.escape(raw[-1][:m.start(1)]) + alt
    body = r".{0,40}?".join(parts)
    body = re.sub(r"(?:\\[ ]|\s)+", r"\\s+", body)
    if hyphen_space:
        body = re.sub(r"(?:\\-|\\s\+)+", lambda _m: r"[-\s]+", body)
    return re.compile(rf"(?<!\w){body}{_PLURAL_TAIL}(?!\w)", flags)


def _both_numbers(word: str) -> str | None:
    """A pattern matching one plural word AND its singular, or None when it is not a plural.

    Only a regular plural of four or more letters qualifies, and never an all-caps token: 'RDS'
    and 'SDKs' are names, and 'status', 'analysis', 'access' only look plural. A '-ses' word is
    ambiguous ('processes' is process+es, 'databases' is database+s), so both stems are kept.
    """
    if not re.fullmatch(r"[A-Za-z]{4,}", word) or word.isupper():
        return None
    low = word.lower()
    if not low.endswith("s") or low.endswith(("ss", "us", "is", "os")):
        return None
    if low.endswith("ies"):
        stems = [word[:-3] + "y", word[:-1]]
    elif re.search(r"(?:s|x|z|ch|sh)es$", low):
        stems = [word[:-2], word[:-1]]
    else:
        stems = [word[:-1]]
    forms = sorted({word, *stems}, key=len, reverse=True)
    return "(?:" + "|".join(re.escape(f) for f in forms) + ")"


def term_hits(text: str, term: str, flags: int = re.I) -> list[str]:
    return term_regex(term, flags).findall(text)


def term_count(text: str, term: str, flags: int = re.I) -> int:
    return len(term_regex(term, flags).findall(text))


def stem(token: str) -> str:
    """Conservative singular stem. A naive loss check reported "sdk" missing from a page that
    carried "SDK's" and "SDKs"; this is the fix."""
    t = token.lower().strip(".,;:!?()[]{}\"'’")
    t = re.sub(r"['’]s$", "", t)
    if len(t) > 4 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) > 4 and t.endswith("sses"):
        return t[:-2]
    if len(t) > 3 and t.endswith("s") and not t.endswith(("ss", "us", "is", "os", "'s")):
        return t[:-1]
    return t


# ---------------------------------------------------------------------------
# Source parsing
# ---------------------------------------------------------------------------

TWO_CLAUSE = re.compile(r"\w\s*;")
"""The prior-role template test. The ``\\s*`` is the whole point: tag-stripping turns
``CI/CD</span>;`` into ``CI/CD ;``, and ``\\w;`` then misses it. On the untailored master the
naive form reads 2 where the truth is 3."""

HEADLINE_SEP = re.compile(r"\s*\|\s*|\s[-/·•–—]\s")

# Past tenses and participles suffix-stripping cannot reach. Only verbs a CV opens with.
_ODD_FORMS = {
    "built": "build", "rebuilt": "rebuild", "led": "lead", "co-led": "co-lead", "ran": "run",
    "made": "make", "wrote": "write", "written": "write", "rewrote": "rewrite",
    "drove": "drive", "driven": "drive", "grew": "grow", "grown": "grow", "took": "take",
    "taken": "take", "gave": "give", "given": "give", "brought": "bring", "began": "begin",
    "begun": "begin", "kept": "keep", "held": "hold", "found": "find", "sent": "send",
    "spent": "spend", "won": "win", "chose": "choose", "chosen": "choose", "taught": "teach",
    "thought": "think", "sold": "sell", "told": "tell", "understood": "understand",
    "oversaw": "oversee", "overseen": "oversee", "undertook": "undertake", "met": "meet",
    "paid": "pay", "laid": "lay", "stood": "stand", "fed": "feed", "fought": "fight",
    "dealt": "deal", "meant": "mean", "broke": "break", "broken": "break", "drew": "draw",
    "drawn": "draw", "knew": "know", "known": "know", "saw": "see", "seen": "see",
    "did": "do", "done": "do", "doing": "do", "went": "go", "gone": "go", "got": "get",
    "became": "become", "came": "come", "spun": "spin", "shot": "shoot", "struck": "strike",
}


def lemma(word: str) -> str:
    """A comparison key for an opening verb: 'Built', 'Build', 'Builds' and 'Building' all
    give one key, and so do 'Analyze', 'Analyzed' and 'Analyzing'.

    It is a key, not a dictionary form. After the odd-forms table and the suffix strip, a final
    'e' is dropped and a doubled final consonant undoubled on EVERY word, suffixed or not, so
    the two halves always meet: make/making -> 'mak', run/running -> 'run', roll/rolled -> 'rol'.
    """
    w = word.lower().strip(".,;:!?'\"()[]")
    w = re.sub(r"['’]s$", "", w)
    if "-" in w:
        head, _, last = w.rpartition("-")
        return f"{head}-{lemma(last)}" if last else w
    if w in _ODD_FORMS:
        w = _ODD_FORMS[w]
    elif len(w) > 4 and w.endswith(("ies", "ied")):
        w = w[:-3] + "y"
    elif len(w) > 5 and w.endswith("ing"):
        w = w[:-3]
    elif len(w) >= 4 and w.endswith("ed") and not w.endswith("eed"):
        w = w[:-2]
    elif len(w) > 4 and re.search(r"(?:ss|x|z|ch|sh)es$", w):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    if len(w) >= 3 and w.endswith("e"):
        w = w[:-1]
    if len(w) > 3 and re.search(r"([b-df-hj-np-tv-z])\1$", w):
        w = w[:-1]
    return w


_H2 = re.compile(r"<h2[^>]*>(.*?)</h2>", re.S)
_PRIOR = r'<div class="prior"[^>]*>(.*?)</div>'
_PDESC = r'<div class="pdesc"[^>]*>(.*?)</div>'


def h2_sections(html: str) -> list[tuple[str, int, int, int]]:
    """(heading text, heading start, body start, body end) per <h2>, in page order. A body runs
    from the end of its heading to the next <h2>, or to the end of the html."""
    heads = list(_H2.finditer(html))
    return [(fold(strip_tags(m.group(1))), m.start(), m.end(),
             heads[k + 1].start() if k + 1 < len(heads) else len(html))
            for k, m in enumerate(heads)]


def is_experience(head: str) -> bool:
    return bool(re.search(r"experience", head, re.I))


def is_project(head: str) -> bool:
    """A project section's heading: it carries 'project' and not 'experience'."""
    return bool(re.search(r"project", head, re.I)) and not is_experience(head)


class Entry(tuple):
    """One project entry: (name, html, text), plus its start and end offsets in the html it was
    cut from. An entry runs from its div.prior to the next div.prior or the section's end."""

    __slots__ = ()

    def __new__(cls, name: str, html: str, text: str, start: int, end: int):
        return super().__new__(cls, (name, html, text, start, end))

    name = property(lambda self: self[0])
    html = property(lambda self: self[1])
    text = property(lambda self: self[2])
    start = property(lambda self: self[3])
    end = property(lambda self: self[4])

    @property
    def title(self) -> str:
        """The entry's div.prior line as text: its name, its label (span.t) and any year."""
        m = re.match(_PRIOR, self.html, re.S)
        return fold(strip_tags(m.group(1))) if m else ""


def project_entries(section_html: str, offset: int = 0) -> list[Entry]:
    """The entries of one project section: each div.prior and everything after it up to the
    next div.prior or the end of the section. ``offset`` is where the section starts in the
    page, so each entry's start/end index the page."""
    starts = [m.start() for m in re.finditer(r'<div class="prior"', section_html)]
    out = []
    for k, a in enumerate(starts):
        b = starts[k + 1] if k + 1 < len(starts) else len(section_html)
        frag = section_html[a:b]
        head = re.match(_PRIOR, frag, re.S)
        nm = re.search(r'<span class="name"[^>]*>(.*?)</span>', head.group(1) if head else "",
                       re.S)
        out.append(Entry(fold(strip_tags(nm.group(1))) if nm else "", frag,
                         fold(strip_tags(frag)), offset + a, offset + b))
    return out


class Blocks(dict):
    """Source.blocks(): the block texts a Scope names, by key, plus page_without() for the
    except-entry scope, whose token comes from the ledger and so cannot be a fixed key. A plain
    dict works too (the probes build one): its except-entry text is its whole "page"."""

    def __init__(self, data: dict, without=None):
        super().__init__(data)
        self._without = without

    def page_without(self, token: str) -> str:
        return self._without(token) if self._without else self.get("page", "")


class Source:
    """One parsed CV source page. Every field is derived from the comment-stripped HTML."""

    def __init__(self, path: str):
        self.path = path
        self.raw = open(path, encoding="utf-8").read()
        self.src = nocomment(self.raw)

        self.headline_html = self._one(r'<div class="headline"[^>]*>(.*?)</div>')
        self.summary_html = self._one(r'<p class="summary"[^>]*>(.*?)</p>')
        # The current role is the one whose dates read "Present", and its bullets are every <ul>
        # in that block, not only the first <ul> in the file: a second list under the same role
        # was invisible to every bullet rule (F3-10). A page with no such role (the self-test
        # stub) falls back to the first <ul>, which is what every rule read before.
        self._role = self._current_role()
        if self._role and re.search(r"<ul\b", self.src[self._role[1]:self._role[2]], re.I):
            uls = re.findall(r"<ul[^>]*>(.*?)</ul>", self.src[self._role[1]:self._role[2]], re.S)
        else:
            uls = [self._one(r"<ul[^>]*>(.*?)</ul>")]
        self.bullets_html = [li for ul in uls for li in re.findall(r"<li[^>]*>(.*?)</li>", ul, re.S)]

        self.headline = fold(strip_tags(self.headline_html))
        self.summary = fold(strip_tags(self.summary_html))
        self.bullets = [fold(strip_tags(b)) for b in self.bullets_html]

        self.h2 = [fold(strip_tags(h)) for h in re.findall(r"<h2[^>]*>(.*?)</h2>", self.src, re.S)]
        self.sections = h2_sections(self.src)

        # Prior-role paragraphs. The population for the template rule is the EXPERIENCE sections
        # only: a personal-project block rendered with the same classes is not a prior role, and
        # counting it moves the denominator. Every heading carrying 'experience' counts, so the
        # AI-first layout's Earlier Experience is read as well as Professional Experience: the
        # first one alone held no prior role there, and the population then fell back to every
        # div.prior on the page, project entries included.
        self.pdesc_all = [
            fold(strip_tags(x))
            for x in re.findall(_PDESC, self.src, re.S)
        ]
        self.prior_all = [
            fold(strip_tags(x))
            for x in re.findall(_PRIOR, self.src, re.S)
        ]
        exp = self._experience_sections()
        self.pdesc = [fold(strip_tags(x)) for sec in exp for x in re.findall(_PDESC, sec, re.S)]
        self.prior = [fold(strip_tags(x)) for sec in exp for x in re.findall(_PRIOR, sec, re.S)]

        self.skill_rows = [
            (fold(strip_tags(k)), fold(strip_tags(v)))
            for k, v in re.findall(
                r'<div class="row"[^>]*>\s*<div class="k"[^>]*>(.*?)</div>\s*'
                r'<div class="v"[^>]*>(.*?)</div>',
                self.src,
                re.S,
            )
        ]
        self.nb = [fold(strip_tags(x)) for x in re.findall(r'<span class="nb"[^>]*>(.*?)</span>', self.src, re.S)]
        self.text = fold(strip_tags(self.src))

        # What a reader of the page actually reads: <head> (title, CSS), scripts and the contact
        # line are not claims. Comments are already gone. The ban scan and the number check read
        # this, so a pronoun in the <title> or the phone number in the contact line never counts.
        body = re.sub(r"<head\b.*?</head\s*>", " ", self.src, flags=re.S | re.I)
        body = re.sub(r"<(style|script)\b.*?</\1\s*>", " ", body, flags=re.S | re.I)
        body = re.sub(r'<div\b[^>]*\bclass="[^"]*\bcontact\b[^"]*"[^>]*>.*?</div>', " ", body,
                      flags=re.S | re.I)
        self.body_html = body
        self.body_text = fold(strip_tags(body))

        # The blocks a scoped ban can name. project: everything under EVERY heading that carries
        # 'project' and not 'experience' (is_project), each up to the next <h2> - the AI
        # Engineering Projects section in the AI-first layout, the Personal Project section
        # before it. Every such section, not only the first: a second projects section once
        # carried 'in production' and 'customers' past the project-scoped bans.
        # current: the role dated Present, its org and title lines and its bullets. One employer
        # block per role: the current role's, and each prior role's title line and paragraph,
        # keyed by the org name as printed; project entries are never employers. Any of them is
        # "" or absent when the page has no such block, which is never a hit.
        proj = " ".join(self.src[b:e] for h, _, b, e in self.sections if is_project(h))
        self.project_html = proj
        self.project_text = fold(strip_tags(proj))
        self.project_pdesc = [fold(strip_tags(x)) for x in re.findall(_PDESC, proj, re.S)]
        # The same sections' entries, cut from the body the page scope reads, so the
        # except-entry scope can remove one entry's exact span (page_without), in any of them.
        self.project_entries = [e for h, _, b, end in h2_sections(self.body_html)
                                if is_project(h)
                                for e in project_entries(self.body_html[b:end], b)]
        self._without: dict[str, str] = {}
        self.current_text = (fold(strip_tags(self.src[self._role[0]:self._role[2]]))
                             if self._role else "")
        self.employer_blocks: dict[str, str] = {}

        def employer(name_html: str, text: str):
            name = fold(strip_tags(name_html)).lower()
            have = self.employer_blocks.get(name, "")
            if name and text and text not in have:
                self.employer_blocks[name] = (have + " " + text).strip()

        if self._role:
            nm = re.search(r'<span class="name"[^>]*>(.*?)</span>',
                           self.src[self._role[0]:self._role[1]], re.S)
            if nm:
                employer(nm.group(1), self.current_text)
        for sec in exp:
            for pm in re.finditer(r'<div class="prior"[^>]*>(.*?)</div>\s*'
                                  r'(?:<div class="pdesc"[^>]*>.*?</div>)?', sec, re.S):
                nm = re.search(r'<span class="name"[^>]*>(.*?)</span>', pm.group(1), re.S)
                if nm:
                    employer(nm.group(1), fold(strip_tags(pm.group(0))))
        org = None
        if self._role:
            org = re.search(r'<div class="org"[^>]*>(.*?)</div>',
                            self.src[self._role[0]:self._role[1]], re.S)
        org = org or re.search(r'<div class="org"[^>]*>(.*?)</div>', self.src, re.S)
        self.org_desc = ""
        if org:
            desc = re.search(r'<span class="desc"[^>]*>(.*?)</span>', org.group(1), re.S)
            line = desc.group(1) if desc else re.sub(
                r'<span class="name"[^>]*>.*?</span>', " ", org.group(1), flags=re.S)
            # The separator: ': ' (no em dash on the page, ats.py A-rows), or '— ' / '- ' / '| '
            # on older sources, which still parse the same.
            self.org_desc = fold(strip_tags(line)).lstrip("—–-|: ").strip()

    def blocks(self) -> Blocks:
        """The texts a scoped ban is scanned against: the built-in scopes, plus one
        'employer:<org name>' block per role, which an employer Scope resolves to (scan_bans),
        and page_without() for an except-entry Scope."""
        out = {"page": self.body_text, "project": self.project_text, "current": self.current_text}
        out.update({f"employer:{k}": v for k, v in self.employer_blocks.items()})
        return Blocks(out, self.page_without)

    def page_without(self, token: str) -> str:
        """The page body with every project entry whose name carries ``token`` cut out (case,
        hyphens and spaces folded: 'shelf-scout' cuts 'Shelf Scout'). The whole page when no
        entry carries it, so an except-entry ban fails closed rather than going silent."""
        key = entry_key(token)
        if key not in self._without:
            cut = [e for e in self.project_entries if key and key in entry_key(e.name)]
            html = self.body_html
            for e in sorted(cut, key=lambda e: e.start, reverse=True):
                html = html[:e.start] + " " + html[e.end:]
            self._without[key] = fold(strip_tags(html)) if cut else self.body_text
        return self._without[key]

    def entries_under(self, heading: str) -> list[Entry]:
        """The project entries of the first section whose heading is ``heading`` (case and
        whitespace folded), with offsets into self.src; [] when there is no such heading."""
        for h, _, b, e in self.sections:
            if fold(h).lower() == fold(heading).lower():
                return project_entries(self.src[b:e], b)
        return []

    def heading_at(self, pos: int) -> str | None:
        """The heading of the section holding offset ``pos`` of self.src; None above the
        first <h2>."""
        head = None
        for h, a, _, _ in self.sections:
            if a > pos:
                break
            head = h
        return head

    @property
    def role_span(self) -> tuple[int, int, int] | None:
        """(block start, end of the title line, block end) of the current role in self.src, or
        None when no title line reads "Present"."""
        return self._role

    def _one(self, pattern: str) -> str:
        m = re.search(pattern, self.src, re.S)
        if not m:
            usage_exit(
                f"error: {os.path.basename(self.path)} has no match for {pattern!r}.\n"
                f"       the gate measures a structure it cannot find; fix the source or the pattern\n"
                f"       rather than letting the rule silently score zero."
            )
        return m.group(1)

    def _experience_sections(self) -> list[str]:
        """The html of every section whose heading carries 'experience', in page order. A page
        with no such heading (a stub) reads everything outside its project sections instead, so
        a project entry is never a prior role either way."""
        exp = [self.src[b:e] for h, _, b, e in self.sections if is_experience(h)]
        if exp:
            return exp
        out, at = [], 0
        for h, a, _, e in self.sections:
            if is_project(h):
                out.append(self.src[at:a])
                at = e
        out.append(self.src[at:])
        return ["".join(out)]

    def _current_role(self) -> tuple[int, int, int] | None:
        """(block start, end of the title line, block end) of the current role: the one dated
        "Present", else the first div.role (a most recent role that has ended).

        The block starts at the org line just above the title when there is one, and ends at
        the next role, org line or <h2>. None when no title line reads "Present" and no div.role exists.
        """
        titles = list(re.finditer(r'<div class="(?:role|prior)"[^>]*>(.*?)</div>', self.src, re.S))
        hits = [m for m in titles if re.search(r"\bpresent\b", strip_tags(m.group(1)), re.I)]
        # A most recent role that has ended (dated "2020 - 2026", say, after the candidate left)
        # is still the current role: with no title line dated Present, the first
        # div.role on the page is. div.prior lines are earlier roles and never qualify.
        if not hits:
            hits = [m for m in titles if m.group(0).startswith('<div class="role"')][:1]
        for m in hits:
            start = m.start()
            orgs = list(re.finditer(r'<div class="org"[^>]*>.*?</div>', self.src[:start], re.S))
            if orgs and not re.search(r'<div class="(?:role|prior)"|<h2\b',
                                      self.src[orgs[-1].end():start]):
                start = orgs[-1].start()
            nxt = re.search(r'<div class="(?:prior|org|role)"|<h2\b', self.src[m.end():])
            return start, m.end(), (m.end() + nxt.start()) if nxt else len(self.src)
        return None

    # -- counts ------------------------------------------------------------
    @property
    def strong_total(self) -> int:
        return len(STRONG_OPEN.findall(self.src))

    @property
    def strong_total_raw(self) -> int:
        """What a script that forgot to strip comments would report. Kept so the gate can show
        the difference instead of asserting it."""
        return len(STRONG_OPEN.findall(self.raw))

    @property
    def strong_in_summary(self) -> int:
        return len(STRONG_OPEN.findall(self.summary_html))

    @property
    def bullet_lengths(self) -> list[int]:
        return [len(b.split()) for b in self.bullets]

    @property
    def headline_segments(self) -> int:
        """Segments split by a pipe (any spacing) or by a SPACED slash, middot, bullet or dash.
        'Lead / Delivery / Testing / People' read as one segment while R1 counted pipes only
        (F3-10). Spacing is what keeps 'CI/CD' and 'End-to-End' whole."""
        return 1 + len(HEADLINE_SEP.findall(self.headline))

    def serial_commas(self) -> list[str]:
        return re.findall(r"\w+, (?:and|or) \w+", self.text)

    def opening_words(self) -> list[str]:
        return [b.split()[0].strip(".,;:'\"()") for b in self.bullets if b.split()]

    def opening_lemmas(self) -> list[str]:
        return [lemma(w) for w in self.opening_words()]

    def opening_verbs(self) -> dict[str, int]:
        """Opening verbs folded to a lemma before counting: 'Built / Build / Built' is three of
        one verb, which the exact-word count read as two (F3-06)."""
        out: dict[str, int] = {}
        for k in self.opening_lemmas():
            out[k] = out.get(k, 0) + 1
        return out

    def prior_opening_lemmas(self) -> list[str]:
        return [lemma(p.split()[0]) for p in self.pdesc if p.split()]

    def two_clause_hits(self) -> list[bool]:
        return [bool(TWO_CLAUSE.search(p)) for p in self.pdesc]

    # -- technology names --------------------------------------------------
    def tech_lexicon(self) -> set[str]:
        """Technology names this document itself names, harvested from its skills-row VALUES.

        No hardcoded technology list, deliberately: the skill carries the method and the
        document carries the vocabulary. Two harvests, because one is not enough:
          items   comma/slash-separated entries of at most three tokens that look like a name
          tokens  any single token anywhere in a skills value that looks like a name
        The second is what catches a name buried in a long parenthetical.
        """
        lex: set[str] = set()
        for _, value in self.skill_rows:
            flat = value.replace("(", ", ").replace(")", ", ")
            for item in re.split(r",|/|·|•", flat):
                item = item.strip(" .&")
                if not item:
                    continue
                if len(item.split()) <= 3 and name_like(item.split()[0]):
                    lex.add(item)
            for tok in re.findall(r"[A-Za-z0-9][\w.+#/-]*", value):
                if name_like(tok):
                    lex.add(tok.strip(".-"))
        return {t for t in lex if t and t.lower() not in ROLE_VOCAB}

    def headline_tech(self) -> list[str]:
        """Named technologies in the headline. Longest match first so "React Native" is one.

        The lexicon alone is self-referential: it is harvested from the skills rows, so a
        drafter who mirrors the ad's stack into the headline WITHOUT listing it in skills -
        the likeliest shape of the defect E3 exists to catch - was invisible (measured
        once: 'React Native, GraphQL and Terraform' in a headline read E3=1 until the
        same names were added to a skills row). So the headline's own strongly name-shaped
        tokens join the candidate set: a digit, an internal capital, a dot/plus/hash, or an
        all-caps run, plus adjacent TitleCase pairs - each still filtered through ROLE_VOCAB.
        A plain TitleCase single word ('Terraform') is NOT taken from the headline alone:
        every ordinary headline word is TitleCase, and the false-positive cost outweighs the
        one shape it would add.
        """
        extra: set[str] = set()
        toks = re.findall(r"[A-Za-z0-9][\w.+#/-]*", self.headline)
        STRONG = lambda t: (re.search(r"\d", t) or re.search(r"[a-z][A-Z]", t)
                            or re.search(r"[.+#/]", t) or (t.isupper() and len(t) >= 2))
        for t in toks:
            base = t.strip(".-")
            if not base or base.lower() in ROLE_VOCAB:
                continue
            if re.fullmatch(r"\d+\+?", base):
                continue   # a years figure ('10+') has a digit but is not a technology
            if all(p.lower() in ROLE_VOCAB or p.lower() in STOPWORDS
                   for p in base.split("-") if p):
                continue
            if STRONG(base):
                extra.add(base)
        for a, b in zip(toks, toks[1:]):
            if (re.fullmatch(r"[A-Z][a-z]+", a) and re.fullmatch(r"[A-Z][a-z]+", b)
                    and a.lower() not in ROLE_VOCAB and b.lower() not in ROLE_VOCAB
                    and a.lower() not in STOPWORDS and b.lower() not in STOPWORDS
                    and f"{a} {b}".lower() not in ROLE_VOCAB):
                extra.add(f"{a} {b}")
        found, consumed = [], ""
        for term in sorted(self.tech_lexicon() | extra, key=lambda s: -len(s)):
            if term.lower() in ROLE_VOCAB:
                continue
            m = term_regex(term).search(self.headline)
            if not m:
                continue
            span = m.group(0).lower()
            if span in consumed:
                continue
            consumed += " " + span
            found.append(term)
        return sorted(found, key=lambda t: self.headline.lower().find(t.lower()))


ROLE_VOCAB = {
    # Role, scope and seniority vocabulary that belongs in a headline and is not a technology.
    "lead", "leader", "leading", "leadership", "engineer", "engineering", "engineers", "team",
    "teams", "full", "stack", "senior", "staff", "principal", "manager", "management", "director",
    "head", "tech", "technical", "software", "development", "developer", "ownership", "owner",
    "frontend", "backend", "infrastructure", "platform", "platforms", "delivery", "mentoring",
    "architecture", "architect", "years", "hands", "product", "design", "quality", "standards",
    "review", "practices", "agile", "earlier", "native", "mobile", "web", "cloud", "data",
    # Domain and construction vocabulary that reads as role shape, not as a named technology.
    "ai", "security", "identity", "integrations", "hands-on", "end-to-end", "cross-platform",
    "cross-functional", "end", "role", "llm", "agentic", "workflows", "tooling",
}


def name_like(token: str) -> bool:
    """Does this token read as a product name rather than an ordinary word?

    True for an acronym (AWS, SSO, MCP), an internal capital (TypeScript, PostgreSQL,
    ElastiCache), a dotted or slashed name (Node.js, CI/CD), a name carrying a digit
    (S3, OAuth 2.0), and a plain capitalised single word (Python, Kubernetes, Redis).
    False for lowercase prose, which is where practice vocabulary lives (microservices,
    prompt engineering, asynchronous workflows).
    """
    t = token.strip(" .,;:()&")
    if len(t) < 2 or not re.match(r"[A-Za-z0-9]", t):
        return False
    if t.lower() in ROLE_VOCAB:
        return False
    if re.fullmatch(r"[A-Z0-9][A-Z0-9.+#/-]*", t) and re.search(r"[A-Z]", t):
        return True          # AWS, CI/CD, S3, REST
    if re.search(r"[a-z][A-Z]", t):
        return True          # TypeScript, PostgreSQL, pgvector-style camel
    if re.match(r"[A-Z]", t) and re.search(r"[./]", t):
        return True          # Node.js
    if re.match(r"[A-Z][a-z]+$", t):
        return True          # Python, Kubernetes, Redis
    return False


# ---------------------------------------------------------------------------
# Render / extract bridge
# ---------------------------------------------------------------------------


def node_bin() -> str:
    n = shutil.which("node")
    if not n:
        sys.exit("error: node is not on PATH; render.mjs needs it for the text layer")
    return n


def render(html_path: str, pdf_path: str | None = None, scratch: str | None = None,
           min_chars: int | None = None) -> dict:
    """Render a source page and return render.mjs's JSON result, with `text` and `lines` loaded.

    Every validator re-renders. A drafter's reported numbers are a claim, not a result - on one
    run a drafter wrote a false verification into an HTML comment that the next run would have
    read as true.
    """
    html_path = os.path.abspath(html_path)
    sc = scratch or scratch_dir()
    if pdf_path is None:
        stem_name = re.sub(r"\.html?$", "", os.path.basename(html_path))
        pdf_path = os.path.join(sc, f"{stem_name}.pdf")
    pdf_path = os.path.abspath(pdf_path)
    env = dict(os.environ)
    if min_chars is not None:
        env["CV_TAILOR_MIN_CHARS"] = str(min_chars)
    p = subprocess.run(
        [node_bin(), RENDER, html_path, pdf_path, "--json", "--scratch", sc],
        capture_output=True, text=True, env=env,
    )
    if p.returncode != 0:
        sys.exit(f"error: render.mjs exited {p.returncode}\n{p.stderr.strip()}")
    return _load_render(json.loads(p.stdout))


def extract_pdf(pdf_path: str, scratch: str | None = None, source: str | None = None) -> dict:
    """render.mjs --extract. ``source`` is the page the PDF came from: render.mjs sets its
    near-blank floor from that page's visible text (without it, a per-page floor)."""
    sc = scratch or scratch_dir()
    cmd = [node_bin(), RENDER, "--extract", os.path.abspath(pdf_path), "--json", "--scratch", sc]
    if source and os.path.isfile(source):
        cmd += ["--source", os.path.abspath(source)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        sys.exit(f"error: render.mjs --extract exited {p.returncode}\n{p.stderr.strip()}")
    return _load_render(json.loads(p.stdout))


def _load_render(res: dict) -> dict:
    res["text"] = open(res["txt"], encoding="utf-8").read()
    res["lines"] = json.load(open(res["lines"], encoding="utf-8"))["lines"]
    return res


_PDF_STREAM = re.compile(rb"stream\r?\n(.*?)endstream", re.S)
_PDF_HEX = re.compile(rb"<([0-9A-Fa-f]+)>")
_PDF_RANGE = re.compile(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]+>|\[[^\]]*\])")


def cmap_controls(cmap: bytes) -> list[str]:
    """``glyph->U+XXXX`` for every entry of ONE ToUnicode CMap whose text is a control character
    (below U+0020), bfchar and bfrange both. A glyph that prints is never a control character."""
    out = []
    for blk in re.findall(rb"beginbfchar(.*?)endbfchar", cmap, re.S):
        hx = _PDF_HEX.findall(blk)
        for src, dst in zip(hx[0::2], hx[1::2]):
            if len(dst) == 4 and int(dst, 16) < 0x20:
                out.append(f"{src.decode().upper()}->U+{dst.decode().upper()}")
    for blk in re.findall(rb"beginbfrange(.*?)endbfrange", cmap, re.S):
        for lo, hi, dst in _PDF_RANGE.findall(blk):
            first = int(lo, 16)
            if dst.startswith(b"<"):
                d = dst[1:-1]
                if len(d) == 4:                       # consecutive codes from d upward
                    for i in range(int(hi, 16) - first + 1):
                        if int(d, 16) + i >= 0x20:
                            break
                        out.append(f"{first + i:04X}->U+{int(d, 16) + i:04X}")
            else:
                for i, d in enumerate(_PDF_HEX.findall(dst)):
                    if len(d) == 4 and int(d, 16) < 0x20:
                        out.append(f"{first + i:04X}->U+{d.decode().upper()}")
    return out


def pdf_control_maps(pdf_path: str) -> list[str]:
    """The PDF's text-map defects: glyphs whose ToUnicode text is a control character.

    Every reader turns a glyph into text through its font's ToUnicode CMap. From Chrome m156
    (late October 2026) Helvetica Neue Bold's space glyph is written as U+000A, so stream-order
    readers (pdfminer, pypdf) print every bold word - the name, the headline, the headings, the
    role and date line - on its own line. pdfjs, this skill's own reader, rebuilds lines by
    position and shows nothing wrong, so ats.py's other rows all pass on such a file. Returns ``'0003->U+000A x6'`` style strings, one per distinct entry, with the
    number of fonts carrying it. Standard library only; the skill has no PDF-library dependency.
    """
    data = open(pdf_path, "rb").read()
    seen: dict[str, int] = {}
    for m in _PDF_STREAM.finditer(data):
        body = m.group(1)
        try:
            body = zlib.decompressobj().decompress(body)
        except zlib.error:
            pass                                      # an uncompressed stream is read as is
        if b"begincmap" not in body:
            continue
        for entry in dict.fromkeys(cmap_controls(body)):
            seen[entry] = seen.get(entry, 0) + 1
    return [f"{e} x{n}" for e, n in seen.items()]


def printed_lines_for(units, lines, detail: bool = False):
    """How many PRINTED lines each unit occupies in the rendered PDF.

    Measured by walking the y-grouped lines in order and consuming them until the unit's text is
    covered. The HTML cannot answer this: a bullet of 30 words is two printed lines in one
    layout and three in another, and §6's limit is printed lines, not words.

    With detail=True also returns the number of DISTINCT lines the whole set covered. For a
    contiguous block that must equal the sum of the per-unit counts, which is the arithmetic
    check that caught this function over-counting by one.
    """
    touched: set[int] = set()
    # Whitespace is removed from BOTH sides before matching, not merely collapsed. strip_tags
    # turns ``(<span>Two Words</span>, Next`` into ``( Two Words , Next``, so the source
    # unit is several characters LONGER than the same words in the PDF. Using the source length
    # to walk the rendered line bounds then overshoots into the following line, and a two-line
    # bullet is reported as three. Measured on the untailored master: the per-bullet counts
    # summed to one more than the number of lines the bullet block actually occupies.
    squash = lambda s: re.sub(r"\s+", "", s).lower()
    flat, bounds = "", []
    for ln in lines:
        t = squash(ln["text"])
        bounds.append((len(flat), len(flat) + len(t)))
        flat += t
    out, cursor = [], 0
    for unit in units:
        u = squash(unit)
        idx = flat.find(u, cursor)
        length = len(u)
        if idx < 0:                      # a ligature or a lost glyph; fall back to a prefix
            for n in (60, 40, 24):
                idx = flat.find(u[:n], cursor)
                if idx >= 0:
                    length = min(n, len(u))
                    break
        if idx < 0:
            out.append(-1)
            continue
        end = idx + length
        covered = [i for i, (a, b) in enumerate(bounds) if a < end and b > idx]
        out.append(max(len(covered), 1))
        touched.update(covered)
        cursor = end
    return (out, len(touched)) if detail else out


# ---------------------------------------------------------------------------
# Playbook: prohibitions and thresholds
# ---------------------------------------------------------------------------


def playbook_path(explicit: str | None = None) -> str:
    """The fact ledger by the order cv-tailor shares with job-scan (cvconfig.ledger_path):
    explicit > $JOBSCAN_LEDGER > profile.json ledger_path > <config dir>/ledger.md."""
    return cvconfig.ledger_path(explicit)


def ledger_missing(p: str, explicit: str | None = None, what: str = "") -> "LedgerNotFound":
    """The one LedgerNotFound message: the path, every place tried, and the setup hint."""
    return LedgerNotFound(cvconfig.ledger_missing_message(p, explicit) + (" " + what if what else ""))


# The line an empty prohibitions section carries (ledger-format.md): a section that holds it and
# parses to no entry has 0 bans on purpose, which B1 reports as a pass, never as INCOMPLETE.
EMPTY_PROHIBITIONS = re.compile(r"\*\(\s*No prohibitions recorded yet\.?\s*\)\*", re.I)
# path -> True when the last playbook_bans() parse found the empty marker and no entry.
_BANS_EMPTY_MARKED: dict = {}


def prohibitions_marked_empty(path: str | None = None) -> bool:
    """True when the ledger's prohibitions section parses to no entry AND carries the empty
    marker '*(No prohibitions recorded yet.)*'. An empty section without the marker is False."""
    p = playbook_path(path)
    if p not in _BANS_EMPTY_MARKED:
        playbook_bans(p)
    return _BANS_EMPTY_MARKED.get(p, False)


def _section(md: str, num: str):
    """The match of '## <num>. ...' at the start of a line (line 1 included), its body in group 1
    up to the next '## ' heading."""
    return re.search(r"(?:\A|\n)##\s*%s\.[^\n]*\n(.*?)(?=\n##\s|\Z)" % num, md, re.S)


_QUALIFIER = re.compile(
    r"\b(?:as |where |inside |standing alone|alone\b|lifted|as though|when a |rather than)", re.I
)


def playbook_bans(path: str | None = None) -> list[dict]:
    """Banned terms, read out of the playbook's prohibitions section at runtime.

    The skill holds no prohibition of its own. It reads the ledger's tables - the first cell of
    every ``| Never write | Why |`` row - plus the technologies block and the quoted framing
    traps. Anything the ledger adds tomorrow is scanned for tomorrow with no code change.

    Each entry is classified:
      BAN    a literal string to scan for - short, unqualified, no verb clause
      CHECK  a prohibition stated as a condition ("<technology> AS something architected rather than listed"),
             which no literal scan can decide. Reported for a reader, never failed on.

    And carries, from its row:
      family       the ### subsection it came from
      scope        page | project | current, an employer named by a §2 role heading, or
                   except-entry:<entry name>, from a Scope column; page when the table has none.
                   A scoped ban is scanned only inside that block, and an except-entry ban on
                   the page minus the project entries that name carries (scan_bans).
      plural_only  the row's Why says "plural-only": its singular is permitted, so the
                   number-both-ways match is off for it ("squads" never fires on "a squad")
      prose        a dash or table line with no bold, backtick or quote. It cannot be scanned,
                   so it becomes a CHECK for a reader instead of vanishing (F3-01).

    A missing ledger RAISES (LedgerNotFound). It used to return [] and the gate printed SKIP
    and ALL PASS on a file whose real B1 fails; --no-ledger-scan is the explicit opt-out.
    """
    p = playbook_path(path)
    if not os.path.exists(p):
        raise ledger_missing(p, path, "B1 cannot run without it; pass --ledger <abs.md>, or "
                             "re-run with --no-ledger-scan to measure everything else.")
    md = open(p, encoding="utf-8").read()
    # Fenced code blocks are not document structure. A ledger that documents its own scanner
    # will quote its heading inside a fence, and that decoy otherwise wins the search - yielding
    # a handful of bans instead of the real section, with --self-test still printing PASS
    # because a positive control validates whatever was parsed, not that the right thing was.
    masked = re.sub(r"```.*?```", lambda mm: re.sub(r"[^\n]", " ", mm.group(0)), md, flags=re.S)
    heads = list(re.finditer(r"(?:\A|\n)##\s*\d+\.\s*Prohibitions", masked, re.I))
    if len(heads) > 1:
        raise LedgerSectionMissing(
            "%d sections match '## N. Prohibitions' in %s (lines %s). Scanning one and silently "
            "dropping the rest would under-report bans. Merge them, or rename all but one."
            % (len(heads), p, ", ".join(str(masked[:h.start()].count(chr(10))
                                       + (2 if h.group(0).startswith(chr(10)) else 1))
                                   for h in heads)))
    m = re.search(r"(?:\A|\n)##\s*\d+\.\s*Prohibitions(.*?)(?=\n##\s|\Z)", masked,
                  re.S | re.I)
    if not m:
        # Never fall back to the whole document. Scanning the entire ledger turns §2's
        # confirmed facts into bans, and the gate then fails a clean CV while citing the
        # §2 role heading as its authority. Refuse, loudly, and let the caller print SKIP.
        raise LedgerSectionMissing(
            "no '## N. Prohibitions' heading in %s - refusing to scan the whole ledger as "
            "bans. Rename the section back, or pass --no-ledger-scan to run without B1." % p)
    body = m.group(1)
    head_line = md[:m.start()].count("\n") + (2 if m.group(0).startswith("\n") else 1)
    _BANS_PARSED_FROM[p] = (head_line, md[:m.end()].count("\n") + 1)
    employers = ledger_employers(md)
    out: list[dict] = []
    fams: list[dict] = []
    fam = pre = {"family": "prohibitions", "line": head_line, "entries": 0, "scannable": 0,
                 "prose_only": False, "_i": 0}

    def add(term: str, kind: str, src: str, line: int, scope: str = "page",
            plural_only: bool = False, prose: bool = False):
        if prose:
            term = re.sub(r"\s+", " ", re.sub(r"[*`]", "", term)).strip(" -")
            if not re.search(r"[A-Za-z]", term):
                return
        else:
            term = term.strip().strip("*`“”\"'").strip()
            term = re.sub(r"\s+", " ", term).rstrip(".")
            if len(term) < 2 or len(term) > 90 or not re.search(r"[A-Za-z0-9]", term):
                return  # 2, not 3: the technologies list carries "C#" and "Go"
            if term.lower() in {"never write", "why"}:
                return
        fam["entries"] += 1
        # A prose entry is read, never scanned. A family whose every entry is prose has gone
        # dark for the gate (a table that lost its bold), and --self-test must see that.
        fam["scannable"] += 0 if prose else 1
        # One entry per (term, scope). A page-wide ban subsumes the same term scoped to one
        # block; BAN beats CHECK; plural-only survives only if every row that bans it says so.
        same = [e for e in out if e["term"].lower() == term.lower()]
        for e in same:
            if e["scope"] in (scope, "page"):
                if kind == "BAN" and e["kind"] != "BAN":
                    e["kind"] = "BAN"
                    e.pop("prose", None)
                e["plural_only"] = e["plural_only"] and plural_only
                return
        entry = {"term": term, "kind": kind, "family": fam["family"], "source": src[:120],
                 "scope": scope, "plural_only": plural_only, "line": line}
        if prose:
            entry["prose"] = True
        if scope == "page":
            for e in same:
                out.remove(e)
                entry["plural_only"] = entry["plural_only"] and e["plural_only"]
        out.append(entry)

    def split_items(blob: str) -> list[str]:
        """Split a bold list into terms, or refuse to.

        Two guards, each from a false positive this produced:
          - a span carrying a parenthetical is never split. A prohibition of the form
            ``<category> (<item>, <item>)`` is one prohibited STRING - the ban is on the
            compound. Splitting it would ban each item individually, and a ledger that bans a
            compound usually permits its parts by name elsewhere.
          - a span is split only when EVERY item is short. A prohibition of the form
            ``<item>, <item> and <item> <qualifying clause>`` is conditional: the clause is what
            is banned, not the items. Splitting it bans a term the ledger wants kept visible.
        """
        if "(" in blob or ")" in blob:
            return [blob]
        items = [x.strip() for x in re.split(r",|\s/\s", blob) if x.strip()]
        if len(items) < 2 or any(len(i.split()) > 4 for i in items):
            return [blob]
        final = []
        for it in items:
            if len(it.split()) <= 4 and re.search(r"\bor\b", it):
                final.extend(re.split(r"\bor\b", it))
            else:
                final.append(it)
        return final

    def literal(cell: str, line: int, scope: str, plural_only: bool, whole: str):
        """The banned strings of one table first cell or one dash item."""
        # A contrast row states the banned form AND the correct one: "**cloud-native platform**
        # where the record says **container platform**". Taking both bans the ledger's own
        # vocabulary and fails every correct page. Keep only what precedes the marker.
        cell = re.split(r"\bwhere the record (?:says|has)\b", cell)[0]
        # A category row names a class and lists its members in a parenthetical:
        # "**Third-person pronouns** (**she** · **her** ...)". The label is not a string anyone
        # writes; the members and the quoted examples are (F3-02).
        cm = re.match(r"\s*\*\*([^*]+)\*\*\s*\(", cell)
        if cm:
            depth, k = 0, cm.end() - 1
            for k in range(cm.end() - 1, len(cell)):
                depth += {"(": 1, ")": -1}.get(cell[k], 0)
                if depth == 0:
                    break
            inner = cell[cm.end():k]
            items = (re.findall(r"\*\*(.+?)\*\*", inner)
                     + re.findall(r'[“"]([^”"]+)[”"]', re.sub(r"\*\*.+?\*\*", " ", inner)))
            if items:
                for it in items:
                    add(it, "BAN", cell, line, scope, plural_only)
                return
        spans = re.findall(r"\*\*(.+?)\*\*", cell) + re.findall(r"`([^`]+)`", cell)
        spans = spans or re.findall(r'[“"](.+?)[”"]', cell)
        if not spans:
            add(whole, "CHECK", whole, line, scope, plural_only, prose=True)
            return
        for span in spans:
            span = re.sub(r"\s+", " ", span).strip().strip('“”"')
            for item in split_items(span):
                kind = "CHECK" if (_QUALIFIER.search(item) or len(item.split()) > 7) else "BAN"
                add(item, kind, cell, line, scope, plural_only)

    # One pass over logical units: ### headings, table rows, dash items (with their wrapped
    # continuation lines joined) and paragraphs. A dash item used to be read one physical line
    # at a time, so a member list that wrapped onto the next line was cut in half.
    lines = body.split("\n")
    is_sep = lambda s: s.startswith("|") and all(  # noqa: E731
        re.fullmatch(r":?-{2,}:?", c.strip()) for c in s.strip("|").split("|") if c.strip())
    header: list[str] | None = None
    i = 0
    while i < len(lines):
        line, ln = lines[i], head_line + i
        stripped = line.strip()
        if line.startswith("###"):
            fam = {"family": line.lstrip("# ").strip(), "line": ln, "entries": 0,
                   "scannable": 0, "prose_only": False, "_i": i}
            fams.append(fam)
            header, i = None, i + 1
            continue
        if stripped.startswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if is_sep(stripped):
                i += 1
                continue
            if header is None and i + 1 < len(lines) and is_sep(lines[i + 1].strip()):
                header = [re.sub(r"[*`_]", "", c).strip().lower() for c in cells]
                i += 1
                continue
            hdr = header or ["never write", "why"]
            why_i = hdr.index("why") if "why" in hdr else None
            scope_i = hdr.index("scope") if "scope" in hdr else None
            why = (cells[why_i] if why_i is not None and why_i < len(cells)
                   else " ".join(cells[1:]))
            scope = "page"
            if scope_i is not None:
                scope = re.sub(r"[*`_\s]", "", cells[scope_i] if scope_i < len(cells) else "").lower()
                if (scope not in SCOPES and not except_entry_token(scope)
                        and not (scope and any(scope in e for e in employers))):
                    raise LedgerError(
                        "%s line %d: unknown Scope %r. The gate knows %s, %s<entry name>, or an "
                        "employer §2's ### role headings name (%s); a scope it cannot place would "
                        "be scanned nowhere, so it refuses instead."
                        % (p, ln, cells[scope_i] if scope_i < len(cells) else "",
                           ", ".join(SCOPES), EXCEPT_ENTRY, ", ".join(employers) or "none found"))
            if cells and cells[0]:
                literal(cells[0], ln, scope, bool(re.search(r"plural-only", why, re.I)),
                        cells[0])
            i += 1
            continue
        header = None
        if re.match(r"-\s+\S", stripped) and not stripped.startswith("---"):
            text, j = stripped[1:].strip(), i + 1
            while (j < len(lines) and lines[j].strip() and lines[j][:1] in " \t"
                   and not re.match(r"\s*(?:-\s|\||#)", lines[j])):
                text += " " + lines[j].strip()
                j += 1
            plural_only = bool(re.search(r"plural-only", text, re.I))
            literal(text.split("—")[0], ln, "page", plural_only, text)
            i = j
            continue
        if stripped and not re.fullmatch(r"-{3,}|\*{3,}", stripped):
            text, j = stripped, i + 1
            while j < len(lines) and lines[j].strip() and not re.match(r"\s*(?:-\s|\||#)", lines[j]):
                text += " " + lines[j].strip()
                j += 1
            # A bold comma-list written as running prose is a list of bans: the technologies
            # paragraph is one. A bold phrase without commas in prose is emphasis, not a ban.
            for span in re.findall(r"\*\*(.+?)\*\*", text):
                flat = re.sub(r"\s+", " ", span).strip()
                if flat.count(",") >= 2:
                    for item in split_items(flat):
                        kind = "CHECK" if (_QUALIFIER.search(item) or len(item.split()) > 7) else "BAN"
                        add(item, kind, flat, ln)
            i = j
            continue
        i += 1
    if pre["entries"]:
        fams.insert(0, pre)
    # The marker that exempts a family from "yields 0 entries" can sit on any line of it.
    for k, f in enumerate(fams):
        end = fams[k + 1]["_i"] if k + 1 < len(fams) else len(lines)
        f["prose_only"] = any(re.search(r"prose-only subsection", x, re.I)
                              for x in lines[f.pop("_i"):end])
    _BAN_FAMILIES[p] = fams
    _BANS_EMPTY_MARKED[p] = not out and bool(EMPTY_PROHIBITIONS.search(body))
    return out


def ledger_employers(md: str) -> list[str]:
    """The employer names §2's ### role headings carry ('### <Employer> — <title> | <years>'),
    lower-cased: what a Scope other than page / project / current may name."""
    m = _section(md, "2")
    return [h.strip().lower() for h in
            re.findall(r"^###\s+([^\n—–|]+?)\s+[—–]\s", m.group(1) if m else "", re.M)]


def ledger_titles(md: str) -> list[str]:
    """The titles the candidate held, as §2's role headings record them: the text between the dash and the
    first '|' of every '### <Employer> — <Title> | <dates>' heading, in ledger order, each once.
    A heading without the '|' (a project's '### Side App — personal project ...') holds
    no title. Gate row L7 compares every role line's title against these (title_key)."""
    m = _section(md, "2")
    out: list[str] = []
    for t in re.findall(r"^###\s+[^\n—–|]+?\s+[—–]\s+([^\n|]+?)\s*\|", m.group(1) if m else "",
                        re.M):
        t = fold(re.sub(r"[*`_]", "", t))
        if t and t not in out:
            out.append(t)
    return out


def title_key(title: str) -> str:
    """A job title folded for L7's held-title match: case, whitespace and '&' / 'and' only, so
    'Data & Platform Engineer' is 'data and platform engineer'. A hyphen or a reworded title
    ('Full-Stack', 'Team Leader' for 'Team Lead') is a different title."""
    t = re.sub(r"\s*&\s*", " and ", title.lower())
    return re.sub(r"\s+", " ", t).strip()


def ban_families(path: str | None = None) -> list[dict]:
    """Per-### entry counts from the last playbook_bans() parse of this ledger."""
    p = playbook_path(path)
    if p not in _BAN_FAMILIES:
        playbook_bans(p)
    return _BAN_FAMILIES[p]


def ban_flags(term: str) -> int:
    """Case sensitivity per term, not per scan.

    A short acronym matched case-insensitively is a false-positive machine: ``Go`` would hit
    "go to market", ``RAG`` would hit "rag". A short term carrying a capital is matched exactly;
    everything longer stays case-insensitive, because a prohibition written in prose must be
    caught however the drafter capitalised it. B1 (ban_regex) also catches the ALL-CAPS form of
    such a term; only its lower-case form stays exempt.
    """
    return 0 if (len(term) <= 4 and re.search(r"[A-Z]", term)) else re.I


def ban_regex(b: dict) -> re.Pattern:
    """The pattern B1 scans one parsed ledger entry with. Beyond term_regex: the singular of a
    plural ban (off for a plural-only row), '-' / ' ' as one class, and for a short capitalised
    (case-exact) term its ALL-CAPS form too. ATS and AI screeners read case-insensitively, so a
    ban on 'Rust' that let 'RUST' through in a skills row passed B1 with a banned skill on the
    page (R3-3). The lower-case form stays exempt: 'go' and 'rust' are English words, which is
    why short terms are case-exact in the first place."""
    term, flags, sing = b["term"], ban_flags(b["term"]), not b.get("plural_only")
    pat = term_regex(term, flags, singular=sing, hyphen_space=True)
    if flags == 0 and term.upper() != term:
        up = term_regex(term.upper(), 0, singular=sing, hyphen_space=True)
        pat = re.compile("(?:%s)|(?:%s)" % (pat.pattern, up.pattern))
    return pat


def except_entry_token(scope: str) -> str:
    """The entry token of an 'except-entry:<token>' Scope, folded (entry_key); '' for any other
    Scope, including an except-entry with no token, which the parser refuses as unknown."""
    if not scope.lower().startswith(EXCEPT_ENTRY):
        return ""
    return entry_key(scope[len(EXCEPT_ENTRY):])


def scope_text(blocks: dict[str, str], scope: str) -> str:
    """The text one Scope is scanned in: a built-in block by its key; for except-entry:<token>
    the page with every project entry whose name carries the token cut out (the whole page when
    none does, or when ``blocks`` is a plain dict); else every employer block whose org name
    carries the token ('acme' -> the role printed under 'Acme Robotics')."""
    if scope in blocks:
        return blocks[scope]
    tok = except_entry_token(scope)
    if tok:
        without = getattr(blocks, "page_without", None)
        return without(tok) if without else blocks.get("page", "")
    tok = scope.lower()
    return " ".join(v for k, v in blocks.items()
                    if k.startswith("employer:") and tok in k[len("employer:"):])


def scan_bans(text, bans: list[dict]) -> list[dict]:
    """Hits of each literal entry. ``text`` is one string, or Source.blocks(): with blocks, a
    scoped ban is scanned only inside its block, and an except-entry ban on the page with the
    named project entries cut out. A plain string is the whole page for every scope, which is
    what a probe sentence needs. Prose CHECK entries are never scanned."""
    blocks = text if isinstance(text, dict) else None
    hits = []
    for b in bans:
        if b.get("prose"):
            continue
        hay = text if blocks is None else scope_text(blocks, b.get("scope", "page"))
        found = ban_regex(b).findall(hay)
        if found:
            hits.append({**b, "hits": len(found)})
    return hits


# ---------------------------------------------------------------------------
# Playbook §2: the numbers it confirms and the strings it permits
# ---------------------------------------------------------------------------


def ledger_facts(path: str | None = None) -> str:
    """§2 of the ledger, the confirmed facts, as raw markdown (fenced code blanked out).
    Raises LedgerNotFound / LedgerSectionMissing rather than returning nothing."""
    p = playbook_path(path)
    if not os.path.exists(p):
        raise ledger_missing(p, path)
    md = open(p, encoding="utf-8").read()
    md = re.sub(r"```.*?```", lambda mm: re.sub(r"[^\n]", " ", mm.group(0)), md, flags=re.S)
    m = _section(md, "2")
    if not m:
        raise LedgerSectionMissing("no '## 2. ...' confirmed-facts heading in %s" % p)
    return m.group(1)


NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
    "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17", "eighteen": "18",
    "nineteen": "19", "twenty": "20", "dozens": "dozens", "hundreds": "hundreds",
    "thousands": "thousands", "millions": "millions", "billions": "billions",
}

# A figure: 12+, 25%, $25, 2400, 1,000,000, 2.0, 40x - or a number word. Digits welded to a
# letter (S3, EC2, p95, OAuth2), to a colon or slash (1:1s, 24/7), or after '#' or '-' (PR #509,
# OS-3636, a phone number) are not figures and never match.
_NUMBER = re.compile(
    r"(?<![\w.:/#$-])\$?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:\+|%|x(?![A-Za-z]))?(?![\w:/]|\.\d)"
    r"|(?<![\w-])(" + "|".join(NUMBER_WORDS) + r")(?![\w-])", re.I)


def number_tokens(text: str) -> list[tuple[str, int, int, str]]:
    """(canonical value, start, end, surface) for every figure in the text. The canonical value
    is what N1 compares: 'six' and '6' are one value, '1,000,000' is '1000000'."""
    out = []
    for m in _NUMBER.finditer(text):
        if m.group(3):
            out.append((NUMBER_WORDS[m.group(3).lower()], m.start(), m.end(), m.group(0)))
        else:
            out.append((m.group(1).replace(",", "") + (m.group(2) or ""), m.start(), m.end(),
                        m.group(0)))
    return out


# The count nouns N1 reads as a figure's unit, by stem, with synonyms folded to one unit. Generic
# vocabulary, not anyone's history. Up to two other words may stand between a figure and its
# count noun ("12 senior engineers", "one full-stack team"); a function word, punctuation or a
# third word ends the search and leaves the figure unitless ("ten of them", "six covering web").
# Reading the bare next word as the unit false-FAILed about half of a sample of real CVs.
_UNITS = {
    "year": "year", "yr": "year", "month": "month", "week": "week", "day": "day",
    "hour": "hour", "minute": "minute", "min": "minute", "second": "second", "sec": "second",
    "ms": "ms", "millisecond": "ms",
    "engineer": "engineer", "developer": "engineer", "dev": "engineer", "people": "engineer",
    "person": "engineer", "member": "engineer", "report": "engineer", "programmer": "engineer",
    "team": "team", "squad": "team", "group": "team", "crew": "team",
    "service": "service", "microservice": "service", "app": "app", "application": "app",
    "user": "user", "customer": "customer", "client": "customer", "operator": "operator",
    "request": "request", "transaction": "request", "event": "event", "call": "request",
    "deployment": "deployment", "release": "release", "region": "region", "country": "region",
    "continent": "region", "market": "region", "cluster": "cluster", "node": "node",
    "server": "server", "instance": "server", "pod": "pod", "container": "container",
    "image": "image", "repository": "repository", "repo": "repository", "commit": "commit",
    "test": "test", "incident": "incident", "ticket": "ticket", "bug": "bug",
    "integration": "integration", "provider": "provider", "partner": "partner", "sdk": "sdk",
    "api": "api", "endpoint": "endpoint", "model": "model", "agent": "agent", "skill": "skill",
    "tool": "tool", "iteration": "iteration", "state": "state", "domain": "domain",
    "layer": "layer", "language": "language", "framework": "framework", "project": "project",
    "product": "product", "platform": "platform", "word": "word", "line": "line", "file": "file",
    "page": "page", "percent": "%", "million": "million", "billion": "billion", "tb": "tb",
    "gb": "gb", "rps": "rps", "qps": "rps",
}
_OF_THEM = re.compile(r"\s+of\s+(?:them|those|these)\b", re.I)
_TEAM_OF = re.compile(r"\b(?:team|squad|group|crew)\s+of\s+$", re.I)
# A magnitude word reaches through 'of' for its unit: "hundreds of thousands of devices" counts
# devices, so it does not license "thousands of requests".
_MAGNITUDE = {"dozen", "hundred", "thousand", "million", "billion"}


def figure_unit(text: str, end: int, surf: str, start: int | None = None) -> str:
    """What a figure counts, for N1: '%' or 'x' from the figure itself, else the count noun
    after it ('12+ years' -> 'year', 'six senior developers' -> 'engineer'), else 'engineer'
    for a bare 'team of N'. A year is a date, never a count. '' when no count noun follows
    ('ten of them', a bare 'three'); a figure with no unit is compared by value alone."""
    if surf.endswith("%"):
        return "%"
    if surf[-1:] in "xX" and surf[:1].isdigit():
        return "x"
    if re.fullmatch(r"(?:19|20)\d{2}", surf):
        return ""
    mag = stem(surf) in _MAGNITUDE
    m = re.match(r"(?:[\s‐-]+[A-Za-z][A-Za-z'’]*){1,%d}" % (5 if mag else 3), text[end:end + 80])
    for w in re.findall(r"[A-Za-z][A-Za-z'’]*", m.group(0) if m else ""):
        s = stem(w)
        if mag and (s == "of" or s in _MAGNITUDE):
            continue
        if s in _UNITS:
            return _UNITS[s]
        if s in STOPWORDS:
            break
    if start is not None and _TEAM_OF.search(text[max(0, start - 20):start]):
        return "engineer"
    return ""


def figures(text: str) -> list[tuple[str, str, int, int, str]]:
    """(value, unit, start, end, surface) for every figure in the text. "N of them / those"
    takes the unit of the nearest earlier figure in the same sentence: "15+ years of field
    work, five of them abroad" is five years."""
    out: list[tuple[str, str, int, int, str]] = []
    for v, a, b, s in number_tokens(text):
        u = figure_unit(text, b, s, a)
        if not u and _OF_THEM.match(text, b):
            u = next((pu for _, pu, _, pb, _ in reversed(out)
                      if pu and not re.search(r"[.;!?](?:\s|$)", text[pb:a])), "")
        out.append((v, u, a, b, s))
    return out


def ledger_numbers(path: str | None = None) -> dict:
    """The figures §2 confirms, for N1. Each set is the bare values; each *_units map is
    {value: {unit}}, because a figure is a claim only together with what it counts: `12+ years`
    licenses 12 years, never 12 engineers.

      allow      every figure in §2 after its `backtick` spans are removed: those hold file:line
                 citations, config keys and commit hashes - audit evidence, not CV facts
      permitted  the '### Permitted numbers' subsection, one entry per `backtick` span, plus the
                 role years in §2's own ### headings, which is what its "the dates above" means.
                 A bare span takes its unit from the italic example after it: `three`
                 (*... all three technical domains*) permits three domains, not three teams
    """
    sec = ledger_facts(path)
    prose = re.sub(r"`[^`\n]*`", " ", sec)
    allow_u: dict[str, set[str]] = {}
    for v, u, *_ in figures(prose):
        allow_u.setdefault(v, set()).add(u)
    permitted_u: dict[str, set[str]] = {}
    m = re.search(r"^###\s*Permitted numbers[^\n]*\n(.*?)(?=^#{2,3}\s|^---|\Z)", sec, re.S | re.M)
    if m:
        for sm in re.finditer(r"`([^`\n]+)`(?:\s*\(\*([^*]+)\*)?", m.group(1)):
            span, example = sm.group(1), sm.group(2) or ""
            for v, u, *_ in figures(span):
                if not u and example:
                    u = next((eu for ev, eu, *_ in figures(example) if ev == v and eu), "")
                permitted_u.setdefault(v, set()).add(u)
    for head in re.findall(r"^###[^\n]*", sec, re.M):
        for dm in DATE_SEP.finditer(head):
            permitted_u.setdefault(dm.group("a"), set()).add("")
            if dm.group("b").isdigit():
                permitted_u.setdefault(dm.group("b"), set()).add("")
    for v, units in permitted_u.items():
        allow_u.setdefault(v, set()).update(units)
    return {"allow": set(allow_u), "permitted": set(permitted_u), "allow_units": allow_u,
            "permitted_units": permitted_u, "subsection": bool(m)}


def permitted_strings(path: str | None = None, min_words: int = 5) -> list[str]:
    """The italic strings §2 lists after "Permitted:", of at least ``min_words`` words.

    They are the upper bound of a claim. Pasted whole they read like ticked form options, and
    the same ones recur on every CV (F1-08), so the gate lists the ones it finds (B4, a WARN).
    The window after each "Permitted...:" stops at the next bold run or a Banned / Scope /
    NOT / never clause, so a banned italic never reads as permitted.
    """
    sec = re.sub(r"\s+", " ", ledger_facts(path))
    out: list[str] = []
    for m in re.finditer(r"\bPermitted\b[^:.]{0,60}:", sec):
        window = sec[m.end():m.end() + 600]
        stop = re.search(r"\*\*|\bBanned\b|\bScope\b|\bNOT\b|\b[Nn]ever\b", window)
        if stop:
            window = window[:stop.start()]
        for span in re.findall(r"(?<!\*)\*(?!\*)([^*]+?)\*(?!\*)", window):
            s = span.strip().strip('“”"').strip().rstrip(".").strip()
            if len(s.split()) >= min_words and s not in out:
                out.append(s)
    return out


# ---------------------------------------------------------------------------
# Playbook §6: the AI-first layout (gate rows L1-L7)
# ---------------------------------------------------------------------------

_LEAD_BULLET = re.compile(r"\bEvery CV leads\b")
_ORDER_BULLET = re.compile(r"\bSection order,\s*AI-first\b", re.I)


def _dash_items(body: str, first_line: int) -> list[tuple[int, str]]:
    """(ledger line, joined text) of every dash item in a markdown body, continuation lines
    joined the way playbook_bans joins them."""
    lines, out, i = body.split("\n"), [], 0
    while i < len(lines):
        st = lines[i].strip()
        if re.match(r"-\s+\S", st) and not st.startswith("---"):
            text, j = st[1:].strip(), i + 1
            while (j < len(lines) and lines[j].strip() and lines[j][:1] in " \t"
                   and not re.match(r"\s*(?:-\s|\||#)", lines[j])):
                text += " " + lines[j].strip()
                j += 1
            out.append((first_line + i, text))
            i = j
            continue
        i += 1
    return out


def _depth0(text: str, stop: str | None = None, split: str | None = None):
    """Walk ``text`` outside parentheses: return the text up to the first ``stop`` sentence end
    ('.' then whitespace or the end), or the pieces between ``split`` characters."""
    depth, cur, parts = 0, "", []
    for k, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and stop and ch == stop and (k + 1 == len(text) or text[k + 1].isspace()):
            return text[:k]
        if depth == 0 and split and ch == split:
            parts.append(cur)
            cur = ""
            continue
        cur += ch
    if split:
        return parts + [cur]
    return text


def layout_policy(path: str | None = None) -> dict | None:
    """The AI-first layout ledger §6 sets, read at runtime (the skill holds no fact about the
    candidate, so neither the prefix nor a heading is written in code). None when §6 carries
    neither of its two bullets; LedgerError when one is missing, doubled or unparseable.

      'Every CV leads' bullet     the fixed positioning prefix: its backticked string cut at the
                                  ' | <per ad>' placeholder ('X | <per ad>' -> 'X')
      'Section order, AI-first'   the section list up to its first full stop, split at '·'
                                  outside parentheses. Each item's heading is its text with the
                                  parentheticals and emphasis taken out. The projects heading is
                                  the one item carrying 'project'; the current-role heading the
                                  one 'experience' item before it, the prior-role heading the one
                                  after it; the skills heading the one item carrying 'skill', and
                                  the skills-row label its parenthetical's 'first row *<label>*'.

    Returns {prefix, current, projects, earlier, skills, skills_label, order, titles, lead_line,
    order_line, path}, the two line numbers being the bullets' first lines in the ledger, and
    titles the held titles of §2's role headings (ledger_titles), which L7 reads.
    """
    p = playbook_path(path)
    if not os.path.exists(p):
        raise ledger_missing(p, path)
    md = open(p, encoding="utf-8").read()
    masked = re.sub(r"```.*?```", lambda mm: re.sub(r"[^\n]", " ", mm.group(0)), md, flags=re.S)
    m = _section(masked, "6")
    if not m:
        return None
    items = _dash_items(m.group(1), masked[:m.start(1)].count("\n") + 1)
    lead = [(ln, t) for ln, t in items if _LEAD_BULLET.search(t)]
    order = [(ln, t) for ln, t in items if _ORDER_BULLET.search(t)]
    if not lead and not order:
        return None
    for name, found in (("Every CV leads", lead), ("Section order, AI-first", order)):
        if len(found) > 1:
            raise LedgerError("%s §6: %d bullets carry %r (lines %s); the gate reads one."
                              % (p, len(found), name, ", ".join(str(x) for x, _ in found)))
    if not lead or not order:
        have, miss = (("Every CV leads", "Section order, AI-first") if lead else
                      ("Section order, AI-first", "Every CV leads"))
        raise LedgerError("%s §6 has the %r bullet but no %r bullet: the AI-first layout needs "
                          "both, or neither for a ledger that sets none." % (p, have, miss))
    (lead_ln, lead_t), (order_ln, order_t) = lead[0], order[0]

    bm = re.search(r"\bEvery CV leads\s*`([^`]+)`", lead_t)
    pm = bm and re.fullmatch(r"\s*(.*?\S)\s*\|\s*<[^<>|]+>\s*", bm.group(1))
    if not pm:
        raise LedgerError("%s line %d: the 'Every CV leads' bullet carries no backticked "
                          "`<prefix> | <per ad>` string to read the positioning prefix from."
                          % (p, lead_ln))
    prefix = fold(pm.group(1))

    om = (re.search(r"\*\*Section order,\s*AI-first.*?\*\*", order_t, re.I)
          or re.search(r"Section order,\s*AI-first[^:]*:", order_t, re.I))
    if not om:
        raise LedgerError("%s line %d: the 'Section order, AI-first' bullet has no bold label or "
                          "colon before its section list." % (p, order_ln))
    items = [x for x in _depth0(_depth0(order_t[om.end():], stop="."), split="·") if x.strip()]

    def head(part: str) -> tuple[str, str]:
        bare = re.sub(r"\([^()]*\)", " ", part)
        return (fold(re.sub(r"[*`_]", "", bare)).strip(" .;:"),
                " ".join(re.findall(r"\(([^()]*)\)", part)))

    heads = [head(x) for x in items]
    bad = lambda why: LedgerError(  # noqa: E731
        "%s line %d: the 'Section order, AI-first' bullet %s. Read: %s"
        % (p, order_ln, why, " · ".join(h for h, _ in heads) or "nothing"))
    proj = [k for k, (h, _) in enumerate(heads) if re.search(r"project", h, re.I)]
    if len(proj) != 1:
        raise bad("names %d project headings, not one" % len(proj))
    before = [k for k, (h, _) in enumerate(heads[:proj[0]]) if is_experience(h)]
    after = [proj[0] + 1 + k for k, (h, _) in enumerate(heads[proj[0] + 1:]) if is_experience(h)]
    if len(before) != 1 or len(after) != 1:
        raise bad("needs one 'Experience' heading before the projects heading and one after it "
                  "(found %d and %d)" % (len(before), len(after)))
    sk = [k for k, (h, _) in enumerate(heads) if re.search(r"skill", h, re.I)]
    if len(sk) != 1:
        raise bad("names %d skills headings, not one" % len(sk))
    lm = re.search(r"first row\s+(?:\*\*|\*|`)\s*([^*`]+?)\s*(?:\*\*|\*|`)", heads[sk[0]][1], re.I)
    if not lm:
        raise bad("gives no 'first row *<label>*' for the skills heading")
    return {"prefix": prefix, "current": heads[before[0]][0], "projects": heads[proj[0]][0],
            "earlier": heads[after[0]][0], "skills": heads[sk[0]][0],
            "skills_label": fold(lm.group(1)), "order": [h for h, _ in heads],
            "titles": ledger_titles(masked), "lead_line": lead_ln, "order_line": order_ln,
            "path": p}


def master_path(explicit: str | None = None, near: str | None = None) -> str | None:
    """The untailored master: explicit, $CV_TAILOR_MASTER, a *Master*.html beside the page,
    else the one in <cv_dir>/source/ (cvconfig.master_path). None when none exists."""
    return cvconfig.master_path(explicit, near)


# ---------------------------------------------------------------------------
# Ledger §6: the per-candidate page settings cv-tailor reads (ledger-format.md)
# ---------------------------------------------------------------------------

DEFAULT_BULLETS = (8, 11)
DEFAULT_ROLE_WORDS = 230
_MOBILE_OPT_IN = re.compile(r"\bSuppress mobile evidence on non-mobile ads\b", re.I)


def page_settings(path: str | None = None) -> dict:
    """The §6 lines that tune ats.py and scope.py, with their documented defaults:

      'Current-role bullets: MIN-MAX'                  A11's range (default 8-11)
      'Current-role words: N'                          A11b's cap (default 230)
      'Suppress mobile evidence on non-mobile ads'     scope.py runs (default off)

    A missing ledger or §6 gives the defaults with source 'default'; a line that is present but
    unreadable raises LedgerError rather than being ignored."""
    out = {"bullets": DEFAULT_BULLETS, "role_words": DEFAULT_ROLE_WORDS, "mobile": False,
           "source": {"bullets": "default", "role_words": "default", "mobile": "default"}}
    p = playbook_path(path)
    if not os.path.exists(p):
        return out
    md = open(p, encoding="utf-8").read()
    masked = re.sub(r"```.*?```", lambda mm: re.sub(r"[^\n]", " ", mm.group(0)), md, flags=re.S)
    m = _section(masked, "6")
    if not m:
        return out
    body = re.sub(r"[*`_]", "", m.group(1))
    bm = re.search(r"^\s*-?\s*Current-role bullets:\s*([^\n]*)", body, re.M | re.I)
    if bm:
        r = re.match(r"(\d+)\s*(?:-|–|—|:|to)\s*(\d+)\b", bm.group(1).strip())
        if not r or int(r.group(1)) > int(r.group(2)):
            raise LedgerError("%s §6: 'Current-role bullets:' wants MIN-MAX (e.g. 8-11), got %r"
                              % (p, bm.group(1).strip()))
        out["bullets"] = (int(r.group(1)), int(r.group(2)))
        out["source"]["bullets"] = "ledger §6"
    wm = re.search(r"^\s*-?\s*Current-role words:\s*([^\n]*)", body, re.M | re.I)
    if wm:
        r = re.match(r"(\d+)\b", wm.group(1).strip())
        if not r:
            raise LedgerError("%s §6: 'Current-role words:' wants a number, got %r"
                              % (p, wm.group(1).strip()))
        out["role_words"] = int(r.group(1))
        out["source"]["role_words"] = "ledger §6"
    if _MOBILE_OPT_IN.search(body):
        out["mobile"] = True
        out["source"]["mobile"] = "ledger §6"
    return out


# ---------------------------------------------------------------------------
# Dates / timeline - what an LLM screener reconciles and a parser never does
# ---------------------------------------------------------------------------

DATE_SEP = re.compile(r"(?P<a>(?:19|20)\d{2})\s*(?P<sep>[-‐‑‒–—])\s*(?P<b>(?:19|20)\d{2}|Present|present)")
YEARS_CLAIM = re.compile(r"(\d{1,2})\s*\+?\s*years?", re.I)


def date_spans(text: str) -> list[tuple[int, int, str]]:
    import datetime
    now = datetime.date.today().year
    out = []
    for m in DATE_SEP.finditer(text):
        a = int(m.group("a"))
        b = now if m.group("b").lower() == "present" else int(m.group("b"))
        out.append((a, b, m.group("sep")))
    return out


def timeline_years(text: str) -> int:
    """Years a screener gets by summing the parseable date ranges. Undated roles contribute
    zero, which is why §5's open question about them is a scoring cost and not a footnote."""
    merged: list[list[int]] = []
    for a, b, _ in sorted(date_spans(text)):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return sum(b - a for a, b in merged)


# ---------------------------------------------------------------------------
# Spelling
# ---------------------------------------------------------------------------

BRITISH = {
    "analyse": "analyze", "analysed": "analyzed", "analysing": "analyzing",
    "behaviour": "behavior", "catalogue": "catalog", "centre": "center", "colour": "color",
    "customise": "customize", "customised": "customized", "defence": "defense",
    "emphasise": "emphasize", "favour": "favor", "fulfil": "fulfill", "grey": "gray",
    "initialise": "initialize", "judgement": "judgment", "labelled": "labeled",
    "labour": "labor", "learnt": "learned", "licence": "license", "litre": "liter",
    "maximise": "maximize", "metre": "meter", "minimise": "minimize", "modelling": "modeling",
    "normalisation": "normalization", "normalise": "normalize", "optimisation": "optimization",
    "optimise": "optimize", "optimised": "optimized", "organisation": "organization",
    "organise": "organize", "practise": "practice", "prioritise": "prioritize",
    "programme": "program", "realise": "realize", "recognise": "recognize",
    "specialise": "specialize", "spelt": "spelled", "standardise": "standardize",
    "summarise": "summarize", "travelling": "traveling", "utilise": "utilize",
    "visualise": "visualize", "whilst": "while", "amongst": "among",
}


def british_hits(text: str) -> list[tuple[str, str]]:
    return [(b, a) for b, a in BRITISH.items() if term_regex(b).search(text)]


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

PASS, FAIL, WARN, SKIP, INFO = "PASS", "FAIL", "WARN", "SKIP", "INFO"

# A SKIP on one of these that nobody asked for means the run did not measure what a ship
# decision rests on. It prints INCOMPLETE and exits 3, never ALL PASS (F3-08).
MUST_MEASURE = ("B1", "A3", "A11", "A14", "E4")


class Report:
    def __init__(self, title: str, subject: str):
        self.title, self.subject, self.rows = title, subject, []

    def add(self, rid: str, name: str, value, target: str, status: str, note: str = "",
            requested: bool = False):
        """``requested`` marks a SKIP the operator asked for (--no-render, --no-ledger-scan,
        --no-source). Only an unrequested SKIP of a MUST_MEASURE row makes the run INCOMPLETE."""
        row = {"id": rid, "rule": name, "value": value, "target": target, "status": status,
               "note": note}
        if status == SKIP:
            row["requested"] = requested
        self.rows.append(row)

    @property
    def failed(self) -> list[dict]:
        return [r for r in self.rows if r["status"] == FAIL]

    @property
    def warned(self) -> list[dict]:
        return [r for r in self.rows if r["status"] == WARN]

    @property
    def skipped(self) -> list[dict]:
        return [r for r in self.rows if r["status"] == SKIP]

    @property
    def incomplete(self) -> list[dict]:
        return [r for r in self.skipped if r["id"] in MUST_MEASURE and not r.get("requested")]

    def exit_code(self) -> int:
        """1 on any FAIL, else 3 on an unrequested SKIP of a MUST_MEASURE row, else 0."""
        return 1 if self.failed else 3 if self.incomplete else 0

    def verdict(self) -> str:
        gap = ""
        if self.incomplete:
            gap = "INCOMPLETE: " + ", ".join(r["id"] for r in self.incomplete) + " not measured"
        if self.failed:
            return f"{len(self.failed)} FAIL" + (f"; {gap}" if gap else "")
        if gap:
            return gap
        if self.warned or self.skipped:
            return f"ALL PASS ({len(self.warned)} warn, {len(self.skipped)} skip)"
        return "ALL PASS"

    def render(self, extra_cols: dict | None = None) -> str:
        wid = max([len(str(r["value"])) for r in self.rows] + [5])
        lines = [f"{self.title}  {os.path.basename(self.subject)}", "-" * 78]
        for r in self.rows:
            mark = {PASS: "ok  ", FAIL: "FAIL", WARN: "warn", SKIP: "skip", INFO: "info"}[r["status"]]
            extra = ""
            if extra_cols and r["id"] in extra_cols:
                extra = f"  [master {extra_cols[r['id']]}]"
            lines.append(
                f"  {mark} {r['id']:<4} {r['rule']:<34} {str(r['value']):>{wid}}"
                f"   {r['target']}{extra}"
            )
            if r["note"]:
                for chunk in r["note"].split("\n"):
                    lines.append(f"            {chunk}")
        lines.append("-" * 78)
        lines.append(f"  {self.verdict()}")
        return "\n".join(lines)

    def to_json(self) -> str:
        return json.dumps(
            {"subject": self.subject, "verdict": self.verdict(), "exit": self.exit_code(),
             "incomplete": [r["id"] for r in self.incomplete], "rows": self.rows}, indent=2
        )


def pstdev(xs) -> float:
    return statistics.pstdev(xs) if len(xs) > 1 else 0.0
