"""Structural features for an offline, cross-fitted title selector."""

from __future__ import annotations

from typing import TYPE_CHECKING

from packages.helios_parsing import page_structure as ps

if TYPE_CHECKING:
    from collections.abc import Iterator

    from packages.helios_parsing.prices import PriceToken
    from packages.helios_parsing.segment import Block


def candidates(
    blocks: list[Block], prices: list[list[PriceToken]]
) -> Iterator[tuple[int, int, str]]:
    """Use offset, intervening shapes and signature equality. No class vocabulary."""
    shapes = [ps.shape(b, t) for b, t in zip(blocks, prices, strict=True)]
    for p, shape in enumerate(shapes):
        if shape != ps.PRICE or blocks[p].in_chrome:
            continue
        for n in range(max(0, p - 3), min(len(blocks), p + 3)):
            if shapes[n] != ps.TITLE or blocks[n].in_chrome:
                continue
            same = (blocks[n].tag, blocks[n].classes) == (blocks[p].tag, blocks[p].classes)
            middle = shapes[min(n, p) + 1 : max(n, p)]
            yield n, p, "|".join([str(n - p), blocks[n].tag, blocks[p].tag, str(same), *middle])


def fit(training: list[dict[str, tuple[int, int]]]) -> set[str]:
    """Pool per-page (negative, positive) counts from training folds only."""
    totals: dict[str, tuple[int, int]] = {}
    for page in training:
        for pattern, (negative, positive) in page.items():
            a, b = totals.get(pattern, (0, 0))
            totals[pattern] = a + negative, b + positive
    return {key for key, (a, b) in totals.items() if b >= 20 and b / (a + b) >= 0.9}
