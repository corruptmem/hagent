"""Read the page count of a plain PDF for the relay estimate."""

from __future__ import annotations

import re
from binascii import a2b_base64

# Accept one classic cross-reference table, with one section and active
# objects in generation zero. Difficult files keep the base64 estimate.
_MAX_TABLE_BYTES = 128 * 1024
_MAX_METADATA_BYTES = 16 * 1024
_END = re.compile(rb"startxref\s+(\d{1,9})\s+%%EOF[ \t\r\n]*\Z")
_HEADER = re.compile(rb"%PDF-[12]\.\d\r?\n(?:%[^\r\n]*+\r?\n)*+[\r\n\t ]*+")
_XREF = re.compile(rb"xref[ \t]*\r?\n0[ \t]+(\d{1,5})[ \t]*\r?\n")
_ENTRY = re.compile(rb"(\d{10}) 00000 n[ \t]*")
_TRAILER = re.compile(rb"trailer\s*(<<[^<>]*>>)\s*")
_OBJECT = re.compile(rb"(\d{1,5})\s+0\s+obj\s+")
_END_OBJECT = re.compile(rb"endobj\s*+")
_STREAM = re.compile(rb">>[ \t\r\n]*stream[ \t]*(?:\r\n|\n)")
_END_STREAM = re.compile(rb"[\r\n]*+endstream\s++endobj\s*+")
_LENGTH = re.compile(rb"/Length\s+(\d{1,9})(?=\s*(?:/|>))")
_COMPLEX = re.compile(
    rb"/(?:ObjStm|XRef|XRefStm|Encrypt|Prev)\b|"
    rb"/[^\s()<>{}\[\]/%#]*+#|\x00|\b(?:endobj|endstream|obj)\b"
)
_MARKERS = (
    re.compile(rb"/Type\s*/Catalog\b"),
    re.compile(rb"/Type\s*/Pages\b"),
    re.compile(rb"/Type\s*/Page\b"),
)
_ROOT = re.compile(rb"/Root\s+(\d{1,5})\s+0\s+R\b")
_PAGES = re.compile(rb"/Pages\s+(\d{1,5})\s+0\s+R\b")
_COUNT = re.compile(rb"/Count\s+([1-9]\d{0,4})(?=\s*(?:/|>))")
_KIDS = re.compile(rb"/Kids\s*\[([^\[\]]*)\]")
_REF = re.compile(rb"(\d{1,5})\s+0\s+R\b")
_FLAT_DICT = re.compile(rb"<<[^<>()%]*>>")


def _single_field(data: bytes, name: bytes) -> bool:
    return len(re.findall(rb"/" + name + rb"(?=[\s/<>()\[\]%]|$)", data)) == 1


def _number(data: bytes, name: bytes, pattern: re.Pattern[bytes]) -> int | None:
    matches = pattern.findall(data)
    return int(matches[0]) if len(matches) == 1 and _single_field(data, name) else None


def _metadata(data: bytes, number: int, start: int, end: int) -> bytes | None:
    header = _OBJECT.match(data, start, min(end, start + _MAX_METADATA_BYTES))
    if not header or int(header[1]) != number:
        return None
    start = header.end()
    ceiling = min(end, start + _MAX_METADATA_BYTES)
    stream = _STREAM.search(data, start, ceiling)
    if stream:
        metadata = data[start : stream.start() + 2]
        length = _number(metadata, b"Length", _LENGTH)
        if length is None or not _END_STREAM.fullmatch(
            data, stream.end() + length, end
        ):
            return None
    else:
        if ceiling < end:
            return None
        last = data.rfind(b"endobj", start, end)
        if last < start or not _END_OBJECT.fullmatch(data, last, end):
            return None
        metadata = data[start:last].rstrip()
    return None if _COMPLEX.search(metadata) else metadata


def _plain_pages(  # noqa: PLR0911 - any unrecognized table form uses the byte estimate
    data: bytes, table_at: int, trailer_at: int
) -> int | None:
    table = data[table_at:trailer_at]
    header = _XREF.match(table)
    if not header:
        return None
    entries, sep, trailer = table[header.end() :].partition(b"trailer")
    lines = entries.splitlines()
    if not sep or len(lines) != int(header[1]) or not lines:
        return None
    if lines[0].rstrip() != b"0000000000 65535 f":
        return None
    trailer_match = _TRAILER.fullmatch(sep + trailer)
    if (
        not trailer_match
        or _COMPLEX.search(trailer_match[1])
        or not _FLAT_DICT.fullmatch(trailer_match[1])
    ):
        return None
    root = _number(trailer_match[1], b"Root", _ROOT)
    objects = []
    for number, line in enumerate(lines[1:], 1):
        entry = _ENTRY.fullmatch(line)
        if not entry:
            return None
        objects.append((int(entry[1]), number))
    objects.sort()
    if not objects or objects[0][0] > _MAX_METADATA_BYTES:
        return None
    if not _HEADER.fullmatch(data, 0, objects[0][0]):
        return None
    return _page_tree(data, objects, table_at, root)


def _page_tree(  # noqa: PLR0911 - reject uncertain page counts
    data: bytes, objects: list[tuple[int, int]], table_at: int, root: int | None
) -> int | None:
    catalogs: dict[int, bytes] = {}
    trees: dict[int, bytes] = {}
    pages: dict[int, bytes] = {}
    groups = (catalogs, trees, pages)
    ends = [start for start, _ in objects[1:]] + [table_at]
    for (start, number), end in zip(objects, ends, strict=True):
        if not start < end <= table_at:
            return None
        metadata = _metadata(data, number, start, end)
        if metadata is None:
            return None
        for pattern, group in zip(_MARKERS, groups, strict=True):
            if pattern.search(metadata):
                group[number] = metadata
    if len(catalogs) != 1 or root not in catalogs or len(trees) != 1:
        return None
    catalog = catalogs[root]
    tree = trees.get(_number(catalog, b"Pages", _PAGES) or 0)
    if not tree or not all(
        _FLAT_DICT.fullmatch(item) and _single_field(item, b"Type")
        for item in (catalog, tree)
    ):
        return None
    kids = _KIDS.findall(tree)
    if (
        len(kids) != 1
        or not _single_field(tree, b"Kids")
        or _REF.sub(b"", kids[0]).strip()
    ):
        return None
    children = [int(number) for number in _REF.findall(kids[0])]
    count = _number(tree, b"Count", _COUNT)
    if count == len(children) == len(pages) and set(children) == pages.keys():
        return count
    return None


def pdf_pages(encoded: str, start: int) -> int | None:
    """Read a flat page tree named by the trailer of a plain PDF.

    The caller has validated the base64 and the PDF signature. Stream
    contents stay opaque. Complex layouts keep the legacy estimate.
    """
    data = a2b_base64(encoded[start:])
    end = _END.search(data, max(0, len(data) - 128))
    if not end or data.count(b"%%EOF") != 1 or data.count(b"startxref") != 1:
        return None
    table_at = int(end[1])
    if not 0 < end.start() - table_at <= _MAX_TABLE_BYTES:
        return None
    return _plain_pages(data, table_at, end.start())
