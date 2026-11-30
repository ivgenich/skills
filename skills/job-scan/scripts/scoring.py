"""scoring - fit math, the strict quote audit, and the ledger readers it depends on.

fit0 = 100 * (role + 25*stack_match + level + 10*domain_match) / P - 15*len(blockers), clamped 0..100
       P = max(role weights) + stack weight + max(level weights) + domain weight (90 today), so a perfect
       TL/lead role scores 100. Location is a filter only (classify_job); it adds no points (v1.8).
fit  = round(fit0 * (0.5 + 0.5*share_confirmed))   after the strict check
caps : a missing hard-gate requirement -> 59; no job ad -> 74; not yet strictly checked -> 74
The weights, thresholds and caps live in config/profile.json.

The audit never trusts a verdict: a `confirmed` survives only if its quote is a verbatim
(whitespace-normalised) substring of ledger section 2 without its negative tables (v1.10), and only
if the requirement names no CAPABILITY ban (profile.json capability_bans, v1.10; alternatives offered
-> the quote must name one of the others). `open5` counts as absent. Match/Gap text is built from
audited items.
"""

from __future__ import annotations

import os
import re
import sys
import unicodedata

import jsconf
import reqparse as RP
import textnorm as T

_WARNED: set = set()


def warn(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        sys.stderr.write("job-scan: warning: %s\n" % msg)


def profile() -> dict:
    return T.load_config("profile.json")


# ---------------------------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------------------------

def ledger_path() -> str:
    """The fact ledger: env JOBSCAN_LEDGER, else profile.json "ledger_path" (relative paths resolve
    against the config directory), else <config dir>/ledger.md."""
    env = os.environ.get("JOBSCAN_LEDGER")
    if env:
        return os.path.expanduser(env)
    return jsconf.config_path(profile().get("ledger_path"), "ledger.md")


_HEAD = re.compile(r"^##\s+(\d+)\.", re.M)


def ledger_sections(path: str | None = None) -> dict:
    """{'2': text, '3': text, ...}: each numbered '## N.' section up to the next numbered one.
    Fenced code blocks are masked first, so a quoted heading inside a fence is not a section."""
    p = path or ledger_path()
    with open(p, encoding="utf-8") as f:
        md = f.read()
    masked = re.sub(r"```.*?```", lambda m: re.sub(r"[^\n]", " ", m.group(0)), md, flags=re.S)
    heads = [(m.start(), m.group(1)) for m in _HEAD.finditer(masked)]
    out: dict = {}
    for i, (start, num) in enumerate(heads):
        end = heads[i + 1][0] if i + 1 < len(heads) else len(md)
        out.setdefault(num, md[start:end].rstrip() + "\n")
    return out


def ledger_text(sections=("2", "3", "5"), path: str | None = None) -> str:
    secs = ledger_sections(path)
    return "\n".join(secs[s] for s in sections if s in secs)


_EMPH = re.compile(r"\*\*|__|\*|`")
_QUOTE_EDGES = " \t\n\"'“”‘’«»…."


def quote_norm(s) -> str:
    """Whitespace-normalised text, with typographic quotes/dashes folded and markdown emphasis
    markers removed on BOTH sides of the comparison (the ledger writes **bold** inside facts)."""
    s = unicodedata.normalize("NFKC", str(s or ""))
    s = s.translate(T._TRANSLATE)
    s = _EMPH.sub("", s)
    return T.ws_norm(s)


def _cells(line: str) -> list:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}")
_STILL_NOT = re.compile(r"Still NOT confirmed\b.*?\.(?=\s|$)", re.I | re.S)


def section2_positive(text: str) -> str:
    """Section 2 without its NEGATIVE statements (contract v1.10 #2), which must never serve as a
    verbatim quote: every row of the "| Rejected | Why |" table (also the rows that continue it
    after a paragraph interrupts it), the "Banned until it actually runs" column of the
    Permitted/Banned table (the "Permitted today" column stays quotable), and every
    "Still NOT confirmed ..." sentence. A table's mode ends at the next sub-heading or table header."""
    out, mode, drop_cols = [], None, set()
    lines = text.splitlines()
    for i, line in enumerate(lines):
        st = line.strip()
        if st.startswith("#"):
            mode, drop_cols = None, set()
            out.append(line)
            continue
        if st.startswith("|"):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if _TABLE_SEP.match(nxt) and not _TABLE_SEP.match(line):   # a header row starts a table
                cells = [_EMPH.sub("", c).strip().lower() for c in _cells(line)]
                if cells and cells[0] == "rejected":
                    mode, drop_cols = "rejected", set()
                else:
                    drop_cols = {j for j, c in enumerate(cells) if c.startswith("banned until")}
                    mode = "columns" if drop_cols else None
            if mode == "rejected":
                continue
            if mode == "columns":
                keep = [c for j, c in enumerate(_cells(line)) if j not in drop_cols]
                out.append("| " + " | ".join(keep) + " |")
                continue
        elif mode == "columns" and st:
            mode, drop_cols = None, set()
        out.append(line)
    return _STILL_NOT.sub(" ", quote_norm("\n".join(out)))


def section2_norm(path: str | None = None) -> str:
    secs = ledger_sections(path)
    if "2" not in secs:
        raise ValueError("ledger has no '## 2.' section: %s" % (path or ledger_path()))
    return T.ws_norm(section2_positive(secs["2"]))


# ---------------------------------------------------------------------------------------------
# Bans (ledger section 3)
# ---------------------------------------------------------------------------------------------

_PLURAL_TAIL = r"(?:['’]s|s|es)?"


def _term_rx(term: str):
    flags = 0 if (len(term) <= 4 and re.search(r"[A-Z]", term)) else re.I
    parts = [re.escape(p) for p in re.split(r"\s*\.\.\.\s*|\s*…\s*", term.strip())]
    body = r".{0,40}?".join(parts)
    body = re.sub(r"(?:\\[ ]|\s)+", r"\\s+", body)
    return re.compile(r"(?<!\w)%s%s(?!\w)" % (body, _PLURAL_TAIL), flags)


def _fallback_bans(path: str) -> list:
    """Bold spans in the first cell of section 3's tables, split on commas."""
    secs = ledger_sections(path)
    body = next((v for k, v in secs.items() if re.search(r"^##\s+%s\.\s*Prohibitions" % k, v, re.I)), "")
    terms = []
    for line in body.splitlines():
        if not line.startswith("|") or "---" in line:
            continue
        cell = line.strip("|").split("|")[0]
        for span in re.findall(r"\*\*(.+?)\*\*", cell):
            for item in ([span] if "(" in span else span.split(",")):
                item = item.strip().strip("\"“”")
                if 2 <= len(item) <= 60 and len(item.split()) <= 4:
                    terms.append(item)
    return [{"term": t, "kind": "BAN"} for t in dict.fromkeys(terms)]


_BANS_CACHE: dict = {}


def load_bans(path: str | None = None) -> list:
    """[{term, rx}] for every literal BAN the ledger's prohibitions name (CHECK rows are
    conditions no literal scan can decide, so they are not used here)."""
    p = path or ledger_path()
    if p in _BANS_CACHE:
        return _BANS_CACHE[p]
    try:
        raw = _fallback_bans(p)
    except Exception as e:
        warn("could not read bans from the ledger (%s)" % e)
        raw = []
    out = []
    for b in raw:
        if b.get("kind", "BAN") != "BAN":
            continue
        term = str(b.get("term") or "").strip()
        if not term:
            continue
        out.append({"term": term, "rx": _term_rx(term)})
    _BANS_CACHE[p] = out
    return out


def banned_terms_in(text: str, bans: list) -> list:
    return [b["term"] for b in bans if text and b["rx"].search(text)]


_CAP_CACHE: dict = {}


def load_capability_bans(prof: dict | None = None) -> list:
    """[{term, rx}] for profile.json "capability_bans" (contract v1.10 #1): the section-3 terms that
    name a CAPABILITY the user lacks (a language, a platform, a duty never held ...). Only these
    make a requirement absent in code. Section 3's wording rules (adjectives such as "world-class",
    framing traps, words never to use) are rules for writing a CV; they never decide whether a
    requirement is met.
    Regexes come from _term_rx."""
    terms = [str(t).strip() for t in ((prof or profile()).get("capability_bans") or []) if str(t).strip()]
    key = tuple(terms)
    if key in _CAP_CACHE:
        return _CAP_CACHE[key]
    out = []
    for term in dict.fromkeys(terms):
        rx = None
        if term == "Go":      # the language, never "Go-to-market" or "go-live"
            rx = re.compile(r"(?<![\w.#+-])Go(?![\w#+-])")
        elif term.lower() in ("hiring", "recruiting", "recruitment"):
            # "We're hiring a Team Lead" describes the company, not a duty of the role
            rx = re.compile(r"(?<!we're )(?<!we’re )(?<!we are )(?<!is )(?<!are )(?<!now )\b%s\b" % re.escape(term), re.I)
        out.append({"term": term, "rx": rx or _term_rx(term)})
    _CAP_CACHE[key] = out
    return out


# A requirement may offer the banned capability as one choice among others (v1.10 #1, scoped by
# v1.10.1): "PostgreSQL, Cassandra or Neo4j", "PostgreSQL/Neo4j", "Apex / Grails / Python / Java or
# any other", "Python, Haskell, etc", or a parenthesised example list "databases (PostgreSQL, Neo4j)".
# Only the list the banned term itself belongs to counts: an "or" elsewhere in the sentence ("Haskell;
# Docker or Kubernetes is a plus", "Apex and SAP, building REST APIs or GraphQL") never rescues it, and a list
# item must be a short name (1-3 words, not opening with a generic word such as "building").
_TECH_TOKEN = re.compile(r"[A-Za-z][\w.+#-]*[\w+#]|[A-Za-z]")
# Words that never name a technology on their own, so they never count as "another option".
_GENERIC = frozenset("""
a an and any are as at be bachelor bachelors background backend bonus by can cloud code deep degree
demonstrated design designing develop developing development e.g eg engineering engineers etc excellent
experience experienced expert expertise familiarity familiar following for from frontend good hands hands-on
have in including is it its knowledge languages language least like major must nice of on one or other our
plus preferred proficiency proficient proven required requirements similar skills solid strong such the
these this to understanding using we with work working years you your advantage ability modern relevant
platform platforms framework frameworks environment environments infrastructure architecture architectures
system systems service services solution solutions application applications tool tools technology
technologies product products project projects production team teams data model models building build
built training managing management leading lead mobile web software stack area areas capabilities
ai ml llm llms genai api apis saas b2b sdk ci cd ui ux qa it devops sre
researcher researchers scientist scientists applied access keys more includes include polyglot
cloud-based cloud-native multi-db relational non-relational
""".split())
_LIST_SEP = re.compile(r"(\s*,\s*(?:or|and/or|או)\s+|\s*,\s*|\s*/\s*|\s+or\s+|\s+and/or\s+|\s+או\s+)", re.I)
_LEAD_IN = re.compile(r"^(?:e\.\s?g\.?|eg\.|i\.e\.?|such as|like|including|incl\.?|כגון|למשל)\s+", re.I)
_ETC = re.compile(r"\s*,?\s*(?:etc\.?|and so on|and more|or similar|or equivalent|or any other.*|וכו['׳]?|וכדומה)$", re.I)
_ALT_ITEM = re.compile(r"^(?:etc\.?|any other\b.*|other\b.*|similar\b.*|equivalent\b.*)$", re.I)


def _clause(text: str, a: int, b: int) -> tuple:
    """(start, end) of the clause around [a, b): bounded by ; : ! ? or a sentence '.', never by the
    dots in Vue.js, Node.js or e.g."""
    def boundary(i: int) -> bool:
        ch = text[i]
        if ch in ";:!?\n":
            return True
        if ch == ".":
            nxt = text[i + 1:i + 2]
            prev = text[max(0, i - 4):i].lower()
            return (not nxt or nxt.isspace()) and not re.search(r"(?:\be\.g|\bi\.e|\betc|\bincl|\beg)$", prev)
        return False
    s0 = a
    while s0 > 0 and not boundary(s0 - 1):
        s0 -= 1
    e0 = b
    while e0 < len(text) and not boundary(e0):
        e0 += 1
    return s0, e0


def _short_item(item: str) -> bool:
    words = re.findall(r"[\w+#.-]+", item)
    return 1 <= len(words) <= 3 and words[0].lower() not in _GENERIC and not all(w.lower() in _GENERIC for w in words)


def _paren_group(text: str, a: int, b: int):
    """The inside of the innermost ( ... ) holding [a, b) when it is a list, else None."""
    o = text.rfind("(", 0, a)
    if o < 0 or ")" in text[o:a]:
        return None
    c = text.find(")", b)
    if c < 0 or "(" in text[b:c]:
        return None
    inner = text[o + 1:c]
    return (o + 1, c) if re.search(r",|/|\sor\s", inner) else None


_QUALIFIER = re.compile(r"\s*\((?:required|must|mandatory|preferred|a plus|an advantage|advantage|optional)\)\s*$", re.I)
# A clause that makes what it names optional: "Haskell is a plus", "Elixir experience is an advantage".
_OPTIONAL = re.compile(r"\b(?:is|are|would be)\s+(?:a\s+(?:big\s+|strong\s+|huge\s+)?plus|an?\s+(?:big\s+|strong\s+)?advantage|"
                       r"nice[\s-]to[\s-]have|preferred|a\s+bonus)\b|\bnice[\s-]to[\s-]have\b|\bas\s+an?\s+(?:plus|advantage)\b|"
                       r"\bpreferabl[ye]\b|\bideally\b|\bpreferred\b", re.I)


def _edge_name(seg: str, first: bool) -> str:
    """The 1-3 non-generic words a list's outer item contributes: the trailing ones of the first item
    ("Experience with AWS" -> "AWS", "using Python (required)" -> "Python"), the leading ones of the
    last ("Neo4j experience" -> "Neo4j")."""
    seg = _QUALIFIER.sub("", seg)
    words = re.findall(r"[\w+#.-]+", seg.strip().rstrip(".)"))
    run = []
    for w in (words if first else reversed(words)):
        # a capitalised word may be generic on its own and still belong to a name ("Amazon Web Services")
        if len(run) == 3 or (w.lower() in _GENERIC and not w[:1].isupper()):
            break
        run.append(w)
    if not first:
        run.reverse()
    while run and run[0].lower() in _GENERIC:       # a name never starts with a generic word ("Experience With AWS")
        run.pop(0)
    name = " ".join(run)
    return name if name and seg.strip().rstrip(".)").endswith(name) or (first and name and seg.strip().startswith(name)) else ""


def _split_items(text: str, s0: int, e0: int) -> list:
    """[(start, end, connector_before)] for the list items of text[s0:e0]."""
    out, pos, conn = [], s0, None
    for m in _LIST_SEP.finditer(text, s0, e0):
        out.append((pos, m.start(), conn))
        conn = m.group(1).strip().lower() or ","
        pos = m.end()
    out.append((pos, e0, conn))
    return out


def _is_alt(conn) -> bool:
    return conn is not None and conn != ","


def _alt_options(text: str, a: int, b: int, spans: list):
    """The other options in the alternatives list that holds the banned span [a, b), or None when
    the span sits in no such list."""
    def banned(s, e):
        return any(x < e and s < y for x, y in spans)

    def clean(s, e):
        seg = text[s:e].strip()
        seg = _LEAD_IN.sub("", seg)
        seg = _ETC.sub("", seg).strip(" .)([]")
        return seg

    pg = _paren_group(text, a, b)
    if pg:
        items = _split_items(text, *pg)
        opts = [clean(s, e) for s, e, _ in items if not banned(s, e)]
        return [o for o in opts if o and _short_item(o)]
    s0, e0 = _clause(text, a, b)
    items = _split_items(text, s0, e0)
    k = next((i for i, (s, e, _) in enumerate(items) if s <= a and b <= e), None)
    if k is None:
        return None
    ks, ke, _ = items[k]
    lead = text[ks:a].strip()
    tail = text[b:ke].strip()
    whole = _short_item(clean(ks, ke))       # "Unreal Engine", "Amazon Web Services": a short name
    left_ok = not lead or bool(_LEAD_IN.match(lead + " ")) or whole
    right_ok = not tail or bool(_ETC.fullmatch(" " + tail) or _ETC.match(tail)) or whole
    i = j = k
    while right_ok and j + 1 < len(items):
        s, e, c = items[j + 1]
        item = clean(s, e)
        if not (item and (_short_item(item) or banned(s, e))) and not _ALT_ITEM.match(text[s:e].strip()):
            name = _edge_name(text[s:e], first=True)      # "Neo4j experience" -> "Neo4j"
            pos = text.find(name, s, e) if name else -1
            if pos >= 0:
                j += 1
                items[j] = (pos, pos + len(name), c)
            break
        j += 1
        if _ALT_ITEM.match(text[s:e].strip()):
            break
    while left_ok and i - 1 >= 0:
        s, e, c = items[i - 1]
        item = clean(s, e)
        if not (item and (_short_item(item) or banned(s, e))):
            name = _edge_name(text[s:e], first=False)     # "Experience with AWS" -> "AWS"
            pos = text.rfind(name, s, e) if name else -1
            if pos >= 0:
                i -= 1
                items[i] = (pos, pos + len(name), c)
            break
        i -= 1
    group = items[i:j + 1]
    if len(group) < 2:
        return None
    conns = [c for _, _, c in group[1:]]
    has_etc = any(_ALT_ITEM.match(text[s:e].strip()) or _ETC.search(text[s:e]) for s, e, _ in group)
    one_of = re.search(r"(?:one or more|at least one|any one|any|one)\s+of\s+(?:the\s+)?(?:following|these)[^:]*:\s*$",
                       text[max(0, s0 - 120):s0], re.I)  # "one or more of the following: A, B, C"
    if not any(_is_alt(c) for c in conns) and not has_etc and not one_of:
        return None                                    # "A, B, C": a conjunction list, every item needed
    if not (_is_alt(conns[-1]) or has_etc or one_of):
        # "Node, Cassandra or Postgres, Kubernetes": only the run joined by "or" / "/" holds alternatives.
        lo = hi = k - i
        while lo - 1 >= 0 and _is_alt(group[lo][2]):
            lo -= 1
        while hi + 1 < len(group) and _is_alt(group[hi + 1][2]):
            hi += 1
        group = group[lo:hi + 1]
        if len(group) < 2:
            return None
    opts = []
    for s, e, _ in group:
        if banned(s, e) or _ALT_ITEM.match(text[s:e].strip()):
            continue
        o = clean(s, e)
        if o and _short_item(o):
            opts.append(o)
    return opts


_ALIASES = {"amazon web services": ("aws",), "aws": ("amazon web services",),
            "postgres": ("postgresql",), "postgresql": ("postgres",), "k8s": ("kubernetes",),
            "kubernetes": ("k8s",), "node": ("node.js", "nodejs"), "nodejs": ("node.js",), "node.js": ("nodejs",),
            "js": ("javascript",), "ts": ("typescript",), "react.js": ("react",), "reactjs": ("react",)}


def _names(quote: str, option: str) -> bool:
    for opt in (option,) + _ALIASES.get(option.strip().lower(), ()):
        body = r"[\s-]+".join(re.escape(w) for w in re.split(r"[\s-]+", opt.strip()) if w)
        if body and re.search(r"(?<!\w)%s(?!\w)" % body, quote, re.I):
            return True
    return False


def capability_verdict(text: str, quote: str, caps: list) -> tuple:
    """(hit_terms, keep, alternatives_offered) for the ad's requirement text (never the model's
    req_short). No hit -> keep. Otherwise a `confirmed` survives only when EVERY banned term sits in
    a list of alternatives (see _alt_options) and the quote itself names (case-insensitive, word
    boundary) another option from that same list."""
    text = text or ""
    hits, spans = [], []
    for b in caps:
        found = list(b["rx"].finditer(text))
        if found:
            hits.append(b["term"])
            spans.extend((m.start(), m.end()) for m in found)
    if not hits:
        return [], True, False
    q = quote or ""
    keep, alt = True, False
    for a, b in spans:
        s0, e0 = _clause(text, a, b)
        commas = [s0 + m.end() for m in re.finditer(r",", text[s0:a])]
        c0 = commas[-1] if commas else s0        # the comma-delimited part that holds the term
        c1 = text.find(",", b, e0)
        if _OPTIONAL.search(text[c0:(c1 if c1 >= 0 else e0)]):   # "...; Elixir experience is a plus"
            continue
        opts = _alt_options(text, a, b, spans)
        if opts is None:
            keep = False
            continue
        alt = True
        if not any(_names(q, o) for o in opts):
            keep = False
    return hits, keep, alt


# ---------------------------------------------------------------------------------------------
# Requirements (reqparse.parse_requirements, plus fragments for ads whose structure was flattened)
# ---------------------------------------------------------------------------------------------

_REQ_WORDS = re.compile(
    r"\b(?:experience|experienced|years?|knowledge|familiar|familiarity|proficien\w*|degree|b\.?sc|"
    r"understanding|hands-on|background|ability|skills?|expertise|track record|must|required|"
    r"advantage|plus)\b|ניסיון|ידע|היכרות|שנות|יתרון|חובה|תואר", re.I)
_BULLET = re.compile(r"^\s*(?:[-*•‣●▪–—·o]\s+|\d+[.)]\s+)")


# Contract v1.10 #3: what an ad offers or says about the company is not a requirement.
# v1.13: an offer heading may open with "the", "our" or "your" ("The perks:", "Our benefits"), and
# "You'll get" / "What you get" are offer headings too.
_OFFER_HEAD = re.compile(
    r"^(?:(?:the|our|your)\s+)?(?:what\s+(?:we|you(?:['’]ll| will))\s+(?:offer|get)|we\s+offer|what\s+you\s+get|"
    r"you(?:['’]ll|\s+will)\s+get|what['’]?s\s+in\s+it\s+for\s+you|"
    r"(?:compensation\s*(?:&|and)\s*)?benefits?(?:\s*(?:&|and)\s*perks)?|perks(?:\s*(?:&|and)\s*benefits)?|"
    r"compensation(?:\s+and\s+benefits)?|why\s+join(?:\s+us)?|why\s+(?:you['’]ll\s+love|work\s+(?:with|at|for))\b.*|"
    r"why\s+[\w.&'’-]+(?:\s+[\w.&'’-]+)?\s*\?|joining\s+.+|about\s+us|about\s+the\s+company|"
    r"about\s+(?!you\b|the\b|this\b|our\b|role\b|position\b|team\b|job\b)[\w.&'’-]+|who\s+[\w.&'’-]+\s+is|"
    r"life\s+at\s+.+|our\s+(?:values|culture|benefits|perks)|the\s+.+\s+ways\s+of\s+working|follow\s+us\b.*)$",
    re.I)
_OFFER_LINE = re.compile(
    r"(?<!\w)(?:salary|salaries|(?<!private\s)equity|stock\s+options?|compensation\s+package|"
    r"(?:health|life|medical|dental|pension)\s+insurance|insurance\s+(?:plan|coverage|policy|with)|"
    r"perks?|benefits(?!\s+(?:of|to)\b)|hybrid\s+work|linked\W{0,3}in\W+life|glassdoor|more\s+might\s+come)(?!\w)",
    re.I)
# v1.13: offers whose words do not touch ("Hybrid, flexible work policy", "Private health
# (and dental) insurance", "Work model : Hybrid", "Flexible work schedule", "Benefits of
# working with us include"). Like _OFFER_LINE they yield to _REQ_WORDS. They remove a parsed line
# (non_requirement_reason), never a line of the ad itself, so the ad's paragraph breaks, which
# parse_requirements reads, stay as they were.
_OFFER_WIDE = re.compile(
    r"(?<!\w)(?:(?:health|life|medical|dental|pension)\b[^.\n]{0,30}?\binsurance|benefits\s+of\s+(?:working|joining)|"
    r"hybrid[\s,/&-]+(?:(?:and|flexible|remote|office)[\s,/&-]+){0,2}(?:work(?:ing)?|model|schedule|policy|arrangement)|"
    r"hybrid\s+(?:role|position)\s+(?:based|located)|work(?:ing)?\s+(?:model|mode|arrangement)\s*:?\s*(?:hybrid|remote)|"
    r"flexible\s+work(?:ing)?)(?!\w)", re.I)
# A non-bullet line that introduces a list of what the company gives ("Benefits of working with us
# include", "We offer perks such as:") takes the list right under it along (its bullets, up to the
# first other line). Only benefits, perks or "we offer" open such a list: "What does the day-to-day
# of an Equity Analyst look like:" names equity and still introduces duties.
_OFFER_INTRO = re.compile(r"(?:\binclud(?:e|es|ing)|\bsuch\s+as|:)\s*$", re.I)
# "you'll get to:" introduces duties ("you'll get to lead ..."), never a list of perks.
_OFFER_INTRO_WORDS = re.compile(r"\b(?:benefits|perks?|we\s+(?:offer|provide)|you(?:['’]ll|\s+will)\s+(?:get(?!\s+to\b)|enjoy))\b",
                                re.I)


def _offer_intro(line: str) -> bool:
    """A non-bullet line whose LAST sentence introduces a list of what the company gives. Only the
    last sentence counts: "We offer hybrid work and perks. What you'll need:" introduces requirements."""
    s = line.strip()
    if not s or _BULLET.match(line) or _REQ_WORDS.search(line):
        return False
    last = re.split(r"(?<=[.!?])\s+", s)[-1]
    if re.search(r"\bget\s+to\b", last, re.I):          # "... and you'll get to:" lists duties
        return False
    return bool(_OFFER_INTRO.search(last) and _OFFER_INTRO_WORDS.search(last)
                and (_OFFER_LINE.search(last) or _OFFER_WIDE.search(last)))
_HEAD_STRIP = re.compile(r"^[\s#>*_﻿​]+|[\s*_:﻿​]+$")
_ROLE_START = re.compile(r"^(?:we\s+are\s+(?:looking|seeking|hiring)|we['’]re\s+(?:looking|seeking|hiring)|"
                         r"as\s+an?\s|in\s+this\s+role|the\s+role\b|your\s+role\b|you\s+will\b)", re.I)


def _heading_text(line: str):
    """The text of a heading-shaped line (short, not a bullet, no sentence end), else None."""
    if _BULLET.match(line):
        return None
    t = T.ws_norm(_HEAD_STRIP.sub("", line))
    if not t or len(t) > 60 or len(t.split()) > 8 or re.search(r"[.;,]$", t):
        return None
    return t


def drop_offer_text(jd: str) -> tuple:
    """(kept_text, dropped_lines): the ad without the lines under an offer/company heading ("What
    we offer", "Benefits", "Perks", "Why join", "Why <Company>?", "About us", "About the company",
    "About <Company>", "Follow us", ...) up to the next heading, and without any line that names
    salary, equity, stock options, insurance, perks, benefits, hybrid work, a LinkedIn life page,
    Glassdoor or "more might come".
    v1.13: a non-bullet offer line (_OFFER_LINE or _OFFER_WIDE) that introduces a list ("Benefits
    of working with us include", "... such as:") drops that list too: the bullets and blank lines
    right under it, up to the first other line."""
    kept, dropped, skipping, in_list = [], [], False, False
    for line in (jd or "").splitlines():
        if in_list:
            if not line.strip():
                continue
            if _BULLET.match(line) and not _REQ_WORDS.search(line):
                dropped.append(line.strip())
                continue
            in_list = False                   # a bullet that asks for experience is no perk: the list ends
        head = _heading_text(line)
        if head is not None:
            skipping = bool(_OFFER_HEAD.match(head))
            if skipping:
                dropped.append(line.strip())
                continue
        if skipping and _ROLE_START.match(line.strip()):
            skipping = False                  # "About Acme" ... "We are looking for a Team Lead to ..."
        offer_line = bool(line.strip() and _OFFER_LINE.search(line) and not _REQ_WORDS.search(line))
        if not skipping and _offer_intro(line):
            dropped.append(line.strip())
            in_list = True
            continue
        if skipping or offer_line:            # a line that asks for experience/knowledge is a requirement
            if line.strip():
                dropped.append(line.strip())
            continue
        kept.append(line)
    return "\n".join(kept), dropped


# v1.13: ad text that is never a requirement, decided in code from the ad's own words and layout
# (the model's req_short is never read). Each rule is narrow: a real requirement must never go.
# - A section heading: a known heading phrase on a line of its own ("Nice to have", "What You'll
#   Bring", "About the Role"), anywhere; or any other heading-shaped line (at most 8 words and 60
#   characters, no requirement word, no years figure, no technology-shaped token) that stands as
#   its own paragraph: a blank line (or the ad's start) before it, a blank line or a list right
#   after it, and a list or a prose paragraph (12+ words) as the next text. The text before that
#   blank must be a bulleted item or a heading (or nothing): after an unbulleted line the line may
#   be an item of an unbulleted list ("Kafka", blank, "Working with AI"), so it stays.
#   So "Working with AI" between a bulleted list and a paragraph is a heading; "Working with
#   AI" right under "Nice to have:", as a bullet, or among unbulleted items, is a requirement.
# - An equal-opportunity statement, or the "apply even if you don't meet 100% of the requirements"
#   encouragement.
# - Years that are company history ("15+ years since starting the company"), and a years figure the
#   ad's years sweep found inside prose with no requirement context (experience, "years of / in /
#   as ...", knowledge ...). A years figure on its own bullet or requirement line keeps counting.
_REQ_TERMS = re.compile(   # _REQ_WORDS without "years": what makes a line ask for something
    r"\b(?:experience|experienced|knowledge|familiar|familiarity|proficien\w*|degree|b\.?sc|"
    r"understanding|hands-on|background|ability|skills?|expertise|track record|must|required|"
    r"advantage|plus)\b|ניסיון|ידע|היכרות|שנות|יתרון|חובה|תואר", re.I)
_YEARS_FIG = re.compile(r"\d{1,2}\s*\+?\s*years?(?!\w)", re.I)          # reqparse.YEARS_CLAIM's shape
# "of growth / success / operations" is company history only where the clause ends there ("20 years
# of growth,"): "5+ years of operations management", "3+ years of success selling SaaS" and "4+ years
# of growth marketing" ask for years.
_YEARS_BLURB = re.compile(r"\d{1,2}\s*\+?\s*years?\s+(?:since|ago|old\b|in\s+a\s+row|in\s+business|"
                          r"of\s+(?:history|innovation|excellence)|"
                          r"of\s+(?:growth|success|operations?)(?=\s*(?:[,.;:!)]|$|and\b|we\b)))", re.I)
# A years figure in a sentence addressed to the candidate ("You've spent 5+ years shipping ...") is a
# requirement context; company history speaks of the company.
_YEARS_YOU = re.compile(r"\byou(?:['’](?:ve|re|ll|d))?\b|\byour\b", re.I)
_YEARS_CTX = re.compile(
    r"(?:at\s+least|minimum(?:\s+of)?|min\.?)\s*\d{1,2}\s*\+?\s*years?|"
    r"\b(?:lead|leading|led|manag\w*|work\w*|build\w*|develop\w*|design\w*|cod(?:e|ed|ing)|programm\w*|"
    r"engineer\w*)\b[^.;:]{0,60}?\d{1,2}\s*\+?\s*years?|"
    r"\d{1,2}\s*\+?\s*(?:[-–]|to)?\s*(?:\d{1,2}\s*\+?\s*)?years?['’]?\s*\+?\s*(?:\(|of\b|in\b|as\b|at\b|with\b|on\b|"
    r"leading|managing|working|building|developing|designing|writing|coding|programming|hands|professional|"
    r"industry|relevant|proven|practical|commercial|production|software|engineering|technical|team|people|"
    r"management|leadership|minimum|min\b|or\s+(?:more|above|longer)|post)", re.I)
_TECHY = re.compile(r"\d|\w[.#+]\w|(?<!\w)\.[A-Za-z]|\w(?:\+\+|#)|[a-z][A-Z]")
_SECTION_HEAD = re.compile(
    r"^(?:(?:the|our|your|key|main|core|additional|preferred|required|minimum|basic)\s+)?(?:"
    r"requirements?|qualifications?|responsibilities|duties|skills|"
    r"(?:requirements?|qualifications?|skills)\s+(?:and|&)\s+(?:skills|experience|qualifications)|"
    r"responsibilities\s+(?:and|&)\s+(?:requirements|qualifications)|"
    r"(?:job\s+|role\s+|position\s+)?(?:description|overview|summary|details)|"
    r"(?:must|nice|good|great)[\s-]+to[\s-]+haves?(?:\s+skills)?|must[\s-]+haves?|"
    r"(?:bonus|extra)\s+points?(?:\s+(?:for|if\s+you\s+have))?|(?:big\s+|huge\s+|an?\s+)?(?:advantages?|pluses?|bonus)|"
    r"about\s+(?:the\s+)?(?:role|position|job|team|you|opportunity)|"
    r"(?:who|what)\s+(?:you\s+are|we['’]re\s+looking\s+for|we\s+are\s+looking\s+for|we\s+need|you\s+bring|"
    r"you\s+need|you\s+have|we\s+expect(?:\s+from\s+you)?|you(?:['’]ll|\s+will)\s+(?:do|bring|need|be\s+doing)|"
    r"success\s+looks\s+like|skills\s+do\s+i\s+need|(?:am\s+i|will\s+i|will\s+you|are\s+you)\s+(?:going\s+to\s+)?do(?:ing)?)|"
    r"role|team|opportunity|day[\s-]to[\s-]day|impact|mission|a\s+day\s+in\s+the\s+life|key\s+collaborators)$", re.I)
_EEO = re.compile(
    r"\bequal[\s-]+(?:employment[\s-]+)?opportunit(?:y|ies)\b|\bEEOC?\b|\baffirmative[\s-]+action\b|"
    r"\b(?:regardless|irrespective)\s+of\s+(?:their\s+|your\s+|an?\s+)?(?:race|colou?r|religion|creed|sex|gender|"
    r"age|ancestry|national\s+origin|ethnicity|sexual\s+orientation|disabilit\w+|marital|veteran)|"
    r"\bwithout\s+regard\s+to\s+(?:race|colou?r|religion|sex|gender|age|national\s+origin|disabilit\w+)|"
    r"\breasonable\s+accommodations?\b|\bprotected\s+(?:veteran|characteristic|class|status)|"
    r"\bwe\s+(?:celebrate|embrace|value)\s+(?:diversity|difference)|"
    r"לנשים\s+ו(?:ל)?גברים\s+כאחד|לגברים\s+ו(?:ל)?נשים\s+כאחד", re.I)
_ENCOURAGE = re.compile(
    r"\b(?:don['’]?t|do\s+not|doesn['’]?t|does\s+not|won['’]?t)\s+(?:(?:fully|perfectly|exactly|necessarily|"
    r"completely)\s+)?(?:meet|match|fit|tick|check|satisfy)\s+(?:100\s*%|all\b|every\b|each\b|everything\b)|"
    r"\b(?:doesn['’]?t|does\s+not|don['’]?t|do\s+not)\s+(?:fully|perfectly|exactly|100\s*%)\s+(?:meet|match|fit|align)|"
    r"\bnot\s+everyone\s+(?:will\s+)?(?:meet|match|have|tick|check)\b|\bimpost[eo]r\s+syndrome\b|"
    r"\bnot\s+about\s+(?:check\s*-?lists|ticking\s+(?:all\s+the\s+)?boxes)|\bnobody['’]?s\s+perfect\b|"
    r"\b(?:encourage|urge|invite)\s+you\s+to\s+apply\b|\bapply\s+anyway\b", re.I)


# A short line right under a heading that asks for qualifications ("Requirements:", "Nice to have",
# "Who you are", "What you'll need:") is the first requirement, not a sub-heading: sub-headings sit
# under duty headings ("Responsibilities", "What you'll do").
_QUAL_HEAD = re.compile(
    r"^(?:(?:the|our|your|key|main|core|additional|preferred|required|minimum|basic)\s+)?(?:"
    r"requirements?|qualifications?|skills|(?:requirements?|qualifications?|skills)\s+(?:and|&)\s+"
    r"(?:skills|experience|qualifications)|(?:must|nice|good|great)[\s-]+to[\s-]+haves?(?:\s+skills)?|must[\s-]+haves?|"
    r"(?:bonus|extra)\s+points?(?:\s+(?:for|if\s+you\s+have))?|(?:big\s+|huge\s+|an?\s+)?(?:advantages?|pluses?|bonus)|"
    r"about\s+you|(?:who|what)\s+(?:you\s+are|we['’]re\s+looking\s+for|we\s+are\s+looking\s+for|we\s+need|you\s+bring|"
    r"you\s+need|you\s+have|we\s+expect(?:\s+from\s+you)?|you(?:['’]ll|\s+will)\s+(?:bring|need)|skills\s+do\s+i\s+need))$",
    re.I)
_QUAL_CUE = re.compile(r"\b(?:requir\w*|qualifi\w*|need|bring|must|looking\s+for|ideal\s+candidate|expect\w*|"
                       r"skills|you\s+have|you['’]ll\s+have|advantage\w*|nice\s+to\s+have)\b", re.I)
# A language, a degree or a clearance on a line of its own is a requirement ("Fluent Hebrew and English").
_REQ_NOUNS = re.compile(
    r"\b(?:hebrew|english|arabic|russian|french|german|spanish|portuguese|italian|mandarin|chinese|japanese|"
    r"korean|hindi|dutch|turkish|polish|ukrainian|bachelor\w*|master['’]?s|mba|ph\.?d|diploma|clearance|"
    r"certifi\w*)\b|עברית|אנגלית|ערבית|רוסית", re.I)
# A list of names ("Kafka, Redis and Postgres", "Python or Ruby", "AWS/Heroku") is a requirement; a heading
# joins two phrases with "and" / "&" at most ("Mentoring and leadership", "Release & Delivery").
_NAME_LIST = re.compile(r"[\w.+#-]+(?:(?:\s*[,/]\s*(?:(?:and|or)\s+)?|\s+or\s+|\s+and\s+)[\w.+#-]+)+", re.I)


def _name_list(core: str) -> bool:
    return bool(_NAME_LIST.fullmatch(core) and re.search(r"[,/]|\bor\b", core, re.I))


def _head_core(line: str):
    """A non-bullet line's text without the marks around it (emoji, #, *, BOM, a closing ':' / '?' /
    '!'), else None."""
    if _BULLET.match(line):
        return None
    t = T.ws_norm(line.translate(T._TRANSLATE))
    t = re.sub(r"[^\w)]+$", "", re.sub(r"^[\W_]+", "", t))
    return t or None


def _standalone_heading(lines: list, i: int) -> bool:
    """lines[i] is heading-shaped and stands as its own paragraph above a list or prose (see above)."""
    line = lines[i]
    core = _head_core(line)
    head = _heading_text(line)
    if head is None or not core or _REQ_TERMS.search(core) or _YEARS_FIG.search(core) \
            or _TECHY.search(core) or _TECHY.search(head) or _REQ_NOUNS.search(core) or _name_list(core):
        return False                                    # _TECHY on `head` too: _head_core cuts "C++" to "C"
    if i > 0 and lines[i - 1].strip():
        return False                                    # a list member or a wrapped line
    if i + 1 >= len(lines) or (lines[i + 1].strip() and not _BULLET.match(lines[i + 1])):
        return False
    nxt = next((x for x in lines[i + 1:] if x.strip()), None)
    if nxt is None or not (_BULLET.match(nxt) or len(nxt.split()) >= 12):
        return False
    prev = next((x for x in reversed(lines[:i]) if x.strip()), None)
    if prev is not None and not _BULLET.match(prev) and not prev.rstrip().endswith(":") \
            and not _SECTION_HEAD.match(_head_core(prev) or ""):
        return False                                    # maybe an item of an unbulleted list
    if prev is not None and not _BULLET.match(prev):
        pc = _head_core(prev) or ""
        if _QUAL_HEAD.match(pc) or (prev.rstrip().endswith(":") and _QUAL_CUE.search(prev)):
            return False                                # the first item under "Requirements:" / "Nice to have"
    return True


def _heading_keys(text: str) -> dict:
    """{_req_key(line): reason} for the heading lines of an ad (already without its offer text)."""
    lines = (text or "").splitlines()
    out = {}
    for i, line in enumerate(lines):
        core = _head_core(line) if line.strip() else None
        if not core:
            continue
        if _SECTION_HEAD.match(core):
            out[_req_key(line)] = "section heading"
        elif _standalone_heading(lines, i):
            out[_req_key(line)] = "heading"
    return out


def _line_keys(text: str) -> set:
    """_req_key of every line of the ad (a bullet without its mark, a wrapped bullet joined the way
    coverage.parse_requirements joins it): a requirement whose text is one of these is a whole line."""
    out, last = set(), None
    for raw in (text or "").splitlines():
        if last is not None and raw[:1] in " \t" and raw.strip() and not _BULLET.match(raw):
            last = last + " " + raw.strip()
            out.add(_req_key(last))
            continue
        body = _BULLET.sub("", raw, count=1)
        out.add(_req_key(body))
        last = body if _BULLET.match(raw) else None
    out.discard("")
    return out


def non_requirement_reason(text: str, kind: str = "", line_keys=None, heads=None):
    """Why one parsed requirement is not a requirement (v1.13), else None. `heads` is the ad's
    _heading_keys, `line_keys` its _line_keys (None: the ad's lines are unknown, so the years-context
    rule, which needs to know whether the text is a whole line, is skipped)."""
    t = text or ""
    k = _req_key(t)
    if heads and k in heads:
        return heads[k]
    if _ENCOURAGE.search(t):
        return "encouragement to apply"
    if _EEO.search(t) and not _REQ_TERMS.search(t):   # "Experience with EEO reporting" is asked for
        return "equal-opportunity statement"
    if _OFFER_WIDE.search(t) and not _REQ_WORDS.search(t):
        return "offer text"
    if _YEARS_FIG.search(t) and not _REQ_TERMS.search(t):
        if len(_YEARS_BLURB.findall(t)) == len(_YEARS_FIG.findall(t)):
            return "company history, not a years requirement"
        if line_keys is not None and k not in line_keys and not _YEARS_CTX.search(t) and not _YEARS_YOU.search(t):
            return "years figure without a requirement context"
    return None


def requirement_split(jd: str) -> tuple:
    """(kept, dropped) for a job ad, in ad order and without a cut: kept = the requirement texts;
    dropped = [(text, reason)] for every line the offer filter removed (contract v1.10 #3) and every
    parsed line the v1.13 rules reject (headings, equal-opportunity and encouragement paragraphs,
    company-history years)."""
    text, offer = drop_offer_text(jd or "")
    reqs = RP.parse_requirements(text)
    found = [(str(r.get("text") if isinstance(r, dict) else r).strip(),
              str(r.get("kind") or "") if isinstance(r, dict) else "") for r in reqs]
    if len(found) < 3:
        # An ad flattened to one line (HTML -> text collapses newlines): split on bullet glyphs
        # and sentence ends, and keep the fragments that read like requirements.
        frags = re.split(r"\s*[•●▪‣·]\s*|\n+|(?<=[.!?;])\s+(?=[A-Zא-ת])|\s+-\s+(?=[A-Z])", text)
        for f in frags:
            f = T.ws_norm(f).strip(" .;:-")
            if 3 <= len(f.split()) <= 60 and _REQ_WORDS.search(f):
                found.append((f, "fragment"))
    heads, lines = _heading_keys(text), _line_keys(text)
    seen, kept, dropped = set(), [], [(x, "offer or company text") for x in offer]
    for t, kind in found:
        k = t.lower()
        if not t or k in seen:
            continue
        seen.add(k)
        why = non_requirement_reason(t, kind, lines, heads)
        if kind == "closed" and not why:
            why = "closing section text"      # under Benefits / About us / Equal opportunities
        if why:
            dropped.append((t[:400], why))
        else:
            kept.append(t[:400])
    return kept, dropped


def requirements_from_jd(jd: str, limit: int = 30) -> list:
    """Requirement lines of a job ad as plain strings (at most `limit`). Offer and company-blurb
    lines (contract v1.10 #3) and the v1.13 non-requirements (requirement_split) are dropped BEFORE
    the cut, so they never push a qualification out."""
    return requirement_split(jd)[0][:limit]


def rejected_requirement(req: str, kept_keys: set, dropped: list) -> str | None:
    """reaudit (v1.13): the reason a stored requirement is one requirement_split now rejects, else
    None. Only a requirement that matches a rejected line of the job's own ad goes: its exact text,
    or (20+ characters) a part of a removed offer line. Anything the current split keeps, or that the
    ad no longer holds, stays."""
    k = _req_key(req)
    if not k or k in kept_keys:
        return None
    for text, why in dropped:
        dk = _req_key(_BULLET.sub("", text, count=1))
        if k == dk or (why == "offer or company text" and len(k) >= 20 and k in dk):
            return why
    return None


# ---------------------------------------------------------------------------------------------
# Fit
# ---------------------------------------------------------------------------------------------

ROLES = ("TL", "EM", "AI", "ARCH", "IC", "OTHER")


def _clamp01(v) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    if f != f:  # NaN
        return 0.0
    return max(0.0, min(1.0, f))


def level_key(level) -> str:
    s = str(level or "").strip().lower()
    for key, words in (("director", ("director", "vp", "svp", "evp", "vice president", "head", "cto")),
                       ("manager", ("manager", "management", "em", "מנהל")),
                       ("lead", ("lead", "leader", "tl", "ראש צוות")),
                       ("principal", ("principal", "architect", "distinguished", "ארכיטקט")),
                       ("staff", ("staff",)),
                       ("senior", ("senior", "sr", "בכיר"))):
        for w in words:
            if re.search(r"(?<![a-z])%s(?![a-z])" % re.escape(w), s):
                return key
    return s or "mid"


def positive_max(prof: dict | None = None) -> float:
    """P: the most the positive parts can add up to (best role + full stack + best level + full domain)."""
    w = (prof or profile())["weights"]
    return float(max(w["role"].values() or [0]) + w["stack"] + max(w["level"].values() or [0]) + w["domain"])


_LEADERSHIP_WORDS = re.compile(r"\b(?:lead|leader|head|director|manager|vp|chief|cto)\b|ראש|מנהל", re.I)


def fit0(labels: dict | None, family: dict | None = None, prof: dict | None = None) -> float:
    """The pre-check score, 0..100. Labels win; the title family fills what labels omit, and a label
    level worth no points ('other') gives way to the title's level ('Head of AI' is a director).
    An AI role that is not a leadership role (level not lead/manager/director/principal and no
    lead/head/director/manager word in the title) is weighted as a senior IC (v1.8).
    Location is not an input: it filters jobs (classify_job) but adds no points (v1.8)."""
    prof = prof or profile()
    w = prof["weights"]
    labels = labels or {}
    fam = family or {}
    role = str(labels.get("role") or "").upper() or prof["family_role"].get(fam.get("family", ""), "OTHER")
    lvl = level_key(labels.get("level") or fam.get("level"))
    if not w["level"].get(lvl) and w["level"].get(level_key(fam.get("level"))):
        lvl = level_key(fam.get("level"))
    title = str(labels.get("title_en") or fam.get("title") or "")
    if role == "AI" and lvl not in ("lead", "manager", "director", "principal") \
            and not _LEADERSHIP_WORDS.search(title):
        role = "IC"
    pos = (w["role"].get(role, 0)
           + w["stack"] * _clamp01(labels.get("stack_match"))
           + w["level"].get(lvl, 0)
           + w["domain"] * _clamp01(labels.get("domain_match")))
    top = positive_max(prof)
    v = (100.0 * pos / top if top > 0 else 0.0) \
        - w["blocker"] * len([b for b in (labels.get("blockers") or []) if str(b).strip()])
    return round(max(0.0, min(100.0, float(v))), 2)


def final_fit(f0, has_jd: bool, verify: dict | None, prof: dict | None = None) -> int | None:
    """Apply the strict-check share and the caps. None when there is no fit0 yet."""
    if f0 is None:
        return None
    prof = prof or profile()
    caps = prof["caps"]
    if verify and verify.get("items"):
        fit = round(float(f0) * (0.5 + 0.5 * float(verify.get("share_confirmed") or 0.0)))
        if verify.get("hard_gate_missing"):
            fit = min(fit, caps["hard_gate"])
    else:
        fit = min(round(float(f0)), caps.get("unverified", caps["no_jd"]))
    if not has_jd:
        fit = min(fit, caps["no_jd"])
    return int(max(0, min(100, fit)))


def bucket(fit, prof: dict | None = None) -> str | None:
    if fit is None:
        return None
    th = (prof or profile())["thresholds"]
    if fit >= th["strong"]:
        return "strong"
    if fit >= th["look"]:
        return "look"
    if fit >= th["stretch"]:
        return "stretch"
    return None


# ---------------------------------------------------------------------------------------------
# Quote audit
# ---------------------------------------------------------------------------------------------

VERDICTS = ("confirmed", "absent", "open5")


def _req_key(s) -> str:
    return T.ws_norm(re.sub(r"[^\w]+", " ", T.norm_text(s)))


def align_items(full_reqs: list, items: list) -> tuple:
    """Line the submitted items up against the ad's FULL requirement list (contract v1.1 #3).

    Each requirement takes at most one item (exact text, then containment, then >=75% word overlap).
    A requirement nobody submitted becomes `absent` ("not submitted"). A matched item is re-pointed
    at the ad's own text, so the ban check reads what the ad says, not a re-wording of it. Items that
    match no requirement are returned separately and never scored: they cannot raise the share.
    Returns (aligned_items, unmatched_items)."""
    sub = [it for it in (items or []) if isinstance(it, dict)]
    if not full_reqs:
        return sub, []
    keys = [_req_key(r) for r in full_reqs]
    taken = [False] * len(full_reqs)
    assigned, unmatched = {}, []
    for it in sub:
        k = _req_key(it.get("req"))
        idx = next((i for i, kk in enumerate(keys) if not taken[i] and k and kk == k), None)
        if idx is None and len(k) >= 12:
            idx = next((i for i, kk in enumerate(keys)
                        if not taken[i] and min(len(k), len(kk)) >= 12 and (k in kk or kk in k)), None)
        if idx is None and k:
            ks, best = set(k.split()), (0.0, None)
            for i, kk in enumerate(keys):
                kks = set(kk.split())
                if taken[i] or not kks:
                    continue
                j = len(ks & kks) / len(ks | kks)
                if j > best[0]:
                    best = (j, i)
            if best[0] >= 0.75:
                idx = best[1]
        if idx is None:
            unmatched.append(it)
            continue
        taken[idx] = True
        assigned[idx] = dict(it, req=full_reqs[idx])
    aligned = []
    for i, r in enumerate(full_reqs):
        aligned.append(assigned.get(i) or {"req": r, "req_short": r[:60], "verdict": "absent", "quote": "",
                                           "hard_gate": False, "_not_submitted": True})
    return aligned, unmatched


def audit_items(items: list, s2_norm: str, bans: list, min_quote: int = 12, full_reqs: list | None = None) -> dict:
    """Audit one job's verdicts. Returns {items, share_confirmed, hard_gate_missing, match, gap,
    downgraded, not_submitted, unmatched}. Every item comes back with verdict_in (what was claimed)
    and verdict (what stands). With `full_reqs`, the share is taken over the ad's whole requirement
    list: a requirement that was not submitted counts as absent."""
    unmatched = []
    if full_reqs:
        items, unmatched = align_items(full_reqs, items)
    out = []
    downgraded = 0
    not_submitted = 0
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        if raw.get("_not_submitted"):
            not_submitted += 1
            out.append({"req": T.ws_norm(T.scrub_text(raw["req"]))[:400],
                        "req_short": T.ws_norm(T.scrub_text(raw["req_short"]))[:80],
                        "verdict_in": None, "verdict": "absent", "reason": "not submitted (counts as absent)",
                        "heading": "", "quote": "", "hard_gate": False})
            continue
        req = T.ws_norm(T.scrub_text(raw.get("req")))[:400]
        req_short = T.ws_norm(T.scrub_text(raw.get("req_short")))[:80] or req[:60]
        v_in = str(raw.get("verdict") or "").strip().lower()
        verdict = v_in if v_in in VERDICTS else "absent"
        quote = T.ws_norm(raw.get("quote"))[:600]
        hard_gate = bool(raw.get("hard_gate"))
        reason = None if v_in in VERDICTS else "unknown verdict '%s'" % v_in
        if verdict == "confirmed":
            q = quote_norm(quote).strip(_QUOTE_EDGES)
            if not q:
                verdict, reason = "absent", "confirmed without a quote"
            elif len(q) < min_quote:
                verdict, reason = "absent", "quote too short to verify"
            elif q not in s2_norm:
                verdict, reason = "absent", "quote is not verbatim in ledger section 2"
        # Contract v1.10 #1: only CAPABILITY bans (profile.json capability_bans) decide here; with
        # alternatives offered, a quote naming one of the others keeps the verdict.
        # v1.10.1: the ad's own text decides (the model's req_short never adds options), and only a
        # `confirmed` claim is downgraded; `absent` and `open5` keep their verdict.
        hit, keep, alt = capability_verdict(req, quote, bans)
        if hit and verdict == "confirmed" and not keep:
            if alt:
                reason = ("requirement names a capability the user lacks (%s) and the quote names no other "
                          "option from its list" % ", ".join(hit[:3]))
            else:
                reason = "requirement names a capability the user lacks: %s" % ", ".join(hit[:3])
            verdict = "absent"
        elif hit and verdict != "confirmed" and reason is None:
            reason = "capability the user lacks: %s" % ", ".join(hit[:3])
        if verdict == "open5":
            reason = reason or "open question in ledger section 5 (counts as absent)"
        if v_in == "confirmed" and verdict != "confirmed":
            downgraded += 1
        out.append({"req": req, "req_short": req_short, "verdict_in": v_in, "verdict": verdict,
                    "reason": reason, "heading": T.ws_norm(T.scrub_text(raw.get("heading")))[:160],
                    "quote": quote if verdict == "confirmed" else "", "hard_gate": hard_gate,
                    # what was claimed, kept so `reaudit` can re-run later rules on it (v1.10 #5)
                    "quote_in": quote if v_in == "confirmed" else ""})
    n = len(out)
    confirmed = [i for i in out if i["verdict"] == "confirmed"]
    share = (len(confirmed) / n) if n else 0.0
    hard_missing = any(i["hard_gate"] and i["verdict"] != "confirmed" for i in out)
    match, gap = match_gap(out)
    return {"items": out, "share_confirmed": round(share, 4), "hard_gate_missing": hard_missing,
            "match": match, "gap": gap, "downgraded": downgraded, "not_submitted": not_submitted,
            "unmatched": [T.ws_norm(u.get("req"))[:200] for u in unmatched]}


def match_gap(items: list, n: int = 3) -> tuple:
    """Match = confirmed requirements; Gap = the rest, hard gates first, then the ones that were
    judged before the ones nobody submitted. Audited items only."""
    conf = [i for i in items if i.get("verdict") == "confirmed"]
    # A req_short in parentheses marks a line of the ad that is not a requirement (a company blurb, a
    # heading, a perk): it counts in the share like any absent line but never fills a Gap slot.
    rest = sorted([i for i in items if i.get("verdict") != "confirmed"
                   and not str(i.get("req_short") or "").lstrip().startswith("(")],
                  key=lambda i: (not i.get("hard_gate"), i.get("verdict_in") is None))

    def short(i):
        return (i.get("req_short") or i.get("req") or "")[:60].strip()

    return ("; ".join(short(i) for i in conf[:n] if short(i)),
            "; ".join(short(i) for i in rest[:n] if short(i)))
