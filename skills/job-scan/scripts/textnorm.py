"""textnorm - text normalisation, title families and location tiers for job-scan.

Everything here is pure (no I/O beyond reading config/*.json once) so it can be unit-tested and
called on every ingest. The vocabulary lives in titles.json and locations.json in the config
directory (JOBSCAN_CONFIG_DIR),
in English and Hebrew; this file holds only the mechanics.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from functools import lru_cache
from urllib.parse import urlsplit, urlunsplit

import jsconf

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(HERE)


def config_dir() -> str:
    """JOBSCAN_CONFIG_DIR (see jsconf.py)."""
    return jsconf.config_dir()


class ConfigError(RuntimeError):
    pass


@lru_cache(maxsize=None)
def _load_config(cdir: str, name: str) -> dict:
    path = os.path.join(cdir, name)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise ConfigError("missing config file %s: run /job-scan setup to create your config (or "
                          "point JOBSCAN_CONFIG_DIR at an existing one; the files are described in "
                          "docs/CONFIG.md)" % path) from None


def load_config(name: str) -> dict:
    """One JSON file from the config directory (cached per directory)."""
    return _load_config(config_dir(), name)


load_config.cache_clear = _load_config.cache_clear


# ---------------------------------------------------------------------------------------------
# norm_text
# ---------------------------------------------------------------------------------------------

HEB = "א-ת"
_HEB_RE = re.compile("[%s]" % HEB)
_LAT_RE = re.compile("[A-Za-z]")
_NIQQUD = re.compile("[֑-ׇ]")
# Map typographic quotes, Hebrew geresh/gershayim and the maqaf BEFORE niqqud is stripped: the
# maqaf (U+05BE) sits inside the niqqud range, and deleting it would glue "תל־אביב" into one word.
_TRANSLATE = str.maketrans({
    "״": '"', "׳": "'", "“": '"', "”": '"', "„": '"', "″": '"',
    "‘": "'", "’": "'", "‛": "'", "′": "'", "´": "'", "`": "'",
    "־": "-", "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
    "―": "-", "−": "-", " ": " ", "​": "", "‌": "", "‍": "",
    "‎": "", "‏": "", "‪": "", "‫": "", "‬": "", "﻿": "",
})
_GENDER_SUFFIX = "(?:ת|ה|ית|יה|ות|יות|ים|אית)"
# "מנהל/מנהלת" -> "מנהל"; "מנהל/ת" -> "מנהל"; "מפתח(ת)" -> "מפתח"
_GENDER_REPEAT = re.compile(r"([%s]+)\s?/\s?\1[%s]{1,3}(?![%s])" % (HEB, HEB, HEB))
_GENDER_SLASH = re.compile(r"([%s]+)\s?/\s?%s(?![%s])" % (HEB, _GENDER_SUFFIX, HEB))
_GENDER_PAREN = re.compile(r"([%s]+)\(%s\)" % (HEB, _GENDER_SUFFIX))
_WS = re.compile(r"\s+")


def norm_text(s) -> str:
    """NFKC, strip niqqud, fold Hebrew gender slashes, collapse whitespace, lower-case Latin."""
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s))
    s = s.translate(_TRANSLATE)
    s = _NIQQUD.sub("", s)
    s = _GENDER_REPEAT.sub(r"\1", s)
    s = _GENDER_SLASH.sub(r"\1", s)
    s = _GENDER_PAREN.sub(r"\1", s)
    s = _WS.sub(" ", s).strip()
    return s.lower()


def has_hebrew(s: str) -> bool:
    return bool(_HEB_RE.search(s or ""))


def ws_norm(s) -> str:
    """Whitespace-only normalisation (used by the quote audit)."""
    return _WS.sub(" ", str(s or "")).strip()


# ---------------------------------------------------------------------------------------------
# norm_company
# ---------------------------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _company_cfg() -> dict:
    cfg = load_config("titles.json")["company"]
    suffixes = sorted({norm_text(x) for x in cfg.get("legal_suffixes", [])}, key=len, reverse=True)
    suf_rx = re.compile(r"(?:[\s,]+|^)(?:%s)\s*$" % "|".join(re.escape(x) for x in suffixes)) if suffixes else None
    aliases = {}
    for k, v in cfg.get("aliases", {}).items():
        for form in _alias_forms(norm_text(k)):
            aliases.setdefault(form, norm_text(v))
    return {
        "suffix_rx": suf_rx,
        "trailing": [norm_text(x) for x in cfg.get("trailing_words", [])],
        "aliases": aliases,
        "hidden": {norm_text(x) for x in cfg.get("hidden", [])},
        "hidden_contains": [norm_text(x) for x in cfg.get("hidden_contains", [])],
        "agencies": {norm_text(x) for x in cfg.get("agencies", [])},
        "agency_contains": [norm_text(x) for x in cfg.get("agency_contains", [])],
    }


def _alias_forms(s: str) -> list:
    """The lookup forms of one name: as-is, punctuation->space, punctuation removed."""
    spaced = _WS.sub(" ", re.sub(r"[.\-_/]+", " ", s)).strip()
    squashed = re.sub(r"[^\w&+%]+", "", s)
    out = []
    for f in (s, spaced, squashed):
        if f and f not in out:
            out.append(f)
    return out


_SEP_RX = re.compile(r"\s*(?:\||/|\(|\)|\[|\]|,|·|•|\s-\s)\s*")


def _latin_part(s: str) -> str:
    """Prefer the Latin part of a mixed Hebrew/Latin name: 'גלובקס | Globex - מקבוצת אקמה' -> 'globex'."""
    if not (has_hebrew(s) and _LAT_RE.search(s)):
        return s
    segs = [x.strip() for x in _SEP_RX.split(s) if x and x.strip()]
    for seg in segs:
        if _LAT_RE.search(seg) and not has_hebrew(seg):
            return seg
    for seg in segs:
        if _LAT_RE.search(seg):
            return seg
    return s


def norm_company(s) -> str:
    cfg = _company_cfg()
    t = norm_text(s)
    if not t:
        return ""
    t = _latin_part(t)
    # Strip legal suffixes and a trailing country word, repeatedly ("Foo Israel Ltd.").
    for _ in range(3):
        before = t
        t = t.strip(" ,.-|")
        if cfg["suffix_rx"] is not None:
            t = cfg["suffix_rx"].sub("", t).strip(" ,.-|")
        for w in cfg["trailing"]:
            if t.endswith(" " + w) and not t[: -len(w)].rstrip().endswith(" of"):
                t = t[: -len(w)].strip(" ,.-|")
        if t == before:
            break
    for form in _alias_forms(t):
        if form in cfg["aliases"]:
            return cfg["aliases"][form]
    t = _WS.sub(" ", re.sub(r"[\"'!?*,;:()\[\]{}]+", " ", t)).strip(" .-|")
    for form in _alias_forms(t):
        if form in cfg["aliases"]:
            return cfg["aliases"][form]
    return t


def company_flags(raw) -> dict:
    """{hidden, agency}: a company that hides itself, or a recruiting agency. Both are keyed by
    source_key, never merged on name."""
    cfg = _company_cfg()
    n = norm_company(raw)
    full = norm_text(raw)
    hidden = (not n) or n in cfg["hidden"] or full in cfg["hidden"] or any(
        h and h in full for h in cfg["hidden_contains"])
    agency = n in cfg["agencies"] or full in cfg["agencies"] or any(
        a and a in full for a in cfg["agency_contains"])
    return {"hidden": bool(hidden), "agency": bool(agency)}


# Web-domain endings a company name may carry ("Vandelay9.com", "spacely.io"), longest first (contract v1.12).
WEB_SUFFIXES = tuple(sorted((".co.il", ".com", ".io", ".ai", ".co", ".net", ".org", ".app", ".dev", ".tech"),
                            key=len, reverse=True))


def company_match_key(company_norm) -> str:
    """The form in which an application is compared with a job, with status mail or with another
    application (contract v1.12). Takes norm_company's output and drops a leading "www." and ONE
    trailing web-domain suffix (WEB_SUFFIXES), so "vandelay9.com" and "vandelay9" meet. It strips only
    when what remains has at least 2 characters and a letter or digit; otherwise it returns the input
    unchanged. None or "" -> "". It is a comparison form only: job_key and app_key still hash
    norm_company's output."""
    s = "" if company_norm is None else str(company_norm)
    rest = s[4:] if s.startswith("www.") else s
    for suffix in WEB_SUFFIXES:
        if rest.endswith(suffix):
            rest = rest[: -len(suffix)]
            break
    if rest != s and len(rest) >= 2 and any(ch.isalnum() for ch in rest):
        return rest
    return s


# ---------------------------------------------------------------------------------------------
# norm_title and title_family
# ---------------------------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _titles_cfg() -> dict:
    cfg = load_config("titles.json")

    def comp(rules, key):
        out = []
        for r in rules:
            out.append(dict(r, _rx=[re.compile(p) for p in r["patterns"]], _name=r.get(key)))
        return out

    return {
        "rewrites": [(re.compile(p), rep) for p, rep in cfg.get("title_rewrites", [])],
        "exclude_hard": comp([r for r in cfg["exclude"] if not r.get("soft")], "reason"),
        "exclude_soft": comp([r for r in cfg["exclude"] if r.get("soft")], "reason"),
        "families": comp(cfg["families"], "family"),
        "levels": comp(cfg["levels"], "level"),
        "functions": comp(cfg["functions"], "function"),
        "eng": [re.compile(p) for p in cfg.get("engineering_signal", [])],
        "lead_only": set(cfg.get("lead_only_functions", ["frontend", "mobile"])),
        "lead_levels": set(cfg.get("lead_levels", ["director", "manager", "lead", "principal", "staff"])),
    }


def norm_title(s) -> str:
    """Leader->Lead, Sr.->Senior, drop position numbers and gendered slashes, fold spelling variants."""
    t = norm_text(s)
    if not t:
        return ""
    for rx, rep in _titles_cfg()["rewrites"]:
        t = rx.sub(rep, t)
    t = _WS.sub(" ", t).strip(" -|,:;.")
    return t


def _first_match(rules, t):
    for r in rules:
        for rx in r["_rx"]:
            m = rx.search(t)
            if m:
                return r, m.group(0).strip()
    return None, None


def title_level(t: str) -> str:
    r, _ = _first_match(_titles_cfg()["levels"], t)
    return r["_name"] if r else "mid"


def title_function(t: str) -> str:
    hits = {}
    for r in _titles_cfg()["functions"]:
        hits[r["_name"]] = any(rx.search(t) for rx in r["_rx"])
    if hits.get("mobile") and not hits.get("backend"):
        return "mobile"
    if hits.get("frontend") and not (hits.get("fullstack") or hits.get("backend")):
        return "frontend"
    for name in ("fullstack", "backend", "ai", "platform", "data", "security", "embedded"):
        if hits.get(name):
            return name
    return "general"


def title_family(title) -> dict:
    """{family: tl|em|ai_lead|architect|senior_ic|excluded|unknown, level, function, reason}."""
    cfg = _titles_cfg()
    t = norm_title(title)
    if not t:
        return {"family": "unknown", "level": "mid", "function": "general", "reason": "empty title"}
    level = title_level(t)
    function = title_function(t)

    rule, hit = _first_match(cfg["exclude_hard"], t)
    if rule:
        return {"family": "excluded", "level": level, "function": function,
                "reason": "%s: '%s'" % (rule["reason"], hit)}

    rule, hit = _first_match(cfg["families"], t)
    if rule:
        family, reason = rule["_name"], "matched '%s'" % hit
    else:
        srule, shit = _first_match(cfg["exclude_soft"], t)
        if srule:
            return {"family": "excluded", "level": level, "function": function,
                    "reason": "%s: '%s'" % (srule["reason"], shit)}
        if not any(rx.search(t) for rx in cfg["eng"]):
            return {"family": "excluded", "level": level, "function": function,
                    "reason": "not an engineering role"}
        family, reason = "unknown", "engineering title without a target family or seniority"

    # A family implies a floor on the level the title words alone may not state.
    if family in ("tl", "ai_lead") and level not in ("director", "manager", "lead"):
        level = "lead"
    elif family == "em" and level not in ("director", "manager"):
        level = "manager"
    elif family == "architect" and level not in cfg["lead_levels"]:
        level = "principal"

    if function in cfg["lead_only"] and family in ("senior_ic", "unknown") and level not in cfg["lead_levels"]:
        return {"family": "excluded", "level": level, "function": function,
                "reason": "%s-only role below lead level" % function}
    return {"family": family, "level": level, "function": function, "reason": reason}


# ---------------------------------------------------------------------------------------------
# location_tier
# ---------------------------------------------------------------------------------------------

TIER_RANK = {"core": 0, "edge": 1, "remote_local": 2, "unknown": 3, "out": 4}


def _alias_rx(alias: str):
    a = norm_text(alias)
    body = re.escape(a).replace(r"\ ", r"[\s-]+")
    if has_hebrew(a[:1]):
        # Hebrew attaches prepositions to the noun: "בתל אביב", "מפתח תקווה".
        return re.compile(r"(?<![\w])(?:[בוהמלש]{1,2})?" + body + r"(?![\w])")
    return re.compile(r"(?<![\w])" + body + r"(?![\w])")


def _codes_rx(codes):
    """', TX' / ', IL' after a place: a state or province code, matched case-sensitively (group 1)."""
    codes = [str(c).strip() for c in codes or [] if str(c).strip()]
    return re.compile(r",\s*(%s)\b" % "|".join(re.escape(c) for c in codes)) if codes else None


# ISO 3166-1 alpha-2 codes and English country names (plus common short forms). Used only to see
# when one of the region's state codes is also the code of a country the config calls abroad:
# ', IL' is Illinois or Israel, ', CA' California or Canada, ', IN' Indiana or India.
_ISO_COUNTRIES = """
AD andorra; AE united arab emirates,uae; AF afghanistan; AG antigua and barbuda; AI anguilla; AL albania;
AM armenia; AO angola; AQ antarctica; AR argentina; AS american samoa; AT austria; AU australia; AW aruba;
AX aland islands; AZ azerbaijan; BA bosnia and herzegovina,bosnia; BB barbados; BD bangladesh; BE belgium;
BF burkina faso; BG bulgaria; BH bahrain; BI burundi; BJ benin; BL saint barthelemy; BM bermuda; BN brunei;
BO bolivia; BQ bonaire; BR brazil; BS bahamas; BT bhutan; BV bouvet island; BW botswana; BY belarus;
BZ belize; CA canada; CC cocos islands; CD democratic republic of the congo,dr congo; CF central african republic;
CG republic of the congo,congo; CH switzerland; CI cote d'ivoire,ivory coast; CK cook islands; CL chile;
CM cameroon; CN china; CO colombia; CR costa rica; CU cuba; CV cape verde,cabo verde; CW curacao;
CX christmas island; CY cyprus; CZ czechia,czech republic; DE germany; DJ djibouti; DK denmark; DM dominica;
DO dominican republic; DZ algeria; EC ecuador; EE estonia; EG egypt; EH western sahara; ER eritrea; ES spain;
ET ethiopia; FI finland; FJ fiji; FK falkland islands; FM micronesia; FO faroe islands; FR france; GA gabon;
GB united kingdom,uk,great britain; GD grenada; GE georgia; GF french guiana; GG guernsey; GH ghana;
GI gibraltar; GL greenland; GM gambia; GN guinea; GP guadeloupe; GQ equatorial guinea; GR greece;
GS south georgia; GT guatemala; GU guam; GW guinea-bissau; GY guyana; HK hong kong; HM heard island;
HN honduras; HR croatia; HT haiti; HU hungary; ID indonesia; IE ireland; IL israel; IM isle of man; IN india;
IO british indian ocean territory; IQ iraq; IR iran; IS iceland; IT italy; JE jersey; JM jamaica; JO jordan;
JP japan; KE kenya; KG kyrgyzstan; KH cambodia; KI kiribati; KM comoros; KN saint kitts and nevis;
KP north korea; KR south korea,korea; KW kuwait; KY cayman islands; KZ kazakhstan; LA laos; LB lebanon;
LC saint lucia; LI liechtenstein; LK sri lanka; LR liberia; LS lesotho; LT lithuania; LU luxembourg;
LV latvia; LY libya; MA morocco; MC monaco; MD moldova; ME montenegro; MF saint martin; MG madagascar;
MH marshall islands; MK north macedonia,macedonia; ML mali; MM myanmar; MN mongolia; MO macao,macau;
MP northern mariana islands; MQ martinique; MR mauritania; MS montserrat; MT malta; MU mauritius;
MV maldives; MW malawi; MX mexico; MY malaysia; MZ mozambique; NA namibia; NC new caledonia; NE niger;
NF norfolk island; NG nigeria; NI nicaragua; NL netherlands; NO norway; NP nepal; NR nauru; NU niue;
NZ new zealand; OM oman; PA panama; PE peru; PF french polynesia; PG papua new guinea; PH philippines;
PK pakistan; PL poland; PM saint pierre and miquelon; PN pitcairn; PR puerto rico; PS palestine;
PT portugal; PW palau; PY paraguay; QA qatar; RE reunion; RO romania; RS serbia; RU russia; RW rwanda;
SA saudi arabia,saudi; SB solomon islands; SC seychelles; SD sudan; SE sweden; SG singapore; SH saint helena;
SI slovenia; SJ svalbard; SK slovakia; SL sierra leone; SM san marino; SN senegal; SO somalia; SR suriname;
SS south sudan; ST sao tome and principe; SV el salvador; SX sint maarten; SY syria; SZ eswatini;
TC turks and caicos; TD chad; TF french southern territories; TG togo; TH thailand; TJ tajikistan;
TK tokelau; TL timor-leste,east timor; TM turkmenistan; TN tunisia; TO tonga; TR turkey,turkiye;
TT trinidad and tobago; TV tuvalu; TW taiwan; TZ tanzania; UA ukraine; UG uganda;
UM united states minor outlying islands; US united states,usa; UY uruguay; UZ uzbekistan;
VA vatican,holy see; VC saint vincent and the grenadines; VE venezuela; VG british virgin islands;
VI united states virgin islands; VN vietnam; VU vanuatu; WF wallis and futuna; WS samoa; YE yemen;
YT mayotte; ZA south africa; ZM zambia; ZW zimbabwe
"""
ISO_COUNTRY_NAMES = {code: tuple(n.strip() for n in names.split(","))
                     for code, names in (e.strip().split(" ", 1) for e in _ISO_COUNTRIES.split(";") if e.strip())}


def _shared_codes(state_codes, abroad_markers, own_codes) -> frozenset:
    """The region's state codes that are also the country code of a country abroad_markers names
    ('IL' when "israel" is listed, 'CA' with "canada"). The region's own country codes never are."""
    abroad = {norm_text(x) for x in abroad_markers or []}
    out = set()
    for c in state_codes or []:
        c = str(c).strip()
        if c and c.upper() not in own_codes and abroad & set(ISO_COUNTRY_NAMES.get(c.upper(), ())):
            out.add(c)
    return frozenset(out)


def _loc_cfg() -> dict:
    return _loc_cfg_for(config_dir())


@lru_cache(maxsize=None)
def _loc_cfg_for(cdir: str) -> dict:
    """locations.json, compiled. `region` says which country (or countries) the search is in:
    every tier city is in it, and so is any text its markers, patterns or state codes match.
    Older files without `region` (israel_markers, us_state_codes) still load."""
    cfg = _load_config(cdir, "locations.json")
    entries = []
    for tier in ("core", "edge", "out"):
        for e in cfg.get(tier, []):
            for alias in [e["city"]] + list(e.get("aliases", [])):
                a = norm_text(alias)
                if a:
                    entries.append((tier, e["city"], len(a), _alias_rx(a), bool(e.get("region"))))

    def rx_list(items):
        return [_alias_rx(x) for x in items or [] if norm_text(x)]

    reg = cfg.get("region") if isinstance(cfg.get("region"), dict) else {}
    markers = reg.get("markers", cfg.get("israel_markers", []))
    countries = [str(c).strip() for c in reg.get("countries", ["IL", "ISR", "Israel"] if "israel_markers" in cfg else [])
                 if str(c).strip()]
    if not (countries or any(reg.get(k) for k in ("markers", "patterns", "state_codes"))
            or "israel_markers" in cfg):
        # With no region every posting with a country code, and every place but a tier city, is
        # 'out': collection would drop almost everything without a word.
        raise ConfigError("locations.json has no search region: give \"region\" at least one of "
                          "countries, markers, patterns or state_codes (see docs/CONFIG.md)")
    patterns = []
    for x in reg.get("patterns", []) or []:
        try:
            patterns.append(re.compile(x, re.I))
        except re.error as e:
            raise ConfigError("locations.json region.patterns: bad regex %r (%s)" % (x, e)) from None
    name = str(reg.get("name") or (countries[-1] if countries else "")).strip()
    sr = reg.get("smartrecruiters_country")
    if sr is None:
        sr = next((c.lower() for c in countries if len(c) == 2 and c.isalpha()), "")
    return {
        "entries": entries,
        "region_markers": rx_list(markers) + patterns,
        "region_states": _codes_rx(reg.get("state_codes")),
        "region_shared_codes": _shared_codes(reg.get("state_codes"), cfg.get("abroad_markers"),
                                             {c.upper() for c in countries}),
        "region_codes": frozenset(c.upper() for c in countries + ([name] if name else [])),
        "region_name": name,
        "region_sr_country": str(sr or "").strip().lower(),
        "region_board_domains": tuple(str(d).strip().lower() for d in reg.get("board_mail_domains", []) or []
                                      if str(d).strip()),
        "remote": rx_list(cfg.get("remote_markers")),
        "hybrid": rx_list(cfg.get("hybrid_markers")),
        "onsite": rx_list(cfg.get("onsite_markers")),
        "abroad": rx_list(cfg.get("abroad_markers")),
        "states": _codes_rx(cfg.get("abroad_state_codes", cfg.get("us_state_codes"))),
    }


_GENERIC_LOC = re.compile(
    r"\b(remote|hybrid|on-?site|onsite|office|anywhere|global|worldwide|emea|multiple|locations?|"
    r"various|flexible|home|wfh|hq|headquarters|n/?a|tbd|or|and|in|the|first|based)\b", re.I)


def region() -> dict:
    """The search region from locations.json: {name, codes, smartrecruiters_country,
    board_mail_domains}."""
    c = _loc_cfg()
    return {"name": c["region_name"], "codes": sorted(c["region_codes"]),
            "smartrecruiters_country": c["region_sr_country"], "board_mail_domains": list(c["region_board_domains"])}


def _in_region_text(raw: str, t: str, cfg: dict, with_cities: bool, states: bool = True):
    """True when a region marker or pattern, a tier city (with_cities) or a state code places the
    text in the region; False when nothing does; None when only a state code that is also the
    country code of a country abroad_markers names ('Netanya, IL', 'Naperville, IL') could, and
    the place before it is neither a tier city nor a foreign marker: it cannot be told apart."""
    if any(rx.search(t) for rx in cfg["region_markers"]):
        return True
    if with_cities and any(rx.search(t) for _, _, _, rx, _ in cfg["entries"]):
        return True
    if states and cfg["region_states"]:
        shared = False
        for m in cfg["region_states"].finditer(raw):
            if m.group(1) not in cfg["region_shared_codes"]:
                # A code that is only a state code places it, whatever the town is called:
                # 'Dublin, OH', 'Paris, TX', 'Athens, GA' (GA is Gabon's code only when gabon is
                # listed abroad), 'Toronto, OH'.
                return True
            shared = True
        if shared:
            # 'Toronto, CA' with "canada" and "toronto" listed abroad is out; a local town that
            # shares a foreign marker's name (Dublin, CA) needs a tier-city entry.
            return False if any(rx.search(t) for rx in cfg["abroad"]) else None
    return False


def region_status(texts, countries=()) -> str:
    """'in' | 'out' | 'unknown': is a posting (its location strings and country codes) inside the
    search region? A country code decides first; then a region marker, pattern, state code or any
    tier city in the text means 'in'; a text naming any other place is 'out'; nothing but
    "Remote", "Hybrid", "Multiple locations" and the like is 'unknown'. A state code never
    outweighs a country code from outside the region ('Netanya, IL' with country IL is Israel).
    A state code that is also an abroad country's code decides nothing alone: 'Naperville, IL' and
    'Netanya, IL' (no tier city, no foreign marker) are 'unknown', kept and flagged."""
    cfg = _loc_cfg()
    codes = {str(c).strip().upper() for c in countries if c and str(c).strip()}
    if codes & cfg["region_codes"]:
        return "in"
    raw = " | ".join(x for x in texts if isinstance(x, str) and x.strip())
    inside = _in_region_text(raw, norm_text(raw), cfg, True, states=not codes)
    if inside:
        return "in"
    if codes:
        return "out"
    if inside is None:
        return "unknown"
    rest = _GENERIC_LOC.sub(" ", raw)
    if re.search(r"[^\W\d_]{2,}", rest):
        return "out"
    return "unknown"


def location_tier(location, workplace=None) -> dict:
    """{tier: core|edge|remote_local|out|unknown, city, workplace}. Best tier among all matches wins.
    remote_local: a remote job in the search region."""
    cfg = _loc_cfg()
    raw = str(location or "")
    t = norm_text(raw)
    wp = (workplace or "").strip().lower()
    if wp not in ("onsite", "hybrid", "remote"):
        wp = "unknown"
    if wp == "unknown" and t:
        if any(rx.search(t) for rx in cfg["remote"]):
            wp = "remote"
        elif any(rx.search(t) for rx in cfg["hybrid"]):
            wp = "hybrid"
        elif any(rx.search(t) for rx in cfg["onsite"]):
            wp = "onsite"
    remote = wp == "remote" or any(rx.search(t) for rx in cfg["remote"])

    # A named city is more specific than its district: "Netanya, Center District, Israel" is
    # Netanya (edge), not the Center District (core). Regions count only when no city is named.
    best = None  # (is_region, rank, pos, -len, city, tier)
    for tier, city, ln, rx, is_region in cfg["entries"]:
        m = rx.search(t)
        if m:
            cand = (is_region, TIER_RANK[tier], m.start(), -ln, city, tier)
            if best is None or cand < best:
                best = cand
    abroad = any(rx.search(t) for rx in cfg["abroad"]) or bool(cfg["states"] and cfg["states"].search(raw))
    local = bool(_in_region_text(raw, t, cfg, False))

    if best is not None:
        tier, city = best[5], best[4]
        if tier == "out" and remote and not abroad:
            return {"tier": "remote_local", "city": city, "workplace": wp}
        return {"tier": tier, "city": city, "workplace": wp}
    if abroad and not local:
        return {"tier": "out", "city": None, "workplace": wp}
    if remote and local:
        return {"tier": "remote_local", "city": "Remote", "workplace": wp}
    return {"tier": "unknown", "city": None, "workplace": wp}


# ---------------------------------------------------------------------------------------------
# Keys and URL hygiene
# ---------------------------------------------------------------------------------------------

def sha16(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def digest_sha256(text) -> str:
    """sha256 of a digest subject or body as the guard checks the send (v1.13; guard.py has the
    twin): spaces and tabs at a line's end and newlines at either end of the text do not count."""
    norm = "\n".join(line.rstrip(" \t") for line in str(text).split("\n")).strip("\n")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def job_key_for(company, title, source_key: str) -> tuple:
    """(job_key, agency_flag). Hidden/agency companies are keyed by source_key, never merged by name."""
    flags = company_flags(company)
    if flags["hidden"] or flags["agency"]:
        return sha16(str(source_key)), True
    return sha16(norm_company(company) + "|" + norm_title(title)), False


LI_VIEW = "https://www.linkedin.com" + "/jobs/view/%s/"   # the canonical job link (never fetched)
# v1.14: the id is the run of digits that ENDS the path segment ("123456-team-lead-4471234567" is
# 4471234567, never the 123456 inside the slug; the lazy form took the first 6+ digit run).
_LI_ID = re.compile(r"/jobs/view/(?:[^/?#\s]*-)?(\d{6,})(?![\w-])")


def linkedin_job_id(url_or_id) -> str | None:
    s = str(url_or_id or "").strip()
    if s.isdigit() and len(s) >= 6:
        return s
    m = _LI_ID.search(s)
    if m:
        return m.group(1)
    m = re.search(r"currentJobId=(\d{6,})", s)
    return m.group(1) if m else None


def sanitize_url(url) -> str | None:
    """Canonical URL with no tokens (contract v1.1 #2): LinkedIn is rebuilt from the job id, and
    every other URL loses its whole query string and fragment. No stored, exported or digested URL
    carries a query string. v1.13: nor userinfo ("user:pw@"); a URL with no host left is None."""
    s = str(url or "").strip()
    if not s:
        return None
    if s.startswith("//"):
        s = "https:" + s
    if not re.match(r"^https?://", s, re.I):
        return None
    try:
        parts = urlsplit(s)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host.endswith("linkedin.com"):
        jid = linkedin_job_id(s)
        if jid:
            return LI_VIEW % jid
        return urlunsplit(("https", "www.linkedin.com", parts.path, "", ""))
    netloc = parts.netloc.rpartition("@")[2]   # host[:port] as written, without user:password@
    if not netloc:
        return None
    return urlunsplit((parts.scheme.lower(), netloc, parts.path, "", ""))


_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"')\]]+")
_TOKEN_KEYS = (r"(?:otp|mid|auth|access|session|refresh|id|csrf)_?token|token|midsig|trkemail|trk|lipi|eid|"
               r"trackingid|refid|sig|signature")
# A sign-in/tracking parameter left anywhere in text, in every encoding mail and HTML produce:
# "&otpToken=", "&amp;otpToken=", "&#38;otpToken=", "\u0026otpToken=", "%26otpToken=",
# "?otpToken=", and "amp%3BotpToken=" (what a URL re-encoder makes of "&amp;otpToken=").
_TOKEN_KV = re.compile(
    r"(?i)(?:&amp;|&#0*38;|\\u0026|%26|&|\?|;|(?<![a-z0-9_])amp(?:;|%3b)|(?<![a-z0-9_%]))"
    r"(?:" + _TOKEN_KEYS + r")(?:=|%3d)[^&\s\"'<>\\]*")


def strip_tokens(s) -> str:
    """Remove every token parameter (key and value) from text, URL or not."""
    return _TOKEN_KV.sub("", str(s)) if s else ""


def scrub_text(s) -> str:
    """Free text made safe to store or export: every URL loses its query string, then any token
    parameter left outside a URL is removed (contract v1.1 #2, #13)."""
    if not s:
        return ""
    return strip_tokens(_URL_IN_TEXT.sub(lambda m: sanitize_url(m.group(0)) or "", str(s)))


def scrub_obj(o):
    if isinstance(o, str):
        return scrub_text(o) if ("http" in o or "=" in o) else o
    if isinstance(o, list):
        return [scrub_obj(x) for x in o]
    if isinstance(o, dict):
        return {str(k): scrub_obj(v) for k, v in o.items()}
    return o
