"""Add the rebuildable venue-inspection read projection (ADR-0036).

A new Gold table only: Austin Public Health inspection scores of the facility a
venue links to, rebuilt by ``python -m apps.gold.refresh``. Nothing existing is
altered, and the downgrade drops only this table (Gold is rebuildable).

Revision ID: 6c5fff15c328
Revises: 9b1e5d3c7a20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "6c5fff15c328"
down_revision: str | Sequence[str] | None = "9b1e5d3c7a20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE gold.venue_inspection (
            venue_id bigint NOT NULL,
            inspection_id bigint NOT NULL,
            facility_id varchar(32) NOT NULL,
            inspected_on date NOT NULL,
            score smallint NOT NULL,
            inspection_kind varchar(16) NOT NULL,
            source_record_version_id bigint NOT NULL,
            observed_at timestamptz NOT NULL,
            refreshed_at timestamptz NOT NULL,
            PRIMARY KEY (venue_id, inspection_id),
            CONSTRAINT fk_gold_venue_inspection_venue FOREIGN KEY (venue_id)
                REFERENCES identity.establishment(subject_id) ON DELETE RESTRICT,
            CONSTRAINT fk_gold_venue_inspection_version FOREIGN KEY (source_record_version_id)
                REFERENCES bronze.source_record_version(id) ON DELETE RESTRICT,
            CONSTRAINT ck_gold_venue_inspection_score CHECK (score BETWEEN 0 AND 100),
            CONSTRAINT ck_gold_venue_inspection_kind CHECK
                (inspection_kind IN ('routine', 'follow_up', 'other')),
            CONSTRAINT ck_gold_venue_inspection_facility CHECK (length(btrim(facility_id)) > 0),
            CONSTRAINT ck_gold_venue_inspection_times CHECK
                (isfinite(inspected_on) AND isfinite(observed_at) AND isfinite(refreshed_at))
        )
    """)
    op.execute(
        "CREATE INDEX ix_gold_venue_inspection_version ON gold.venue_inspection "
        "(source_record_version_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE gold.venue_inspection")
