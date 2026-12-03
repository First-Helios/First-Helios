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
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from packages.helios_parsing.output import ExtractorOutput, OutputRow, OutputSection, wine_section
from packages.helios_parsing.prices import price_tokens

if TYPE_CHECKING:
    from collections.abc import Sequence

    from packages.helios_parsing.prices import PriceToken
    from packages.helios_parsing.segment import Block

TOOLKIT_VERSION = "text-toolkit-v6"
NAME_WORDS = 10  # a name prints at most this many words
LABEL_WORDS = 3  # a price line's label prints at most this many words
LOOK_BACK = 4  # blocks before a price line searched for its name
BADGE_REPEATS = 3  # a short text printed this often on the page is a badge, not a name
SHORT_HEADING_WORDS = 4  # an unpriced line this short, named by no proposal, reads as a heading
_ALPHA = re.compile(r"[^\W\d_]")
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


def _signature(block: Block) -> tuple[str, str]:
    return block.tag, block.classes


def _level(block: Block) -> int:
    """1-6 for an h1-h6 line, else 7."""
    if block.heading and len(block.tag) == 2 and block.tag[0] == "h" and block.tag[1] in "123456":
        return int(block.tag[1])
    return 6 if block.heading else 7


@dataclass(frozen=True, slots=True)
class Scan:
    proposals: list[Proposal]
    out_of_scope: frozenset[int]  # (v6) indices of price blocks inside a wine section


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


def scan(blocks: Sequence[Block]) -> Scan:
    """The page's proposals and the price blocks out of the toolkit's scope."""
    toks = price_tokens(list(blocks))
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
        )

    # the page's name signature: names printed right before their price line
    sig = Counter(
        _signature(blocks[i - 1]) for i in range(1, len(blocks)) if lines[i] and candidate(i - 1)
    )
    name_sig = sig.most_common(1)[0][0] if sig else None

    def look_back(i: int, prev_price: int) -> int | None:
        cands = [j for j in range(max(prev_price + 1, i - LOOK_BACK), i) if candidate(j)]
        # the name printed twice (image alt, then heading): keep its last copy
        cands = [
            j for j in cands if not any(blocks[k].text == blocks[j].text for k in cands if k > j)
        ]
        if not cands:
            return None
        typed = [j for j in cands if _signature(blocks[j]) == name_sig]
        return typed[0] if typed else cands[-1]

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
        if len(run) > 1 and all(_listed(k) for k in run):
            # "Sausage & Egg 4.00" lines under a heading: each label is a dish, not a size
            for k in run:
                out.extend(Proposal("inline", k, r, section) for r in inline(k, k - 1))
            prev_price = run[-1]
            i = run[-1] + 1
            continue
        j = look_back(i, prev_price)
        if j is not None:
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
    return Scan(
        [
            Proposal(p.process, p.block_index, p.row, wine[index[p.row.block]] or p.section)
            for p in kept
        ],
        frozenset(i for i, w in enumerate(wine) if w and toks[i] and not blocks[i].in_chrome),
    )


def as_output(proposals: Sequence[Proposal]) -> ExtractorOutput:
    """The proposals as one extractor answer, grouped by section in page order."""
    by_section: dict[str, list[OutputRow]] = defaultdict(list)
    for p in proposals:
        by_section[p.section].append(p.row)
    return ExtractorOutput(tuple(OutputSection(k, tuple(v)) for k, v in by_section.items()))
