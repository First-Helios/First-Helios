"""The pipeline host's batch loop (ADR-0030 D2), with every host action faked."""

from __future__ import annotations

import ast
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from apps.menu_pipeline import batch_loop
from apps.menu_pipeline.batch_loop import (
    AWAITING,
    CONTAINER_PREFIX,
    COOL_TO,
    EXTRACT,
    FETCH,
    GATE,
    GOLD,
    PAUSE_AT,
    REPORT,
    RESCORE,
    RESUME_AT,
    SPOT_CHECK,
    Config,
    GpuWatch,
    Host,
    Loop,
    cli_command,
    fetch_done,
    parse_args,
    same_commit,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

END_MODULES = (RESCORE, GOLD, GATE, SPOT_CHECK, REPORT)
WRAPPED = [RESCORE, GOLD, GATE, SPOT_CHECK, REPORT]  # a normal end, in order


class FakeHost:
    """Records commands and answers each CLI with a summary line."""

    def __init__(
        self,
        fetched: list[int] | None = None,
        *,
        fail: str | None = None,
        gpu: list[int] | None = None,
        on_sleep: Path | None = None,
        end_status: Mapping[str, int] | None = None,
        gate_report: Callable[[int, str], object] | None = None,
    ) -> None:
        self.fetched = list(fetched or [])
        self.fail = fail  # "fetch" or "extract": that CLI exits 1
        self.gpu_readings = list(gpu or [])
        self.on_sleep = on_sleep  # a STOP file the first sleep creates
        self.end_status = dict(end_status or {})  # end-of-run module -> exit status
        # what the gate writes to --out, from its exit status and --run-id (None: nothing)
        self.gate_report = gate_report if gate_report is not None else _gate_report
        self.commands: list[list[str]] = []  # the pipeline CLIs (fetch, extract)
        self.ends: list[list[str]] = []  # the end-of-run steps, in order
        self.envs: list[Mapping[str, str] | None] = []
        self.docker_calls: list[tuple[str, str]] = []
        self.sleeps: list[float] = []

    def end_modules(self) -> list[str]:
        return [next(m for m in END_MODULES if m in command) for command in self.ends]

    def run(
        self, command: Sequence[str], out: Path, err: Path, env: Mapping[str, str] | None
    ) -> int:
        err.write_text("")
        module = next((m for m in END_MODULES if m in command), None)
        if module is not None:
            self.ends.append(list(command))
            out.write_text("")
            status = self.end_status.get(module, 0)
            if module == GATE:
                report = self.gate_report(status, _arg(command, "--run-id"))
                if report is not None:
                    path = Path(_arg(command, "--out"))
                    path.write_text(report if isinstance(report, str) else json.dumps(report))
            return status
        self.commands.append(list(command))
        self.envs.append(env)
        if FETCH in command:
            summary = {"fetched": self.fetched.pop(0), "outcomes": {"ok": 1}}
            out.write_text("menu-page run complete: " + json.dumps(summary) + "\n")
            return 1 if self.fail == "fetch" else 0
        summary = {"due": 3, "extracted": 2, "reused_outputs": 1, "failed": {}}
        if "--no-model" in command:
            summary["refused_chunk_calls"] = 4
        out.write_text("extraction run complete: " + json.dumps(summary) + "\n")
        return 1 if self.fail == "extract" else 0

    def gpu(self) -> int | None:
        return self.gpu_readings.pop(0) if self.gpu_readings else 70

    def docker(self, action: str, container: str) -> None:
        self.docker_calls.append((action, container))

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if self.on_sleep is not None:
            self.on_sleep.touch()

    def host(self) -> Host:
        return Host(
            run=self.run,
            soc=lambda: 60.0,
            gpu=self.gpu,
            docker=self.docker,
            sleep=self.sleep,
            now=lambda: datetime(2026, 11, 24, tzinfo=UTC),
        )


def _gate_report(status: int, run_id: str) -> object:
    """What swap_gate writes for a verdict (exit 0 or 1); nothing for an error."""
    if status not in {0, 1}:
        return None
    from test.test_pipeline_host_swap import gate  # noqa: PLC0415 - one valid report

    reasons = [] if status == 0 else ["1 lost venues unclassified: [7]"]
    return gate(run_id=run_id, passed=status == 0, stop_reasons=reasons)


def _config(tmp_path: Path, **overrides: object) -> Config:
    values: dict[str, object] = {
        "host": "pi",
        "phase": "full",
        "batch": 50,
        "stop_every": 10,
        "data_dir": tmp_path,
        "code_dir": tmp_path,
    } | overrides
    return Config(**values)  # type: ignore[arg-type]


def _master(tmp_path: Path, host: str = "pi", commit: str = "87108bb") -> None:
    run_dir = tmp_path / "var" / "pipeline-host"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "MASTER").write_text(f"host={host}\ncommit={commit}\nmoved_at=x\n")
    (tmp_path / "DEPLOYED_COMMIT").write_text("87108bb1234\n")


def _progress(tmp_path: Path) -> str:
    return (tmp_path / "var" / "pipeline-host" / "logs" / "progress.log").read_text()


def test_runs_batches_until_a_fetch_takes_fewer_than_the_batch(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([50, 50, 12])

    status = Loop(_config(tmp_path), fake.host()).run()

    assert status == 0
    modules = [FETCH if FETCH in c else EXTRACT for c in fake.commands]
    assert modules == [FETCH, EXTRACT] * 3
    log = _progress(tmp_path)
    assert "batch 003 full" in log and "fetched 12 < 50: nothing left, done" in log
    assert "model_pages=1" in log
    assert fake.end_modules() == WRAPPED


def test_stops_every_n_batches_for_a_swap(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([50] * 5)

    assert Loop(_config(tmp_path, stop_every=2), fake.host()).run() == 0
    assert len(fake.commands) == 4
    assert "2 batches: swap due, stopping" in _progress(tmp_path)


def test_numbering_continues_from_logged_batches(tmp_path: Path) -> None:
    _master(tmp_path)
    logs = tmp_path / "var" / "pipeline-host" / "logs"
    logs.mkdir()
    (logs / "batch-001-fetch.out").write_text("")
    (logs / "batch-002-fetch.out").write_text("")

    Loop(_config(tmp_path), FakeHost([3]).host()).run()

    assert (logs / "batch-003-fetch.out").exists()


def test_a_stop_file_stops_before_any_batch(tmp_path: Path) -> None:
    _master(tmp_path)
    (tmp_path / "var" / "pipeline-host" / "STOP").touch()
    fake = FakeHost([50])

    assert Loop(_config(tmp_path), fake.host()).run() == 0
    assert fake.commands == []
    assert "STOP file" in _progress(tmp_path)


@pytest.mark.parametrize(("fail", "commands"), [("fetch", 1), ("extract", 2)])
def test_a_failed_cli_stops_the_loop(tmp_path: Path, fail: str, commands: int) -> None:
    _master(tmp_path)
    fake = FakeHost([50, 50], fail=fail)

    assert Loop(_config(tmp_path), fake.host()).run() == 1
    assert len(fake.commands) == commands, "a failed fetch is not followed by an extract"
    assert "a CLI failed" in _progress(tmp_path)


def test_fetch_phase_never_extracts(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([50, 7])

    assert Loop(_config(tmp_path, phase="fetch"), fake.host()).run() == 0
    assert all(FETCH in c for c in fake.commands) and len(fake.commands) == 2


def test_no_model_phase_runs_one_extraction_without_a_server(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost()
    config = _config(tmp_path, phase="extract-no-model", server="http://192.168.1.183:8083")

    assert Loop(config, fake.host()).run() == 0
    (command,) = fake.commands
    assert EXTRACT in command and "--no-model" in command and "--server" not in command
    assert "refused_chunk_calls=4" in _progress(tmp_path)


def test_extract_phase_passes_the_remote_server(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost()
    config = _config(tmp_path, phase="extract", server="http://192.168.1.183:8083")

    assert Loop(config, fake.host()).run() == 0
    (command,) = fake.commands
    assert command[-2:] == ["--server", "http://192.168.1.183:8083"]


# -- the end of a run (ADR-0030 Amendment 1) ---------------------------------------------

RUN = "20261124T000000Z"  # FakeHost's clock


def _run_dir(tmp_path: Path) -> Path:
    return tmp_path / "var" / "pipeline-host"


def _arg(command: Sequence[str], flag: str) -> str:
    return command[command.index(flag) + 1]


def test_a_normal_end_wraps_gates_and_waits_for_a_reader(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([50, 12])

    assert Loop(_config(tmp_path), fake.host()).run() == 0

    assert fake.end_modules() == WRAPPED
    rescore, gold, gate, spot, report = fake.ends
    assert rescore[-2:] == ["-m", RESCORE] and gold[-2:] == ["-m", GOLD]
    reports = _run_dir(tmp_path) / "reports" / RUN
    assert gate[gate.index(GATE) + 1 :] == [
        *("--public", "helios", "--master", "helios_work"),
        *("--out", str(reports / "gate.json")),
        *("--run-id", RUN),  # swap.sh matches it with AWAITING_SWAP's run (R3)
    ]
    assert (_arg(spot, "--run-id"), _arg(spot, "--out-dir")) == (RUN, str(reports / "spot-check"))
    assert _arg(report, "--end-reason") == "done" and "--failed-step" not in report
    assert _arg(report, "--logs") == str(_run_dir(tmp_path) / "logs")
    assert reports.stat().st_mode & 0o777 == 0o777, "the Pi's worker (uid 999) writes here"
    marker = (_run_dir(tmp_path) / AWAITING).read_text()
    assert f"run={RUN}\ngate_exit=0\nfailed_step=None\n" in marker
    log = _progress(tmp_path)
    assert f"{RUN}: gate passed; no swap, awaiting a reader" in log
    assert log.index("end report") < log.index("loop end")
    # every end step has its own log files, apart from the batches'
    assert (_run_dir(tmp_path) / "logs" / f"end-{RUN}-gate.out").exists()


def test_a_stopped_gate_still_ends_the_run_cleanly(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([50] * 3, end_status={GATE: 1})

    assert Loop(_config(tmp_path, stop_every=2), fake.host()).run() == 0
    assert fake.end_modules() == WRAPPED
    assert _arg(fake.ends[-1], "--end-reason") == "swap_due"
    assert "gate_exit=1" in (_run_dir(tmp_path) / AWAITING).read_text()
    assert "gate stopped; no swap" in _progress(tmp_path)


def test_a_failed_wrap_step_skips_the_gate_and_fails_the_run(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([12], end_status={GOLD: 1})

    assert Loop(_config(tmp_path), fake.host()).run() == 1
    assert fake.end_modules() == [RESCORE, GOLD, SPOT_CHECK, REPORT]
    assert _arg(fake.ends[-1], "--failed-step") == "gold"
    marker = (_run_dir(tmp_path) / AWAITING).read_text()
    assert "gate_exit=None\nfailed_step=gold" in marker


@pytest.mark.parametrize(
    ("status", "report", "problem"),
    [
        (1, None, "no readable report"),  # the review's case: an exception exits 1 too
        (1, "{", "no readable report"),
        (0, lambda run: _gate_report(1, run), "the report says passed=False"),
        (1, lambda run: _gate_report(1, "20261110T000000Z"), "AWAITING_SWAP waits for run"),
        (0, lambda run: {"passed": "true"}, "an invalid report"),
    ],
    ids=["exit-1-no-report", "exit-1-unreadable", "exit-0-says-stopped", "other-run", "invalid"],
)
def test_a_verdict_needs_a_matching_valid_report(
    tmp_path: Path, status: int, report: object, problem: str
) -> None:
    _master(tmp_path)
    writer = (lambda _s, run: report(run)) if callable(report) else (lambda _s, _r: report)
    fake = FakeHost([12], end_status={GATE: status}, gate_report=writer)

    assert Loop(_config(tmp_path), fake.host()).run() == 1, "a failed step, not a verdict"
    assert _arg(fake.ends[-1], "--failed-step") == "gate"
    assert "failed_step=gate" in (_run_dir(tmp_path) / AWAITING).read_text()
    assert problem in _progress(tmp_path)


def test_a_gate_error_is_a_failed_step(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([12], end_status={GATE: 2})

    assert Loop(_config(tmp_path), fake.host()).run() == 1
    assert _arg(fake.ends[-1], "--failed-step") == "gate"


def test_a_stop_or_a_failed_cli_gets_the_report_only(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([50, 50], fail="extract")

    assert Loop(_config(tmp_path), fake.host()).run() == 1
    assert fake.end_modules() == [REPORT]
    assert _arg(fake.ends[0], "--end-reason") == "cli_failed"
    assert not (_run_dir(tmp_path) / AWAITING).exists()

    (_run_dir(tmp_path) / "STOP").touch()
    stopped = FakeHost([50])
    assert Loop(_config(tmp_path), stopped.host()).run() == 0
    assert stopped.end_modules() == [REPORT]
    assert _arg(stopped.ends[0], "--end-reason") == "stop_file"
    assert not (_run_dir(tmp_path) / AWAITING).exists()


def test_a_fetch_phase_gets_the_report_only(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([7])

    assert Loop(_config(tmp_path, phase="fetch"), fake.host()).run() == 0
    assert fake.end_modules() == [REPORT]
    assert _arg(fake.ends[0], "--end-reason") == "done"
    assert not (_run_dir(tmp_path) / AWAITING).exists(), "the extract phase may start next"


def test_an_extraction_phase_that_exits_0_is_a_normal_end(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost()

    assert Loop(_config(tmp_path, phase="extract-no-model"), fake.host()).run() == 0
    assert fake.end_modules() == WRAPPED
    assert _arg(fake.ends[-1], "--end-reason") == "extracted"


def test_a_run_awaiting_a_reader_refuses_the_next_start(tmp_path: Path) -> None:
    _master(tmp_path)
    Loop(_config(tmp_path), FakeHost([12]).host()).run()
    fake = FakeHost([50])

    assert Loop(_config(tmp_path), fake.host()).run() == 2
    assert (fake.commands, fake.ends) == ([], [])
    assert f"refused: run {RUN} awaits a reader" in _progress(tmp_path)

    (_run_dir(tmp_path) / AWAITING).unlink()  # the reader continues without a swap
    assert Loop(_config(tmp_path), FakeHost([12]).host()).run() == 0


def test_laptop_end_steps_get_only_the_paths_they_take(tmp_path: Path) -> None:
    data = tmp_path / "data"
    config = _config(tmp_path, host="laptop", data_dir=data, public="helios_laptop")

    def tail(module: str) -> list[str]:
        command, _ = cli_command(config, module, [], render=False, name="end-x")
        return command[command.index(module) + 1 :]

    model_paths = ["--base-dir", str(data), "--model-root", f"{data}/var/models"]
    assert tail(RESCORE) == model_paths
    assert tail(SPOT_CHECK) == ["--base-dir", str(data)]
    assert tail(GOLD) == tail(GATE) == tail(REPORT) == []
    assert parse_args(["--host", "laptop", "--public", "helios_laptop"]).public == "helios_laptop"


@pytest.mark.parametrize(
    ("marker", "reason"),
    [
        (None, "this host is not the master"),
        ({"host": "laptop", "commit": "87108bb"}, "names host 'laptop'"),
        ({"host": "pi", "commit": "5b8f62a"}, "is not DEPLOYED_COMMIT"),
    ],
)
def test_refuses_unless_the_marker_names_this_host_and_commit(
    tmp_path: Path, marker: dict[str, str] | None, reason: str
) -> None:
    if marker is not None:
        _master(tmp_path, marker["host"], marker["commit"])
    fake = FakeHost([50])

    assert Loop(_config(tmp_path), fake.host()).run() == 2
    assert fake.commands == []
    assert reason in _progress(tmp_path)


def test_same_commit_accepts_abbreviations_only() -> None:
    assert same_commit("87108bb", "87108bb1234")
    assert not same_commit("87108bb", "87108bc")
    assert not same_commit("", "87108bb")
    assert not same_commit("871", "87108bb")


def test_pi_commands_run_in_the_worker_against_the_master(tmp_path: Path) -> None:
    config = _config(tmp_path)
    fetch, env = cli_command(
        config, FETCH, ["--limit", "50", "--render"], render=True, name="007-fetch"
    )
    extract, _ = cli_command(config, EXTRACT, [], render=False, name="007-extract")

    assert env is None
    assert fetch[:3] == ["docker", "compose", "-f"] and "worker" in fetch
    worker = fetch.index("worker")
    assert fetch[worker - 2 : worker] == ["--name", f"{CONTAINER_PREFIX}007-fetch"]
    assert fetch[worker + 1 : worker + 3] == ["xvfb-run", "-a"]
    assert fetch[worker + 3 :] == [
        *("python", "-m", "apps.menu_pipeline.with_db", "helios_work"),
        *("-m", FETCH, "--limit", "50", "--render"),
    ]
    assert "xvfb-run" not in extract


def test_laptop_commands_use_uv_and_the_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    data = tmp_path / "data"
    config = _config(tmp_path, host="laptop", data_dir=data)

    fetch, env = cli_command(
        config, FETCH, ["--limit", "50", "--render"], render=True, name="001-fetch"
    )

    assert "--name" not in fetch
    assert fetch[:6] == ["xvfb-run", "-a", "uv", "run", "--extra", "menu"]
    assert f"{data}/.env" in fetch
    assert fetch[-6:] == [
        *("--base-dir", str(data), "--model-root", f"{data}/var/models"),
        *("--cache-dir", f"{data}/var/site-cache"),
    ]
    assert env is not None and "WAYLAND_DISPLAY" not in env and env["PYTHONPATH"] == "."


def test_laptop_waits_for_the_gpu_to_cool_between_batches(tmp_path: Path) -> None:
    _master(tmp_path, "laptop")
    fake = FakeHost([3], gpu=[PAUSE_AT + 2, PAUSE_AT, COOL_TO + 1, COOL_TO - 1])
    config = _config(tmp_path, host="laptop", phase="fetch")

    assert Loop(config, fake.host()).run() == 0
    assert len(fake.sleeps) == 2
    assert f"waiting for < {COOL_TO}" in _progress(tmp_path)


def test_pi_never_pauses_for_heat(tmp_path: Path) -> None:
    _master(tmp_path)
    fake = FakeHost([3], gpu=[120] * 5)

    Loop(_config(tmp_path), fake.host()).run()

    assert fake.sleeps == [] and fake.docker_calls == []
    assert "SoC=60.0C" in _progress(tmp_path)


def test_gpu_watch_band() -> None:
    watch = GpuWatch()
    readings = [PAUSE_AT, PAUSE_AT + 1, PAUSE_AT + 3, RESUME_AT, RESUME_AT - 1, None, PAUSE_AT + 1]
    assert [watch.step(t) for t in readings] == [
        None,
        "pause",
        None,
        None,
        "unpause",
        None,
        "pause",
    ]


def test_gpu_watch_phase_pauses_and_unpauses_on_stop(tmp_path: Path) -> None:
    stop = tmp_path / "var" / "pipeline-host" / "STOP"
    fake = FakeHost(gpu=[PAUSE_AT + 1], on_sleep=stop)
    config = _config(tmp_path, host="laptop", phase="gpu-watch", llama_container="llama")

    assert Loop(config, fake.host()).run() == 0
    assert fake.docker_calls == [("pause", "llama"), ("unpause", "llama")]
    assert fake.commands == []


def test_gpu_watch_is_refused_on_the_pi(tmp_path: Path) -> None:
    assert Loop(_config(tmp_path, phase="gpu-watch"), FakeHost().host()).run() == 2


def test_fetch_done_needs_a_count() -> None:
    assert fetch_done({"fetched": 49}, 50)
    assert not fetch_done({"fetched": 50}, 50)
    assert not fetch_done({}, 50), "no summary (a crash) is not done"


def test_arguments_protect_the_public_database() -> None:
    with pytest.raises(SystemExit):
        parse_args(["--host", "pi", "--db", "helios"])
    with pytest.raises(SystemExit):
        parse_args(["--host", "pi", "--data-dir", "/elsewhere"])
    assert parse_args(["--host", "laptop", "--data-dir", "/srv"]).data_dir == Path("/srv")


def test_the_loop_parses_as_python_3_10() -> None:
    """The Pi runs it with its system python3 (3.10); the repo targets 3.12."""
    source = Path(batch_loop.__file__).read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 10))
    assert "datetime.UTC" not in source and "from datetime import UTC" not in source
