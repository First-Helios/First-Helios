"""Offline alternative proposal streams for the v5 benchmark. No production caller."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace
from typing import TYPE_CHECKING

from packages.helios_parsing import page_structure as ps
from packages.helios_parsing import text_toolkit as tk
from packages.helios_parsing.dom_sections import placed_blocks
from packages.helios_parsing.output import OutputRow
from packages.helios_parsing.page_template import llm_stream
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


def adjacent_english(blocks: list[Block], base: list[tk.Proposal]) -> list[tk.Proposal]:
    """An English title immediately below a CJK price line, repeated on this page."""
    prices = price_tokens(blocks)
    pairs: list[tuple[int, int]] = []
    for i, block in enumerate(blocks[:-1]):
        following = blocks[i + 1]
        if (
            prices[i]
            and _CJK.search(block.text)
            and not prices[i + 1]
            and not following.in_chrome
            and not following.heading
            and _ENGLISH.fullmatch(following.text.strip())
            and ps.shape(following, []) == ps.TITLE
        ):
            pairs.append((i, i + 1))
    signatures = [(tk._signature(blocks[n]), tk._signature(blocks[e])) for n, e in pairs]

    counts = Counter(signatures)
    titles = {
        blocks[n].id: blocks[e]
        for (n, e), sig in zip(pairs, signatures, strict=True)
        if counts[sig] >= ps.MIN_SUPPORT
    }
    return [
        replace(p, row=replace(p.row, block=titles[p.row.block].id, name=titles[p.row.block].text))
        if p.row.block in titles and _CJK.search(p.row.name)
        else p
        for p in base
    ]


def reconcile_records(
    blocks: list[Block],
    base: list[tk.Proposal],
    records: list[tk.Proposal],
    accepted: list[Verdict],
) -> list[tk.Proposal]:
    """Replace a competing name only when the new record identifies its printed price block."""
    prices = price_tokens(blocks)
    index = {b.id: i for i, b in enumerate(blocks)}
    by_anchor = {
        (v.row.claimed_block, v.row.item, v.row.amount): v.price_evidence.block_id
        for v in accepted
        if v.price_evidence
    }
    targets: set[tuple[str, str]] = set()
    for p in records:
        i = index[p.row.block]
        # Reconcile only a unique identical amount printed within two blocks of the title.
        positions = [
            j
            for j in range(max(0, i - 2), min(len(blocks), i + 3))
            if any(str(t.amount) == p.row.price for t in prices[j])
        ]
        if len(positions) == 1:
            targets.add((blocks[positions[0]].id, p.row.price))
    return [
        p
        for p in base
        if (by_anchor.get((p.row.block, p.row.name, p.row.price), ""), p.row.price) not in targets
    ] + records


def replay_variants(blocks: list[Block], html: str) -> dict[str, list[tk.Proposal]]:
    """Build the alternative streams for one offline benchmark page."""
    base = tk.propose(blocks)
    initial = llm_stream(blocks, [tk.as_output(base)], html)
    accepted = [v for v in initial.validation.verdicts if v.decision == "accept"]
    variants = alternatives(blocks, html, base, accepted)
    record_rows = variants["records"][len(base) :]
    reconciled = reconcile_records(blocks, base, record_rows, accepted)
    english = adjacent_english(blocks, variants["bilingual"])
    translations = dict(zip(base, english, strict=True))
    variants["v5"] = base
    variants["detached_column"] = base + detached_column(blocks)
    variants["reconciled"] = reconciled
    variants["english"] = english
    variants["combined"] = [translations.get(p, p) for p in reconciled]
    return variants


def detached_column(blocks: list[Block]) -> list[tk.Proposal]:
    """Pair equal-length runs of titles and isolated price cells in the same section."""
    tokens = price_tokens(blocks)
    section = ""
    titles: list[int] = []
    cells: list[int] = []
    out: list[tk.Proposal] = []

    def flush() -> None:
        if len(titles) == len(cells) and len(cells) >= ps.MIN_SUPPORT:
            for n, p in zip(titles, cells, strict=True):
                for t in tokens[p]:
                    row = OutputRow(blocks[n].id, blocks[n].text, str(t.amount), "")
                    out.append(tk.Proposal("detached_column", p, row, section))
        cells.clear()
        titles.clear()

    for i, b in enumerate(blocks):
        kind = ps.shape(b, tokens[i])
        if b.in_chrome or b.heading:
            flush()
            section = b.text if b.heading else section
        elif kind == ps.SYMBOLS:
            continue
        elif kind == ps.PRICE:
            cells.append(i)
        else:
            if cells:
                flush()
            if kind == ps.TITLE:
                titles.append(i)
            elif kind != ps.DESCRIPTION:
                titles.clear()
    flush()
    return out
