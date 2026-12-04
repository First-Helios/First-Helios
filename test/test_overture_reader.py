"""Both Overture parquet layouts through the reader's SQL, without the network (ADR-0009 Am 2)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import duckdb
import pytest

from apps.discovery.lifecycle import coverage
from apps.discovery.overture import OvertureConfig, _select_sql, _to_poi

if TYPE_CHECKING:
    from pathlib import Path

ROWS = """(VALUES
    ('a', 'thai_restaurant', ['food_and_drink', 'restaurant', 'thai_restaurant'], 'open'),
    ('b', 'food_truck_stand', ['food_and_drink', 'casual_eatery', 'food_truck_stand'], NULL),
    ('c', 'music_venue', ['arts_and_entertainment', 'music_venue'], NULL),
    ('d', 'cafe', ['food_and_drink', 'cafe'], 'permanently_closed')
) t(id, leaf, ancestors, status)"""


def _rows(tmp_path: Path, release_date: str, fields: str) -> list[dict[str, object]]:
    path = tmp_path / f"{release_date}.parquet"
    config = OvertureConfig(release=str(path))
    with duckdb.connect() as db:
        db.execute(
            f"""COPY (SELECT id, struct_pack("primary" := id) AS names, {fields},
                ['https://' || id || '.test/'] AS websites, [] AS addresses, 0.9 AS confidence,
                struct_pack(xmin := -97.7, ymin := 30.3) AS bbox FROM {ROWS}) TO ?""",  # noqa: S608
            [str(path)],
        )
        args: list[object] = [str(path), -98, -97, 30, 31]
        if not config.uses_taxonomy:
            args += list(config.food_categories)
        cursor = db.execute(_select_sql(config), args)
        columns = [d[0] for d in cursor.description or []]
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def test_category_era_release_keeps_its_original_selection(tmp_path: Path) -> None:
    rows = _rows(
        tmp_path,
        "2026-08-19",
        """struct_pack("primary" := leaf, alternate := ['x']) AS categories""",
    )
    assert sorted(str(r["id"]) for r in rows) == ["a", "d"]  # thai_restaurant, cafe
    assert "operating_status" not in rows[0]  # the August payload shape, so its hash replays


def test_taxonomy_release_reads_the_food_and_drink_branch_with_status(tmp_path: Path) -> None:
    rows = _rows(
        tmp_path,
        "2026-11-18",
        """struct_pack("primary" := leaf, hierarchy := ancestors, alternates := ['x']) AS taxonomy,
           status AS operating_status""",
    )
    assert sorted(str(r["id"]) for r in rows) == ["a", "b", "d"]
    pois = {p.gers_id: p for p in map(_to_poi, rows)}
    assert pois["b"].primary_category == "food_truck_stand"
    assert pois["b"].alternate_categories == ("x",)
    assert (pois["a"].operating_status, pois["b"].operating_status) == ("open", None)
    # A closed place is read so its venue can close (ADR-0012 Am 1); minting skips it.
    assert pois["d"].operating_status == "permanently_closed"
    assert pois["d"].raw["operating_status"] == "permanently_closed"


@pytest.mark.parametrize(("release", "taxonomy"), [("2026-08-19.0", False), ("2026-11-18.0", True)])
def test_release_date_picks_the_layout(release: str, *, taxonomy: bool) -> None:
    assert OvertureConfig(release=f"s3://x/release/{release}/*").uses_taxonomy is taxonomy


def test_a_new_filter_is_a_new_coverage() -> None:
    legacy = coverage(OvertureConfig(release="s3://x/release/2026-08-19.0/*"))
    taxonomy = coverage(OvertureConfig(release="s3://x/release/2026-11-18.0/*"))
    assert legacy[0] != taxonomy[0]
    assert taxonomy[1]["filter_policy"] == "food-and-drink-taxonomy-v1"
    assert taxonomy[1]["categories"] == ["food_and_drink"]


def test_release_without_a_date_is_refused() -> None:
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        _ = OvertureConfig(release="s3://x/latest/*").uses_taxonomy
