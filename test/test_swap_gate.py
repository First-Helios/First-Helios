"""The swap gate (ADR-0030 D3): lost-venue kinds, the two bars, and its SQL on the schema."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from apps.menu_pipeline.swap_gate import (
    UNCLASSIFIED,
    GoldFacts,
    RecordFacts,
    classify,
    gate_report,
    gold_facts,
    lost_records,
    venue_kinds,
    verdict,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_RECORD = RecordFacts(
    key="r",
    menu_url="https://example.com/menu",
    public_versions=2,
    master_versions=2,
    latest_capture="ok/ 2026-11-23",
    llm_operation="observation",
    llm_priced=6,
    llm_sectioned_priced=6,
    jsonld_published=False,
)


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({"llm_operation": "withdrawal", "llm_priced": 0}, "r4_withdrawal"),
        ({"llm_priced": 0, "llm_sectioned_priced": 0, "master_versions": 3}, "site_change"),
        ({"llm_priced": 0, "llm_sectioned_priced": 0}, "re_extracted_to_zero"),
        ({"llm_sectioned_priced": 0}, "unsectioned"),
        ({"llm_sectioned_priced": 0, "jsonld_published": True}, "unsectioned"),
        ({"jsonld_published": True}, "jsonld_precedence"),
        ({}, UNCLASSIFIED),
        ({"llm_operation": None, "llm_priced": 0}, UNCLASSIFIED),
    ],
)
def test_classify(changes: dict[str, object], kind: str) -> None:
    assert classify(replace(_RECORD, **changes)) == kind  # type: ignore[arg-type]


def test_a_venue_is_unclassified_when_any_record_is() -> None:
    withdrawn = replace(_RECORD, llm_operation="withdrawal")
    unsectioned = replace(_RECORD, llm_sectioned_priced=0)
    assert venue_kinds([withdrawn, unsectioned, withdrawn]) == ["r4_withdrawal", "unsectioned"]
    assert venue_kinds([withdrawn, _RECORD]) == [UNCLASSIFIED]
    assert venue_kinds([]) == [UNCLASSIFIED]


def _gold(rows: int, venues: int) -> GoldFacts:
    return GoldFacts(
        current_menu_rows=rows,
        price_index_rows=0,
        median_minor=1095,
        priced_count=None,
        index_venue_count=None,
        venues=frozenset(range(venues)),
    )


def test_swap_5_passes() -> None:
    assert verdict(_gold(98_499, 1_221), _gold(99_408, 1_233), {}) == (True, [])


def test_rows_must_fall_less_than_5_percent() -> None:
    passed, _ = verdict(_gold(10_000, 100), _gold(9_501, 100), {})
    assert passed
    passed, reasons = verdict(_gold(10_000, 100), _gold(9_500, 100), {})
    assert not passed and "current_menu rows fall 5.00%" in reasons[0]


def test_venues_must_fall_less_than_5_percent() -> None:
    lost = {subject: ["r4_withdrawal"] for subject in range(95, 100)}
    passed, reasons = verdict(_gold(100, 100), _gold(100, 95), lost)
    assert not passed and reasons == ["venues with a menu fall 5.00% (bar: under 5%)"]
    assert verdict(_gold(100, 1_216), _gold(100, 1_183), {})[0], "swap 2 (-2.7%) passes"


def test_an_unclassified_venue_stops_the_gate() -> None:
    passed, reasons = verdict(
        _gold(100, 100), _gold(100, 99), {7: [UNCLASSIFIED], 8: ["unsectioned"]}
    )
    assert not passed and reasons == ["1 lost venues unclassified: [7]"]


def test_the_gate_sql_runs_on_the_schema(session: Session) -> None:
    """A schema change that breaks the gate's SQL fails here, not at a swap."""
    report = gate_report(session, session)
    assert report["passed"] and report["lost"] == []
    assert report["public"]["venues_with_menu"] == report["master"]["venues_with_menu"]
    assert lost_records(session, session, -1) == []


def test_gross_losses_stop_the_gate_even_when_gains_offset_them() -> None:
    public = _gold(100, 100)
    master = replace(_gold(100, 100), venues=frozenset(range(5, 105)))  # 5 lost, 5 gained
    lost = {subject: ["r4_withdrawal"] for subject in range(5)}
    passed, reasons = verdict(public, master, lost)
    assert not passed
    assert reasons == [
        "5 venues lose their menu, 5.00% of public's (bar: under 5%, gains elsewhere don't "
        "offset it)"
    ]
    assert verdict(public, replace(master, venues=frozenset(range(4, 104))), lost)[0]


def _indexed(**changes: object) -> GoldFacts:
    facts = replace(
        _gold(100, 100),
        price_index_rows=900,
        priced_count=58_391,
        index_venue_count=693,
        index_groups={
            "all/all/all/USD": 1,
            "all/course/breakfast/USD": 1,
            "all/course/drink/USD": 1,
            "all/course/main/USD": 1,
            "latlon_grid_0p01/all/all/USD": 332,
            "latlon_grid_0p05/all/all/USD": 88,
            "latlon_grid_0p01/course/breakfast/USD": 118,
            "latlon_grid_0p01/course/drink/USD": 200,
            "latlon_grid_0p01/course/main/USD": 331,
        },
    )
    return replace(facts, **changes)  # type: ignore[arg-type]


def test_an_established_index_must_keep_its_city_row() -> None:
    # the review's snapshot drill: menu counts hold, the index is emptied
    emptied = _indexed(
        price_index_rows=0, median_minor=None, priced_count=None, index_venue_count=None
    )
    passed, reasons = verdict(_indexed(), emptied, {})
    assert not passed and reasons[0].startswith("the citywide index row is missing or empty")


def test_a_lost_index_group_stops_the_gate() -> None:
    # the review's replay: every course-specific row gone, the city median unchanged
    groups = {g: n for g, n in _indexed().index_groups.items() if "/course/" not in g}
    passed, reasons = verdict(_indexed(), _indexed(index_groups=groups), {})
    assert not passed
    assert reasons == [
        "index groups with rows in public are empty: all/course/breakfast/USD (1 rows), "
        "all/course/drink/USD (1 rows), all/course/main/USD (1 rows), "
        "latlon_grid_0p01/course/breakfast/USD (118 rows), "
        "latlon_grid_0p01/course/drink/USD (200 rows), "
        "latlon_grid_0p01/course/main/USD (331 rows)"
    ]


def test_one_lost_category_stops_the_gate_while_its_siblings_remain() -> None:
    # the review's follow-up check: all breakfast rows gone, drink and main kept, so every
    # (area kind, category kind) group still had rows and a per-kind check passed
    groups = {g: n for g, n in _indexed().index_groups.items() if "/breakfast/" not in g}
    passed, reasons = verdict(_indexed(), _indexed(index_groups=groups), {})
    assert not passed
    assert reasons == [
        "index groups with rows in public are empty: all/course/breakfast/USD (1 rows), "
        "latlon_grid_0p01/course/breakfast/USD (118 rows)"
    ]


def test_a_shrunken_or_new_category_passes_the_index_bars() -> None:
    # only an emptied category stops the gate: thin course groups move between honest runs
    public = _indexed()
    master = _indexed(
        index_groups=public.index_groups
        | {"latlon_grid_0p01/course/breakfast/USD": 1, "all/course/dessert/USD": 1}
    )
    assert verdict(public, master, {}) == (True, [])


def test_the_gate_reads_index_groups_by_category_key(session: Session) -> None:
    from test.test_api_price_index_cells import _only, _row  # noqa: PLC0415

    _only(
        session,
        _row("all", None),
        _row("all", None, category_kind="course", category_key="breakfast"),
        _row("all", None, category_kind="course", category_key="drink"),
    )
    assert gold_facts(session).index_groups == {
        "all/all/all/USD": 1,
        "all/course/breakfast/USD": 1,
        "all/course/drink/USD": 1,
    }


def test_indexed_venues_must_fall_less_than_5_percent() -> None:
    passed, reasons = verdict(_indexed(), _indexed(index_venue_count=658), {})
    assert not passed and reasons == ["indexed venues fall 5.05% (bar: under 5%)"]
    assert verdict(_indexed(), _indexed(index_venue_count=659), {})[0]


def test_an_empty_first_build_skips_the_index_bars() -> None:
    assert verdict(_gold(100, 100), _gold(100, 100), {}) == (True, [])
    assert verdict(_gold(100, 100), _indexed(), {}) == (True, [])


def test_the_gate_counts_venues_as_the_api_lists_them(session: Session) -> None:
    """A retired (closed) venue with residual Gold rows is not a visible venue (review R4)."""
    from test.test_api_venue_filters import _menu, _organization, _venue  # noqa: PLC0415

    listed = _venue(session, _organization(session))
    _menu(session, listed, "establishment", "priced")
    closed = _venue(session, _organization(session), status="closed")
    _menu(session, closed, "establishment", "priced")

    venues = gold_facts(session).venues

    assert listed in venues and closed not in venues
