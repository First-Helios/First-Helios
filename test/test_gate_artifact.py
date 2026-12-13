"""The gate report as a trusted artifact (review R3, ADR-0030 Amendment 4).

``gate_artifact`` validates a reviewed report on the Pi's host python; ``swap_gate --reviewed``
holds a fresh gate on the restored candidate against it.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from apps.menu_pipeline import gate_artifact, swap_gate
from apps.menu_pipeline.gate_artifact import INVALID, awaited_run, differences, problems
from test.test_pipeline_host_swap import RUN, gate

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def test_a_valid_report_has_no_problems() -> None:
    assert problems(gate()) == []
    assert problems(gate(run_id=None)) == [], "a gate run by hand has no run"
    stopped = gate(passed=False, stop_reasons=["rows fall 6%"])
    assert problems(stopped) == []


@pytest.mark.parametrize(
    ("doc", "problem"),
    [
        ([], "not a JSON object"),
        (gate(passed="false"), "passed: 'false' is not true or false"),
        (gate(passed=None), "passed: None is not true or false"),
        (gate(stop_reasons="none"), "stop_reasons: not a list of text"),
        (gate(passed=False, stop_reasons=[]), "passed is False with 0 stop reasons"),
        (gate(run_id=""), "run_id: '' is not text"),
        (gate(lost=[{"subject_id": "7", "kinds": []}]), "lost: not a list"),
        (gate(master=gate()["master"] | {"current_menu_rows": True}), "master.current_menu_rows"),
        (gate(public=gate()["public"] | {"venues_digest": "abc"}), "public.venues_digest"),
        (gate(public=gate()["public"] | {"median_minor": 1.5}), "public.median_minor"),
    ],
)
def test_problems(doc: object, problem: str) -> None:
    assert any(problem in line for line in problems(doc)), problems(doc)


def test_null_index_figures_are_valid_for_an_empty_index() -> None:
    side = gate()["public"] | {"median_minor": None, "priced_count": None}
    assert problems(gate(public=side)) == []


def test_the_awaited_run_must_be_the_reports(tmp_path: Path) -> None:
    marker = tmp_path / "AWAITING_SWAP"
    assert awaited_run(marker) is None
    marker.write_text(f"run={RUN}\ngate_exit=0\n", encoding="utf-8")
    assert awaited_run(marker) == RUN
    assert problems(gate(), awaited_run(marker)) == []
    assert problems(gate(run_id="other"), awaited_run(marker))
    marker.write_text("gate_exit=0\n", encoding="utf-8")
    assert problems(gate(), awaited_run(marker)), "a marker without a run matches nothing"


def test_differences_name_what_changed() -> None:
    reviewed = gate()
    assert differences(reviewed, gate(run_id="other")) == [], "the run is the review's own"
    moved = gate(master=reviewed["master"] | {"current_menu_digest": "cd" * 32})
    assert differences(reviewed, moved) == [
        f"master.current_menu_digest: reviewed {'ab' * 32!r}, now {'cd' * 32!r}"
    ]
    public = gate(public=reviewed["public"] | {"current_menu_rows": 2})
    assert differences(reviewed, public) == ["public.current_menu_rows: reviewed 1, now 2"]
    lost = gate(lost=[{"subject_id": 7, "kinds": ["unsectioned"], "records": []}])
    assert differences(reviewed, lost) == ["lost: the lost venues or their kinds differ"]
    stopped = gate(passed=False, stop_reasons=["x"])
    assert len(differences(reviewed, stopped)) == 2  # noqa: PLR2004 - verdict and reasons


def _cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int | str | None, str, str]:
    code: int | str | None = 0
    try:
        gate_artifact.main(argv)
    except SystemExit as stop:
        code = stop.code
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "gate.json"
    path.write_text(json.dumps(gate()), encoding="utf-8")
    assert _cli([str(path)], capsys)[:2] == (0, "passed\n")
    path.write_text(json.dumps(gate(passed=False, stop_reasons=["x"])), encoding="utf-8")
    assert _cli([str(path)], capsys)[:2] == (0, "stopped\n")
    path.write_text(json.dumps(gate(passed="false")), encoding="utf-8")
    code, out, err = _cli([str(path)], capsys)
    assert (code, out) == (INVALID, "") and "passed: 'false'" in err
    path.write_text("{", encoding="utf-8")
    assert _cli([str(path)], capsys)[0] == INVALID
    assert _cli([str(tmp_path / "absent.json")], capsys)[0] == INVALID


def test_the_module_parses_as_python_3_10() -> None:
    """swap.sh runs it with the Pi's system python3 (3.10)."""
    source = Path(gate_artifact.__file__).read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 10))
    imports = {
        alias.name.split(".")[0]
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in (
            node.names if isinstance(node, ast.Import) else [ast.alias(node.module or "")]
        )
    }
    assert imports <= {"__future__", "argparse", "json", "re", "sys", "pathlib", "typing"}


# --- swap_gate on the schema ------------------------------------------------------------------


def test_the_gate_report_is_a_valid_bound_artifact(session: Session) -> None:
    report = json.loads(json.dumps(swap_gate.gate_report(session, session, RUN), default=str))
    assert problems(report) == []
    assert report["run_id"] == RUN
    assert report["public"] == report["master"], "one database, one attestation"
    assert differences(report, report) == []


def _main(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reviewed: Any,
) -> tuple[int | str | None, str]:
    monkeypatch.setattr(swap_gate, "_read_only", lambda _name: contextlib.nullcontext(session))
    monkeypatch.setattr("sys.stdin", io.StringIO(reviewed))
    code: int | str | None = 0
    try:
        swap_gate.main(["--master", "helios_next", "--reviewed", "-"])
    except SystemExit as stop:
        code = stop.code
    return code, capsys.readouterr().err


def test_reviewed_mode_passes_only_the_reviewed_candidate(
    session: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = json.dumps(swap_gate.gate_report(session, session, RUN), default=str)
    assert _main(session, monkeypatch, capsys, report)[0] == 0

    other = json.loads(report)
    other["master"]["current_menu_digest"] = "0" * 64
    code, err = _main(session, monkeypatch, capsys, json.dumps(other))
    assert code == INVALID and "refused: master.current_menu_digest" in err

    code, err = _main(session, monkeypatch, capsys, json.dumps(other | {"passed": "false"}))
    assert code == INVALID and "passed: 'false'" in err

    assert _main(session, monkeypatch, capsys, "{")[0] == INVALID
