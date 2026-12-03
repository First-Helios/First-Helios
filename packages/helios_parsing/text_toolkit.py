"""Seedless text extraction: generic processes that propose menu rows without a model.

Experimental (text-first benchmark). Each process reads a page's segmented blocks and the
pipeline's price reader (``prices.price_tokens``) and proposes ``OutputRow``s in the
extractor's own output format, so the proposals go through the same interpretation as
model answers (``page_template.llm_stream``: repairs, validator, [5b], [5d], [5c]). The
validator stays the judge: a process only proposes.

Processes (one universal set, no per-site or per-platform rules):

- ``inline``: a block printing a name and then its price(s) ("Nachos 12", "Nachos .... $12",
  "Small 8 / Large 12" after a name); extra prices become variants. A long prefix is cut at
  its first separator ("wink burger w/ brie, ... 14" names "wink burger").
- ``next_price``: a run of price lines (blocks printing only prices and short labels:
  "$6.50", "$6.00/cup", "Cup $3.24 | Large $10.24") takes its name from the blocks before it,
  back to the previous price: the candidate sharing the page's dominant name signature (tag
  and classes of names right before their price), else the nearest. Badges (short texts the
  page repeats, "NEW") and repeats of the name are skipped.

(v6) Wine lists are out of scope, as in the labels and the model prompt (ADR-0013
Amendment 15). A row whose name sits under a heading the page titles as wine
(``output.wine_section``) is emitted under that heading as its section, as the model does:
``rows_of`` drops it, and [5d] adds nothing below it (``page_template.raw_sections``).
A heading is an h1-h6 line or, as in ``page_template``, a short unpriced line no proposal
names that is not a comma list (an ingredient line, "aperol, la marca prosecco"). A wine
heading opens a wine section; an h1 never does (it titles the page: "wink wine bar"). An hN
wine heading is closed by the next h1-hN line (in chrome too); any other wine heading by
the next heading of any kind. Price blocks inside a wine section are out of the
self-check's scope too (``scan(...).out_of_scope``).

(v7) Precision: wrong-name claims hide a chunk from the fallback, so v7 names fewer rows
wrongly and leaves more unnamed.

- The name signature is the one, of those printed before at least half as many price lines
  as the most common, whose texts read least like descriptions (v6 took the block right
  before the price, a description on name / description / price layouts). Class tokens
  lose their instance suffixes ("kt-adv-heading131_19dca6-08").
- A name the previous item printed again after its price is an echo, not the next name.
- A page whose name-signature candidates come in pairs takes the last of a pair when the
  firsts read clearly more like prose (name / price / description layouts).
- A header (heading line or table header cell) whose signature spans two or more price
  runs at the median is a section title, never an item name; adjacent headers are one.
- Lead-ins ("Nutritional Info:") and nutrition facts ("Protein: 18g") are not names.
- A block whose later prices are led by words that are not short labels prints several
  items: no row ("Drip 3.5 / 4.25 | Pour Over mkt | Iced Coffee 4.5").
- A run of labeled price lines whose labels recur in three or more runs lists options
  under the name above it ("Tofu: $15.95", "Shrimp: $16.95"), not dishes.
- A price "each" names none of the items it prices ("3.75 EACH" over a list).
- A page printing prices only in chrome (each price a ``<button>``) has its menu there.

``scan(...).scope`` holds the price blocks the self-check counts.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from packages.helios_parsing.output import ExtractorOutput, OutputRow, OutputSection, wine_section
from packages.helios_parsing.prices import price_tokens

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from packages.helios_parsing.prices import PriceToken
    from packages.helios_parsing.segment import Block

TOOLKIT_VERSION = "text-toolkit-v7"
NAME_WORDS = 10  # a name prints at most this many words
LABEL_WORDS = 3  # a price line's label prints at most this many words
LOOK_BACK = 4  # blocks before a price line searched for its name
BADGE_REPEATS = 3  # a short text printed this often on the page is a badge, not a name
NEAREST_MARGIN = 3  # (v7) the order vote needs at least this many more prose firsts than lasts
CHROME_PRICES = 3  # (v7) price blocks only in chrome, at least this many: the menu is there
OPTION_RUNS = 3  # (v7) a label printed in this many listed runs is an option, not a dish
SHORT_HEADING_WORDS = 4  # an unpriced line this short, named by no proposal, reads as a heading
_ALPHA = re.compile(r"[^\W\d_]")
_DIGIT = re.compile(r"\d")
_NUMBERED = re.compile(r"^(?:#?\d+[a-z]?|[a-z]{1,2}\d+)[.):]\s+", re.I)  # "1. ", "A5: ", "#3) "
_TRIM = " \t.·•…-–—|:$€£,/*()[]"
_SENTENCE_END = re.compile(r"[.!?]\s*$")
# size, unit and serving words: a lone "Small 8" line is a variant, "Nachos 12" a dish
_SIZE = re.compile(
    r"^(?:(?:sm|small|med|medium|lg|large|xl|reg|regular|mini|half|full|whole|single|double|"
    r"triple|cup|bowl|glass|bottle|carafe|pint|pitcher|can|quart|gallon|tray|pan|plate|order|"
    r"side|slice|piece|pieces|pc|pcs|dozen|each|ea|lb|lbs|oz|kid|kids|lunch|dinner|"
    r"\d+\s*(?:\"|in|inch|oz|pc|pcs|pieces?|lb|lbs|ct)?)\.?\s*)+$",
    re.I,
)
_EACH = re.compile(r"^(?:each|ea)\.?$", re.I)
_CUT = re.compile(r"\s(?:w/|with\b|-|–|—|:|•|\()|[,(:•]")


@dataclass(frozen=True, slots=True)
class Proposal:
    process: str
    block_index: int
    row: OutputRow
    section: str


def _words(text: str) -> int:
    return len(text.split())


def _name_like(text: str) -> bool:
    """Short, has letters, not a sentence: a dish name rather than a description."""
    t = text.strip(_TRIM)
    if not t or not _ALPHA.search(t) or _words(t) > NAME_WORDS or len(t) > 80:
        return False
    return not (_SENTENCE_END.search(text) and _words(t) > 4) and t.count(",") < 2


def _short_name(text: str) -> str:
    """The name in a prefix: all of it when name-like, else the part before its first cut."""
    t = text.strip(_TRIM)
    if _name_like(t):
        return t
    m = _CUT.search(t)
    head = t[: m.start()].strip(_TRIM) if m else ""
    return head if head and _name_like(head) else ""


def _amount(tok: PriceToken) -> str:
    return format(tok.amount, "f")


def _segments(block: Block, toks: Sequence[PriceToken]) -> list[str]:
    """The texts between and around the block's prices: len(toks) + 1 pieces."""
    ordered = sorted(toks, key=lambda t: t.start)
    out, pos = [], 0
    for tok in ordered:
        out.append(block.text[pos : tok.start])
        pos = tok.end
    out.append(block.text[pos:])
    return out


def _price_line(block: Block, toks: Sequence[PriceToken]) -> list[tuple[PriceToken, str]] | None:
    """(price, label) pairs when the block prints only prices with short labels, else None.

    Labels sit before each price ("Cup $3.24 | Large $10.24") unless the block opens with a
    price, then after it ("$6.00/cup"). A trailing description after a bullet is ignored.
    """
    if not toks:
        return None
    ordered = sorted(toks, key=lambda t: t.start)
    segs = [s.strip(_TRIM) for s in _segments(block, ordered)]
    segs[-1] = re.split(r"\s[•·]\s|\s[-–—]\s", segs[-1])[0].strip(_TRIM)
    if any(_words(s) > LABEL_WORDS for s in segs):
        return None
    if not segs[0]:  # opens with a price: labels follow
        labels = segs[1:]
    else:
        labels = segs[:-1]
        if segs[-1] and _ALPHA.search(segs[-1]):
            return None
    return [(t, lab if _ALPHA.search(lab) else "") for t, lab in zip(ordered, labels, strict=True)]


# menu notes and add-on lines: "available for an additional", "Add avocado", "Served daily from"
_NOTE = re.compile(
    r"^(?:\+|add\b|adds\b|additional\b|extra\b|sub\b|substitute|upgrade|choose\b|choice of\b|"
    r"ask\b|served\b|available\b|includes?\b|from\b|starting\b|plus\b)"
    r"|\b(?:available|additional|substitut\w*|upgrade|ask your|served (?:daily|with|until)|"
    r"delivery|per person|minimum|optional|your choice|choice of|starting at|happy hour|"
    r"most liked|serving size|suite|drive|street|blvd|hwy)\b"
    r"|\ball\b.*\bserved\b|\d\s*(?:am|pm)\b"
    r"|\b(?:for|an|at|of|from|to|the|a|add|and|or|with)$|[+#]$",
    re.I,
)
# (v7) a lead-in ("Nutritional Info:") or a nutrition fact ("Protein: 18g", "Calories 450")
_LEAD_IN = re.compile(
    r":\s*$|^\W*(?:calories|cals?|kcal|fat|saturated fat|trans fat|carbs?|carbohydrates|protein|"
    r"sodium|sugars?|fiber|cholesterol)\b\s*:?\s*\d",
    re.I,
)
# image and control text glued to a name: "Ceviche photo"
_ALT = re.compile(r"\s+(?:photo|image|picture|icon|logo|thumbnail)$", re.I)
_FUNCTION = re.compile(r"\b(?:on|the|with|and|of|in|our|your|a|an|to|served|topped|tossed)\b", re.I)
_SENTENCE = re.compile(r"[.!?]\s+\S")


def _clean(name: str) -> str:
    """Drop text cut by the price reader ("SAUSAGE(540 cal", "10.6oz) Beef") and alt suffixes."""
    t = name
    close = t.find(")")
    if close != -1 and "(" not in t[:close]:
        t = t[close + 1 :]
    opened = t.rfind("(")
    if opened != -1 and ")" not in t[opened:]:
        t = t[:opened]
    return _ALT.sub("", t.strip(_TRIM)).strip(_TRIM)


def _descriptive(prefix: str) -> bool:
    """A prefix that reads as a description: a sentence, a list, or mostly lower-case prose
    of four or more words ("Fried cauliflower tossed in masala")."""
    t = prefix.strip(_TRIM)
    words = [w for w in t.split() if _ALPHA.search(w)]
    lower = sum(w[:1].islower() for w in words)
    prose = len(words) >= 4 and lower * 2 >= len(words) and (bool(_FUNCTION.search(t)) or "," in t)
    return (
        bool(_SENTENCE.search(t))
        or t.count(",") >= 2
        or prose
        or (bool(_FUNCTION.search(t)) and t[:1].islower())
    )


def _class_token(token: str) -> str:
    """(v7) A class token without its instance suffix: trailing ``-``/``_`` parts holding a
    digit are dropped ("kt-adv-heading131_19dca6-08" -> "kt-adv-heading131"); a token with no
    separator is kept whole (hashed names such as "sOQ8RRu" are shared by a layout's blocks)."""
    while True:
        head, sep, tail = max(token.rpartition("-"), token.rpartition("_"), key=lambda p: len(p[0]))
        if not sep or not head or not _DIGIT.search(tail):
            return token
        token = head


def _header(block: Block) -> bool:
    """(v7) A heading line or a table header cell."""
    return block.heading or block.tag == "th"


def _signature(block: Block) -> tuple[str, str]:
    return block.tag, " ".join(_class_token(t) for t in block.classes.split())


def _section_titles(blocks: Sequence[Block], toks: Sequence[Sequence[PriceToken]]) -> list[bool]:
    """(v7) Per block: a header (heading line or table header cell) whose signature heads a
    section, not an item. Each header's span runs to the next header of its signature; a
    signature whose spans hold two or more price runs at the median is a section title's
    ("BREAKFAST SIDES" over its list), one an item's ("Tuna (Maguro)*" over its prices)."""
    by_sig: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, b in enumerate(blocks):
        if _header(b) and not b.in_chrome and not toks[i]:
            by_sig[_signature(b)].append(i)
    starts = [
        i
        for i, b in enumerate(blocks)
        if toks[i] and not b.in_chrome and not (i and toks[i - 1] and not blocks[i - 1].in_chrome)
    ]
    out = [False] * len(blocks)
    for at in by_sig.values():
        # adjacent headers of one signature are one header (a table's header row)
        heads = [i for k, i in enumerate(at) if not k or at[k - 1] != i - 1]
        spans = [
            sum(1 for s in starts if a < s < b)
            for a, b in zip(heads, [*heads[1:], len(blocks)], strict=True)
        ]
        if sorted(spans)[len(spans) // 2] >= 2:
            for i in at:
                out[i] = True
    return out


def _level(block: Block) -> int:
    """1-6 for an h1-h6 line, else 7."""
    if block.heading and len(block.tag) == 2 and block.tag[0] == "h" and block.tag[1] in "123456":
        return int(block.tag[1])
    return 6 if block.heading else 7


def _prose(text: str) -> bool:
    """A text that reads as a description rather than a dish name: descriptive, a sentence, or
    opening in lower case ("comes with homemade sauce", "homemade with love!")."""
    t = _NUMBERED.sub("", text.strip(_TRIM)).strip(_TRIM)
    return _descriptive(t) or t[:1].islower() or bool(_SENTENCE_END.search(text.strip()))


def _cased(text: str) -> bool:
    """Prints letters with case, so ``_prose`` can judge it ("春卷" cannot be judged)."""
    return any(c.isupper() or c.islower() for c in text)


def _price_windows(
    blocks: Sequence[Block],
    toks: Sequence[Sequence[PriceToken]],
    lines: Sequence[object],
    window: Callable[[int, int], list[int]],
) -> list[list[int]]:
    """The name candidates before each run of price lines (one window per run)."""
    out = []
    prev = -1
    for i, b in enumerate(blocks):
        if not toks[i] or b.in_chrome:
            continue
        if lines[i] is not None and prev != i - 1:
            out.append(window(i, prev))
        prev = i
    return out


def _name_signature(
    blocks: Sequence[Block],
    toks: Sequence[Sequence[PriceToken]],
    lines: Sequence[object],
    window: Callable[[int, int], list[int]],
) -> tuple[str, str] | None:
    """(v7) The page's name signature: of the signatures printed before at least half as many
    price lines as the most common one, the one whose texts read least like descriptions
    (then the shorter, then the more common).

    v6 took the signature printed right before price lines, which on name / description /
    price layouts is the description's.
    """
    windows: Counter[tuple[str, str]] = Counter()
    texts: dict[tuple[str, str], list[str]] = defaultdict(list)
    for cands in _price_windows(blocks, toks, lines, window):
        seen = set()
        for j in cands:
            s = _signature(blocks[j])
            texts[s].append(blocks[j].text)
            seen.add(s)
        windows.update(seen)
    if not windows:
        return None
    top = max(windows.values())
    common = [s for s, n in windows.items() if n * 2 >= top]

    def score(s: tuple[str, str]) -> tuple[float, float, int]:
        ts = texts[s]
        return (
            sum(_prose(t) for t in ts) / len(ts),
            sum(_words(t) for t in ts) / len(ts),
            -windows[s],
        )

    return min(common, key=score)


@dataclass(frozen=True, slots=True)
class Scan:
    proposals: list[Proposal]
    out_of_scope: frozenset[int]  # (v6) indices of price blocks inside a wine section
    # (v7) indices of the price blocks the self-check counts: outside chrome (or in it, when
    # the page prints its prices only there) and not out of scope
    scope: frozenset[int]


def _wine_blocks(
    blocks: Sequence[Block], toks: Sequence[Sequence[PriceToken]], named: set[int]
) -> list[str | None]:
    """(v6) Per block: the wine heading of the section it sits in, else None."""
    out: list[str | None] = []
    wine: int | None = None  # the open wine heading's level (7: not an h1-h6 line)
    heading = ""
    for i, b in enumerate(blocks):
        level = _level(b)
        if b.in_chrome:
            if wine is not None and level <= wine:  # an h1-h6 line in chrome only closes
                wine = None
        elif (
            not toks[i]
            and i not in named
            and (level < 7 or (_words(b.text) <= SHORT_HEADING_WORDS and "," not in b.text))
            and (wine is None or wine == 7 or level <= wine)
        ):
            wine = level if level > 1 and wine_section(b.text) else None
            heading = b.text.strip(_TRIM)
        out.append(heading if wine is not None else None)
    return out


def propose(blocks: Sequence[Block]) -> list[Proposal]:
    """Every process's proposals for one page, in block order."""
    return scan(blocks).proposals


def _chrome_prices(blocks: Sequence[Block], toks: Sequence[Sequence[PriceToken]]) -> list[Block]:
    """(v7) A page printing no price outside chrome but CHROME_PRICES or more inside it (each
    price a ``<button>``) has its menu there: those price blocks are read as content."""
    priced = [i for i, t in enumerate(toks) if t]
    if any(not blocks[i].in_chrome for i in priced) or len(priced) < CHROME_PRICES:
        return list(blocks)
    return [replace(b, in_chrome=False) if toks[i] else b for i, b in enumerate(blocks)]


def scan(blocks: Sequence[Block]) -> Scan:
    """The page's proposals and the price blocks in and out of the self-check's scope."""
    toks = price_tokens(list(blocks))
    blocks = _chrome_prices(blocks, toks)
    texts = Counter(b.text.strip().casefold() for b in blocks)
    badge = [
        _words(b.text) <= LABEL_WORDS and texts[b.text.strip().casefold()] >= BADGE_REPEATS
        for b in blocks
    ]
    lines = [None if b.in_chrome else _price_line(b, toks[i]) for i, b in enumerate(blocks)]

    def candidate(i: int) -> bool:
        b = blocks[i]
        return (
            not b.in_chrome
            and not toks[i]
            and not badge[i]
            and _name_like(b.text)
            and not _NOTE.search(b.text.strip(_TRIM))
            and not _LEAD_IN.search(b.text)
        )

    section_title = _section_titles(blocks, toks)

    def window(i: int, prev_price: int) -> list[int]:
        """Name candidates for a price at block i, back to the previous price; (v7) a section
        title is no item's name."""
        cands = [
            j
            for j in range(max(prev_price + 1, i - LOOK_BACK), i)
            if candidate(j) and not section_title[j]
        ]
        # the name printed twice (image alt, then heading): keep its last copy
        cands = [
            j for j in cands if not any(blocks[k].text == blocks[j].text for k in cands if k > j)
        ]
        if prev_price < 0:
            return cands
        # (v7) the previous item's name printed again after its price is an echo, not a name
        before = {
            blocks[k].text.strip().casefold()
            for k in range(max(0, prev_price - LOOK_BACK), prev_price)
        }
        return [j for j in cands if blocks[j].text.strip().casefold() not in before]

    name_sig = _name_signature(blocks, toks, lines, window)
    # (v7) two candidates of the name signature before one price: the page's names are the
    # first (name / description / price) or the last (name / price / description: the window
    # opens on the previous item's description); the position that reads less like prose
    pairs = [
        typed
        for typed in (
            [j for j in cands if _signature(blocks[j]) == name_sig]
            for cands in _price_windows(blocks, toks, lines, window)
        )
        if len(typed) > 1 and _cased(blocks[typed[0]].text) and _cased(blocks[typed[-1]].text)
    ]
    margin = sum(_prose(blocks[t[0]].text) for t in pairs) - sum(
        _prose(blocks[t[-1]].text) for t in pairs
    )
    nearest = margin >= max(NEAREST_MARGIN, len(pairs) / 4)

    def look_back(i: int, prev_price: int) -> int | None:
        cands = window(i, prev_price)
        if not cands:
            return None
        typed = [j for j in cands if _signature(blocks[j]) == name_sig]
        if typed:
            return typed[-1] if nearest else typed[0]
        return cands[-1]

    def inline(i: int, prev_price: int) -> list[OutputRow]:
        block = blocks[i]
        ordered = sorted(toks[i], key=lambda t: t.start)
        segs = _segments(block, ordered)
        prefix = segs[0].strip(_TRIM)
        own = _clean(_short_name(prefix))
        sized = bool(own) and bool(_SIZE.match(own.replace("|", " ")))
        named = look_back(i, prev_price) if (sized or not own or _descriptive(prefix)) else None
        labels = [segs[k].strip(_TRIM) if k else "" for k in range(len(ordered))]
        if named is not None:
            name, row_block = blocks[named].text.strip(_TRIM), blocks[named].id
            # the first price's label: the size words or the prefix's last short clause
            tail = re.split(r"[.!?,]\s+", prefix)[-1].strip(_TRIM)
            labels[0] = tail if _words(tail) <= LABEL_WORDS else ""
        elif own and not sized and not _NOTE.search(own):
            name, row_block = own, block.id
        else:
            return []
        # (v7) a later price led by words that are no short label: the block prints several
        # items ("Drip 3.5 / 4.25 | Pour Over mkt | Iced Coffee 4.5"), not one with variants
        if any(
            _ALPHA.search(lab) and (_words(lab) > LABEL_WORDS or _NOTE.search(lab))
            for lab in labels[1:]
        ):
            return []
        rows = []
        for tok, label in zip(ordered, labels, strict=True):
            ok = _ALPHA.search(label) and _words(label) <= LABEL_WORDS and not _NOTE.search(label)
            rows.append(
                OutputRow(
                    row_block,
                    name,
                    _amount(tok),
                    label if (ok and len(ordered) > 1 or ok and named is not None) else "",
                )
            )
        return rows

    def _listed(k: int) -> bool:
        """A one-price line led by a label that is not a size: an item line."""
        pairs = lines[k] or []
        lead = _segments(blocks[k], toks[k])[0].strip(_TRIM) != ""
        return lead and len(pairs) == 1 and bool(pairs[0][1]) and not _SIZE.match(pairs[0][1])

    # (v7) labels of listed runs, by the number of runs printing them: options ("Tofu",
    # "Shrimp") recur under item after item, dishes do not
    runs_of: Counter[str] = Counter()
    k = 0
    while k < len(blocks):
        if lines[k] is None:
            k += 1
            continue
        end = k
        while end + 1 < len(blocks) and lines[end + 1] is not None:
            end += 1
        if end > k and all(_listed(m) for m in range(k, end + 1)):
            runs_of.update({(lines[m] or [])[0][1].casefold() for m in range(k, end + 1)})
        k = end + 1

    def options(run: list[int]) -> bool:
        """A listed run whose labels mostly recur in OPTION_RUNS or more runs: options."""
        return 2 * sum(
            runs_of[(lines[m] or [])[0][1].casefold()] >= OPTION_RUNS for m in run
        ) >= len(run)

    out: list[Proposal] = []
    section = ""
    prev_price = -1
    i = 0
    while i < len(blocks):
        block = blocks[i]
        if block.heading and not toks[i]:
            section = block.text.strip(_TRIM)[:80]
        if block.in_chrome or not toks[i]:
            i += 1
            continue
        run = [i]  # consecutive price lines share one name
        if lines[i] is not None:
            while run[-1] + 1 < len(blocks) and lines[run[-1] + 1] is not None:
                run.append(run[-1] + 1)
            labels = [lab for _, lab in lines[i] or []]
            lead = _segments(block, toks[i])[0].strip(_TRIM) != ""
            lone = len(run) == 1 and lead and len(labels) == 1 and not _SIZE.match(labels[0])
        if lines[i] is None or lone:  # prices printed with words: an inline row
            out.extend(Proposal("inline", i, r, section) for r in inline(i, prev_price))
            prev_price = i
            i += 1
            continue
        if len(run) > 1 and all(_listed(k) for k in run) and not options(run):
            # "Sausage & Egg 4.00" lines under a heading: each label is a dish, not a size
            for k in run:
                out.extend(Proposal("inline", k, r, section) for r in inline(k, k - 1))
            prev_price = run[-1]
            i = run[-1] + 1
            continue
        j = look_back(i, prev_price)
        # (v7) a price for each of several items ("3.75 EACH" over "BACON | SAUSAGE | HAM")
        # names none of them: left to the fallback
        if j is not None and not any(_EACH.match(lab) for k in run for _, lab in lines[k] or []):
            name = _clean(blocks[j].text)
            for k in run:
                for tok, label in lines[k] or []:
                    out.append(
                        Proposal(
                            "next_price",
                            j,
                            OutputRow(blocks[j].id, name, _amount(tok), label),
                            section,
                        )
                    )
        prev_price = run[-1]
        i = run[-1] + 1
    # a short name proposed in three or more places is page furniture ("Preview", "From")
    names = Counter((p.row.name.casefold()) for p in out if _words(p.row.name) <= 2)
    blocks_of = defaultdict(set)
    for p in out:
        blocks_of[p.row.name.casefold()].add(p.row.block)
    kept = [
        p
        for p in out
        if not (
            names[p.row.name.casefold()] and len(blocks_of[p.row.name.casefold()]) >= BADGE_REPEATS
        )
    ]
    index = {b.id: i for i, b in enumerate(blocks)}
    wine = _wine_blocks(blocks, toks, {index[p.row.block] for p in out})
    out_of_scope = frozenset(
        i for i, w in enumerate(wine) if w and toks[i] and not blocks[i].in_chrome
    )
    return Scan(
        [
            Proposal(p.process, p.block_index, p.row, wine[index[p.row.block]] or p.section)
            for p in kept
        ],
        out_of_scope,
        frozenset(i for i, t in enumerate(toks) if t and not blocks[i].in_chrome) - out_of_scope,
    )


def as_output(proposals: Sequence[Proposal]) -> ExtractorOutput:
    """The proposals as one extractor answer, grouped by section in page order."""
    by_section: dict[str, list[OutputRow]] = defaultdict(list)
    for p in proposals:
        by_section[p.section].append(p.row)
    return ExtractorOutput(tuple(OutputSection(k, tuple(v)) for k, v in by_section.items()))
