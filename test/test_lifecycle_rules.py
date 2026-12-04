"""ADR-0012 Amendment 2 rename/move rules and ADR-0009 Amendment 3 regions, without a database."""

from __future__ import annotations

import pytest

from apps.discovery.lifecycle import same_address, same_business
from apps.discovery.overture import _format_address, state_code
from apps.discovery.place_check import venue_place
from packages.helios_core.identity.normalize import name_fingerprint


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Pluckers", "Pluckers Wing Bar"),
        ("Starbucks", "Starbucks Coffee Company"),
        ("Papa John's Pizza", "Papa Johns"),
        ("Kickin’Momo", "Kickin Momo"),
        ("Burger Tex", "BurgerTex"),
        ("Strong Skirt Tx", "Strongskirt Tx, Llc"),
        ("Taqueria MX", "Taqueria M-X"),
        ("Hill Country Ranch Pizzeria", "Hill Country Ranch Dining and Tavern"),
    ],
)
def test_name_variants_are_one_business(old: str, new: str) -> None:
    assert same_business(name_fingerprint(old), name_fingerprint(new))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("The Burger Truck", "Barton Springs Picnic"),
        ("Backyard Burgers", "Bob's Burgerz"),
        ("Kitchen", "New Business"),
        ("Joe's Cafe", "Maria's Cafe Restaurant"),  # only generic words shared
    ],
)
def test_different_names_are_a_rebrand(old: str, new: str) -> None:
    assert not same_business(name_fingerprint(old), name_fingerprint(new))


@pytest.mark.parametrize(
    ("old", "new", "same"),
    [
        (
            "104 E Highway 290, Dripping Springs, TX, 78620",
            "104 E Hwy 290, Dripping Springs, US-TX, 78620-3893",
            True,
        ),
        (
            "Mercer Street, Dripping Springs, TX, 78620",
            "Mercer Street, Dripping Springs, US-TX, 78620",
            True,
        ),
        (
            "13450 Research Blvd, Austin, TX, 78729",
            "13450 Research Blvd Ste 239B, Austin, US-TX, 78750",
            True,
        ),
        ("1400 E 6th St, Austin, TX, 78702", "1501 E 6th St, Austin, US-TX, 78702", False),
        ("Round Rock, TX", "2000 S Interstate 35, Round Rock, US-TX, 78681", False),
        (None, "1 Main St", False),
    ],
)
def test_same_address(old: str | None, new: str, *, same: bool) -> None:
    assert same_address(old, new) is same


def test_iso_regions_read_as_postal_codes() -> None:
    assert (state_code("US-TX"), state_code("TX"), state_code("ON")) == ("TX", "TX", "ON")
    address = [
        {"freeform": "1 Main St", "locality": "Austin", "region": "US-TX", "postcode": "78701"}
    ]
    assert _format_address(address) == "1 Main St, Austin, TX, 78701"
    assert venue_place({"addresses": address}).region == "TX"
