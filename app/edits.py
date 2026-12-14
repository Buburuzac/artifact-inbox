"""Source-preserving edits for text artifacts."""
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
    def __init__(self, source, section_id):
        super().__init__(convert_charrefs=False)
        self.section_id = section_id
        self.ids = []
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
        if self.section_id is not None and ("id", self.section_id) in attrs:
            self.ids.append(self._offset())

    def handle_endtag(self, tag):
        if tag in self.end:
            self.end[tag].append(self._offset())


def append(item_id, content, format, before, expected_version):
    if not content.strip():
        raise store.PushError(400, "section must not be empty")
    row, source = store.editable_version(item_id, expected_version)
    if format != row["type"]:
        raise store.PushError(415, "section format must match the artifact type")
    index = len(source)
    if before is not None:
        # Prefer an element ID over a literal with the same spelling inside an attribute.
        ids = _Anchors(source, before.removeprefix("#")).ids if format == "html" and before else []
        if ids or (format == "html" and before.startswith("#")):
            if len(ids) != 1:
                raise store.PushError(409, "HTML id must match exactly one element")
            index = ids[0]
        else:
            index = _unique(source, before)
    elif format == "html":
        anchors = _Anchors(source, None).end
        endings = anchors["body"] or anchors["html"]
        if endings:
            index = endings[-1]
    result = source[:index] + "\n\n" + content + "\n\n" + source[index:]
    return store.update_item(item_id, data=result.encode(), text_edit=True,
                             expected_version=row["version"])
