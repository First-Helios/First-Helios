from dataclasses import replace

from packages.helios_parsing.output import OutputRow
from packages.helios_parsing.segment import segment
from packages.helios_parsing.text_toolkit import Proposal
from packages.helios_parsing.validator import Evidence, Row, Verdict, evidence
from scripts.p8_39.exact_records import Slot, discover, replacements


def test_equal_prices_require_the_member_block_and_exact_variant_span() -> None:
    def slot(title: str, name: str, member: str, start: int) -> Slot:
        return Slot((member, start, start + 2), "5.00", title, name, frozenset({member}))

    def offer(member: str, variant: str) -> Proposal:
        return Proposal("inline", 0, OutputRow(member, "Other", "5.00", variant), "")

    def accept(p: Proposal, s: Slot) -> Verdict:
        b, lo, hi = s.span
        return Verdict(
            Row("Other", "5.00", p.row.variant, claimed_block=p.row.block),
            "accept",
            name_evidence=Evidence(p.row.block, 0, 5, "", ""),
            price_evidence=Evidence(b, lo, hi, "", ""),
        )

    cup = slot("b0001", "Soup", "b0002", 4)
    bowl = slot("b0001", "Soup", "b0002", 12)
    side = slot("b0003", "Salad", "b0004", 4)
    base = [offer("b0002", "cup"), offer("b0002", "bowl"), offer("b0004", "side")]
    slots = [cup, bowl, side]
    verdicts = [accept(p, s) for p, s in zip(base, slots, strict=True)]
    changed = replacements(base, slots, verdicts)
    assert [(p.row.name, p.row.variant, s.span) for p, s in changed.values()] == [
        ("Soup", "cup", cup.span),
        ("Soup", "bowl", bowl.span),
        ("Salad", "side", side.span),
    ]
    # A span with two owners, a row with conflicting evidence, or a price relocated
    # to the neighboring equal amount cannot authorize a substitution.
    assert 0 not in replacements(base, [*slots, replace(cup, title="b0000")], verdicts)
    assert 0 not in replacements(base, slots, [*verdicts, accept(base[0], bowl)])
    assert 0 not in replacements(base, slots, [accept(base[0], side)])
    assert 0 not in replacements(base, slots, [accept(base[0], replace(cup, span=("b0002", 5, 6)))])


def test_discover_carries_repeated_dom_prices_and_both_offsets() -> None:
    html = "".join(
        f'<article><p class="dish">{name}</p><p class="price">$5 / $5</p></article>'
        for name in ("Soup", "Salad", "Stew")
    )
    blocks = segment(html)
    accepted = []
    for title, price in zip(blocks[::2], blocks[1::2], strict=True):
        accepted.append(
            Verdict(
                Row(title.text, "5.00", claimed_block=title.id),
                "accept",
                name_evidence=evidence(title, 0, len(title.text)),
                price_evidence=evidence(price, 0, 2),
            )
        )
    assert [(s.title, s.span) for s in discover(blocks, html, accepted)] == [
        (title.id, (price.id, lo, lo + 2))
        for title, price in zip(blocks[::2], blocks[1::2], strict=True)
        for lo in (0, 5)
    ]
    with_choices = html + (
        '<article><p class="dish">Tea</p><p class="choice">Mint</p>'
        '<p class="choice">Jasmine</p><p class="price">$5</p></article>'
    )
    assert discover(segment(with_choices), with_choices, accepted) == discover(
        blocks, html, accepted
    )
