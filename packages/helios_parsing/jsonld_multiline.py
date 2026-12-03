"""Bind the two printed lines of a JSON-LD dish title and its offer inside one DOM record."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from html import unescape
from typing import TYPE_CHECKING

from packages.helios_parsing.dom_sections import placed_blocks
from packages.helios_parsing.prices import price_tokens
from packages.helios_parsing.validator import Row, validate

if TYPE_CHECKING:
    from decimal import Decimal

    from packages.helios_parsing.segment import Block
    from packages.helios_parsing.validator import Verdict


@dataclass(frozen=True, slots=True)
class MultilineOffer:
    name: str
    continuation: str
    variant: str
    amount: Decimal
    description: str
    section: str | None


def key(text: str) -> str:
    return " ".join(unescape(text).casefold().split())


def grounded_offers(html: str, blocks: list[Block], offers: list[MultilineOffer]) -> list[Verdict]:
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
    unique: dict[tuple[tuple[int, int, int], int, str, str], MultilineOffer] = {}
    for offer, span, i in candidates:
        if len(claims[span]) == 1:
            unique.setdefault((span, i, key(offer.name), key(offer.variant)), offer)
    entries = list(unique.items())
    rows = [
        Row(
            o.name,
            str(o.amount),
            variant=o.variant or None,
            section=o.section,
            claimed_block=blocks[k[1]].id,
        )
        for k, o in entries
    ]
    result = []
    for ((span, i, _, _), _offer), v in zip(entries, validate(blocks, rows).verdicts, strict=True):
        j, start, end = span
        n, e = v.name_evidence, v.price_evidence
        if (
            v.decision == "accept"
            and n
            and n.block_id == blocks[i].id
            and e
            and (e.block_id, e.start, e.end) == (blocks[j].id, start, end)
        ):
            result.append(v)
    return result
