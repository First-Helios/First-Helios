"""ADR-0010 Amendment 5: a website that moved to another host.

The fetcher's side (the moved homepage's chain, the new host's robots.txt) is unit-tested
in ``test_web_client.py``. Here: the same-site and name helpers, the guard, and (database
tests, strict in CI) the menu-URL record's provenance, a dropped page's verdict and the
re-check at the new host.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from sqlalchemy import select

from apps.discovery.menu_url import name_on_page, same_domain
from apps.discovery.overture import OverturePoi
from apps.discovery.pipeline import run_discovery
from apps.discovery.url_pipeline import (
    MENU_URL_NAMESPACE,
    VenueToResolve,
    moved_guard,
    resolve_urls,
)
from apps.discovery.web_client import CaptureFailure, MenuUrlDiscovery
from packages.helios_core.identity.models import CurrentResolution
from packages.helios_core.provenance.models import (
    Capture,
    Source,
    SourceEndpoint,
    SourceRecord,
    SourceRecordVersion,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_NOW = datetime.now(UTC).replace(microsecond=0)
_MENU = "<title>Menu</title><h1>Menu</h1><p>Tacos $3</p>"


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("https://www.k.com/", "https://order.k.com/x", True),
        ("https://k.com/", "https://locations.k.com/", True),
        ("https://k.com/", "https://www.k.com/menu", True),
        ("https://k.com/", "https://k.net/", False),
        ("https://k.com/", "https://kk.com/", False),
        ("http://1.2.3.4/", "http://9.2.3.4/", False),
        ("not a url", "https://k.com/", False),
    ],
)
def test_same_domain_counts_sibling_subdomains_as_one_site(a: str, b: str, same: bool) -> None:
    assert same_domain(a, b) is same


@pytest.mark.parametrize(
    ("name", "html", "shown"),
    [
        ("Torchy's Tacos", "<p>Welcome to Torchy’s TACOS!</p>", True),
        ("Café Olé", "<h1>CAFE OLE</h1>", True),
        ("Café Olé", "<h1>Ole Mole</h1>", True),  # "cafe" is generic: "ole" is enough
        ("Swedish Hill", "<p>Swedish meatballs</p>", False),  # every distinctive token
        ("The Restaurant", "<p>the restaurant</p>", False),  # nothing distinctive
        ("Pinthouse", "<script>var x='Pinthouse'</script><p>Menu</p>", False),
        (None, "<p>anything</p>", False),
    ],
)
def test_name_on_page(name: str | None, html: str, shown: bool) -> None:
    assert name_on_page(html, name) is shown


def _venue(name: str = "Casa Nueva", address: str | None = "1501 E 6th St") -> VenueToResolve:
    return VenueToResolve(
        establishment_subject_id=1,
        organization_subject_id=2,
        organization_is_current=True,
        gers_id="g",
        overture_websites=("https://old.com/",),
        source_url="s3://fixture",
        content_hash="sha256:fixture",
        address=address,
        name=name,
    )


def _page(
    page: str, site: str | None = None, moved_to: str = "https://new.com/"
) -> MenuUrlDiscovery:
    return MenuUrlDiscovery(
        f"{moved_to}menu",
        "crawled",
        _NOW,
        "sha256:page",
        page_html=page,
        moved_to=moved_to,
        site_html=site,
    )


def test_the_guard_keeps_a_page_that_shows_the_address_or_name() -> None:
    venue, website = _venue(), "https://old.com/"
    assert moved_guard(venue, _page(_MENU, "<p>1501 East 6th Street</p>"), website) == "address"
    assert moved_guard(venue, _page(_MENU + "<p>Casa Nueva</p>"), website) == "name"
    both = _page(_MENU + "<p>Casa Nueva, 1501 E. 6th</p>")
    assert moved_guard(venue, both, website) == "address", "the address decides first"


def test_the_guard_drops_a_page_that_names_neither() -> None:
    parked = _page(_MENU, "<title>This domain is for sale</title>")
    assert moved_guard(_venue(), parked, "https://old.com/") is None
    assert moved_guard(_venue(address=None), _page(_MENU), "https://old.com/") is None


def test_a_sibling_subdomain_move_is_the_same_site() -> None:
    sibling = _page(_MENU, moved_to="https://order.old.com/")
    assert moved_guard(_venue(), sibling, "https://old.com/") == "same_site"


# -- the pipeline (database) ---------------------------------------------------------------


class _Moved:
    """A resolver whose website moved to ``new.example``: one page, re-checked as ``recheck``."""

    def __init__(self, page: str, *, verifier: str = "s4-v1", recheck: str | None = None) -> None:
        self.page, self.recheck, self.verifier = page, recheck or page, verifier
        self.verified_at: list[str] = []
        self.host = f"https://m{uuid4().hex[:10]}.example/"

    def _menu(self, page: str) -> MenuUrlDiscovery:
        return MenuUrlDiscovery(
            f"{self.host}menu",
            "crawled",
            _NOW,
            "sha256:" + uuid4().hex,
            found_via=self.host,
            page_html=page,
            moved_to=self.host,
            site_html="<title>Home</title>",
        )

    def discover_menu_attempt(
        self, website: str, *, address: str | None = None
    ) -> tuple[MenuUrlDiscovery, ...] | CaptureFailure:
        return (self._menu(self.page),)

    def verify_menu_attempt(
        self, website: str, menu_url: str, *, not_before: datetime
    ) -> MenuUrlDiscovery | CaptureFailure:
        self.verified_at.append(website)
        return MenuUrlDiscovery(
            menu_url, "crawled", _NOW, "sha256:" + uuid4().hex, page_html=self.recheck
        )


def _seed(session: Session) -> tuple[str, str, str]:
    gers = f"p850-{uuid4().hex}"
    name = f"Zanzibar {gers[-6:]}"
    website = f"https://o{uuid4().hex[:10]}.example/"
    run_discovery(
        session,
        [
            OverturePoi(
                gers_id=gers,
                name=name,
                primary_category="restaurant",
                alternate_categories=(),
                websites=(website,),
                address=None,
                latitude=30.27,
                longitude=-97.74,
                confidence=0.9,
                raw={"id": gers, "name": name, "websites": [website]},
            )
        ],
        decided_at=_NOW,
        observed_at=_NOW,
        release="s3://overturemaps-us-west-2/release/2026-01-01.0/theme=places/type=place/*",
    )
    return gers, name, website


def _resolve(session: Session, resolver: _Moved, gers: str) -> None:
    resolve_urls(
        session,
        resolver=resolver,
        registry={},
        decided_at=_NOW,
        observed_at=_NOW,
        venue_ids=_only(session, gers),
    )


def _only(session: Session, gers: str) -> frozenset[int]:
    from packages.helios_core.identity.models import Establishment

    subject = session.scalar(
        select(Establishment.subject_id)
        .join(CurrentResolution, CurrentResolution.subject_id == Establishment.subject_id)
        .join(SourceRecord, SourceRecord.id == CurrentResolution.source_record_id)
        .where(SourceRecord.external_key == gers)
    )
    assert subject is not None
    return frozenset({subject})


def _menu_record(session: Session, gers: str) -> tuple[str, dict[str, object]] | None:
    row = session.execute(
        select(CurrentResolution.state, SourceRecordVersion.source_payload)
        .join(SourceRecord, SourceRecord.id == CurrentResolution.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .join(SourceRecordVersion, SourceRecordVersion.source_record_id == SourceRecord.id)
        .where(Source.namespace == MENU_URL_NAMESPACE, SourceRecord.external_key == gers)
        .order_by(SourceRecordVersion.id.desc())
        .limit(1)
    ).first()
    return None if row is None else (row[0], row[1])


def test_a_moved_page_that_names_the_venue_keeps_both_hosts(session: Session) -> None:
    gers, name, website = _seed(session)
    resolver = _Moved(f"{_MENU}<footer>{name}</footer>")

    _resolve(session, resolver, gers)

    saved = _menu_record(session, gers)
    assert saved is not None
    state, payload = saved
    assert state == "resolved"
    assert payload["website"] == website, "the new host is never the venue's website"
    assert payload["moved_from"] == website
    assert payload["moved_to"] == resolver.host
    assert payload["moved_guard"] == "name"


def test_a_moved_page_that_names_neither_is_dropped(session: Session) -> None:
    gers, _name, website = _seed(session)

    _resolve(session, _Moved(_MENU), gers)

    assert _menu_record(session, gers) is None
    verdict = session.execute(
        select(Capture.outcome, Capture.reason_code)
        .join(SourceEndpoint, SourceEndpoint.id == Capture.source_endpoint_id)
        .where(SourceEndpoint.canonical_uri == website)
        .order_by(Capture.id.desc())
        .limit(1)
    ).first()
    assert verdict is not None
    assert tuple(verdict) == ("skipped", "redirect_refused")


def test_a_moved_page_is_rechecked_at_the_new_host_and_its_guard_again(session: Session) -> None:
    gers, name, _website = _seed(session)
    first = _Moved(f"{_MENU}<footer>{name}</footer>")
    _resolve(session, first, gers)

    # a new verifier makes the saved page due; the page no longer shows the venue
    again = _Moved(_MENU, verifier="s4-v2", recheck=_MENU)
    again.host = first.host
    _resolve(session, again, gers)

    assert again.verified_at == [first.host]
    saved = _menu_record(session, gers)
    assert saved is not None
    assert saved[0] == "needs_review", "withdrawn: moved_unconfirmed"
