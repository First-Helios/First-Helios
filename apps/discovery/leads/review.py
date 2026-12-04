"""Build the inspection-lead review CSV from staged sources.

Outputs under the work directory:

* ``cohort.csv`` — every facility inspected in the window with its cohort stage.
  Frozen on first run so the original cohort stays identifiable; later runs
  recompute it and report drift in ``summary.json`` instead of replacing it.
* ``review.csv`` — one row per address-absent facility (geocoded leads plus the
  excluded rows), with proposal, evidence and reviewer columns.
* ``candidates.csv`` — every non-weak (facility, candidate) pair with features.
* ``decisions.csv`` — the reviewer ledger. Reviewer columns edited in
  ``review.csv`` are harvested into it on every run and written back.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

import duckdb

from apps.discovery.leads.match import (
    DISPOSITIONS,
    NEAR_M,
    NEARBY_NAME_M,
    Candidate,
    Lead,
    PairScore,
    Proposal,
    propose,
    public_name,
    score_pair,
)
from apps.discovery.leads.stage import load_manifest, sql_str
from apps.discovery.leads.text import (
    _GENERIC,
    OUT_OF_BUSINESS,
    base_name,
    category_kind,
    classify_url,
    clean_display_name,
    facility_kind,
    name_tokens,
    normalize_phone,
    parse_address,
    split_prefixes,
    url_host,
)
from apps.discovery.overture import MetroBbox

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

REVIEWER_FIELDS = (
    "reviewer_disposition",
    "reviewer_venue_id",
    "reviewer_public_name",
    "reviewer_notes",
    "reviewed_by",
    "reviewed_at",
)
REVIEW_FIELDS = (
    "facility_id",
    "cohort_stage",
    "original_name",
    "original_address",
    "original_zip",
    "latest_inspection_date",
    "latest_inspection_id",
    "latest_score",
    "latest_process",
    "latitude",
    "longitude",
    "facility_kind",
    "kind_evidence",
    "parent_facility_id",
    "shared_site",
    "proposed_public_name",
    "candidate_venue_id",
    "candidate_source_ids",
    "website",
    "website_source",
    "website_kind",
    "website_scope",
    "branch_url",
    "branch_url_status",
    "menu_url",
    "menu_url_status",
    "phone",
    "phone_source",
    "social",
    "match_evidence",
    "competing_candidates",
    "contradictions",
    "proposed_disposition",
    "review_reason",
    "sources_checked",
    "proposal_hash",
    "proposal_changed_since_review",
    *REVIEWER_FIELDS,
)
CANDIDATE_FIELDS = (
    "facility_id",
    "source",
    "source_id",
    "name",
    "address",
    "pair_class",
    "name_sim",
    "number_match",
    "street_match",
    "zip_match",
    "unit_conflict",
    "distance_m",
    "in_area",
    "chain",
    "closed",
    "phone",
    "website",
)
GRID = 0.005  # degrees; ~550 m north-south


@dataclass(frozen=True, slots=True)
class CohortParams:
    reference: date = date(2026, 12, 2)
    window_days: int = 365  # 2025-12-02 .. 2026-12-02 inclusive


# --- cohort --------------------------------------------------------------------


def compute_cohort(
    con: duckdb.DuckDBPyConnection,
    inspections: Path,
    catalog: Path,
    params: CohortParams,
    bbox: MetroBbox,
) -> list[dict[str, Any]]:
    """Latest in-window inspection per facility with the historical selector's stages.

    Historical selector (reproduces the previous pass: 4,687 / 1,283 / 1,260):
    leading digits of the inspection address (``^\\d+``, so "1303-1/2" -> 1303)
    plus the five-digit ZIP, absent from the (number, ZIP) pairs of current
    catalog addresses (``^\\d+\\s`` and the trailing ZIP). Ties on a date break by
    the larger InspectionID, then Facility ID.
    """
    start = date.fromordinal(params.reference.toordinal() - params.window_days)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE latest AS
        SELECT * FROM (
            SELECT "Facility ID" AS facility_id, "Restaurant Name" AS name, "Address" AS address,
                   "Zip Code" AS zip, strptime("Inspection Date", '%m/%d/%Y')::DATE AS inspected,
                   replace("InspectionID", ',', '')::BIGINT AS inspection_id, "Score" AS score,
                   "Process Description" AS process, try_cast(lat AS DOUBLE) AS lat,
                   try_cast(lng AS DOUBLE) AS lon
            FROM read_csv({sql_str(inspections)}, all_varchar = true)
        )
        WHERE inspected BETWEEN DATE {sql_str(start)} AND DATE {sql_str(params.reference)}
        QUALIFY row_number() OVER (
            PARTITION BY facility_id ORDER BY inspected DESC, inspection_id DESC) = 1
    """)
    con.execute(rf"""
        CREATE OR REPLACE TEMP TABLE catalog_keys AS
        SELECT DISTINCT regexp_extract(address, '^(\d+)\s', 1) AS num,
               regexp_extract(address, ',\s*(\d{{5}})(-\d{{4}})?\s*$', 1) AS zip5
        FROM read_parquet({sql_str(catalog)})
        WHERE catalog_status = 'current' AND regexp_matches(address, '^\d+\s')
    """)
    rows = con.execute(r"""
        SELECT l.*, regexp_extract(address, '^\s*(\d+)', 1) AS num, left(zip, 5) AS zip5
        FROM latest l ORDER BY facility_id
    """).fetchall()
    cols = [d[0] for d in con.description or []]
    keys = {tuple(r) for r in con.execute("SELECT num, zip5 FROM catalog_keys").fetchall()}
    out = []
    for raw in rows:
        r = dict(zip(cols, raw, strict=True))
        parseable = bool(r["num"]) and bool(re.fullmatch(r"\d{5}", r["zip5"] or ""))
        if not parseable:
            stage = "unparseable_address"
        elif (r["num"], r["zip5"]) in keys:
            stage = "address_in_catalog"
        elif r["lat"] is None or r["lon"] is None:
            stage = "excluded_no_coordinates"
        elif not (
            bbox.lat_min <= r["lat"] <= bbox.lat_max and bbox.lon_min <= r["lon"] <= bbox.lon_max
        ):
            stage = "excluded_out_of_bounds"
        else:
            stage = "lead"
        r["cohort_stage"] = stage
        out.append(r)
    return out


def freeze_cohort(
    work: Path, computed: list[dict[str, Any]]
) -> tuple[dict[str, str], dict[str, Any]]:
    """Return the frozen facility->stage map, writing it on first run; report drift."""
    path = work / "cohort.csv"
    current = {r["facility_id"]: r["cohort_stage"] for r in computed}
    if not path.exists():
        _write_csv(
            path,
            ("facility_id", "cohort_stage", "latest_inspection_date"),
            (
                {
                    "facility_id": r["facility_id"],
                    "cohort_stage": r["cohort_stage"],
                    "latest_inspection_date": r["inspected"].isoformat(),
                }
                for r in computed
            ),
        )
        return current, {"frozen_now": True, "changed": 0}
    with path.open(newline="") as fh:
        frozen = {row["facility_id"]: row["cohort_stage"] for row in csv.DictReader(fh)}
    changed = sorted(f for f in frozen.keys() | current.keys() if frozen.get(f) != current.get(f))
    return frozen, {"frozen_now": False, "changed": len(changed), "changed_examples": changed[:20]}


# --- candidates ----------------------------------------------------------------


def _name_key(name: str) -> str:
    return " ".join(name_tokens(name))


def _first(values: Any) -> str:
    if isinstance(values, list):
        return str(values[0]) if values else ""
    return str(values or "")


def _rings(raw: Any) -> tuple[list[tuple[float, float]], ...]:
    if not raw:
        return ()
    return tuple([(float(p["lon"]), float(p["lat"])) for p in ring if p] for ring in raw if ring)


def load_candidates(
    con: duckdb.DuckDBPyConnection, staged: Path, manifest: dict[str, Any], reference: date
) -> tuple[list[Candidate], list[str]]:
    """Every staged record as a Candidate; returns (candidates, sources used)."""

    def rows(sql: str) -> Iterator[dict[str, Any]]:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description or []]
        while batch := cur.fetchmany(20_000):
            for raw in batch:
                yield dict(zip(cols, raw, strict=True))

    overture = {
        r["gers_id"]: r
        for r in rows(
            f"SELECT gers_id, phones, socials, websites FROM read_parquet({sql_str(f'{staged}/overture.parquet')})"
        )
    }
    pending: list[Candidate] = []
    used = ["helios", "overture"]
    for r in rows(f"SELECT * FROM read_parquet({sql_str(f'{staged}/catalog.parquet')})"):
        gers = (r["gers_ids"] or "").split(";") if r["gers_ids"] else []
        ov = [overture[g] for g in gers if g in overture]
        phone = next((normalize_phone(_first(o["phones"])) for o in ov if o["phones"]), "")
        if not phone and r["phones_json"]:
            phone = normalize_phone(_first(json.loads(r["phones_json"].split(";")[0])))
        social = next((_first(o["socials"]) for o in ov if o["socials"]), "")
        address = r["address"] or ""
        zmatch = re.search(r"(\d{5})(?:-\d{4})?\s*$", address)
        pending.append(
            Candidate(
                "helios",
                str(r["venue_id"]),
                r["name"] or "",
                address,
                parse_address(address.split(",")[0], zmatch.group(1) if zmatch else ""),
                r["latitude"],
                r["longitude"],
                phone,
                r["website"] or "",
                social,
                "",
                r["catalog_status"] != "current",
                r["catalog_status"] if r["catalog_status"] != "current" else "",
                extra={
                    "gers_ids": ";".join(gers),
                    "menu_url": r["menu_url"] or "",
                    "menu_place_checked": "yes" if r["menu_place_checked"] else "",
                },
            )
        )
    if manifest.get("osm", {}).get("status") == "complete":
        used.append("osm")
        for r in rows(f"SELECT * FROM read_parquet({sql_str(f'{staged}/osm.parquet')})"):
            pending.append(osm_candidate(r))
    if manifest.get("permits", {}).get("status") == "complete":
        used.append("tabc")
        for r in rows(f"SELECT * FROM read_parquet({sql_str(f'{staged}/permits.parquet')})"):
            street = f"{r['address_number'] or ''} {r['address_text'] or ''}".strip()
            oob = r["out_of_business_date"]
            closed = oob is not None and oob <= reference
            pending.append(
                Candidate(
                    "tabc",
                    r["location_key"],
                    r["name"] or "",
                    f"{street}, {r['city'] or ''} {r['zip5'] or ''}".strip(),
                    parse_address(street, r["zip5"] or ""),
                    None,
                    None,
                    category=f"permit {r['tabc_permit']} naics {r['naics']}",
                    closed=closed,
                    closed_reason=f"out of business {oob}" if closed else "",
                    extra={
                        "tabc_permit": r["tabc_permit"] or "",
                        "permit_begin_date": str(r["permit_begin_date"] or ""),
                    },
                )
            )
    if manifest.get("fsq", {}).get("status") == "complete":
        used.append("fsq")
        for r in rows(f"SELECT * FROM read_parquet({sql_str(f'{staged}/fsq.parquet')})"):
            pending.append(fsq_candidate(r))
    return with_chain_flags(pending), used


def osm_candidate(r: dict[str, Any]) -> Candidate:
    """A staged ``osm.parquet`` row as a Candidate."""
    street = " ".join(x for x in (r["housenumber"], r["street"]) if x)
    if r["unit"]:
        street += f" Unit {r['unit']}"
    return Candidate(
        "osm",
        r["osm_ref"],
        r["name"] or "",
        f"{street}, {r['postcode'] or ''}".strip(", "),
        parse_address(street, r["postcode"] or ""),
        r["latitude"],
        r["longitude"],
        normalize_phone(r["phone"]),
        r["website"] or "",
        r["social"] or "",
        r["amenity"] or r["shop"] or r["cuisine"] or "",
        bool(r["disused"]),
        "osm disused/was tag" if r["disused"] else "",
        _rings(r["rings"]),
    )


def fsq_candidate(r: dict[str, Any]) -> Candidate:
    """A staged ``fsq.parquet`` row as a Candidate."""
    flags = set(r["unresolved_flags"] or [])
    closed = bool(r["date_closed"]) or bool(flags & {"closed", "doesnt_exist"})
    social = f"https://www.facebook.com/{r['facebook_id']}" if r["facebook_id"] else ""
    if not social and r["instagram"]:
        social = f"https://www.instagram.com/{r['instagram']}"
    return Candidate(
        "fsq",
        r["fsq_place_id"],
        r["name"] or "",
        f"{r['address'] or ''}, {r['locality'] or ''} {r['postcode'] or ''}".strip(", "),
        parse_address(r["address"] or "", r["postcode"] or ""),
        r["latitude"],
        r["longitude"],
        normalize_phone(r["tel"]),
        r["website"] or "",
        social,
        "; ".join(r["fsq_category_labels"] or [])[:200],
        closed,
        f"date_closed {r['date_closed']}"
        if r["date_closed"]
        else ", ".join(sorted(flags))
        if closed
        else "",
    )


def with_chain_flags(pending: list[Candidate]) -> list[Candidate]:
    """Chain flag: the same cleaned name at 3+ current catalog venues or 4+ Foursquare places."""
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for c in pending:
        if not c.closed:
            counts[c.source][_name_key(c.name)] += 1
    chains = {k for k, n in counts["helios"].items() if n >= 3} | {
        k for k, n in counts["fsq"].items() if n >= 4
    }
    return [
        Candidate(
            c.source,
            c.source_id,
            c.name,
            c.address_raw,
            c.address,
            c.lat,
            c.lon,
            c.phone,
            c.website,
            c.social,
            c.category,
            c.closed,
            c.closed_reason,
            c.rings,
            _name_key(c.name) in chains,
            c.extra,
        )
        for c in pending
    ]


class CandidateIndex:
    """Grid and address blocking over candidates."""

    def __init__(self, candidates: Iterable[Candidate]) -> None:
        self.grid: dict[tuple[int, int], list[Candidate]] = defaultdict(list)
        self.by_number: dict[str, list[Candidate]] = defaultdict(list)
        self.tokens: dict[int, frozenset[str]] = {}
        for c in candidates:
            if c.lat is not None and c.lon is not None:
                self.grid[(math.floor(c.lat / GRID), math.floor(c.lon / GRID))].append(c)
            if c.address.number:
                self.by_number[c.address.number].append(c)
            self.tokens[id(c)] = frozenset(name_tokens(c.name)) - _GENERIC

    def block(self, lead: Lead, *, near_only: bool = False) -> list[Candidate]:
        """Candidates sharing the house number, or nearby; ``near_only`` drops the
        same-name search out to :data:`NEARBY_NAME_M`, which no strong pair needs."""
        seen: dict[int, Candidate] = {}
        lead_tokens = frozenset(name_tokens(lead.name)) - _GENERIC
        for c in self.by_number.get(lead.address.number, []):
            if c.address.zip5 == lead.address.zip5 or (lead.address.street and c.address.street):
                seen[id(c)] = c
        if lead.lat is not None and lead.lon is not None:
            cy, cx = math.floor(lead.lat / GRID), math.floor(lead.lon / GRID)
            near_cells = math.ceil((NEAR_M * 4) / 111_000 / GRID)
            far_cells = near_cells if near_only else math.ceil(NEARBY_NAME_M / 96_000 / GRID)
            for dy in range(-far_cells, far_cells + 1):
                for dx in range(-far_cells, far_cells + 1):
                    near = abs(dy) <= near_cells and abs(dx) <= near_cells
                    for c in self.grid.get((cy + dy, cx + dx), []):
                        if near or (lead_tokens & self.tokens[id(c)]):
                            seen[id(c)] = c
        return list(seen.values())


# --- facility groups -----------------------------------------------------------


def _site_key(address: str) -> str:
    return re.sub(r"\s+", " ", address.upper()).strip()


def facility_groups(facilities: list[dict[str, Any]]) -> tuple[dict[str, str], set[str]]:
    """(child facility -> parent facility, shared site keys) over in-window facilities.

    Facilities at one address whose names share a base after removing department
    suffixes form a group; the member whose cleaned name *is* the base (else the
    lowest ID) is the parent. A site with 3+ distinct base names is shared.
    """
    by_site: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in facilities:
        by_site[_site_key(f["address"])].append(f)
    parent: dict[str, str] = {}
    shared: set[str] = set()
    for site, members in by_site.items():
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for f in members:
            groups[_name_key(f["name"])].append(f)
        if len(groups) >= 3:
            shared.add(site)
        for key, group in groups.items():
            if len(group) < 2 or not key:
                continue
            # Parent: the member with no department suffix, then the lowest numeric ID.
            ranked = sorted(
                group,
                key=lambda f: (
                    base_name(f["name"]) != clean_display_name(f["name"]),
                    len(f["facility_id"]),
                    f["facility_id"],
                ),
            )
            head = ranked[0]["facility_id"]
            for f in group:
                if f["facility_id"] != head:
                    parent[f["facility_id"]] = head
    return parent, shared


# --- review rows ---------------------------------------------------------------

_SOURCE_PREF = {"helios": 0, "osm": 1, "fsq": 2, "tabc": 3}


def _host_scopes(candidates: list[Candidate]) -> dict[str, int]:
    """Distinct locations per website host, max over sources (brand hosts score high)."""
    per: dict[tuple[str, str], set[str]] = defaultdict(set)
    for c in candidates:
        host = url_host(c.website)
        if host and not c.closed:
            loc = (
                f"{round(c.lat, 3)},{round(c.lon, 3)}"
                if c.lat is not None and c.lon is not None
                else c.source_id
            )
            per[(c.source, host)].add(loc)
    scopes: dict[str, int] = defaultdict(int)
    for (_, host), locs in per.items():
        scopes[host] = max(scopes[host], len(locs))
    return scopes


def _source_ids(chosen: tuple[PairScore, ...]) -> str:
    ids: list[str] = []
    for p in sorted(
        chosen, key=lambda p: (_SOURCE_PREF[p.candidate.source], p.candidate.source_id)
    ):
        c = p.candidate
        if c.source == "helios":
            ids.append(f"helios:{c.source_id}")
            ids.extend(f"overture:{g}" for g in c.extra.get("gers_ids", "").split(";") if g)
        else:
            ids.append(f"{c.source}:{c.source_id}")
    return ";".join(dict.fromkeys(ids))


def build_row(
    fac: dict[str, Any],
    proposal: Proposal,
    *,
    kind: str,
    phrase: str,
    parent_id: str,
    shared: bool,
    scopes: dict[str, int],
    sources_checked: str,
) -> dict[str, Any]:
    chosen = sorted(proposal.chosen, key=lambda p: (_SOURCE_PREF[p.candidate.source], -p.name_sim))
    open_chosen = [p for p in chosen if not p.candidate.closed] or chosen
    if proposal.venue_id:
        venue = [
            p
            for p in chosen
            if p.candidate.source == "helios" and p.candidate.source_id == proposal.venue_id
        ]
        proposed_name = venue[0].candidate.name if venue else base_name(fac["name"])
    else:
        proposed_name = public_name(fac["name"], chosen, base_name(fac["name"]))
    website, website_source = next(
        (
            (p.candidate.website, f"{p.candidate.source}:{p.candidate.source_id}")
            for p in open_chosen
            if p.candidate.website
        ),
        ("", ""),
    )
    kind_url = classify_url(website)
    host = url_host(website)
    scope = (
        ""
        if not host
        else (
            "single_location_host"
            if scopes.get(host, 0) <= 1
            else f"shared_host({scopes[host]} locations)"
        )
    )
    branch_url, branch_status = "", ""
    if kind_url == "branch_path":
        branch_url, branch_status = website, "source_branch_path_unverified"
    elif scope == "single_location_host" and kind_url in {"brand_root", "site_page"}:
        branch_url, branch_status = website, "single_location_host_unverified"
    helios = next((p.candidate for p in open_chosen if p.candidate.source == "helios"), None)
    menu_url = helios.extra.get("menu_url", "") if helios and proposal.venue_id else ""
    menu_status = ""
    if menu_url:
        menu_status = (
            "helios_resolved_place_checked"
            if helios and helios.extra.get("menu_place_checked")
            else ("helios_resolved")
        )
        if menu_status == "helios_resolved_place_checked" and not branch_url:
            branch_status = "helios_menu_page_shows_this_address"
    phone, phone_source = next(
        (
            (p.candidate.phone, f"{p.candidate.source}:{p.candidate.source_id}")
            for p in open_chosen
            if p.candidate.phone
        ),
        ("", ""),
    )
    social = next((p.candidate.social for p in open_chosen if p.candidate.social), "")
    if not social and classify_url(website) == "social":
        social = website
    row = {
        "facility_id": fac["facility_id"],
        "cohort_stage": fac["cohort_stage"],
        "original_name": fac["name"],
        "original_address": fac["address"],
        "original_zip": fac["zip"],
        "latest_inspection_date": fac["inspected"].isoformat(),
        "latest_inspection_id": fac["inspection_id"],
        "latest_score": fac["score"],
        "latest_process": fac["process"],
        "latitude": fac["lat"] if fac["lat"] is not None else "",
        "longitude": fac["lon"] if fac["lon"] is not None else "",
        "facility_kind": kind,
        "kind_evidence": phrase,
        "parent_facility_id": parent_id,
        "shared_site": "yes" if shared else "",
        "proposed_public_name": proposed_name,
        "candidate_venue_id": proposal.venue_id,
        "candidate_source_ids": _source_ids(proposal.chosen),
        "website": website,
        "website_source": website_source,
        "website_kind": kind_url,
        "website_scope": scope,
        "branch_url": branch_url,
        "branch_url_status": branch_status,
        "menu_url": menu_url,
        "menu_url_status": menu_status,
        "phone": phone,
        "phone_source": phone_source,
        "social": social,
        "match_evidence": " | ".join(p.evidence() for p in chosen),
        "competing_candidates": " | ".join(
            p.evidence()
            for p in sorted(proposal.competing, key=lambda p: (-p.name_sim, p.distance_m or 1e9))[
                :6
            ]
        ),
        "contradictions": " | ".join(proposal.contradictions),
        "proposed_disposition": proposal.disposition,
        "review_reason": proposal.reason,
        "sources_checked": sources_checked,
    }
    digest = hashlib.sha256(
        json.dumps(
            [
                row["proposed_disposition"],
                row["candidate_venue_id"],
                row["candidate_source_ids"],
                row["proposed_public_name"],
                row["parent_facility_id"],
            ]
        ).encode()
    ).hexdigest()[:12]
    row["proposal_hash"] = digest
    return row


# --- reviewer ledger -------------------------------------------------------------


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path: Path, fields: Iterable[str], rows: Iterable[dict[str, Any]]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(fields), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def merge_decisions(work: Path, rows: list[dict[str, Any]]) -> dict[str, int]:
    """Carry reviewer decisions across reruns; returns ledger statistics.

    Reviewer columns edited in the previous ``review.csv`` update the ledger
    (``decisions.csv``), recording the proposal hash they were made against.
    Each new row gets its ledger decision back and a flag when the proposal it
    was made against has since changed.
    """
    ledger_path = work / "decisions.csv"
    ledger = {r["facility_id"]: r for r in _read_csv(ledger_path)}
    harvested = 0
    for prior in _read_csv(work / "review.csv"):
        decision = {f: (prior.get(f) or "").strip() for f in REVIEWER_FIELDS}
        if not any(decision.values()):
            continue
        entry = ledger.get(prior["facility_id"], {})
        if any(entry.get(f, "") != v for f, v in decision.items()):
            ledger[prior["facility_id"]] = {
                "facility_id": prior["facility_id"],
                **decision,
                "proposal_hash_at_review": prior.get("proposal_hash", ""),
            }
            harvested += 1
    for row in rows:
        decided = ledger.get(row["facility_id"])
        if decided:
            for f in REVIEWER_FIELDS:
                row[f] = decided.get(f, "")
            row["proposal_changed_since_review"] = (
                "yes" if decided.get("proposal_hash_at_review") != row["proposal_hash"] else ""
            )
    _write_csv(
        ledger_path,
        ("facility_id", *REVIEWER_FIELDS, "proposal_hash_at_review"),
        sorted(ledger.values(), key=lambda r: r["facility_id"]),
    )
    return {"ledger_decisions": len(ledger), "harvested_this_run": harvested}


# --- entry point -----------------------------------------------------------------


def build_review(
    work: Path, inspections: Path, params: CohortParams | None = None
) -> dict[str, Any]:
    params = params or CohortParams()
    bbox = MetroBbox.austin()
    staged = work / "staged"
    manifest = load_manifest(work)
    con = duckdb.connect()
    con.execute("SET enable_progress_bar = false")
    computed = compute_cohort(con, inspections, staged / "catalog.parquet", params, bbox)
    frozen, drift = freeze_cohort(work, computed)
    facilities = {r["facility_id"]: r for r in computed}
    candidates, used = load_candidates(con, staged, manifest, params.reference)
    index = CandidateIndex(candidates)
    scopes = _host_scopes(candidates)
    parents, shared_sites = facility_groups(computed)
    fsq_state = manifest.get("fsq", {}).get("status", "missing")
    sources_checked = ",".join(used) + ("" if "fsq" in used else f",fsq:{fsq_state}")

    review_ids = sorted(
        (
            f
            for f, stage in frozen.items()
            if stage in {"lead", "excluded_no_coordinates", "excluded_out_of_bounds"}
        ),
        key=lambda f: (len(f), f),
    )
    rows: list[dict[str, Any]] = []
    pair_rows: list[dict[str, Any]] = []
    for fid in review_ids:
        fac = dict(facilities[fid]) if fid in facilities else None
        if fac is None:
            continue  # facility left the inspection file; reported via cohort drift
        fac["cohort_stage"] = frozen[fid]
        lead = Lead(
            fid,
            fac["name"],
            fac["address"],
            parse_address(fac["address"], fac["zip"] or ""),
            fac["lat"],
            fac["lon"],
        )
        pairs = [score_pair(lead, c) for c in index.block(lead)]
        kept = [p for p in pairs if p.pair_class != "weak"]
        kind, phrase = facility_kind(fac["name"])
        if kind == "restaurant_or_unknown":
            located = [
                p.candidate.category
                for p in kept
                if p.pair_class == "strong"
                and not p.candidate.closed
                and p.candidate.source in {"osm", "fsq"}
            ]
            kind, phrase = category_kind(located) if category_kind(located)[0] else (kind, phrase)
        site = _site_key(fac["address"])
        colocated_helios = sum(
            1 for p in kept if p.pair_class == "colocated" and p.candidate.source == "helios"
        )
        shared = site in shared_sites or colocated_helios >= 2
        proposal = propose(
            kept,
            kind=kind,
            kind_phrase=phrase,
            cohort_stage=fac["cohort_stage"],
            out_of_business=OUT_OF_BUSINESS in split_prefixes(fac["name"])[0],
            parent_facility_id=parents.get(fid, ""),
            shared_site=shared,
        )
        rows.append(
            build_row(
                fac,
                proposal,
                kind=kind,
                phrase=phrase,
                parent_id=parents.get(fid, ""),
                shared=shared,
                scopes=scopes,
                sources_checked=sources_checked,
            )
        )
        for p in sorted(kept, key=lambda p: (-p.name_sim, p.distance_m or 1e9)):
            c = p.candidate
            pair_rows.append(
                {
                    "facility_id": fid,
                    "source": c.source,
                    "source_id": c.source_id,
                    "name": c.name,
                    "address": c.address_raw,
                    "pair_class": p.pair_class,
                    "name_sim": p.name_sim,
                    "number_match": p.number_match,
                    "street_match": p.street,
                    "zip_match": p.zip_match,
                    "unit_conflict": p.unit_conflict,
                    "distance_m": "" if p.distance_m is None else round(p.distance_m, 1),
                    "in_area": p.in_area,
                    "chain": c.chain,
                    "closed": c.closed_reason if c.closed else "",
                    "phone": c.phone,
                    "website": c.website,
                }
            )
    ledger = merge_decisions(work, rows)
    order = {d: i for i, d in enumerate(DISPOSITIONS)}
    rows.sort(
        key=lambda r: (
            order.get(r["proposed_disposition"], 99),
            len(r["facility_id"]),
            r["facility_id"],
        )
    )
    _write_csv(work / "review.csv", REVIEW_FIELDS, rows)
    _write_csv(work / "candidates.csv", CANDIDATE_FIELDS, pair_rows)
    stages: dict[str, int] = defaultdict(int)
    for stage in frozen.values():
        stages[stage] += 1
    dispositions: dict[str, int] = defaultdict(int)
    for r in rows:
        dispositions[r["proposed_disposition"]] += 1
    summary = {
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "reference_date": params.reference.isoformat(),
        "window": [
            date.fromordinal(params.reference.toordinal() - params.window_days).isoformat(),
            params.reference.isoformat(),
        ],
        "facilities_in_window": len(frozen),
        "cohort_stages": dict(sorted(stages.items())),
        "address_absent": stages["lead"]
        + stages["excluded_no_coordinates"]
        + stages["excluded_out_of_bounds"],
        "cohort_drift": drift,
        "sources_checked": sources_checked,
        "catalog": {k: v for k, v in manifest.get("catalog", {}).items() if k != "inputs"},
        "review_rows": len(rows),
        "dispositions": dict(sorted(dispositions.items(), key=lambda kv: -kv[1])),
        "candidate_pairs": len(pair_rows),
        **ledger,
    }
    (work / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary
