"""Backups that stay whole and self-consistent (review R9, ADR-0031 D1).

Two end-to-end checks with the real tools, each skipped when its tool isn't installed:

- ``laptop-copy.sh`` against two local restic repositories (``restic`` on ``PATH``; CI has none,
  so run it locally with the pinned binary from ``install-restic.sh``). The source holds the
  review's case: two whole nights and a partial retry on the second day.
- ``lib.sh``'s exported snapshot with ``psql`` (a disposable ``*_test`` database): facts read
  through ``backup_manifest --snapshot`` ignore rows committed after the export.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from apps.menu_pipeline.backup_manifest import in_snapshot

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

REPO = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")
RESTIC = shutil.which("restic")
PSQL = shutil.which("psql")
NIGHTS = {
    "night-20261130T010000Z": (
        "2026-11-30 01:00:00",
        ["helios.dump", "helios_work.dump", "files", "manifest.json"],
    ),
    "night-20261201T010000Z": (
        "2026-12-01 01:00:00",
        ["helios.dump", "helios_work.dump", "files", "manifest.json"],
    ),
    "night-20261201T020000Z": ("2026-12-01 02:00:00", ["helios.dump"]),  # a retry that died
}


def _restic(env: dict[str, str], *args: str) -> str:
    assert RESTIC is not None
    result = subprocess.run(  # noqa: S603 - the pinned restic, local repositories only
        [RESTIC, *args], capture_output=True, text=True, check=True, env=env
    )
    return result.stdout


@pytest.fixture
def source(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A local stand-in for R2 holding the review's three nights, and HELIOS_OPS for it."""
    ops = tmp_path / "ops"
    ops.mkdir()
    (ops / "restic-password").write_text("test\n", encoding="utf-8")
    repo = tmp_path / "r2"
    (ops / "r2.env").write_text(f"RESTIC_REPOSITORY={repo}\n", encoding="utf-8")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "RESTIC_REPOSITORY": str(repo),
        "RESTIC_PASSWORD_FILE": str(ops / "restic-password"),
        "RESTIC_CACHE_DIR": str(tmp_path / "cache"),
    }
    _restic(env, "init", "-q")
    work = tmp_path / "work"
    (work / "var").mkdir(parents=True)
    (work / "var" / "x").write_text("x", encoding="utf-8")
    (work / "DEPLOYED_COMMIT").write_text("87108bb\n", encoding="utf-8")
    for tag, (when, members) in NIGHTS.items():
        for member in members:
            common = ["backup", "-q", "--host", "helios-pi", "--tag", tag, "--time", when]
            if member == "files":
                _restic(env, *common, str(work / "var"), str(work / "DEPLOYED_COMMIT"))
            else:
                _restic(
                    env, *common, "--stdin-filename", member, "--stdin-from-command",
                    "--", "echo", f"{tag} {member}",
                )  # fmt: skip
    return ops, env


def _copy(ops: Path, env: dict[str, str], dest: Path) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    return subprocess.run(  # noqa: S603 - the repository script, local repositories only
        [BASH, str(REPO / "infra" / "backup" / "laptop-copy.sh"), str(dest)],
        capture_output=True,
        text=True,
        check=False,
        env={**env, "HELIOS_OPS": str(ops), "PYTHONDONTWRITEBYTECODE": "1"},
    )


def _members(env: dict[str, str], dest: Path) -> set[tuple[str, str]]:
    snapshots = json.loads(_restic(env | {"RESTIC_REPOSITORY": str(dest)}, "snapshots", "--json"))
    return {
        (tag, "files" if len(s["paths"]) > 1 else s["paths"][0])
        for s in snapshots
        for tag in s["tags"]
    }


@pytest.mark.skipif(RESTIC is None or BASH is None, reason="no restic (install-restic.sh) or bash")
def test_the_laptop_copy_keeps_whole_nights(
    source: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    ops, env = source
    dest = tmp_path / "laptop"

    result = _copy(ops, env, dest)

    assert result.returncode == 0, result.stderr
    kept = _members(env, dest)
    for tag in ("night-20261130T010000Z", "night-20261201T010000Z"):
        members = {"/helios.dump", "/helios_work.dump", "files", "/manifest.json"}
        assert {(tag, m) for m in members} <= kept, f"{tag} must stay whole"
    assert not [m for m in kept if m[0] == "night-20261201T020000Z"], "the partial retry goes"


@pytest.mark.skipif(RESTIC is None or BASH is None, reason="no restic (install-restic.sh) or bash")
def test_the_laptop_copy_forgets_nothing_when_a_kept_night_is_incomplete(
    source: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    ops, env = source
    dest = tmp_path / "laptop"
    assert _copy(ops, env, dest).returncode == 0
    # A kept night loses its public dump, in R2 too (else `restic copy` brings it back): the
    # state the old per-path policy left once R2 had pruned the night.
    for repo_env in (env, env | {"RESTIC_REPOSITORY": str(dest)}):
        snapshots = json.loads(_restic(repo_env, "snapshots", "--json", "--path", "/helios.dump"))
        (victim,) = [s["id"] for s in snapshots if "night-20261201T010000Z" in s["tags"]]
        _restic(repo_env, "forget", "-q", victim)
    before = _members(env, dest)
    # a new partial night arrives in R2; it would be forgotten if the forget ran
    _restic(
        env, "backup", "-q", "--host", "helios-pi", "--tag", "night-20261202T020000Z",
        "--stdin-filename", "helios.dump", "--stdin-from-command", "--", "echo", "partial",
    )  # fmt: skip

    result = _copy(ops, env, dest)

    assert result.returncode != 0
    assert "night-20261201T010000Z lacks /helios.dump" in result.stderr
    after = _members(env, dest)
    assert before <= after, "nothing was forgotten"
    assert ("night-20261202T020000Z", "/helios.dump") in after, "copied, but not forgotten"


@pytest.mark.skipif(PSQL is None or BASH is None, reason="no psql or bash")
def test_facts_in_an_exported_snapshot_ignore_later_commits(
    disposable_database_engine: Engine, tmp_path: Path
) -> None:
    url = make_url(str(disposable_database_engine.url.render_as_string(hide_password=False)))
    dbname = url.database
    assert dbname is not None
    conninfo = url.set(drivername="postgresql").render_as_string(hide_password=False)
    stub = tmp_path / "bin" / "docker"
    stub.parent.mkdir()
    # `docker compose ... exec -T postgres psql -U helios -d <db> <args>` -> local psql
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'while [ "$1" != psql ]; do shift; done; shift\n'
        'args=(); while [ $# -gt 0 ]; do case "$1" in -U|-d) shift 2;; *) args+=("$1"); shift;; esac; done\n'
        f'exec {PSQL} "{conninfo}" "${{args[@]}}"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    with disposable_database_engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS r9_scratch"))
        connection.execute(text("CREATE TABLE r9_scratch (x int)"))
        connection.execute(text("INSERT INTO r9_scratch VALUES (1)"))
    script = (
        f". {REPO / 'infra' / 'pipeline-host' / 'lib.sh'}; HOST=pi; DATA={tmp_path}\n"
        f'snapshot_open {dbname}; echo "$SNAP_ID"; read -r _; snapshot_close; echo closed\n'
    )
    assert BASH is not None
    process = subprocess.Popen(  # noqa: S603 - the repository's lib.sh under a local stub
        [BASH, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={"PATH": f"{stub.parent}:/usr/bin:/bin", "PGCONNECT_TIMEOUT": "10"},
    )
    try:
        assert process.stdout is not None and process.stdin is not None
        snapshot = process.stdout.readline().strip()
        with disposable_database_engine.begin() as connection:  # the loop writes meanwhile
            connection.execute(text("INSERT INTO r9_scratch VALUES (2)"))
        with in_snapshot(dbname, snapshot) as frozen:
            assert frozen.scalar(text("select count(*) from r9_scratch")) == 1
        with disposable_database_engine.connect() as connection:
            assert connection.scalar(text("select count(*) from r9_scratch")) == 2  # noqa: PLR2004
        process.stdin.write("\n")
        process.stdin.flush()
        assert process.stdout.readline().strip() == "closed"
        assert process.wait(timeout=30) == 0
    finally:
        process.kill()
        with disposable_database_engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS r9_scratch"))
