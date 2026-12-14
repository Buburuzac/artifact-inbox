"""ASGI entrypoint: web UI + REST push + MCP (streamable HTTP) on one port."""
import asyncio
import base64
import hmac
import json
import os
from contextlib import asynccontextmanager
from typing import Literal, Optional

from pydantic import BaseModel
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import agents, agents_ui, cf_access, downloads, extract, oauth, store, ui
from .edits import append as append_to_source, replace as replace_in_source

ArtifactType = Literal[
    "pdf", "markdown", "html", "text", "xls", "xlsx", "doc", "docx",
    "jpeg", "png", "gif", "webp", "bmp", "tiff", "ico", "file",
]

TOKEN = os.environ.get("INBOX_API_TOKEN", "").encode()
BASE_URL = ui.BASE_URL
MAX_REQ = store.MAX_BYTES * 4 // 3 + 1024 * 1024  # base64 inflation + JSON envelope

mcp = FastMCP(
    "artifact-inbox",
    instructions=("Artifact Inbox is a shared library of finished documents for people and agents. "
                  "Use search or list_items(status='all') to find a document and get_content to read it. "
                  "To contribute, read its version, then use edit_artifact or append_section with expected_version. "
                  "For example, search for 'Trial 23', read its text with get_content, then append a section "
                  "using the returned version. The human user decides when to mark an item done."),
    stateless_http=True, json_response=True, streamable_http_path="/mcp",
    max_request_body_size=MAX_REQ,
    # Host/Origin checks are replaced by the bearer token (public hostname, no cookies involved).
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def link(item_id: str) -> str:
    return f"{BASE_URL}/i/{item_id}"


def public(it: dict) -> dict:
    return {"id": it["id"], "title": it["title"], "category": it["category"], "source_agent": it["source_agent"],
            "summary": it["summary"], "type": it["type"], "size": it["size"], "created_at": it["created_at"],
            "project_id": it["project_id"], "done": bool(it["done"]), "done_at": it["done_at"], "link": link(it["id"]),
            "version": it["version"], "created_by": it["created_by"], "updated_by": it["updated_by"],
            "updated_at": it["updated_at"]}


def _err(e: store.PushError):
    return ValueError(f"{e.status}: {e}")


def _conflict(exc: store.VersionConflict) -> CallToolResult:
    return CallToolResult(
        isError=True,
        content=[TextContent(type="text", text=f"{exc.status}: {exc}")],
        structuredContent={"status": exc.status, "error": "version conflict", "current_version": exc.current_version},
    )


async def _upload_source(content_base64, content_text, url, filename):
    if sum(bool(value) for value in (content_base64, content_text, url)) != 1:
        raise ValueError("400: provide exactly one of content_base64, content_text or url")
    if content_base64:
        return store.decode_b64(content_base64), filename
    if content_text:
        return content_text.encode(), filename
    data, fetched_name = await run_in_threadpool(store.fetch_url, url)
    return data, filename or fetched_name


@mcp.tool()
async def push_artifact(title: str, category: str = "general", content_base64: Optional[str] = None,
                  content_text: Optional[str] = None, url: Optional[str] = None,
                  filename: Optional[str] = None, type: Optional[ArtifactType] = None,
                  summary: Optional[str] = None, source_agent: Optional[str] = None,
                  project_id: Optional[str] = None, based_on: list[str] | None = None) -> dict:
    """Save a finished document into the user's artifact inbox (inbox.example.com) so they can read it later.

    Use this when you have produced a report, research summary, generated PDF or any artifact longer than
    a chat message. Do NOT use it for short answers, secrets/credentials, or raw logs. After a successful
    push, give the user the returned `link` and do not repeat the document body in chat.

    Provide exactly ONE content source:
    - content_base64: base64 of the file bytes (use for PDFs and any binary file).
    - content_text: the document as plain text/markdown/HTML (use for markdown you wrote yourself).
    - url: an http(s) URL the server downloads (public addresses only).

    Fields:
    - title: descriptive, human-readable, no timestamps (e.g. "Q3 mortgage refinance comparison").
    - category: short lowercase label such as research, finance, jobs, server, drafts. Call list_categories
      first and reuse an existing one instead of inventing a near-duplicate. Default "general".
    - filename: original file name, helps type detection (e.g. "report.pdf"). Never used as a storage path.
    - type: normally omit it. Unrecognized formats are stored as download-only files.
      Set type to "file" to request a download-only artifact. XLSX and DOCX are identified from
      their contents even when type is "file".
    - summary: 1-2 sentences saying what the document is and why it matters.
    - source_agent: your own name (e.g. "claude-code", "hermes"). Always set it.
    - project_id: optional id of a project from list_projects; use it to file the artifact in that project.
    - based_on: optional ids of documents this artifact builds on.
    Limit 50 MB. Returns the new item id, link and version.
    """
    agents.require_write()
    try:
        data, filename = await _upload_source(content_base64, content_text, url, filename)
        it = await run_in_threadpool(
            store.add_item, title=title, category=category, data=data, filename=filename, declared_type=type,
            summary=summary, source_agent=source_agent, project_id=project_id,
            from_text=bool(content_text), based_on=based_on,
        )
    except store.PushError as e:
        raise _err(e)
    return {"id": it["id"], "link": link(it["id"]), "type": it["type"], "size": it["size"],
            "category": it["category"], "project_id": it["project_id"], "version": it["version"]}


@mcp.tool(structured_output=False)
async def update_artifact(id: str, content_base64: Optional[str] = None, content_text: Optional[str] = None,
                    url: Optional[str] = None, filename: Optional[str] = None,
                    type: Optional[ArtifactType] = None,
                    title: Optional[str] = None, category: Optional[str] = None,
                    summary: Optional[str] = None, project_id: Optional[str] = None,
                    expected_version: int | None = None, based_on: list[str] | None = None) -> dict | CallToolResult:
    """Replace the content of an item you already pushed, keeping its id, link, done state and (for HTML)
    saved checkbox state. Use this instead of push_artifact when the document changed; do not push a duplicate.

    Provide exactly ONE content source (content_base64, content_text or url), as in push_artifact.
    Omitted metadata stays unchanged. Clear project_id with an empty string or based_on with an empty list.
    Supply expected_version to reject a concurrent update. Use edit_artifact or append_section for targeted edits.
    """
    agents.require_write()
    try:
        data, filename = await _upload_source(content_base64, content_text, url, filename)
        it = await run_in_threadpool(
            store.update_item, id, data=data, filename=filename, declared_type=type, title=title,
            category=category, summary=summary, project_id=project_id, from_text=bool(content_text),
            expected_version=expected_version, based_on=based_on,
        )
    except store.VersionConflict as e:
        return _conflict(e)
    except store.PushError as e:
        raise _err(e)
    return {"id": it["id"], "link": link(it["id"]), "type": it["type"], "size": it["size"],
            "category": it["category"], "project_id": it["project_id"], "version": it["version"]}


@mcp.tool()
def move_artifact(id: str, project_id: Optional[str] = None) -> dict:
    """Move an existing artifact to a project without replacing its content. Get a project id from list_projects;
    omit project_id or pass an empty string to leave the artifact unassigned. Returns updated metadata.
    """
    agents.require_write()
    try:
        it = store.set_project(id, project_id)
    except store.PushError as e:
        raise _err(e)
    if not it:
        raise ValueError("404: no such item")
    return public(it)


@mcp.tool()
def list_items(status: Literal["unread", "done", "all"] = "unread", category: Optional[str] = None,
               project_id: Optional[str] = None,
               limit: int = 50, offset: int = 0, source_agent: str | None = None,
               updated_since: str | None = None) -> dict:
    """List items in the artifact inbox, newest first.

    Use this to check what is already in the inbox (e.g. to avoid pushing a duplicate) or to find an item id.
    Use status="all" to include documents the human has already read.
    category, project_id and source_agent are exact optional filters. updated_since is an ISO 8601 timestamp
    with timezone, inclusive.
    limit: 1-500 (default 50). offset: for paging. Returns {items:[{id,title,category,type,summary,
    source_agent,created_at,done,link,...}], count}. Does not return document bodies.
    """
    try:
        items = [public(i) for i in store.list_items(
            status, category, project_id, limit, offset, source_agent=source_agent, updated_since=updated_since)]
    except store.PushError as e:
        raise _err(e)
    return {"items": items, "count": len(items)}


@mcp.tool()
def get_item(id: str) -> dict:
    """Get the metadata of one inbox item by id (as returned by push_artifact or list_items).

    Use it to confirm an item exists or to check whether the user has marked it done. Returns metadata
    and the reader link. Use get_content for the body. related contains based_on and derived item ids.
    """
    it = store.get_item(id)
    if not it:
        raise ValueError("404: no such item")
    return dict(public(it), related=store.relations(id))


@mcp.tool()
async def get_content(id: str, format: Literal["text", "markdown", "raw"] = "text",
                offset: int = 0, limit: int = 12_000, version: int | None = None) -> dict:
    """Read an artifact in character pages. Follow next_offset and reuse version to keep pages consistent.

    text and markdown return extracted content with Markdown tables. raw returns original HTML, Markdown or
    plain text. For binaries, raw returns a signed download_url that expires after 10 minutes.
    """
    if offset < 0 or not 1 <= limit <= 50_000:
        raise ValueError("400: offset must be non-negative and limit must be between 1 and 50000")
    try:
        row = await run_in_threadpool(store.item_version, id, version)
        result = {"id": id, "version": row["version"], "format": format, "type": row["type"]}
        if format == "raw":
            if row["type"] not in extract.TEXT_TYPES:
                return dict(result, **downloads.issue(row), total_length=None, next_offset=None)
            body = await run_in_threadpool(store.source_text, row)
        else:
            row = await run_in_threadpool(store.extracted_version, row)
            if row["extraction_error"]:
                raise store.PushError(422, row["extraction_error"] + "; try format='raw'")
            body = row["extracted"]
    except store.PushError as exc:
        raise _err(exc)
    end = offset + limit
    return dict(result, content=body[offset:end], total_length=len(body),
                next_offset=end if end < len(body) else None)


@mcp.tool()
async def search(query: str, category: str | None = None, project_id: str | None = None,
           source_agent: str | None = None, status: Literal["unread", "done", "all"] = "all",
           limit: int = 20) -> dict:
    """Search titles, summaries and extracted document text by case-insensitive word prefix.
    If indexing_pending is true, some matching documents' bodies are still being indexed.
    """
    try:
        rows, indexing_pending = await run_in_threadpool(store.search, query, category, project_id, source_agent, status, limit)
    except store.PushError as exc:
        raise _err(exc)
    for row in rows:
        row["snippets"] = [row.pop("fragment")]
    return {"items": rows, "count": len(rows), "indexing_pending": indexing_pending}


class Replacement(BaseModel):
    old: str
    new: str


@mcp.tool(structured_output=False)
async def edit_artifact(id: str, edits: list[Replacement], expected_version: int) -> dict | CallToolResult:
    """Apply exact replacements in order to HTML, Markdown or plain text. Each old string must occur once.
    The whole edit is committed only if all replacements succeed and expected_version still matches.
    """
    agents.require_write()
    try:
        return public(await run_in_threadpool(replace_in_source, id, edits, expected_version))
    except store.VersionConflict as exc:
        return _conflict(exc)
    except store.PushError as exc:
        raise _err(exc)


@mcp.tool(structured_output=False)
async def append_section(id: str, content: str, format: Literal["html", "markdown"] = "html",
                   before: str | None = None, expected_version: int | None = None) -> dict | CallToolResult:
    """Add a section to a matching HTML or Markdown document. before is a unique HTML tag, an HTML element ID (with optional # prefix), or a literal in Markdown.
    HTML defaults to insertion before the closing body tag. Pass the version you read.
    """
    agents.require_write()
    try:
        return public(await run_in_threadpool(append_to_source, id, content, format, before, expected_version))
    except store.VersionConflict as exc:
        return _conflict(exc)
    except store.PushError as exc:
        raise _err(exc)


@mcp.tool()
def list_versions(id: str, limit: int = 20, offset: int = 0) -> dict:
    """List a document's saved versions, newest first. Pass a version to get_content to inspect it."""
    try:
        return {"versions": store.versions(id, limit, offset)}
    except store.PushError as exc:
        raise _err(exc)


@mcp.tool(structured_output=False)
async def restore_version(id: str, version: int, expected_version: int) -> dict | CallToolResult:
    """Restore the bytes of a saved version as a new version while retaining current metadata."""
    agents.require_write()
    try:
        return public(await run_in_threadpool(store.restore_version, id, version, expected_version))
    except store.VersionConflict as exc:
        return _conflict(exc)
    except store.PushError as exc:
        raise _err(exc)


@mcp.tool()
def add_comment(id: str, text: str) -> dict:
    """Leave a comment on a document. Comments are visible to the human and other agents."""
    agents.require_write()
    try:
        return store.add_comment(id, text)
    except store.PushError as exc:
        raise _err(exc)


@mcp.tool()
def list_comments(id: str, limit: int = 50, offset: int = 0) -> dict:
    """Read human and agent comments in chronological order."""
    try:
        return {"comments": store.list_comments(id, limit, offset)}
    except store.PushError as exc:
        raise _err(exc)


@mcp.tool()
def mark_done(id: str, done: bool = True) -> dict:
    """Mark an item done (done=true) or unread again (done=false).

    Only the human user decides what is done. Do NOT call this on your own after pushing; use it only when
    the user explicitly asks you to (e.g. "mark the mortgage report as done"). Returns the updated item.
    """
    agents.require_write()
    it = store.set_done(id, done)
    if not it:
        raise ValueError("404: no such item")
    return public(it)


@mcp.tool()
def list_categories() -> dict:
    """List the categories currently in use with item counts.

    Call this BEFORE push_artifact and reuse an existing category when one fits, instead of inventing a
    near-duplicate (e.g. use "research", not "researching"). Returns {categories:[{category,count,unread}]}.
    """
    return {"categories": store.categories("all")}


@mcp.tool()
def create_project(name: str) -> dict:
    """Create a project (a folder for related artifacts). Returns its id and name; pass the id as project_id to push_artifact."""
    agents.require_write()
    try:
        return store.create_project(name)
    except store.PushError as e:
        raise _err(e)


@mcp.tool()
def list_projects() -> dict:
    """List projects with their total and unread artifact counts. Use the returned id as project_id when filing artifacts."""
    return {"projects": store.list_projects()}


@mcp.tool()
def delete_project(id: str) -> dict:
    """Delete an empty or no-longer-needed project. Its artifacts are kept, but become unassigned. Use only on explicit user request."""
    agents.require_write()
    if not store.delete_project(id):
        raise ValueError("404: no such project")
    return {"deleted": True, "id": id}


@mcp.tool()
def delete_item(id: str) -> dict:
    """Permanently delete an item and its file. Irreversible.

    Use only when the user explicitly asks to delete something, or to remove an item YOU pushed by mistake
    (wrong file, duplicate). Never delete items to tidy up. Returns {deleted: true, id}.
    """
    agents.require_write()
    if not store.delete_item(id):
        raise ValueError("404: no such item")
    return {"deleted": True, "id": id}


# ---- REST -------------------------------------------------------------------------------------

async def api_push(request: Request) -> Response:
    form = await request.form(max_part_size=store.MAX_BYTES + 1024 * 1024)
    f = form.get("file")
    if f is None or not hasattr(f, "read"):
        return JSONResponse({"error": "multipart field 'file' is required"}, 400)
    data = await f.read(store.MAX_BYTES + 1)
    try:
        it = await run_in_threadpool(store.add_item, title=form.get("title") or os.path.splitext(f.filename or "")[0],
                            category=form.get("category"), data=data, filename=f.filename,
                            declared_type=form.get("type"), summary=form.get("summary"),
                            source_agent=form.get("source_agent"), project_id=form.get("project_id"))
    except store.PushError as e:
        return JSONResponse({"error": str(e)}, e.status)
    return JSONResponse({"id": it["id"], "link": link(it["id"]), "type": it["type"], "size": it["size"],
                         "category": it["category"], "project_id": it["project_id"], "version": it["version"]}, 201)


async def api_claim(request: Request) -> Response:
    """Public: exchange a single-use claim code (from an install link) for a per-agent token."""
    form = await request.form()
    got = agents.redeem_claim(str(form.get("claim") or ""))
    if not got:
        return JSONResponse({"error": "claim is invalid, already used or expired; ask the user for a new install link"},
                            410, {"Cache-Control": "no-store"})
    return JSONResponse(dict(got, mcp_url=f"{BASE_URL}/mcp"),
                        200, {"Cache-Control": "no-store"})


async def api_update(request: Request) -> Response:
    form = await request.form(max_part_size=store.MAX_BYTES + 1024 * 1024)
    f = form.get("file")
    if f is None or not hasattr(f, "read"):
        return JSONResponse({"error": "multipart field 'file' is required"}, 400)
    data = await f.read(store.MAX_BYTES + 1)
    try:
        expected = int(form["expected_version"]) if "expected_version" in form else None
    except (ValueError, TypeError):
        return JSONResponse({"error": "expected_version must be an integer"}, 400)
    try:
        it = await run_in_threadpool(store.update_item, request.path_params["id"], data=data, filename=f.filename,
                               declared_type=form.get("type"), title=form.get("title"),
                               category=form.get("category"), summary=form.get("summary"),
                               project_id=form.get("project_id") if "project_id" in form else None,
                               expected_version=expected)
    except store.VersionConflict as e:
        return JSONResponse({"error": str(e), "current_version": e.current_version}, 409)
    except store.PushError as e:
        return JSONResponse({"error": str(e)}, e.status)
    return JSONResponse({"id": it["id"], "link": link(it["id"]), "type": it["type"], "size": it["size"],
                         "category": it["category"], "project_id": it["project_id"], "version": it["version"]}, 200)


async def api_projects(request: Request) -> Response:
    if request.method == "GET":
        return JSONResponse({"projects": store.list_projects()})
    try:
        payload = bytearray()
        async for chunk in request.stream():
            payload += chunk
            if len(payload) > 4096:
                return JSONResponse({"error": "too large"}, 413)
        body = json.loads(payload)
        if not isinstance(body, dict):
            return JSONResponse({"error": "expected a JSON object"}, 400)
        return JSONResponse(store.create_project(body.get("name")), 201)
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"error": "invalid JSON"}, 400)
    except store.PushError as exc:
        return JSONResponse({"error": str(exc)}, exc.status)


async def api_move_item(request: Request) -> Response:
    payload = bytearray()
    async for chunk in request.stream():
        payload += chunk
        if len(payload) > 4096:
            return JSONResponse({"error": "too large"}, 413)
    try:
        body = json.loads(payload)
        if not isinstance(body, dict) or "project_id" not in body:
            return JSONResponse({"error": "project_id is required"}, 400)
        it = store.set_project(request.path_params["id"], body["project_id"])
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"error": "invalid JSON"}, 400)
    except store.PushError as exc:
        return JSONResponse({"error": str(exc)}, exc.status)
    if not it:
        return JSONResponse({"error": "no such item"}, 404)
    return JSONResponse(public(it))


def _ui_creds():
    """Optional built-in login for the web UI (HTTP basic auth). Unset password = rely on your proxy."""
    pw = os.environ.get("INBOX_UI_PASSWORD", "")
    return (os.environ.get("INBOX_UI_USER", "admin").encode(), pw.encode()) if pw else None


def _basic_ok(header: bytes, creds) -> bool:
    if header[:6].lower() != b"basic ":
        return False
    try:
        user, _, pw = base64.b64decode(header[6:].strip(), validate=True).partition(b":")
    except ValueError:
        return False
    # Compare both fields unconditionally so timing doesn't reveal which one was wrong.
    return hmac.compare_digest(user, creds[0]) & hmac.compare_digest(pw, creds[1])


def _display_user(headers: dict, creds) -> str:
    """Name shown in the sidebar. Display only, never used for access decisions."""
    email = headers.get(b"cf-access-authenticated-user-email", b"").decode("latin-1").strip()
    if email:
        return email[:120]
    return creds[0].decode("utf-8", "replace") if creds else ""


class Guard:
    """Bearer auth for /mcp and /api, request-size cap, optional basic auth for the UI."""

    PUBLIC = ("/healthz", "/install")  # token-free by design

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            h = {k: v for k, v in scope["headers"]}
            if path == "/api/claim":  # public by design: protected by the single-use secret in the body
                if int(h.get(b"content-length", b"0") or 0) > 4096:
                    return await self._json(send, 413, {"error": "too large"})
            elif path.startswith("/.well-known/") or path in oauth.PUBLIC_PATHS or \
                    (path.startswith("/oauth/") and scope["method"] == "OPTIONS"):
                # OAuth discovery, client registration and token endpoints: public by design.
                if int(h.get(b"content-length", b"0") or 0) > oauth.MAX_BODY:
                    return await self._json(send, 413, {"error": "too large"})
            elif path == "/mcp" or path.startswith(("/mcp/", "/api/")) or path == "/api":
                got = h.get(b"authorization", b"")
                supplied = got[7:].strip() if got[:7].lower() == b"bearer " else b""
                admin = bool(TOKEN) and hmac.compare_digest(supplied, TOKEN)
                who = (await run_in_threadpool(agents.verify_token, supplied.decode("latin-1"))
                       if supplied and not admin else None)
                if not (admin or who):
                    mcp_path = path == "/mcp" or path.startswith("/mcp/")
                    return await self._json(send, 401, {"error": "missing or invalid bearer token"},
                                            [(b"www-authenticate", oauth.challenge(h.get(b"host", b"").decode("latin-1"),
                                                                              "invalid_token" if supplied else None)
                                              if mcp_path else b'Bearer realm="artifact-inbox"')])
                if int(h.get(b"content-length", b"0") or 0) > MAX_REQ:
                    return await self._json(send, 413, {"error": "file too large (limit 50 MB)"})
                if who and not who["can_write"] and path.startswith("/api") and scope["method"] not in ("GET", "HEAD"):
                    return await self._json(send, 403, {"error": f"{agents.WRITE_SCOPE} scope required"})
                tok = store.CURRENT_AGENT.set(who["name"] if who else None)
                identity = agents.CURRENT_TOKEN.set(who)
                try:
                    return await self.app(scope, receive, send)
                finally:
                    agents.CURRENT_TOKEN.reset(identity)
                    store.CURRENT_AGENT.reset(tok)
            elif not (path in self.PUBLIC or path.startswith(("/install/", "/static/")) or
                      (path.startswith(("/s/", "/dl/")) and scope["method"] in ("GET", "HEAD"))):
                creds = _ui_creds()
                got = h.get(b"authorization", b"")
                user = _display_user(h, creds)
                author = creds[0].decode("utf-8", "replace") if creds else "human"
                if creds and not _basic_ok(got, creds):
                    # Signed in through Cloudflare Access with an allowed email: no second password.
                    email = await asyncio.to_thread(cf_access.verified_email,
                                                    h.get(cf_access.HEADER, b"").decode("latin-1")) \
                        if cf_access.enabled() and h.get(cf_access.HEADER) else None
                    if not email:
                        return await self._json(send, 401, {"error": "authentication required"},
                                                [(b"www-authenticate", b'Basic realm="artifact-inbox", charset="UTF-8"')])
                    user = author = email
                tok = ui.CURRENT_USER.set(user)
                actor = ui.CURRENT_COMMENT_AUTHOR.set(author)
                try:
                    return await self.app(scope, receive, send)
                finally:
                    ui.CURRENT_COMMENT_AUTHOR.reset(actor)
                    ui.CURRENT_USER.reset(tok)
        await self.app(scope, receive, send)

    @staticmethod
    async def _json(send, status, obj, extra=()):
        body = json.dumps(obj).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()), *extra]})
        await send({"type": "http.response.body", "body": body})


async def _backfill_search(stop: asyncio.Event) -> None:
    while not stop.is_set():
        batch = await run_in_threadpool(store.pending_index_batch)
        if not batch:
            return
        for item_id, version in batch:
            if stop.is_set():
                return
            await run_in_threadpool(store.index_document, item_id, version)


def build():
    store.init()
    app = mcp.streamable_http_app()
    mcp_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        async with mcp_lifespan(app) as state:
            stop = asyncio.Event()
            worker = asyncio.create_task(_backfill_search(stop))
            try:
                yield state
            finally:
                stop.set()
                await worker

    app.router.lifespan_context = lifespan
    app.router.routes.extend(ui.routes)
    from starlette.routing import Route
    app.router.routes.extend(agents_ui.routes)
    app.router.routes.extend(oauth.routes)
    app.router.routes.append(Route("/dl/{id}/{version}/{expires}/{principal}/{signature}", downloads.download))
    app.router.routes.append(Route("/api/claim", api_claim, methods=["POST"]))
    app.router.routes.append(Route("/api/push", api_push, methods=["POST"]))
    app.router.routes.append(Route("/api/projects", api_projects, methods=["GET", "POST"]))
    app.router.routes.append(Route("/api/items/{id}/project", api_move_item, methods=["PATCH"]))
    app.router.routes.append(Route("/api/items/{id}", api_update, methods=["PUT"]))
    return Guard(app)


app = build()
