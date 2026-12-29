"""Media in the request JSON. Used by the app and the JSON worker."""

from __future__ import annotations

import base64
import re
from bisect import bisect_right
from collections.abc import Iterator
from math import ceil, floor, sqrt
from typing import Any, Literal, NamedTuple

type Family = Literal["openai_chat", "openai_responses", "anthropic_messages"]

_BASE64 = re.compile(r"[A-Za-z0-9+/]+={0,2}")
_HEADER_CHARS = 16
_SNAPSHOT = re.compile(r"-[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_IMAGE_HEADERS = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
}
_PDF_URL = "data:application/pdf;base64,"

CHARS_PER_TOKEN = 3
# Decode only bounded slices. These lengths are multiples of four base64 chars.
_SCAN_CHARS = 64 * 1024
_IMAGE_SIZE_CHARS = 40
_PDF_OBJECT = re.compile(
    rb"(?:^|[\r\n])[ \t]*(\d{1,10})\s+(\d{1,5})\s+obj\s*<<([^<>]{0,8192})>>"
)
_CATALOG = re.compile(rb"/Type\s*/Catalog\b")
_PAGE_TREE = re.compile(rb"/Type\s*/Pages\b")
_PAGE_ROOT = re.compile(rb"/Pages\s+(\d{1,10})\s+(\d{1,5})\s+R\b")
_PAGE_COUNT = re.compile(rb"/Count\s+([1-9]\d{0,5})(?=\s*(?:/|$))")

# Claude PDF support and OpenAI File inputs, accessed 2026-12-29:
# https://platform.claude.com/docs/en/build-with-claude/pdf-support
# https://developers.openai.com/api/docs/guides/file-inputs
# Claude documents up to 3,000 typical text tokens and a ceiling of 1,568
# visual tokens per page. OpenAI documents both components but gives no
# per-page count, so use the same estimate for OpenAI-shaped requests.
_PDF_PAGE_TOKENS = 3000 + 1568

# OpenAI Images and vision, accessed 2026-12-29:
# https://developers.openai.com/api/docs/guides/images-vision
# The latest documented family is also the default for unlisted models.
# Each entry gives (long edge, patch budget) by image detail.
_LATEST_PATCHES = ((512, 256), (65535, 2500), (65535, 30000), (65535, 30000))
_GPT_55_PATCHES = ((512, 256), (2048, 2500), (6000, 10000), (6000, 10000))
_GPT_54_PATCHES = ((2048, 6144), (2048, 2500), (6000, 10000), (2048, 2500))
_TILE_COSTS = {
    "gpt-5.1": (70, 140),
    "gpt-5": (70, 140),
    "gpt-4.1": (85, 170),
    "gpt-4o": (85, 170),
    "gpt-4o-mini": (2833, 5667),
    "o1": (75, 150),
    "o1-pro": (75, 150),
    "o3": (75, 150),
}
_DETAILS = ("low", "high", "original", "auto")
_CLAUDE_STANDARD = re.compile(
    r"claude-(?:[23](?:[.-]|$)|(?:opus|sonnet|haiku)-4"
    r"(?:[.-][0-6])?(?:-\d{8})?$)"
)


class Media(NamedTuple):
    chars: int = 0
    tokens: int = 0


type Size = tuple[int, int]


def _fit(size: Size, edge: int) -> Size:
    width, height = size
    longest = max(size)
    if longest <= edge:
        return size
    return max(1, width * edge // longest), max(1, height * edge // longest)


def _openai_patches(size: Size | None, edge: int, limit: int) -> int:
    if size is None:
        return limit
    patch = 32
    width, height = _fit(size, edge)
    count = ceil(width / patch) * ceil(height / patch)
    if count <= limit:
        return count
    # Snap the scale to whole patches as in OpenAI's resizing rule.
    scale = sqrt(patch * patch * limit / (width * height))
    across, down = width * scale / patch, height * scale / patch
    scale *= min(max(1, floor(across)) / across, max(1, floor(down)) / down)
    width = max(1, floor(width * scale))
    height = max(1, floor(height * scale))
    return min(limit, ceil(width / patch) * ceil(height / patch))


def _claude_image_tokens(model: str, size: Size | None) -> int:
    # Claude Images and vision, accessed 2026-12-29:
    # https://platform.claude.com/docs/en/build-with-claude/vision
    # A visual token covers 28 x 28 px. Unlisted models use the latest tier.
    edge, limit = (1568, 1568) if _CLAUDE_STANDARD.match(model) else (2576, 4784)
    if size is None:
        return limit
    long, short = max(size), min(size)

    def tokens_at(length: int) -> int:
        resized_short = max(1, round(length * short / long))
        return ceil(length / 28) * ceil(resized_short / 28)

    # Find the largest aspect-preserving size that fits both caps.
    # https://platform.claude.com/docs/en/build-with-claude/vision-coordinates
    candidates = range(1, min(edge, long) + 1)
    return tokens_at(bisect_right(candidates, limit, key=tokens_at))


def _tile_tokens(size: Size | None, detail: Any, base: int, tile: int) -> int:
    if detail == "low":
        return base
    if size is None:
        return base + 8 * tile
    width, height = _fit(size, 2048)
    shortest = min(width, height)
    short_edge = 768
    if shortest > short_edge:
        width, height = width * short_edge // shortest, height * short_edge // shortest
    return base + ceil(width / 512) * ceil(height / 512) * tile


def _patch_rule(model: str) -> tuple[tuple[tuple[int, int], ...], int]:
    if model.startswith("gpt-5.6"):
        return ((512, 256), (2048, 2500), (65535, 30000), (65535, 30000)), 120
    if model.startswith("gpt-5.5"):
        return _GPT_55_PATCHES, 120
    if model.startswith("gpt-5.4"):
        return _GPT_54_PATCHES, 120
    if model.startswith("gpt-5.2"):
        return ((2048, 6144),) * 4, 120
    if model == "gpt-4.1-mini":
        return ((2048, 6144),) * 4, 162
    return _LATEST_PATCHES, 120


def _image_tokens(family: Family, model: str, detail: Any, size: Size | None) -> int:
    model = _SNAPSHOT.sub("", model.rsplit("/", 1)[-1])
    if family == "anthropic_messages" or model.startswith("claude-"):
        return _claude_image_tokens(model, size)
    if costs := _TILE_COSTS.get(model):
        return _tile_tokens(size, detail, *costs)
    rules, multiplier = _patch_rule(model)
    detail = detail if detail in _DETAILS else "auto"
    edge, limit = rules[_DETAILS.index(detail)]
    return ceil(_openai_patches(size, edge, limit) * multiplier / 100)


def _objects(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))


def _parts(body: dict[str, Any], family: Family) -> Iterator[dict[str, Any]]:
    # Visit API content only. Tool inputs, schemas, and metadata can contain
    # arbitrary JSON that happens to use the same names as media fields.
    key = "input" if family == "openai_responses" else "messages"
    for message in _objects(body.get(key)):
        if family == "openai_responses":
            kind = message.get("type", "message")
            if kind == "function_call_output":
                yield from _objects(message.get("output"))
            elif kind == "message":
                yield from _objects(message.get("content"))
            continue
        yield from _objects(message.get("content"))
        if family == "anthropic_messages":
            for part in _objects(message.get("content")):
                if part.get("type") == "tool_result":
                    yield from _objects(part.get("content"))


def _payload_chars(value: Any, pos: int, headers: tuple[bytes, ...]) -> int:
    # Base64 is ASCII as written in JSON. Check the alphabet and a short
    # decoded header without copying or decoding the whole attachment.
    if not isinstance(value, str):
        return 0
    size = len(value) - pos
    if size < _HEADER_CHARS or size % 4:
        return 0
    prefix = value[pos : pos + _HEADER_CHARS]
    if not _BASE64.fullmatch(prefix):
        return 0
    header = base64.b64decode(prefix)
    if not header.startswith(headers):
        return 0
    if headers == (b"RIFF",) and header[8:12] != b"WEBP":
        return 0
    return size if _BASE64.fullmatch(value, pos) else 0


def _jpeg_size(data: bytes) -> Size | None:
    pos = 2
    marker_prefix, length_bytes, frame_bytes = 0xFF, 2, 8
    while pos + 4 <= len(data) and data[pos] == marker_prefix:
        while pos < len(data) and data[pos] == marker_prefix:
            pos += 1
        if pos + 3 > len(data):
            break
        marker = data[pos]
        length = int.from_bytes(data[pos + 1 : pos + 3], "big")
        # C0-CF are frame markers apart from the Huffman table, JPEG
        # extension and arithmetic conditioning markers.
        if marker in range(0xC0, 0xD0) and marker not in {0xC4, 0xC8, 0xCC}:
            if length >= frame_bytes and pos + frame_bytes <= len(data):
                return (
                    int.from_bytes(data[pos + 6 : pos + 8], "big"),
                    int.from_bytes(data[pos + 4 : pos + 6], "big"),
                )
            break
        if marker in {0xD9, 0xDA} or length < length_bytes:
            break
        pos += 1 + length
    return None


def _webp_size(data: bytes) -> Size | None:  # Fixed WebP header offsets below.
    chunk = data[12:16]
    full_header, lossless_header, lossless_signature = 30, 25, 0x2F
    if len(data) >= full_header and chunk == b"VP8X":
        return (
            1 + int.from_bytes(data[24:27], "little"),
            1 + int.from_bytes(data[27:30], "little"),
        )
    if (
        len(data) >= lossless_header
        and chunk == b"VP8L"
        and data[20] == lossless_signature
    ):
        packed = int.from_bytes(data[21:25], "little")
        return 1 + (packed & 0x3FFF), 1 + ((packed >> 14) & 0x3FFF)
    if len(data) >= full_header and chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
        return (
            int.from_bytes(data[26:28], "little") & 0x3FFF,
            int.from_bytes(data[28:30], "little") & 0x3FFF,
        )
    return None


def _image_size(value: str, pos: int, mime: str) -> Size | None:
    limit = _SCAN_CHARS if mime == "image/jpeg" else _IMAGE_SIZE_CHARS
    data = base64.b64decode(value[pos : pos + limit])
    size = None
    png_header, gif_header = 24, 10
    if mime == "image/jpeg":
        size = _jpeg_size(data)
    elif mime == "image/webp":
        size = _webp_size(data)
    elif mime == "image/png" and len(data) >= png_header and data[12:16] == b"IHDR":
        size = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    elif mime == "image/gif" and len(data) >= gif_header:
        size = int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    return size if size and min(size) > 0 else None


def _pdf_pages(value: str, pos: int) -> int | None:
    if len(value) - pos <= 2 * _SCAN_CHARS:
        samples = [base64.b64decode(value[pos:])]
    else:
        samples = [
            base64.b64decode(value[pos : pos + _SCAN_CHARS]),
            base64.b64decode(value[-_SCAN_CHARS:]),
        ]
    # Read a plain Catalog and its root Pages dictionary. Compressed objects,
    # incremental revisions and roots outside the scan fall back to byte size.
    if any(b"/Prev" in sample for sample in samples):
        return None
    objects = [
        match.groups() for sample in samples for match in _PDF_OBJECT.finditer(sample)
    ]
    catalogs = [body for _, _, body in objects if _CATALOG.search(body)]
    if len(catalogs) != 1 or not (root := _PAGE_ROOT.search(catalogs[0])):
        return None
    roots = [body for number, gen, body in objects if (number, gen) == root.groups()]
    if len(roots) != 1 or not _PAGE_TREE.search(roots[0]):
        return None
    counts = _PAGE_COUNT.findall(roots[0])
    return int(counts[0]) if len(counts) == 1 else None


def _pdf(value: Any, pos: int) -> Media:
    chars = _payload_chars(value, pos, (b"%PDF-",))
    if chars and (pages := _pdf_pages(value, pos)):
        tokens = pages * _PDF_PAGE_TOKENS
        if tokens < chars // CHARS_PER_TOKEN:
            return Media(chars, tokens)
    return Media()


def _image(  # noqa: PLR0913 - inline image and model sizing parameters
    value: Any, pos: int, mime: str, family: Family, model: str, *, detail: Any = None
) -> Media:
    chars = _payload_chars(value, pos, _IMAGE_HEADERS[mime])
    if not chars:
        return Media()
    size = _image_size(value, pos, mime)
    return Media(chars, _image_tokens(family, model, detail, size))


def _anthropic(part: dict[str, Any], model: str, kind: Any) -> Media:
    source = part.get("source")
    if not isinstance(source, dict) or source.get("type") != "base64":
        return Media()
    value, mime = source.get("data"), source.get("media_type")
    if kind == "document" and mime == "application/pdf":
        return _pdf(value, 0)
    if kind == "image" and isinstance(mime, str) and mime in _IMAGE_HEADERS:
        return _image(value, 0, mime, "anthropic_messages", model)
    return Media()


def _openai(part: dict[str, Any], family: Family, model: str, kind: Any) -> Media:
    url = part.get("image_url")
    if family == "openai_chat":
        if kind == "file" and isinstance(file := part.get("file"), dict):
            part, kind = file, "input_file"
        elif kind == "image_url" and isinstance(url, dict):
            part, url, kind = url, url.get("url"), "input_image"
        else:
            return Media()
    if kind == "input_file":
        value = part.get("file_data")
        pos = (
            len(_PDF_URL)
            if isinstance(value, str) and value.startswith(_PDF_URL)
            else 0
        )
        return _pdf(value, pos)
    if kind == "input_image" and isinstance(url, str):
        for mime in _IMAGE_HEADERS:
            prefix = f"data:{mime};base64,"
            if url.startswith(prefix):
                return _image(
                    url, len(prefix), mime, family, model, detail=part.get("detail")
                )
    return Media()


def media(body: dict[str, Any], family: Family | None, model: str) -> Media:
    """The encoded character count to replace with an estimated token count."""
    if family is None:
        return Media()
    chars = tokens = 0
    for part in _parts(body, family):
        kind = part.get("type")
        found = (
            _anthropic(part, model, kind)
            if family == "anthropic_messages"
            else _openai(part, family, model, kind)
        )
        chars += found.chars
        tokens += found.tokens
    return Media(chars, tokens)
