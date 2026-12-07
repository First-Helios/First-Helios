"""Web Bot Auth: the crawler's declared, verifiable identity (ADR-0035 Stage 1).

HTTP Message Signatures (RFC 9421) with one Ed25519 key, in the form Cloudflare's
Verified bots program reads (developers.cloudflare.com/bots/reference/bot-verification/
web-bot-auth/, re-read 2026-12-07):

- **Requests.** Each static crawler request carries ``Signature-Agent`` (an sf-string,
  ``"https://firsthelios.com"``; Cloudflare rejects the newer drafts' dictionary form),
  and ``Signature-Input``/``Signature`` labelled ``sig1`` covering ``"@authority"`` and
  ``"signature-agent"``, tag ``web-bot-auth``, ``created``/``expires`` 60 s apart.
- **Key directory.** ``https://firsthelios.com/.well-known/http-message-signatures-directory``
  answers ``{"keys": [jwk]}``. The response is itself signed, one signature per key,
  covering ``"@authority";req`` with tag ``http-message-signatures-directory``.
- ``keyid`` is the key's RFC 7638 JWK SHA-256 thumbprint (RFC 8037 Appendix A.3).

This adds to the honest User-Agent and changes nothing else: robots.txt, pacing, the size
cap and "never solve a challenge" stay as they are. The private key is a 0600 file on the
Pi, read here and never logged, printed or copied (ADR-0035 Q3).
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from typing import TYPE_CHECKING

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
)

from packages.helios_core.config import get_settings

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

#: The origin that serves the key directory; every signed request names it.
SIGNATURE_AGENT = "https://firsthelios.com"
DIRECTORY_PATH = "/.well-known/http-message-signatures-directory"
DIRECTORY_MEDIA_TYPE = "application/http-message-signatures-directory+json"
REQUEST_TAG = "web-bot-auth"
DIRECTORY_TAG = "http-message-signatures-directory"
#: A request signature's life (ADR-0035 Stage 1: created and expires 60 s apart).
REQUEST_SIGNATURE_TTL_S = 60
#: The directory response's signature life. The response is cacheable for less than this
#: (``DIRECTORY_MAX_AGE_S``), so a cached copy never carries an expired signature.
DIRECTORY_SIGNATURE_TTL_S = 300
DIRECTORY_MAX_AGE_S = 60
_LABEL = "sig1"
_NONCE_BYTES = 64  # the architecture draft's recommendation


class KeyFileError(ValueError):
    """The key file isn't a readable, unencrypted Ed25519 private key in PEM."""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _random_nonce() -> str:
    return _b64url(secrets.token_bytes(_NONCE_BYTES))


def public_jwk(key: Ed25519PrivateKey) -> dict[str, str]:
    """The public half as a JWK (RFC 8037 §2): never ``d``."""
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {"kty": "OKP", "crv": "Ed25519", "x": _b64url(raw)}


def jwk_thumbprint(jwk: dict[str, str]) -> str:
    """RFC 7638 SHA-256 thumbprint of an OKP key: its required members, sorted, no spaces."""
    canonical = json.dumps(
        {"crv": jwk["crv"], "kty": jwk["kty"], "x": jwk["x"]},
        separators=(",", ":"),
        sort_keys=True,
    )
    return _b64url(hashlib.sha256(canonical.encode("utf-8")).digest())


def request_authority(url: str) -> str:
    """RFC 9421 §2.2.3 ``@authority`` of a request URL: the ASCII host, lowercased, and a
    port only when it isn't the scheme's default (httpx sends the same in ``Host``)."""
    parsed = httpx.URL(url)
    host = parsed.raw_host.decode("ascii").lower()
    if ":" in host:  # an IPv6 literal
        host = f"[{host}]"
    return host if parsed.port is None else f"{host}:{parsed.port}"


def load_private_key(path: Path) -> Ed25519PrivateKey:
    """The Ed25519 key in ``path`` (``openssl genpkey -algorithm ed25519`` writes PKCS#8 PEM).

    The error never quotes the file's contents.
    """
    try:
        key = load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as error:
        raise KeyFileError(f"{path}: not a readable unencrypted PEM private key") from error
    if not isinstance(key, Ed25519PrivateKey):
        raise KeyFileError(f"{path}: the key is not Ed25519")
    return key


def signer_from_settings() -> WebBotAuthSigner | None:
    """The signer for ``WEB_BOT_AUTH_KEY_FILE``, or ``None`` when it is unset.

    Raises :class:`KeyFileError` when it is set but unusable. Read on each call, so a
    rotated key file needs no restart.
    """
    path = get_settings().web_bot_auth_key_file
    return None if path is None else WebBotAuthSigner.from_file(path)


class WebBotAuthSigner:
    """Signs crawler requests and the key directory's response with one Ed25519 key."""

    def __init__(
        self,
        key: Ed25519PrivateKey,
        *,
        signature_agent: str = SIGNATURE_AGENT,
        clock: Callable[[], float] = time.time,
        nonce: Callable[[], str] = _random_nonce,
    ) -> None:
        self._key = key
        self._jwk = public_jwk(key)
        self._keyid = jwk_thumbprint(self._jwk)
        # The header's value is an sf-string, and RFC 9421 signs the field value as sent.
        self._agent_field = f'"{signature_agent}"'
        self._authority = request_authority(signature_agent)  # where the directory is served
        self._clock = clock
        self._nonce = nonce

    @classmethod
    def from_file(cls, path: Path) -> WebBotAuthSigner:
        return cls(load_private_key(path))

    @property
    def keyid(self) -> str:
        return self._keyid

    def directory(self) -> dict[str, list[dict[str, str]]]:
        """The key directory's body: a JWK Set of the public key."""
        return {"keys": [dict(self._jwk)]}

    def request_headers(self, url: str) -> dict[str, str]:
        """The three headers for one GET of ``url``, signed now for its own ``@authority``."""
        params = self._params(REQUEST_TAG, REQUEST_SIGNATURE_TTL_S)
        covered = '("@authority" "signature-agent")'
        base = (
            f'"@authority": {request_authority(url)}\n'
            f'"signature-agent": {self._agent_field}\n'
            f'"@signature-params": {covered}{params}'
        )
        return {
            "Signature-Agent": self._agent_field,
            **self._signature_headers(covered + params, base),
        }

    def directory_headers(self) -> dict[str, str]:
        """``Signature-Input``/``Signature`` for the directory response: ``"@authority";req``,
        as the directory draft requires.

        The authority is the published one (``Signature-Agent``'s, ``firsthelios.com``),
        not the ``Host`` the API receives: the tunnel and the front door rewrite ``Host`` to
        a local name, and a verifier checks against the authority it asked."""
        params = self._params(DIRECTORY_TAG, DIRECTORY_SIGNATURE_TTL_S)
        covered = '("@authority";req)'
        base = f'"@authority";req: {self._authority}\n"@signature-params": {covered}{params}'
        return self._signature_headers(covered + params, base)

    def _params(self, tag: str, ttl_s: int) -> str:
        created = int(self._clock())
        return (
            f';alg="ed25519";keyid="{self._keyid}";nonce="{self._nonce()}"'
            f';tag="{tag}";created={created};expires={created + ttl_s}'
        )

    def _signature_headers(self, signature_params: str, base: str) -> dict[str, str]:
        signature = base64.b64encode(self._key.sign(base.encode("ascii"))).decode("ascii")
        return {
            "Signature-Input": f"{_LABEL}={signature_params}",
            "Signature": f"{_LABEL}=:{signature}:",
        }
