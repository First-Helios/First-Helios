"""infra/backup/ (ADR-0031 D1, D2): the scripts parse, the pins and units say what the ADR says."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

BACKUP_DIR = Path(__file__).resolve().parent.parent / "infra" / "backup"
SCRIPTS = sorted(BACKUP_DIR.glob("*.sh"))
BASH = shutil.which("bash")


def _bash(*args: str) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    return subprocess.run([BASH, *args], capture_output=True, text=True, check=False)


def _lines(name: str) -> list[str]:
    text = (BACKUP_DIR / name).read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line and not line.startswith("#")]


def test_every_script_is_listed() -> None:
    assert {s.name for s in SCRIPTS} == {
        "backup.sh",
        "bootstrap.sh",
        "fetch-night.sh",
        "install-restic.sh",
        "laptop-copy.sh",
        "restic.sh",
    }


@pytest.mark.skipif(BASH is None, reason="no bash")
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_script_parses(script: Path) -> None:
    result = _bash("-n", str(script))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_no_script_traces_its_secrets(script: Path) -> None:
    assert "set -x" not in script.read_text(encoding="utf-8").replace("`set -x`", "")


def test_restic_is_pinned_by_version_and_sha256() -> None:
    text = (BACKUP_DIR / "install-restic.sh").read_text(encoding="utf-8")
    (version,) = re.findall(r"^VERSION=(\d+)\.(\d+)\.(\d+)$", text, flags=re.MULTILINE)
    assert tuple(map(int, version)) >= (0, 17, 0), "compression and --stdin-from-command"
    pins = dict(re.findall(r"ARCH=(\w+) SHA256=([0-9a-f]{64})", text))
    assert set(pins) == {"arm64", "amd64"}
    assert "sha256sum -c" in text


def test_the_timer_runs_nightly_in_utc() -> None:
    lines = _lines("helios-backup.timer")
    assert "OnCalendar=*-*-* 09:00:00 UTC" in lines, "the Pi's clock is Asia/Shanghai"
    assert {"Persistent=true", "Unit=helios-backup.service", "WantedBy=timers.target"} <= set(lines)


def test_the_unit_reads_secrets_from_outside_the_deploy_directory() -> None:
    lines = _lines("helios-backup.service")
    ops = "/home/orangepi/.config/helios-ops"
    assert f"EnvironmentFile={ops}/r2.env" in lines
    assert f"EnvironmentFile=-{ops}/hc.env" in lines, "the backup runs without alerting set up"
    assert f"Environment=RESTIC_PASSWORD_FILE={ops}/restic-password" in lines
    assert "WorkingDirectory=/home/orangepi/First-Helios" in lines
    assert "[Install]" not in lines, "the timer starts it"


def test_the_backup_locks_dumps_safely_and_writes_the_manifest_last() -> None:
    text = (BACKUP_DIR / "backup.sh").read_text(encoding="utf-8")
    dump = '--stdin-from-command -- "${DC[@]}" exec -T postgres pg_dump'
    assert text.index("\ndb_lock") < text.index(dump), "the lock comes before any dump"
    assert "-Fc -Z0" in text, "uncompressed, so restic deduplicates"
    assert "--keep-daily 7 --keep-weekly 5 --keep-monthly 12" in text
    files = text.index("var/replay var/pipeline-host DEPLOYED_COMMIT")
    assert files < text.index("--stdin-filename manifest.json"), "a night with a manifest is whole"


@pytest.mark.parametrize("script", ["backup.sh", "laptop-copy.sh"])
def test_retention_keeps_or_forgets_whole_nights(script: str) -> None:
    # restic's default grouping (host, paths) would apply the policy to each kind of snapshot
    # apart and can keep a night's manifest without its dumps. The policy runs over the
    # manifests alone, the forget keeps every snapshot of the nights it picked, and nothing is
    # forgotten while a kept night lacks a member. The laptop's copy too (review R9).
    text = (BACKUP_DIR / script).read_text(encoding="utf-8")
    dry_run = text.index("--path /manifest.json")
    assert "--dry-run --json" in text[dry_run : dry_run + 200]
    assert "python3 -m apps.menu_pipeline.backup_retention --snapshots" in text
    forget = '--group-by host "${KEEP[@]/#/--keep-tag=}"'
    assert forget in text
    assert dry_run < text.index(forget)
    assert text.count("restic forget") == 2, "no forget by host and paths remains"
    if script == "backup.sh":
        assert 'grep -qxF "$TAG"' in text, "tonight's night must be among the kept"


def test_the_manifest_and_each_dump_read_one_snapshot() -> None:
    """The manifest's facts describe exactly what the dump holds (review R9)."""
    text = (BACKUP_DIR / "backup.sh").read_text(encoding="utf-8")
    loop = text[text.index('snapshot_open "$db"') : text.index("snapshot_close")]
    assert '--db="$db" --snapshot="$SNAP_ID"' in loop
    assert '-Fc -Z0 \\\n    --snapshot="$SNAP_ID"' in loop
    assert text.index("snapshot_close") < text.index('>"$STATE/manifest.json"')


def test_the_example_env_holds_no_values() -> None:
    for line in _lines("r2.env.example"):
        key, value = line.split("=", 1)
        if key.startswith("AWS_") and key != "AWS_DEFAULT_REGION":
            assert value == "", key


@pytest.mark.skipif(BASH is None, reason="no bash")
@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("fetch-night.sh",), "usage"),
        (("fetch-night.sh", "{tmp}/out", "night-yesterday"), "not a night tag"),
        (("bootstrap.sh",), "usage"),
        (("bootstrap.sh", "zz"), "not a commit"),
        (("bootstrap.sh", "fab16aa", "8000"), "expected tunnel port"),
    ],
)
def test_guards(tmp_path: Path, args: tuple[str, ...], message: str) -> None:
    script, *rest = args
    result = _bash(str(BACKUP_DIR / script), *(a.format(tmp=tmp_path) for a in rest))
    assert result.returncode != 0 and message in result.stderr


def test_bootstrap_makes_the_directory_web_serves() -> None:
    """The frontend archive lands in the web service's bind mount."""
    compose = yaml.safe_load((BACKUP_DIR.parent / "docker-compose.yml").read_text(encoding="utf-8"))
    mounts = [v.split(":") for v in compose["services"]["web"]["volumes"]]
    site = next(source for source, target, *_ in mounts if target == "/srv/site")
    # Relative to infra/: the deploy directory's sibling, which bootstrap.sh makes as the user
    # (a bind-mount source Docker has to create is owned by root, and the user's copy fails).
    assert os.path.normpath(f"/home/u/First-Helios/infra/{site}") == "/home/u/First-Helios_Frontend"
    lines = _lines("bootstrap.sh")
    assert 'install -d -o "$OWNER" -g "$OWNER" "$HOME_DIR/First-Helios_Frontend"' in lines
