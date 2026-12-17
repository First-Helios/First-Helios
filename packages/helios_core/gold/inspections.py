"""Austin Public Health inspection scores of venues: projection and read contract (ADR-0036).

The refresh reads each current venue's resolved ``aph-food-inspection`` record (its
latest version) and writes one ``gold.venue_inspection`` row per scored inspection in
it. The payload is ADR-0032 §1's: every CSV row of the facility, as the City wrote it.
A row without a whole-number score in 0..100, a ``MM/DD/YYYY`` date or an
InspectionID is left out. A venue linked to two APH records shows the one whose latest
scored inspection is newest (then the lower record id): one facility, never a mix.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, insert, select, text

from packages.helios_core.gold.models import VenueInspection
from packages.helios_core.identity.contracts import current_venue_record_links
from packages.helios_core.provenance.contracts import latest_record_payloads

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from sqlalchemy.orm import Session

NAMESPACE = "aph-food-inspection"
#: APH ``Process Description`` values; anything else is ``other``.
KINDS = {"routine inspection": "routine", "follow-up inspection": "follow_up"}
_DATE = re.compile(r"(\d{2})/(\d{2})/(\d{4})")
_FACILITY_MAX = 32


@dataclass(frozen=True, slots=True)
class Inspection:
    inspection_id: int
    inspected_on: date
    score: int
    kind: str


@dataclass(frozen=True, slots=True)
class VenueInspections:
    """A venue's facility and its scored inspections, newest first."""

    facility_id: str
    observed_at: datetime
    inspections: tuple[Inspection, ...]


def _inspection(row: Any) -> Inspection | None:
    if not isinstance(row, dict):
        return None
    score, day, ident = row.get("Score"), row.get("Inspection Date"), row.get("InspectionID")
    if not (isinstance(score, str) and score.strip().isdigit()):
        return None
    if not (isinstance(day, str) and (found := _DATE.fullmatch(day.strip()))):
        return None
    digits = ident.replace(",", "").strip() if isinstance(ident, str) else ""
    if not digits.isdigit() or int(digits) <= 0:
        return None
    try:
        inspected_on = date(int(found.group(3)), int(found.group(1)), int(found.group(2)))
    except ValueError:
        return None
    value = int(score)
    if value > 100:
        return None
    process = row.get("Process Description")
    kind = KINDS.get(process.strip().lower(), "other") if isinstance(process, str) else "other"
    return Inspection(int(digits), inspected_on, value, kind)


def parse_inspections(payload: Mapping[str, Any]) -> tuple[Inspection, ...]:
    """The payload's scored inspections, newest first (date, then InspectionID); one per id."""
    rows = payload.get("inspections")
    found: dict[int, Inspection] = {}
    for row in rows if isinstance(rows, list) else []:
        inspection = _inspection(row)
        if inspection is not None:
            found.setdefault(inspection.inspection_id, inspection)
    return tuple(
        sorted(found.values(), key=lambda i: (i.inspected_on, i.inspection_id), reverse=True)
    )


def refresh_venue_inspections(session: Session, *, at: datetime, refreshed_at: datetime) -> int:
    """Full transactional replacement of ``gold.venue_inspection``; returns the row count."""
    session.execute(text("SELECT pg_advisory_xact_lock(280036)"))
    links = current_venue_record_links(session, at=at)
    payloads = latest_record_payloads(
        session, {r for records in links.values() for r in records}, namespace=NAMESPACE, at=at
    )
    rows: list[dict[str, Any]] = []
    for venue, records in links.items():
        options = []
        for record in records:
            claim = payloads.get(record)
            if claim is None:
                continue
            facility = str(claim.payload.get("facility_id") or "").strip()
            inspections = parse_inspections(claim.payload)
            if inspections and facility and len(facility) <= _FACILITY_MAX:
                options.append((inspections[0].inspected_on, -record, claim, facility, inspections))
        if not options:
            continue
        _, _, claim, facility, inspections = max(options, key=lambda o: (o[0], o[1]))
        rows.extend(
            {
                "venue_id": venue,
                "inspection_id": i.inspection_id,
                "facility_id": facility,
                "inspected_on": i.inspected_on,
                "score": i.score,
                "inspection_kind": i.kind,
                "source_record_version_id": claim.source_record_version_id,
                "observed_at": claim.observed_at,
                "refreshed_at": refreshed_at,
            }
            for i in inspections
        )
    session.execute(delete(VenueInspection))
    if rows:
        session.execute(insert(VenueInspection), rows)
    session.flush()
    return len(rows)


def venue_inspections(session: Session, venue_ids: Collection[int]) -> dict[int, VenueInspections]:
    """One indexed batch for a page; a venue without rows is absent (no data, not a bad score)."""
    result: dict[int, VenueInspections] = {}
    if not venue_ids:
        return result
    rows = session.execute(
        select(VenueInspection)
        .where(VenueInspection.venue_id.in_(venue_ids))
        .order_by(
            VenueInspection.venue_id,
            VenueInspection.inspected_on.desc(),
            VenueInspection.inspection_id.desc(),
        )
    ).scalars()
    grouped: dict[int, list[VenueInspection]] = {}
    for row in rows:
        grouped.setdefault(row.venue_id, []).append(row)
    for venue, venue_rows in grouped.items():
        first = venue_rows[0]
        result[venue] = VenueInspections(
            first.facility_id,
            first.observed_at,
            tuple(
                Inspection(r.inspection_id, r.inspected_on, r.score, r.inspection_kind)
                for r in venue_rows
            ),
        )
    return result
