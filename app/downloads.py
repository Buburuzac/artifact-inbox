"""Short-lived, version-specific download URLs issued to authenticated readers."""
import hashlib
import hmac
import os
import re
import time

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import agents, extract, store, ui

TTL = 600


def _key() -> bytes:
    return os.environ.get("INBOX_DOWNLOAD_SIGNING_KEY", "").encode()


def _signature(key, item_id, version, expires, principal):
    payload = f"artifact-download-v1/{item_id}/{version}/{expires}/{principal}".encode()
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def issue(item: dict) -> dict:
    key = _key()
    if len(key) < 32:
        raise store.PushError(503, "signed downloads are not configured on this instance")
    token = agents.CURRENT_TOKEN.get()
    principal = token["id"] if token else "admin"
    item_id, version = item["item_id"], item["version"]
    expires = int(time.time()) + TTL
    signature = _signature(key, item_id, version, expires, principal)
    return {
        "download_url": f"{ui.BASE_URL}/dl/{item_id}/{version}/{expires}/{principal}/{signature}",
        "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires)),
    }


def _unavailable() -> Response:
    return JSONResponse({"error": "download unavailable"}, 404, {
        "Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
    })


def download(request: Request) -> Response:
    key = _key()
    params = request.path_params
    item_id, version, expires, principal, signature = (
        params[name] for name in ("id", "version", "expires", "principal", "signature")
    )
    if (len(key) < 32 or not re.fullmatch(r"[a-f0-9]{32}", item_id)
            or not re.fullmatch(r"[1-9][0-9]{0,17}", version)
            or not re.fullmatch(r"[0-9]{10}", expires)
            or not re.fullmatch(r"[a-f0-9]{12}|admin", principal)
            or not re.fullmatch(r"[a-f0-9]{64}", signature)
            or int(expires) <= time.time()):
        return _unavailable()
    expected = _signature(key, item_id, version, expires, principal)
    if not hmac.compare_digest(signature, expected):
        return _unavailable()
    if principal != "admin" and not agents.token_active(principal):
        return _unavailable()
    try:
        row = store.item_version(item_id, int(version))
    except store.PushError:
        return _unavailable()
    if row["type"] in extract.TEXT_TYPES or not store.file_for(row).is_file():
        return _unavailable()
    return ui._raw_response(row, download=True)
