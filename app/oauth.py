"""OAuth 2.1 for Claude connectors (claude.ai, Claude Desktop, mobile) and other MCP clients.

A Claude connector cannot send a custom bearer header, so /mcp also accepts tokens issued here:

* discovery: /.well-known/oauth-protected-resource (RFC 9728) and
  /.well-known/oauth-authorization-server (RFC 8414); a 401 from /mcp points at the first one;
* client registration: dynamic (RFC 7591, /oauth/register), or a client ID metadata document (CIMD)
  whose URL is the client_id; documents are accepted only from Anthropic hosts;
* /oauth/authorize: the owner approves the connection in the web UI (behind the UI login);
* /oauth/token: code + PKCE (S256, mandatory) for tokens; refresh tokens rotate on every use.

Every approved connection becomes an ordinary agent ("<client> OAuth") on the Agents page: its
artifacts are stamped with that name and one click revokes it. Access tokens live an hour,
refresh tokens 90 days.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from urllib.parse import unquote, urlencode, urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from . import agents, store, ui
from .i18n import t

SCOPE = "inbox"
ACCESS_TTL = 3600
REFRESH_TTL = 90 * 86400
CODE_TTL = 600
MAX_CLIENTS = 500
MAX_BODY = 16 * 1024
AUTH_METHODS = ["none", "client_secret_post", "client_secret_basic"]
ANTHROPIC_HOSTS = ("claude.ai", "claude.com", "anthropic.com")
LOOPBACK_HOSTS = ("localhost", "127.0.0.1")
CIMD_CACHE_TTL = 3600
CIMD_MAX_BYTES = 65536
USER_AGENT = "artifact-inbox/1.0"  # Cloudflare in front of claude.ai rejects Python-urllib
CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
AUTH_PARAMS = ("response_type", "client_id", "redirect_uri", "code_challenge",
               "code_challenge_method", "state", "scope", "resource")
CORS = {"Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "Authorization, Content-Type, MCP-Protocol-Version",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS"}


def public_urls() -> list[str]:
    """Addresses the inbox is published under: INBOX_BASE_URL first, then INBOX_EXTRA_URLS
    (comma-separated) and the domain Coolify assigned (COOLIFY_URL)."""
    extra = os.environ.get("INBOX_EXTRA_URLS", "").split(",") + [os.environ.get("COOLIFY_URL", "")]
    urls = [ui.BASE_URL] + [u.strip().rstrip("/") for u in extra if u.strip().startswith(("https://", "http://"))]
    return list(dict.fromkeys(urls))


def base(host: str | None = None) -> str:
    """Public URL matching the Host of the request, so a connector added under any published
    address gets metadata, issuer and resource for that address. Unknown hosts get INBOX_BASE_URL."""
    host = (host or "").lower()
    for url in public_urls():
        if urlsplit(url).netloc.lower() == host:
            return url
    return ui.BASE_URL


def _host(request: Request) -> str:
    return request.headers.get("host", "")


def _json(data, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status, headers={**CORS, "Cache-Control": "no-store"})


def _error(error: str, description: str, status: int = 400) -> JSONResponse:
    return _json({"error": error, "error_description": description}, status)


def challenge(host: str, error: str | None = None) -> bytes:
    """WWW-Authenticate value for /mcp: where a client can get a token (RFC 9728)."""
    err = f'error="{error}", ' if error else ""
    return f'Bearer {err}resource_metadata="{base(host)}/.well-known/oauth-protected-resource"'.encode()


# --- metadata

def resource_metadata(request: Request) -> Response:
    b = base(_host(request))
    return _json({"resource": b + "/mcp", "authorization_servers": [b], "scopes_supported": [SCOPE],
                  "bearer_methods_supported": ["header"], "resource_name": "Artifact inbox"})


def server_metadata(request: Request) -> Response:
    b = base(_host(request))
    return _json({
        "issuer": b,
        "authorization_endpoint": b + "/oauth/authorize",
        "token_endpoint": b + "/oauth/token",
        "registration_endpoint": b + "/oauth/register",
        "revocation_endpoint": b + "/oauth/revoke",
        "scopes_supported": [SCOPE],
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": AUTH_METHODS,
        "revocation_endpoint_auth_methods_supported": AUTH_METHODS,
        "client_id_metadata_document_supported": True,
    })


def preflight(request: Request) -> Response:
    return _json({})


# --- clients: dynamic registration and client ID metadata documents

def _host_in(host: str | None, hosts) -> bool:
    host = (host or "").lower()
    return any(host == h or host.endswith("." + h) for h in hosts)


def _valid_redirect(uri) -> bool:
    if not isinstance(uri, str) or len(uri) > 2000:
        return False
    try:
        parts = urlsplit(uri)
        host = parts.hostname
    except ValueError:
        return False
    if parts.fragment:
        return False
    if parts.scheme == "https" and host:
        return True
    return parts.scheme == "http" and host in LOOPBACK_HOSTS  # local apps receive the code on localhost


def _cimd_allowed(client_id: str) -> bool:
    try:
        parts = urlsplit(client_id)
        host = parts.hostname
    except ValueError:
        return False
    return parts.scheme == "https" and parts.path not in ("", "/") and _host_in(host, ANTHROPIC_HOSTS)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get_json(url: str):
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with opener.open(req, timeout=5) as resp:
        body = resp.read(CIMD_MAX_BYTES + 1)
    if len(body) > CIMD_MAX_BYTES:
        raise ValueError("client document is larger than 64 KB")
    return json.loads(body)


async def fetch_document(url: str) -> dict:
    """The client's metadata document, from exactly the client_id URL, without redirects."""
    try:
        doc = await asyncio.to_thread(_get_json, url)
    except urllib.error.HTTPError as exc:
        raise ValueError(f"client document unavailable (HTTP {exc.code})") from None
    except (OSError, ValueError) as exc:
        raise ValueError(f"client document unavailable: {exc}") from None
    if not isinstance(doc, dict):
        raise ValueError("client document is not a JSON object")
    return doc


def _client_row(client_id: str) -> dict | None:
    with store.db() as c:
        row = c.execute("SELECT * FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
    return dict(row) if row else None


def _save_client(client_id: str, secret_hash: str | None, name: str, uris: list, method: str, cimd: bool) -> None:
    with store._lock, store.db() as c:
        c.execute("INSERT OR REPLACE INTO oauth_clients(client_id,secret_hash,name,redirect_uris,auth_method,cimd,"
                  "created_at) VALUES(?,?,?,?,?,?,?)",
                  (client_id, secret_hash, name, json.dumps(uris), method, int(cimd), time.time()))


def _clean(name, default: str) -> str:
    return " ".join(str(name or "").split())[:80] or default


async def _load_cimd(client_id: str) -> dict:
    row = _client_row(client_id)
    if row and row["cimd"] and time.time() - row["created_at"] < CIMD_CACHE_TTL:
        return row
    try:
        doc = await fetch_document(client_id)
    except ValueError:
        if row and row["cimd"]:
            return row  # claude.ai unreachable: keep using the last copy
        raise
    if doc.get("client_id") != client_id:
        raise ValueError("client_id in the document does not match its URL")
    uris = doc.get("redirect_uris")
    uris = [u for u in uris if _valid_redirect(u)] if isinstance(uris, list) else []
    if not uris:
        raise ValueError("the client document has no acceptable redirect_uris")
    _save_client(client_id, None, _clean(doc.get("client_name"), urlsplit(client_id).hostname), uris, "none", True)
    return _client_row(client_id)


async def resolve_client(client_id) -> dict:
    if not client_id:
        raise ValueError("client_id is missing")
    if client_id.startswith("https://"):
        if not _cimd_allowed(client_id):
            raise ValueError("client documents are accepted only from Anthropic hosts")
        return await _load_cimd(client_id)
    row = _client_row(client_id)
    if not row or row["cimd"]:
        raise ValueError("unknown client_id")
    return row


async def register(request: Request) -> Response:
    try:
        body = json.loads(await request.body() or b"null")
    except ValueError:
        return _error("invalid_client_metadata", "Request body must be JSON")
    if not isinstance(body, dict):
        return _error("invalid_client_metadata", "Request body must be a JSON object")
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not 1 <= len(uris) <= 10 or not all(_valid_redirect(u) for u in uris):
        return _error("invalid_redirect_uri", "redirect_uris must be https:// or http://localhost URLs")
    method = body.get("token_endpoint_auth_method") or "client_secret_basic"
    if method not in AUTH_METHODS:
        return _error("invalid_client_metadata", "Unsupported token_endpoint_auth_method")
    with store.db() as c:
        if c.execute("SELECT COUNT(*) FROM oauth_clients WHERE cimd=0").fetchone()[0] >= MAX_CLIENTS:
            return _error("invalid_client_metadata", "Too many registered clients", 429)
    client_id = "aic_" + secrets.token_urlsafe(16)
    secret = None if method == "none" else "aics_" + secrets.token_urlsafe(32)
    name = _clean(body.get("client_name"), "MCP client")
    _save_client(client_id, agents.hash_token(secret) if secret else None, name, uris, method, False)
    reply = {"client_id": client_id, "client_id_issued_at": int(time.time()), "client_name": name,
             "redirect_uris": uris, "token_endpoint_auth_method": method,
             "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "scope": SCOPE}
    if secret:
        reply.update({"client_secret": secret, "client_secret_expires_at": 0})
    return _json(reply, 201)


# --- authorization: the owner approves in the web UI

def _redirect_with(uri: str, params: dict) -> RedirectResponse:
    sep = "&" if urlsplit(uri).query else "?"
    return RedirectResponse(uri + sep + urlencode({k: v for k, v in params.items() if v}), 303)


async def _validate(params: dict) -> tuple[dict, str]:
    """Client and redirect URI. Errors here are shown as a page: an unchecked redirect_uri is never used."""
    client = await resolve_client(params.get("client_id"))
    redirect_uri = params.get("redirect_uri") or ""
    allowed = json.loads(client["redirect_uris"])
    if redirect_uri not in allowed:
        if not redirect_uri and len(allowed) == 1:
            redirect_uri = allowed[0]
        else:
            raise ValueError("redirect_uri is not registered for this client")
    return client, redirect_uri


def _request_problem(params: dict, host: str):
    if params["response_type"] != "code":
        return "unsupported_response_type", "Only response_type=code is supported"
    if params["code_challenge_method"] != "S256" or not CHALLENGE_RE.match(params["code_challenge"]):
        return "invalid_request", "PKCE is required: code_challenge with method S256"
    if params["resource"] and params["resource"].rstrip("/") not in (base(host) + "/mcp", base(host)):
        return "invalid_target", f"Unknown resource: {params['resource']}"
    return None


def _rejected(exc: Exception) -> Response:
    return ui.page(t("Connection rejected"), ui.alert("error", f"<strong>{t('Connection rejected')}.</strong> {ui.e(exc)}"),
                   400, side=ui.sidebar(section="agents"))


async def authorize(request: Request) -> Response:
    if request.method == "POST":
        form = await ui._form(request)
        if form is None:
            return ui.form_error()
        params = {k: str(form.get(k) or "") for k in AUTH_PARAMS}
    else:
        form = None
        params = {k: request.query_params.get(k, "") for k in AUTH_PARAMS}
    try:
        client, redirect_uri = await _validate(params)
    except ValueError as exc:
        return _rejected(exc)
    problem = _request_problem(params, _host(request))
    if problem:
        return _redirect_with(redirect_uri, {"error": problem[0], "error_description": problem[1],
                                             "state": params["state"]})
    if form is None:
        return _consent(client, params, redirect_uri)
    if form.get("decision") != "allow":
        return _redirect_with(redirect_uri, {"error": "access_denied", "error_description": "Access denied",
                                             "state": params["state"]})
    code = secrets.token_urlsafe(32)
    with store._lock, store.db() as c:
        c.execute("DELETE FROM oauth_codes WHERE expires_at<?", (time.time(),))
        c.execute("INSERT INTO oauth_codes(code_hash,client_id,redirect_uri,code_challenge,expires_at) VALUES(?,?,?,?,?)",
                  (agents.hash_token(code), client["client_id"], redirect_uri, params["code_challenge"],
                   time.time() + CODE_TTL))
    return _redirect_with(redirect_uri, {"code": code, "state": params["state"]})


def _consent(client: dict, params: dict, redirect_uri: str) -> Response:
    target = urlsplit(redirect_uri)
    host = target.hostname or ""
    known = _host_in(host, ANTHROPIC_HOSTS) or host in LOOPBACK_HOSTS
    hidden = "".join(f"<input type=hidden name={k} value='{ui.e(v)}'>" for k, v in params.items())
    warn = "" if known else ui.alert("error", t("This app is not from Anthropic. Allow only if you started this connection yourself."))
    body = (f"<div class=card style='max-width:640px'><h3 class=card-title>{ui.icon('key')} "
            f"{t('Connect {name}?', name=ui.e(client['name']))}</h3>"
            f"<p>{t('The app will be able to list, read, add and change artifacts in this inbox.')}</p>"
            f"<p class=hint>{t('After you allow, you return to')} <strong>{ui.e(host)}</strong>. "
            f"{t('The connection appears on the Agents page, where you can revoke it at any time.')}</p>{warn}"
            f"<form method=post action=/oauth/authorize class=btn-row>{hidden}"
            f"<button class='btn btn-primary' name=decision value=allow>{t('Allow')}</button>"
            f"<button class=btn name=decision value=deny>{t('Deny')}</button></form></div>")
    return ui.page(t("Connect a connector"), body, side=ui.sidebar(section="agents"),
                   form_action=f"{target.scheme}://{target.netloc}")


# --- tokens

def _client_credentials(request: Request, form) -> tuple[str | None, str | None]:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("basic "):
        try:
            raw = base64.b64decode(header[6:].strip()).decode()
        except (ValueError, UnicodeDecodeError):
            return None, None
        client_id, _, secret = raw.partition(":")
        return unquote(client_id), unquote(secret)
    return form.get("client_id"), form.get("client_secret")


async def _authenticate_client(request: Request, form) -> dict | None:
    client_id, secret = _client_credentials(request, form)
    try:
        client = await resolve_client(client_id)
    except ValueError:
        return None
    if client["secret_hash"]:
        if not secret or not hmac.compare_digest(client["secret_hash"], agents.hash_token(secret)):
            return None
    return client


def _pkce_ok(verifier: str, expected: str) -> bool:
    actual = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return bool(verifier) and hmac.compare_digest(actual, expected)


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def agent_name(client_name: str) -> str:
    """Name stamped on artifacts: ASCII letters, digits and ' ._-', like other agent names."""
    safe = re.sub(r"[^A-Za-z0-9 ._-]", "", client_name).strip(" ._-")[:30] or "connector"
    return f"{safe} OAuth"


def _token_reply(access: str, refresh: str) -> Response:
    return _json({"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL,
                  "refresh_token": refresh, "scope": SCOPE})


async def token(request: Request) -> Response:
    form = await request.form()
    client = await _authenticate_client(request, form)
    if client is None:
        return _error("invalid_client", "Unknown client or wrong secret", 401)
    grant_type = form.get("grant_type")
    now = time.time()
    access, refresh = agents.new_token(), "air_" + secrets.token_urlsafe(40)
    if grant_type == "authorization_code":
        with store._lock, store.db() as c:
            row = c.execute("SELECT * FROM oauth_codes WHERE code_hash=?",
                            (agents.hash_token(form.get("code") or ""),)).fetchone()
            if row:
                c.execute("DELETE FROM oauth_codes WHERE code_hash=?", (row["code_hash"],))  # single use
        if not row or row["client_id"] != client["client_id"] or row["expires_at"] < now:
            return _error("invalid_grant", "The code is invalid or expired")
        if form.get("redirect_uri") and form.get("redirect_uri") != row["redirect_uri"]:
            return _error("invalid_grant", "redirect_uri does not match")
        if not _pkce_ok(form.get("code_verifier") or "", row["code_challenge"]):
            return _error("invalid_grant", "PKCE: wrong code_verifier")
        agent_id = secrets.token_hex(6)
        with store._lock, store.db() as c:
            c.execute("INSERT INTO agents(id,name,token_hash,created_at,expires_at) VALUES(?,?,?,?,?)",
                      (agent_id, agent_name(client["name"]), agents.hash_token(access), store.now(),
                       _iso(now + ACCESS_TTL)))
            c.execute("INSERT INTO oauth_grants(id,client_id,agent_id,refresh_hash,refresh_expires_at) VALUES(?,?,?,?,?)",
                      (secrets.token_hex(8), client["client_id"], agent_id, agents.hash_token(refresh),
                       now + REFRESH_TTL))
        return _token_reply(access, refresh)
    if grant_type == "refresh_token":
        with store._lock, store.db() as c:
            grant = c.execute("SELECT g.*, a.revoked_at AS agent_revoked FROM oauth_grants g "
                              "JOIN agents a ON a.id=g.agent_id WHERE g.refresh_hash=?",
                              (agents.hash_token(form.get("refresh_token") or ""),)).fetchone()
            if not grant or grant["client_id"] != client["client_id"] or grant["revoked_at"] \
                    or grant["agent_revoked"] or grant["refresh_expires_at"] < now:
                return _error("invalid_grant", "The refresh token is invalid or the connection was revoked")
            c.execute("UPDATE agents SET token_hash=?, expires_at=? WHERE id=?",
                      (agents.hash_token(access), _iso(now + ACCESS_TTL), grant["agent_id"]))
            c.execute("UPDATE oauth_grants SET refresh_hash=?, refresh_expires_at=? WHERE id=?",
                      (agents.hash_token(refresh), now + REFRESH_TTL, grant["id"]))
        return _token_reply(access, refresh)
    return _error("unsupported_grant_type", "Supported: authorization_code, refresh_token")


async def revoke(request: Request) -> Response:
    """Client-side disconnect (RFC 7009): revokes the whole connection."""
    form = await request.form()
    client = await _authenticate_client(request, form)
    if client is None:
        return _error("invalid_client", "Unknown client or wrong secret", 401)
    value = agents.hash_token(form.get("token") or "")
    with store._lock, store.db() as c:
        grant = c.execute("SELECT g.* FROM oauth_grants g LEFT JOIN agents a ON a.id=g.agent_id "
                          "WHERE g.refresh_hash=? OR a.token_hash=?", (value, value)).fetchone()
        if grant and grant["client_id"] == client["client_id"] and not grant["revoked_at"]:
            c.execute("UPDATE oauth_grants SET revoked_at=? WHERE id=?", (store.now(), grant["id"]))
            c.execute("UPDATE agents SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (store.now(), grant["agent_id"]))
    return _json({})


PUBLIC_PATHS = ("/oauth/register", "/oauth/token", "/oauth/revoke")

routes = [
    Route("/.well-known/oauth-protected-resource", resource_metadata),
    Route("/.well-known/oauth-protected-resource/mcp", resource_metadata),
    Route("/.well-known/oauth-authorization-server", server_metadata),
    Route("/.well-known/oauth-authorization-server/mcp", server_metadata),
    Route("/.well-known/{path:path}", preflight, methods=["OPTIONS"]),
    Route("/oauth/register", register, methods=["POST"]),
    Route("/oauth/token", token, methods=["POST"]),
    Route("/oauth/revoke", revoke, methods=["POST"]),
    Route("/oauth/{path:path}", preflight, methods=["OPTIONS"]),
    Route("/oauth/authorize", authorize, methods=["GET", "POST"]),
]
