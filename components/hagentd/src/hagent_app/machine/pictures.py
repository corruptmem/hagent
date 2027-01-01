"""Which file the chat can show as a picture (TASK-315).

The first bytes name the type. Then the structure of the file must be complete, and the
size in its header must be one that a browser can hold. A browser needs 4 bytes for each
pixel, also when the file is small. This module decodes no pixel: it walks over the
parts of the file, and the number of its steps has a limit.
"""

from __future__ import annotations

import zlib

from hagent_app.outputs import images

MAX_PIXELS = 50_000_000
# A file of the largest permitted size has fewer parts than this, when a normal program
# made it.
MAX_PARTS = 200_000

type Size = tuple[int, int]


def picture_type(data: bytes) -> str | None:
    """The type of a complete picture with at most ``MAX_PIXELS``, else ``None``."""
    kind = images.content_type(data)
    if kind is None:
        return None
    try:
        size = _READERS[kind](data)
    except IndexError:
        return None
    return kind if size and 0 < size[0] * size[1] <= MAX_PIXELS else None


def _png(data: bytes) -> Size | None:
    pos, size, pixels = 8, None, False
    for _ in range(MAX_PARTS):
        length = int.from_bytes(data[pos : pos + 4], "big")
        name, end = data[pos + 4 : pos + 8], pos + 12 + length
        if end > len(data):
            return None
        check = zlib.crc32(memoryview(data)[pos + 4 : end - 4])
        if check != int.from_bytes(data[end - 4 : end], "big"):
            return None
        if name == b"IHDR":
            size = _big(data, pos + 8, 4), _big(data, pos + 12, 4)
        pixels = pixels or (name == b"IDAT" and length > 0)
        if name == b"IEND":
            return size if pixels else None
        pos = end
    return None


def _jpeg(data: bytes) -> Size | None:
    pos, size = 2, None
    for _ in range(MAX_PARTS):
        if data[pos] != 0xFF:  # noqa: PLR2004 - the start of each marker
            return None
        marker = data[pos + 1]
        if marker == 0xFF:  # noqa: PLR2004 - a fill byte
            pos += 1
            continue
        if marker == 0xDA:  # noqa: PLR2004 - the pixels. A camera can add data after them.
            return size if data.find(b"\xff\xd9", pos) > 0 else None
        if 0xC0 <= marker <= 0xCF and marker not in {0xC4, 0xC8, 0xCC}:  # noqa: PLR2004
            size = _big(data, pos + 7, 2), _big(data, pos + 5, 2)
        pos += 2 if marker == 0x01 else 2 + _big(data, pos + 2, 2)
    return None


def _gif(data: bytes) -> Size | None:
    def after_table(flags: int, pos: int) -> int:
        return pos + (3 << (1 + (flags & 7)) if flags & 0x80 else 0)

    size = _little(data, 6, 2), _little(data, 8, 2)
    pos, drawn, in_blocks, image = after_table(data[10], 13), False, False, False
    for _ in range(MAX_PARTS):
        if in_blocks:
            # Blocks of at most 255 bytes, up to an empty one.
            length = data[pos]
            drawn = drawn or (image and length > 0)
            in_blocks = length > 0
            pos += 1 + length
        elif data[pos] == 0x2C:  # noqa: PLR2004 - one image
            # It can be larger than the picture.
            right = _little(data, pos + 1, 2) + _little(data, pos + 5, 2)
            low = _little(data, pos + 3, 2) + _little(data, pos + 7, 2)
            size = max(size[0], right), max(size[1], low)
            pos = after_table(data[pos + 9], pos + 10) + 1
            in_blocks = image = True
        elif data[pos] == 0x21:  # noqa: PLR2004 - an extension
            pos += 2
            in_blocks, image = True, False
        else:
            return size if data[pos] == 0x3B and drawn else None  # noqa: PLR2004
    return None


def _webp(data: bytes) -> Size | None:
    whole = 8 + _little(data, 4, 4)
    if whole > len(data):
        return None
    pos, size, pixels = 12, (0, 0), False
    for _ in range(MAX_PARTS):
        if pos >= whole:
            return size if pixels else None
        name, length, body = data[pos : pos + 4], _little(data, pos + 4, 4), pos + 8
        if body + length > whole:
            return None
        found = (0, 0)
        if name == b"VP8X":
            found = 1 + _little(data, body + 4, 3), 1 + _little(data, body + 7, 3)
        elif name == b"VP8L" and data[body] == 0x2F:  # noqa: PLR2004 - its signature
            packed = _little(data, body + 1, 4)
            found = 1 + (packed & 0x3FFF), 1 + (packed >> 14 & 0x3FFF)
        elif name == b"VP8 " and data[body + 3 : body + 6] == b"\x9d\x01\x2a":
            found = (
                _little(data, body + 6, 2) & 0x3FFF,
                _little(data, body + 8, 2) & 0x3FFF,
            )
        elif name == b"ANMF":
            found = 1 + _little(data, body + 6, 3), 1 + _little(data, body + 9, 3)
        size = max(size[0], found[0]), max(size[1], found[1])
        pixels = pixels or (name != b"VP8X" and found != (0, 0))
        pos = body + length + length % 2
    return None


def _number(data: bytes, pos: int, count: int) -> bytes:
    if pos + count > len(data):
        msg = "the file ends too early"
        raise IndexError(msg)
    return data[pos : pos + count]


def _big(data: bytes, pos: int, count: int) -> int:
    return int.from_bytes(_number(data, pos, count), "big")


def _little(data: bytes, pos: int, count: int) -> int:
    return int.from_bytes(_number(data, pos, count), "little")


_READERS = {
    "image/png": _png,
    "image/jpeg": _jpeg,
    "image/gif": _gif,
    "image/webp": _webp,
}
