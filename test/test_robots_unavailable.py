"""ADR-0010 Amendment 4: the Bronze record of an unreachable robots.txt (RFC 9309 §2.3.1.4).

The fetcher's rule (Amendment 7: a 5xx or unreachable robots.txt is crawled at once, dated
by this record) is unit-tested in ``test_web_client.py``. These database tests (strict in
CI) cover the record it reads: the trailing run of ``robots_unavailable`` discovery Captures
per host, and the note a menu URL read under it carries.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import select

from apps.discovery.overture import OverturePoi
from apps.discovery.pipeline import run_discovery
from apps.discovery.url_pipeline import (
    MENU_URL_NAMESPACE,
    ROBOTS_UNAVAILABLE_KEY,
    resolve_urls,
    robots_unavailable_hosts,
)
from apps.discovery.web_client import CaptureFailure, MenuUrlDiscovery
from packages.helios_core.identity.models import CurrentResolution
from packages.helios_core.provenance.contracts import record_capture_attempt
from packages.helios_core.provenance.models import Source, SourceRecord, SourceRecordVersion

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_NOW = datetime.now(UTC).replace(microsecond=0)


def _capture(session: Session, url: str, days_ago: int, reason: str) -> None:
    record_capture_attempt(
        session,
        source_namespace=MENU_URL_NAMESPACE,
        source_kind="menu_url",
        source_url=url,
        fetched_at=_NOW - timedelta(days=days_ago),
        outcome="skipped" if reason == "robots_unavailable" else "failed",
        reason_code=reason,
    )


def _host() -> str:
    return f"r{uuid4().hex[:10]}.example"


def test_the_trailing_run_of_robots_unavailable_captures_dates_each_host(
    session: Session,
) -> None:
    still, read, back = _host(), _host(), _host()
    _capture(session, f"https://www.{still}/", 60, "robots_unavailable")
    _capture(session, f"https://{still}/", 30, "robots_unavailable")  # another website, same host
    _capture(session, f"https://{read}/", 60, "robots_unavailable")
    _capture(session, f"https://{read}/", 30, "no_menu_found")  # robots.txt was read
    _capture(session, f"https://{back}/", 60, "no_menu_found")
    _capture(session, f"https://{back}/", 10, "robots_unavailable")

    hosts = robots_unavailable_hosts(session)

    assert hosts[still] == _NOW - timedelta(days=60)
    assert read not in hosts
    assert hosts[back] == _NOW - timedelta(days=10)


class _Sites:
    """A resolver whose one site's menu was read under the 30-day rule."""

    verifier = "s4-v1"

    def __init__(self, menu_url: str, since: datetime | None) -> None:
        self.menu_url, self.since = menu_url, since

    def _menu(self) -> MenuUrlDiscovery:
        return MenuUrlDiscovery(
            self.menu_url,
            "crawled",
            _NOW,
            "sha256:fixture-page",
            robots_unavailable_since=self.since,
        )

    def discover_menu_attempt(
        self, website: str, *, address: str | None = None
    ) -> tuple[MenuUrlDiscovery, ...] | CaptureFailure:
        return (self._menu(),)

    def verify_menu_attempt(
        self, website: str, menu_url: str, *, not_before: datetime
    ) -> MenuUrlDiscovery | CaptureFailure:
        return self._menu()


def _venue(session: Session, website: str) -> tuple[int, str]:
    gers = f"p844-{uuid4().hex}"
    name = f"Venue {gers[-6:]}"
    run_discovery(
        session,
        [
            OverturePoi(
                gers_id=gers,
                name=name,
                primary_category="restaurant",
                alternate_categories=(),
                websites=(website,),
                address=f"{name} address",
                latitude=30.44,
                longitude=-97.62,
                confidence=0.9,
                raw={"id": gers, "name": name, "websites": [website]},
            )
        ],
        decided_at=_NOW,
        observed_at=_NOW,
        release="s3://overturemaps-us-west-2/release/2026-01-01.0/theme=places/type=place/*",
    )
    est = session.scalar(
        select(CurrentResolution.subject_id)
        .join(SourceRecord, SourceRecord.id == CurrentResolution.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(Source.namespace == "overture", SourceRecord.external_key == gers)
    )
    assert est is not None
    return est, gers


def _menu_payload(session: Session, gers: str) -> dict[str, Any]:
    payload = session.scalar(
        select(SourceRecordVersion.source_payload)
        .join(SourceRecord, SourceRecord.id == SourceRecordVersion.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(Source.namespace == MENU_URL_NAMESPACE, SourceRecord.external_key == gers)
        .order_by(SourceRecordVersion.id.desc())
        .limit(1)
    )
    assert isinstance(payload, dict)
    return dict(payload)


def test_a_menu_read_under_the_rule_keeps_its_host_dated_after_success(
    session: Session,
) -> None:
    host = _host()
    since = _NOW - timedelta(days=45)
    _capture(session, f"https://{host}/", 45, "robots_unavailable")
    est, gers = _venue(session, f"https://{host}/")

    resolve_urls(
        session,
        resolver=_Sites(f"https://{host}/menu", since),
        registry={},
        decided_at=_NOW,
        observed_at=_NOW,
        venue_ids={est},
    )

    assert _menu_payload(session, gers)[ROBOTS_UNAVAILABLE_KEY] == since.isoformat()
    # The successful discovery Capture ends the run of failures, but robots.txt was
    # never read: the note keeps the host dated for the fetch stage.
    assert robots_unavailable_hosts(session)[host] == since


def test_a_menu_read_with_robots_readable_carries_no_note(session: Session) -> None:
    host = _host()
    est, gers = _venue(session, f"https://{host}/")

    resolve_urls(
        session,
        resolver=_Sites(f"https://{host}/menu", None),
        registry={},
        decided_at=_NOW,
        observed_at=_NOW,
        venue_ids={est},
    )

    assert ROBOTS_UNAVAILABLE_KEY not in _menu_payload(session, gers)
    assert host not in robots_unavailable_hosts(session)
