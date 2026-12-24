"""Match catalog venues to staged Foursquare/OSM records, then assign them (ADR-0032 Am 1).

``match-catalog`` reads the target database's current Establishments in a READ ONLY
transaction and the staged ``fsq.parquet``/``osm.parquet``, applies the base §2 strong
rule (name >= 0.85; an address match, inside the OSM area, or <= 75 m; chains <= 40 m),
and writes a reviewable CSV. It writes nothing to the database.

``assign-catalog`` reads that CSV (a reviewer may delete rows first), persists each
``assign`` row's record in its §1 namespace and assigns it to the venue
(:func:`apps.discovery.leads.ingest.persist_and_assign`). The resolver then tries the
record's website after the venue's own (``resolve_urls``).

Decisions in the CSV:

* ``assign``: the only open strong record of its source for the venue, and strong for
  no other venue.
* ``ambiguous_venue``: the venue has two or more open strong records from one source,
  so it gets none of them (Amendment 1 decision 1).
* ``ambiguous_record``: the record is strong for two or more venues; a record can
  resolve to one Subject only, so none gets it.
* ``closed_record``: the record is marked closed (Foursquare ``date_closed`` or a
  closed/doesn't-exist flag, OSM ``disused:``/``was:``, APH ``OOB -``), so its website
  is not a seed and its inspections are not shown.

``match-inspections`` and ``assign-inspections`` (ADR-0036) do the same for Austin
Public Health facilities, read straight from the inspection CSV: every inspection of
an ``assign`` row's facility goes into ``aph-food-inspection``, and Gold serves the
venue's scores (``packages.helios_core.gold.inspections``). Only they also drop a pair
whose facility is the venue's host or another business (:func:`match_inspections`).
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
from sqlalchemy import create_engine, select, text

from apps.discovery.leads.bronze import (
    APH_LOCATOR,
    FSQ_LOCATOR,
    NAMESPACES,
    OSM_LOCATOR,
    _rows,
    aph_payloads,
    bronze_observation,
    fsq_payloads,
    osm_payloads,
)
from apps.discovery.leads.ingest import persist_and_assign
from apps.discovery.leads.match import (
    CHAIN_NEAR_M,
    NEAR_M,
    Candidate,
    Lead,
    PairScore,
    score_pair,
)
from apps.discovery.leads.review import (
    CandidateIndex,
    fsq_candidate,
    osm_candidate,
    with_chain_flags,
)
from apps.discovery.leads.stage import _CATALOG_SQL, sql_str
from apps.discovery.leads.text import (
    OUT_OF_BUSINESS,
    names_differ_by_a_word,
    names_only_the_host,
    parse_address,
    split_prefixes,
)
from packages.helios_core.identity.models import SubjectCurrentness
from packages.helios_core.identity.normalize import haversine_m

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from sqlalchemy.orm import Session

    from packages.helios_core.provenance.contracts import BronzeObservation

SOURCES = ("fsq", "osm")
MATCH_METHOD = "leads-catalog-strong-match"
# The Foursquare OS Places release prefix (the bucket's layout, which the local copy
# under var/Data mirrors) and the Geofabrik directory of the dated Texas extract.
FSQ_RELEASE_URL = "s3://fsq-os-places-us-east-1/release/dt={dt}/places/parquet/"
MATCH_FIELDS = (
    "venue_id",
    "venue_name",
    "venue_address",
    "venue_website",
    "source",
    "namespace",
    "external_key",
    "source_name",
    "source_address",
    "name_score",
    "distance_m",
    "rule",
    "chain",
    "website",
    "closed_reason",
    "decision",
    "evidence",
)


@dataclass(frozen=True, slots=True)
class CatalogVenue:
    venue_id: int
    name: str
    address: str
    lat: float | None
    lon: float | None
    website: str = ""


# The resolver's current website per GERS key (reviewer context in the CSV). The record
# is assigned to the venue's Organization, so the catalog query's Establishment join
# doesn't reach it.
_WEBSITES_SQL = """
SELECT DISTINCT ON (r.external_key) r.external_key, v.source_payload->>'website'
FROM bronze.source_record r
JOIN bronze.source s ON s.id = r.source_id AND s.namespace = 'website-resolution'
JOIN bronze.source_record_version v ON v.source_record_id = r.id
ORDER BY r.external_key, v.observed_at DESC, v.id DESC
"""


def read_catalog(database_url: str) -> list[CatalogVenue]:
    """The current Establishments, read in a READ ONLY transaction (the leads catalog query)."""
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            rows = [dict(r._mapping) for r in conn.execute(text(_CATALOG_SQL))]
            websites = dict(conn.execute(text(_WEBSITES_SQL)).tuples().all())
    finally:
        engine.dispose()
    return [
        CatalogVenue(
            int(r["venue_id"]),
            r["name"] or "",
            r["address"] or "",
            r["latitude"],
            r["longitude"],
            next(
                (websites[g] for g in (r["gers_ids"] or "").split(";") if websites.get(g)),
                "",
            ),
        )
        for r in rows
        if r["catalog_status"] == "current"
    ]


def _lead(venue: CatalogVenue) -> Lead:
    zmatch = re.search(r"(\d{5})(?:-\d{4})?\s*$", venue.address)
    return Lead(
        str(venue.venue_id),
        venue.name,
        venue.address,
        parse_address(venue.address.split(",")[0], zmatch.group(1) if zmatch else ""),
        venue.lat,
        venue.lon,
    )


def _rule(pair: PairScore) -> str:
    if pair.address_match:
        return "address"
    if pair.in_area:
        return "inside_osm_area"
    return f"within_{int(CHAIN_NEAR_M if pair.candidate.chain else NEAR_M)}m"


def _row(venue: CatalogVenue, pair: PairScore, decision: str) -> dict[str, str]:
    c = pair.candidate
    return {
        "venue_id": str(venue.venue_id),
        "venue_name": venue.name,
        "venue_address": venue.address,
        "venue_website": venue.website,
        "source": c.source,
        "namespace": NAMESPACES[c.source][0],
        "external_key": c.source_id,
        "source_name": c.name,
        "source_address": c.address_raw,
        "name_score": f"{pair.name_sim:.2f}",
        "distance_m": "" if pair.distance_m is None else f"{pair.distance_m:.0f}",
        "rule": _rule(pair),
        "chain": "yes" if c.chain else "",
        "website": c.website,
        "closed_reason": c.closed_reason,
        "decision": decision,
        "evidence": pair.evidence(),
    }


def _could_be_strong(lead: Lead, cand: Candidate) -> bool:
    """A cheap pre-filter: a strong pair needs a shared house number (for an address
    match), an OSM area (to contain the venue) or <= 75 m; :func:`score_pair` decides."""
    if lead.address.number and lead.address.number == cand.address.number:
        return True
    if cand.rings:
        return True
    if lead.lat is None or lead.lon is None or cand.lat is None or cand.lon is None:
        return False
    return haversine_m(lead.lat, lead.lon, cand.lat, cand.lon) <= NEAR_M


def match_catalog(
    venues: Iterable[CatalogVenue],
    candidates: Iterable[Candidate],
    sources: tuple[str, ...] = SOURCES,
    *,
    another_business: Callable[[str, str], bool] | None = None,
) -> list[dict[str, str]]:
    """Every strong (venue, ``sources`` record) pair with its decision (module docstring).

    ``candidates`` carry their chain flags (:func:`with_chain_flags`). A pair whose names
    (venue's, record's) ``another_business`` accepts is dropped before any decision.
    """
    index = CandidateIndex(c for c in candidates if c.source in sources)
    pending: list[tuple[CatalogVenue, PairScore, str]] = []
    for venue in venues:
        lead = _lead(venue)
        strong = sorted(
            (
                p
                for c in index.block(lead, near_only=True)
                if _could_be_strong(lead, c)
                and (p := score_pair(lead, c)).pair_class == "strong"
                and not (another_business and another_business(venue.name, c.name))
            ),
            key=lambda p: (p.candidate.source, -p.name_sim, p.candidate.source_id),
        )
        for source in sources:
            mine = [p for p in strong if p.candidate.source == source]
            open_count = sum(not p.candidate.closed for p in mine)
            for pair in mine:
                if pair.candidate.closed:
                    decision = "closed_record"
                elif open_count > 1:
                    decision = "ambiguous_venue"
                else:
                    decision = "assign"
                pending.append((venue, pair, decision))
    claims = Counter(
        (p.candidate.source, p.candidate.source_id) for _, p, d in pending if d == "assign"
    )
    rows = [
        _row(
            venue,
            pair,
            "ambiguous_record"
            if decision == "assign"
            and claims[(pair.candidate.source, pair.candidate.source_id)] > 1
            else decision,
        )
        for venue, pair, decision in pending
    ]
    return sorted(rows, key=lambda r: (int(r["venue_id"]), r["source"], r["external_key"]))


def _staged_rows(con: duckdb.DuckDBPyConnection, staged: Path, source: str) -> list[dict[str, Any]]:
    cur = con.execute(f"SELECT * FROM read_parquet({sql_str(f'{staged}/{source}.parquet')})")
    cols = [d[0] for d in cur.description or []]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def check_staged(staged: Path, manifest: dict[str, Any]) -> None:
    """Each staged file is complete and has the row count its manifest records."""
    con = duckdb.connect()
    for source in SOURCES:
        entry = manifest.get(source, {})
        if entry.get("status") != "complete":
            raise SystemExit(f"staged {source} is not complete in manifest.json")
        path = staged / f"{source}.parquet"
        found = con.execute(f"SELECT count(*) FROM read_parquet({sql_str(path)})").fetchone()
        if found is None or found[0] != entry.get("rows"):
            raise SystemExit(
                f"{path}: {found[0] if found else 0} rows, manifest.json says {entry.get('rows')}"
            )


def run_match_catalog(
    database_url: str, staged: Path, manifest: dict[str, Any], out: Path
) -> dict[str, Any]:
    """Write ``out`` (the match CSV) and return its counts; no database writes."""
    check_staged(staged, manifest)
    venues = read_catalog(database_url)
    con = duckdb.connect()
    con.execute("SET enable_progress_bar = false")
    external = [fsq_candidate(r) for r in _staged_rows(con, staged, "fsq")] + [
        osm_candidate(r) for r in _staged_rows(con, staged, "osm")
    ]
    rows = match_catalog(venues, _with_catalog_chains(venues, external, SOURCES))
    _write_matches(out, rows)
    assigned = [r for r in rows if r["decision"] == "assign"]
    return {
        **_match_summary(venues, rows, out),
        "assign_with_website": sum(bool(r["website"]) for r in assigned),
    }


def _with_catalog_chains(
    venues: list[CatalogVenue], external: list[Candidate], sources: tuple[str, ...]
) -> list[Candidate]:
    """``external`` with chain flags; the counts take the current catalog venues as the
    leads review does."""
    catalog = [
        Candidate("helios", str(v.venue_id), v.name, v.address, _lead(v).address, None, None)
        for v in venues
    ]
    return [c for c in with_chain_flags(catalog + external) if c.source in sources]


def _write_matches(out: Path, rows: list[dict[str, str]]) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(MATCH_FIELDS))
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(out)


def _match_summary(
    venues: list[CatalogVenue], rows: list[dict[str, str]], out: Path
) -> dict[str, Any]:
    decisions = Counter(f"{r['source']}:{r['decision']}" for r in rows)
    return {
        "venues": len(venues),
        "pairs": dict(sorted(decisions.items())),
        "venues_with_assign": len({r["venue_id"] for r in rows if r["decision"] == "assign"}),
        "out": str(out),
    }


def snapshot(manifest: dict[str, Any], source: str) -> tuple[datetime, str]:
    """The staged source's snapshot date (``observed_at``) and release endpoint."""
    names = [str(i["path"]) for i in manifest[source]["inputs"]]
    if source == "fsq":
        found = next((m for n in names if (m := re.search(r"/dt=(\d{4}-\d{2}-\d{2})/", n))), None)
        if found is None:
            raise SystemExit("manifest.json names no Foursquare dt= release")
        day = date.fromisoformat(found.group(1))
        url = FSQ_RELEASE_URL.format(dt=day.isoformat())
    else:
        name = Path(names[0]).name
        found = re.fullmatch(r"[a-z-]+-(\d{2})(\d{2})(\d{2})\.osm\.pbf", name)
        if found is None:
            raise SystemExit(f"OSM extract name {name!r} has no Geofabrik YYMMDD date")
        day = date(2000 + int(found.group(1)), int(found.group(2)), int(found.group(3)))
        url = NAMESPACES["osm"][2].rsplit("/", 1)[0] + "/" + name
    return datetime(day.year, day.month, day.day, tzinfo=UTC), url


def assign_catalog(
    session: Session,
    rows: Iterable[dict[str, str]],
    *,
    staged: Path,
    manifest: dict[str, Any],
    decided_at: datetime,
    batch_size: int = 200,
    on_batch: Callable[[], None] | None = None,
) -> dict[str, int]:
    """Persist and assign every ``assign`` row's record; returns outcome counts. Flushes."""
    wanted = [r for r in rows if r["decision"] == "assign" and r["source"] in SOURCES]
    con = duckdb.connect()
    payloads = {
        "fsq": fsq_payloads(
            con, staged, {r["external_key"] for r in wanted if r["source"] == "fsq"}
        ),
        "osm": osm_payloads(
            con, staged, {r["external_key"] for r in wanted if r["source"] == "osm"}
        ),
    }
    snapshots = {source: snapshot(manifest, source) for source in SOURCES}
    locators = {"fsq": FSQ_LOCATOR, "osm": OSM_LOCATOR}

    def observation(row: dict[str, str]) -> BronzeObservation | None:
        source, key = row["source"], row["external_key"]
        payload = payloads[source].get(key)
        if payload is None:
            return None
        observed_at, source_url = snapshots[source]
        return bronze_observation(source, key, payload, observed_at, locators[source], source_url)

    return _assign_rows(
        session,
        wanted,
        observation,
        decided_at=decided_at,
        batch_size=batch_size,
        on_batch=on_batch,
    )


def _assign_rows(
    session: Session,
    wanted: list[dict[str, str]],
    observation: Callable[[dict[str, str]], BronzeObservation | None],
    *,
    decided_at: datetime,
    batch_size: int,
    on_batch: Callable[[], None] | None,
) -> dict[str, int]:
    """Persist and assign each row's observation to its current venue; outcome counts."""
    counts: Counter[str] = Counter()
    for n, row in enumerate(wanted, 1):
        venue_id = int(row["venue_id"])
        obs = observation(row)
        if obs is None:
            counts["record_not_staged"] += 1
            continue
        current = session.scalar(
            select(SubjectCurrentness.is_current).where(SubjectCurrentness.subject_id == venue_id)
        )
        if current is not True:
            counts["venue_not_current"] += 1
            continue
        counts[
            persist_and_assign(
                session, obs, subject_id=venue_id, method=MATCH_METHOD, decided_at=decided_at
            )
        ] += 1
        if on_batch is not None and n % batch_size == 0:
            on_batch()
    return dict(sorted(counts.items()))


# --- APH inspections for catalog venues (ADR-0036) ------------------------------

APH_SOURCES = ("aph",)
APH_DATASET_URL = NAMESPACES["aph"][2]
APH_CLOSED_REASON = "aph_out_of_business"


def aph_snapshot(inspections_csv: Path) -> datetime:
    """The export date in ``Food_Establishment_Inspection_Scores_YYYYMMDD.csv`` (``observed_at``)."""
    found = re.search(r"_(\d{4})(\d{2})(\d{2})\.csv$", inspections_csv.name)
    if found is None:
        raise SystemExit(f"{inspections_csv.name}: no _YYYYMMDD export date in the file name")
    return datetime(int(found.group(1)), int(found.group(2)), int(found.group(3)), tzinfo=UTC)


def catalog_towns(venues: Iterable[CatalogVenue]) -> frozenset[str]:
    """The town field of catalog addresses ("..., Sunset Valley, US-TX, 78745"), lowercased."""
    return frozenset(
        m.group(1).strip().lower()
        for v in venues
        if (m := re.search(r",\s*([A-Za-z][A-Za-z .'-]*),\s*(?:US-)?TX\b", v.address))
    )


def aph_street(address: str, towns: frozenset[str]) -> str:
    """The street line of an APH address ("5207 Brodie Ln Ste 300 Sunset Valley, TX 78745").

    APH writes the town after the street with no comma. The record is the candidate
    side of :func:`score_pair`, whose street score counts the candidate's tokens found
    in the venue's street line, so a town left in would count against the match. The
    longest catalog town that ends the line is removed; an unknown town stays.
    """
    line = re.split(r",\s*TX\b", address, maxsplit=1)[0].strip()
    lowered = line.lower()
    for town in sorted(towns, key=len, reverse=True):
        if lowered.endswith(" " + town):
            return line[: -len(town)].strip()
    return line


_OOB_ANYWHERE = re.compile(r"^\s*OOB\b|\bOOB\s*$", re.IGNORECASE)


def aph_out_of_business(name: str) -> bool:
    """APH's out-of-business mark: the ``OOB -`` prefix, or ``OOB`` written without the
    spaced hyphen ("OOB Jason's Deli", "OOB-Deep Purpl") or at the end ("... - OOB")."""
    return OUT_OF_BUSINESS in split_prefixes(name)[0] or bool(_OOB_ANYWHERE.search(name))


def aph_candidates(
    con: duckdb.DuckDBPyConnection, inspections_csv: Path, towns: frozenset[str]
) -> list[Candidate]:
    """Every APH facility as a Candidate, from its latest row (date, then InspectionID).

    A facility marked out of business (:func:`aph_out_of_business`) is closed. ``towns`` (:func:`catalog_towns`) are cut from the
    end of the street line (:func:`aph_street`).
    """
    rows = _rows(
        con,
        f"""
        SELECT * FROM (
            SELECT "Facility ID" AS facility_id, "Restaurant Name" AS name,
                   "Address" AS address, "Zip Code" AS zip,
                   try_cast(lat AS DOUBLE) AS lat, try_cast(lng AS DOUBLE) AS lon,
                   try_strptime("Inspection Date", '%m/%d/%Y') AS inspected,
                   try_cast(replace("InspectionID", ',', '') AS BIGINT) AS inspection_id
            FROM read_csv({sql_str(inspections_csv)}, all_varchar = true)
            WHERE coalesce("Facility ID", '') <> ''
        )
        QUALIFY row_number() OVER (
            PARTITION BY facility_id ORDER BY inspected DESC NULLS LAST,
            inspection_id DESC NULLS LAST) = 1
        ORDER BY facility_id
    """,
    )
    out = []
    for r in rows:
        closed = aph_out_of_business(r["name"] or "")
        out.append(
            Candidate(
                "aph",
                r["facility_id"],
                r["name"] or "",
                r["address"] or "",
                parse_address(aph_street(r["address"] or "", towns), r["zip"] or ""),
                r["lat"],
                r["lon"],
                closed=closed,
                closed_reason=APH_CLOSED_REASON if closed else "",
            )
        )
    return out


def match_inspections(
    venues: list[CatalogVenue], facilities: list[Candidate]
) -> list[dict[str, str]]:
    """:func:`match_catalog` for APH facilities, minus the pairs whose facility is the
    venue's host or another business (ADR-0036 Amendment 1): a wrong score is worse
    than none, and nothing checks a score after the match."""
    towns = catalog_towns(venues)
    return match_catalog(
        venues,
        _with_catalog_chains(venues, facilities, APH_SOURCES),
        APH_SOURCES,
        another_business=lambda venue, facility: (
            names_only_the_host(venue, facility, towns) or names_differ_by_a_word(venue, facility)
        ),
    )


def run_match_inspections(database_url: str, inspections_csv: Path, out: Path) -> dict[str, Any]:
    """Write ``out`` (APH facility x catalog venue strong pairs) and its counts; no writes."""
    aph_snapshot(inspections_csv)  # fail before reading anything when the name has no date
    venues = read_catalog(database_url)
    con = duckdb.connect()
    con.execute("SET enable_progress_bar = false")
    external = aph_candidates(con, inspections_csv, catalog_towns(venues))
    rows = match_inspections(venues, external)
    _write_matches(out, rows)
    return {**_match_summary(venues, rows, out), "facilities": len(external)}


def assign_inspections(
    session: Session,
    rows: Iterable[dict[str, str]],
    *,
    inspections_csv: Path,
    decided_at: datetime,
    batch_size: int = 200,
    on_batch: Callable[[], None] | None = None,
) -> dict[str, int]:
    """Persist each ``assign`` row's APH facility (every inspection in the file) in
    ``aph-food-inspection`` and assign it to the venue. Flushes."""
    wanted = [r for r in rows if r["decision"] == "assign" and r["source"] == "aph"]
    observed_at = aph_snapshot(inspections_csv)
    payloads = aph_payloads(
        duckdb.connect(),
        inspections_csv=inspections_csv,
        keys={r["external_key"] for r in wanted},
    )

    def observation(row: dict[str, str]) -> BronzeObservation | None:
        payload = payloads.get(row["external_key"])
        if payload is None:
            return None
        return bronze_observation(
            "aph", row["external_key"], payload, observed_at, APH_LOCATOR, APH_DATASET_URL
        )

    return _assign_rows(
        session,
        wanted,
        observation,
        decided_at=decided_at,
        batch_size=batch_size,
        on_batch=on_batch,
    )
