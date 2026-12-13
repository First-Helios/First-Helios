"""swap.sh under injected faults (review R3, ADR-0030 Amendment 4).

The review's reproductions: ``{"passed": "false"}`` passed the gate check (a non-empty string is
truthy), invalid JSON plus an owner reason reached the rename, nothing tied the report to the dump,
and a failure starting the API after the rename exited before the rollback ran. Here an invalid or
mismatched report is refused before public changes, and every failure after the rename starts
ends with public on a known database: the swapped one after a pass, the previous one otherwise.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from apps.menu_pipeline.gate_artifact import SCHEMA, SUMMARY
from test.pipeline_host_fake import database
from test.pipeline_host_support import BASH, OLD_REV, REV, FakeHost

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(BASH is None, reason="no bash")
RUN = "20261210T180000Z"


def gate(**changes: Any) -> dict[str, Any]:
    """A valid gate report; ``changes`` override its fields."""
    side = {key: {"text": REV, "digest": "ab" * 32}.get(kind, 1) for key, kind in SUMMARY.items()}
    doc = {
        "schema": SCHEMA,
        "run_id": RUN,
        "passed": True,
        "stop_reasons": [],
        "public": side,
        "master": side,
        "lost": [],
    }
    return doc | changes


class Swap:
    def __init__(self, tmp_path: Path) -> None:
        self.host = FakeHost.create(
            tmp_path,
            {
                "postgres": database(),
                "helios": database(REV, "public-v1", 5),
                "helios_prev": database(REV, "public-v0", 4),
                "helios_work": database(REV, "master", 6),
            },
        )
        self.dump = self.host.dump("helios_work-swap.dump", tag="candidate", rows=6)
        self.backups = tmp_path / "backups"
        self.backups.mkdir()
        self.run_dir = self.host.root / "var" / "pipeline-host"
        self.run_dir.mkdir(parents=True)
        self.awaiting = self.run_dir / "AWAITING_SWAP"
        self.awaiting.write_text(f"run={RUN}\ngate_exit=0\nfailed_step=None\n", encoding="utf-8")
        self.state_file = self.run_dir / "SWAP_STATE"

    def run(self, report: object, *extra: str) -> Any:
        path = self.backups.parent / "gate.json"
        path.write_text(report if isinstance(report, str) else json.dumps(report), "utf-8")
        return self.host.run("swap.sh", str(path), str(self.dump), str(self.backups), *extra)

    def rollback(self) -> Any:
        return self.host.run("swap.sh", "--rollback")

    def public(self) -> str | None:
        return self.host.tags().get("helios")

    def renamed(self) -> bool:
        return any("RENAME TO helios_prev" in s for s in self.host.sql())


@pytest.fixture
def swap(tmp_path: Path) -> Swap:
    return Swap(tmp_path)


def test_a_bound_passing_gate_swaps_and_clears_the_markers(swap: Swap) -> None:
    result = swap.run(gate())

    assert result.returncode == 0, result.stderr
    assert swap.public() == "candidate" and swap.host.tags()["helios_prev"] == "public-v1"
    assert not swap.awaiting.exists() and not swap.state_file.exists()
    assert swap.host.state()["api"] == "up"
    # the two renames are one statement: one transaction
    assert any(
        "RENAME TO helios_prev" in " ".join(c) and "helios_next RENAME TO helios" in " ".join(c)
        for c in swap.host.calls()
    )
    (bind,) = [c for c in swap.host.calls() if "apps.menu_pipeline.swap_gate" in c]
    assert bind[bind.index("--master") + 1] == "helios_next" and "--reviewed" in bind


@pytest.mark.parametrize(
    ("report", "message"),
    [
        (gate(passed="false"), "passed: 'false' is not true or false"),
        (gate(passed=0), "passed: 0 is not true or false"),
        ("{not json", "gate_artifact"),
        (gate(passed=True, stop_reasons=["rows fall 6%"]), "passed is True with 1 stop reasons"),
        (gate(schema="helios.swap-gate/1"), "schema"),
        (gate(run_id="20261110T180000Z"), "AWAITING_SWAP waits for run"),
        ({k: v for k, v in gate().items() if k != "master"}, "master: not an object"),
    ],
    ids=[
        "string-false",
        "int-zero",
        "invalid-json",
        "disagreeing",
        "old-schema",
        "other-run",
        "no-master",
    ],
)
@pytest.mark.parametrize("reason", [(), ("owner: go",)], ids=["no-reason", "with-reason"])
def test_an_invalid_report_is_refused_before_anything_changes(
    swap: Swap, report: object, message: str, reason: tuple[str, ...]
) -> None:
    result = swap.run(report, *reason)

    assert result.returncode == 1
    assert message in result.stderr and "no owner reason overrides" in result.stderr
    assert swap.public() == "public-v1"
    assert not [c for c in swap.host.calls() if "pg_dump" in c or "pg_restore" in c]


def test_a_stopped_gate_needs_the_owners_reason(swap: Swap) -> None:
    stopped = gate(passed=False, stop_reasons=["1 lost venues unclassified: [7]"])

    refused = swap.run(stopped)
    assert refused.returncode == 1 and "ask the owner" in refused.stderr
    assert swap.public() == "public-v1"

    swap.host.update(gate={"exit": 1})  # the candidate repeats the reviewed stop
    accepted = swap.run(stopped, "owner 2026-12-12: venue 7 closed")
    assert accepted.returncode == 0, accepted.stderr
    assert "going ahead on the owner's word: owner 2026-12-12: venue 7 closed" in accepted.stdout
    assert swap.public() == "candidate"


@pytest.mark.parametrize("reason", [(), ("owner: go",)], ids=["no-reason", "with-reason"])
def test_a_candidate_that_is_not_the_reviewed_one_is_refused(
    swap: Swap, reason: tuple[str, ...]
) -> None:
    swap.host.update(gate={"exit": 3, "stderr": "swap_gate: refused: master.current_menu_digest"})

    result = swap.run(gate(), *reason)

    assert result.returncode == 1 and "is not what the gate report describes" in result.stderr
    assert swap.public() == "public-v1" and not swap.renamed()
    assert swap.host.tags()["helios_next"] == "candidate", "kept for a look"


def test_a_passed_review_whose_candidate_now_stops_needs_a_reason(swap: Swap) -> None:
    swap.host.update(gate={"exit": 1})

    result = swap.run(gate())

    assert result.returncode == 1 and "candidate's gate stops" in result.stderr
    assert swap.public() == "public-v1" and not swap.renamed()


def test_a_revision_mismatch_is_refused(swap: Swap) -> None:
    swap.dump.write_bytes(swap.host.dump("old.dump", rev=OLD_REV, tag="candidate").read_bytes())

    result = swap.run(gate())

    assert result.returncode == 1 and "deploy the matching code first" in result.stderr
    assert swap.public() == "public-v1" and not swap.renamed()


def _rolled_back(swap: Swap) -> None:
    assert swap.public() == "public-v1"
    assert swap.host.state()["api"] == "up"
    assert not swap.state_file.exists()
    assert swap.awaiting.exists(), "no swap happened: the run still awaits its reader"


@pytest.mark.parametrize(
    ("fault", "renamed"),
    [
        ("stop api", False),  # the first step that touches serving
        ("RENAME TO helios_prev", False),  # the rename transaction itself
        ("up -d api", True),  # the review's case: the API won't start after the rename
    ],
)
def test_a_failure_after_the_api_stops_rolls_back(swap: Swap, fault: str, renamed: bool) -> None:
    swap.host.fault(fault)

    result = swap.run(gate())

    assert result.returncode != 0
    assert "rolling back" in result.stdout
    _rolled_back(swap)
    if renamed:
        assert swap.host.tags()["helios_failed"] == "candidate"
    else:
        assert swap.host.tags()["helios_next"] == "candidate"


def test_a_failed_check_rolls_back(swap: Swap) -> None:
    swap.host.update(http={"/v1/price-index/cells": 500})

    result = swap.run(gate())

    assert result.returncode == 1 and "a check failed: rolled back" in result.stderr
    _rolled_back(swap)
    assert swap.host.tags()["helios_failed"] == "candidate"


@pytest.mark.parametrize(
    ("fault", "public_after_kill"), [("stop api", "public-v1"), ("up -d api", "candidate")]
)
def test_a_killed_swap_blocks_the_next_one_until_rollback(
    swap: Swap, fault: str, public_after_kill: str
) -> None:
    swap.host.fault(fault, kill_parent=True)

    killed = swap.run(gate())

    assert killed.returncode == -9
    assert swap.public() == public_after_kill
    assert "phase=renam" in swap.state_file.read_text(encoding="utf-8")

    again = swap.run(gate())
    assert again.returncode == 1 and "run swap.sh --rollback first" in again.stderr

    rolled = swap.rollback()
    assert rolled.returncode == 0, rolled.stderr
    _rolled_back(swap)


def test_rollback_after_a_finished_swap_restores_the_previous_public(swap: Swap) -> None:
    assert swap.run(gate()).returncode == 0

    result = swap.rollback()

    assert result.returncode == 0, result.stderr
    assert swap.public() == "public-v1" and swap.host.tags()["helios_failed"] == "candidate"


def test_rollback_without_a_previous_database_refuses(swap: Swap) -> None:
    state = swap.host.state()
    del state["dbs"]["helios_prev"]
    swap.host.write_state(state)

    result = swap.rollback()

    assert result.returncode == 1 and "no helios_prev" in result.stderr
    assert swap.public() == "public-v1"
