"""``gold.current_menu`` (ADR-0006), ``gold.price_index`` (ADR-0007) and its placements (ADR-0020).

One row per projected ``(scope subject, source record, root key, target native
path, effective context, currency)`` (``uq_gold_current_menu``): the
deterministic ``select_price`` result materialized for fast reads. Business
columns are a pure function of committed Bronze/Identity/Menu; ``refreshed_at``
is refresh-run metadata and is excluded from rebuild-equality.
FKs point only at ``identity``, ``menu`` and ``bronze`` with ``RESTRICT``; no
authoritative table references Gold, and Gold is never a write target for them.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from packages.helios_core.db.base import SCHEMA_GOLD, Base

_PRICE_STATES = (
    "priced",
    "unknown",
    "unavailable",
    "absent",
    "withdrawn",
    "unresolved_base",
    "unresolved_scope",
    "not_operating",
)


class CurrentMenu(Base):
    __tablename__ = "current_menu"
    __table_args__: Any = (
        UniqueConstraint(
            "subject_id",
            "subject_kind",
            "source_record_id",
            "root_key",
            "target_kind",
            "target_path",
            "channel",
            "service_period",
            "valid_from",
            "valid_to",
            "currency_code",
            name="uq_gold_current_menu",
            postgresql_nulls_not_distinct=True,
        ),
        ForeignKeyConstraint(
            ["subject_id", "subject_kind"],
            ["identity.subject.id", "identity.subject.kind"],
            name="fk_gold_current_menu_subject",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["source_record_id"],
            ["bronze.source_record.id"],
            name="fk_gold_current_menu_record",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["currency_code"],
            ["menu.currency.code"],
            name="fk_gold_current_menu_currency",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["price_page_id"],
            ["menu.menu_page.id"],
            name="fk_gold_current_menu_price_page",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["content_page_id"],
            ["menu.menu_page.id"],
            name="fk_gold_current_menu_content_page",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        Index("ix_gold_current_menu_scope", "subject_id", "subject_kind"),
        Index("ix_gold_current_menu_record", "source_record_id"),
        Index("ix_gold_current_menu_currency", "currency_code"),
        Index("ix_gold_current_menu_price_page", "price_page_id"),
        Index("ix_gold_current_menu_content_page", "content_page_id"),
        CheckConstraint(
            "subject_kind IN ('organization', 'establishment')", name="ck_gold_scope_kind"
        ),
        CheckConstraint(
            "target_kind IN ('section', 'item', 'variant', 'modifier')", name="ck_gold_target_kind"
        ),
        CheckConstraint(
            "channel IN ('unspecified', 'dine_in', 'takeaway')", name="ck_gold_channel"
        ),
        CheckConstraint(
            "price_state IN (" + ", ".join(f"'{state}'" for state in _PRICE_STATES) + ")",
            name="ck_gold_price_state",
        ),
        CheckConstraint(
            "(price_state = 'priced') = (amount_minor IS NOT NULL)", name="ck_gold_amount"
        ),
        CheckConstraint("currency_code ~ '^[A-Z]{3}$'", name="ck_gold_currency"),
        CheckConstraint(
            "staleness_seconds IS NULL OR staleness_seconds >= 0", name="ck_gold_staleness"
        ),
        CheckConstraint(
            "content_scope IS NULL OR content_scope IN ('local', 'organization')",
            name="ck_gold_content_scope",
        ),
        CheckConstraint(
            "price_confidence IS NULL OR price_confidence BETWEEN 0 AND 1",
            name="ck_gold_price_confidence",
        ),
        CheckConstraint(
            "isfinite(effective_instant) AND isfinite(refreshed_at) "
            "AND (price_observed_at IS NULL OR isfinite(price_observed_at)) "
            "AND (content_observed_at IS NULL OR isfinite(content_observed_at))",
            name="ck_gold_times",
        ),
        CheckConstraint("organization_claim_count >= 0", name="ck_gold_org_claims"),
        CheckConstraint(
            "course IS NULL OR course IN ("
            "'appetizer', 'entree', 'side', 'dessert', 'drink', 'alcohol', 'breakfast', "
            "'kids', 'other')",
            name="ck_gold_course",
        ),
        CheckConstraint(
            "(course IS NULL OR course_labeller IS NOT NULL) "
            "AND (course_labeller IS NULL OR length(btrim(course_labeller)) > 0)",
            name="ck_gold_course_labeller",
        ),
        {"schema": SCHEMA_GOLD},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # Projection identity / grain.
    subject_id: Mapped[int] = mapped_column(BigInteger)
    subject_kind: Mapped[str] = mapped_column(String(32))
    source_record_id: Mapped[int] = mapped_column(BigInteger)
    root_key: Mapped[str] = mapped_column(String(512))
    target_kind: Mapped[str] = mapped_column(String(16))
    target_path: Mapped[str] = mapped_column(Text)
    channel: Mapped[str] = mapped_column(String(16))
    service_period: Mapped[str | None] = mapped_column(String(128))
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    currency_code: Mapped[str] = mapped_column(String(3))
    effective_instant: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Local price outcome (mirrors selection.PriceResult).
    price_state: Mapped[str] = mapped_column(String(16))
    amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    price_scope_subject_id: Mapped[int | None] = mapped_column(BigInteger)
    price_source_kind: Mapped[str | None] = mapped_column(String(16))
    price_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    price_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    price_page_id: Mapped[int | None] = mapped_column(BigInteger)
    price_evidence_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    staleness_seconds: Mapped[int | None] = mapped_column(BigInteger)
    # Selected content (mirrors selection.ContentResult).
    content_scope: Mapped[str | None] = mapped_column(String(16))
    content_name: Mapped[str | None] = mapped_column(String(512))
    content_description: Mapped[str | None] = mapped_column(Text)
    content_source_kind: Mapped[str | None] = mapped_column(String(16))
    content_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_scope_subject_id: Mapped[int | None] = mapped_column(BigInteger)
    content_page_id: Mapped[int | None] = mapped_column(BigInteger)
    content_evidence_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    # Selected content names of the path's innermost section and its item
    # (ADR-0006 Amendment 1); a node's own row carries its own name here too.
    section_name: Mapped[str | None] = mapped_column(String(512))
    item_name: Mapped[str | None] = mapped_column(String(512))
    # The canonical course label (ADR-0016 §6), distinct from the source-asserted
    # ``menu_section.course``: ``course_labeller`` is the pinned labeller version on
    # every row whose section it labelled; ``course`` is NULL when it abstained.
    course: Mapped[str | None] = mapped_column(String(16))
    course_labeller: Mapped[str | None] = mapped_column(String(128))
    # Shared Organization claims are acknowledged but never merged as local.
    organization_claim_count: Mapped[int] = mapped_column(Integer)
    # Refresh-run metadata: excluded from rebuild-equality comparison.
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# Policy vocabularies (ADR-0007 Amendments 1 and 3). A new grid resolution or
# category scheme (e.g. ``course``) is a new value here, not a new table or grain.
# ``all`` is the citywide row: every placed venue, with no cell coordinates.
AREA_KINDS = ("latlon_grid_0p01", "latlon_grid_0p05", "all")
CATEGORY_KINDS = ("all", "course")

_STATS = (
    "p25_minor",
    "median_minor",
    "p75_minor",
    "min_minor",
    "max_minor",
    "oldest_observed_at",
    "newest_observed_at",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{value}'" for value in values) + ")"


class PriceIndex(Base):
    """``gold.price_index``: venue-weighted price percentiles per area and category (ADR-0007).

    One row per ``(area, category, currency)`` (``uq_gold_price_index``),
    aggregated from ``gold.current_menu`` only. Each contributing venue weighs
    one: its median priced item/variant amount in the group is one sample, and
    the percentiles are over those venue medians (``percentile_disc``, so every
    statistic is an observed integer amount). ``low_sample`` flags groups below
    the stored ``min_venues`` policy; such rows are kept so coverage stays
    measurable. Business columns are a pure function of ``current_menu`` and
    Identity at ``effective_instant``; ``refreshed_at`` is run metadata.
    """

    __tablename__ = "price_index"
    __table_args__: Any = (
        UniqueConstraint(
            "area_kind",
            "area_key",
            "category_kind",
            "category_key",
            "currency_code",
            name="uq_gold_price_index",
        ),
        ForeignKeyConstraint(
            ["currency_code"],
            ["menu.currency.code"],
            name="fk_gold_price_index_currency",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        Index("ix_gold_price_index_currency", "currency_code"),
        CheckConstraint(_in("area_kind", AREA_KINDS), name="ck_gold_price_index_area_kind"),
        CheckConstraint(
            _in("category_kind", CATEGORY_KINDS), name="ck_gold_price_index_category_kind"
        ),
        CheckConstraint(
            "cell_lat BETWEEN -90 AND 90 AND cell_lon BETWEEN -180 AND 180",
            name="ck_gold_price_index_cell",
        ),
        CheckConstraint(
            "(area_kind = 'all' AND area_key = 'all' AND cell_lat IS NULL AND cell_lon IS NULL) "
            "OR (area_kind <> 'all' AND cell_lat IS NOT NULL AND cell_lon IS NOT NULL)",
            name="ck_gold_price_index_area",
        ),
        CheckConstraint("currency_code ~ '^[A-Z]{3}$'", name="ck_gold_price_index_currency"),
        CheckConstraint(
            "venue_count >= 0 AND organization_venue_count BETWEEN 0 AND venue_count "
            "AND priced_count >= venue_count AND unpriced_count >= 0 "
            "AND priced_count + unpriced_count > 0 AND min_venues >= 1",
            name="ck_gold_price_index_counts",
        ),
        CheckConstraint(
            f"(venue_count = 0 AND num_nulls({', '.join(_STATS)}) = {len(_STATS)}) "
            f"OR (venue_count > 0 AND num_nulls({', '.join(_STATS)}) = 0 "
            "AND 0 <= min_minor AND min_minor <= p25_minor AND p25_minor <= median_minor "
            "AND median_minor <= p75_minor AND p75_minor <= max_minor "
            "AND oldest_observed_at <= newest_observed_at)",
            name="ck_gold_price_index_stats",
        ),
        CheckConstraint("low_sample = (venue_count < min_venues)", name="ck_gold_price_index_low"),
        CheckConstraint(
            "isfinite(effective_instant) AND isfinite(refreshed_at) "
            "AND (oldest_observed_at IS NULL OR isfinite(oldest_observed_at)) "
            "AND (newest_observed_at IS NULL OR isfinite(newest_observed_at))",
            name="ck_gold_price_index_times",
        ),
        {"schema": SCHEMA_GOLD},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # Grain: area x category x currency.
    area_kind: Mapped[str] = mapped_column(String(32))
    area_key: Mapped[str] = mapped_column(String(64))  # "<cell_lat>,<cell_lon>", or "all"
    cell_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))  # south-west corner
    cell_lon: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))  # NULL for ``all``
    category_kind: Mapped[str] = mapped_column(String(32))
    category_key: Mapped[str] = mapped_column(String(128))
    currency_code: Mapped[str] = mapped_column(String(3))
    effective_instant: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Sample honesty.
    venue_count: Mapped[int] = mapped_column(Integer)
    organization_venue_count: Mapped[int] = mapped_column(Integer)
    priced_count: Mapped[int] = mapped_column(Integer)
    unpriced_count: Mapped[int] = mapped_column(Integer)
    min_venues: Mapped[int] = mapped_column(Integer)
    low_sample: Mapped[bool] = mapped_column()
    # Venue-weighted statistics, integer currency minor units.
    p25_minor: Mapped[int | None] = mapped_column(BigInteger)
    median_minor: Mapped[int | None] = mapped_column(BigInteger)
    p75_minor: Mapped[int | None] = mapped_column(BigInteger)
    min_minor: Mapped[int | None] = mapped_column(BigInteger)
    max_minor: Mapped[int | None] = mapped_column(BigInteger)
    oldest_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    newest_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Refresh-run metadata: excluded from rebuild-equality comparison.
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PriceIndexPlacement(Base):
    """``gold.price_index_placement``: the families the price index counts, and where (ADR-0020).

    One row per kept ``(scope subject, source record)`` family
    (``uq_gold_price_index_placement``; ADR-0007 Amendment 1 §5): the venue it is
    placed at and that venue's Place point at ``effective_instant``. Shared
    chain or platform menus and multi-venue Organizations are absent, as from
    every index row. Written by the price-index refresh in the same
    transaction and at the same instant as ``gold.price_index`` and rebuilt in
    full each time, so a drawn area is aggregated from exactly the placements
    behind the stored rows. Nothing references it.
    """

    __tablename__ = "price_index_placement"
    __table_args__: Any = (
        UniqueConstraint(
            "subject_id", "subject_kind", "source_record_id", name="uq_gold_price_index_placement"
        ),
        Index("ix_gold_price_index_placement_point", "latitude", "longitude"),
        CheckConstraint(
            "subject_kind IN ('organization', 'establishment')",
            name="ck_gold_price_index_placement_scope",
        ),
        # An Establishment family counts at that Establishment; an Organization
        # family at its one current venue, flagged via_organization.
        CheckConstraint(
            "via_organization = (subject_kind = 'organization') "
            "AND (via_organization OR venue_id = subject_id)",
            name="ck_gold_price_index_placement_venue",
        ),
        CheckConstraint(
            "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180",
            name="ck_gold_price_index_placement_point",
        ),
        CheckConstraint(
            "isfinite(effective_instant) AND isfinite(refreshed_at)",
            name="ck_gold_price_index_placement_times",
        ),
        {"schema": SCHEMA_GOLD},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # The family, as in gold.current_menu.
    subject_id: Mapped[int] = mapped_column(BigInteger)
    subject_kind: Mapped[str] = mapped_column(String(32))
    source_record_id: Mapped[int] = mapped_column(BigInteger)
    # Where it counts: the Establishment and its Place point at effective_instant.
    venue_id: Mapped[int] = mapped_column(BigInteger)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    via_organization: Mapped[bool] = mapped_column()
    effective_instant: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Refresh-run metadata: excluded from rebuild-equality comparison.
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VenueCategory(Base):
    """Rebuildable source-backed labels for a venue (ADR-0028)."""

    __tablename__ = "venue_category"
    __table_args__: Any = (
        ForeignKeyConstraint(
            ["venue_id"],
            ["identity.establishment.subject_id"],
            name="fk_gold_venue_category_venue",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["source_record_version_id"],
            ["bronze.source_record_version.id"],
            name="fk_gold_venue_category_version",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "category_group IN ('cuisine', 'specialty', 'place_type')",
            name="ck_gold_venue_category_group",
        ),
        CheckConstraint("category_key ~ '^[a-z][a-z0-9_]*$'", name="ck_gold_venue_category_key"),
        CheckConstraint(
            "cardinality(source_categories) > 0 AND array_ndims(source_categories) = 1 "
            "AND array_position(source_categories, NULL) IS NULL",
            name="ck_gold_venue_category_sources",
        ),
        CheckConstraint(
            "length(btrim(mapping_version)) > 0", name="ck_gold_venue_category_mapping"
        ),
        CheckConstraint(
            "isfinite(observed_at) AND isfinite(refreshed_at)", name="ck_gold_venue_category_times"
        ),
        Index("ix_gold_venue_category_filter", "category_group", "category_key", "venue_id"),
        Index("ix_gold_venue_category_version", "source_record_version_id"),
        {"schema": SCHEMA_GOLD},
    )

    venue_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    category_group: Mapped[str] = mapped_column(String(32), primary_key=True)
    category_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    source_record_version_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_categories: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    mapping_version: Mapped[str] = mapped_column(String(64), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


INSPECTION_KINDS = ("routine", "follow_up", "other")


class VenueInspection(Base):
    """Rebuildable Austin Public Health inspection scores of a venue (ADR-0036).

    One row per scored inspection of the APH facility the venue links to, from the
    latest ``aph-food-inspection`` version of that record.
    """

    __tablename__ = "venue_inspection"
    __table_args__: Any = (
        ForeignKeyConstraint(
            ["venue_id"],
            ["identity.establishment.subject_id"],
            name="fk_gold_venue_inspection_venue",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["source_record_version_id"],
            ["bronze.source_record_version.id"],
            name="fk_gold_venue_inspection_version",
            ondelete="RESTRICT",
        ),
        CheckConstraint("score BETWEEN 0 AND 100", name="ck_gold_venue_inspection_score"),
        CheckConstraint(
            "inspection_kind IN ('routine', 'follow_up', 'other')",
            name="ck_gold_venue_inspection_kind",
        ),
        CheckConstraint("length(btrim(facility_id)) > 0", name="ck_gold_venue_inspection_facility"),
        CheckConstraint(
            "isfinite(inspected_on) AND isfinite(observed_at) AND isfinite(refreshed_at)",
            name="ck_gold_venue_inspection_times",
        ),
        Index("ix_gold_venue_inspection_version", "source_record_version_id"),
        {"schema": SCHEMA_GOLD},
    )

    venue_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # APH's InspectionID, unique across the dataset.
    inspection_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    facility_id: Mapped[str] = mapped_column(String(32), nullable=False)
    inspected_on: Mapped[date] = mapped_column(Date, nullable=False)
    score: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    inspection_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_record_version_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # The export date of the inspection file (the version's observed_at).
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
