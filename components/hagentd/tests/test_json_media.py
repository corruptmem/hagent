"""Image header and sizing rules shared by the channel JSON paths."""

from __future__ import annotations

import base64
import re
from time import thread_time

import pytest
from hagent_app.json_media import Media, media


def _png_header(width: int, height: int) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
    )


_WEBP = b"RIFF\x00\x00\x00\x00WEBP"


@pytest.mark.parametrize(
    ("mime", "header"),
    [
        ("image/png", _png_header(64, 33)),
        ("image/gif", b"GIF89a\x40\x00\x21\x00\x00\x00"),
        (
            "image/jpeg",
            b"\xff\xd8\xff\xe0\x00\x04zz\xff\xc2\x00\x08\x08\x00\x21\x00\x40\x01",
        ),
        (
            "image/webp",
            _WEBP + b"VP8X\x0a\x00\x00\x00\x00\x00\x00\x00\x3f\x00\x00\x20\x00\x00",
        ),
        ("image/webp", _WEBP + b"VP8L\x05\x00\x00\x00\x2f\x3f\x00\x08\x00"),
        (
            "image/webp",
            _WEBP + b"VP8 \x0a\x00\x00\x00\x00\x00\x00\x9d\x01\x2a\x40\x00\x21\x00",
        ),
    ],
    ids=["png", "gif", "jpeg", "vp8x", "vp8l", "vp8"],
)
def test_image_header_drives_the_default_patch_estimate(
    mime: str, header: bytes
) -> None:
    found = _openai_image(mime, header, "gpt-future")
    assert found == Media(len(base64.b64encode(header)), 5)


def _openai_image(mime: str, header: bytes, model: str, detail: str = "auto") -> Media:
    data = base64.b64encode(header).decode()
    part = {
        "type": "input_image",
        "image_url": f"data:{mime};base64,{data}",
        "detail": detail,
    }
    return media({"input": [{"content": [part]}]}, "openai_responses", model)


def test_image_detail_charges_the_documented_tile_or_patch_count() -> None:
    assert _openai_image("image/png", _png_header(1800, 900), "gpt-4o").tokens == 1105
    assert (
        _openai_image(
            "image/png", _png_header(2048, 2048), "gpt-6.3-astra", "high"
        ).tokens
        == 3000
    )


def test_an_unreadable_size_uses_the_model_rules_maximum() -> None:
    header = b"\xff\xd8\xff\xe0\xff\xff\x00\x00\x00\x00\x00\x00"
    assert _openai_image("image/jpeg", header, "gpt-6.3-astra", "high").tokens == 3000
    assert _openai_image("image/jpeg", header, "gpt-6.3-astra").tokens == 36000


@pytest.mark.parametrize(
    ("model", "estimated"),
    [("claude-opus-4-5-20251101", 1560), ("claude-opus-5-5", 2691)],
)
def test_claude_screenshot_uses_the_models_resolution_tier(
    model: str, estimated: int
) -> None:
    data = base64.b64encode(_png_header(1920, 1080)).decode()
    source = {"type": "base64", "media_type": "image/png", "data": data}
    part = {"type": "image", "source": source}
    body = {"messages": [{"content": [part]}]}
    assert media(body, "anthropic_messages", model) == Media(len(data), estimated)


@pytest.mark.parametrize(
    ("model", "estimated"),
    [("gpt-4.1-nano-2025-04-14", 2520), ("o4-mini", 1762), ("gpt-5-nano", 1536)],
)
def test_openai_older_patch_models_use_their_multiplier(
    model: str, estimated: int
) -> None:
    assert (
        _openai_image("image/png", _png_header(1024, 1024), model, "high").tokens
        == estimated
    )


def test_jpeg_standalone_markers_do_not_have_a_length_field() -> None:
    header = b"\xff\xd8\xff\x01\xff\xd7\xff\xc0\x00\x08\x08\x00\x21\x00\x40\x01"
    assert _openai_image("image/jpeg", header, "gpt-6.3-astra").tokens == 5


def test_large_base64_with_a_bad_end_only_decodes_its_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = "iVBORw0KGgoAAAAA"
    payload = prefix + "A" * (30_000_000 - len(prefix) - 1) + "!"
    part = {"type": "input_image", "image_url": f"data:image/png;base64,{payload}"}
    body = {"input": [{"content": [part]}]}
    decode = base64.b64decode
    lengths = []

    def counted(value: str) -> bytes:
        lengths.append(len(value))
        return decode(value)

    monkeypatch.setattr(base64, "b64decode", counted)
    # Compare with one native scan of the same invalid payload.
    start = thread_time()
    assert re.fullmatch(r"[A-Za-z0-9+/]++={0,2}", payload) is None
    reference = thread_time() - start
    start = thread_time()
    assert media(body, "openai_responses", "gpt-6.3-astra") == Media()
    assert thread_time() - start < min(1.0, 3 * reference)
    assert lengths == [16]
