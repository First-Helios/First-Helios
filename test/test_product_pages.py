"""One shop product is no menu (ADR-0015 Amendment 5): never a candidate, withdrawn on re-check.

P8-49: Miranda's Cafe's sitemap lists its Square Online product pages; the slug
``3-musketeers-…-candy-bar-…`` matched the candidate term "bar", and that page's own script
looped without end when rendered (the P8-47 runaway).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from apps.discovery.menu_url import is_product_page, ordered_menu_candidates
from apps.discovery.url_pipeline import WITHDRAW_REASONS
from apps.discovery.web_client import CaptureFailure, MenuUrlDiscovery
from packages.helios_core.provenance.validation import validate_outcome
from test.test_pdf_reader import _WordVerifier
from test.test_web_client import _HTML, _fetcher

if TYPE_CHECKING:
    from pathlib import Path

_SITEMAP = (
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    "<url><loc>https://k.com/product/3-musketeers-candy-bar-1-92-ounce-bar/375</loc></url>"
    "<url><loc>https://k.com/products/breakfast-taco</loc></url>"
    "<url><loc>https://k.com/dinner-menu</loc></url>"
    "</urlset>"
)


@pytest.mark.parametrize(
    ("url", "product"),
    [
        ("https://www.mirandascafe.com/product/3-musketeers-candy-bar-1-92-ounce-bar/375", True),
        ("https://x.com/product/breakfast-sandwich/", True),  # WooCommerce
        ("https://x.com/products/granola-bar-banana", True),  # Shopify
        ("https://x.com/collections/drinks/products/cold-brew", True),
        ("https://x.com/PRODUCT/Lunch-Plate", True),
        ("https://x.com/products", False),  # a listing, not one product
        ("https://x.com/products/", False),
        ("https://x.com/shop/online-menu/4Q7LBCUAKC43PNM7JSJMFSI5", False),  # Square menu
        ("https://x.com/menu/products-we-love", False),  # a whole segment, not a substring
        ("https://x.com/byproduct/menu", False),
    ],
)
def test_product_pages(url: str, *, product: bool) -> None:
    assert is_product_page(url) is product


def test_a_product_page_is_never_a_candidate() -> None:
    html = '<a href="/product/iced-tea-drink/12">Iced tea</a><a href="/lunch-menu">Lunch menu</a>'
    candidates = ordered_menu_candidates(
        "https://k.com/",
        homepage_html=html,
        extra_sitemap_matches=(
            "https://k.com/product/3-musketeers-candy-bar-1-92-ounce-bar/375",
            "https://k.com/dinner-menu",
        ),
    )
    assert "https://k.com/dinner-menu" in candidates
    assert "https://k.com/lunch-menu" in candidates
    assert not any(is_product_page(c) for c in candidates)


def test_discovery_never_fetches_a_sitemap_product_page(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {
        "/": (200, "<p>Cafe</p>", _HTML),
        "/sitemap.xml": (200, _SITEMAP, "application/xml"),
        "/dinner-menu": (200, "<h1>MENU</h1><p>Tacos $3</p>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls, page_check=_WordVerifier()) as fetcher:
        result = fetcher.discover_menu_attempt("https://k.com/")
    assert isinstance(result, tuple)
    assert [r.menu_url for r in result if isinstance(r, MenuUrlDiscovery)] == [
        "https://k.com/dinner-menu"
    ]
    assert not any("/product" in call for call in calls)


def test_a_menu_hub_does_not_add_its_product_links(tmp_path: Path) -> None:
    calls: list[str] = []
    hub = '<a href="/product/breakfast-plate/31">Breakfast plate</a><a href="/brunch">Brunch</a>'
    routes = {
        "/": (200, "<p>Cafe</p>", _HTML),
        "/menu": (200, hub, _HTML),
        "/brunch": (200, "<h1>MENU</h1><p>Eggs $6</p>", _HTML),
    }
    with _fetcher(
        tmp_path, routes, calls=calls, page_check=_WordVerifier(), follow_menu_hubs=True
    ) as fetcher:
        result = fetcher.discover_menu_attempt("https://k.com/")
    assert isinstance(result, tuple)
    assert [r.menu_url for r in result if isinstance(r, MenuUrlDiscovery)] == [
        "https://k.com/brunch"
    ]
    assert not any("/product" in call for call in calls)


# -- (ADR-0015 Amendment 5, owner answer) saved product pages are withdrawn ---------------


def test_a_saved_product_page_is_withdrawn_unread(tmp_path: Path) -> None:
    website = "https://k.com/"
    saved = "https://k.com/products/granola-bar-banana"
    calls: list[str] = []
    routes = {saved: (200, "<h1>Menu</h1><p>Granola bar $4</p>", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        result = fetcher.verify_menu_attempt(
            website, saved, not_before=datetime(2000, 1, 1, tzinfo=UTC)
        )
    assert isinstance(result, CaptureFailure)
    assert (result.outcome, result.reason_code) == ("failed", "product_page")
    assert saved not in calls  # decided from the URL alone
    assert "product_page" in WITHDRAW_REASONS
    validate_outcome("failed", "product_page")


def test_a_saved_products_listing_is_still_checked(tmp_path: Path) -> None:
    website = "https://k.com/"
    saved = "https://k.com/products"
    calls: list[str] = []
    with _fetcher(tmp_path, {}, calls=calls) as fetcher:
        result = fetcher.verify_menu_attempt(
            website, saved, not_before=datetime(2000, 1, 1, tzinfo=UTC)
        )
    assert not (isinstance(result, CaptureFailure) and result.reason_code == "product_page")
    assert any(call.startswith("https://k.com/") for call in calls), "the page is fetched"
