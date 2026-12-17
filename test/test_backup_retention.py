"""Retention by whole night (ADR-0031 D1): ``apps.menu_pipeline.backup_retention``.

The input is restic 0.19's ``forget --dry-run --json`` over the manifest snapshots alone
(``--path /manifest.json``): one group, its kept and removed snapshots. The module prints the
kept night tags; ``backup.sh`` keeps every snapshot with one of them and forgets the rest.
"""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path
from typing import Any

import pytest

from apps.menu_pipeline import backup_retention
from apps.menu_pipeline.backup_retention import RetentionError, incomplete_nights, kept_nights


def _snapshot(night: str) -> dict[str, Any]:
    return {
        "time": f"{night[:4]}-{night[4:6]}-{night[6:8]}T09:00:00Z",
        "hostname": "helios-pi",
        "paths": ["/manifest.json"],
        "tags": [f"night-{night}T090000Z"],
        "id": night * 4,
        "short_id": night,
    }


def _group(keep: list[str], remove: list[str] = ()) -> dict[str, Any]:  # type: ignore[assignment]
    return {
        "tags": None,
        "host": "helios-pi",
        "paths": ["/manifest.json"],
        "keep": [_snapshot(n) for n in keep],
        "remove": [_snapshot(n) for n in remove],
        "reasons": [{"snapshot": _snapshot(n), "matches": ["daily snapshot"]} for n in keep],
    }


def test_the_kept_manifests_name_the_nights_to_keep() -> None:
    groups = [_group(keep=["20261130", "20261123", "20261101"], remove=["20261031"])]

    assert kept_nights(groups) == [
        "night-20261101T090000Z",
        "night-20261123T090000Z",
        "night-20261130T090000Z",
    ]


@pytest.mark.parametrize(
    ("groups", "message"),
    [
        ([], "non-empty list"),
        ({"keep": []}, "non-empty list"),
        ([_group(keep=[])], "keeps no night"),
        ([{**_group(keep=["20261130"]), "paths": ["/helios.dump"]}], "not the manifests alone"),
        (
            [_group(keep=["20261130"]), {**_group(keep=["20261129"]), "paths": ["/files"]}],
            "not the manifests alone",
        ),
    ],
)
def test_a_dry_run_that_could_forget_too_much_is_refused(groups: Any, message: str) -> None:
    # An empty keep list would forget every snapshot; a dry run over other paths would pick
    # nights by their dumps, not by their manifests.
    with pytest.raises(RetentionError, match=message):
        kept_nights(groups)


def test_a_kept_manifest_must_carry_exactly_one_night_tag() -> None:
    group = _group(keep=["20261130"])
    group["keep"][0]["tags"] = ["manual"]
    with pytest.raises(RetentionError, match="single night tag"):
        kept_nights([group])


def test_the_cli_prints_one_tag_per_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    payload = json.dumps([_group(keep=["20261130", "20261129"])])
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))

    backup_retention.main([])

    assert capsys.readouterr().out.splitlines() == [
        "night-20261129T090000Z",
        "night-20261130T090000Z",
    ]


@pytest.mark.parametrize("payload", ["not json", "[]"])
def test_the_cli_exits_1_and_prints_nothing_on_bad_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], payload: str
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))

    with pytest.raises(SystemExit) as exit_info:
        backup_retention.main([])

    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "backup_retention:" in captured.err


# --- whole nights in a repository (review R9) -------------------------------------------------


def _member(night: str, paths: list[str]) -> dict[str, Any]:
    return {"paths": paths, "tags": [f"night-{night}T090000Z"], "hostname": "helios-pi"}


def _whole(night: str) -> list[dict[str, Any]]:
    files = [
        "/home/orangepi/First-Helios/var/replay",
        "/home/orangepi/First-Helios/DEPLOYED_COMMIT",
    ]
    return [
        _member(night, ["/helios.dump"]),
        _member(night, ["/helios_work.dump"]),
        _member(night, files),
        _member(night, ["/manifest.json"]),
    ]


def test_whole_nights_have_no_missing_members() -> None:
    snapshots = _whole("20261130") + _whole("20261201")
    nights = ["night-20261130T090000Z", "night-20261201T090000Z"]
    assert incomplete_nights(snapshots, nights) == {}


def test_a_kept_night_without_its_public_dump_is_named() -> None:
    # The review's laptop case: restic's per-path policy dropped the night's /helios.dump.
    snapshots = [s for s in _whole("20261201") if s["paths"] != ["/helios.dump"]]
    snapshots += [_member("20261201", ["/helios.dump"]) | {"tags": ["night-20261201T100000Z"]}]
    assert incomplete_nights(snapshots, ["night-20261201T090000Z"]) == {
        "night-20261201T090000Z": ["/helios.dump"]
    }


def test_the_cli_forgets_nothing_when_a_kept_night_is_incomplete(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Any
) -> None:
    snapshots = tmp_path / "snapshots.json"
    snapshots.write_text(json.dumps(_whole("20261130") + _whole("20261201")[1:]), "utf-8")
    payload = json.dumps([_group(keep=["20261130", "20261201"])])
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))

    with pytest.raises(SystemExit) as exit_info:
        backup_retention.main(["--snapshots", str(snapshots)])

    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "night-20261201T090000Z lacks /helios.dump" in captured.err


def test_the_cli_prints_the_nights_when_all_are_whole(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Any
) -> None:
    snapshots = tmp_path / "snapshots.json"
    snapshots.write_text(json.dumps(_whole("20261130")), "utf-8")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps([_group(keep=["20261130"])])))

    backup_retention.main(["--snapshots", str(snapshots)])

    assert capsys.readouterr().out.splitlines() == ["night-20261130T090000Z"]


def test_the_module_parses_as_python_3_10() -> None:
    """backup.sh and laptop-copy.sh run it with the host's system python3 (the Pi's is 3.10)."""
    source = Path(backup_retention.__file__).read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 10))
    modules = {
        alias.name.split(".")[0]
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
    }
    assert modules <= {"__future__", "argparse", "json", "re", "sys", "pathlib", "typing"}
