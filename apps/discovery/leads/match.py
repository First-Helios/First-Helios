"""Pure pair scoring and per-facility disposition for inspection leads.

A pair is (inspection facility, source candidate). Each pair gets explicit
features and one class; a facility's proposed disposition is derived from its
pair classes in a fixed order. Nothing here merges or mints: these are proposals
with their evidence, for a reviewer and for a later ADR-gated promotion step.

Rules that keep false branch merges out (ADR-0009 hazard):

* A shared website or brand domain is never match evidence; URLs are reported only.
* Proximity or a shared street address without a name match is ``colocated`` —
  a different business at the same site (rename, food hall, strip centre).
* A name match without address or proximity is ``same_name_nearby`` — another
  branch or an address variant, never an automatic match.
* Chain names need an address-level match, containment in the OSM area, or
  40 m — not the 75 m allowed for single-location names.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from apps.discovery.leads.text import (
    FOOD_SECONDARY_KINDS,
    NO_MENU_KINDS,
    NOT_PUBLIC_KINDS,
    AddressKey,
    name_similarity,
    name_tokens,
    street_match,
    unit_conflict,
)
from packages.helios_core.identity.normalize import haversine_m

STRONG_NAME = 0.85
POSSIBLE_NAME = 0.6
COLOCATED_NAME = 0.5
NEAR_M = 75.0
CHAIN_NEAR_M = 40.0
COLOCATED_M = 30.0
NEARBY_NAME_M = 1600.0
ADDRESS_ZIP_SLACK_M = 1500.0

Ring = list[tuple[float, float]]  # [(lon, lat), ...]


@dataclass(frozen=True, slots=True)
class Candidate:
    """One record from a staged source, in comparison form plus its originals."""

    source: str  # helios | osm | fsq | tabc
    source_id: str
    name: str
    address_raw: str
    address: AddressKey
    lat: float | None
    lon: float | None
    phone: str = ""
    website: str = ""
    social: str = ""
    category: str = ""
    closed: bool = False
    closed_reason: str = ""
    rings: tuple[Ring, ...] = ()
    chain: bool = False
    extra: dict[str, str] = field(default_factory=dict, hash=False, compare=False)


@dataclass(frozen=True, slots=True)
class Lead:
    facility_id: str
    name: str
    address_raw: str
    address: AddressKey
    lat: float | None
    lon: float | None


@dataclass(frozen=True, slots=True)
class PairScore:
    candidate: Candidate
    name_sim: float
    number_match: bool
    street: float
    zip_match: bool
    unit_conflict: bool
    distance_m: float | None
    in_area: bool
    pair_class: str  # strong | possible | colocated | same_name_nearby | weak

    @property
    def address_match(self) -> bool:
        """Same house number and street, in the same ZIP or within 1.5 km.

        Austin, Round Rock and Georgetown reuse street names, so a different ZIP
        counts only when coordinates confirm the two records are close; a record
        without coordinates (TABC) must share the ZIP.
        """
        street_ok = self.street >= 0.67 or (self.zip_match and self.street >= 0.5)
        place_ok = self.zip_match or (
            self.distance_m is not None and self.distance_m <= ADDRESS_ZIP_SLACK_M
        )
        return self.number_match and street_ok and place_ok

    def evidence(self) -> str:
        c = self.candidate
        parts = [f"{c.source}:{c.source_id}", f"'{c.name}'", f"name={self.name_sim:.2f}"]
        if self.address_match:
            parts.append(
                f"addr=number+street({self.street:.2f})"
                + ("" if self.zip_match else " zip-differs")
            )
        elif self.number_match:
            parts.append(f"number-only(street={self.street:.2f})")
        if self.distance_m is not None:
            parts.append(f"dist={self.distance_m:.0f}m")
        if self.in_area:
            parts.append("inside-osm-area")
        if self.unit_conflict:
            parts.append("unit-conflict")
        if c.chain:
            parts.append("chain")
        if c.closed:
            parts.append(f"closed({c.closed_reason})")
        return " ".join(parts) + f" => {self.pair_class}"


def point_in_rings(lon: float, lat: float, rings: tuple[Ring, ...]) -> bool:
    """Even-odd ray cast over every ring (outer rings of an OSM way or multipolygon)."""
    inside = False
    for ring in rings:
        n = len(ring)
        for i in range(n):
            x1, y1 = ring[i]
            x2, y2 = ring[(i + 1) % n]
            if (y1 > lat) != (y2 > lat):
                x_cross = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
                if lon < x_cross:
                    inside = not inside
    return inside


def score_pair(lead: Lead, cand: Candidate) -> PairScore:
    name_sim = name_similarity(lead.name, cand.name)
    number_match = bool(lead.address.number) and lead.address.number == cand.address.number
    street = street_match(lead.address, cand.address)
    zip_match = bool(lead.address.zip5) and lead.address.zip5 == cand.address.zip5
    conflict = unit_conflict(lead.address, cand.address)
    distance = None
    in_area = False
    if (
        lead.lat is not None
        and lead.lon is not None
        and cand.lat is not None
        and cand.lon is not None
    ):
        distance = haversine_m(lead.lat, lead.lon, cand.lat, cand.lon)
        in_area = bool(cand.rings) and point_in_rings(lead.lon, lead.lat, cand.rings)
    score = PairScore(
        cand, name_sim, number_match, street, zip_match, conflict, distance, in_area, "weak"
    )
    near_limit = CHAIN_NEAR_M if cand.chain else NEAR_M
    located = score.address_match or in_area or (distance is not None and distance <= near_limit)
    if name_sim >= STRONG_NAME and located and not conflict:
        pair_class = "strong"
    elif name_sim >= POSSIBLE_NAME and (located or (distance is not None and distance <= NEAR_M)):
        pair_class = "possible"
    elif name_sim >= STRONG_NAME and distance is not None and distance <= NEARBY_NAME_M:
        pair_class = "same_name_nearby"
    elif name_sim < COLOCATED_NAME and (
        score.address_match or in_area or (distance is not None and distance <= COLOCATED_M)
    ):
        pair_class = "colocated"
    else:
        pair_class = "weak"
    return PairScore(
        cand, name_sim, number_match, street, zip_match, conflict, distance, in_area, pair_class
    )


# --- disposition -------------------------------------------------------------

DISPOSITIONS = (
    "promote_new_venue",
    "review_new_venue_single_source",
    "review_competing_venues",
    "review_possible_existing_venue",
    "review_possible_rename",
    "review_shared_site",
    "review_closed_signal",
    "review_food_secondary_venue",
    "review_mobile_or_commissary",
    "review_inspection_only",
    "existing_venue",
    "attach_to_parent_facility",
    "public_no_menu",
    "exclude_not_public",
    "exclude_out_of_business",
    "excluded_from_cohort",
)
CATALOG_NEAR_M = 250.0  # a same-name catalog venue this close blocks a new-venue proposal


@dataclass(frozen=True, slots=True)
class Proposal:
    disposition: str
    reason: str
    venue_id: str = ""
    chosen: tuple[PairScore, ...] = ()
    competing: tuple[PairScore, ...] = ()
    contradictions: tuple[str, ...] = ()


def _rank(p: PairScore) -> tuple[float, float]:
    return (-p.name_sim, p.distance_m if p.distance_m is not None else 1e9)


def propose(
    pairs: list[PairScore],
    *,
    kind: str,
    kind_phrase: str,
    cohort_stage: str,
    out_of_business: bool = False,
    parent_facility_id: str = "",
    shared_site: bool = False,
) -> Proposal:
    """Choose one disposition from the facility's scored pairs, in a fixed order.

    Order: cohort exclusion, APH out-of-business marker, catalog match, sub-facility,
    not-public kind, catalog near-miss, no-menu kind, food-secondary kind, external
    corroboration, closure, partial evidence, shared site, rename, inspection only.
    """
    ranked = sorted(pairs, key=_rank)
    strong = [p for p in ranked if p.pair_class == "strong"]
    helios_strong = [p for p in strong if p.candidate.source == "helios" and not p.candidate.closed]
    helios_closed = [p for p in strong if p.candidate.source == "helios" and p.candidate.closed]
    open_external = [p for p in strong if p.candidate.source != "helios" and not p.candidate.closed]
    closed_external = [p for p in strong if p.candidate.source != "helios" and p.candidate.closed]
    helios_near = [
        p
        for p in ranked
        if p.candidate.source == "helios"
        and not p.candidate.closed
        and p.pair_class != "strong"
        and p.name_sim >= STRONG_NAME
        and (p.address_match or (p.distance_m is not None and p.distance_m <= CATALOG_NEAR_M))
    ]
    competing = tuple(
        p for p in ranked if p.pair_class in {"possible", "same_name_nearby", "colocated"}
    )

    contradictions = [
        f"{p.candidate.source}:{p.candidate.source_id} closed ({p.candidate.closed_reason})"
        for p in closed_external + helios_closed
    ]
    phones = {p.candidate.phone for p in strong if p.candidate.phone and not p.candidate.closed}
    if len(phones) > 1:
        contradictions.append("strong candidates disagree on phone: " + ", ".join(sorted(phones)))
    if out_of_business and (helios_strong or open_external):
        contradictions.append("APH marks out of business but a source still lists it open")
    venues = sorted({p.candidate.source_id for p in helios_strong})
    single_venue = venues[0] if len(venues) == 1 else ""

    def make(disposition: str, reason: str, chosen: list[PairScore], venue: str = "") -> Proposal:
        return Proposal(disposition, reason, venue, tuple(chosen), competing, tuple(contradictions))

    if cohort_stage != "lead":
        return make(
            "excluded_from_cohort",
            f"not a geocoded lead ({cohort_stage}); shown for completeness",
            strong,
            single_venue,
        )
    if out_of_business:
        return make(
            "exclude_out_of_business",
            "APH name prefix 'OOB -' marks the facility out of business",
            strong,
            single_venue,
        )
    if single_venue:
        return make(
            "existing_venue",
            "catalog venue matches by name and location under a different address form: "
            + helios_strong[0].evidence(),
            strong,
            single_venue,
        )
    if venues:
        return make(
            "review_competing_venues",
            f"{len(venues)} catalog venues match by name and location",
            strong,
        )
    if parent_facility_id:
        return make(
            "attach_to_parent_facility",
            f"department/station of facility {parent_facility_id} at the same address",
            strong,
        )
    if kind in NOT_PUBLIC_KINDS:
        return make(
            "exclude_not_public",
            f"name indicates {kind} ('{kind_phrase}'); usually no public venue",
            strong,
        )
    if helios_near:
        return make(
            "review_possible_existing_venue",
            "same-name catalog venue nearby without an exact location match (geocode/address "
            "variant or another branch): " + helios_near[0].evidence(),
            strong,
        )
    if kind in NO_MENU_KINDS:
        return make(
            "public_no_menu",
            f"name indicates {kind} ('{kind_phrase}'); public but no menu expected",
            strong,
        )
    if kind in FOOD_SECONDARY_KINDS:
        found = "sources confirm the place" if open_external else "no open source record"
        return make(
            "review_food_secondary_venue",
            f"public {kind} ('{kind_phrase}') where food is secondary; {found}",
            open_external or closed_external,
        )
    if open_external:
        sources = sorted({p.candidate.source for p in open_external})
        if len(sources) >= 2:
            return make(
                "promote_new_venue",
                f"corroborated by {len(sources)} independent sources ({', '.join(sources)}); "
                "not in the catalog",
                open_external,
            )
        return make(
            "review_new_venue_single_source",
            f"only {sources[0]} corroborates: {open_external[0].evidence()}",
            open_external,
        )
    if closed_external or helios_closed:
        return make(
            "review_closed_signal",
            "every matching source record is marked closed",
            closed_external + helios_closed,
        )
    partial = [p for p in ranked if p.pair_class in {"possible", "same_name_nearby"}]
    if partial:
        return make(
            "review_possible_existing_venue",
            "partial evidence only (another branch, address variant or similar name): "
            + partial[0].evidence(),
            [],
        )
    if shared_site:
        return make(
            "review_shared_site",
            "several businesses share this address (food hall, truck park, commissary or centre); "
            "address alone cannot pick a venue",
            [],
        )
    colocated_helios = [
        p for p in ranked if p.pair_class == "colocated" and p.candidate.source == "helios"
    ]
    if len(colocated_helios) == 1:
        other = colocated_helios[0].candidate
        return make(
            "review_possible_rename",
            f"catalog venue '{other.name}' ({other.source_id}) at the same site under another name: "
            "rename, successor or co-located business",
            [],
        )
    if kind == "mobile_or_commissary":
        return make(
            "review_mobile_or_commissary",
            f"name indicates {kind} ('{kind_phrase}'); no source places it",
            [],
        )
    return make("review_inspection_only", "no other source places this business here", [])


def public_name(lead_name: str, chosen: list[PairScore], fallback: str) -> str:
    """Best public-facing name: the source name covering most of the lead's words.

    Ties prefer curated sources (catalog, OSM, Foursquare) and fewer extra words;
    permit (TABC) names are legal/upper-case and never chosen.
    """
    lead_tokens = set(name_tokens(lead_name))
    pref = {"helios": 0, "osm": 1, "fsq": 2}
    options = [p.candidate for p in chosen if p.candidate.source in pref and not p.candidate.closed]
    if not options:
        return fallback

    def key(c: Candidate) -> tuple[int, int, int, str]:
        tokens = set(name_tokens(c.name))
        return (-len(tokens & lead_tokens), pref[c.source], len(tokens - lead_tokens), c.source_id)

    return min(options, key=key).name
