"""The tool ``attach_file`` and the history after it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic_ai import BinaryContent, ModelRetry
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.usage import RequestUsage

from agent_cli.edit import size_of
from agent_cli.files import (
    FORGOTTEN,
    IMAGE_TOKENS,
    MAX_FILE,
    attach_file,
    media_type,
)
from agent_cli.history import History
from agent_cli.tools import step_text

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100


def _ctx(*messages: ModelMessage) -> Any:
    return cast("Any", SimpleNamespace(messages=list(messages)))


def _shown(data: bytes) -> ModelRequest:
    file = BinaryContent(data=data, media_type="image/png")
    part = ToolReturnPart("attach_file", ["/a.png", file], "call-1")
    return ModelRequest(parts=[part])


async def test_an_image_and_a_pdf_reach_the_model(tmp_path: Path) -> None:
    # The content counts, not the name.
    path = tmp_path / "picture.txt"
    path.write_bytes(PNG)
    found = await attach_file(_ctx(), str(path))
    assert found == [str(path), BinaryContent(data=PNG, media_type="image/png")]
    path.write_bytes(b"%PDF-1.7 x")
    assert media_type(path.read_bytes()) == "application/pdf"
    assert media_type(b"RIFF1234WEBPVP8 ") == "image/webp"
    assert media_type(b"RIFF1234WAVEfmt ") is None
    assert step_text("attach_file", {"path": str(path)}) == "Look at picture.txt"


async def test_another_file_goes_back_to_the_model(tmp_path: Path) -> None:
    text = tmp_path / "notes.png"
    text.write_text("no image")
    with pytest.raises(ModelRetry, match="in the shell"):
        await attach_file(_ctx(), str(text))
    for wrong in (tmp_path, tmp_path / "none.png"):
        with pytest.raises(ModelRetry, match="There is no file"):
            await attach_file(_ctx(), str(wrong))
    large = tmp_path / "large.png"
    large.write_bytes(PNG + bytes(MAX_FILE))
    with pytest.raises(ModelRetry, match=r"more than 3.5 MB\. Make it smaller"):
        await attach_file(_ctx(), str(large))
    small = tmp_path / "small.png"
    small.write_bytes(PNG)
    before = [_shown(bytes(MAX_FILE - 200_000)) for _ in range(3)]
    await attach_file(_ctx(*before), str(small))
    small.write_bytes(PNG + bytes(200_000))
    with pytest.raises(ModelRetry, match="10 MB together"):
        await attach_file(_ctx(*before), str(small))


def test_the_saved_history_has_no_files(tmp_path: Path) -> None:
    """A file that stays makes each later call large."""
    history = History(tmp_path)
    messages: list[Any] = [
        ModelRequest(parts=[UserPromptPart("Look.")]),
        ModelResponse(
            parts=[ToolCallPart("attach_file", {"path": "/a.png"}, "call-1")]
        ),
        _shown(PNG),
        ModelResponse(parts=[TextPart("A cat.")]),
    ]
    messages[3] = replace(messages[3], usage=RequestUsage(input_tokens=9000))
    history.save(messages)
    saved = history.load()
    # The size counts the file, and no old usage counts it in the next call.
    assert size_of(messages) - size_of(saved) > IMAGE_TOKENS / 2
    assert not cast("ModelResponse", saved[3]).usage.input_tokens
    assert len(saved) == 4
    (part,) = saved[2].parts
    assert isinstance(part, ToolReturnPart)
    assert part.content == ["/a.png", FORGOTTEN]
    # The run itself still has the file.
    assert isinstance(cast("Any", messages[2].parts[0]).content[1], BinaryContent)
