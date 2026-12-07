"""The crawler's Web Bot Auth key directory (ADR-0035 Stage 1, owner decision Q2).

``GET /.well-known/http-message-signatures-directory`` answers the public key as a JWK Set,
the response signed with the same key (one signature per key, ``"@authority";req``, tag
``http-message-signatures-directory``). Cloudflare reads it to verify the crawler's
signatures; it is reached through the tunnel at ``https://firsthelios.com``.

Not part of the versioned API, so it stays out of the OpenAPI document. Without
``WEB_BOT_AUTH_KEY_FILE`` (everywhere but the Pi) it is a 404.
"""

from __future__ import annotations

import json

import structlog
from fastapi import APIRouter, Request, status
from fastapi.responses import Response

from apps.api.errors import ApiError
from packages.helios_core.web_bot_auth import (
    DIRECTORY_MAX_AGE_S,
    DIRECTORY_MEDIA_TYPE,
    DIRECTORY_PATH,
    KeyFileError,
    signer_from_settings,
)

router = APIRouter()


@router.get(DIRECTORY_PATH, include_in_schema=False)
def key_directory(request: Request) -> Response:
    """The public key, as a signed JWK Set."""
    try:
        signer = signer_from_settings()
    except KeyFileError:
        # The message names the path only, never the file's contents.
        structlog.get_logger("helios.api").exception("web_bot_auth_key_unreadable")
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "service_unavailable",
            "the key directory is not available",
        ) from None
    if signer is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no key directory on this host")
    body = json.dumps(signer.directory(), separators=(",", ":"))
    headers = signer.directory_headers(request.url.netloc)
    headers["Cache-Control"] = f"max-age={DIRECTORY_MAX_AGE_S}"
    return Response(content=body, media_type=DIRECTORY_MEDIA_TYPE, headers=headers)
