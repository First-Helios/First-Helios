"""restore.sh under injected faults (review R1, ADR-0030 Amendment 4).

The review's reproduction: a checksum that failed inside the log line still let the script drop
and recreate the destination before the input redirection failed. Every bad input below must
leave the destination's sentinel intact and send no DROP for it.
"""

from __future__ import annotations

import hashlib
import os
from typing import TYPE_CHECKING

import pytest

from test.pipeline_host_fake import database
from test.pipeline_host_support import BASH, OLD_REV, REV, FakeHost

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(BASH is None, reason="no bash")


@pytest.fixture
def host(tmp_path: Path) -> FakeHost:
    return FakeHost.create(
        tmp_path,
        {
            "postgres": database(),
            "helios": database(REV, "public", 5),
            "helios_work": database(REV, "master-sentinel", 7),
        },
    )


def _untouched(host: FakeHost) -> None:
    assert host.tags() == {"postgres": None, "helios": "public", "helios_work": "master-sentinel"}
    dropped = [s for s in host.sql() if s.startswith("DROP DATABASE IF EXISTS helios_work ")]
    renamed = [s for s in host.sql() if s.startswith("ALTER DATABASE helios_work ")]
    assert dropped == [] and renamed == []


def test_a_verified_dump_replaces_the_master(host: FakeHost) -> None:
    dump = host.dump("work.dump", tag="restored", rows=11)

    result = host.run("restore.sh", "pi", "helios_work", str(dump))

    assert result.returncode == 0, result.stderr
    assert host.tags() == {"postgres": None, "helios": "public", "helios_work": "restored"}
    assert host.state()["dbs"]["helios_work"]["fence_stale"] is False
    statements = host.sql()
    # restored and verified in staging before the one rename transaction touches helios_work
    lock = statements.index("select menu.lock_admission()")
    swap = statements.index(
        "ALTER DATABASE helios_work RENAME TO helios_work_replaced",
    )
    assert lock < swap
    assert statements[swap + 1] == "ALTER DATABASE helios_work_restore RENAME TO helios_work"
    assert "DROP DATABASE helios_work_replaced WITH (FORCE)" in statements
    assert "verified helios_work_restore: alembic aaaaaaaaaaaa" in result.stdout


def test_a_dump_into_a_new_database_needs_no_replace(host: FakeHost) -> None:
    dump = host.dump("work.dump", rev=OLD_REV, tag="laptop")

    result = host.run("restore.sh", "pi", "helios_laptop", str(dump))

    assert result.returncode == 0, result.stderr
    assert host.tags()["helios_laptop"] == "laptop"
    assert "helios_laptop_restore" not in host.tags()


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda h: h.root.parent / "absent.dump", "no such dump"),
        (lambda h: h.root.parent, "no such dump"),  # a directory
        (lambda h: _write(h.root.parent / "empty.dump", b""), "the dump is empty"),
        (lambda h: _write(h.root.parent / "junk.dump", b"not a dump"), "pg_restore cannot read"),
        (lambda h: h.dump("cut.dump", truncated=True), "pg_restore failed"),
        (lambda h: h.dump("newer.dump", rev="cccccccccccc"), "not in this checkout"),
    ],
    ids=["missing", "directory", "empty", "unreadable-archive", "truncated", "unknown-revision"],
)
def test_a_bad_dump_leaves_the_master_intact(host: FakeHost, make: object, message: str) -> None:
    dump = make(host)  # type: ignore[operator]

    result = host.run("restore.sh", "pi", "helios_work", str(dump))

    assert result.returncode == 1
    assert message in result.stderr
    _untouched(host)
    assert "helios_work_restore" not in host.tags(), "a failed staging copy is dropped"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_an_unreadable_dump_is_refused(host: FakeHost) -> None:
    dump = host.dump("locked.dump")
    dump.chmod(0)

    result = host.run("restore.sh", "pi", "helios_work", str(dump))

    assert result.returncode == 1 and "cannot read the dump" in result.stderr
    _untouched(host)


def test_a_wrong_digest_is_refused_and_the_right_one_accepted(host: FakeHost) -> None:
    dump = host.dump("work.dump")
    right = hashlib.sha256(dump.read_bytes()).hexdigest()

    wrong = host.run("restore.sh", "pi", "helios_work", str(dump), "0" * 64)
    assert wrong.returncode == 1 and f"sha256 is {right}" in wrong.stderr
    _untouched(host)

    ok = host.run("restore.sh", "pi", "helios_work", str(dump), right)
    assert ok.returncode == 0, ok.stderr
    assert host.tags()["helios_work"] == "new"


def test_too_little_space_for_a_second_copy_is_refused(host: FakeHost) -> None:
    host.update(df_avail_kb=1024)

    result = host.run("restore.sh", "pi", "helios_work", str(host.dump("work.dump")))

    assert result.returncode == 1 and "KiB free" in result.stderr
    _untouched(host)


@pytest.mark.parametrize(
    "fault",
    [
        "pg_database where datname = 'helios_work'",  # the target's state
        "setval",  # the fence reset
        "lock_admission",  # the disposable admission
        "RENAME TO helios_work_replaced",  # the promotion itself
    ],
)
def test_a_failure_at_any_step_before_the_promotion_keeps_the_master(
    host: FakeHost, fault: str
) -> None:
    host.fault(fault)

    result = host.run("restore.sh", "pi", "helios_work", str(host.dump("work.dump")))

    assert result.returncode == 1
    assert host.tags()["helios_work"] == "master-sentinel"


def test_an_unreset_fence_fails_the_admission_check(host: FakeHost) -> None:
    # The fake refuses a Menu admission on a restored copy until the fence is reset, as
    # PostgreSQL does on a younger cluster: skipping the reset must fail before the promotion.
    host.fault("setval", exit=0)

    result = host.run("restore.sh", "pi", "helios_work", str(host.dump("work.dump")))

    assert result.returncode == 1 and "a Menu admission fails" in result.stderr
    _untouched(host)


def test_a_leftover_replaced_copy_stops_the_restore(host: FakeHost) -> None:
    state = host.state()
    state["dbs"]["helios_work_replaced"] = database(REV, "previous", 3)
    host.write_state(state)

    result = host.run("restore.sh", "pi", "helios_work", str(host.dump("work.dump")))

    assert result.returncode == 1 and "helios_work_replaced exists" in result.stderr
    assert host.tags()["helios_work_replaced"] == "previous"
    assert host.tags()["helios_work"] == "master-sentinel"


def test_an_unknown_database_state_stops_before_any_change(host: FakeHost) -> None:
    host.fault("pg_database where datname = 'helios_work_replaced'", exit=6)

    result = host.run("restore.sh", "pi", "helios_work", str(host.dump("work.dump")))

    assert result.returncode == 1 and "could not check whether" in result.stderr
    assert not [s for s in host.sql() if s.startswith(("DROP", "CREATE", "ALTER"))]


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path
