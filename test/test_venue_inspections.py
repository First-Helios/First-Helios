"""Austin Public Health inspection scores on venues (ADR-0036).

Pure tests cover the APH address and closure reading, the catalog match decisions,
the payload builder and the score parser. Database tests (strict in CI) cover the
persist/assign command, the Gold projection and the venue API field.
"""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import duckdb
import pytest
from sqlalchemy import func, select, text

from apps.discovery.leads.bronze import APH_LOCATOR, aph_payloads, bronze_observation
from apps.discovery.leads.catalog import (
    APH_DATASET_URL,
    MATCH_METHOD,
    CatalogVenue,
    aph_candidates,
    aph_out_of_business,
    aph_snapshot,
    aph_street,
    assign_inspections,
    catalog_towns,
    match_catalog,
    match_inspections,
)
from apps.discovery.leads.match import Candidate
from apps.discovery.leads.text import (
    names_differ_by_a_word,
    names_only_the_host,
    parse_address,
)
from packages.helios_core.gold.inspections import (
    NAMESPACE,
    Inspection,
    parse_inspections,
    refresh_venue_inspections,
    venue_inspections,
)
from packages.helios_core.gold.models import VenueInspection
from packages.helios_core.identity import admit_source_record, assign_source_record
from packages.helios_core.identity.models import CurrentResolution, Establishment, ResolutionEvent
from packages.helios_core.provenance.contracts import (
    BronzeObservation,
    persist_source_record_observation,
)
from packages.helios_core.provenance.models import Source, SourceRecord, SourceRecordVersion
from test.provider_support import decision, migrate
from test.test_api_price_index_area import _at, _client, _region
from test.test_gold_price_index import _seed_located_scope

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

AT = datetime(2026, 12, 2, tzinfo=UTC)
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
TOWNS = frozenset({"austin", "sunset valley", "west lake hills"})


def _row(
    fid: str,
    name: str,
    day: str,
    score: str,
    ident: str,
    *,
    address: str = "1722 S Congress Ave Austin, TX 78704-3524",
    process: str = "Routine Inspection",
    lat: str = "30.24632",
    lon: str = "-97.75115",
) -> dict[str, str]:
    return {
        "Restaurant Name": name,
        "Zip Code": address.rsplit(" ", 1)[-1],
        "Inspection Date": day,
        "Score": score,
        "Address": address,
        "Facility ID": fid,
        "Process Description": process,
        "lat": lat,
        "lng": lon,
        "InspectionID": ident,
        "GeoReferenct": "",
        "InspectionScoreCategory": "",
    }


def _csv(path: Path, rows: list[dict[str, str]]) -> Path:
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=_HEADER)
        writer.writeheader()
        writer.writerows(rows)
    return path


# --- pure: APH records ------------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "street"),
    [
        ("5207 Brodie Ln Ste 300 Sunset Valley, TX 78745-2573", "5207 Brodie Ln Ste 300"),
        ("1722 S Congress Ave Austin, TX 78704-3524", "1722 S Congress Ave"),
        ("12200  RESEARCH SB BLVD Unit 100 AUSTIN, TX 78759", "12200  RESEARCH SB BLVD Unit 100"),
        ("3300 Bee Caves Rd West Lake Hills, TX 78746", "3300 Bee Caves Rd"),
        # A town the catalog does not name stays; matching then leans on distance.
        ("100 Main St Elgin, TX 78621", "100 Main St Elgin"),
    ],
)
def test_aph_street_cuts_a_catalog_town(address: str, street: str) -> None:
    assert aph_street(address, TOWNS) == street


def test_catalog_towns_read_the_town_field() -> None:
    venues = [
        CatalogVenue(1, "A", "1 A St, Sunset Valley, US-TX, 78745", None, None),
        CatalogVenue(2, "B", "2 B St, Austin, TX, 78704", None, None),
        CatalogVenue(3, "C", "no town", None, None),
    ]
    assert catalog_towns(venues) == {"sunset valley", "austin"}


@pytest.mark.parametrize(
    ("name", "closed"),
    [
        ("OOB - Joyful Child LLC, The", True),
        ("oob - Short Stop", True),
        ("OOB- PF - Tree House", True),
        ("OOB Jason's Deli", True),
        ("OOB-Deep Purpl", True),
        ("Bertha Sadler Means YWLA - OOB", True),
        ("PF - HEB Pflugerville", False),
        ("Foobar Grill", False),
        ("Boob Tube Bar", False),
    ],
)
def test_out_of_business_forms(name: str, closed: bool) -> None:
    assert aph_out_of_business(name) is closed


def test_snapshot_date_from_the_export_name(tmp_path: Path) -> None:
    named = tmp_path / "Food_Establishment_Inspection_Scores_20261202.csv"
    assert aph_snapshot(named) == AT
    with pytest.raises(SystemExit, match="export date"):
        aph_snapshot(tmp_path / "inspections.csv")


def test_payload_keeps_every_row_oldest_first(tmp_path: Path) -> None:
    path = _csv(
        tmp_path / "x_20261202.csv",
        [
            _row("7", "Junes Bar", "11/05/2026", "90", "1,532,426"),
            _row("7", "Junes Bar", "03/01/2025", "", "1,400,001"),
            _row("7", "Junes Bar", "03/01/2025", "88", "1,400,000"),
            _row("8", "Other", "01/01/2026", "100", "1,500,000"),
        ],
    )
    payloads = aph_payloads(duckdb.connect(), inspections_csv=path, keys={"7"})
    assert list(payloads) == ["7"]
    rows = payloads["7"]["inspections"]
    assert [r["InspectionID"] for r in rows] == ["1,400,000", "1,400,001", "1,532,426"]
    assert payloads["7"]["latest"] == rows[-1]
    assert payloads["7"]["facility_id"] == "7"


def test_match_decisions(tmp_path: Path) -> None:
    lat, lon = 30.24632, -97.75115
    venues = [
        CatalogVenue(1, "Junes Bar", "1722 S Congress Ave, Austin, US-TX, 78704", lat, lon),
        CatalogVenue(
            2, "Luv Thai", "5207 Brodie Ln #200, Sunset Valley, US-TX, 78745", 30.23, -97.81
        ),
        CatalogVenue(3, "Two Permits", "900 Lamar Blvd, Austin, US-TX, 78703", 30.28, -97.75),
        CatalogVenue(4, "Closed Cafe", "500 E 6th St, Austin, US-TX, 78701", 30.267, -97.738),
    ]
    path = _csv(
        tmp_path / "Food_Establishment_Inspection_Scores_20261202.csv",
        [
            _row("11", "Junes Bar", "11/05/2026", "90", "1,532,426"),
            _row(
                "12",
                "Luv Thai",
                "10/01/2026",
                "95",
                "1,532,000",
                address="5207 Brodie Ln Ste 200 Sunset Valley, TX 78745-2572",
                lat="30.2300",
                lon="-97.8100",
            ),
            _row(
                "13",
                "Two Permits",
                "10/01/2026",
                "95",
                "1,531,000",
                address="900 Lamar Blvd Austin, TX 78703",
                lat="30.28",
                lon="-97.75",
            ),
            _row(
                "14",
                "Two Permits",
                "09/01/2026",
                "91",
                "1,530,000",
                address="900 Lamar Blvd Austin, TX 78703",
                lat="30.28",
                lon="-97.75",
            ),
            _row(
                "15",
                "OOB Closed Cafe",
                "01/05/2025",
                "80",
                "1,300,000",
                address="500 E 6th St Austin, TX 78701",
                lat="30.267",
                lon="-97.738",
            ),
        ],
    )
    candidates = aph_candidates(duckdb.connect(), path, catalog_towns(venues))
    rows = match_inspections(venues, candidates)
    decided = {(r["venue_id"], r["external_key"]): r["decision"] for r in rows}
    assert decided == {
        ("1", "11"): "assign",
        ("2", "12"): "assign",
        ("3", "13"): "ambiguous_venue",
        ("3", "14"): "ambiguous_venue",
        ("4", "15"): "closed_record",
    }
    by_key = {r["external_key"]: r for r in rows}
    assert by_key["12"]["rule"] == "address"
    assert by_key["12"]["namespace"] == NAMESPACE
    assert by_key["15"]["closed_reason"] == "aph_out_of_business"


# --- pure: scores -----------------------------------------------------------------


_TOWNS = frozenset({"austin", "bee cave", "pflugerville"})


@pytest.mark.parametrize(
    ("venue", "facility", "host"),
    [
        ("Cafe at the Four Seasons Hotel Austin", "Four Seasons Hotel Austin", True),
        ("Pool Bar at East Austin Hotel", "East Austin Hotel", True),
        ("Tapas Bravas @ Weather Up", "Weather Up", True),
        # A shared town name is no shared business.
        (
            "Pflugerville in HEB Parking Lot",
            "PF - HEB Pflugerville 3 Corp 804 - Grocery",
            True,
        ),
        ("Indian Delights Austin (Cloud Kitchen)", "Cloud Kitchen", True),
        # The facility is the tenant and the venue its host.
        ("La Condesa", "Malverde at La Condesa", True),
        # The tenant is named on both sides.
        ("Lebowski's Grill at Westgate Lanes", "Lebowskis Grill at Westgate", False),
        ("Lammes Candies At Airport Blvd", "Lamme's Candies", False),
        ("Taverna Austin (downtown)", "Taverna", False),
        ("Curry in Hurry", "Gandhi Bazar 620 & Curry In Hurry", False),
        # A facility's prefix or brackets may hold its host or its tenant.
        ("Good Things", "Fairmont Austin - Good Things (Level 1)", False),
        ("Nopales", "Omni Barton Creek Resort & Spa (Nopales)", False),
        ("East Side Pies", "ABIA - East Side Pies (West Food Park)", False),
        # "in" and "@" inside a word join no two names.
        ("In-N-Out Burger", "PF - In-N-Out #316", False),
        ("Crazy Conchaz", "Cr@zy Conchaz LLC", False),
    ],
)
def test_a_name_that_is_only_the_host(venue: str, facility: str, host: bool) -> None:
    assert names_only_the_host(venue, facility, _TOWNS) is host


@pytest.mark.parametrize(
    ("venue", "facility", "differ"),
    [
        ("El Pollo Regio", "El Pollo Rico #13", True),
        ("Gen BobaBee & Coffee House", "Gen Boba Tea & Coffee House", False),
        ("Little Caesars", "PF - Little Ceasars #61", False),
        ("Tacodeli", "Taco Deli", False),
        ("Walmart Bakery", "Wal-Mart Deli & Bakery", False),
        ("House Park BBQ", "House Park Bar-B-Que", False),
        ("Swedish Hill South First", "Swedish Hill South 1st", False),
        ("Il Brutto", "II Brutto", False),
        ("Kochu Korean Eatery", "Kochu", False),
    ],
)
def test_names_that_differ_by_a_word(venue: str, facility: str, differ: bool) -> None:
    assert names_differ_by_a_word(venue, facility) is differ


def test_a_host_only_pair_takes_no_part_in_the_decisions() -> None:
    """The host keeps its own score; its tenant's venue gets none (ADR-0036 Amendment 1)."""
    address = "2101 Main St, Austin, TX, 78701"
    venues = [
        CatalogVenue(1, "Cinnabon at Schlotzsky's", address, 30.27, -97.74),
        CatalogVenue(2, "Schlotzsky's", address, 30.27, -97.74),
    ]
    facility = Candidate(
        "aph", "F1", "Schlotzsky's", address, parse_address("2101 Main St", "78701"), 30.27, -97.74
    )
    shared = match_catalog(venues, [facility], ("aph",))
    assert {r["decision"] for r in shared} == {"ambiguous_record"}
    rows = match_inspections(venues, [facility])
    assert [(r["venue_id"], r["decision"]) for r in rows] == [("2", "assign")]


def test_scores_parse_newest_first_and_skip_unusable_rows() -> None:
    payload: dict[str, Any] = {
        "facility_id": "7",
        "inspections": [
            _row("7", "X", "03/01/2025", "88", "1,400,000"),
            _row("7", "X", "03/01/2025", "100", "1,400,002", process="Follow-Up Inspection"),
            _row("7", "X", "11/05/2026", "90", "1,532,426"),
            _row("7", "X", "11/05/2026", "90", "1,532,426"),  # repeated row
            _row("7", "X", "06/01/2025", "", "1,450,000"),  # no score
            _row("7", "X", "06/02/2025", "101", "1,450,001"),
            _row("7", "X", "2025-06-03", "70", "1,450,002"),
            _row("7", "X", "02/30/2025", "70", "1,450,003"),
            _row("7", "X", "06/04/2025", "70", ""),
            _row("7", "X", "06/05/2025", "0", "1,450,005", process="Complaint"),
            "not a row",
        ],
    }
    assert parse_inspections(payload) == (
        Inspection(1532426, date(2026, 11, 5), 90, "routine"),
        Inspection(1450005, date(2025, 6, 5), 0, "other"),
        Inspection(1400002, date(2025, 3, 1), 100, "follow_up"),
        Inspection(1400000, date(2025, 3, 1), 88, "routine"),
    )
    assert parse_inspections({"inspections": "nope"}) == ()
    assert parse_inspections({}) == ()


# --- database -----------------------------------------------------------------------


@pytest.fixture
def client(session: Session) -> Iterator[TestClient]:
    yield from _client(session)


def _aph(
    session: Session,
    rows: list[dict[str, str]],
    *,
    fid: str | None = None,
    observed: datetime = AT,
) -> Any:
    key = fid or uuid4().hex[:12]
    payload = {"facility_id": key, "latest": rows[-1] if rows else {}, "inspections": rows}
    return persist_source_record_observation(
        session, bronze_observation("aph", key, payload, observed, APH_LOCATOR, APH_DATASET_URL)
    )


def _attach(session: Session, venue: int, record: Any) -> None:
    admit_source_record(
        session,
        source_record_id=record.source_record_id,
        decision=decision(),
        evidence_ids=(record.evidence_id,),
    )
    assign_source_record(
        session,
        source_record_id=record.source_record_id,
        to_subject_id=venue,
        decision=decision(),
        evidence_ids=(record.evidence_id,),
    )


def _venue(session: Session) -> int:
    scope = _seed_located_scope(session, _at(_region(), "0.01", "0.01"))
    return scope.establishment.subject_id


def test_assign_inspections_persists_and_assigns_once(session: Session, tmp_path: Path) -> None:
    venue = _venue(session)
    fid = uuid4().hex[:12]
    path = _csv(
        tmp_path / "Food_Establishment_Inspection_Scores_20261202.csv",
        [_row(fid, "Junes Bar", "11/05/2026", "90", "1,532,426")],
    )
    rows = [
        {"venue_id": str(venue), "source": "aph", "external_key": fid, "decision": "assign"},
        {"venue_id": str(venue), "source": "aph", "external_key": "x", "decision": "closed_record"},
        {"venue_id": str(venue), "source": "aph", "external_key": "gone", "decision": "assign"},
    ]
    first = assign_inspections(session, rows, inspections_csv=path, decided_at=AT)
    assert first == {"assigned": 1, "record_not_staged": 1}
    again = assign_inspections(session, rows, inspections_csv=path, decided_at=AT)
    assert again == {"record_not_staged": 1, "unchanged": 1}
    resolved = session.execute(
        select(CurrentResolution.subject_id, Source.namespace, SourceRecordVersion.observed_at)
        .join(SourceRecord, SourceRecord.id == CurrentResolution.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .join(SourceRecordVersion, SourceRecordVersion.source_record_id == SourceRecord.id)
        .where(SourceRecord.external_key == fid, Source.namespace == NAMESPACE)
    ).one()
    assert tuple(resolved) == (venue, NAMESPACE, AT)
    method = session.scalar(
        select(ResolutionEvent.method)
        .join(SourceRecord, SourceRecord.id == ResolutionEvent.source_record_id)
        .where(SourceRecord.external_key == fid, ResolutionEvent.operation == "assign")
    )
    assert method == MATCH_METHOD


def test_projection_reads_the_latest_version_and_one_facility(session: Session) -> None:
    venue = _venue(session)
    fid = uuid4().hex[:12]
    old = _aph(
        session,
        [_row(fid, "X", "03/01/2025", "88", "1")],
        fid=fid,
        observed=AT - timedelta(days=30),
    )
    _attach(session, venue, old)
    _aph(
        session,
        [
            _row(fid, "X", "03/01/2025", "88", "1"),
            _row(fid, "X", "11/05/2026", "72", "3"),
            _row(fid, "X", "11/20/2026", "", "4"),
        ],
        fid=fid,
    )
    # A second facility linked to the venue whose latest inspection is older loses.
    other = "o" + uuid4().hex[:11]
    older = _aph(
        session,
        [_row(other, "X", "01/01/2026", "100", "9")],
        fid=other,
        observed=AT - timedelta(days=30),
    )
    _attach(session, venue, older)
    refresh_venue_inspections(session, at=AT, refreshed_at=AT)
    found = venue_inspections(session, [venue])[venue]
    assert found.facility_id == fid
    assert found.observed_at == AT
    assert [(i.inspection_id, i.score) for i in found.inspections] == [(3, 72), (1, 88)]
    # At the older instant the older version is the latest one.
    refresh_venue_inspections(session, at=AT - timedelta(days=1), refreshed_at=AT)
    found = venue_inspections(session, [venue])[venue]
    assert found.facility_id == other  # its 2026-01-01 beats the old version's 2025-03-01
    # A closed venue has no rows; the table is replaced, never appended.
    closed = session.get(Establishment, venue)
    assert closed is not None
    closed.operating_status = "closed"
    session.flush()
    refresh_venue_inspections(session, at=AT, refreshed_at=AT)
    assert venue_inspections(session, [venue]) == {}
    assert (
        session.scalar(
            select(func.count())
            .select_from(VenueInspection)
            .where(VenueInspection.venue_id == venue)
        )
        == 0
    )


def test_other_namespaces_and_unscored_records_show_nothing(session: Session) -> None:
    venue = _venue(session)
    token = uuid4().hex
    foreign = persist_source_record_observation(
        session,
        BronzeObservation(
            source_namespace=f"other-{token}",
            source_kind="fixture",
            external_key=token,
            observed_at=AT,
            content_hash=f"sha256:{token}",
            source_payload={
                "id": token,
                "facility_id": "1",
                "inspections": [_row("1", "X", "11/05/2026", "90", "5")],
            },
            evidence_locator="$.id",
            source_url=f"https://{token}.example.test/x",
            capture_content_hash=f"sha256:{token}",
        ),
    )
    _attach(session, venue, foreign)
    _attach(session, venue, _aph(session, [_row("u", "X", "11/05/2026", "", "6")]))
    refresh_venue_inspections(session, at=AT, refreshed_at=AT)
    assert venue_inspections(session, [venue]) == {}


def test_api_serves_the_latest_score_history_and_null(client: TestClient, session: Session) -> None:
    scored = _venue(session)
    plain = _venue(session)
    fid = uuid4().hex[:12]
    _attach(
        session,
        scored,
        _aph(
            session,
            [
                _row(fid, "X", "03/01/2025", "64", "1"),
                _row(fid, "X", "03/15/2025", "92", "2", process="Follow-Up Inspection"),
                _row(fid, "X", "11/05/2026", "96", "3"),
            ],
            fid=fid,
        ),
    )
    refresh_venue_inspections(session, at=AT, refreshed_at=AT)
    body = client.get(f"/v1/venues/{scored}").json()
    assert body["inspection"] == {
        "score": 96,
        "inspected_on": "2026-11-05",
        "kind": "routine",
        "history": [
            {"inspected_on": "2026-11-05", "score": 96, "kind": "routine"},
            {"inspected_on": "2025-03-15", "score": 92, "kind": "follow_up"},
            {"inspected_on": "2025-03-01", "score": 64, "kind": "routine"},
        ],
        "as_of": "2026-12-02T00:00:00Z",
        "source": "Austin Public Health (City of Austin, Texas - data.austintexas.gov)",
        "source_url": "https://data.austintexas.gov/d/ecmv-9xxi",
    }
    assert client.get(f"/v1/venues/{plain}").json()["inspection"] is None
    listed = client.get("/v1/venues", params={"organization": body["organization_id"]}).json()
    assert [row["inspection"]["score"] for row in listed["items"]] == [96]


def test_inspection_migration_roundtrip(historical_database_engine: Engine) -> None:
    migrate("upgrade", "head")
    migrate("downgrade", "9b1e5d3c7a20")
    with historical_database_engine.connect() as conn:
        assert conn.scalar(text("SELECT to_regclass('gold.venue_inspection')")) is None
    migrate("upgrade", "head")
    with historical_database_engine.connect() as conn:
        assert conn.scalar(text("SELECT to_regclass('gold.venue_inspection')")) is not None
