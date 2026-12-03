"""Dev-only structured price proposals and exact visible-slot verification."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from html import unescape
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from packages.helios_parsing.dom_sections import placed_blocks
from packages.helios_parsing.prices import price_tokens
from packages.helios_parsing.validator import Row, validate

if TYPE_CHECKING:
    from collections.abc import Iterator

    from packages.helios_parsing.segment import Block
    from packages.helios_parsing.validator import Verdict

type Path = tuple[str | int, ...]
_PRICE = re.compile(r"\s*(\$?)\s*(\d{1,4}(?:\.\d{1,2})?)\s*")
_BREAK = re.compile(r"<br\s*/?>", re.I)


def decode(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        # Some script elements escape structural punctuation for HTML transport.
        decoded = unquote(re.sub(r"\\u(00[0-7][0-9a-fA-F])", lambda m: chr(int(m[1], 16)), raw))
        try:
            return json.loads(decoded)
        except ValueError:
            return None


def walk(obj: Any, path: Path = ()) -> Iterator[tuple[Path, Any]]:
    yield path, obj
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield from walk(value, (*path, key))
    if isinstance(obj, list):
        for i, value in enumerate(obj):
            yield from walk(value, (*path, i))


def key(text: str) -> str:
    return " ".join(unescape(text).casefold().split())


@dataclass(frozen=True)
class Proposal:
    path: Path
    name: str
    variant: str
    raw: str
    amount: Decimal
    description: str
    continuation: str = ""


def proposal(
    path: Path,
    name: str,
    variant: str,
    raw: Any,
    description: str,
    display: Any = None,
    continuation: str = "",
) -> Proposal | None:
    literal = _PRICE.fullmatch(str(raw))
    if not literal:
        return None
    amount = Decimal(literal[2])
    if display is not None:
        formatted = _PRICE.fullmatch(str(display))
        if not formatted or not formatted[1]:
            return None
        shown = Decimal(formatted[2])
        if amount != shown and not (type(raw) is int and amount == 100 * shown):
            return None
        amount = shown
    elif type(raw) is int or (path[-1] != "price" and str(raw).strip().isdigit()):
        # Unqualified integer units are ambiguous in application state.
        return None
    if not 0 < amount < 1000:
        return None
    return Proposal(
        path, name, variant, json.dumps(raw, ensure_ascii=False), amount, description, continuation
    )


def repaired(objects: list[Any]) -> list[Proposal]:
    out = []
    for path, item in walk(objects):
        if not isinstance(item, dict) or item.get("@type") != "MenuItem":
            continue
        parts = _BREAK.split(str(item.get("name", "")))
        if len(parts) != 2 or not all(part.strip() for part in parts):
            continue
        offers = item.get("offers")
        for i, offer in enumerate(offers if isinstance(offers, list) else [offers]):
            if not isinstance(offer, dict) or offer.get("priceCurrency", "USD") != "USD":
                continue
            quantity = offer.get("eligibleQuantity") or {}
            variant = quantity.get("name") if isinstance(quantity, dict) else None
            p = proposal(
                (*path, "offers", *((i,) if isinstance(offers, list) else ()), "price"),
                unescape(parts[0]).strip(),
                str(variant or offer.get("name") or ""),
                offer.get("price"),
                str(item.get("description") or ""),
                continuation=parts[1],
            )
            if p:
                out.append(p)
    return out


def item_prices(
    item: dict[str, Any], path: Path, name: str, variant: str, desc: str
) -> Iterator[Proposal]:
    if str(item.get("currency", item.get("priceCurrency", "USD"))).upper() != "USD":
        return
    if re.search(r"\b(?:extras?|add[- ]?ons?|modifiers?|toppings?)\b", name + " " + variant, re.I):
        return
    for k, v in item.items():
        label = k.lower().replace("_", "")
        if label in {"price", "unitprice"}:
            display = item.get("formattedPrice")
            if isinstance(item.get("priceTagline"), dict):
                display = item["priceTagline"].get("text")
            if display is None and str(v).strip().isdigit():
                continue
            p = proposal((*path, k), name, variant, v, desc, display)
            if p:
                yield p
        elif label == "priceinfo" and isinstance(v, dict):
            yield from item_prices(v, (*path, k), name, variant, desc)
        elif "variant" in label and not variant:
            for sub, child in walk(v):
                if any(re.search("modifier|addon|option", str(k), re.I) for k in sub):
                    continue
                if isinstance(child, dict) and isinstance(child.get("name"), str):
                    yield from item_prices(child, (*path, k, *sub), name, child["name"], desc)


def embedded(tags: list[str]) -> list[Proposal]:
    out = []
    for i, raw in enumerate(tags):
        for path, group in walk(decode(raw), (i,)):
            if not isinstance(group, list) or not path:
                continue
            # Item arrays are semantic fields. Ignore unrelated catalogs unless a
            # visible repeated dish card independently confirms each proposed pair.
            if not str(path[-1]).lower().replace("_", "").endswith("items"):
                continue
            if any(re.search("modifier|addon|option|upsell|variant", str(k), re.I) for k in path):
                continue
            rows: list[Proposal] = []
            for j, item in enumerate(group):
                if not isinstance(item, dict) or item.get("visible") is False:
                    continue
                name = item.get("name") or item.get("title")
                if isinstance(name, str) and name.strip():
                    rows.extend(
                        item_prices(item, (*path, j), name, "", str(item.get("description") or ""))
                    )
            if len({r.name for r in rows}) >= 2:
                out.extend(rows)
    return out


def grounded(
    html: str, blocks: list[Block], offers: list[Proposal]
) -> list[tuple[Proposal, Verdict]]:
    if not offers:
        return []
    placed = placed_blocks(html)
    if [p.block for p in placed] != blocks:
        return []
    tokens = price_tokens(blocks)
    names = {key(o.name) for o in offers}
    titles: dict[str, list[int]] = defaultdict(list)
    owners: dict[int, set[str]] = defaultdict(set)
    children: dict[int, set[int]] = defaultdict(set)
    for i, p in enumerate(placed):
        name = key(p.block.text)
        if name in names and not p.block.in_chrome:
            titles[name].append(i)
            for node in p.node_ids:
                owners[node].add(name)
            for parent, child in zip(p.node_ids, p.node_ids[1:], strict=False):
                children[parent].add(child)
    candidates = []
    claims: dict[tuple[int, int, int], set[tuple[str, str]]] = defaultdict(set)
    for offer in offers:
        name = key(offer.name)
        slots: dict[tuple[int, int, int], int] = {}
        for i in titles[name]:
            nodes = placed[i].node_ids
            card = next(
                (
                    child
                    for parent, child in zip(nodes, nodes[1:], strict=False)
                    if len(children[parent]) > 1
                    and owners[child] == {name}
                    and len(owners[parent]) > 1
                ),
                None,
            )
            if card is None:
                continue
            if offer.continuation and (
                i + 1 >= len(blocks) or key(blocks[i + 1].text) != key(offer.continuation)
            ):
                continue
            for j in range(i + 1, min(len(blocks), i + 10)):
                if card not in placed[j].node_ids or blocks[j].in_chrome:
                    break
                line = blocks[j].text
                if len(tokens[j]) == 1:
                    tok = tokens[j][0]
                    prefix = key(line[: tok.start]).strip(" :")
                    suffix = key(line[tok.end :]).strip(" :")
                    if (
                        tok.amount == offer.amount
                        and not suffix
                        and (
                            prefix == key(offer.variant)
                            or (
                                not prefix
                                and offer.variant
                                and key(blocks[j - 1].text) == key(offer.variant)
                            )
                        )
                    ):
                        slots[j, tok.start, tok.end] = i
                # Never traverse another unexplained label, modifier or price.
                if key(line) not in {
                    name,
                    key(offer.description),
                    key(offer.continuation),
                    key(offer.variant),
                } and not (offer.variant and len(tokens[j]) == 1 and ":" in line):
                    break
        if len(slots) == 1:
            span, i = next(iter(slots.items()))
            claims[span].add((name, key(offer.variant)))
            candidates.append((offer, span, i))
    unique: dict[tuple[tuple[int, int, int], int, str, str], Proposal] = {}
    for offer, span, i in candidates:
        if len(claims[span]) == 1:
            unique.setdefault((span, i, key(offer.name), key(offer.variant)), offer)
    entries = list(unique.items())
    rows = [
        Row(o.name, str(o.amount), variant=o.variant or None, claimed_block=blocks[k[1]].id)
        for k, o in entries
    ]
    result = []
    for ((span, i, _, _), o), v in zip(entries, validate(blocks, rows).verdicts, strict=True):
        j, start, end = span
        n, e = v.name_evidence, v.price_evidence
        if (
            v.decision == "accept"
            and n
            and n.block_id == blocks[i].id
            and e
            and (e.block_id, e.start, e.end) == (blocks[j].id, start, end)
        ):
            result.append((o, v))
    return result
