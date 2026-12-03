"""Offline alternative proposal streams for the v5 benchmark. No production caller."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING

from packages.helios_parsing import page_structure as ps
from packages.helios_parsing import text_toolkit as tk
from packages.helios_parsing.dom_sections import placed_blocks
from packages.helios_parsing.output import OutputRow
from packages.helios_parsing.prices import price_tokens
from packages.helios_parsing.validator import Verdict, column_label, split_column_label

if TYPE_CHECKING:
    from packages.helios_parsing.segment import Block

_CJK = re.compile(r"[\u3400-\u9fff]")
_ENGLISH = re.compile(r"[A-Za-z][A-Za-z '’&-]{2,}")


def alternatives(
    blocks: list[Block], html: str, base: list[tk.Proposal], accepted: list[Verdict]
) -> dict[str, list[tk.Proposal]]:
    """Independent overlays. Keep proposals in the same section as their source."""
    prices = price_tokens(blocks)
    placed = placed_blocks(html)
    index = {b.id: i for i, b in enumerate(blocks)}
    seeds = [
        (index[v.name_evidence.block_id], index[v.price_evidence.block_id])
        for v in accepted
        if v.name_evidence and v.price_evidence
    ]
    structure = (
        ps.build(blocks, placed, prices, seeds) if [p.block for p in placed] == blocks else None
    )
    out: dict[str, list[tk.Proposal]] = {}
    sections = []
    section = ""
    for i, b in enumerate(blocks):
        if b.heading and not prices[i]:
            section = b.text
        sections.append(section)

    def proposal(kind: str, i: int, name: str, amount: str, variant: str = "") -> tk.Proposal:
        return tk.Proposal(kind, i, OutputRow(blocks[i].id, name, amount, variant), sections[i])

    record_rows: list[tk.Proposal] = []
    unpriced = []
    if structure:
        for rec in structure.records:
            i = rec.title
            for j in rec.members:
                if (
                    structure.signatures[j] in structure.price_slot
                    and structure.shapes[j] == ps.PRICE
                ):
                    record_rows.extend(
                        proposal("records", i, blocks[i].text, str(t.amount)) for t in prices[j]
                    )
            if rec.members and not any(prices[j] for j in rec.members):
                unpriced.append(proposal("unpriced", i, blocks[i].text, ""))
    out["records"] = base + record_rows
    out["unpriced"] = base + unpriced
    cols = []
    lines: list[tk.Proposal] = []
    for j, ts in enumerate(prices):
        if blocks[j].in_chrome or not ts:
            continue
        for t in ts:
            label = column_label(blocks, prices, t) or split_column_label(blocks, prices, t)
            if label:
                for i in range(j - 1, max(-1, j - 10), -1):
                    if (
                        not prices[i]
                        and ps.shape(blocks[i], prices[i]) == ps.TITLE
                        and not blocks[i].in_chrome
                    ):
                        cols.append(proposal("columns", i, blocks[i].text, str(t.amount), label))
                        break
        pieces = tk._segments(blocks[j], ts)
        names = pieces[1:] if not pieces[0].strip(tk._TRIM) else pieces[:-1]
        if (len(ts) > 1 or names == pieces[1:]) and all(
            tk._name_like(n)
            and not tk._SIZE.fullmatch(n.strip(tk._TRIM))
            and not tk._NOTE.search(n.strip(tk._TRIM))
            for n in names
        ):
            lines.extend(
                proposal("lines", j, n.strip(tk._TRIM), str(t.amount))
                for n, t in zip(names, ts, strict=True)
            )
    out["columns"] = base + cols
    out["lines"] = base + lines
    bilingual = []
    for p in base:
        english = _ENGLISH.findall(p.row.name)
        if _CJK.search(p.row.name) and len(english) == 1:
            bilingual.append(replace(p, row=replace(p.row, name=english[0].strip())))
        else:
            bilingual.append(p)
    out["bilingual"] = bilingual
    return out
