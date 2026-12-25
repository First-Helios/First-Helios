"""Restaurant name search on ``GET /v1/venues`` (ADR-0019 Amendment 3).

Names carry a token, so rows other tests committed never match.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from apps.api.errors import InvalidCursorError
from apps.api.pagination import (
    BIGINT_MAX,
    decode_name_search_cursor,
    encode_cursor,
    encode_name_search_cursor,
)
from packages.helios_core.identity import create_organization
from test.test_api_venue_filters import _menu, _venue, client

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

__all__ = ["client"]  # the shared fixture


@pytest.fixture
def token() -> str:
    return f"zq{uuid4().hex[:10]}"


def _named(session: Session, name: str, **venue: Any) -> int:
    organization = create_organization(
        session, canonical_name=name, name_fingerprint=uuid4().hex
    ).id
    return _venue(session, organization, **venue)


def _search(client: TestClient, name: str, **params: Any) -> dict[str, Any]:
    response = client.get("/v1/venues", params={"name": name, **params})
    assert response.status_code == 200, response.json()
    body: dict[str, Any] = response.json()
    return body


def _found(client: TestClient, name: str, **params: Any) -> list[int]:
    return [item["id"] for item in _search(client, name, **params)["items"]]


@pytest.mark.parametrize(
    ("stored", "typed"),
    [
        ("{t} Torchy\u2019s Tacos", "{t} torchys"),
        ("{t} Torchy's Tacos", "{t} TORCHY\u2019S TACOS"),
        ("{t} P. Terry's Burger Stand", "{t} pterrys"),
        ("{t} P. Terry's Burger Stand", "{t} p terrys"),
        ("{t} Jo's Coffee", "{t} jos coffee"),
        ("{t} Tacodeli", "{t} taco deli"),
        ("{t} G\u00fcero's", "{t} gueros"),
        ("{t} Gueros", "{t} g\u00fceros"),
        ("{t} Curry & Co", "{t} curry co"),
        ("{t} \u8fa3\u5b50\u96de", "{t}\u8fa3\u5b50"),
    ],
)
def test_ignores_case_accents_spaces_and_punctuation(
    client: TestClient, session: Session, token: str, stored: str, typed: str
) -> None:
    venue = _named(session, stored.format(t=token))
    _named(session, f"{token} other place")
    assert _found(client, typed.format(t=token)) == [venue]


def test_wildcards_are_plain_text(client: TestClient, session: Session, token: str) -> None:
    _named(session, f"{token} abc")
    assert _found(client, f"{token}%c") == []
    assert _found(client, f"{token}_bc") == []


def test_order_menu_flag_and_paging(client: TestClient, session: Session, token: str) -> None:
    inside = _named(session, f"The {token}")
    starts = _named(session, f"{token} Bar")
    starts_menu = _named(session, f"{token} Cafe")
    exact = _named(session, token.upper())
    exact_menu = _named(session, f"{token}!")
    for venue in (starts_menu, exact_menu):
        _menu(session, venue, "establishment", "priced")
    expected = [exact_menu, exact, starts_menu, starts, inside]

    items = _search(client, token)["items"]
    assert [item["id"] for item in items] == expected
    assert [item["has_menu"] for item in items] == [True, False, True, False, False]

    for limit in (1, 2, 3, 4):
        walked: list[int] = []
        cursor: str | None = None
        while True:
            body = _search(
                client, token, limit=limit, **({"cursor": cursor} if cursor is not None else {})
            )
            walked += [item["id"] for item in body["items"]]
            cursor = body["next_cursor"]
            if cursor is None:
                break
            assert len(walked) < len(expected)
        assert walked == expected


def test_combines_with_other_filters(client: TestClient, session: Session, token: str) -> None:
    near = _named(session, f"{token} near", point=("30.2650", "-97.7450"))
    far = _named(session, f"{token} far", point=("30.4000", "-97.7000"))
    closed = _named(session, f"{token} closed", status="closed")
    _menu(session, far, "establishment", "priced")

    assert _found(client, token) == [far, near]
    assert closed not in _found(client, token)
    assert _found(client, token, has_menu="true") == [far]
    assert _found(client, token, has_menu="false") == [near]
    assert _found(client, token, area="30.26,-97.75") == [near]
    box = "30.26,-97.75;30.27,-97.75;30.27,-97.74;30.26,-97.74"
    assert _found(client, token, boundary=box) == [near]


def test_facets_count_the_same_scope(client: TestClient, token: str) -> None:
    response = client.get("/v1/venues/category-facets", params={"name": token})
    assert response.status_code == 200
    assert not any(response.json()["groups"].values())


@pytest.mark.parametrize("path", ["/v1/venues", "/v1/venues/category-facets"])
@pytest.mark.parametrize(
    "params",
    [
        {"name": "a"},
        {"name": "!! --"},
        {"name": "ab\x00"},
        {"name": "x" * 101},
        {
            "name": "taco",
            "q": "taco",
            "indexed_only": "true",
            "boundary": "30.26,-97.75;30.27,-97.75;30.27,-97.74",
        },
    ],
)
def test_bad_names_are_422(client: TestClient, path: str, params: dict[str, str]) -> None:
    response = client.get(path, params=params)
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_a_list_cursor_is_not_a_search_cursor(client: TestClient) -> None:
    response = client.get("/v1/venues", params={"name": "taco", "cursor": encode_cursor(5)})
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_cursor"


def test_cursor_round_trips_and_rejects_anything_else() -> None:
    for key in ((0, 0, 0), (2, 1, BIGINT_MAX)):
        assert decode_name_search_cursor(encode_name_search_cursor(key)) == key
    bad = ["", "x", "\u00e9", *map(encode_name_search_cursor, [(3, 0, 1), (0, 2, 1), (0, 0, -1)])]
    bad.append(encode_name_search_cursor((0, 0, BIGINT_MAX + 1)))
    bad.append("MCwwLDAx")  # "0,0,01": the same key, not its one encoding
    for cursor in bad:
        with pytest.raises(InvalidCursorError):
            decode_name_search_cursor(cursor)
