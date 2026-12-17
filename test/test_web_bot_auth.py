"""Web Bot Auth signing, the key directory route and the fetcher's signed requests (ADR-0035).

No network: requests go to a mock transport and the API runs in a TestClient. Each
signature is checked the way a verifier would: the signature base is rebuilt from what
the server received (the ``Host`` header, the ``Signature-Agent`` field as sent) and the
``Signature-Input`` parameters, then verified with the public key from the JWK.
"""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ec import (
    SECP256R1,
    EllipticCurvePrivateKey,
    generate_private_key,
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from fastapi.testclient import TestClient

from apps.api.main import app
from apps.discovery.resolve_urls import signed_identity_signer
from apps.discovery.web_client import SiteFetcher
from packages.helios_core.config import get_settings
from packages.helios_core.web_bot_auth import (
    DIRECTORY_MEDIA_TYPE,
    DIRECTORY_PATH,
    KeyFileError,
    WebBotAuthSigner,
    jwk_thumbprint,
    load_private_key,
    public_jwk,
    request_authority,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

# RFC 8037 Appendix A.1 (the private key) and A.3 (its JWK thumbprint).
_RFC8037_D = "nWGxne_9WmC6hEr0kuwsxERJxWl7MmkZcDusAxyuf2A"
_RFC8037_X = "11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo"
_RFC8037_THUMBPRINT = "kPrK_qmxVWaYVA9wwBF6Iuo3vVzz7TxHCTwXBygrS4k"
_NOW = 1_735_689_600
_UA = "helios-test/1.0 (+https://example.org)"


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _rfc_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(_b64url_decode(_RFC8037_D))


def _signer(key: Ed25519PrivateKey | None = None) -> WebBotAuthSigner:
    return WebBotAuthSigner(key or _rfc_key(), clock=lambda: _NOW + 0.7, nonce=lambda: "n0nce")


def _pem(key: Ed25519PrivateKey | EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())


def _verify(headers: httpx.Headers, authority: str, jwk: dict[str, str]) -> dict[str, str]:
    """Rebuild the signature base as a verifier would; return the signature's parameters."""
    match = re.fullmatch(r"sig1=\(([^)]*)\)(.*)", headers["signature-input"])
    assert match is not None, headers["signature-input"]
    components = match[1].split(" ")
    lines = []
    for component in components:
        name = component.split(";", 1)[0].strip('"')
        value = authority if name == "@authority" else headers[name]
        lines.append(f"{component}: {value}")
    lines.append(f'"@signature-params": ({match[1]}){match[2]}')
    signature = re.fullmatch(r"sig1=:([A-Za-z0-9+/=]+):", headers["signature"])
    assert signature is not None
    public = Ed25519PublicKey.from_public_bytes(_b64url_decode(jwk["x"]))
    public.verify(base64.b64decode(signature[1]), "\n".join(lines).encode("ascii"))
    return dict(re.findall(r';(\w+)=("[^"]*"|\d+)', match[2]))


# -- keys ----------------------------------------------------------------------


def test_jwk_and_keyid_match_rfc_8037() -> None:
    jwk = public_jwk(_rfc_key())
    assert jwk == {"kty": "OKP", "crv": "Ed25519", "x": _RFC8037_X}
    assert jwk_thumbprint(jwk) == _RFC8037_THUMBPRINT
    assert _signer().keyid == _RFC8037_THUMBPRINT


def test_directory_body_holds_only_the_public_key() -> None:
    assert _signer().directory() == {"keys": [{"kty": "OKP", "crv": "Ed25519", "x": _RFC8037_X}]}


def test_load_private_key_reads_openssl_pkcs8_pem(tmp_path: Path) -> None:
    path = tmp_path / "key.pem"
    path.write_bytes(_pem(_rfc_key()))
    assert public_jwk(load_private_key(path))["x"] == _RFC8037_X


def test_load_private_key_refuses_other_keys_without_quoting_them(tmp_path: Path) -> None:
    ec = tmp_path / "ec.pem"
    ec.write_bytes(_pem(generate_private_key(SECP256R1())))
    with pytest.raises(KeyFileError, match="not Ed25519"):
        load_private_key(ec)
    junk = tmp_path / "junk.pem"
    junk.write_text("SECRET-LOOKING-BYTES")
    with pytest.raises(KeyFileError) as error:
        load_private_key(junk)
    assert "SECRET-LOOKING-BYTES" not in str(error.value)
    with pytest.raises(KeyFileError):
        load_private_key(tmp_path / "missing.pem")


# -- request signatures ------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "authority"),
    [
        ("https://Example.COM/menu?x=1", "example.com"),
        ("https://example.com:443/", "example.com"),
        ("http://example.com:8080/a", "example.com:8080"),
        ("https://café.example/", "xn--caf-dma.example"),
        ("http://[2001:db8::1]:8080/", "[2001:db8::1]:8080"),
    ],
)
def test_request_authority(url: str, authority: str) -> None:
    assert request_authority(url) == authority


def test_request_headers_are_cloudflares_format() -> None:
    headers = _signer().request_headers("https://www.Example.com/menu")
    assert headers["Signature-Agent"] == '"https://firsthelios.com"'
    assert headers["Signature-Input"] == (
        'sig1=("@authority" "signature-agent");alg="ed25519"'
        f';keyid="{_RFC8037_THUMBPRINT}";nonce="n0nce";tag="web-bot-auth"'
        f";created={_NOW};expires={_NOW + 60}"
    )
    params = _verify(httpx.Headers(headers), "www.example.com", public_jwk(_rfc_key()))
    assert params["tag"] == '"web-bot-auth"'


def test_a_signature_for_one_host_does_not_verify_for_another() -> None:
    headers = httpx.Headers(_signer().request_headers("https://a.example/"))
    with pytest.raises(InvalidSignature):
        _verify(headers, "b.example", public_jwk(_rfc_key()))


def test_each_request_gets_a_fresh_nonce_by_default() -> None:
    signer = WebBotAuthSigner(_rfc_key())
    first = signer.request_headers("https://a.example/")["Signature-Input"]
    second = signer.request_headers("https://a.example/")["Signature-Input"]
    nonce = re.compile(r'nonce="([A-Za-z0-9_-]{86})"')
    assert nonce.search(first)
    assert nonce.search(first) != nonce.search(second)


# -- the fetcher -------------------------------------------------------------------


def _fetcher(
    tmp_path: Path, seen: list[httpx.Request], *, signer: WebBotAuthSigner | None
) -> SiteFetcher:
    routes = {
        "https://old.example/robots.txt": httpx.Response(404),
        "https://old.example/menu": httpx.Response(301, headers={"location": "/food"}),
        "https://old.example/food": httpx.Response(
            200, text="<h1>Menu</h1>", headers={"content-type": "text/html"}
        ),
    }

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return routes[str(request.url)]

    return SiteFetcher(
        cache_dir=tmp_path,
        user_agent=_UA,
        min_interval_s=0.0,
        client=httpx.Client(headers={"User-Agent": _UA}, transport=httpx.MockTransport(handle)),
        resolve=lambda _host: ["93.184.216.34"],
        signer=signer,
    )


def test_fetcher_signs_robots_every_hop_and_the_page(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    signer = WebBotAuthSigner(_rfc_key())
    with _fetcher(tmp_path, seen, signer=signer) as fetcher:
        result = fetcher.fetch("https://old.example/menu")
    assert result is not None
    assert result.status == 200  # noqa: PLR2004
    assert [str(r.url) for r in seen] == [
        "https://old.example/robots.txt",
        "https://old.example/menu",
        "https://old.example/food",
    ]
    for request in seen:
        assert request.headers["user-agent"] == _UA  # unchanged
        assert request.headers["signature-agent"] == '"https://firsthelios.com"'
        _verify(request.headers, request.headers["host"], public_jwk(_rfc_key()))
    nonces = {r.headers["signature-input"].split("nonce=", 1)[1] for r in seen}
    assert len(nonces) == len(seen)


def test_fetcher_without_signer_sends_no_signature(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    with _fetcher(tmp_path, seen, signer=None) as fetcher:
        assert fetcher.fetch("https://old.example/menu") is not None
    for request in seen:
        assert request.headers["user-agent"] == _UA
        assert not {"signature", "signature-input", "signature-agent"} & set(request.headers)


# -- the CLI flag --------------------------------------------------------------------


@pytest.fixture
def _settings() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.usefixtures("_settings")
def test_signed_identity_off_needs_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WEB_BOT_AUTH_KEY_FILE", raising=False)
    assert signed_identity_signer(False) is None  # noqa: FBT003


@pytest.mark.usefixtures("_settings")
def test_signed_identity_without_a_key_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WEB_BOT_AUTH_KEY_FILE", raising=False)
    with pytest.raises(SystemExit, match="WEB_BOT_AUTH_KEY_FILE"):
        signed_identity_signer(True)  # noqa: FBT003


@pytest.mark.usefixtures("_settings")
def test_signed_identity_loads_the_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "web-bot-auth.pem"
    path.write_bytes(_pem(_rfc_key()))
    monkeypatch.setenv("WEB_BOT_AUTH_KEY_FILE", str(path))
    signer = signed_identity_signer(True)  # noqa: FBT003
    assert signer is not None
    assert signer.keyid == _RFC8037_THUMBPRINT


# -- the key directory route ------------------------------------------------------------


@pytest.mark.usefixtures("_settings")
# The tunnel and the front door rewrite Host to a local name; the signature is still for the
# authority Cloudflare asked, firsthelios.com.
@pytest.mark.parametrize("host", ["firsthelios.com", "127.0.0.1:8000", "localhost"])
def test_key_directory_is_a_signed_jwk_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str
) -> None:
    path = tmp_path / "web-bot-auth.pem"
    path.write_bytes(_pem(_rfc_key()))
    monkeypatch.setenv("WEB_BOT_AUTH_KEY_FILE", str(path))
    response = TestClient(app).get(DIRECTORY_PATH, headers={"Host": host})

    assert response.status_code == 200  # noqa: PLR2004
    assert response.headers["content-type"] == DIRECTORY_MEDIA_TYPE
    assert response.headers["cache-control"] == "max-age=60"
    jwk = response.json()["keys"][0]
    assert response.json() == {"keys": [{"kty": "OKP", "crv": "Ed25519", "x": _RFC8037_X}]}
    assert response.headers["signature-input"].startswith('sig1=("@authority";req);alg="ed25519"')
    params = _verify(response.headers, "firsthelios.com", jwk)
    assert params["tag"] == '"http-message-signatures-directory"'
    assert params["keyid"] == f'"{jwk_thumbprint(jwk)}"'
    assert int(params["expires"]) - int(params["created"]) == 300  # noqa: PLR2004
    assert "d" not in jwk


@pytest.mark.usefixtures("_settings")
def test_key_directory_without_a_key_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WEB_BOT_AUTH_KEY_FILE", raising=False)
    response = TestClient(app).get(DIRECTORY_PATH)
    assert response.status_code == 404  # noqa: PLR2004
    assert response.json()["code"] == "not_found"


@pytest.mark.usefixtures("_settings")
def test_key_directory_with_an_unreadable_key_is_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WEB_BOT_AUTH_KEY_FILE", str(tmp_path / "missing.pem"))
    response = TestClient(app).get(DIRECTORY_PATH)
    assert response.status_code == 503  # noqa: PLR2004
    assert response.json()["code"] == "service_unavailable"


def test_key_directory_is_not_in_the_openapi_document() -> None:
    assert DIRECTORY_PATH not in app.openapi()["paths"]


def test_nginx_proxies_the_key_directory_to_the_api() -> None:
    conf = (
        Path(__file__).resolve().parents[1] / "infra" / "nginx" / "firsthelios.conf"
    ).read_text()
    block = re.search(rf"location = {re.escape(DIRECTORY_PATH)} \{{(.*?)\n    \}}", conf, re.DOTALL)
    assert block is not None
    assert "proxy_pass $api;" in block[1]


def test_nginx_serves_the_crawler_and_operator_pages() -> None:
    conf = (
        Path(__file__).resolve().parents[1] / "infra" / "nginx" / "firsthelios.conf"
    ).read_text()
    for path, page in (("/docs/bot", "/pages/bot.html"), ("/legal", "/pages/legal.html")):
        block = re.search(rf"location = {re.escape(path)} \{{(.*?)\n    \}}", conf, re.DOTALL)
        assert block is not None, path
        assert f"try_files {page} =404;" in block[1]
