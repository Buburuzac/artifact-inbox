"""SQLite metadata + file storage + ingest/validation. No web code here."""
import base64
import binascii
import contextvars
import hashlib
import io
import ipaddress
import math
import os
import re
import secrets
import socket
import struct
import sqlite3
import threading
import time
import urllib.parse
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from xml.etree.ElementTree import ParseError

import httpx
import olefile
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from PIL import Image

from . import extract

DATA_DIR = Path(os.environ.get("INBOX_DATA_DIR", "/data"))
FILES_DIR = DATA_DIR / "files"
DB_PATH = DATA_DIR / "inbox.db"
MAX_BYTES = 50 * 1024 * 1024
IMAGE_MIME = {
    "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp",
    "bmp": "image/bmp", "tiff": "image/tiff", "ico": "image/vnd.microsoft.icon",
}
OFFICE_MIME = {
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
MIME = {
    "pdf": "application/pdf", "html": "text/html; charset=utf-8",
    "markdown": "text/plain; charset=utf-8", "text": "text/plain; charset=utf-8",
    "file": "application/octet-stream", **OFFICE_MIME, **IMAGE_MIME,
}
TYPES = tuple(MIME)
EXT = {typ: typ for typ in TYPES}
EXT.update(markdown="md", text="txt", jpeg="jpg", file="bin")
BY_EXT = {".md": "markdown", ".markdown": "markdown", ".html": "html", ".htm": "html", ".txt": "text"}
IMAGE_SIGNATURES = (
    (b"\xff\xd8\xff", "jpeg"), (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF87a", "gif"), (b"GIF89a", "gif"), (b"BM", "bmp"),
    (b"II*\x00", "tiff"), (b"MM\x00*", "tiff"), (b"\x00\x00\x01\x00", "ico"),
)
OFFICE_PARTS = {
    "/xl/workbook.xml": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"),
    "/word/document.xml": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"),
}
PACKAGE_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT 'general',
  source_agent TEXT NOT NULL DEFAULT 'unknown',
  summary TEXT,
  type TEXT NOT NULL,
  file_path TEXT NOT NULL,
  download_name TEXT,
  size INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  done INTEGER NOT NULL DEFAULT 0,
  done_at TEXT,
  project_id TEXT
);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL COLLATE NOCASE UNIQUE,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shares (
  id TEXT PRIMARY KEY,
  item_id TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  expires_at TEXT,
  revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS shares_item ON shares(item_id, created_at DESC);
CREATE TABLE IF NOT EXISTS item_state (
  id TEXT PRIMARY KEY,
  data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  last_used_at TEXT,
  revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS claims (
  id TEXT PRIMARY KEY,
  code_hash TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT
);
CREATE INDEX IF NOT EXISTS items_done_created ON items(done, created_at DESC);
CREATE TABLE IF NOT EXISTS item_versions (
  revision_id INTEGER PRIMARY KEY,
  item_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  title TEXT NOT NULL,
  type TEXT NOT NULL,
  file_path TEXT NOT NULL,
  download_name TEXT,
  size INTEGER NOT NULL,
  updated_at TEXT NOT NULL,
  updated_by TEXT NOT NULL,
  extracted TEXT,
  extraction_error TEXT,
  UNIQUE(item_id, version)
);
CREATE INDEX IF NOT EXISTS item_versions_pending ON item_versions(revision_id)
  WHERE extracted IS NULL AND extraction_error IS NULL;
CREATE VIRTUAL TABLE IF NOT EXISTS item_search USING fts5(
  title, summary, body, tokenize='unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS item_relations (
  item_id TEXT NOT NULL,
  parent_id TEXT NOT NULL,
  PRIMARY KEY(item_id, parent_id)
);
CREATE INDEX IF NOT EXISTS item_relations_parent ON item_relations(parent_id);
CREATE TABLE IF NOT EXISTS item_comments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT NOT NULL,
  text TEXT NOT NULL,
  author TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS item_comments_item ON item_comments(item_id, id);
CREATE TABLE IF NOT EXISTS oauth_clients (
  client_id TEXT PRIMARY KEY,
  secret_hash TEXT,
  name TEXT NOT NULL,
  redirect_uris TEXT NOT NULL,
  auth_method TEXT NOT NULL,
  cimd INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_codes (
  code_hash TEXT PRIMARY KEY,
  client_id TEXT NOT NULL,
  redirect_uri TEXT NOT NULL,
  code_challenge TEXT NOT NULL,
  expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_grants (
  id TEXT PRIMARY KEY,
  client_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  refresh_hash TEXT NOT NULL UNIQUE,
  refresh_expires_at REAL NOT NULL,
  revoked_at TEXT
);
"""
_lock = threading.Lock()
_extract_lock = threading.Lock()
# Name of the per-agent token that authenticated the current request (None for the admin token).
# When set it overrides any client-supplied source_agent.
CURRENT_AGENT: contextvars.ContextVar = contextvars.ContextVar("current_agent", default=None)


class PushError(Exception):
    """Validation failure; .status is the HTTP status the REST API should use."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class VersionConflict(PushError):
    def __init__(self, version: int):
        super().__init__(409, f"version conflict; current_version={version}")
        self.current_version = version


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def db() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        c.execute("BEGIN IMMEDIATE")
        columns = {r[1] for r in c.execute("PRAGMA table_info(items)")}
        if "download_name" not in columns:
            c.execute("ALTER TABLE items ADD COLUMN download_name TEXT")
        if "project_id" not in columns:
            c.execute("ALTER TABLE items ADD COLUMN project_id TEXT")
        if "version" not in columns:
            c.execute("ALTER TABLE items ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
            c.execute("ALTER TABLE items ADD COLUMN created_by TEXT")
            c.execute("ALTER TABLE items ADD COLUMN updated_by TEXT")
            c.execute("ALTER TABLE items ADD COLUMN updated_at TEXT")
            c.execute("UPDATE items SET created_by=source_agent, updated_by=source_agent, updated_at=created_at")
            c.execute("""INSERT INTO item_versions(item_id,version,title,type,file_path,download_name,size,updated_at,updated_by)
                          SELECT id,version,title,type,file_path,download_name,size,updated_at,updated_by FROM items""")
        if c.execute("PRAGMA user_version").fetchone()[0] < 1:
            # Previously extracted HTML tables could contain unescaped Markdown separators.
            c.execute("""DELETE FROM item_search WHERE rowid IN (
                         SELECT revision_id FROM item_versions
                         WHERE type IN ('html','markdown') AND instr(extracted,'|') > 0)""")
            c.execute("""UPDATE item_versions SET extracted=NULL
                         WHERE type IN ('html','markdown') AND instr(extracted,'|') > 0""")
            c.execute("PRAGMA user_version=1")
        c.execute("""INSERT INTO item_search(rowid,title,summary,body)
                     SELECT v.revision_id,i.title,COALESCE(i.summary,''),''
                     FROM item_versions v JOIN items i ON i.id=v.item_id AND i.version=v.version
                     LEFT JOIN item_search s ON s.rowid=v.revision_id
                     WHERE v.extracted IS NULL AND v.extraction_error IS NULL AND s.rowid IS NULL""")
        c.execute("CREATE INDEX IF NOT EXISTS items_project_created ON items(project_id, created_at DESC)")
        if "expires_at" not in {r[1] for r in c.execute("PRAGMA table_info(agents)")}:
            # Set only for OAuth access tokens, which are short-lived and rotated by refresh.
            c.execute("ALTER TABLE agents ADD COLUMN expires_at TEXT")
        for table in ("agents", "claims"):
            if "can_write" not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN can_write INTEGER NOT NULL DEFAULT 1")


def norm_category(v) -> str:
    v = " ".join(str(v or "").split()).lower()[:40]
    return v or "general"


def norm_project_name(v) -> str:
    name = " ".join(str(v or "").split())[:120]
    if not name:
        raise PushError(400, "project name is required")
    return name


def create_project(name) -> dict:
    project = {"id": uuid.uuid4().hex, "name": norm_project_name(name), "created_at": now()}
    try:
        with _lock, db() as c:
            c.execute("INSERT INTO projects(id,name,created_at) VALUES (?,?,?)",
                      (project["id"], project["name"], project["created_at"]))
    except sqlite3.IntegrityError:
        raise PushError(409, "a project with this name already exists")
    return project


def get_project(project_id: str) -> dict | None:
    with db() as c:
        r = c.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return dict(r) if r else None


def list_projects() -> list[dict]:
    with db() as c:
        rows = c.execute("""SELECT p.id, p.name, p.created_at, COUNT(i.id) AS count,
                            COALESCE(SUM(i.done=0), 0) AS unread
                           FROM projects p LEFT JOIN items i ON i.project_id=p.id
                           GROUP BY p.id ORDER BY p.name COLLATE NOCASE""").fetchall()
    return [dict(r) for r in rows]


def delete_project(project_id: str) -> bool:
    with _lock, db() as c:
        c.execute("UPDATE items SET project_id=NULL WHERE project_id=?", (project_id,))
        return c.execute("DELETE FROM projects WHERE id=?", (project_id,)).rowcount > 0


def _project_id(project_id, connection=None) -> str | None:
    if project_id is None or project_id == "":
        return None
    project = (get_project(str(project_id)) if connection is None else
               connection.execute("SELECT 1 FROM projects WHERE id=?", (str(project_id),)).fetchone())
    if not project:
        raise PushError(400, "no such project")
    return str(project_id)


def _is_text(data: bytes) -> bool:
    if b"\x00" in data[:8192]:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _detect_office_zip(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            manifest = archive.getinfo("[Content_Types].xml")
            if manifest.file_size <= 1024 * 1024:
                root = ElementTree.fromstring(archive.read(manifest))
                if root.tag == f"{PACKAGE_TYPES}Types":
                    parts = [
                        (part.attrib.get("PartName"), part.attrib.get("ContentType"))
                        for part in root.findall(f"{PACKAGE_TYPES}Override")
                        if part.attrib.get("PartName") in OFFICE_PARTS
                    ]
                    if len(parts) == 1:
                        part_name, content_type = parts[0]
                        typ, expected_type = OFFICE_PARTS[part_name]
                        if content_type == expected_type and archive.getinfo(part_name[1:]).file_size:
                            return typ
    except (KeyError, OSError, ValueError, RuntimeError, zipfile.BadZipFile, ParseError, DefusedXmlException):
        pass
    return "file"


def _validate_image(data: bytes, typ: str) -> str:
    formats = [typ.upper()]
    try:
        with Image.open(io.BytesIO(data), formats=formats) as image:
            image.verify()
        with Image.open(io.BytesIO(data), formats=formats) as image:
            image.load()
    except (OSError, ValueError, SyntaxError, EOFError, struct.error, Image.DecompressionBombError):
        return "file"
    return typ


def _detect_binary(data: bytes) -> str | None:
    if data.startswith(olefile.MAGIC):
        try:
            with olefile.OleFileIO(io.BytesIO(data)) as document:
                if document.exists("WordDocument"):
                    return "doc"
                if document.exists("Workbook") or document.exists("Book"):
                    return "xls"
        except (OSError, ValueError):
            pass
        return "file"
    elif data.startswith(b"RIFF") and data[8:16] in (b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X"):
        return _validate_image(data, "webp")
    else:
        for signature, typ in IMAGE_SIGNATURES:
            if data.startswith(signature) and (typ not in ("bmp", "gif") or not _is_text(data)):
                return _validate_image(data, typ)

    if b"%PDF-" in data[:1024]:
        return "pdf"
    return None


def detect_type(data: bytes, filename: str | None, declared: str | None, from_text: bool) -> str:
    """Identify binary formats from their contents and use filename hints for text."""
    declared = (declared or "").strip().lower() or None
    if data.startswith(b"PK\x03\x04"):
        return _detect_office_zip(data)
    if declared == "file":
        return "file"
    binary = _detect_binary(data)
    if binary:
        return binary if declared in (None, binary) else "file"
    if not _is_text(data):
        return "file"
    if declared:
        return declared if declared in BY_EXT.values() else "file"
    ext = os.path.splitext(filename or "")[1].lower()
    if ext:
        return BY_EXT.get(ext, "file")
    if not from_text:
        head = data[:2048].lstrip().lower()
        if head.startswith((b"<!doctype html", b"<html")):
            return "html"
    return "markdown"


def _block_private(host: str) -> None:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise PushError(400, f"cannot resolve {host}")
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise PushError(400, "url resolves to a non-public address; fetch refused")


def fetch_url(url: str) -> tuple[bytes, str]:
    """Download http(s) content (SSRF-guarded, size-capped, manual redirects)."""
    name = ""
    with httpx.Client(timeout=30, follow_redirects=False) as client:
        for _ in range(4):
            p = urllib.parse.urlsplit(url)
            if p.scheme not in ("http", "https") or not p.hostname:
                raise PushError(400, "url must be http(s)")
            _block_private(p.hostname)
            with client.stream("GET", url) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    url = urllib.parse.urljoin(url, r.headers["location"])
                    continue
                if r.status_code != 200:
                    raise PushError(400, f"url fetch failed: HTTP {r.status_code}")
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > MAX_BYTES:
                        raise PushError(413, "file too large (limit 50 MB)")
                name = os.path.basename(p.path)
                return bytes(buf), name
    raise PushError(400, "too many redirects")


def _download_name(typ: str, filename: str | None) -> str | None:
    if typ != "file" or not filename:
        return None
    basename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in basename if ch.isprintable()).strip()[-255:]
    return name if name not in ("", ".", "..") else None


def _validate_content(data: bytes) -> None:
    if not data:
        raise PushError(400, "empty content")
    if len(data) > MAX_BYTES:
        raise PushError(413, "file too large (limit 50 MB)")


@contextmanager
def _stored_file(filename: str, data: bytes):
    """Keep immutable bytes only after the transaction referencing them commits."""
    path = FILES_DIR / filename
    stream = path.open("xb")
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(FILES_DIR, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        yield
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _index(c, revision_id, title, summary, body):
    c.execute("INSERT INTO item_search(rowid,title,summary,body) VALUES(?,?,?,?)",
              (revision_id, title, summary or "", body or ""))


def _save_version(c, it, extracted, error):
    revision = c.execute(
        """INSERT INTO item_versions(item_id,version,title,type,file_path,download_name,size,
                                     updated_at,updated_by,extracted,extraction_error)
           VALUES(:id,:version,:title,:type,:file_path,:download_name,:size,
                  :updated_at,:updated_by,:extracted,:error)""",
        dict(it, extracted=extracted, error=error),
    )
    _index(c, revision.lastrowid, it["title"], it["summary"], extracted)


def _set_relations(c, item_id, based_on):
    if based_on is None:
        return
    if len(based_on) > 100:
        raise PushError(400, "based_on accepts up to 100 ids")
    parents = list(dict.fromkeys(based_on))
    for parent in parents:
        if parent == item_id or not c.execute("SELECT 1 FROM items WHERE id=?", (parent,)).fetchone():
            raise PushError(400, f"invalid based_on item: {parent}")
    c.execute("DELETE FROM item_relations WHERE item_id=?", (item_id,))
    c.executemany("INSERT INTO item_relations(item_id,parent_id) VALUES(?,?)",
                  ((item_id, parent) for parent in parents))


def add_item(*, title, category=None, data: bytes, filename=None, declared_type=None,
             summary=None, source_agent=None, project_id=None, from_text=False, based_on=None) -> dict:
    title = " ".join(str(title or "").split())[:300]
    if not title:
        raise PushError(400, "title is required")
    _validate_content(data)
    typ = detect_type(data, filename, declared_type, from_text)
    extracted, error = extract.extract(data, typ)
    item_id = uuid.uuid4().hex
    filename_on_disk = f"{item_id}.{EXT[typ]}"
    source = " ".join(str(CURRENT_AGENT.get() or source_agent or "").split())[:80] or "unknown"
    actor = CURRENT_AGENT.get() or "admin"
    stamp = now()
    it = dict(id=item_id, title=title, category=norm_category(category), source_agent=source,
              summary=(str(summary).strip()[:1000] or None) if summary else None,
              type=typ, file_path=filename_on_disk, download_name=_download_name(typ, filename),
              size=len(data), created_at=stamp, created_by=actor, updated_at=stamp, updated_by=actor,
              version=1, done=0, done_at=None)
    with _stored_file(filename_on_disk, data), _lock, db() as c:
        c.execute("BEGIN IMMEDIATE")
        it["project_id"] = _project_id(project_id, c)
        c.execute("""INSERT INTO items(id,title,category,source_agent,summary,type,file_path,download_name,size,
                                       created_at,project_id,created_by,updated_at,updated_by,version)
                     VALUES (:id,:title,:category,:source_agent,:summary,:type,:file_path,:download_name,:size,
                             :created_at,:project_id,:created_by,:updated_at,:updated_by,:version)""", it)
        _set_relations(c, item_id, based_on)
        _save_version(c, it, extracted, error)
    return it


def _require_item(c, item_id, expected_version=None) -> dict:
    row = c.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    if row is None:
        raise PushError(404, "no such item")
    if expected_version is not None and row["version"] != expected_version:
        raise VersionConflict(row["version"])
    return dict(row)


def _advance(c, it, extracted, error):
    c.execute("""DELETE FROM item_search WHERE rowid IN
                 (SELECT revision_id FROM item_versions WHERE item_id=:id AND version=:version)""", it)
    it.update(version=it["version"] + 1, updated_at=now(), updated_by=CURRENT_AGENT.get() or "admin")
    c.execute("""UPDATE items SET title=:title,category=:category,summary=:summary,type=:type,file_path=:file_path,
                    download_name=:download_name,size=:size,project_id=:project_id,version=:version,
                    updated_at=:updated_at,updated_by=:updated_by WHERE id=:id""", it)
    _save_version(c, it, extracted, error)


def update_item(item_id, *, data: bytes, filename=None, declared_type=None, title=None, category=None,
                summary=None, project_id=None, from_text=False, expected_version=None, based_on=None,
                text_edit=False) -> dict:
    """Replace content while preserving the previous version and the item's identity."""
    with db() as c:
        current = _require_item(c, item_id, expected_version)
    _validate_content(data)
    typ = current["type"] if text_edit else detect_type(data, filename, declared_type, from_text)
    extracted, error = extract.extract(data, typ)
    filename_on_disk = f"{item_id}-{uuid.uuid4().hex}.{EXT[typ]}"
    with _stored_file(filename_on_disk, data), _lock, db() as c:
        c.execute("BEGIN IMMEDIATE")
        it = _require_item(c, item_id, expected_version)
        new_project = _project_id(project_id, c) if project_id is not None else it["project_id"]
        it.update(title=" ".join(str(title or "").split())[:300] or it["title"],
                  category=norm_category(category) if category else it["category"],
                  summary=(str(summary).strip()[:1000] or None) if summary else it["summary"],
                  type=typ, file_path=filename_on_disk, download_name=_download_name(typ, filename),
                  size=len(data), project_id=new_project)
        _set_relations(c, item_id, based_on)
        _advance(c, it, extracted, error)
    return it


def _version_row(c, item_id, version=None):
    if version is None:
        version = _require_item(c, item_id)["version"]
    row = c.execute("SELECT * FROM item_versions WHERE item_id=? AND version=?", (item_id, version)).fetchone()
    if not row:
        raise PushError(404, "no such item version")
    return dict(row)


def item_version(item_id, version=None) -> dict:
    with db() as c:
        c.execute("BEGIN")
        return _version_row(c, item_id, version)


def versions(item_id, limit=20, offset=0) -> list[dict]:
    with db() as c:
        _require_item(c, item_id)
        return [dict(row) for row in c.execute(
            """SELECT version,title,type,size,updated_by,updated_at FROM item_versions
               WHERE item_id=? ORDER BY version DESC LIMIT ? OFFSET ?""",
            (item_id, max(1, min(limit, 100)), max(0, offset)),
        )]


def restore_version(item_id, version, expected_version) -> dict:
    old = extracted_version(item_version(item_id, version))
    with _lock, db() as c:
        c.execute("BEGIN IMMEDIATE")
        it = _require_item(c, item_id, expected_version)
        it.update({key: old[key] for key in ("type", "file_path", "download_name", "size")})
        _advance(c, it, old["extracted"], old["extraction_error"])
    return it


def _read_bytes(row) -> bytes:
    try:
        return file_for(row).read_bytes()
    except FileNotFoundError:
        raise PushError(404, "document file unavailable") from None


def source_text(row) -> str:
    if row["type"] not in extract.TEXT_TYPES:
        raise PushError(415, "source is only available as text for HTML, Markdown and plain text")
    return _read_bytes(row).decode("utf-8")


def extracted_version(row) -> dict:
    if row["extracted"] is not None or row["extraction_error"] is not None:
        return row
    with _extract_lock:
        row = item_version(row["item_id"], row["version"])
        if row["extracted"] is not None or row["extraction_error"] is not None:
            return row
        try:
            data = _read_bytes(row)
        except PushError as error:
            body, message = None, str(error)
        else:
            typ = row["type"]
            if typ == "file" and data.startswith(b"PK\x03\x04"):
                typ = _detect_office_zip(data)
            body, message = extract.extract(data, typ)
        with _lock, db() as c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute("""UPDATE item_versions SET extracted=?,extraction_error=?
                            WHERE revision_id=? AND item_id=? AND extracted IS NULL AND extraction_error IS NULL""",
                         (body, message, row["revision_id"], row["item_id"])).rowcount:
                current = _require_item(c, row["item_id"])
                if current["version"] == row["version"]:
                    c.execute("DELETE FROM item_search WHERE rowid=?", (row["revision_id"],))
                    _index(c, row["revision_id"], current["title"], current["summary"], body)
        return dict(row, extracted=body, extraction_error=message)


def editable_version(item_id, expected_version=None):
    row = item_version(item_id)
    if expected_version is not None and row["version"] != expected_version:
        raise VersionConflict(row["version"])
    return row, source_text(row)


def add_comment(item_id, text, author=None) -> dict:
    text = text.strip()
    if not text or len(text) > 10_000:
        raise PushError(400, "comment must contain 1–10000 characters")
    with _lock, db() as c:
        c.execute("BEGIN IMMEDIATE")
        _require_item(c, item_id)
        row = c.execute(
            """INSERT INTO item_comments(item_id,text,author,created_at) VALUES(?,?,?,?)
               RETURNING id,item_id,text,author,created_at""",
            (item_id, text, CURRENT_AGENT.get() or author or "admin", now()),
        ).fetchone()
    return dict(row)


def list_comments(item_id, limit=50, offset=0):
    with db() as c:
        _require_item(c, item_id)
        return [dict(row) for row in c.execute(
            "SELECT id,item_id,text,author,created_at FROM item_comments WHERE item_id=? ORDER BY id LIMIT ? OFFSET ?",
            (item_id, max(1, min(limit, 200)), max(0, offset)),
        )]


def relations(item_id):
    with db() as c:
        return {
            "based_on": [row[0] for row in c.execute(
                "SELECT parent_id FROM item_relations WHERE item_id=? ORDER BY parent_id", (item_id,))],
            "derived": [row[0] for row in c.execute(
                "SELECT item_id FROM item_relations WHERE parent_id=? ORDER BY item_id", (item_id,))],
        }


def decode_b64(s: str) -> bytes:
    if len(s) > MAX_BYTES * 4 // 3 + 16:
        raise PushError(413, "file too large (limit 50 MB)")
    try:
        return base64.b64decode(s, validate=False)
    except (binascii.Error, ValueError):
        raise PushError(400, "content_base64 is not valid base64")


def get_item(item_id: str) -> dict | None:
    with db() as c:
        r = c.execute("SELECT items.*, projects.name AS project_name FROM items "
                      "LEFT JOIN projects ON projects.id=items.project_id WHERE items.id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def _filters(status, category, project_id, source_agent, updated_since=None):
    where, args = [], []
    if status in ("unread", "done"):
        where.append("items.done=?")
        args.append(int(status == "done"))
    elif status not in ("all", None, ""):
        raise PushError(400, "status must be unread, done or all")
    for column, value in (("category", norm_category(category) if category else None),
                          ("project_id", project_id), ("source_agent", source_agent)):
        if value:
            where.append(f"items.{column}=?")
            args.append(value)
    if updated_since:
        try:
            since = datetime.fromisoformat(updated_since)
            if since.tzinfo is None:
                raise ValueError
            # Stored timestamps have second precision. Round up for an inclusive comparison.
            stamp = datetime.fromtimestamp(math.ceil(since.timestamp()), timezone.utc)
            args.append(stamp.isoformat(timespec="seconds").replace("+00:00", "Z"))
        except (ValueError, OverflowError, OSError):
            raise PushError(400, "updated_since must be an ISO 8601 timestamp with timezone") from None
        where.append("items.updated_at>=?")
    return where, args


def list_items(status="unread", category=None, project_id=None, limit=50, offset=0, sort="recent",
               source_agent=None, updated_since=None) -> list[dict]:
    where, args = _filters(status, category, project_id, source_agent, updated_since)
    order = "items.category ASC, items.created_at DESC" if sort == "category" else "items.created_at DESC, items.rowid DESC"
    sql = ("SELECT items.*, projects.name AS project_name FROM items "
           "LEFT JOIN projects ON projects.id=items.project_id" + (" WHERE " + " AND ".join(where) if where else ""))
    sql += f" ORDER BY {order} LIMIT ? OFFSET ?"
    with db() as c:
        return [dict(r) for r in c.execute(sql, (*args, max(1, min(int(limit), 500)), max(0, int(offset))))]


def pending_index_batch(limit=4):
    with db() as c:
        return c.execute(
            """SELECT v.item_id,v.version FROM item_versions v
               JOIN items i ON i.id=v.item_id AND i.version=v.version
               WHERE v.extracted IS NULL AND v.extraction_error IS NULL
               ORDER BY v.revision_id LIMIT ?""", (limit,),
        ).fetchall()


def index_document(item_id, version):
    try:
        extracted_version(item_version(item_id, version))
    except PushError as exc:
        if exc.status != 404:
            raise


def search(query, category=None, project_id=None, source_agent=None, status="all", limit=20):
    terms = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
    if not terms or len(query) > 500 or len(terms) > 30:
        raise PushError(400, "search requires 1–30 words in at most 500 characters")
    expression = " AND ".join(f'"{term}"*' for term in terms)
    where, args = _filters(status, category, project_id, source_agent)
    filters = (" AND " + " AND ".join(where)) if where else ""
    joins = """FROM item_versions v JOIN items ON items.id=v.item_id AND items.version=v.version
               LEFT JOIN projects ON projects.id=items.project_id"""
    sql = f"""SELECT items.id,items.title,items.category,items.project_id,projects.name AS project,
                     items.updated_at,items.source_agent,
                     snippet(item_search,-1,'[',']',' … ',24) AS fragment
              {joins} JOIN item_search ON item_search.rowid=v.revision_id
              WHERE item_search MATCH ? {filters}
              ORDER BY bm25(item_search,5.0,2.0,1.0), items.updated_at DESC, items.id LIMIT ?"""
    with db() as c:
        c.execute("BEGIN")
        pending = c.execute(f"""SELECT 1 {joins}
                                 WHERE v.extracted IS NULL AND v.extraction_error IS NULL {filters}
                                 LIMIT 1""", args).fetchone()
        rows = [dict(r) for r in c.execute(sql, (expression, *args, max(1, min(limit, 100))))]
    return rows, pending is not None


def categories(status="all") -> list[dict]:
    where = {"unread": "WHERE done=0", "done": "WHERE done=1"}.get(status, "")
    with db() as c:
        return [{"category": r[0], "count": r[1], "unread": r[2]} for r in c.execute(
            f"SELECT category, COUNT(*), SUM(done=0) FROM items {where} GROUP BY category ORDER BY category")]


def counts() -> dict:
    with db() as c:
        t, u = c.execute("SELECT COUNT(*), COALESCE(SUM(done=0),0) FROM items").fetchone()
    return {"all": t, "unread": u, "done": t - u}


def set_done(item_id: str, done: bool) -> dict | None:
    with _lock, db() as c:
        c.execute("UPDATE items SET done=?, done_at=? WHERE id=?",
                  (1 if done else 0, now() if done else None, item_id))
    return get_item(item_id)


def set_project(item_id: str, project_id: str | None) -> dict | None:
    project_id = _project_id(project_id)
    with _lock, db() as c:
        if not c.execute("UPDATE items SET project_id=? WHERE id=?", (project_id, item_id)).rowcount:
            return None
    return get_item(item_id)


def mark_all_done(category=None) -> int:
    sql, args = "UPDATE items SET done=1, done_at=? WHERE done=0", [now()]
    if category:
        sql += " AND category=?"
        args.append(norm_category(category))
    with _lock, db() as c:
        return c.execute(sql, args).rowcount


def delete_item(item_id: str) -> bool:
    with _lock, db() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("DELETE FROM items WHERE id=?", (item_id,)).rowcount:
            return False
        paths = c.execute("SELECT DISTINCT file_path FROM item_versions WHERE item_id=?", (item_id,)).fetchall()
        c.execute("DELETE FROM item_search WHERE rowid IN (SELECT revision_id FROM item_versions WHERE item_id=?)", (item_id,))
        c.execute("DELETE FROM item_versions WHERE item_id=?", (item_id,))
        c.execute("DELETE FROM item_relations WHERE item_id=? OR parent_id=?", (item_id, item_id))
        c.execute("DELETE FROM item_comments WHERE item_id=?", (item_id,))
        c.execute("DELETE FROM shares WHERE item_id=?", (item_id,))
        c.execute("DELETE FROM item_state WHERE id=?", (item_id,))
    for row in paths:
        (FILES_DIR / row["file_path"]).unlink(missing_ok=True)
    return True


def file_for(item: dict) -> Path:
    return FILES_DIR / item["file_path"]


SHARE_TTLS = {"day": 86400, "week": 7 * 86400, "month": 30 * 86400, "never": None}


def create_share(item_id: str, duration: str = "week") -> tuple[dict, str]:
    if not get_item(item_id):
        raise PushError(404, "no such item")
    if duration not in SHARE_TTLS:
        raise PushError(400, "duration must be day, week, month or never")
    token = secrets.token_urlsafe(32)
    expires = SHARE_TTLS[duration]
    row = {"id": uuid.uuid4().hex, "item_id": item_id, "created_at": now(),
           "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + expires)) if expires else None,
           "revoked_at": None}
    with _lock, db() as c:
        c.execute("INSERT INTO shares(id,item_id,token_hash,created_at,expires_at,revoked_at) VALUES(?,?,?,?,?,NULL)",
                  (row["id"], item_id, hashlib.sha256(token.encode()).hexdigest(), row["created_at"], row["expires_at"]))
    return row, token


def list_shares(item_id: str) -> list[dict]:
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT id,item_id,created_at,expires_at,revoked_at FROM shares WHERE item_id=? ORDER BY created_at DESC",
            (item_id,))]


def revoke_share(item_id: str, share_id: str) -> bool:
    with _lock, db() as c:
        return c.execute("UPDATE shares SET revoked_at=? WHERE id=? AND item_id=? AND revoked_at IS NULL",
                         (now(), share_id, item_id)).rowcount > 0


def shared_item(token: str) -> dict | None:
    if not isinstance(token, str) or len(token) != 43 or not all(c.isalnum() or c in "-_" for c in token):
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    with db() as c:
        r = c.execute("""SELECT i.* FROM shares s JOIN items i ON i.id=s.item_id
                         WHERE s.token_hash=? AND s.revoked_at IS NULL
                         AND (s.expires_at IS NULL OR s.expires_at>?)""", (digest, now())).fetchone()
    return dict(r) if r else None


MAX_STATE = 256 * 1024


def get_state(item_id: str) -> str:
    with db() as c:
        r = c.execute("SELECT data FROM item_state WHERE id=?", (item_id,)).fetchone()
    return r["data"] if r else "{}"


def set_state(item_id: str, data: str) -> None:
    with _lock, db() as c:
        c.execute("INSERT INTO item_state(id,data) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                  (item_id, data))
