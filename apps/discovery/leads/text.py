"""Pure text helpers for lead matching: names, addresses, phones, URLs, facility kinds.

Everything here is deterministic and free of I/O so the matching rules can be
unit-tested and explained. Original values are never replaced: callers keep the
raw strings and use these keys only for comparison.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from packages.helios_core.identity.normalize import normalize_name

if TYPE_CHECKING:
    from collections.abc import Iterable

# Austin Public Health name prefixes, observed in the 2026-12-02 file. They stack
# ("OOB - PF - Tree House Kids"). "OOB" marks a facility out of business; the
# others are jurisdictions (PF Pflugerville, MN Manor, LW Lakeway, BC Bee Cave,
# WL West Lake Hills, SV Sunset Valley, RW Rollingwood, ...) or sites (ABIA the
# airport, COTA Circuit of the Americas). "HEB - " is a brand and is not a prefix.
OUT_OF_BUSINESS = "OOB"
SITE_PREFIXES = frozenset({"ABIA", "COTA"})
_PREFIXES = frozenset(
    {OUT_OF_BUSINESS, "PF", "MN", "LW", "BC", "WL", "SV", "RW", "VV", "TC", "HI", "DAM", "COA"}
)
_PREFIX = re.compile(r"^\s*([A-Za-z]{2,4})\s*-\s+")


def split_prefixes(raw: str) -> tuple[tuple[str, ...], str]:
    """(["OOB", "PF"], "Tree House Kids") from "OOB - PF - Tree House Kids"."""
    codes: list[str] = []
    rest = raw
    while (match := _PREFIX.match(rest)) and match.group(1).upper() in _PREFIXES | SITE_PREFIXES:
        codes.append(match.group(1).upper())
        rest = rest[match.end() :]
    return tuple(codes), rest.strip()


_TRAILING_ARTICLE = re.compile(r"^(?P<body>.+?),\s*(?P<article>the|la|el|le)\s*$", re.IGNORECASE)
_STORE_NUMBER = re.compile(
    r"(?:#|\bno\.?\s*|\bstore\s+|\bunit\s+)\s*[0-9][0-9A-Za-z]*(?:-[0-9A-Za-z]+)*", re.IGNORECASE
)
_PARENTHETICAL = re.compile(r"\([^)]*\)")
_LEGAL = {"llc", "inc", "corp", "co", "ltd", "lp", "llp", "pllc", "dba"}
# Words that carry no identity on their own: a match on these alone is not a name match.
_GENERIC = {
    "the",
    "and",
    "of",
    "a",
    "restaurant",
    "restaurants",
    "cafe",
    "grill",
    "bar",
    "kitchen",
    "food",
    "foods",
    "market",
    "store",
    "shop",
    "austin",
    "tx",
    "texas",
    "co",
    "company",
    "express",
    "y",
    "de",
    "la",
    "el",
    "los",
    "las",
}
# Words that name a kind of business: "Congress Ave Grocery" is not "Congress".
_BUSINESS_WORDS = {
    "grocery",
    "groceries",
    "market",
    "mart",
    "store",
    "shop",
    "bakery",
    "deli",
    "bar",
    "grill",
    "cafe",
    "pizza",
    "pizzeria",
    "taqueria",
    "tacos",
    "taco",
    "coffee",
    "salon",
    "liquor",
    "kitchen",
    "restaurant",
    "burger",
    "burgers",
    "bbq",
    "sushi",
    "noodle",
    "noodles",
    "donuts",
    "wings",
    "tea",
    "juice",
    "pub",
    "tavern",
    "lounge",
    "club",
    "cantina",
    "diner",
    "seafood",
    "pho",
    "ramen",
}
# Department / station suffixes that grocery and big-box stores file as separate facilities.
_DEPARTMENTS = {
    "bakery",
    "deli",
    "meat",
    "meats",
    "seafood",
    "produce",
    "grocery",
    "groceries",
    "food court",
    "retail",
    "milk",
    "ice cream",
    "floral",
    "pharmacy",
    "prep",
    "storage",
    "beverage",
    "breakroom",
    "market",
    "taqueria",
    "tortilleria",
    "cafe",
    "coffee",
    "sushi",
    "catering",
    "kitchen",
    "back kitchen",
    "upstairs",
    "creamery",
    "cremeria",
    "produce & groceries",
    "meat & deli",
    "meat market",
    "meat & seafood",
    "hot foods",
    "bar",
    "starbucks",
    "food",
    "retail food",
    "bakery & deli",
    "kitchen & bakery",
    "bakery & kitchen",
}


def clean_display_name(raw: str) -> str:
    """Public-facing name proposal from an inspection facility name.

    Drops the jurisdiction prefix and store numbers, moves a trailing article to
    the front ("Melting Pot, The" -> "The Melting Pot") and title-cases names
    filed in all capitals. The raw name is always kept alongside.
    """
    name = split_prefixes(raw)[1]
    name = _STORE_NUMBER.sub("", name)
    name = re.sub(r"\s{2,}", " ", name).strip(" -/,")
    match = _TRAILING_ARTICLE.match(name)
    if match:
        name = f"{match['article'].title()} {match['body']}"
    if name.isupper() and len(name) > 4:
        name = name.title()
    return name


def base_name(raw: str) -> str:
    """Name with department/station suffixes removed, for grouping sub-facilities.

    "Wal-Mart Supercenter #2133 -Bakery" and "Wal-Mart Supercenter #2133" share a
    base; "Ramen Tatsu - Ya" keeps its suffix because "ya" is not a department.
    """
    name = clean_display_name(raw)
    name = _PARENTHETICAL.sub(lambda m: "" if _is_department(m.group()[1:-1]) else m.group(), name)
    # Split on spaced hyphens and slashes only: "Wal-Mart" and "Chick-fil-A" stay whole.
    parts = re.split(r"\s+-\s*|\s*-\s+|\s*/\s*", name)
    while len(parts) > 1 and _is_department(parts[-1]):
        parts.pop()
    return " ".join(parts).strip()


def _is_department(text: str) -> bool:
    key = normalize_name(text).replace(" and ", " & ")
    return bool(key) and (key in _DEPARTMENTS or key.replace("&", "and") in _DEPARTMENTS)


def name_tokens(raw: str) -> tuple[str, ...]:
    """Comparison tokens: cleaned, normalized, legal suffixes and lone digits dropped."""
    tokens = normalize_name(base_name(raw)).split()
    return tuple(t for t in tokens if t not in _LEGAL and not (t.isdigit() and len(t) <= 3))


def name_similarity(a: str, b: str) -> float:
    """0..1 similarity of two venue names, conservative on generic words.

    Takes the best of token Jaccard, distinctive-token containment and a
    character ratio on the compacted strings ("mc donalds" vs "mcdonalds").
    """
    ta, tb = name_tokens(a), name_tokens(b)
    if not ta or not tb:
        return 0.0
    sa, sb = set(ta), set(tb)
    jaccard = len(sa & sb) / len(sa | sb)
    small, large = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    distinctive = small - _GENERIC
    containment = 0.0
    if (
        distinctive
        and small <= large
        and (len(distinctive) >= 2 or len(max(distinctive, key=len)) >= 5)
    ):
        extra = large - small
        if len(small) / len(large) >= 0.5:
            containment = 0.92
        elif not extra & _BUSINESS_WORDS:
            # "Chuy's" vs "Chuy's North Lamar": extra words name a place, not a business.
            containment = 0.86
    ratio = SequenceMatcher(None, "".join(ta), "".join(tb)).ratio()
    if not (sa - _GENERIC) & (sb - _GENERIC) and ratio < 0.9:
        # No shared distinctive word: "Pizza Hut" vs "Pizza Patron" must not score high.
        ratio = min(ratio, 0.6)
    return round(max(jaccard, containment, ratio), 3)


# --- a host's or another business's name (ADR-0036 Amendment 1) ---------------

_LOCATIVE = re.compile(r"\s(?:at|in|inside|@)\s", re.IGNORECASE)
_BRACKETED = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_CONNECTIVES = frozenset(
    {"the", "a", "an", "of", "and", "at", "in", "y", "de", "la", "el", "los", "las"}
)
SPELLING_VARIANT = 0.7  # "BobaBee"/"Boba Tea" is 0.71, "Regio"/"Rico" 0.67


def _shares_a_word(part: str, other: str, towns: frozenset[str]) -> bool:
    """Whether ``other`` holds a word of ``part``, connectives and town names aside.

    A word of four letters or more also counts inside a compound ("Taco" in "TacoDeli").
    """
    for town in sorted(towns, key=len, reverse=True):
        part = re.sub(rf"\b{re.escape(town)}\b", " ", part, flags=re.IGNORECASE)
    others = name_tokens(other)
    compact = "".join(others)
    return any(
        word in others or (len(word) >= 4 and word in compact)
        for word in set(name_tokens(part)) - _CONNECTIVES
    )


def names_only_the_host(venue: str, facility: str, towns: frozenset[str]) -> bool:
    """One name is "X at Y" and the other shares no word with X: it names the host, Y.

    X is the text before a separate "at", "in", "inside" or "@" in either name, and
    also the text outside brackets in the venue's. A facility's brackets often hold the
    tenant ("Omni Barton Creek Resort & Spa (Nopales)"), so they are not read that way.
    ``towns`` are lowercased town names, which identify no business.
    """
    for name, other in ((venue, facility), (facility, venue)):
        body = _BRACKETED.sub(" ", split_prefixes(name)[1])
        found = _LOCATIVE.search(body)
        if found is None:
            continue
        tenant = body[: found.start()]
        if name_tokens(tenant) and not _shares_a_word(tenant, other, towns):
            return True
    outside = _BRACKETED.sub(" ", venue)
    return (
        outside != venue
        and bool(name_tokens(outside))
        and not _shares_a_word(outside, facility, towns)
    )


def names_differ_by_a_word(a: str, b: str) -> bool:
    """Each name has a word the other lacks, and those are not spellings of each other.

    "El Pollo Regio" / "El Pollo Rico" is True; "Little Caesars" / "Little Ceasars" and
    "Taco Deli" / "Tacodeli" are not. Generic words, numbers and words under three
    letters are left out, and each side needs a word that names no kind of business.
    """
    ta, tb = name_tokens(a), name_tokens(b)

    def own(tokens: tuple[str, ...], others: tuple[str, ...]) -> list[str]:
        return [
            t
            for t in tokens
            if t not in others and t.isalpha() and len(t) >= 3 and t not in _GENERIC
        ]

    only_a, only_b = own(ta, tb), own(tb, ta)
    if not set(only_a) - _BUSINESS_WORDS or not set(only_b) - _BUSINESS_WORDS:
        return False
    ratio = SequenceMatcher(None, "".join(only_a), "".join(only_b)).ratio()
    return ratio < SPELLING_VARIANT


# --- addresses -------------------------------------------------------------

_ADDRESS_TOKEN_MAP = {
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
    "northbound": "nb",
    "southbound": "sb",
    "eastbound": "eb",
    "westbound": "wb",
    "boulevard": "blvd",
    "avenue": "ave",
    "av": "ave",
    "street": "st",
    "road": "rd",
    "drive": "dr",
    "lane": "ln",
    "parkway": "pkwy",
    "pky": "pkwy",
    "highway": "hwy",
    "trail": "trl",
    "circle": "cir",
    "court": "ct",
    "place": "pl",
    "cove": "cv",
    "freeway": "fwy",
    "expressway": "expy",
    "terrace": "ter",
    "square": "sq",
    "plaza": "plz",
    "crossing": "xing",
    "suite": "ste",
    "building": "bldg",
    "apartment": "apt",
    "space": "spc",
    "room": "rm",
    "floor": "fl",
    "mount": "mt",
    "saint": "st",
    "loop": "loop",
    "pass": "pass",
    "bend": "bnd",
    "point": "pt",
    "center": "ctr",
    "centre": "ctr",
}
_UNIT_WORDS = {"ste", "unit", "bldg", "apt", "spc", "rm", "fl", "lot", "stall", "booth", "#"}
# Frontage-road / direction qualifiers that sources write inconsistently.
_NOISE = {
    "svrd",
    "srvc",
    "service",
    "frontage",
    "nb",
    "sb",
    "eb",
    "wb",
    "us",
    "tx",
    "fm",
    "rr",
    "sh",
}
_ROUTES = [
    (re.compile(r"\b(?:ih|interstate|i)\s*-?\s*35\b"), " i35 "),
    (re.compile(r"\b(?:us|u s)\s*(?:hwy|highway)?\s*-?\s*(\d{2,3})\b"), r" us\1 "),
    (re.compile(r"\b(\d{2,3})\s*(?:hwy|highway)\b"), r" us\1 "),
    (re.compile(r"\b(?:sh|state\s*(?:hwy|highway)|tx|texas)\s*-?\s*(\d{2,3})\b"), r" sh\1 "),
    (
        re.compile(
            r"\b(?:fm|farm\s*to\s*market|rm|rr|ranch\s*road|ranch\s*to\s*market)\s*-?\s*(\d{3,4})\b"
        ),
        r" fm\1 ",
    ),
    (re.compile(r"\bloop\s*-?\s*(\d{1,3})\b"), r" loop\1 "),
    (re.compile(r"\bmartin luther king(?: jr)?\b|\bmlk(?: jr)?\b"), " mlk "),
    (re.compile(r"\bcapital of texas\b"), " loop360 "),
    # Austin street names that are the same road as a numbered route.
    (re.compile(r"\bresearch\s+(?:[ns]b\s+)?(?:blvd|boulevard)\b"), " us183 "),
    (re.compile(r"\bed bluestein\s+(?:[ns]b\s+)?(?:blvd|boulevard)\b"), " us183 "),
]
_STATE_ZIP = re.compile(
    r",?\s*(?:tx|texas|us-tx)\b[\s,]*(\d{5})(?:-\d{4})?\s*(?:,?\s*us)?\s*$", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class AddressKey:
    """Comparison form of one street address; the raw string is kept by the caller."""

    number: str  # leading digits only ("1303-1/2" -> "1303"), "" when absent
    number_raw: str  # full first token, e.g. "1303-1/2"
    street: tuple[str, ...]  # canonical street tokens, units and route qualifiers removed
    units: tuple[str, ...]  # e.g. ("ste 100",) — kept for conflict checks
    zip5: str


def parse_address(line: str, zip_hint: str = "") -> AddressKey:
    """Parse "9900 S Interstate 35 Austin, TX 78748-3885" and the source variants.

    Accepts a full single-line address or a street line plus ``zip_hint``. The
    trailing locality is left in ``street``: matching uses containment of the
    candidate's street tokens, so extra city words on one side do not matter.
    """
    text = line or ""
    zip5 = ""
    zmatch = _STATE_ZIP.search(text)
    if zmatch:
        zip5 = zmatch.group(1)
        text = text[: zmatch.start()]
    if not zip5 and zip_hint:
        zip5 = zip_hint.strip()[:5] if re.match(r"^\d{5}", zip_hint.strip()) else ""
    text = text.split(",")[0] if zmatch is None and "," in text else text.replace(",", " ")
    first = re.match(r"^\s*(\d+[0-9A-Za-z/-]*)", text)
    number_raw = first.group(1) if first else ""
    # APH writes some half-addresses as "1/2/6017 N IH 35": the house number is last.
    fraction_first = re.fullmatch(r"\d+/\d+/(\d+)", number_raw)
    numeric = re.match(r"\d+", number_raw)
    number = fraction_first.group(1) if fraction_first else (numeric.group() if numeric else "")
    rest = text[first.end() :] if first else text
    lowered = " " + rest.lower().replace("#", " # ") + " "
    for pattern, repl in _ROUTES:
        lowered = pattern.sub(repl, lowered)
    raw_tokens: list[str] = []
    for chunk in lowered.split():
        if chunk == "#":
            raw_tokens.append("#")
        else:
            raw_tokens.extend(_ADDRESS_TOKEN_MAP.get(t, t) for t in normalize_name(chunk).split())
    street: list[str] = []
    units: list[str] = []
    i = 0
    while i < len(raw_tokens):
        tok = raw_tokens[i]
        if tok in _UNIT_WORDS and i + 1 < len(raw_tokens):
            units.append(f"{'ste' if tok == '#' else tok} {raw_tokens[i + 1]}")
            i += 2
            continue
        if tok not in _NOISE:
            street.append(tok)
        i += 1
    return AddressKey(number, number_raw, tuple(street), tuple(units), zip5)


_STREET_TYPES = frozenset(
    {
        "st",
        "ave",
        "rd",
        "dr",
        "ln",
        "blvd",
        "pkwy",
        "hwy",
        "trl",
        "cir",
        "ct",
        "pl",
        "cv",
        "fwy",
        "expy",
        "ter",
        "sq",
        "plz",
        "xing",
        "way",
        "run",
        "path",
        "pass",
        "bnd",
        "pt",
        "row",
        "walk",
    }
)


def street_match(lead: AddressKey, cand: AddressKey) -> float:
    """Share of the candidate's street-name tokens present in the lead's line (0..1).

    Directionals and street types are ignored ("S IH 35 Frontage Rd" vs "S IH
    35"), unless the street has nothing else ("Main" needs its type kept).
    """
    core = [t for t in cand.street if t not in {"n", "s", "e", "w"} and t not in _STREET_TYPES]
    if not core:
        core = [t for t in cand.street if t not in {"n", "s", "e", "w"}]
    if not core:
        return 0.0
    lead_tokens = set(lead.street)
    return round(sum(1 for t in core if t in lead_tokens) / len(core), 3)


def unit_conflict(a: AddressKey, b: AddressKey) -> bool:
    """True when both name a unit of the same kind and they differ (Ste 100 vs Ste 200)."""
    kinds_a = {u.split()[0]: u for u in a.units}
    kinds_b = {u.split()[0]: u for u in b.units}
    return any(kinds_a[k] != kinds_b[k] for k in kinds_a.keys() & kinds_b.keys())


# --- phones and URLs -------------------------------------------------------


def normalize_phone(raw: str | None) -> str:
    """Ten-digit NANP number or ""."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else ""


_SOCIAL_HOSTS = (
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "tiktok.com",
    "linktr.ee",
    "yelp.com",
)
_PLATFORM_HOSTS = (
    "toasttab.com",
    "square.site",
    "squareup.com",
    "clover.com",
    "order.online",
    "doordash.com",
    "ubereats.com",
    "grubhub.com",
    "chownow.com",
    "menufy.com",
    "order.store",
    "olo.com",
    "spoton.com",
    "bentobox.com",
    "wixsite.com",
    "godaddysites.com",
    "business.site",
    "google.com",
)
_BRANCH_PATH = re.compile(
    r"/(?:locations?|stores?|restaurants?|find-?us|visit|tx|texas|austin|round-rock|"
    r"pflugerville|cedar-park|georgetown|leander)(?:/|$|-)|/\d{3,}(?:/|$)|[?&](?:store|location|loc)(?:_?id)?=",
    re.IGNORECASE,
)


def url_host(url: str | None) -> str:
    if not url:
        return ""
    candidate = url if "://" in url else f"http://{url}"
    host = (urlsplit(candidate).hostname or "").lower()
    return host.removeprefix("www.")


def classify_url(url: str | None) -> str:
    """social | ordering_platform | branch_path | brand_root | site_page | "" (none)."""
    if not url:
        return ""
    host = url_host(url)
    if not host:
        return ""
    if any(host == h or host.endswith("." + h) for h in _SOCIAL_HOSTS):
        return "social"
    if any(host == h or host.endswith("." + h) for h in _PLATFORM_HOSTS):
        return "ordering_platform"
    candidate = url if "://" in url else f"http://{url}"
    parts = urlsplit(candidate)
    path = parts.path.rstrip("/")
    if _BRANCH_PATH.search(path + ("?" + parts.query if parts.query else "")):
        return "branch_path"
    if path in {"", "/home", "/index.html", "/en", "/en-us"}:
        return "brand_root"
    return "site_page"


# --- facility kinds --------------------------------------------------------

_KIND_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "school",
        re.compile(
            r"\b(?:elementary|elem|middle school|high school|isd|academy|montessori|schools?|college prep|"
            r"preparatory|prep school|charter|cafeteria|culinary)\b",
            re.I,
        ),
    ),
    (
        "childcare",
        re.compile(
            r"\b(?:day ?care|child ?care|childcare|learning center|preschool|pre-school|kindercare|"
            r"la petite|bright horizons|primrose|goddard|stepping stone|kids r kids|kiddie academy|"
            r"enrichment|early learning)\b",
            re.I,
        ),
    ),
    (
        "care_facility",
        re.compile(
            r"\b(?:hospital|medical center|health center|nursing|rehab|rehabilitation|senior|assisted living|"
            r"memory care|retirement|hospice|respite|heritage of|longhorn village|healthcare|behavioral|"
            r"state supported living|seton|st\.? david'?s|ascension|baylor scott)\b",
            re.I,
        ),
    ),
    (
        "workplace_canteen",
        re.compile(
            r"\b(?:canteen|caffe macs|eurest|sodexo|compass group|aramark|breakroom|tesla|amazon|cafe @|@ tesla|"
            r"employee|corporate|prep kitchen|commissary kitchen|club demonstration|crossmark|zipfizz)\b",
            re.I,
        ),
    ),
    (
        "concession",
        re.compile(
            r"\b(?:concession|concessions|stadium|flea market|booster|optimist club)\b", re.I
        ),
    ),
    (
        "residential_or_civic",
        re.compile(
            r"\b(?:jail|detention|correctional|shelter|safe haven|crisis|church|masonic lodge|vfw|elks|"
            r"fraternity|sorority|dorm|residence hall|college house|co-?op house|camp|ymca|boys & girls club|"
            r"recreation center)\b",
            re.I,
        ),
    ),
    (
        "lodging",
        re.compile(
            r"\b(?:hotel|inn|suites|residence inn|marriott|hilton|hyatt|motel|lodge|resort)\b", re.I
        ),
    ),
    (
        "entertainment",
        re.compile(
            r"\b(?:cinema|cinemas|cinemark|regal|amc|theatre|theater|golf|country club|bowling|arena|"
            r"museum|zoo|athletic club|fitness|gym|ice rink|skating|trampoline|bingo|cultural center)\b",
            re.I,
        ),
    ),
    (
        "retail_food",
        re.compile(
            r"\b(?:7 ?- ?eleven|7 eleven|circle k|cvs|walgreens|food ?mart|grocery|groceries|supermercado|"
            r"supermarket|super ?mart|mart|randall'?s|aldi|quick ?trip|"
            r"h-?e-?b|wal-?mart|costco|sam'?s club|target|dollar general|family dollar|whole foods|sprouts|"
            r"trader joe'?s|randalls|star stop|shell|exxon|chevron|valero|texaco|conoco|mobil|stop n go|"
            r"quick stop|ace hardware|imports|mini mart|minimart|food store|convenience|travel center|"
            r"buc-ee'?s|qt|quiktrip|murphy usa|tobacco|smoke shop|liquor|wine & spirits|spec'?s|total wine|"
            r"pharmacy|99 ranch|asian market|fiesta mart|mi tienda|tienda|carniceria)\b",
            re.I,
        ),
    ),
    (
        "mobile_or_commissary",
        re.compile(r"\b(?:food truck|truck|trailer|commissary|mobile|catering)\b", re.I),
    ),
]
_GREEK = {
    "alpha",
    "beta",
    "gamma",
    "delta",
    "epsilon",
    "zeta",
    "eta",
    "theta",
    "iota",
    "kappa",
    "lambda",
    "mu",
    "nu",
    "xi",
    "omicron",
    "pi",
    "rho",
    "sigma",
    "tau",
    "upsilon",
    "phi",
    "chi",
    "psi",
    "omega",
}

NOT_PUBLIC_KINDS = frozenset(
    {"school", "childcare", "care_facility", "workplace_canteen", "residential_or_civic"}
)
NO_MENU_KINDS = frozenset({"retail_food"})
# Public places whose main business is not food: a menu may exist but is secondary.
FOOD_SECONDARY_KINDS = frozenset(
    {"lodging", "entertainment", "airport_or_event_site", "concession"}
)


_CATEGORY_KINDS: list[tuple[str, re.Pattern[str]]] = [
    (
        "care_facility",
        re.compile(r"assisted living|retirement home|senior citizen|nursing|hospital", re.I),
    ),
    ("school", re.compile(r"\bschool\b|child ?care|day ?care|preschool|> education\b", re.I)),
    ("lodging", re.compile(r"\bhotel\b|motel|bed and breakfast|hostel|^hotel$", re.I)),
    (
        "retail_food",
        re.compile(
            r"convenience|grocery|supermarket|liquor store|pharmacy|department store|big box|wholesale|"
            r"gas station|fuel|^(?:supermarket|convenience|department_store|alcohol|greengrocer|kiosk|chemist)$",
            re.I,
        ),
    ),
    (
        "entertainment",
        re.compile(r"movie theater|golf|strip club|event space|bowling|arena|stadium|museum", re.I),
    ),
    ("mobile_or_commissary", re.compile(r"food truck", re.I)),
]
_FOOD_SERVICE = re.compile(
    r"dining and drinking|^(?:restaurant|fast_food|cafe|bar|pub|biergarten|ice_cream|food_court)$",
    re.I,
)


def category_kind(categories: Iterable[str]) -> tuple[str, str]:
    """Kind implied by matched source categories, or ("", "") when any says food service.

    Used only when the name gives no kind: "Randall's #2475" is a grocery because
    OSM says ``shop=supermarket`` and Foursquare says "Grocery Store".
    """
    labels = [c for c in categories if c]
    if not labels or any(
        _FOOD_SERVICE.search(part.strip()) for c in labels for part in c.split(";")
    ):
        return "", ""
    for kind, pattern in _CATEGORY_KINDS:
        for label in labels:
            for part in label.split(";"):
                if pattern.search(part.strip()):
                    return kind, f"source category '{part.strip()}'"
    return "", ""


def facility_kind(raw_name: str) -> tuple[str, str]:
    """(kind, matched phrase) from name keywords; ("restaurant_or_unknown", "") by default.

    A heuristic proposal shown to the reviewer, never an automatic exclusion.
    """
    codes, name = split_prefixes(raw_name)
    site = next((c for c in codes if c in SITE_PREFIXES), "")
    if site:
        return "airport_or_event_site", site
    if sum(1 for t in normalize_name(name).split() if t in _GREEK) >= 2:
        return "residential_or_civic", "greek letters"
    for kind, pattern in _KIND_RULES:
        match = pattern.search(name)
        if match:
            return kind, match.group().strip()
    return "restaurant_or_unknown", ""
