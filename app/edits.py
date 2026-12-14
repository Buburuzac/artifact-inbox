"""Source-preserving edits for text artifacts."""
import re
from html.parser import HTMLParser

from . import store


def _unique(source: str, marker: str) -> int:
    if not marker:
        raise store.PushError(400, "edit text or anchor must not be empty")
    offset = source.find(marker)
    if offset < 0 or source.find(marker, offset + 1) != -1:
        raise store.PushError(409, "edit text or anchor must occur exactly once")
    return offset


def replace(item_id, edits, expected_version):
    if not edits:
        raise store.PushError(400, "edits must not be empty")
    row, source = store.editable_version(item_id, expected_version)
    for edit in edits:
        index = _unique(source, edit.old)
        source = source[:index] + edit.new + source[index + len(edit.old):]
        if len(source) > store.MAX_BYTES:
            raise store.PushError(413, "file too large (limit 50 MB)")
    return store.update_item(item_id, data=source.encode(), text_edit=True,
                             expected_version=row["version"])


class _Anchors(HTMLParser):
    CDATA_CONTENT_ELEMENTS = (*HTMLParser.CDATA_CONTENT_ELEMENTS, "textarea", "title")

    def __init__(self, source, before=None):
        super().__init__(convert_charrefs=False)
        self.section_id = before.removeprefix("#") if before and not before.startswith("<") else None
        self.start_tag = before if before and re.match(r"<[A-Za-z]", before) else None
        closing = re.fullmatch(r"</([A-Za-z][\w:-]*)\s*>", before or "")
        self.end_tag = closing[1].lower() if closing else None
        self.matches = []
        self.template_depth = 0
        self.end = {"body": [], "html": []}
        self.source = source
        self.line = 1
        self.line_start = 0
        self.feed(source)
        self.close()

    def _offset(self):
        line, column = self.getpos()
        while self.line < line:
            self.line_start = self.source.index("\n", self.line_start) + 1
            self.line += 1
        return self.line_start + column

    def handle_starttag(self, tag, attrs):
        if not self.template_depth and (
            (self.section_id is not None and ("id", self.section_id) in attrs)
            or (self.start_tag is not None and self.get_starttag_text() == self.start_tag)
        ):
            self.matches.append(self._offset())
        if tag == "template":
            self.template_depth += 1

    def handle_endtag(self, tag):
        if self.template_depth:
            if tag == "template":
                self.template_depth -= 1
            return
        if tag == self.end_tag:
            self.matches.append(self._offset())
        if tag in self.end:
            self.end[tag].append(self._offset())


def append(item_id, content, format, before, expected_version):
    if not content.strip():
        raise store.PushError(400, "section must not be empty")
    row, source = store.editable_version(item_id, expected_version)
    if format != row["type"]:
        raise store.PushError(415, "section format must match the artifact type")
    index = len(source)
    if format == "html":
        anchors = _Anchors(source, before)
        if before is not None:
            if len(anchors.matches) != 1:
                raise store.PushError(409, "HTML anchor must match exactly one tag or element ID")
            index = anchors.matches[0]
        else:
            endings = anchors.end["body"] or anchors.end["html"]
            if endings:
                index = endings[-1]
    elif before is not None:
        index = _unique(source, before)
    result = source[:index] + "\n\n" + content + "\n\n" + source[index:]
    return store.update_item(item_id, data=result.encode(), text_edit=True,
                             expected_version=row["version"])
