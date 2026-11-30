"""nginx's own error bodies keep the API's uniform contract (ADR-0008, ADR-0031 D4).

nginx answers a rate-limited request (429) and an unreachable API (503) itself,
so clients must get the same ``{detail, code, trace_id}`` body, with a code
from ``ErrorCode``, as from the API. This reads infra/nginx/firsthelios.conf
and needs no nginx.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import get_args

import pytest

from apps.api.schemas import ErrorCode, ErrorResponse

CONF = Path(__file__).resolve().parents[1] / "infra" / "nginx" / "firsthelios.conf"
_RETURN_JSON = re.compile(r"return (\d{3}) '(\{.*\})';")
_NAMED = re.compile(r"location (@\w+) \{(.*?)\n    \}", re.DOTALL)


def _named_locations() -> dict[str, str]:
    return dict(_NAMED.findall(CONF.read_text()))


@pytest.mark.parametrize(
    ("location", "status", "code"),
    [("@rate_limited", 429, "rate_limited"), ("@api_unavailable", 503, "service_unavailable")],
)
def test_nginx_error_bodies_are_the_uniform_envelope(location: str, status: int, code: str) -> None:
    body = _named_locations()[location]
    match = _RETURN_JSON.search(body)
    assert match is not None, f"{location} returns no JSON body"
    assert int(match[1]) == status

    request_id = "0123456789abcdef0123456789abcdef"  # what nginx's $request_id looks like
    payload = json.loads(match[2].replace("$request_id", request_id))
    error = ErrorResponse.model_validate(payload)

    assert set(payload) == set(ErrorResponse.model_fields)
    assert error.code == code
    assert error.code in get_args(ErrorCode)
    assert error.trace_id == request_id
    assert "add_header X-Request-ID $request_id always;" in body
    assert "add_header Retry-After" in body
    assert "add_header Cache-Control no-store always;" in body


def test_every_error_nginx_makes_has_a_body() -> None:
    text = CONF.read_text()
    assert "error_page 429 @rate_limited;" in text
    assert "error_page 502 504 =503 @api_unavailable;" in text
    # The API's own 503s (ADR-0031 Amendment 1) must pass through untouched.
    assert "proxy_intercept_errors" not in text
    assert "limit_req_status 429;" in text
    assert "limit_conn_status 429;" in text
