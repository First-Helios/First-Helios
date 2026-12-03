"""Chunk routing for offline replay only."""

from __future__ import annotations

from typing import TYPE_CHECKING

from packages.helios_parsing import page_structure as ps

if TYPE_CHECKING:
    from packages.helios_parsing.prices import PriceToken
    from packages.helios_parsing.segment import Block
    from packages.helios_parsing.validator import Verdict


def strong_claim(
    blocks: list[Block], prices: list[list[PriceToken]], n: int, p: int, v: Verdict
) -> bool:
    """A co-located short name or a nearby title, with an unambiguous printed amount."""
    return (
        len(prices[p]) == 1
        and abs(n - p) <= 2
        and (
            ps.shape(blocks[n], prices[n]) == ps.TITLE
            or (n == p and blocks[n].text.casefold().startswith(v.row.item.casefold()))
        )
    )


def residual_chunks(price_blocks: list[set[int]], claimed: set[int], threshold: float) -> list[int]:
    """Compare block coverage inside each original chunk, preserving overlap."""
    sent = []
    for i, blocks in enumerate(price_blocks):
        remaining = blocks - claimed
        if remaining and len(remaining) >= threshold * len(blocks):
            sent.append(i)
    return sent
