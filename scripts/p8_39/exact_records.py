"""P8-40 offline shadow. Rename accepted v5 proposals at their exact DOM price slot."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from packages.helios_parsing import page_structure as ps
from packages.helios_parsing import text_toolkit as tk
from packages.helios_parsing.dom_sections import placed_blocks
from packages.helios_parsing.page_template import llm_stream
from packages.helios_parsing.prices import price_tokens

if TYPE_CHECKING:
    from packages.helios_parsing.segment import Block
    from packages.helios_parsing.validator import Verdict

type Span = tuple[str, int, int]
type Identity = tuple[str, str, str, str, str]


@dataclass(frozen=True)
class Slot:
    span: Span
    amount: str
    title: str
    name: str
    members: frozenset[str]


def discover(blocks: list[Block], html: str, accepted: list[Verdict]) -> list[Slot]:
    placed = placed_blocks(html)
    if [p.block for p in placed] != blocks:
        return []
    index = {b.id: i for i, b in enumerate(blocks)}
    seeds = [
        (index[v.name_evidence.block_id], index[v.price_evidence.block_id])
        for v in accepted
        if v.name_evidence and v.price_evidence and v.decision == "accept"
    ]
    prices = price_tokens(blocks)
    structure = ps.build(blocks, placed, prices, seeds)
    slots = []
    if structure:
        for rec in structure.records:
            title = blocks[rec.title]
            if structure.shapes[rec.title] != ps.TITLE:
                continue
            # Several short sibling labels with the same styling can be individual
            # choices under a shared heading. The container cannot name them uniquely.
            label_signatures = [
                structure.signatures[j] for j in rec.members if structure.shapes[j] == ps.TITLE
            ]
            if len(label_signatures) != len(set(label_signatures)):
                continue
            members = frozenset(blocks[j].id for j in rec.members)
            for j in rec.members:
                if (
                    structure.signatures[j] not in structure.price_slot
                    or structure.shapes[j] != ps.PRICE
                ):
                    continue
                for token in prices[j]:
                    span = (blocks[j].id, token.start, token.end)
                    slots.append(Slot(span, str(token.amount), title.id, title.text, members))
    return slots


def _identity(p: tk.Proposal) -> Identity:
    r = p.row
    return (r.block, r.name, r.price, r.variant, p.section)


def _bindings(verdicts: list[Verdict]) -> dict[Identity, set[tuple[str, Span]]]:
    bindings: dict[Identity, set[tuple[str, Span]]] = defaultdict(set)
    for v in verdicts:
        n, e = v.name_evidence, v.price_evidence
        if v.decision == "accept" and n and e:
            r = v.row
            key = (r.claimed_block or "", r.item, r.amount or "", r.variant or "", r.section or "")
            bindings[key].add((n.block_id, (e.block_id, e.start, e.end)))
    return bindings


def replacements(
    base: list[tk.Proposal], slots: list[Slot], accepted: list[Verdict]
) -> dict[int, tuple[tk.Proposal, Slot]]:
    by_span: dict[Span, list[Slot]] = defaultdict(list)
    for slot in slots:
        by_span[slot.span].append(slot)
    bindings = _bindings(accepted)
    identities = Counter(map(_identity, base))
    changes = {}
    for i, p in enumerate(base):
        key = _identity(p)
        matches = bindings.get(key, set())
        if identities[key] != 1 or len(matches) != 1:
            continue
        name_block, span = next(iter(matches))
        candidates = by_span[span]
        if len(candidates) != 1:
            continue
        slot = candidates[0]
        if (
            p.row.price == slot.amount
            and name_block in slot.members
            and p.row.block in slot.members
            and p.row.name != slot.name
        ):
            row = replace(p.row, block=slot.title, name=slot.name)
            changes[i] = (replace(p, row=row), slot)
    return changes


def reconcile(
    blocks: list[Block], html: str, base: list[tk.Proposal], accepted: list[Verdict]
) -> list[tk.Proposal]:
    changes = replacements(base, discover(blocks, html, accepted), accepted)
    while changes:
        rows = [changes[i][0] if i in changes else p for i, p in enumerate(base)]
        final = llm_stream(blocks, [tk.as_output(rows)], html)
        bindings = _bindings(list(final.validation.verdicts))
        counts = Counter(map(_identity, rows))
        failed = [
            i
            for i, (p, slot) in changes.items()
            if counts[_identity(p)] != 1 or bindings.get(_identity(p)) != {(slot.title, slot.span)}
        ]
        if not failed:
            return rows
        for i in failed:
            del changes[i]
    return base
