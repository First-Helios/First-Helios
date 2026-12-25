"""The API's bounds on a slow request (ADR-0031 Amendment 1 A1, A2).

A1: every request's transaction runs under ``SET LOCAL statement_timeout``,
and a cancelled query answers 503 ``service_unavailable`` with
``Retry-After``. A2: at most ``AREA_SLOTS`` drawn-area aggregates run at once;
a request that gets no slot in time answers the same 503.

The slot and error-mapping tests stub the session and the read functions, so
they run without PostgreSQL. The timeout tests run the real ``get_session``
against the test database.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import QueryCanceled
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from apps.api import db
from apps.api.db import get_session
from apps.api.errors import RETRY_AFTER_SECONDS
from apps.api.main import app
from apps.api.pagination import encode_typical_area_item_cursor
from apps.api.routes import price_index
from packages.helios_core.gold.price_index_read import PriceIndexArea

if TYPE_CHECKING:
    from collections.abc import Iterator

    from httpx import Response
    from sqlalchemy.engine import Engine

BOUNDARY = "30.20,-97.80;30.30,-97.80;30.30,-97.70;30.20,-97.70"
AREA_ROUTES = [
    ("/v1/price-index/area", {}),
    ("/v1/price-index/area/items", {"sort": "typical"}),
]


class _UnusedSession:
    """A ``get_session()`` stand-in: the stubbed read functions never query."""

    def execute(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("test reached the database unexpectedly")


@pytest.fixture
def no_db_client() -> Iterator[TestClient]:
    def _stub_session() -> Iterator[Session]:
        yield _UnusedSession()  # type: ignore[misc]

    app.dependency_overrides[get_session] = _stub_session
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def _stub_aggregate(monkeypatch: pytest.MonkeyPatch, fake: Any) -> None:
    """Replace both callers' aggregate: the summary's and the typical pivot's."""

    def area(*args: object, **kwargs: object) -> PriceIndexArea:
        fake()
        return PriceIndexArea(None, [])

    def pivot(*args: object, **kwargs: object) -> int | None:
        fake()
        return None

    monkeypatch.setattr(price_index, "price_index_area", area)
    monkeypatch.setattr(price_index, "area_pivot", pivot)


def _get(client: TestClient, path: str, params: dict[str, str]) -> Response:
    response: Response = client.get(path, params={"boundary": BOUNDARY, **params})
    return response


def _assert_busy(response: Response) -> None:
    assert response.status_code == 503
    assert response.headers["retry-after"] == str(RETRY_AFTER_SECONDS)
    assert response.headers["cache-control"] == "no-store"
    assert "etag" not in response.headers
    body = response.json()
    assert set(body) == {"detail", "code", "trace_id"}
    assert body["code"] == "service_unavailable"
    assert body["trace_id"] == response.headers["x-request-id"]


# --------------------------------------------------------------------------- #
# A2: area slots.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("path", "params"), AREA_ROUTES)
def test_a_third_concurrent_area_aggregate_waits_then_gets_503(
    no_db_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    params: dict[str, str],
) -> None:
    entered = threading.Semaphore(0)
    release = threading.Event()

    def block() -> None:
        entered.release()
        assert release.wait(10)

    _stub_aggregate(monkeypatch, block)
    monkeypatch.setattr(price_index, "AREA_SLOT_WAIT_SECONDS", 0.3)
    assert price_index.AREA_SLOTS == 2

    with ThreadPoolExecutor(max_workers=2) as pool:
        held = [pool.submit(_get, no_db_client, path, params) for _ in range(2)]
        try:
            for _ in range(2):
                assert entered.acquire(timeout=10), "a held request never reached the aggregate"
            started = time.monotonic()
            third = _get(no_db_client, path, params)
            waited = time.monotonic() - started
        finally:
            release.set()
        served = [future.result(timeout=10) for future in held]

    _assert_busy(third)
    assert waited >= 0.3
    assert [response.status_code for response in served] == [200, 200]
    # Both slots came back: a later request runs at once.
    assert _get(no_db_client, path, params).status_code == 200


def test_a_failed_aggregate_releases_its_slot(
    no_db_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> None:
        raise RuntimeError("boom")

    _stub_aggregate(monkeypatch, fail)
    monkeypatch.setattr(price_index, "AREA_SLOT_WAIT_SECONDS", 0.05)
    for path, params in AREA_ROUTES * 2:  # more failures than slots
        assert _get(no_db_client, path, params).status_code == 500

    _stub_aggregate(monkeypatch, lambda: None)
    for path, params in AREA_ROUTES:
        assert _get(no_db_client, path, params).status_code == 200


def test_later_typical_pages_take_no_slot(
    no_db_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A cursor carries the pivot, so a later page never runs the aggregate
    # and never waits for a slot, even with every slot held.
    monkeypatch.setattr(price_index, "area_pivot", lambda *a, **k: pytest.fail("pivot recomputed"))
    monkeypatch.setattr(price_index, "price_index_area_items_typical", lambda *a, **k: [])
    monkeypatch.setattr(price_index, "AREA_SLOT_WAIT_SECONDS", 0.05)
    grain = (1, "establishment", 2, "page", "p", "unspecified", None, None, None, "USD")
    cursor = encode_typical_area_item_cursor((1200, 0, 0, 1200, 1, 7, *grain))
    held = [price_index._area_slots.acquire(blocking=False) for _ in range(price_index.AREA_SLOTS)]
    try:
        assert all(held)
        response = _get(
            no_db_client, "/v1/price-index/area/items", {"sort": "typical", "cursor": cursor}
        )
    finally:
        for _ in held:
            price_index._area_slots.release()

    assert response.status_code == 200
    assert response.json()["pivot_minor"] == 1200


# --------------------------------------------------------------------------- #
# A1: the statement timeout's mapping.
# --------------------------------------------------------------------------- #


def test_a_cancelled_query_is_503_not_500(
    no_db_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cancelled() -> None:
        raise OperationalError(
            "SELECT 1", {}, QueryCanceled("canceling statement due to statement timeout")
        )

    _stub_aggregate(monkeypatch, cancelled)
    for path, params in AREA_ROUTES:
        _assert_busy(_get(no_db_client, path, params))


def test_any_other_operational_error_stays_500(
    no_db_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lost() -> None:
        raise OperationalError("SELECT 1", {}, Exception("server closed the connection"))

    _stub_aggregate(monkeypatch, lost)
    response = _get(no_db_client, "/v1/price-index/area", {})

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "retry-after" not in response.headers


# --------------------------------------------------------------------------- #
# A1 against PostgreSQL: the real get_session.
# --------------------------------------------------------------------------- #


@pytest.fixture
def api_sessions(database_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Engine:
    """Point the real ``get_session`` at the test database."""
    monkeypatch.setattr(db, "get_sessionmaker", lambda: sessionmaker(bind=database_engine))
    return database_engine


def _timeout(connection_or_session: Any) -> str:
    return str(connection_or_session.execute(text("SHOW statement_timeout")).scalar_one())


def test_each_request_transaction_runs_under_the_timeout(api_sessions: Engine) -> None:
    with api_sessions.connect() as connection:
        default = _timeout(connection)
    assert default != db.STATEMENT_TIMEOUT
    checked_out = api_sessions.pool.checkedout()  # type: ignore[attr-defined]

    with contextmanager(get_session)() as session:
        # No connection until the first query: a request waiting for an area
        # slot holds nothing from the pool.
        assert api_sessions.pool.checkedout() == checked_out  # type: ignore[attr-defined]
        assert _timeout(session) == db.STATEMENT_TIMEOUT == "15s"

    # SET LOCAL ends with the transaction: the pooled connection is unchanged.
    with api_sessions.connect() as connection:
        assert _timeout(connection) == default


def test_each_request_transaction_runs_without_jit(api_sessions: Engine) -> None:
    show = text("SHOW jit")
    with api_sessions.connect() as connection:
        default = connection.execute(show).scalar_one()
    with contextmanager(get_session)() as session:
        assert session.execute(show).scalar_one() == "off"
    with api_sessions.connect() as connection:
        assert connection.execute(show).scalar_one() == default


def test_a_query_past_the_timeout_answers_503(
    api_sessions: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db, "STATEMENT_TIMEOUT", "100ms")

    def slow_area(session: Session, *args: object, **kwargs: object) -> PriceIndexArea:
        session.execute(text("SELECT pg_sleep(5)"))
        raise AssertionError("pg_sleep outlived the statement timeout")

    monkeypatch.setattr(price_index, "price_index_area", slow_area)
    with TestClient(app, raise_server_exceptions=False) as client:
        started = time.monotonic()
        response = _get(client, "/v1/price-index/area", {})
        elapsed = time.monotonic() - started

    _assert_busy(response)
    assert elapsed < 5
