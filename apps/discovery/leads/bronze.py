"""Stage Bronze-shaped observations and a promotion plan from a built review.

Writes ``bronze/<namespace>.jsonl`` (one ``BronzeObservation`` per line, the
same fields and ``sha256:`` content hash the Overture pipeline uses) and
``promotion_plan.csv``. Nothing is persisted to a database: the namespaces and
promotion rules are proposed in the leads ADR and wait for its acceptance.

Every line is round-tripped through ``BronzeObservation`` and its hash is
recomputed, so a staged file that would be rejected fails here first.
"""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

import duckdb

from apps.discovery.leads.stage import Inputs, sql_str
from packages.helios_core.provenance.contracts import BronzeObservation

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

NAMESPACES = {
    "aph": (
        "aph-food-inspection",
        "facility_inspection",
        "https://data.austintexas.gov/d/ecmv-9xxi",
    ),
    "tabc": ("tx-mixed-beverage-permit", "permit_location", "https://data.texas.gov/d/8f4g-cpk9"),
    "osm": (
        "openstreetmap",
        "poi_snapshot",
        "https://download.geofabrik.de/north-america/us/texas.html",
    ),
    "fsq": (
        "foursquare-os-places",
        "poi_snapshot",
        "https://docs.foursquare.com/data-products/docs/access-fsq-os-places",
    ),
}
PLAN_FIELDS = (
    "facility_id",
    "disposition",
    "decided_by",
    "action",
    "venue_id",
    "mint_from",
    "assign_records",
    "evidence",
    "blocked_reason",
)


def _sha(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def bronze_observation(
    source: str,
    key: str,
    payload: dict[str, Any],
    observed_at: datetime,
    locator: str,
    source_url: str,
) -> BronzeObservation:
    """One record's observation in its §1 namespace: JSON-normalized payload, ``sha256:`` hash."""
    namespace, kind, _ = NAMESPACES[source]
    payload_json = json.dumps(payload, sort_keys=True, default=str)
    content_hash = _sha(payload_json)
    return BronzeObservation(
        source_namespace=namespace,
        source_kind=kind,
        external_key=key.strip(),
        observed_at=observed_at,
        content_hash=content_hash,
        source_payload=json.loads(payload_json),
        evidence_locator=locator,
        source_url=source_url,
        capture_content_hash=content_hash,
    )


def _observation(
    source: str,
    key: str,
    payload: dict[str, Any],
    observed_at: datetime,
    locator: str,
    release: str,
) -> dict[str, Any]:
    obs = bronze_observation(source, key, payload, observed_at, locator, release)
    return {
        "source_namespace": obs.source_namespace,
        "source_kind": obs.source_kind,
        "external_key": obs.external_key,
        "observed_at": obs.observed_at.isoformat(),
        "content_hash": obs.content_hash,
        "capture_content_hash": obs.capture_content_hash,
        "evidence_locator": obs.evidence_locator,
        "source_url": obs.source_url,
        "source_payload": obs.source_payload,
    }


def _rows(
    con: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None
) -> list[dict[str, Any]]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description or []]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


OSM_LOCATOR = "$['tags']['name']"
FSQ_LOCATOR = "$['name','address']"
APH_LOCATOR = "$['latest']['Restaurant Name','Address','lat','lng']"


def aph_payloads(
    con: duckdb.DuckDBPyConnection, *, inspections_csv: Path, keys: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """The APH facilities' observation payloads, by Facility ID (ADR-0032 §1).

    Each holds every CSV row of the facility, oldest first (date, then InspectionID),
    as the source wrote it, and the last of them as ``latest``.
    """
    history: dict[str, list[dict[str, Any]]] = {}
    for r in _rows(
        con,
        f"""
        SELECT * FROM read_csv({sql_str(inspections_csv)}, all_varchar = true)
        WHERE "Facility ID" IN (SELECT unnest(?::VARCHAR[]))
        ORDER BY "Facility ID", strptime("Inspection Date", '%m/%d/%Y'), replace("InspectionID", ',', '')::BIGINT
    """,
        [sorted(keys)],
    ):
        history.setdefault(r["Facility ID"], []).append(r)
    return {
        fid: {"facility_id": fid, "latest": rows[-1], "inspections": rows}
        for fid, rows in sorted(history.items())
    }


def osm_payloads(
    con: duckdb.DuckDBPyConnection, staged: Path, keys: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """The staged OSM records' observation payloads (element fields and every tag), by ref."""
    out = {}
    for r in _rows(
        con,
        f"""
        SELECT osm_ref, osm_type, osm_id, latitude, longitude, is_area, tags_json
        FROM read_parquet({sql_str(f"{staged}/osm.parquet")}) WHERE osm_ref IN (SELECT unnest(?::VARCHAR[]))
        ORDER BY osm_ref
    """,
        [sorted(keys)],
    ):
        out[r["osm_ref"]] = {
            **{k: v for k, v in r.items() if k != "tags_json"},
            "tags": json.loads(r["tags_json"]),
        }
    return out


def fsq_payloads(
    con: duckdb.DuckDBPyConnection, staged: Path, keys: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """The staged Foursquare records' observation payloads (every staged field), by id."""
    return {
        r["fsq_place_id"]: r
        for r in _rows(
            con,
            f"""
            SELECT * FROM read_parquet({sql_str(f"{staged}/fsq.parquet")}) WHERE fsq_place_id IN (SELECT unnest(?::VARCHAR[]))
            ORDER BY fsq_place_id
        """,
            [sorted(keys)],
        )
    }


def _plan(row: dict[str, str]) -> dict[str, str]:
    """One promotion action per facility; a reviewer decision overrides the proposal."""
    disposition = row.get("reviewer_disposition") or row["proposed_disposition"]
    decided_by = "reviewer" if row.get("reviewer_disposition") else "proposal"
    venue = row.get("reviewer_venue_id") or row["candidate_venue_id"]
    ids = [i for i in row["candidate_source_ids"].split(";") if i]
    external = [i for i in ids if not i.startswith(("helios:", "overture:"))]
    aph = f"aph:{row['facility_id']}"
    plan = {
        "facility_id": row["facility_id"],
        "disposition": disposition,
        "decided_by": decided_by,
        "venue_id": venue,
        "evidence": row["match_evidence"],
        "mint_from": "",
        "assign_records": "",
        "blocked_reason": "",
    }
    if row.get("proposal_changed_since_review") == "yes":
        plan["blocked_reason"] = "proposal changed since the reviewer decided; re-review"
    if disposition == "existing_venue" and venue:
        plan["action"] = "assign_to_existing"
        plan["assign_records"] = ";".join([aph, *external])
    elif disposition == "promote_new_venue" or (
        decided_by == "reviewer" and disposition.startswith("promote")
    ):
        plan["action"] = "mint_establishment"
        plan["mint_from"] = next((i for i in external if i.startswith(("osm:", "fsq:"))), aph)
        plan["assign_records"] = ";".join([aph, *external])
        if decided_by == "proposal" and row["contradictions"]:
            plan["blocked_reason"] = (
                plan["blocked_reason"] or "contradictory evidence: " + row["contradictions"]
            )
    elif disposition.startswith(("exclude", "excluded", "public_no_menu", "attach_to_parent")):
        plan["action"] = "record_only"
        plan["assign_records"] = aph
    else:
        plan["action"] = "hold_for_review"
    return plan


def write_bronze_staging(work: Path, inputs: Inputs, reference: date) -> dict[str, Any]:
    review = list(csv.DictReader((work / "review.csv").open(newline="", encoding="utf-8")))
    staged = work / "staged"
    out = work / "bronze"
    out.mkdir(exist_ok=True)
    observed = datetime(reference.year, reference.month, reference.day, tzinfo=UTC)
    con = duckdb.connect()
    con.execute("SET enable_progress_bar = false")
    wanted: dict[str, set[str]] = {
        "aph": {r["facility_id"] for r in review},
        "tabc": set(),
        "osm": set(),
        "fsq": set(),
    }
    for r in review:
        for ref in r["candidate_source_ids"].split(";"):
            source, _, key = ref.partition(":")
            if source in {"tabc", "osm", "fsq"}:
                wanted[source].add(key)

    lines: dict[str, list[dict[str, Any]]] = {k: [] for k in wanted}
    for fid, payload in aph_payloads(
        con, inspections_csv=inputs.inspections, keys=wanted["aph"]
    ).items():
        lines["aph"].append(
            _observation("aph", fid, payload, observed, APH_LOCATOR, inputs.inspections.name)
        )
    if wanted["tabc"]:
        for r in _rows(
            con,
            f"""
            SELECT * FROM read_csv({sql_str(inputs.permits)}, all_varchar = true)
            WHERE "Taxpayer Number" || '-' || "Location Number" IN (SELECT unnest(?::VARCHAR[]))
            ORDER BY "Taxpayer Number", "Location Number"
        """,
            [sorted(wanted["tabc"])],
        ):
            key = f"{r['Taxpayer Number']}-{r['Location Number']}"
            lines["tabc"].append(
                _observation(
                    "tabc",
                    key,
                    r,
                    observed,
                    "$['Location Name','Location Address Number','Location Address Text']",
                    inputs.permits.name,
                )
            )
    if wanted["osm"]:
        for ref, payload in osm_payloads(con, staged, wanted["osm"]).items():
            lines["osm"].append(
                _observation("osm", ref, payload, observed, OSM_LOCATOR, inputs.osm.name)
            )
    if wanted["fsq"] and (staged / "fsq.parquet").exists():
        for fsq_id, payload in fsq_payloads(con, staged, wanted["fsq"]).items():
            lines["fsq"].append(
                _observation(
                    "fsq",
                    fsq_id,
                    payload,
                    observed,
                    FSQ_LOCATOR,
                    f"{inputs.fsq_release.parent.parent.name}/{inputs.fsq_release.name}",
                )
            )

    counts = {}
    for source, items in lines.items():
        namespace = NAMESPACES[source][0]
        path = out / f"{namespace}.jsonl"
        tmp = path.with_suffix(".jsonl.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for item in items:
                again = _sha(json.dumps(item["source_payload"], sort_keys=True, default=str))
                if again != item["content_hash"]:
                    raise ValueError(
                        f"{namespace} {item['external_key']}: content hash does not round-trip"
                    )
                fh.write(json.dumps(item, sort_keys=True) + "\n")
        tmp.replace(path)
        counts[namespace] = {"records": len(items), "requested": len(wanted[source])}

    plan = [_plan(r) for r in review]
    with (work / "promotion_plan.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(PLAN_FIELDS))
        writer.writeheader()
        writer.writerows(sorted(plan, key=lambda p: (p["action"], p["facility_id"])))
    actions: dict[str, int] = {}
    for p in plan:
        label = p["action"] + (" (blocked)" if p["blocked_reason"] else "")
        actions[label] = actions.get(label, 0) + 1
    return {"bronze": counts, "promotion_plan": dict(sorted(actions.items()))}
