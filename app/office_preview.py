"""Bounded, escaped previews of Office documents."""
import logging
import subprocess
from html import escape
from itertools import islice
from zipfile import ZipFile

import openpyxl
import xlrd
from defusedxml import ElementTree

from .i18n import t

MAX_FILE = 12 * 1024 * 1024
MAX_EXPANDED = 24 * 1024 * 1024
MAX_SHEETS = 12
MAX_ROWS = 50
MAX_COLUMNS = 20
WORD_NAMESPACES = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
)
logger = logging.getLogger(__name__)


def _table(rows):
    cells = (
        "<tr>" + "".join(f"<td>{escape(str(value)[:300]) if value is not None else ''}</td>" for value in row) + "</tr>"
        for row in rows
    )
    return "<div class=office-grid><table><tbody>" + "".join(cells) + "</tbody></table></div>"


def _xlsx(path):
    # Passing a stream also supports older items stored under a generic .bin name.
    with path.open("rb") as stream:
        return _xlsx_stream(stream)


def _xlsx_stream(stream):
    workbook = openpyxl.load_workbook(stream, read_only=True, data_only=True, keep_links=False)
    try:
        sections = []
        for sheet in workbook.worksheets[:MAX_SHEETS]:
            rows = sheet.iter_rows(
                max_row=min(sheet.max_row or MAX_ROWS, MAX_ROWS),
                max_col=min(sheet.max_column or MAX_COLUMNS, MAX_COLUMNS), values_only=True,
            )
            sections.append(f"<h2>{escape(sheet.title)}</h2>{_table(rows)}")
        return "".join(sections)
    finally:
        workbook.close()


def _xls(path):
    with xlrd.open_workbook(filename=str(path), on_demand=True, use_mmap=False) as workbook:
        sections = []
        for index in range(min(workbook.nsheets, MAX_SHEETS)):
            sheet = workbook.sheet_by_index(index)
            rows = (sheet.row_values(row, end_colx=MAX_COLUMNS) for row in range(min(sheet.nrows, MAX_ROWS)))
            sections.append(f"<h2>{escape(sheet.name)}</h2>{_table(rows)}")
            workbook.unload_sheet(index)
        return "".join(sections)


def _docx(path):
    with ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    tag = root.tag.partition("}")[0] + "}"
    if tag[1:-1] not in WORD_NAMESPACES:
        return ""
    body = root.find(f"{tag}body")
    if body is None:
        return ""

    def text(node):
        return "".join(piece.text or "" for piece in node.iter(f"{tag}t"))

    blocks = []
    remaining = 20_000
    for block in islice(body, 150):
        if remaining <= 0:
            break
        if block.tag == f"{tag}p":
            content = text(block)[:remaining]
            remaining -= len(content)
            blocks.append(f"<p>{escape(content)}</p>")
        elif block.tag == f"{tag}tbl":
            rows = []
            for row in islice(block.iterfind(f"{tag}tr"), MAX_ROWS):
                cells = []
                for cell in islice(row.iterfind(f"{tag}tc"), MAX_COLUMNS):
                    content = text(cell)[:min(300, remaining)]
                    remaining -= len(content)
                    cells.append(content)
                rows.append(cells)
                if remaining <= 0:
                    break
            blocks.append(_table(rows))
    return "".join(blocks)


def _doc(path):
    result = subprocess.run(
        ["antiword", "-m", "UTF-8.txt", str(path.resolve())],
        capture_output=True, timeout=4, check=True,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    )
    return f"<pre>{escape(result.stdout.decode('utf-8', errors='replace')[:20_000])}</pre>"


_RENDERERS = {"xls": _xls, "xlsx": _xlsx, "doc": _doc, "docx": _docx}


def render(path, typ):
    message = t("Preview unavailable. Download the original file to view it.")
    try:
        if path.stat().st_size <= MAX_FILE:
            if typ in ("xlsx", "docx"):
                with ZipFile(path) as archive:
                    entries = archive.infolist()
                    if len(entries) > 2048 or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
                        return f"<p class=hint>{message}</p>"
            content = _RENDERERS[typ](path)
            if content:
                notice = (t("Preview shows up to 12 sheets and the first 50 rows and 20 columns per sheet.")
                          if typ in ("xls", "xlsx") else t("Preview shows an excerpt of the document."))
                return f"<div class=doc><p class=hint>{notice}</p>{content}</div>"
    except Exception as exc:
        # Parsers differ in which exceptions they raise for malformed or encrypted documents.
        logger.info("Office preview unavailable for %s (%s)", typ, type(exc).__name__)
    return f"<p class=hint>{message}</p>"
