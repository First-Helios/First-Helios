"""Two discovery workers against PostgreSQL (ADR-0034).

Two venues on different own sites link the same Toast page, so both workers
persist a menu URL on one ordering-platform endpoint at the same moment (a
barrier in the page check holds each until the other is there). The run must
commit both, and the lifecycle-writer lock ``(48454, 13)`` must be the
coordinator's alone: an engine listener records every advisory-lock statement
by thread, and a worker thread sending lock 13 fails the test.

Workers use their own connections, so the fixture rows are committed to the
disposable ``*_test`` database (unique names per run). Mock transport only.
"""

from __future__ import annotations

import os
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

from apps.discovery.resolve_urls import venue_ids_from_list
from apps.discovery.url_pipeline import MENU_URL_NAMESPACE
from apps.discovery.url_workers import WORKER_THREAD_PREFIX, resolve_urls_parallel
from apps.discovery.web_client import HeuristicVerifier, HostState, SiteFetcher
from packages.helios_core.config import get_database_url
from packages.helios_core.identity.models import CurrentResolution, Establishment
from packages.helios_core.provenance.models import Source, SourceRecord
from test.test_url_pipeline import _NOW, _poi, _seed

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine

_REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def migrated_engine(disposable_database_engine: Engine) -> Engine:
    subprocess.run(
        ["alembic", "-c", str(_REPO_ROOT / "alembic.ini"), "upgrade", "head"],
        check=True,
        cwd=_REPO_ROOT,
        env={**os.environ, "DATABASE_URL": get_database_url()},
    )
    return disposable_database_engine


class _BarrierVerifier:
    """The S4 check, holding each Toast page check until both workers reach one."""

    name = "s4-v1"  # HeuristicVerifier's

    def __init__(self, probe: Engine) -> None:
        self._barrier = threading.Barrier(2, timeout=20)
        self._probe = probe
        self.lock_13_free_during_run: list[bool] = []

    def is_menu(self, html: str, url: str, *, trust_path: bool) -> bool:
        if "toasttab.com" in url:
            with self._probe.connect() as connection:  # a connection the listener doesn't see
                free = bool(connection.scalar(text("SELECT pg_try_advisory_lock(48454, 13)")))
                if free:
                    connection.execute(text("SELECT pg_advisory_unlock(48454, 13)"))
            self.lock_13_free_during_run.append(free)
            self._barrier.wait()
        return HeuristicVerifier().is_menu(html, url, trust_path=trust_path)


def _menu_subject(session: Session, key: str) -> int | None:
    return session.scalar(
        select(CurrentResolution.subject_id)
        .join(SourceRecord, SourceRecord.id == CurrentResolution.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(
            Source.namespace == MENU_URL_NAMESPACE,
            SourceRecord.external_key == key,
            CurrentResolution.state == "resolved",
        )
    )


def test_two_workers_share_a_platform_endpoint_and_never_take_the_run_lock(
    migrated_engine: Engine, tmp_path: Path
) -> None:
    tag = uuid4().hex[:10]
    toast = f"https://order.toasttab.com/online/p848-{tag}"
    sites = {f"https://p848-{tag}-{side}.com/": f"P848 {tag} {side}" for side in ("a", "b")}
    gers = {site: f"p848-{tag}-{i}" for i, site in enumerate(sites)}
    with Session(migrated_engine) as session:
        _seed(
            session,
            [
                _poi(name, 30.27 + i / 100, -97.74, gers_id=gers[site], websites=(site,))
                for i, (site, name) in enumerate(sites.items())
            ],
        )
        session.commit()
        venue_ids = venue_ids_from_list(session, "\n".join(gers.values()))
    assert len(venue_ids) == 2

    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, text="", headers={"content-type": "text/plain"})
        if url == toast:
            return httpx.Response(
                200, text=f"<title>P848 {tag} | Menu</title>", headers={"content-type": "text/html"}
            )
        if url in sites:
            return httpx.Response(
                200,
                text=f'<a href="{toast}">Order Online</a>',
                headers={"content-type": "text/html"},
            )
        return httpx.Response(404, text="nope", headers={"content-type": "text/html"})

    probe = create_engine(migrated_engine.url.render_as_string(hide_password=False))
    verifier = _BarrierVerifier(probe)
    hosts = HostState(min_interval_s=0.0)

    @contextmanager
    def make_resolver() -> Iterator[SiteFetcher]:
        with SiteFetcher(
            cache_dir=tmp_path / "cache",
            user_agent="helios-test/1.0",
            client=httpx.Client(transport=httpx.MockTransport(handle)),
            resolve=lambda _host: ["93.184.216.34"],
            page_check=verifier,
            hosts=hosts,
        ) as fetcher:
            yield fetcher

    locks: list[tuple[str, str]] = []

    def record(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        if "advisory" in statement:
            locks.append((threading.current_thread().name, statement))

    event.listen(migrated_engine, "before_cursor_execute", record)
    try:
        report = resolve_urls_parallel(
            engine=migrated_engine,
            workers=2,
            make_resolver=make_resolver,
            registry={},
            decided_at=_NOW,
            observed_at=_NOW,
            venue_ids=venue_ids,
        )
    finally:
        event.remove(migrated_engine, "before_cursor_execute", record)

    assert (report.venues, report.menu_urls_found) == (2, 2)
    assert verifier.lock_13_free_during_run == [False, False], "the run holds lock 13"
    workers = [statement for thread, statement in locks if thread.startswith(WORKER_THREAD_PREFIX)]
    assert workers, "the listener saw the workers' statements (their Identity locks)"
    assert not [s for s in workers if "13)" in s], "a worker took the lifecycle-writer lock"
    coordinator = [s for thread, s in locks if not thread.startswith(WORKER_THREAD_PREFIX)]
    assert coordinator == [
        "SELECT pg_advisory_lock(48454, 13)",
        "SELECT pg_advisory_unlock(48454, 13)",
    ]
    with probe.connect() as connection:
        assert connection.scalar(text("SELECT pg_try_advisory_lock(48454, 13)")), "released"
        connection.execute(text("SELECT pg_advisory_unlock(48454, 13)"))
    probe.dispose()

    with Session(migrated_engine) as session:
        for gers_id in gers.values():
            (subject,) = venue_ids_from_list(session, gers_id)
            org = session.scalar(
                select(Establishment.organization_subject_id).where(
                    Establishment.subject_id == subject
                )
            )
            assert org is not None
            assert _menu_subject(session, f"{gers_id}|toasttab.com") == org
