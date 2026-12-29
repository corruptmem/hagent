"""Media in the request JSON. Used by the app and the JSON worker."""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator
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

# Claude Images and vision, accessed 2026-12-29:
# https://platform.claude.com/docs/en/build-with-claude/vision
# The high-resolution tier sets the ceiling for both tiers.
_CLAUDE_IMAGE_TOKENS = 4784

# OpenAI Images and vision, accessed 2026-12-29:
# https://developers.openai.com/api/docs/guides/images-vision
# Patch budgets by detail (low, high, original, auto), times the multiplier.
# A 512-pixel square needs at most 256 patches. Original costs at most
# 30,000 patches on models that reject images above that limit.
_PATCHES = {
    "gpt-6-astra": (256, 2500, 30000, 30000),
    "gpt-5.6-sol": (256, 2500, 30000, 30000),
    "gpt-5.6-terra": (256, 2500, 30000, 30000),
    "gpt-5.6-luna": (256, 2500, 30000, 30000),
    "gpt-5.5": (256, 2500, 10000, 10000),
    "gpt-5.4": (6144, 2500, 10000, 2500),
    "gpt-5.4-mini": (6144, 2500, 10000, 2500),
    "gpt-5.4-nano": (6144, 2500, 10000, 2500),
    "gpt-5.2": (6144, 6144, 6144, 6144),
}
_TILES = {
    "gpt-5.1": (70, 140),
    "gpt-5": (70, 140),
    "gpt-4.1": (85, 170),
    "gpt-4o": (85, 170),
    "gpt-4o-mini": (2833, 5667),
    "o1": (75, 150),
    "o1-pro": (75, 150),
    "o3": (75, 150),
}


class Media(NamedTuple):
    chars: int = 0
    image_tokens: int = 0
    needs_context: bool = False


def _image_limit(model: str, detail: Any) -> int | None:
    model = _SNAPSHOT.sub("", model)
    if model in _TILES:
        base, tile = _TILES[model]
        # At most 2048 by 768 px after resizing: eight 512 px tiles.
        return base if detail == "low" else base + 8 * tile
    patches = _PATCHES.get(model)
    if patches is None:
        return None
    low, high, original, auto = patches
    detail = "auto" if detail is None else detail
    counts = {"low": low, "high": high, "original": original, "auto": auto}
    count = (
        counts.get(detail, max(patches)) if isinstance(detail, str) else max(patches)
    )
    # Round up and allow for the documented one-token billing rounding.
    return (count * 6 + 4) // 5 + 1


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


def _image_url_chars(value: Any) -> int:
    if isinstance(value, str):
        for mime, headers in _IMAGE_HEADERS.items():
            prefix = f"data:{mime};base64,"
            if value.startswith(prefix):
                return _payload_chars(value, len(prefix), headers)
    return 0


def _anthropic(part: dict[str, Any], kind: Any) -> Media:
    source = part.get("source")
    if not isinstance(source, dict) or source.get("type") != "base64":
        return Media()
    value, mime = source.get("data"), source.get("media_type")
    if kind == "document" and mime == "application/pdf":
        chars = _payload_chars(value, 0, (b"%PDF-",))
        return Media(chars, needs_context=bool(chars))
    if kind == "image" and isinstance(mime, str) and mime in _IMAGE_HEADERS:
        chars = _payload_chars(value, 0, _IMAGE_HEADERS[mime])
        return Media(chars, _CLAUDE_IMAGE_TOKENS if chars else 0)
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
        chars = _payload_chars(value, pos, (b"%PDF-",))
        return Media(chars, needs_context=bool(chars))
    if kind == "input_image" and (chars := _image_url_chars(url)):
        limit = _image_limit(model, part.get("detail"))
        return Media(chars, limit or 0, needs_context=limit is None)
    return Media()


def media(body: dict[str, Any], family: Family | None, model: str) -> Media:
    """Size of recognized inline media and its input token bound.

    OpenAI File inputs and Claude PDF support (accessed 2026-12-29) count
    extracted text and rendered pages. Claude's typical text per page is
    not a maximum, and a compressed file can expand far beyond its byte
    count. The relay reserves the full context window for these PDFs.
    https://developers.openai.com/api/docs/guides/file-inputs
    https://platform.claude.com/docs/en/build-with-claude/pdf-support
    """
    if family is None:
        return Media()
    chars = tokens = 0
    needs_context = False
    for part in _parts(body, family):
        kind = part.get("type")
        found = (
            _anthropic(part, kind)
            if family == "anthropic_messages"
            else _openai(part, family, model, kind)
        )
        chars += found.chars
        tokens += found.image_tokens
        needs_context |= found.needs_context
    return Media(chars, tokens, needs_context)
