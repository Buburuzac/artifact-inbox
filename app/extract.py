"""Convert stored documents into searchable text with Markdown tables."""
import io
import logging
import subprocess
import tempfile
import zipfile

import openpyxl
from bs4 import BeautifulSoup
from defusedxml import ElementTree
from markdown_it import MarkdownIt
from markdownify import MarkdownConverter

from .office_preview import MAX_EXPANDED, WORD_NAMESPACES

TEXT_TYPES = ("html", "markdown", "text")
MAX_TEXT = 10 * 1024 * 1024
MAX_MARKUP_BYTES = 8 * 1024 * 1024
logger = logging.getLogger(__name__)
_markdown = MarkdownIt("commonmark", {"html": True}).enable("table")


class ExtractionError(Exception):
    pass


class TableMarkdownConverter(MarkdownConverter):
    def convert_td(self, el, text, parent_tags):
        return super().convert_td(el, text.replace("|", r"\|"), parent_tags)

    convert_th = convert_td


def _html(source: str) -> str:
    soup = BeautifulSoup(source, "html.parser")
    for node in soup.select("head, style, script, template, noscript, svg, [hidden]"):
        node.decompose()
    return TableMarkdownConverter(
        heading_style="ATX", table_infer_header=True, strip=["a", "img"],
    ).convert_soup(soup).strip()


def _cell(value) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split()).replace("\\", "\\\\").replace("|", "\\|")


def _table(rows):
    for index, row in enumerate(rows):
        yield "| " + " | ".join(_cell(value) for value in row) + " |\n"
        if index == 0:
            yield "| " + " | ".join("---" for _ in row) + " |\n"
    yield "\n"


def _xlsx(data: bytes):
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        # Sparse sheets can declare a huge empty rectangle. Bound iteration independently of ZIP size.
        cells = 0
        for sheet in book.worksheets:
            # Some producers omit dimensions; stream rows once to find their actual widths.
            sheet.reset_dimensions()
            rows = []
            width = 0
            for row in sheet.values:
                last = next((len(row) - i for i, value in enumerate(reversed(row)) if value is not None), 0)
                row = row[:last]
                width = max(width, last, 1)
                if cells + (len(rows) + 1) * width > 500_000:
                    raise ExtractionError("XLSX exceeds the 500,000 cell extraction limit")
                rows.append(tuple(row))
            cells += len(rows) * width
            yield f"## {sheet.title}\n\n"
            yield from _table(row + (None,) * (width - len(row)) for row in rows)
    finally:
        book.close()


def _docx(archive):
    root = ElementTree.fromstring(archive.read("word/document.xml"))
    tag = root.tag.partition("}")[0] + "}"
    if tag[1:-1] not in WORD_NAMESPACES:
        raise ExtractionError("Unsupported DOCX document namespace")
    body = root.find(f"{tag}body")
    if body is None:
        raise ExtractionError("DOCX document body is missing")

    def text(node):
        return "".join(piece.text or "" for piece in node.iter(f"{tag}t"))

    for block in body:
        if block.tag == f"{tag}p":
            yield text(block) + "\n\n"
        elif block.tag == f"{tag}tbl":
            rows = [[text(cell) for cell in row.iterfind(f"{tag}tc")] for row in block.iterfind(f"{tag}tr")]
            width = max(map(len, rows), default=0)
            yield from _table(row + [""] * (width - len(row)) for row in rows)


def _bounded(parts) -> str:
    result = io.StringIO()
    for part in parts:
        if result.tell() + len(part) > MAX_TEXT:
            raise ExtractionError("Document exceeds the extracted text size limit")
        result.write(part)
    return result.getvalue().strip()


def _pdf(data: bytes) -> str:
    with tempfile.TemporaryFile() as output:
        # Limit the subprocess output file as well as runtime and address space.
        subprocess.run(
            ["sh", "-c", 'ulimit -f 20480 && ulimit -v 524288 && exec pdftotext -layout -enc UTF-8 - -'],
            input=data, stdout=output, stderr=subprocess.DEVNULL, timeout=20, check=True,
        )
        output.seek(0)
        result = output.read(MAX_TEXT + 1)
        if len(result) > MAX_TEXT:
            raise ExtractionError("PDF exceeds the extracted text size limit")
        return result.decode("utf-8").strip()


def extract(data: bytes, typ: str) -> tuple[str | None, str | None]:
    """Return cached searchable text or an explanation that can be shown to the reader."""
    try:
        if typ in ("html", "markdown") and len(data) > MAX_MARKUP_BYTES:
            raise ExtractionError("Document exceeds the 8 MiB markup extraction limit")
        if typ == "text":
            body = data.decode("utf-8")
        elif typ == "markdown":
            body = _html(_markdown.render(data.decode("utf-8")))
        elif typ == "html":
            body = _html(data.decode("utf-8"))
        elif typ == "pdf":
            body = _pdf(data)
        elif typ in ("docx", "xlsx"):
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if len(entries) > 2048 or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
                    raise ExtractionError("Office file exceeds the expanded size limit")
                body = _bounded(_docx(archive) if typ == "docx" else _xlsx(data))
        else:
            raise ExtractionError(f"Text extraction for {typ} is unsupported")
        if len(body) > MAX_TEXT:
            raise ExtractionError("Document exceeds the extracted text size limit")
        if not body.strip():
            raise ExtractionError(f"No extractable text found in {typ}")
        return body, None
    except ExtractionError as exc:
        return None, str(exc)
    except Exception as exc:
        # Different parsers raise different exceptions for damaged or encrypted uploads.
        logger.info("Content extraction failed for %s (%s)", typ, type(exc).__name__)
        return None, f"Could not extract text from {typ}"
