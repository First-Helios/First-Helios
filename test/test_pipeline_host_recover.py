"""recover.sh under injected faults (review R2, ADR-0030 Amendment 4).

The review's reproduction: with both existence queries exiting 6, the empty output read as
"absent", both checks passed, and the stand-in saw the public DROP and rename (exit 0). Here a
failed or ambiguous check must stop the script before any database or the MASTER marker changes.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import pytest

from test.pipeline_host_fake import database
from test.pipeline_host_support import BASH, COMMIT, REV, FakeHost

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(BASH is None, reason="no bash")


def _host(tmp_path: Path, **dbs: dict[str, Any]) -> tuple[FakeHost, Path, Path]:
    host = FakeHost.create(tmp_path, {"postgres": database(), **dbs})
    public = host.dump("helios.dump", tag="night-public", rows=5)
    master = host.dump("helios_work.dump", tag="night-master", rows=7)
    return host, public, master


def _marker(host: FakeHost) -> Path:
    return host.root / "var" / "pipeline-host" / "MASTER"


def _no_change(host: FakeHost, before: dict[str, str | None]) -> None:
    assert host.tags() == before
    assert not _marker(host).exists()
    changes = [s for s in host.sql() if s.startswith(("DROP", "CREATE", "ALTER"))]
    assert changes == []


def test_a_fresh_host_gets_both_databases_and_the_marker(tmp_path: Path) -> None:
    host, public, master = _host(tmp_path, helios=database())  # initdb's empty helios

    result = host.run("recover.sh", str(public), str(master))

    assert result.returncode == 0, result.stderr
    assert host.tags() == {
        "postgres": None,
        "helios": "night-public",
        "helios_work": "night-master",
    }
    marker = _marker(host).read_text(encoding="utf-8")
    assert f"commit={COMMIT}" in marker
    assert f"dump_sha256={hashlib.sha256(master.read_bytes()).hexdigest()}" in marker
    assert "ALTER DATABASE helios RENAME TO helios_initdb" in host.sql()
    assert host.state()["api"] == "down", "the operator starts the API after the check"


def test_a_host_without_any_helios_needs_only_the_rename(tmp_path: Path) -> None:
    host, public, master = _host(tmp_path)

    result = host.run("recover.sh", str(public), str(master))

    assert result.returncode == 0, result.stderr
    assert host.tags()["helios"] == "night-public"
    assert "DROP DATABASE IF EXISTS helios_initdb WITH (FORCE)" not in host.sql()


@pytest.mark.parametrize(
    "check",
    [
        "pg_database where datname = 'helios'",
        "pg_depend",  # the relation count in an existing helios
        "pg_database where datname = 'helios_work'",
    ],
)
@pytest.mark.parametrize("code", [1, 2, 6])
def test_a_failed_check_changes_nothing(tmp_path: Path, check: str, code: int) -> None:
    host, public, master = _host(tmp_path, helios=database())
    host.fault(check, exit=code)

    result = host.run("recover.sh", str(public), str(master))

    assert result.returncode == 1
    assert "nothing was changed" in result.stderr
    _no_change(host, {"postgres": None, "helios": None})


@pytest.mark.parametrize("answer", ["", "2", "yes"])
def test_an_ambiguous_answer_changes_nothing(tmp_path: Path, answer: str) -> None:
    host, public, master = _host(tmp_path, helios=database())
    host.fault("pg_database where datname = 'helios'", exit=0, stdout=answer)

    result = host.run("recover.sh", str(public), str(master))

    assert result.returncode == 1
    _no_change(host, {"postgres": None, "helios": None})


def test_the_reviews_reproduction_changes_nothing(tmp_path: Path) -> None:
    # Every existence query exits 6, on a host whose public and master both hold data: the old
    # script read both as absent, dropped public and replaced the master, and exited 0.
    before = {"postgres": None, "helios": "live-public", "helios_work": "unpublished-month"}
    host, public, master = _host(
        tmp_path,
        helios=database(REV, "live-public", 3),
        helios_work=database(REV, "unpublished-month", 9),
    )
    host.fault("from pg_database where datname = 'helios", nth=0, exit=6)

    result = host.run("recover.sh", str(public), str(master))

    assert result.returncode == 1
    _no_change(host, before)


def test_a_failed_check_just_before_the_promotion_keeps_public_untouched(tmp_path: Path) -> None:
    host, public, master = _host(tmp_path, helios=database())
    # the second time helios's existence is asked: after both restores, before the drop
    host.fault("pg_database where datname = 'helios'", nth=2, exit=6)

    result = host.run("recover.sh", str(public), str(master))

    assert result.returncode == 1
    assert host.tags()["helios"] is None, "initdb's helios is still there, unrenamed"
    assert not [
        s for s in host.sql() if "RENAME TO helios_initdb" in s or "DROP DATABASE helios" in s
    ]
    assert not _marker(host).exists()


def test_a_migrated_public_database_is_refused(tmp_path: Path) -> None:
    host, public, master = _host(tmp_path, helios=database(REV, "live-public", 3))

    result = host.run("recover.sh", str(public), str(master))

    assert result.returncode == 1 and "use swap.sh" in result.stderr
    _no_change(host, {"postgres": None, "helios": "live-public"})


def test_a_present_master_is_inventoried_and_refused(tmp_path: Path) -> None:
    before = {"postgres": None, "helios": None, "helios_work": "unpublished-month"}
    host, public, master = _host(
        tmp_path, helios=database(), helios_work=database(REV, "unpublished-month", 4242)
    )

    result = host.run("recover.sh", str(public), str(master))

    assert result.returncode == 1 and "a master exists" in result.stderr
    assert f"helios_work holds: alembic {REV}, current_menu rows 4242" in result.stdout
    _no_change(host, before)


def test_a_bad_master_dump_leaves_public_unpromoted(tmp_path: Path) -> None:
    host, public, _ = _host(tmp_path, helios=database())
    bad = host.dump("cut.dump", truncated=True)

    result = host.run("recover.sh", str(public), str(bad))

    assert result.returncode == 1
    assert host.tags()["helios"] is None and "helios_work" not in host.tags()
    assert not _marker(host).exists()
