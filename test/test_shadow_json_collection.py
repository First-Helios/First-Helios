"""Synthetic ownership and units checks for the offline JSON reader."""

import json

from packages.helios_parsing.segment import segment
from scripts.p8_41.reader import embedded, grounded, repaired


def test_neighbor_price_and_modifiers() -> None:
    html = "<ul><li><h3>Tomato Soup</h3><p>$8.00</p></li><li><h3>Roast Beef</h3><p>$8.00</p></li><li><h3>Chicken Pie</h3><p>$9.00</p></li></ul>"
    items = [
        {
            "name": "Tomato Soup",
            "price": "8.00",
            "modifiers": {
                "items": [{"name": "Spice", "price": "2.00"}, {"name": "Sauce", "price": "3.00"}]
            },
        },
        {"name": "Roast Beef", "price": 800, "priceTagline": {"text": "$8.00"}},
        {"name": "Chicken Pie", "price": "8.00"},
        {"name": "Unknown", "price": 800},
    ]
    offers = embedded([json.dumps({"items": items})])
    assert [p.name for p in offers] == ["Tomato Soup", "Roast Beef", "Chicken Pie"]
    rows = grounded(html, segment(html), offers)
    assert [(p.name, v.price_evidence.block_id if v.price_evidence else None) for p, v in rows] == [
        ("Tomato Soup", "b0002"),
        ("Roast Beef", "b0004"),
    ]


def test_multiline_offer_variants() -> None:
    html = "<ul><li><h3>Egg Rolls<br>春卷</h3><p>Small: $3.75</p><p>Large: $6.00</p></li><li><h3>Crab Rangoon<br>蟹肉卷</h3><p>$6.00</p></li></ul>"
    offers = repaired(
        [
            {
                "@type": "MenuItem",
                "name": "Egg Rolls<br>春卷",
                "offers": [{"price": "3.75", "name": "Small"}, {"price": "6.00", "name": "Large"}],
            },
            {"@type": "MenuItem", "name": "Crab Rangoon<br>蟹肉卷", "offers": {"price": "6.00"}},
        ]
    )
    rows = grounded(html, segment(html), offers)
    assert [
        (p.variant, v.price_evidence.block_id if v.price_evidence else None) for p, v in rows
    ] == [("Small", "b0003"), ("Large", "b0004"), ("", "b0007")]
