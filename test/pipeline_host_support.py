"""A disposable deploy directory whose Docker, curl and sleep are :mod:`test.pipeline_host_fake`.

The scripts are copied out of the checkout, so nothing they write (locks, markers, ``var/``)
lands in the repository, and their ``cd`` to the deploy root lands in the copy.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from test import pipeline_host_fake as fake

REPO = Path(__file__).resolve().parent.parent
HOST_DIR = REPO / "infra" / "pipeline-host"
BASH = shutil.which("bash")
REV = "aaaaaaaaaaaa"  # the copy's alembic head
OLD_REV = "bbbbbbbbbbbb"  # an older revision it also knows
COMMIT = "87108bb"


@dataclass
class FakeHost:
    root: Path
    state_path: Path
    log_path: Path
    bin_dir: Path

    @classmethod
    def create(cls, tmp_path: Path, dbs: dict[str, dict[str, Any]]) -> FakeHost:
        root = tmp_path / "deploy"
        (root / "infra").mkdir(parents=True)
        shutil.copytree(HOST_DIR, root / "infra" / "pipeline-host")
        versions = root / "alembic" / "versions"
        versions.mkdir(parents=True)
        (versions / f"{REV}_head.py").write_text(
            f'revision: str = "{REV}"\ndown_revision: str | None = "{OLD_REV}"\n',
            encoding="utf-8",
        )
        (versions / f"{OLD_REV}_old.py").write_text(
            f"revision = '{OLD_REV}'\ndown_revision = None\n", encoding="utf-8"
        )
        (root / "DEPLOYED_COMMIT").write_text(f"{COMMIT}\n", encoding="utf-8")
        # swap.sh's host-side gate check: the one stdlib module it runs with python3
        package = root / "apps" / "menu_pipeline"
        package.mkdir(parents=True)
        for name in ("apps/__init__.py", "apps/menu_pipeline/__init__.py"):
            shutil.copy(REPO / name, root / name)
        shutil.copy(REPO / "apps" / "menu_pipeline" / "gate_artifact.py", package)
        host = cls(root, tmp_path / "state.json", tmp_path / "calls.jsonl", tmp_path / "bin")
        fake.install(host.bin_dir, host.state_path, host.log_path)
        host.write_state({"dbs": dbs, "api": "up", "faults": []})
        return host

    def state(self) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(self.state_path.read_text(encoding="utf-8"))
        return result

    def write_state(self, state: dict[str, Any]) -> None:
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def update(self, **changes: Any) -> None:
        self.write_state(self.state() | changes)

    def fault(self, match: str, nth: int = 1, **extra: Any) -> None:
        state = self.state()
        state["faults"].append({"match": match, "nth": nth, **extra})
        self.write_state(state)

    def tags(self) -> dict[str, str | None]:
        """Each database's sentinel: which data it holds (``None``: initdb's empty one)."""
        return {name: db["tag"] for name, db in self.state()["dbs"].items()}

    def calls(self) -> list[list[str]]:
        return fake.read_log(self.log_path)

    def sql(self) -> list[str]:
        return fake.sql_log(self.log_path)

    def dump(self, name: str, rev: str = REV, tag: str = "new", rows: int = 9, **kw: Any) -> Path:
        path = self.root.parent / name
        path.write_bytes(fake.dump_bytes(rev, tag, rows, **kw))
        return path

    def run(self, script: str, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        assert BASH is not None
        return subprocess.run(  # noqa: S603 - a copied repository script under a fake PATH
            [BASH, str(self.root / "infra" / "pipeline-host" / script), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env={
                "PATH": f"{self.bin_dir}:/usr/bin:/bin",
                "HOME": str(self.root.parent),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
