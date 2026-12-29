"""Image header and sizing rules shared by the channel JSON paths."""

from __future__ import annotations

import base64
from time import perf_counter

import pytest
from hagent_app.json_media import Media, media
from helpers.pdf import plain_pdf, stream_object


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


@pytest.mark.parametrize(
    ("catalog", "trailer", "stream_type", "update", "expected"),
    [
        (b"", b"", b"", b"", 4568),
        (b" /#50ageMode /UseNone", b"", b"", b"", 0),
        (b"", b"/Encrypt 2 0 R", b"", b"", 0),
        (b"", b"/Prev 10", b"", b"", 0),
        (b"", b"", b"/Type /ObjStm", b"", 0),
        (b"", b"", b"", b"startxref\n12\n%%EOF\n", 0),
        (b"", b"/Root 3 0 R", b"", b"", 0),
    ],
    ids=[
        "plain",
        "escaped-name",
        "encrypted",
        "prev",
        "object-stream",
        "incremental",
        "duplicate-root",
    ],
)
def test_only_a_plain_pdf_gets_the_page_estimate(
    catalog: bytes, trailer: bytes, stream_type: bytes, update: bytes, expected: int
) -> None:
    pdf = plain_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R" + catalog + b" >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>",
            stream_object(b"q Q\n" * 5000, stream_type),
        ],
        trailer,
    )
    data = base64.b64encode(pdf + update).decode()
    part = {"type": "input_file", "file_data": data}
    assert media(
        {"input": [{"content": [part]}]}, "openai_responses", "gpt-6.3-astra"
    ) == (Media(len(data), expected) if expected else Media())


def test_large_base64_with_a_bad_end_is_rejected_quickly() -> None:
    prefix = "iVBORw0KGgoAAAAA"
    payload = prefix + "A" * (30_000_000 - len(prefix) - 1) + "!"
    part = {"type": "input_image", "image_url": f"data:image/png;base64,{payload}"}
    body = {"input": [{"content": [part]}]}
    start = perf_counter()
    assert media(body, "openai_responses", "gpt-6.3-astra") == Media()
    elapsed = perf_counter() - start
    assert elapsed < 1.0
