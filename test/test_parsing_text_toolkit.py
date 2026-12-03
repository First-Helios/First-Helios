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


# --- text-toolkit-v7: precision (wrong-name claims hide chunks from the fallback) ---


def _styled(*specs: tuple[str, str, str]) -> list[Block]:
    """Blocks from (tag, classes, text); an h1-h6 or th tag makes a heading or header."""
    return [
        Block(
            f"b{n:04d}", text, tag, f"div>{tag}", tag[:1] == "h" and tag[1:].isdigit(), False, cls
        )
        for n, (tag, cls, text) in enumerate(specs, start=1)
    ]


def test_the_name_signature_reads_least_like_a_description_not_the_block_before_the_price() -> None:
    blocks = _styled(
        ("div", "dish-name", "Chirashi"),
        ("p", "dish-desc", "Assortment of fresh sashimi over sushi rice"),
        ("div", "price", "$27.95"),
        ("div", "dish-name", "Unadon"),
        ("p", "dish-desc", "Baked eel over the sushi rice"),
        ("div", "price", "$21.95"),
        ("div", "dish-name", "Kappa Maki"),
        ("p", "dish-desc", "Traditional hosomaki with cucumber and rice"),
        ("div", "price", "$5.50"),
    )
    assert _rows(blocks) == [
        ("Chirashi", "27.95", ""),
        ("Unadon", "21.95", ""),
        ("Kappa Maki", "5.50", ""),
    ]


def test_class_tokens_lose_instance_suffixes_and_a_name_echoed_after_its_price_is_skipped() -> None:
    assert tk._class_token("kt-adv-heading131_19dca6-08") == "kt-adv"
    assert tk._class_token("sOQ8RRu") == "sOQ8RRu"  # a hashed layout class is kept whole
    blocks = _styled(
        ("div", "title-1a", "Wa-Gyu"),
        ("div", "desc", "Beef sashimi : seared filet mignon with citrus ponzu"),
        ("div", "price", "$15.95"),
        ("div", "alt", "Wa-Gyu"),  # the card prints its name again after the price
        ("div", "title-2b", "Sang-Sun"),
        ("div", "desc", "White fish usuzukuri : thinly sliced red snapper"),
        ("div", "price", "$16.95"),
        ("div", "alt", "Sang-Sun"),
    )
    assert _rows(blocks) == [("Wa-Gyu", "15.95", ""), ("Sang-Sun", "16.95", "")]


def test_names_follow_the_previous_items_description_when_the_page_prints_it_after_the_price() -> (
    None
):
    blocks = _styled(
        ("p", "t", "Botana Combo"),
        ("p", "t", "$9.99"),
        ("p", "t", "Quesadillas - Cheese"),
        ("p", "t", "$7.99"),
        ("p", "t", "cheese quesadillas with pico"),
        ("p", "t", "Quesadillas - Beef Fajita"),
        ("p", "t", "$12.99"),
        ("p", "t", "quesadillas with beef fajita"),
        ("p", "t", "Chile con Queso - Large"),
        ("p", "t", "$7.99"),
        ("p", "t", "warm queso with tortilla chips"),
        ("p", "t", "Chile con Queso - Small"),
        ("p", "t", "$4.99"),
    )
    assert [name for name, _, _ in _rows(blocks)] == [
        "Botana Combo",
        "Quesadillas - Cheese",
        "Quesadillas - Beef Fajita",
        "Chile con Queso - Large",
        "Chile con Queso - Small",
    ]


def test_a_section_title_is_no_items_name_but_a_table_row_header_is() -> None:
    blocks = _styled(
        ("h2", "", "BREAKFAST SIDES"),
        ("div", "", "Hash Browns $3"),
        ("p", "desc", "shredded and griddled"),
        ("div", "", "Toast $2"),
        ("p", "desc", "sourdough or wheat"),
        ("h2", "", "LUNCH"),
        ("div", "", "Club Sandwich $11"),
        ("p", "desc", "turkey, ham and bacon"),
        ("div", "", "BLT $9"),
        ("h2", "", "DRINKS"),
        ("div", "", "$4.50"),  # a lone price under a section title: no name
    )
    assert [name for name, _, _ in _rows(blocks)] == [
        "Hash Browns",
        "Toast",
        "Club Sandwich",
        "BLT",
    ]
    table = _styled(  # cards set the page's name signature; the table's rows use the fallback
        ("h3", "dish-name", "Edamame"),
        ("div", "dish-price", "$5"),
        ("h3", "dish-name", "Gyoza"),
        ("div", "dish-price", "$6"),
        ("h3", "dish-name", "Calamari"),
        ("div", "dish-price", "$10"),
        ("th", "", "Sushi · 1 pc"),
        ("th", "", "Sashimi · 3 pc"),
        ("th", "", "Tuna Maguro"),
        ("td", "price", "$4.50"),
        ("td", "price", "$13"),
        ("th", "", "Salmon Sake"),
        ("td", "price", "$4"),
        ("td", "price", "$12"),
    )
    assert [(n, p) for n, p, _ in _rows(table)][3:] == [
        ("Tuna Maguro", "4.50"),
        ("Tuna Maguro", "13.00"),
        ("Salmon Sake", "4.00"),
        ("Salmon Sake", "12.00"),
    ]


def test_nutrition_facts_and_lead_ins_are_not_names() -> None:
    blocks = _blocks(
        "Mozzarella Sticks", "Nutritional Info:", "Calories: 450", "Protein: 18g", "$7.99"
    )
    assert _rows(blocks) == [("Mozzarella Sticks", "7.99", "")]


def test_a_block_printing_several_items_is_not_one_item_with_variants() -> None:
    blocks = _blocks(
        "Coffee", "Drip 3.50 / 4.25 | Pour Over mkt | Iced Coffee 4.50 | Cold Brew 5.00"
    )
    assert _rows(blocks) == []
    sizes = _blocks("Queso", "Small $5 / Large $9 / Family $15")
    assert [v for _, _, v in _rows(sizes)] == ["Small", "Large", "Family"]


def test_labels_recurring_under_item_after_item_are_options_not_dishes() -> None:
    blocks = _blocks(
        ("h3", "Red Curry"), "Tofu: $15.95", "Chicken: $15.95", "Shrimp: $16.95",
        ("h3", "Green Curry"), "Tofu: $15.95", "Chicken: $15.95", "Shrimp: $16.95",
        ("h3", "Pad Thai"), "Tofu: $14.95", "Chicken: $14.95", "Shrimp: $15.95",
    )  # fmt: skip
    assert {name for name, _, _ in _rows(blocks)} == {"Red Curry", "Green Curry", "Pad Thai"}
    assert _rows(blocks)[:3] == [
        ("Red Curry", "15.95", "Tofu"),
        ("Red Curry", "15.95", "Chicken"),
        ("Red Curry", "16.95", "Shrimp"),
    ]


def test_a_price_for_each_of_several_items_names_none_of_them() -> None:
    blocks = _blocks(("h2", "BREAKFAST SIDES"), "3.75 EACH", "BACON | SAUSAGE | HAM | CHORIZO")
    assert _rows(blocks) == []


def test_prices_printed_only_in_chrome_are_the_pages_menu() -> None:
    names = ["Tableside Guacamole", "Chile Con Queso", "Brisket Quesadilla"]
    blocks = []
    for n, name in enumerate(names):
        blocks.append(Block(f"b{2 * n + 1:04d}", name, "h3", "div>h3", True, False, "name"))
        blocks.append(Block(f"b{2 * n + 2:04d}", f"${12 + n}", "button", "button", False, True, ""))
    assert tk.scan(blocks).scope == {1, 3, 5}
    assert tk.scan(blocks[:4]).scope == frozenset()  # two chrome prices: page furniture
