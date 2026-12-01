"""Extractor input and output (ADR-0013 §1) on synthetic pages: chunking, prompt v2.3,
the sparse-chunk retry, output parsing with truncated-output recovery, and the
row repairs including stitch v3."""

from __future__ import annotations

import json

from packages.helios_parsing.chunking import BLOCK_CHARS, CHUNK_CHARS, CHUNK_SOFT, chunks, pieces
from packages.helios_parsing.output import (
    ExtractorOutput,
    OutputRow,
    OutputSection,
    anchor_early_diameters,
    parse_output,
    rows_of,
)
from packages.helios_parsing.page_template import llm_stream
from packages.helios_parsing.prompt import (
    GRAMMAR,
    SYSTEM_PROMPT,
    printed_prices,
    sparse_retry,
    token_cap,
)
from packages.helios_parsing.segment import segment
from packages.helios_parsing.stitch import stitch
from packages.helios_parsing.validator import Row, validate


def _lines(chunk: str) -> list[str]:
    return chunk.split("\n")


# --------------------------------------------------------------------------- chunking


def test_chunks_send_non_chrome_blocks_as_id_lines() -> None:
    blocks = segment(
        "<nav><a href='/'>Home</a></nav><h2>Tacos</h2><div>Carne Asada</div><div>$3.50</div>"
        "<footer>Call us</footer>"
    )
    [only] = chunks(blocks)
    assert _lines(only) == ["b0002 | Tacos", "b0003 | Carne Asada", "b0004 | $3.50"]


def test_chunks_send_a_long_block_as_several_lines_with_its_id() -> None:
    text = ", ".join(f"Dish {n:02d} $1{n % 10}.99" for n in range(40))
    [only] = chunks(segment(f"<p>{text}</p>"))
    lines = _lines(only)
    assert len(lines) > 1 and all(line.startswith("b0001 | ") for line in lines)
    assert all(len(line) - len("b0001 | ") <= BLOCK_CHARS for line in lines)
    assert " ".join(line.removeprefix("b0001 | ") for line in lines) == text, "nothing dropped"


def test_pieces_cut_after_a_separator_never_inside_a_price() -> None:
    assert pieces("short") == ["short"]
    assert [len(p) for p in pieces("x" * 650)] == [BLOCK_CHARS, BLOCK_CHARS, 50]
    head, tail = pieces("a " * 149 + "$ 5.99 tail")
    assert head.endswith("a") and tail == "$ 5.99 tail", "'$' stays with its amount"


def test_chunks_cut_at_the_size_limit_with_a_context_line() -> None:
    html = "<h2>Tacos</h2>" + "".join(
        f"<p>Item number {n:03d} {'.' * 40} $3.50</p>" for n in range(60)
    )
    out = chunks(segment(html))
    assert len(out) > 1
    assert all(len(chunk) <= CHUNK_CHARS for chunk in out)
    first_lines, second_lines = _lines(out[0]), _lines(out[1])
    last_three = [line.split(" | ", 1)[1] for line in first_lines[-3:]]
    assert second_lines[0] == (
        "(continued from earlier on this page; heading: 'Tacos'; it ended with: "
        + " / ".join(f"'{text}'" for text in last_three)
        + ")"
    )
    ids = [line.split(" | ")[0] for chunk in out for line in _lines(chunk) if line.startswith("b")]
    assert ids == [f"b{n:04d}" for n in range(1, 62)], "every block once, in order"


def test_chunks_cut_before_a_heading_past_the_soft_limit() -> None:
    items = "".join(f"<p>Item number {n:03d} {'.' * 40} $3.50</p>" for n in range(19))
    out = chunks(segment(f"<h2>Tacos</h2>{items}<h2>Sides</h2><p>Chips $4</p>"))
    assert CHUNK_SOFT < len(out[0]) < CHUNK_CHARS - 40, "cut early, not at the hard limit"
    assert _lines(out[1])[1] == "b0021 | Sides", "the new chunk opens at the heading"


# --------------------------------------------------------------------------- prompt


def test_prompt_example_output_parses_to_its_items() -> None:
    example = SYSTEM_PROMPT.rsplit("Example output:\n", 1)[1]
    parsed = parse_output(example)
    assert not parsed.recovered
    assert [
        (s.section, [(r.name, r.price, r.variant) for r in s.rows]) for s in parsed.sections
    ] == [
        (
            "Tacos",
            [
                ("Carne Asada Taco", "3.50", ""),
                ("Horchata", "2.50", "Small"),
                ("Horchata", "3.50", "Large"),
            ],
        ),
        ("Sides", [("CHIPS AND SALSA", "4", ""), ("Elote", "5.25", "")]),
    ]
    assert GRAMMAR.strip().startswith('root    ::= "{\\"sections\\":["')


def test_token_cap_scales_with_lines_up_to_the_maximum() -> None:
    assert token_cap("b0001 | Tacos") == 40 + 64
    assert token_cap("\n".join(["b0001 | x"] * 10)) == 400 + 64
    assert token_cap("\n".join(["b0001 | x"] * 500)) == 3072


def test_token_cap_covers_a_few_long_lines() -> None:
    dense = "\n".join(f"b000{n} | {'Dish 9.99, ' * 27}" for n in range(5))  # 5 lines
    assert token_cap(dense) == len(dense) // 2 + 64 > 40 * 5 + 64


def test_printed_prices_count_block_lines_only() -> None:
    chunk = "(continued ... it ended with: '$9.99')\nb0001 | Taco $3 | Burrito 8.50\nb0002 | 12 oz"
    assert printed_prices(chunk) == 2


def _output(*prices: str) -> ExtractorOutput:
    rows = tuple(OutputRow(f"b000{i}", f"Item {i}", p, "") for i, p in enumerate(prices, 1))
    return ExtractorOutput((OutputSection("Tacos", rows),))


def test_sparse_retry_re_asks_a_priced_chunk_that_came_back_nearly_empty() -> None:
    chunk = "b0001 | Taco $3\nb0002 | Burrito $8\nb0003 | Bowl $9\nb0004 | Soda $2"
    assert sparse_retry(chunk, _output("3")) == (
        f"{chunk}\n\n(This text prints 4 prices. List every sold item in it with its price; "
        "the price is often on the line after the name.)"
    )
    assert sparse_retry(chunk, _output("3", "8")) is None, "2 of 4 priced rows is enough"
    assert sparse_retry("b0001 | Taco $3\nb0002 | Burrito $8", _output()) is None, "< 3 prices"


# --------------------------------------------------------------------------- parse_output


def test_parse_output_reads_compact_json() -> None:
    content = json.dumps(
        {"sections": [{"section": "Tacos", "items": [{"b": "b0003", "n": "Taco", "p": "3.50"}]}]},
        separators=(",", ":"),
    )
    assert parse_output(content) == ExtractorOutput(
        (OutputSection("Tacos", (OutputRow("b0003", "Taco", "3.50", ""),)),)
    )


def test_parse_output_recovers_complete_rows_of_truncated_output() -> None:
    content = (
        '{"sections":[{"section":"Tacos","items":[{"b":"b0003","n":"Taco","p":"3.50"},'
        '{"b":"b0004","n":"Burrito","p":"8","v":"Large"}]},{"section":"Sides","items":['
        '{"b":"b0009","n":"Chips","p":"4"},{"b":"b0010","n":"Que'
    )
    parsed = parse_output(content)
    assert parsed.recovered
    assert [(s.section, [r.name for r in s.rows]) for s in parsed.sections] == [
        ("Tacos", ["Taco", "Burrito"]),
        ("Sides", ["Chips"]),
    ]
    assert parsed.priced_rows == 3


def test_parse_output_recovers_items_before_any_section_and_non_objects() -> None:
    assert parse_output('{"b":"b0001","n":"Taco","p":"3"}, {"b":') == ExtractorOutput(
        (OutputSection("", (OutputRow("b0001", "Taco", "3", ""),)),), recovered=True
    )
    assert parse_output("[]") == ExtractorOutput((), recovered=True)
    assert parse_output("") == ExtractorOutput((), recovered=True)


# --------------------------------------------------------------------------- rows_of repairs


def _rows(rows: list[Row]) -> list[tuple[str, str | None, str | None]]:
    return [(r.item, r.amount, r.variant) for r in rows]


def _one_chunk(*rows: tuple[str, str, str, str], section: str = "Menu") -> list[ExtractorOutput]:
    return [ExtractorOutput((OutputSection(section, tuple(OutputRow(*r) for r in rows)),))]


def test_rows_of_repairs_slots_and_variants_and_drops_duplicates() -> None:
    blocks = segment("<p>Chips 4</p><p>Taco 3</p><p>Orange Chicken (L) 9</p>")
    rows = rows_of(
        _one_chunk(
            ("b0001", " Chips ", "", "4"),  # price in the variant slot
            ("b0002", "Taco", "3", "2"),  # a bare number is not a size
            ("b0003", "Orange Chicken (L)", "9", "L"),  # variant copied from the name
            ("b0003", "Orange Chicken (L)", "9", "L"),  # exact duplicate
            ("b0003", "", "9", ""),  # no name: not a row
        ),
        blocks,
    )
    assert _rows(rows) == [
        ("Chips", "4", None),
        ("Taco", "3", None),
        ("Orange Chicken (L)", "9", None),
    ]
    assert [(r.section, r.claimed_block) for r in rows][0] == ("Menu", "b0001")


def test_numeric_diameter_must_match_its_own_price_field() -> None:
    blocks = segment(
        '<p>Garden Pie</p><p>Slice $4 | 12″ $14 | 16” $18</p><p>Red Pie $15/12" | $20/16"</p>'
    )
    rows = rows_of(
        _one_chunk(
            ("b0001", "Garden Pie", "14", "12"),
            ("b0001", "Garden Pie", "18", "16”"),
            ("b0001", "Garden Pie", "18", "12"),
            ("b0003", "Red Pie", "15", '12"'),
            ("b0003", "Red Pie", "20", "16"),
            ("b0003", "Red Pie", "15", "16"),
        ),
        blocks,
    )
    variants = [(r.item, r.amount, r.variant) for r in rows]
    assert variants == [
        ("Garden Pie", "4.00", "Slice"),
        ("Garden Pie", "14.00", "12"),
        ("Garden Pie", "18.00", "16"),
        ("Red Pie", "15", '12"'),
        ("Red Pie", "20", "16"),
        ("Red Pie", None, None),
    ]
    sized = [r for r in rows if r.variant and r.variant != "Slice"]
    assert all(v.decision == "accept" for v in validate(blocks, sized).verdicts)


def test_price_field_label_is_not_the_owner_of_the_other_prices() -> None:
    blocks = segment('<p>Cheese</p><p>Slice $4 | 14" $18 | 16" $20</p>')
    rows = rows_of(_one_chunk(("b0002", "Slice", "18", "14")), blocks)
    assert not rows


def test_slice_and_whole_follow_the_card_in_either_print_order() -> None:
    html = (
        "<div><p>Slice $4.99 • Whole $21</p><h3>Nut Pie</h3></div>"
        "<p>Roasted peanuts in custard</p>"
        "<div><h3>Coconut Pie</h3><p>Chocolate ganache and coconut</p>"
        "<p>Slice $4.99 • Whole $24</p></div>"
    )
    saved = _one_chunk(
        ("b0001", "Slice $4.99 • Whole $21", "4.99", ""),
        ("b0002", "Nut Pie", "4.99", ""),
        ("b0004", "Coconut Pie", "4.99", ""),
        ("b0006", "Slice", "4.99", ""),
    )
    stream = llm_stream(segment(html), saved, html)
    assert stream.duplicates == 0
    verdicts = stream.validation.verdicts
    assert [
        (
            v.row.item,
            v.row.variant,
            v.row.amount,
            v.name_evidence.block_id,
            v.price_evidence.block_id,
        )
        for v in verdicts
        if v.decision == "accept" and v.name_evidence and v.price_evidence
    ] == [
        ("Nut Pie", "Slice", "4.99", "b0002", "b0001"),
        ("Nut Pie", "Whole", "21", "b0002", "b0001"),
        ("Coconut Pie", "Slice", "4.99", "b0004", "b0006"),
        ("Coconut Pie", "Whole", "24", "b0004", "b0006"),
    ]
    assert len(verdicts) == 4


def test_shared_slice_whole_line_has_no_unique_card_title() -> None:
    html = "<div><h3>Nut Pie</h3><p>Slice $4.99 • Whole $21</p><h3>Coconut Pie</h3></div>"
    saved = _one_chunk(("b0001", "Nut Pie", "4.99", ""), ("b0003", "Coconut Pie", "4.99", ""))
    verdicts = llm_stream(segment(html), saved, html).validation.verdicts
    assert all(v.decision != "accept" for v in verdicts)


def test_mixed_portion_conflicts_do_not_fall_back_to_base_prices() -> None:
    for fields in ('Slice $5 | 14" $18 | Slice $6', 'Slice $5 | 14" $18 or $20'):
        blocks = segment(f"<p>Garden Pie</p><p>{fields}</p>")
        rows = rows_of(_one_chunk(("b0001", "Garden Pie", "5", "14")), blocks)
        assert all(v.decision != "accept" for v in validate(blocks, rows).verdicts)


def test_conflicting_whole_pie_prices_are_unpublished() -> None:
    blocks = segment('<p>Garden Pie</p><p>$14/12" | $18/12"</p>')
    rows = rows_of(_one_chunk(("b0001", "Garden Pie", "14", "12")), blocks)
    assert all(v.decision != "accept" for v in validate(blocks, rows).verdicts)


def test_diameter_on_claimed_price_line_keeps_its_own_title() -> None:
    blocks = segment('<p>Clam</p><p>$24/16"</p><p>Other Pie $10</p><p>Clam $18</p>')
    rows = rows_of(
        _one_chunk(("b0003", "Other Pie", "10", ""), ("b0002", "Clam", "24", "16")), blocks
    )
    verdict = validate(blocks, rows).verdicts[-1]
    assert verdict.decision == "accept"
    assert verdict.name_evidence and verdict.name_evidence.block_id == "b0001"
    assert verdict.price_evidence and verdict.price_evidence.block_id == "b0002"


def test_missing_diameter_uses_the_claimed_price_line_and_its_title() -> None:
    blocks = segment("<h2>Garden Pie</h2><p>12″ — $14.00</p><p>Giant 20″ (6 lbs) — $21</p>")
    rows = rows_of(
        _one_chunk(("b0002", "Garden Pie", "14", ""), ("b0003", "Garden Pie", "21", "")), blocks
    )
    assert [(r.variant, r.claimed_block) for r in rows] == [("12", "b0001"), ("20", "b0001")]
    assert all(v.decision == "accept" for v in validate(blocks, rows).verdicts)


def test_missing_diameter_requires_an_unambiguous_owned_field() -> None:
    for fields, claim, amount in [
        (["Other Pie", "12″ — $14"], "b0003", "14"),
        (["12″ — $14", "12″ — $19"], "b0002", "14"),
        (["12″ — $14", "16″ — $19"], "b0002", "19"),
        (["12″ — Topping Add-ons $14"], "b0002", "14"),
    ]:
        blocks = segment("<h2>Garden Pie</h2>" + "".join(f"<p>{f}</p>" for f in fields))
        rows = rows_of(_one_chunk((claim, "Garden Pie", amount, "")), blocks)
        assert rows[0].variant is None


def test_numeric_variant_rejects_quantities_ambiguity_and_neighbours() -> None:
    for lines in (
        ["$14.00/12"],
        ["$14.00/12 pcs"],
        ["12 wings $14.00"],
        ["Serves 12", "$14"],
        ['12" / 16" $14 / $18'],
        ['$14/12" | $18/12"'],
        ["Other Pie", '$14/12"'],
        ['12" crust, add cheese $14'],
        ['12" breadsticks $14'],
        ['$14/12" links'],
    ):
        blocks = segment("<p>Garden Pie</p>" + "".join(f"<p>{line}</p>" for line in lines))
        rows = rows_of(_one_chunk(("b0001", "Garden Pie", "14", "12")), blocks)
        assert rows[0].variant is None, lines


def test_rows_of_keeps_a_dish_printed_again_in_another_menu() -> None:
    # v4: the dedupe key includes the claimed block, so a dish repeated at the same
    # price in a second inline menu (another block) is another placement
    blocks = segment("<h2>Lunch</h2><p>Gyoza $8</p><h2>Dinner</h2><p>Gyoza $8</p>")
    rows = rows_of(
        _one_chunk(
            ("b0002", "Gyoza", "8", ""),
            ("b0002", "Gyoza", "8", ""),  # emitted twice for one placement: a duplicate
            ("b0004", "Gyoza", "8", ""),
            section="Zensai",
        ),
        blocks,
    )
    assert [(r.item, r.claimed_block) for r in rows] == [("Gyoza", "b0002"), ("Gyoza", "b0004")]


def test_rows_of_drops_a_variant_that_is_no_printed_price_label() -> None:
    # v4: a description copied into the variant slot is dropped; a label printed
    # with a price nearby ("Large", "LB.") is kept
    blocks = segment(
        "<p>Edamame</p><p>chilled, hot, or spicy</p><p>$5</p>"
        "<p>Japchae (Large $30)</p><p>Shrimp $18.00 / LB.</p>"
    )
    rows = rows_of(
        _one_chunk(
            ("b0001", "Edamame", "5", "chilled, hot, or spicy"),
            ("b0004", "Japchae", "30", "Large"),
            ("b0005", "Shrimp", "18.00", "LB."),
        ),
        blocks,
    )
    assert _rows(rows) == [
        ("Edamame", "5", None),
        ("Japchae", "30", "Large"),
        ("Shrimp", "18.00", "LB."),
    ]
    assert [v.decision for v in validate(blocks, rows).verdicts] == ["accept"] * 3


SIZES_FAR = (
    "<h2>Sides</h2><p>Cream Corn</p><p>Sweet corn in butter.</p><p>$3.50</p>"
    "<p>Small (6oz)</p><p>Medium (16oz)</p><p>$4.50</p><p>Large (32oz)</p><p>$11.50</p>"
)


def test_unprinted_variants_read_the_printed_name_not_the_claim() -> None:
    # v9: the window starts at the block printing the name, so a claim on the price
    # line ("$4.50", 5 blocks down) decides as a claim on the name does
    blocks = segment(SIZES_FAR)
    on_name = rows_of(_one_chunk(("b0002", "Cream Corn", "4.50", "Medium (16oz)")), blocks)
    on_price = rows_of(_one_chunk(("b0007", "Cream Corn", "4.50", "Medium (16oz)")), blocks)
    assert [r.variant for r in on_name] == [r.variant for r in on_price] == [None]


def test_unprinted_variants_read_only_price_lines_above_the_name() -> None:
    # v9: above the name only a price-first line counts; a note's words ("listed
    # below are Large") are no price's label
    blocks = segment(
        "<h2>Pizzas</h2><p>All pizzas below are Large (16 in). Medium $3 less.</p>"
        "<p>Veggie Pizza</p><p>$22.99</p>"
    )
    rows = rows_of(_one_chunk(("b0003", "Veggie Pizza", "22.99", "Large")), blocks)
    assert _rows(rows) == [("Veggie Pizza", "22.99", None)]
    blocks = segment("<p>Small $6</p><p>Veggie Pizza</p><p>Fresh vegetables.</p>")
    rows = rows_of(_one_chunk(("b0002", "Veggie Pizza", "6", "Small")), blocks)
    assert _rows(rows) == [("Veggie Pizza", "6", "Small")]


STITCH_PAGE = """
<h2>Drinks</h2>
<h4>Horchata</h4><p>$2.50/Small</p><p>$3.50/Large</p>
<h4>Elote</h4><p>Grilled corn, cotija, chile and lime.</p><p>5.25</p>
<h4>Fog Cutter</h4><p>A bright tiki classic with rum, gin and brandy.</p><p>$14</p>
<h4>Red Wine</h4><p>Glass $7</p><p>Bottle $26</p>
<h2>Coffee</h2><p>Soup 20.24</p><p>$20.24</p><p>Americano $2/$3</p>
"""


def test_stitch_merges_price_lines_into_the_item_above() -> None:
    blocks = segment(STITCH_PAGE)
    rows = [
        Row("Horchata", None, claimed_block="b0002"),
        Row("$2.50/Small", "2.50", "Small", claimed_block="b0003"),
        Row("$3.50/Large", "3.50", "Large", claimed_block="b0004"),
    ]
    assert _rows(stitch(rows, blocks)) == [
        ("Horchata", "2.50", "Small"),
        ("Horchata", "3.50", "Large"),
    ]


def test_stitch_fills_a_price_printed_below_a_description() -> None:
    blocks = segment(STITCH_PAGE)
    assert _rows(stitch([Row("Elote", None, claimed_block="b0005")], blocks)) == [
        ("Elote", "5.25", None)
    ]


def test_stitch_drops_a_sentence_line_under_a_heading_item() -> None:
    blocks = segment(STITCH_PAGE)
    rows = [
        Row("Fog Cutter", None, claimed_block="b0008"),
        Row("A bright tiki classic with rum, gin and brandy.", None, claimed_block="b0009"),
    ]
    assert _rows(stitch(rows, blocks)) == [("Fog Cutter", "14", None)]


def test_stitch_completes_labelled_variants_from_the_run_below() -> None:
    blocks = segment(STITCH_PAGE)
    rows = [Row("Red Wine", "7", claimed_block="b0011")]
    assert _rows(stitch(rows, blocks)) == [("Red Wine", "7", None), ("Red Wine", "26", "Bottle")]


def test_stitch_drops_an_echoed_price_and_completes_inline_prices() -> None:
    blocks = segment(STITCH_PAGE)
    rows = [
        Row("Soup", "20.24", claimed_block="b0015"),
        Row("$20.24", "20.24", claimed_block="b0016"),  # the same price, echoed as an item
        Row("Americano", "2", claimed_block="b0017"),
    ]
    stitched = stitch(rows, blocks)
    assert _rows(stitched)[:2] == [("Soup", "20.24", None), ("Americano", "2", None)]
    assert [r.amount for r in stitched[2:]] == ["3"]


def test_v5_stitch_keeps_a_short_lower_case_item_and_skips_an_add_line() -> None:
    blocks = segment(
        "<p>coca mexicana $4.00</p><p>bottled $2.50</p>"
        "<p>Pancakes</p><p>add $.95 per cake</p><p>$4.75</p>"
    )
    rows = [
        Row("coca mexicana", "4.00", claimed_block="b0001"),
        Row("bottled", "2.50", claimed_block="b0002"),
        Row("Pancakes", None, claimed_block="b0003"),
    ]
    assert _rows(stitch(rows, blocks)) == [
        ("coca mexicana", "4.00", None),
        ("bottled", "2.50", None),
        ("Pancakes", "4.75", None),
    ]


def test_v5_rows_of_moves_a_printed_price_form_from_the_variant_slot() -> None:
    blocks = segment("<p>Veg Lo Mein</p><p>12.5 USD</p>")
    [row] = rows_of(_one_chunk(("b0001", "Veg Lo Mein", "", "12.5 USD")), blocks)
    assert (row.amount, row.variant) == ("12.5 USD", None)
    assert validate(blocks, [row]).verdicts[0].decision == "accept"


def test_stitched_rows_pass_the_validator() -> None:
    blocks = segment(STITCH_PAGE)
    rows = rows_of(
        _one_chunk(
            ("b0002", "Horchata", "", ""),
            ("b0003", "$2.50/Small", "2.50", "Small"),
            ("b0004", "$3.50/Large", "3.50", "Large"),
            ("b0005", "Elote", "", ""),
            ("b0008", "Fog Cutter", "", ""),
            ("b0011", "Red Wine", "7", "Glass"),
            ("b0017", "Americano", "2", ""),
        ),
        blocks,
    )
    assert _rows(rows) == [
        ("Horchata", "2.50", "Small"),
        ("Horchata", "3.50", "Large"),
        ("Elote", "5.25", None),
        ("Fog Cutter", "14", None),
        ("Red Wine", "7", "Glass"),
        ("Red Wine", "26", "Bottle"),
        ("Americano", "2", None),
        ("Americano", "3", None),
    ]
    assert {v.decision for v in validate(blocks, rows).verdicts} == {"accept"}


def test_v6_chunks_send_a_short_priced_chrome_run_inside_the_body() -> None:
    card = "<button><h3>{name}</h3><div>{price}</div><div>Ingredients</div></button>"
    blocks = segment(
        "<nav><a href='/'>Home</a><span>$5 off</span></nav><h2>Tacos</h2>"
        + card.format(name="Baja Fish Tacos", price="$20")
        + "<p>Atlantic cod, slaw, crema.</p>"
        + "<form><button>Order</button></form><p>Shrimp, slaw.</p>"
        + card.format(name="Vegan Tacos", price="$17")
        + "<p>Mushrooms, beans.</p><footer>$1 delivery</footer>"
    )
    [only] = chunks(blocks)
    texts = [line.split(" | ", 1)[1] for line in _lines(only)]
    assert texts == [
        "Tacos",
        "Baja Fish Tacos",
        "$20",
        "Ingredients",
        "Atlantic cod, slaw, crema.",
        "Shrimp, slaw.",  # an unpriced chrome run stays out
        "Vegan Tacos",
        "$17",
        "Ingredients",
        "Mushrooms, beans.",
    ], "nav and footer (page edges) stay out"


def test_v6_rows_of_splits_a_row_named_by_a_priced_list() -> None:
    blocks = segment(
        "<p>$4.50</p><p>Budweiser, Bud Light, O’Douls (NA)</p>"
        "<p>Single</p><p>$6</p><p>Sausage, Egg & Cheese</p>"
        "<p>3.75 EACH:</p><p>Potato & Egg | Bean & Egg</p>"
        "<p>El Camino</p><p>$16</p><p>El Jimador, Grand Marnier, Lime Juice</p>"
    )
    rows = rows_of(
        _one_chunk(
            ("b0002", "Budweiser, Bud Light, O’Douls (NA)", "4.50", ""),
            ("b0005", "Sausage, Egg & Cheese", "6", ""),  # one name with a comma
            ("b0007", "Potato & Egg | Bean & Egg", "3.75", ""),
            ("b0010", "Mango, Peach or Guava", "16", ""),  # a choice stays one row
        ),
        blocks,
    )
    assert _rows(rows) == [
        ("Budweiser", "4.50", None),
        ("Bud Light", "4.50", None),
        ("O’Douls (NA)", "4.50", None),
        ("Sausage, Egg & Cheese", "6", None),
        ("Potato & Egg", "3.75", None),
        ("Bean & Egg", "3.75", None),
        ("Mango, Peach or Guava", "16", None),
    ]


def test_v7_rows_of_names_a_description_row_by_the_title_above() -> None:
    blocks = segment(
        "<p>$16</p><p>Lasagna Roll</p><p>Baked crab, avocado, cream cheese and sweet sauce.</p>"
        "<p>$11</p><p>Desserts</p><p>Flan ~ family recipe, made with vanilla, caramel.</p>"
        "<p>$6</p><p>Crunch Roll</p><p>Crab, avocado, cucumber, eel sauce.</p><p>$9</p>"
        "<nav><p>Show More</p></nav><p>Eggs, potatoes, bacon or sausage, toast.</p><p>$14</p>"
    )
    rows = rows_of(
        _one_chunk(
            ("b0003", "Baked crab, avocado, cream cheese and sweet sauce.", "11", ""),
            ("b0006", "Flan ~ family recipe, made with vanilla, caramel.", "6", ""),
            ("b0008", "Crunch Roll", "9", ""),  # the title is already named
            ("b0009", "Crab, avocado, cucumber, eel sauce.", "9", ""),
            ("b0012", "Eggs, potatoes, bacon or sausage, toast.", "14", ""),  # chrome above
        )
        + _one_chunk(("b0007", "Pie", "6", ""), section="Desserts"),
        blocks,
    )
    assert [(r.item, r.claimed_block) for r in rows] == [
        ("Lasagna Roll", "b0002"),
        ("Flan ~ family recipe, made with vanilla, caramel.", "b0006"),  # a section heading
        ("Crunch Roll", "b0008"),
        ("Crab, avocado, cucumber, eel sauce.", "b0009"),
        ("Eggs, potatoes, bacon or sausage, toast.", "b0012"),
        ("Pie", "b0007"),
    ]


def test_v7_rows_of_drops_a_diet_mark_glued_to_the_name() -> None:
    blocks = segment(
        "<p>Spiced Chicken Thighgf 18</p><p>Puffy PotatoV 9</p><p>Applev, gf 12</p><p>Molotov 7</p>"
    )
    rows = rows_of(
        _one_chunk(
            ("b0001", "Spiced Chicken Thighgf", "18", ""),
            ("b0002", "Puffy PotatoV", "9", ""),
            ("b0003", "Applev, gf", "12", ""),
            ("b0004", "Molotov", "7", ""),  # a word ending in "v" stays whole
        ),
        blocks,
    )
    assert [r.item for r in rows] == ["Spiced Chicken Thigh", "Puffy Potato", "Apple", "Molotov"]


def test_v7_rows_of_drops_a_wine_list_section() -> None:
    blocks = segment("<p>Cabernet 14</p><p>Lager 6</p><p>White Pizza 12</p>")
    outputs = (
        _one_chunk(("b0001", "Cabernet", "14", ""), section="Red Wine")
        + _one_chunk(("b0002", "Lager", "6", ""), section="Beer & Wine")
        + _one_chunk(("b0003", "White Pizza", "12", ""), section="White Pizza")
    )
    assert [r.item for r in rows_of(outputs, blocks)] == ["Lager", "White Pizza"]


def test_early_diameter_claim_uses_the_title_in_its_own_section() -> None:
    blocks = segment(
        "<h2>Pies</h2><h3>Red Pie</h3><p>$14/12″</p><p>Garden Pie photo</p>"
        "<h3>Garden Pie</h3><p>$14/12″</p><p>$19/16″</p>"
        "<h2>Pies</h2><h3>Garden Pie</h3><p>$13/12″</p><p>$18/16″</p>"
    )
    rows = rows_of(_one_chunk(("b0002", "Garden Pie", "14", "12"), section="Pies"), blocks)
    verdict = validate(blocks, rows).verdicts[0]
    assert verdict.decision == "accept"
    assert verdict.name_evidence and verdict.name_evidence.block_id == "b0005"
    assert verdict.price_evidence and verdict.price_evidence.block_id == "b0006"


def test_early_diameter_claim_requires_unique_local_title_size_and_amount() -> None:
    for section, fields in [
        ("Pies", "<h3>Garden Pie</h3><p>$14/12″</p><h3>Garden Pie</h3><p>$18/12″</p>"),
        ("Pies", "<h3>Garden Pie</h3><p>$14/12″</p><p>$18/12″</p>"),
        ("Pies", "<h3>Garden Pie</h3><p>$14/16″</p><p>$18/12″</p>"),
        ("Pies", "<h2>Pies</h2><h3>Garden Pie</h3><p>$14/12″</p>"),
        ("Sides", "<h3>Garden Pie</h3><p>$14/12″</p>"),
    ]:
        blocks = segment("<h2>Pies</h2><h3>Red Pie</h3><p>$14/12″</p><p>Photo</p>" + fields)
        claim = Row("Garden Pie", "14", variant="12", section=section, claimed_block="b0002")
        assert anchor_early_diameters([claim], blocks) == [claim]
