"""Inspection-lead workflow: matching rules, cohort selector, staging and reviewer ledger.

No database and no network: sources are tiny CSV/parquet fixtures written with DuckDB.
"""

from __future__ import annotations

import csv
import json
from datetime import date
from typing import TYPE_CHECKING

import duckdb
import pytest

from apps.discovery.leads.bronze import _plan
from apps.discovery.leads.match import (
    Candidate,
    Lead,
    PairScore,
    Proposal,
    point_in_rings,
    propose,
    score_pair,
)
from apps.discovery.leads.review import (
    REVIEW_FIELDS,
    CohortParams,
    compute_cohort,
    facility_groups,
    freeze_cohort,
    merge_decisions,
)
from apps.discovery.leads.stage import fsq_status, sql_str, stage_permits
from apps.discovery.leads.text import (
    base_name,
    category_kind,
    classify_url,
    clean_display_name,
    facility_kind,
    name_similarity,
    normalize_phone,
    parse_address,
    split_prefixes,
    street_match,
    unit_conflict,
)
from apps.discovery.overture import MetroBbox

if TYPE_CHECKING:
    from pathlib import Path


# --- text ----------------------------------------------------------------------


def test_prefixes_stack_and_brand_is_not_a_prefix() -> None:
    assert split_prefixes("OOB - PF - Tree House Kids") == (("OOB", "PF"), "Tree House Kids")
    assert split_prefixes("ABIA - Salt Lick") == (("ABIA",), "Salt Lick")
    assert split_prefixes("HEB - Deli") == ((), "HEB - Deli")


def test_display_and_base_names() -> None:
    assert clean_display_name("Melting Pot, The") == "The Melting Pot"
    assert clean_display_name("PF - Aldi #97") == "Aldi"
    assert clean_display_name("BOHEME") == "Boheme"
    assert base_name("Wal-Mart Supercenter #2133 -Bakery") == "Wal-Mart Supercenter"
    assert base_name("Supermercado Los Vaqueros #1 (Bakery)") == "Supermercado Los Vaqueros"
    assert base_name("JD's Supermarket - Bakery/Deli") == "JD's Supermarket"
    assert base_name("Ramen Tatsu - Ya") == "Ramen Tatsu Ya"
    assert base_name("Randall's #2475- Food") == "Randall's"
    assert base_name("Chick-fil-A") == "Chick-fil-A"


@pytest.mark.parametrize(
    ("a", "b", "low", "high"),
    [
        ("McDonald's", "McDonalds #11150", 0.99, 1.0),
        ("Chuy's North Lamar", "Chuy's", 0.85, 0.9),
        ("Nordstrom Ebar", "Nordstrom", 0.9, 1.0),
        ("Congress Ave Grocery", "Congress", 0.0, 0.7),
        ("Pizza Hut", "Pizza Patron", 0.0, 0.7),
        ("Crab and Crawl Seafood", "Crab & Crawl Seafood", 0.9, 1.0),
    ],
)
def test_name_similarity(a: str, b: str, low: float, high: float) -> None:
    assert low <= name_similarity(a, b) <= high


@pytest.mark.parametrize(
    ("lead", "cand", "zip_hint"),
    [
        (
            "13429 N US 183 HWY NB SVRD Unit 100 AUSTIN, TX 78729",
            "13429 North US Highway 183",
            "78729",
        ),
        ("9900 S Interstate 35 Austin, TX 78748-3885", "9900 S IH 35 Frontage Rd", "78748"),
        (
            "4507 E Martin Luther King Jr Blvd Bldg 2 Austin, TX 78721",
            "4507 E MLK Jr Blvd",
            "78721",
        ),
        ("11000 FM 2222 Rd Austin, TX 78726", "11000 Ranch Road 2222", "78726"),
        ("9070  RESEARCH SB BLVD UNIT 303 AUSTIN, TX 78757", "9070 N US 183", "78757"),
        ("9700 N Capital of Texas Hwy Austin, TX 78759", "9700 N Loop 360", "78759"),
    ],
)
def test_route_and_alias_streets_match(lead: str, cand: str, zip_hint: str) -> None:
    a, b = parse_address(lead), parse_address(cand, zip_hint)
    assert a.number == b.number
    assert street_match(a, b) == 1.0


def test_address_numbers_units_and_zip() -> None:
    half = parse_address("1303-1/2  SHOAL CREEK  BLVD AUSTIN, TX 78701")
    assert (half.number, half.number_raw, half.zip5) == ("1303", "1303-1/2", "78701")
    assert parse_address("1/2/6017 N IH 35 NB SVRD AUSTIN, TX 78723").number == "6017"
    a = parse_address("100 Main St Ste 100 Austin, TX 78701")
    assert a.units == ("ste 100",)
    assert unit_conflict(a, parse_address("100 Main St # 200", "78701"))
    assert not unit_conflict(a, parse_address("100 Main St", "78701"))


def test_phone_and_url_helpers() -> None:
    assert normalize_phone("+1 (512) 555-0100") == "5125550100"
    assert normalize_phone("555-0100") == ""
    assert classify_url("https://www.facebook.com/x") == "social"
    assert classify_url("https://www.toasttab.com/x") == "ordering_platform"
    assert classify_url("https://www.chick-fil-a.com/locations/tx/ut") == "branch_path"
    assert classify_url("http://www.subway.com/") == "brand_root"
    assert classify_url("https://example.com/menu") == "site_page"


def test_facility_and_category_kinds() -> None:
    assert facility_kind("Oak Hill Elementary School")[0] == "school"
    assert facility_kind("Canteen @ Tesla 1 FK22")[0] == "workplace_canteen"
    assert facility_kind("Chi Omega")[0] == "residential_or_civic"
    assert facility_kind("7 - Eleven # 36641A")[0] == "retail_food"
    assert facility_kind("ABIA - Salt Lick")[0] == "airport_or_event_site"
    assert facility_kind("Econo Lodge")[0] == "lodging"
    assert facility_kind("Bouldin Creek Cafe")[0] == "restaurant_or_unknown"
    assert category_kind(["Retail > Food and Beverage Retail > Grocery Store"])[0] == "retail_food"
    assert category_kind(["supermarket"])[0] == "retail_food"
    assert category_kind(["Community and Government > Assisted Living"])[0] == "care_facility"
    # Any food-service category wins: a gas station taqueria stays a restaurant.
    assert category_kind(
        ["Retail > Convenience Store", "Dining and Drinking > Taco Restaurant"]
    ) == ("", "")


# --- pair scoring and dispositions ---------------------------------------------


def _cand(
    source: str,
    sid: str,
    name: str,
    address: str,
    lat: float | None,
    lon: float | None,
    **kw: object,
) -> Candidate:
    zip5 = address.rsplit(" ", 1)[-1] if address[-5:].isdigit() else ""
    street = address.rsplit(",", 1)[0] if "," in address else address
    return Candidate(source, sid, name, address, parse_address(street, zip5), lat, lon, **kw)  # type: ignore[arg-type]


LEAD = Lead(
    "1",
    "Taco Bell #030157",
    "1016 E ANDERSON WB LN AUSTIN, TX 78753",
    parse_address("1016 E ANDERSON WB LN AUSTIN, TX 78753"),
    30.3400,
    -97.6800,
)


def test_chain_needs_address_area_or_40m() -> None:
    near = _cand(
        "fsq", "a", "Taco Bell", "9 Other Rd, 78753", 30.3403, -97.6800, chain=True
    )  # ~33 m
    far = _cand(
        "fsq", "b", "Taco Bell", "9 Other Rd, 78753", 30.3405, -97.6800, chain=True
    )  # ~56 m
    addr = _cand(
        "fsq", "c", "Taco Bell", "1016 E Anderson Ln, 78752", 30.3410, -97.6800, chain=True
    )
    assert score_pair(LEAD, near).pair_class == "strong"
    assert score_pair(LEAD, far).pair_class == "possible"
    assert score_pair(LEAD, addr).pair_class == "strong"  # ZIP differs, 111 m: inside the slack


def test_same_street_in_another_town_is_not_an_address_match() -> None:
    elsewhere = _cand("fsq", "d", "Taco Bell", "1016 E Anderson Ln, 78626", 30.64, -97.68)
    score = score_pair(LEAD, elsewhere)
    assert not score.address_match
    assert score.pair_class == "weak"
    permit = _cand("tabc", "e", "TACO BELL", "1016 E ANDERSON LN, 78626", None, None)
    assert not score_pair(LEAD, permit).address_match  # no coordinates: ZIP must agree


def test_shared_site_without_name_is_only_colocated() -> None:
    neighbour = _cand("helios", "7", "Wingstop", "1016 E Anderson Ln, 78753", 30.3401, -97.6800)
    assert score_pair(LEAD, neighbour).pair_class == "colocated"


def test_point_in_osm_area() -> None:
    ring = [(-97.7, 30.3), (-97.6, 30.3), (-97.6, 30.4), (-97.7, 30.4)]
    assert point_in_rings(-97.65, 30.35, (ring,))
    assert not point_in_rings(-97.75, 30.35, (ring,))


def _pairs(*cands: Candidate) -> list[PairScore]:
    return [score_pair(LEAD, c) for c in cands]


def test_dispositions_in_order() -> None:
    helios = _cand(
        "helios", "21111", "Taco Bell", "1016 E Anderson Ln, 78752", 30.3401, -97.6800, chain=True
    )
    osm = _cand(
        "osm", "way/1", "Taco Bell", "1016 E Anderson Ln, 78753", 30.3401, -97.6800, chain=True
    )
    fsq = _cand(
        "fsq", "f1", "Taco Bell", "1016 E Anderson Ln, 78753", 30.3401, -97.6800, chain=True
    )

    def lead(*cands: Candidate, out_of_business: bool = False) -> Proposal:
        return propose(
            _pairs(*cands),
            kind="restaurant_or_unknown",
            kind_phrase="",
            cohort_stage="lead",
            out_of_business=out_of_business,
        )

    assert lead(helios, osm).disposition == "existing_venue"
    assert lead(helios).venue_id == "21111"
    assert lead(osm, fsq).disposition == "promote_new_venue"
    assert lead(fsq).disposition == "review_new_venue_single_source"
    oob = lead(osm, fsq, out_of_business=True)
    assert oob.disposition == "exclude_out_of_business"
    assert "still lists it open" in " ".join(oob.contradictions)
    # A same-name catalog venue 150 m away blocks a new-venue proposal.
    near_helios = _cand(
        "helios", "9", "Taco Bell", "5 Elsewhere St, 78753", 30.3413, -97.6800, chain=True
    )
    assert lead(osm, fsq, near_helios).disposition == "review_possible_existing_venue"
    excluded = propose(
        _pairs(helios),
        kind="restaurant_or_unknown",
        kind_phrase="",
        cohort_stage="excluded_no_coordinates",
    )
    assert excluded.disposition == "excluded_from_cohort"


def test_closed_sources_are_contradictions() -> None:
    closed = _cand(
        "fsq",
        "f2",
        "Taco Bell",
        "1016 E Anderson Ln, 78753",
        30.3401,
        -97.6800,
        closed=True,
        closed_reason="date_closed 2024-01-01",
    )
    proposal = propose(
        _pairs(closed), kind="restaurant_or_unknown", kind_phrase="", cohort_stage="lead"
    )
    assert proposal.disposition == "review_closed_signal"
    assert proposal.contradictions == ("fsq:f2 closed (date_closed 2024-01-01)",)


# --- cohort, groups, ledger ----------------------------------------------------

_HEADER = [
    "Restaurant Name",
    "Zip Code",
    "Inspection Date",
    "Score",
    "Address",
    "Facility ID",
    "Process Description",
    "lat",
    "lng",
    "InspectionID",
    "GeoReferenct",
    "InspectionScoreCategory",
]


def _inspections(path: Path, rows: list[list[str]]) -> Path:
    with path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(_HEADER)
        writer.writerows(rows)
    return path


def _catalog(path: Path, addresses: list[tuple[str, str]]) -> Path:
    con = duckdb.connect()
    values = ", ".join(f"({sql_str(a)}, {sql_str(s)})" for a, s in addresses)
    con.execute(
        f"COPY (SELECT * FROM (VALUES {values}) t(address, catalog_status)) TO {sql_str(path)}"
    )
    return path


def test_historical_cohort_selector(tmp_path: Path) -> None:
    def row(name: str, address: str, fid: str, day: str, iid: str, lat: str = "30.3") -> list[str]:
        return [
            name,
            "78701",
            day,
            "90",
            address,
            fid,
            "Routine Inspection",
            lat,
            "-97.7",
            iid,
            "",
            "",
        ]

    inspections = _inspections(
        tmp_path / "i.csv",
        [
            row("Known", "100 Main St Austin, TX 78701", "1", "11/01/2026", "1,000"),
            row("Half", "1303-1/2  SHOAL CREEK  BLVD AUSTIN, TX 78701", "2", "11/01/2026", "1,001"),
            row(
                "Old", "500 Elm St Austin, TX 78701", "3", "11/01/2025", "1,002"
            ),  # before the window
            row("Tie", "600 Oak St Austin, TX 78701", "4", "10/01/2026", "1,003", lat="30.5"),
            row("Tie", "600 Oak St Austin, TX 78701", "4", "10/01/2026", "1,009", lat="30.4"),
            row("NoGeo", "700 Pine St Austin, TX 78701", "5", "10/01/2026", "1,010", lat=""),
            row("NoNum", "Main St Austin, TX 78701", "6", "10/01/2026", "1,011"),
        ],
    )
    catalog = _catalog(
        tmp_path / "c.parquet",
        [
            ("100 Main St, Austin, US-TX, 78701-1234", "current"),
            ("1303 Shoal Creek Blvd, Austin, US-TX, 78701", "closed"),
        ],
    )
    rows = compute_cohort(
        duckdb.connect(), inspections, catalog, CohortParams(), MetroBbox.austin()
    )
    stages = {r["facility_id"]: r["cohort_stage"] for r in rows}
    assert stages == {
        "1": "address_in_catalog",
        "2": "lead",  # "1303-1/2" reads as 1303; the only 1303 in the catalog is closed
        "4": "lead",
        "5": "excluded_no_coordinates",
        "6": "unparseable_address",
    }
    tie = next(r for r in rows if r["facility_id"] == "4")
    assert (
        tie["inspection_id"] == 1009 and tie["lat"] == 30.4
    )  # larger InspectionID wins a same-day tie

    frozen, drift = freeze_cohort(tmp_path, rows)
    assert drift["frozen_now"] and frozen["2"] == "lead"
    rows[1]["cohort_stage"] = "address_in_catalog"
    again, drift = freeze_cohort(tmp_path, rows)
    assert again["2"] == "lead" and drift["changed"] == 1  # frozen stage kept, drift reported


def test_department_groups_and_shared_sites() -> None:
    site = "5017 W US 290 EB HWY AUSTIN, TX 78749"
    facilities = [
        {"facility_id": "10", "name": "Wal-Mart Supercenter #2133", "address": site},
        {"facility_id": "11", "name": "Wal-Mart Supercenter #2133 -Bakery", "address": site},
        {"facility_id": "12", "name": "Wal-Mart Supercenter #2133 -Deli", "address": site},
        {"facility_id": "13", "name": "McDonald's Restaurant #14774", "address": site},
        {"facility_id": "14", "name": "Subway", "address": site},
    ]
    parents, shared = facility_groups(facilities)
    assert parents == {"11": "10", "12": "10"}
    assert shared == {site.upper()}
    # No bare-store member: the lowest numeric ID is the parent, not the lowest string.
    randalls = [
        {"facility_id": "10307237", "name": "Randall's #2475- Bakery", "address": "x"},
        {"facility_id": "2800073", "name": "Randall's #2475- Food", "address": "x"},
    ]
    assert facility_groups(randalls)[0] == {"10307237": "2800073"}


def test_reviewer_ledger_survives_reruns(tmp_path: Path) -> None:
    def rows() -> list[dict[str, str]]:
        return [
            dict.fromkeys(REVIEW_FIELDS, "") | {"facility_id": fid, "proposal_hash": h}
            for fid, h in (("1", "aaa"), ("2", "bbb"))
        ]

    first = rows()
    merge_decisions(tmp_path, first)
    first[0] |= {"reviewer_disposition": "existing_venue", "reviewer_venue_id": "42"}
    with (tmp_path / "review.csv").open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(REVIEW_FIELDS))
        writer.writeheader()
        writer.writerows(first)

    second = rows()
    second[0]["proposal_hash"] = "changed"
    stats = merge_decisions(tmp_path, second)
    assert stats == {"ledger_decisions": 1, "harvested_this_run": 1}
    assert second[0]["reviewer_venue_id"] == "42"
    assert second[0]["proposal_changed_since_review"] == "yes"
    assert not second[1]["reviewer_disposition"]
    # The review file is rewritten without the decision: the ledger still has it.
    (tmp_path / "review.csv").unlink()
    third = rows()
    merge_decisions(tmp_path, third)
    assert third[0]["reviewer_disposition"] == "existing_venue"
    assert third[0]["proposal_changed_since_review"] == ""


# --- staging and promotion plan -----------------------------------------------


def test_permits_keep_documented_fields(tmp_path: Path) -> None:
    src = tmp_path / "p.csv"
    header = [
        "Taxpayer Number",
        "Location Number",
        "Location Name",
        "Location Address Number",
        "Location Address Text",
        "Location State",
        "Location City",
        "Location Zip Code",
        "Location ZIP +4",
        "TABC Permit No.",
        "Location County",
        "NAICS Code",
        "Location Jurisdiction",
        "Sales",
        "Local City Annexation",
        "Responsibility Begin Date",
        "Out of Business Date",
    ]
    with src.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerow(
            [
                "1",
                "2",
                "BAR",
                "10",
                "MAIN ST",
                "TX",
                "AUSTIN",
                "78701",
                "",
                "MB1",
                "227",
                "722410",
                "Y",
                "Y",
                "01/01/2001",
                "01/01/2001",
                "11/01/2026",
            ]
        )
        w.writerow(
            [
                "3",
                "1",
                "HOU",
                "10",
                "MAIN ST",
                "TX",
                "HOUSTON",
                "77002",
                "",
                "MB2",
                "101",
                "722410",
                "Y",
                "Y",
                "01/01/2001",
                "01/01/2001",
                "",
            ]
        )
    out = tmp_path / "p.parquet"
    assert stage_permits(duckdb.connect(), src, out) == 1  # Harris County (101) dropped
    row = (
        duckdb.connect()
        .execute(f"SELECT location_key, out_of_business_date FROM read_parquet({sql_str(out)})")
        .fetchone()
    )
    assert row == ("1-2", date(2026, 11, 1))


def test_fsq_incomplete_then_complete(tmp_path: Path) -> None:
    release = tmp_path / "dt=2026-11-17"
    (release / "places" / "parquet").mkdir(parents=True)
    (release / "categories" / "parquet").mkdir(parents=True)
    assert not fsq_status(release, 1)["complete"]
    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT 1 AS x) TO {sql_str(release / 'places/parquet/places_000000.parquet')}"
    )
    (release / "places" / "parquet" / "places_000001.parquet.part").write_bytes(b"")
    status = fsq_status(release, 1)
    assert not status["complete"]
    assert any("partial-download" in p for p in status["problems"])
    (release / "places" / "parquet" / "places_000001.parquet.part").unlink()
    con.execute(f"COPY (SELECT 1 AS x) TO {sql_str(release / 'categories/parquet/c.parquet')}")
    status = fsq_status(release, 1)
    assert status["complete"] and status["rows"] == 1


def test_promotion_plan_honours_reviewer_and_contradictions() -> None:
    base = dict.fromkeys(REVIEW_FIELDS, "") | {
        "facility_id": "9",
        "candidate_source_ids": "osm:node/1;fsq:x",
    }
    mint = _plan(base | {"proposed_disposition": "promote_new_venue"})
    assert (mint["action"], mint["mint_from"]) == ("mint_establishment", "osm:node/1")
    assert mint["assign_records"] == "aph:9;osm:node/1;fsq:x"
    blocked = _plan(
        base | {"proposed_disposition": "promote_new_venue", "contradictions": "fsq:x closed"}
    )
    assert blocked["blocked_reason"].startswith("contradictory evidence")
    held = _plan(
        base | {"proposed_disposition": "promote_new_venue", "reviewer_disposition": "review_x"}
    )
    assert (held["action"], held["decided_by"]) == ("hold_for_review", "reviewer")
    existing = _plan(base | {"proposed_disposition": "existing_venue", "candidate_venue_id": "5"})
    assert (existing["action"], existing["venue_id"]) == ("assign_to_existing", "5")
    assert json.dumps(existing)  # plain strings only
