"""Per-request database session dependency for the read API.

Read-only: the session is never committed here. ``apps`` is the composition
root (ADR-0004), so the API reads Identity ORM models directly (owner decision
D6.5); it holds no write path.

Every request's transaction runs under ``statement_timeout`` (ADR-0031
Amendment 1 A1). It is ``SET LOCAL``, so it ends with the transaction and the
connection goes back to the shared pool unchanged; the pipeline, the CLIs and
``swap.sh`` share :func:`get_engine` and never see it. The setting is sent when
the transaction begins, at the request's first query, not when the session is
created, so a request waiting for an area slot (``routes/price_index.py``)
holds no pooled connection. A cancelled query answers 503 (``errors.py``).

The same statement turns ``jit`` off. The API's queries run for milliseconds, and
compiling them first cost the Pi more than running them (the has-menu venue scope
took seconds with it, about half a second without).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import event

from packages.helios_core.db.session import get_sessionmaker

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection
    from sqlalchemy.orm import Session, SessionTransaction

# More than twice the slowest single request measured on the Pi (6.1 s).
STATEMENT_TIMEOUT = "15s"


def _set_request_settings(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    connection.exec_driver_sql(
        f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'; SET LOCAL jit = off"
    )


def get_session() -> Iterator[Session]:
    """Yield a session bound to the configured engine, closed after the request."""
    with get_sessionmaker()() as session:
        event.listen(session, "after_begin", _set_request_settings)
        yield session
