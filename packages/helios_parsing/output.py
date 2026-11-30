"""Extractor output → validator rows: parsing, truncated-output recovery and row repairs.

Ported from ``spikes/menu_model/extract.py`` (``parse_output``, ``rows_of`` with
``repair=True``) with process v2 and stitch v3 hard-wired (ADR-0013 §1).

``parse_output`` reads one chunk's generated text. Grammar-constrained output is
compact JSON (``prompt.GRAMMAR``); a generation cut off by the token cap leaves
it unterminated, and the rows it completed before that are still real
extractions, so they are recovered in order and the output is marked
``recovered``.

``rows_of`` turns a page's chunk outputs into ``validator.Row``s, applying the
generic repairs in the spike's order ((v7) after dropping the rows of a wine list's
section, ``wine_section``: out of scope, Amendment 15):

1. a price printed in the variant slot with the price slot empty moves to the
   price (small models lose the key order; v5: any form ``prices`` reads,
   "12.5 USD");
2. stitch v3 (``stitch.stitch``): split lines re-assembled into items, price
   fill, variant completion;
3. drop a variant with no letters unless the item prints that diameter paired
   with its amount (v10) or the variant is a count in a "3/6" item name (v8);
4. drop a variant whose words are all in the name ("(L)" copied from "Orange
   Chicken (L)"), with the same diameter and count-pair exceptions;
4b. (v4) a variant that is no price's printed label near the item ("chilled, hot,
   or spicy": a description put in the variant slot) is dropped
   (``drop_unprinted_variants``; v5: the validator's labels, column headers
   included; v9: near the block printing the name, not the claimed block);
4c. (v6) a row named by a whole list of names printed in its block ("Deep Eddy,
   Tito's Handmade Vodka, Absolut Vodka") becomes one row per name, each with the
   row's price and variant (``split_listed``); a choice ("Mango, Peach or Guava")
   stays one row;
4d. (v7) a row named by its description takes the short title line printed right
   above it (``name_by_title``); a diet mark glued to the end of a name ("Thighgf",
   "PotatoV") is dropped (``strip_diet_marks``);
5. exact duplicates (same name tokens, variant, amount, section, claimed block)
   collapse to one; a dish printed again in another inline menu is kept (v4).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from packages.helios_parsing.prices import (
    INCH_LABEL,
    PriceToken,
    price_tokens,
    read_amount,
    read_money,
)
from packages.helios_parsing.resolve import pair_position
from packages.helios_parsing.stitch import FILL_GAP, name_block, price_only, stitch
from packages.helios_parsing.validator import (
    Row,
    block_tokens,
    label_tokens,
    list_names,
    list_price,
    norm_tokens,
    parse_amount,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from decimal import Decimal

    from packages.helios_parsing.dom_sections import Placed
    from packages.helios_parsing.segment import Block

# ``rows_of``'s repairs and stitch v3 together; part of the pipeline version.
REPAIRS_VERSION = "repairs-v14"

# (v7) wine lists are out of scope (ADR-0013 Amendment 15): a section whose heading names
# wine ("Wine by the Glass", "Sparkling", "Champagne"), or is only colour words and their
# modifiers ("Red", "Italian Reds", "Rosé & White"), unless it also names another kind of
# dish or drink ("Beer & Wine", "Prosecco Cocktails"). A dish that names a colour ("Red
# Oil Dumpling", "White Pizza") is no wine heading.
_WINE = re.compile(
    r"(?i)\b(wines?|vinos?|sparkling|bubbles|champagnes?|cava|prosecco|by the (glass|bottle)|cellar)\b"
)
_NOT_WINE = re.compile(
    r"(?i)\b(beers?|cocktails?|meats?|entr[eé]es?|pizzas?|sauces?|chicken|fish|rice|beans|chocolate)\b"
)
_COLOURS = frozenset({"red", "reds", "white", "whites", "rosé", "rosés", "rose", "roses"})
_COLOUR_GLUE = frozenset(
    {
        "and",
        "the",
        "by",
        "glass",
        "bottle",
        "house",
        "other",
        "our",
        "local",
        "italian",
        "french",
        "spanish",
        "california",
        "texas",
    }
)
_WORDS = re.compile(r"[^\W\d_]+")


def wine_section(heading: str | None) -> bool:
    """A wine list's section: rows under it are not extracted, labels under it not scored."""
    if not heading or _NOT_WINE.search(heading):
        return False
    if _WINE.search(heading):
        return True
    words = {w.lower() for w in _WORDS.findall(heading)}
    return bool(words & _COLOURS) and words <= _COLOURS | _COLOUR_GLUE


_SECTION = re.compile(r'"section"\s*:\s*("(?:[^"\\]|\\.)*")')
_ITEM = re.compile(r'\{\s*"b"\s*:[^{}]*\}')
_AMOUNT_ONLY = re.compile(r"^\$?\s?\d{1,4}(?:[.,]\d{1,2})?$")


@dataclass(frozen=True, slots=True)
class OutputRow:
    """One generated item, as the model wrote it: ``{"b","n","p","v"}``."""

    block: str
    name: str
    price: str
    variant: str


@dataclass(frozen=True, slots=True)
class OutputSection:
    section: str
    rows: tuple[OutputRow, ...]


@dataclass(frozen=True, slots=True)
class ExtractorOutput:
    """One chunk's parsed output."""

    sections: tuple[OutputSection, ...]
    recovered: bool = False  # not valid JSON; the complete rows were recovered in order

    @property
    def priced_rows(self) -> int:
        return sum(1 for section in self.sections for row in section.rows if row.price)


def _row_of_item(item: dict[str, Any]) -> OutputRow:
    return OutputRow(
        block=str(item.get("b", "")),
        name=str(item.get("n", "")),
        price=str(item.get("p", "")),
        variant=str(item.get("v", "")),
    )


def _from_json(value: dict[str, Any]) -> ExtractorOutput:
    sections = value.get("sections")
    out: list[OutputSection] = []
    for section in sections if isinstance(sections, list) else []:
        if not isinstance(section, dict):
            continue
        items = section.get("items")
        rows = tuple(
            _row_of_item(item)
            for item in (items if isinstance(items, list) else [])
            if isinstance(item, dict)
        )
        out.append(OutputSection(str(section.get("section") or ""), rows))
    return ExtractorOutput(tuple(out))


def _recover(content: str) -> ExtractorOutput:
    """Every complete section name and item in ``content``, in order."""
    events = sorted(
        [(m.start(), True, m) for m in _SECTION.finditer(content)]
        + [(m.start(), False, m) for m in _ITEM.finditer(content)],
        key=lambda event: event[0],
    )
    sections: list[tuple[str, list[OutputRow]]] = []
    for _, is_section, match in events:
        if is_section:
            try:
                name = json.loads(match.group(1))
            except ValueError:
                continue
            sections.append((str(name), []))
            continue
        if not sections:
            sections.append(("", []))
        try:
            item = json.loads(match.group(0))
        except ValueError:
            continue
        if isinstance(item, dict):
            sections[-1][1].append(_row_of_item(item))
    return ExtractorOutput(
        tuple(OutputSection(name, tuple(rows)) for name, rows in sections), recovered=True
    )


def parse_output(content: str) -> ExtractorOutput:
    """One chunk's generated text; unterminated or malformed JSON is recovered row by row."""
    try:
        value = json.loads(content)
    except ValueError:
        return _recover(content)
    return _from_json(value) if isinstance(value, dict) else _recover(content)


def rows_of(
    outputs: Sequence[ExtractorOutput], blocks: Sequence[Block], placed: Sequence[Placed] = ()
) -> list[Row]:
    """A page's rows from its chunk outputs (in chunk order), repaired and stitched."""
    rows: list[Row] = []
    for output in outputs:
        for section in output.sections:
            for raw in section.rows:
                block, name, price, variant = (
                    raw.block.strip(),
                    raw.name.strip(),
                    raw.price.strip(),
                    raw.variant.strip(),
                )
                if not price and (_AMOUNT_ONLY.match(variant) or read_amount(variant)):
                    price, variant = variant, ""
                if (
                    variant
                    and not any(ch.isalpha() for ch in variant)
                    and not _DIAMETER_VARIANT.fullmatch(variant)
                    and not pair_position(name, variant)
                ):
                    variant = ""
                if name and not wine_section(section.section):
                    rows.append(
                        Row(
                            item=name,
                            amount=price or None,
                            variant=variant or None,
                            section=section.section or None,
                            claimed_block=block or None,
                        )
                    )
    # stitch before dedupe: identical price lines repeat; after it, "$7.50/Medium"
    # must still have read as a price line there
    rows = stitch(rows, blocks)
    rows = repair_portion_rows(rows, blocks)
    rows = anchor_early_diameters(rows, blocks)
    rows = drop_unprinted_variants(rows, blocks)
    rows = split_listed(rows, blocks)
    rows = name_by_title(rows, blocks)
    rows = strip_diet_marks(rows)
    rows = repair_card_portions(rows, blocks, placed)
    seen: set[tuple[str, str | None, str | None, str | None, str | None]] = set()
    unique: list[Row] = []
    for row in rows:
        key = (
            " ".join(norm_tokens(row.item)),
            row.variant,
            row.amount,
            row.section,
            row.claimed_block,
        )
        if key not in seen:
            seen.add(key)
            unique.append(row)
    return unique


NAME_ABOVE = 8  # (v9) blocks above a claim searched for the row's printed name


def printed_name_block(row: Row, blocks: Sequence[Block], index: dict[str, int]) -> int | None:
    """(v9) The block printing the row's name: the claimed one, else the nearest of the
    ``NAME_ABOVE`` blocks above it (a claim on the item's description or price line), else
    ``stitch.name_block``'s nearest within 2 (ADR-0017 item 1: claim drift)."""
    pos = index.get(row.claimed_block or "")
    if pos is None:
        return None
    toks = set(norm_tokens(row.item))
    for j in range(pos, max(-1, pos - 1 - NAME_ABOVE), -1):
        if toks and toks <= set(norm_tokens(blocks[j].text)):
            return j
    return name_block(row, blocks, index)


_DIAMETER_VARIANT = re.compile(r'([1-9][0-9]?)\s*["”″]?')


def _portion_prices(text: str) -> list[tuple[str, Decimal]] | None:
    """Read a complete line of price fields. An unrelated item or prose ends the run."""
    pairs = []
    for field in re.split(r"[|•]", text):
        money = read_money(field)
        if len(money) != 1:
            return None
        start, end, amount = money[0]
        before, after = field[:start].strip(), field[end:].strip()
        if not after and before.casefold() in {"", "slice"}:
            pairs.append((before.title(), amount))
            continue
        if after and (before or not after.startswith("/")):
            return None
        match = INCH_LABEL.fullmatch(before or after[1:].strip())
        if not match:
            return None
        pairs.append((match[1], amount))
    return pairs


def anchor_early_diameters(rows: Sequence[Row], blocks: Sequence[Block]) -> list[Row]:
    """Bind an early claim to a unique dish heading in its own printed section.

    Some answers advance through a row of sizes one block at a time while the
    capture also contains photos and descriptions. Use the physical section
    containing the claim, even when another tab repeats the same headings.
    """
    sections: dict[str, int] = {}
    titles: dict[tuple[int, str], list[int]] = {}
    section = None
    for pos, block in enumerate(blocks):
        if block.in_chrome or block.tag == "h1":
            section = None
        elif block.tag == "h2":
            section = pos
        if section is not None:
            sections[block.id] = section
            if block.tag == "h3":
                titles.setdefault((section, block.text.casefold()), []).append(pos)

    index = {b.id: i for i, b in enumerate(blocks)}
    out = []
    for row in rows:
        claim = row.claimed_block or ""
        section = sections.get(claim)
        size = _DIAMETER_VARIANT.fullmatch(row.variant or "")
        if (
            section is not None
            and size
            and blocks[section].text.casefold() == (row.section or "").casefold()
        ):
            matches = titles.get((section, row.item.casefold()), [])
            if len(matches) == 1 and index[claim] < matches[0]:
                title = matches[0]
                fields = []
                for pos in range(title + 1, len(blocks)):
                    block = blocks[pos]
                    if (
                        block.heading
                        or block.in_chrome
                        or not (pairs := _portion_prices(block.text))
                    ):
                        break
                    fields.extend(pairs)
                prices = dict(fields)
                if (
                    all(prices)
                    and len(prices) == len(fields)
                    and size[1] in prices
                    and prices[size[1]] == parse_amount(row.amount)
                ):
                    row = replace(row, claimed_block=blocks[title].id)
        out.append(row)
    return out


_SLICE_FIELDS = re.compile(r"^slice\s*\$.*[|•]", re.IGNORECASE)


def repair_portion_rows(rows: Sequence[Row], blocks: Sequence[Block]) -> list[Row]:
    """Bind a mixed slice/pie line to its adjacent dish title, never to a field label."""
    index = {b.id: i for i, b in enumerate(blocks)}
    fields = {i for i, block in enumerate(blocks) if _SLICE_FIELDS.match(block.text)}
    if not fields:
        return list(rows)
    owners = {blocks[i - 1].text.casefold() for i in fields if i > 0}
    out: list[Row] = []
    for row in rows:
        pos = index.get(row.claimed_block or "")
        if pos is None:
            out.append(row)
            continue
        if row.item.casefold() == "slice" and pos in fields:
            continue
        if row.item.casefold() not in owners:
            out.append(row)
            continue
        nearby = range(max(0, pos - FILL_GAP), min(len(blocks), pos + FILL_GAP + 1))
        titles = [j for j in nearby if blocks[j].text.casefold() == row.item.casefold()]
        if pos in titles:
            titles = [pos]
        if len(titles) != 1:
            ambiguous = any(j + 1 in fields for j in titles)
            out.append(replace(row, amount=None, variant=None) if ambiguous else row)
            continue
        j = titles[0]
        if (
            j + 1 not in fields
            or blocks[j + 1].heading
            or any(b.in_chrome for b in blocks[min(pos, j) : max(pos, j + 1) + 1])
            or any(b.heading for b in blocks[min(pos, j) + 1 : max(pos, j)])
        ):
            out.append(row)
            continue
        pairs = _portion_prices(blocks[j + 1].text) or []
        # This repair reads one complete mixed line. A continuation can
        # change the meaning of a portion or supply a conflicting amount.
        if j + 2 < len(blocks) and _portion_prices(blocks[j + 2].text) is not None:
            pairs = []
        if not pairs or not all(label for label, _ in pairs) or len(dict(pairs)) != len(pairs):
            out.append(replace(row, amount=None, variant=None, claimed_block=blocks[j].id))
            continue
        out.extend(
            replace(row, variant=label, amount=str(amount), claimed_block=blocks[j].id)
            for label, amount in pairs
        )
    return out


_SLICE_WHOLE = re.compile(
    r"Slice\s+(\$\s*\d+(?:\.\d{2})?)\s*[|•]\s*Whole\s+(\$\s*\d+(?:\.\d{2})?)", re.I
)


def repair_card_portions(
    rows: list[Row], blocks: Sequence[Block], placed: Sequence[Placed]
) -> list[Row]:
    """Read a slice/whole line inside the dish heading's own wrapper, in either order."""
    fields = {i: m for i, b in enumerate(blocks) if (m := _SLICE_WHOLE.fullmatch(b.text))}
    if not fields or not placed or [p.block for p in placed] != list(blocks):
        return rows
    index = {b.id: i for i, b in enumerate(blocks)}
    out = []
    for row in rows:
        title = index.get(row.claimed_block or "")
        if title is None or blocks[title].text.casefold() != row.item.casefold():
            out.append(row)
            continue
        node = placed[title].heading_node
        if node is None or placed[title].node_ids.index(node) == 0:
            out.append(row)
            continue
        ancestors = placed[title].node_ids
        wrapper = ancestors[ancestors.index(node) - 1]
        # A compact card contains the heading, field and optionally a description.
        lo, hi = max(0, title - 3), min(len(blocks), title + 4)
        card = [j for j in range(lo, hi) if wrapper in placed[j].node_ids]
        lines = fields.keys() & card
        if not lines or len(card) > 3:
            out.append(row)
            continue
        if (
            len(lines) != 1
            or any(
                blocks[j].in_chrome
                or (
                    j != title
                    and j not in lines
                    and (blocks[j].tag != "p" or read_money(blocks[j].text))
                )
                for j in card
            )
            or any(blocks[j].heading for j in lines)
        ):
            out.append(replace(row, amount=None, variant=None))
            continue
        (line,) = lines
        for label, price in zip(("Slice", "Whole"), fields[line].groups(), strict=True):
            out.append(
                replace(row, amount=price[1:].strip(), variant=label, portion_block=blocks[line].id)
            )
    owned_lines = {r.portion_block for r in out if r.portion_block}
    return [
        r for r in out if r.claimed_block not in owned_lines or not _SLICE_WHOLE.fullmatch(r.item)
    ]


def _printed_portions(
    row: Row, blocks: Sequence[Block], pos: int | None
) -> list[tuple[str, Decimal]]:
    if pos is None:
        return []
    name = re.match(re.escape(row.item) + r"(?=$|[\s:])", blocks[pos].text, re.IGNORECASE)
    if not name or _portion_prices(blocks[pos].text) is not None:
        # A price line beginning "Slice $4 | ..." supplies labels for the dish above.
        return []
    portions: list[tuple[str, Decimal]] = []
    for j in range(pos, min(pos + FILL_GAP + 1, len(blocks))):
        block = blocks[j]
        if block.in_chrome or (j > pos and block.heading):
            break
        line = block.text
        if j == pos:
            line = line[name.end() :].lstrip(" :")
            if not line:
                continue
        pairs = _portion_prices(line)
        if pairs is None:
            break
        portions.extend(pairs)
    return portions


_DIAMETER_PRICE_LINE = re.compile(
    rf"(?:Giant\s+)?{INCH_LABEL.pattern}(?:\s*\(\d+\s+lbs?\))?\s*[—–-]\s*(\$\s*\d+(?:\.\d{{2}})?)",
    re.IGNORECASE,
)


def claimed_diameter(row: Row, blocks: Sequence[Block], claim: int) -> Row:
    """Recover a missing diameter only from the answer's own printed price line."""
    match = _DIAMETER_PRICE_LINE.fullmatch(blocks[claim].text)
    if not match or parse_amount(match[2]) != parse_amount(row.amount):
        return row
    title = claim
    while title >= 0 and _DIAMETER_PRICE_LINE.fullmatch(blocks[title].text):
        title -= 1
    if title < 0 or blocks[title].in_chrome or blocks[title].text.casefold() != row.item.casefold():
        return row
    labels = set()
    for pos in range(title + 1, len(blocks)):
        block = blocks[pos]
        field = _DIAMETER_PRICE_LINE.fullmatch(block.text)
        if not field:
            break
        if field[1] in labels or block.in_chrome or block.heading:
            return row
        labels.add(field[1])
    return replace(row, variant=match[1], claimed_block=blocks[title].id)


def drop_unprinted_variants(rows: Sequence[Row], blocks: Sequence[Block]) -> list[Row]:
    """Rows whose variant isn't the label of any price printed near the item lose it.

    The prompt asks for the size/variant word printed next to the price; a small
    model sometimes copies the description there instead, and the validator then
    downgrades a correctly priced row (``variant_not_grounded``). Near = from 2 above
    to ``FILL_GAP`` below the block printing the row's name; (v9) that block, not the
    claimed one (``printed_name_block``: a claim on the item's description or price line
    decides as a claim on its name, ADR-0017 item 1), and above it only price-first lines
    ("$12", "Small $6"), not a note's words. Kept when nothing near prints a price
    (a shared section price) or the claimed block is unknown, and (v8) when it is a
    count of a "3/6" pair in the row's own name (``resolve.pair_position``: [5b]
    grounds it against the same-order price pair, Amendment 19 item 4).
    """
    index = {b.id: i for i, b in enumerate(blocks)}
    prices = price_tokens(list(blocks))
    out: list[Row] = []
    for row in rows:
        pos = printed_name_block(row, blocks, index)  # (v9) the printed name, not the claim
        if not row.variant:
            claim = index.get(row.claimed_block or "")
            out.append(claimed_diameter(row, blocks, claim) if claim is not None else row)
            continue
        if pair_position(row.item, row.variant):
            out.append(row)
            continue
        # Stitch can copy a slash-suffixed inch label verbatim (e.g. /12").
        size = _DIAMETER_VARIANT.fullmatch(row.variant) or INCH_LABEL.fullmatch(
            row.variant.removeprefix("/").strip()
        )
        if size:
            portions = _printed_portions(row, blocks, pos)
            amounts = {amount for label, amount in portions if label == size[1]}
            if amounts != {parse_amount(row.amount)}:
                # A contradicted portion claim cannot become the base price
                # when the dish prints explicit size/price pairs.
                amount_text = None if any(label for label, _ in portions) else row.amount
                out.append(replace(row, amount=amount_text, variant=None))
                continue
            # The validator otherwise may advance to a later printing of the
            # same dish when the answer claimed the adjacent price block.
            if (
                pos is not None
                and index.get(row.claimed_block or "") == pos + 1
                and (size[1], parse_amount(row.amount))
                in (_portion_prices(blocks[pos + 1].text) or [])
            ):
                out.append(replace(row, claimed_block=blocks[pos].id))
            else:
                out.append(row)
            continue
        own = set(norm_tokens(row.variant))
        if own <= set(norm_tokens(row.item)):
            out.append(replace(row, variant=None))
            continue
        if pos is None:
            out.append(row)
            continue
        labels = [
            label_tokens(list(blocks), prices, t)
            for j in range(max(0, pos - 2), min(len(blocks), pos + FILL_GAP + 1))
            if j >= pos or (prices[j] and price_only(blocks[j].text, prices[j]))  # (v9)
            for t in prices[j]
        ]
        printed = not labels or any(own <= label for label in labels)
        out.append(row if printed else replace(row, variant=None))
    return out


_BAR_SEP = re.compile(r"\s*[|•·]\s*")
_COMMA_SEP = re.compile(r"\s*,\s*")
_CHOICE = re.compile(r"(?i)(?:or|and)\b")
_LONG_PAREN = re.compile(r"\([^()]{5,}\)")  # "(red lentils)": a description, not a tag "(GF)"


def _names(item: str) -> list[str]:
    """The names a row's name lists: split on "|" / "•" (two or more), else on commas
    (three or more: "Sausage, Egg & Cheese" and "Chardonnay, CA" are one name)."""
    sep = _BAR_SEP if _BAR_SEP.search(item) else _COMMA_SEP
    parts = [p.strip() for p in sep.split(item) if p.strip()]
    return parts if len(parts) >= (2 if sep is _BAR_SEP else 3) else []


def split_listed(rows: Sequence[Row], blocks: Sequence[Block]) -> list[Row]:
    """(v6) A row named by a list of names printed in its claimed block becomes one row
    per name: the model read "Bud Light, Coors Light, Shiner Bock" (under one price)
    as one item, and each is an item (P5-8 label convention). Every name must be
    capitalized and in the block, and the block must be a price-less list of names
    with its price printed once right above or below it (``validator.list_price``'s
    layout); a choice ("or", "and" before a name), names described in parentheses
    ("Misir (red lentils), Kik (yellow split-pea)": a dish's parts; a tag like "(GF)"
    is fine) and a description's ingredients ("sausage, pork ribs") stay one row."""
    index = {b.id: i for i, b in enumerate(blocks)}
    prices = price_tokens(list(blocks))
    out: list[Row] = []
    for row in rows:
        pos = index.get(row.claimed_block or "")
        parts = _names(row.item)
        if (
            pos is None
            or not parts
            or _LONG_PAREN.search(row.item)
            or any(_CHOICE.match(p) or not p[0].isupper() for p in parts)
            or len(list_names(blocks[pos].text)) != len(parts)
            or list_price(list(blocks), prices, pos, norm_tokens(parts[0]), set()) is None
            or not all(set(norm_tokens(p)) <= block_tokens(blocks[pos].text) for p in parts)
        ):
            out.append(row)
            continue
        out.extend(replace(row, item=p) for p in parts)
    return out


_TITLE_MAX_WORDS = 6
_DESCRIPTION_WORDS = 8


def _description_like(text: str) -> bool:
    """A sentence or ingredient list, not a dish's title: two or more commas, a final
    period, or a long run of words."""
    text = text.strip()
    return text.count(",") >= 2 or text.endswith(".") or len(text.split()) >= _DESCRIPTION_WORDS


def _misnamed(row: Row, block: Block, toks: Sequence[PriceToken]) -> bool:
    """The row is named by its claimed block's whole text (prices aside), and that text
    is a description."""
    text = block.text
    price_words = {t for tok in toks for t in norm_tokens(text[tok.start : tok.end])}
    words = set(norm_tokens(text)) - price_words
    return _description_like(row.item) and set(norm_tokens(row.item)) == words


def name_by_title(rows: Sequence[Row], blocks: Sequence[Block]) -> list[Row]:
    """(v7) A row named by its description takes the title line printed right above it.

    A small model drifts into naming dishes by the line just before the price when a
    description sits between the title and the price ("Lasagna Roll" / "Baked crab,
    avocado, cream cheese and sweet sauce." / "$11"). When the row is named by its
    claimed block's text and that text is a description (``_misnamed``), and the nearest
    non-blank block above is a short unpriced title line (at most six words, not
    description-like, outside page chrome, no section name the model gave) that no other
    row names, the row is renamed to that line and claims its block."""
    index = {b.id: i for i, b in enumerate(blocks)}
    prices = price_tokens(list(blocks))
    named = {row.claimed_block for row in rows if not _description_like(row.item)}
    sections = {frozenset(norm_tokens(row.section)) for row in rows if row.section}
    out: list[Row] = []
    for row in rows:
        pos = index.get(row.claimed_block or "")
        if pos is None or not _misnamed(row, blocks[pos], prices[pos]):
            out.append(row)
            continue
        above = pos - 1
        while above >= 0 and not blocks[above].text.strip(" ​ "):
            above -= 1
        title = blocks[above].text.strip() if above >= 0 else ""
        if (
            not title
            or prices[above]
            or blocks[above].in_chrome
            or frozenset(norm_tokens(title)) in sections
            or len(title.split()) > _TITLE_MAX_WORDS
            or _description_like(title)
            or blocks[above].id in named
        ):
            out.append(row)
            continue
        named.add(blocks[above].id)
        out.append(replace(row, item=title, claimed_block=blocks[above].id))
    return out


# (v7) diet marks the model copied glued to the name: "Thighgf", "Applev, gf", "PotatoV"
_GLUED_MARKS = re.compile(r"(?<=[a-z]{3})(?:gf|vg|df|GF|VG|DF)(?:[,\s]+(?:gf|vg|df|v))*\s*$")
_GLUED_V = re.compile(r"(?<=[a-z]{3})(?:V|v(?=[,\s]+(?:gf|vg|df)\b))(?:[,\s]+(?:gf|vg|df))*\s*$")


def strip_diet_marks(rows: Sequence[Row]) -> list[Row]:
    """(v7) A diet mark glued to the end of a name is dropped ("Spiced Chicken Thighgf",
    "Puffy PotatoV", "Honey Crisp Applev, gf"): the menu prints it as a tag, not as part
    of the name. A lowercase "v" alone is kept ("Molotov")."""
    out: list[Row] = []
    for row in rows:
        name = _GLUED_V.sub("", _GLUED_MARKS.sub("", row.item))
        if name != row.item and name.rstrip(" ,"):
            row = replace(row, item=name.rstrip(" ,"))
        out.append(row)
    return out
