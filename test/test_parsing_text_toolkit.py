from packages.helios_parsing import text_toolkit as tk
from packages.helios_parsing.page_template import llm_stream
from packages.helios_parsing.segment import Block


def _blocks(*specs: tuple[str, str] | str) -> list[Block]:
    """Blocks from texts; a ("h3", text) pair makes a heading."""
    out = []
    for n, spec in enumerate(specs, start=1):
        tag, text = spec if isinstance(spec, tuple) else ("p", spec)
        out.append(Block(f"b{n:04d}", text, tag, f"div>{tag}", tag.startswith("h"), False, ""))
    return out


def _rows(blocks: list[Block]) -> list[tuple[str, str, str]]:
    return [(p.row.name, p.row.price, p.row.variant) for p in tk.propose(blocks)]


def test_card_name_then_price_and_a_heading_does_not_take_the_next_cards_price() -> None:
    blocks = _blocks(
        ("h2", "Dinner Appetizers"),
        ("h3", "Spring Rolls"),
        "$6.50",
        "Crispy Thai rolls stuffed with vegetables and bean thread noodles.",
        ("h3", "Pad Thai"),
        "$15.00",
    )
    assert _rows(blocks) == [("Spring Rolls", "6.50", ""), ("Pad Thai", "15.00", "")]


def test_inline_name_with_dot_leaders_and_a_long_prefix_cut_at_its_first_separator() -> None:
    blocks = _blocks("Nachos .......... $12", "wink burger w/ brie, caramelized onion, lettuce 14")
    assert _rows(blocks) == [("Nachos", "12.00", ""), ("wink burger", "14", "")]


def test_price_lines_with_unit_labels_become_variants_of_the_name_above() -> None:
    blocks = _blocks(
        "Miso Soup", "$6.00/cup", "$16.00/Firepot", "Tom Yum Soup", "Cup $3.24 | Large $10.24"
    )
    assert _rows(blocks) == [
        ("Miso Soup", "6.00", "cup"),
        ("Miso Soup", "16.00", "Firepot"),
        ("Tom Yum Soup", "3.24", "Cup"),
        ("Tom Yum Soup", "10.24", "Large"),
    ]


def test_repeated_badges_and_notes_are_not_names() -> None:
    blocks = _blocks(
        "Profiteroles", "NEW", "$9.90",
        "Waffle Bowl", "NEW", "$14.90",
        "Simit", "NEW", "$4.50",
        "Gluten free crust available", "$4.00",
    )  # fmt: skip
    assert _rows(blocks) == [
        ("Profiteroles", "9.90", ""),
        ("Waffle Bowl", "14.90", ""),
        ("Simit", "4.50", ""),
    ]


def test_a_description_before_the_price_names_the_dish_from_the_block_above() -> None:
    blocks = _blocks(
        "Garlic Bread",
        "Toasted French bread brushed with garlic butter. Regular $3.39 With Cheese $4.48",
    )
    assert _rows(blocks) == [
        ("Garlic Bread", "3.39", "Regular"),
        ("Garlic Bread", "4.48", "With Cheese"),
    ]


def test_labelled_lines_under_a_heading_are_dishes_unless_the_labels_are_sizes() -> None:
    dishes = _blocks(("h3", "BREAKFAST TACOS"), "Sausage & Egg $4.00", "Bean & Cheese $3.50")
    assert _rows(dishes) == [("Sausage & Egg", "4.00", ""), ("Bean & Cheese", "3.50", "")]
    sizes = _blocks("Queso", "Small $5", "Large $9")
    assert _rows(sizes) == [("Queso", "5.00", "Small"), ("Queso", "9.00", "Large")]


def test_proposals_are_judged_by_the_pipeline_interpretation() -> None:
    blocks = _blocks(("h2", "Tacos"), "Al Pastor $4.50", "Carnitas $4.25")
    verdicts = llm_stream(blocks, [tk.as_output(tk.propose(blocks))], "").validation.verdicts
    assert [(v.row.item, v.row.amount, v.decision) for v in verdicts] == [
        ("Al Pastor", "4.50", "accept"),
        ("Carnitas", "4.25", "accept"),
    ]


def test_rows_under_a_heading_the_page_titles_as_wine_are_out_of_scope() -> None:
    blocks = _blocks(
        ("h1", "Wink Wine Bar"),  # an h1 is the page's title, not a section
        ("h2", "Starters"),
        "Nachos $12",
        ("h2", "Wines by the Glass"),
        ("h3", "Oregon"),  # a lower heading inside the wine list does not close it
        "Pinot Noir $14",
        "Sauvignon Blanc $11",
        ("h2", "Desserts"),
        "Flan $7",
    )
    scan = tk.scan(blocks)
    assert [(p.row.name, p.section) for p in scan.proposals] == [
        ("Nachos", "Starters"),
        ("Pinot Noir", "Wines by the Glass"),
        ("Sauvignon Blanc", "Wines by the Glass"),
        ("Flan", "Desserts"),
    ]
    assert scan.out_of_scope == {5, 6}
    verdicts = llm_stream(blocks, [tk.as_output(scan.proposals)], "").validation.verdicts
    assert [v.row.item for v in verdicts if v.decision == "accept"] == ["Nachos", "Flan"]


def test_a_short_wine_line_opens_a_section_the_next_heading_closes_and_lists_are_not_headings() -> (
    None
):
    blocks = _blocks(
        "Red Wine",
        "Malbec $10",
        "Cocktails",
        "Spritz $12",
        "aperol, prosecco, soda",  # an ingredient list, not a heading
        "Margarita $11",
    )
    assert [(p.row.name, p.section) for p in tk.scan(blocks).proposals] == [
        ("Malbec", "Red Wine"),
        ("Spritz", ""),
        ("Margarita", ""),
    ]
