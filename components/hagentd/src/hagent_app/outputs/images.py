"""The bytes of the image outputs (TASK-272).

The app keeps the newest image of each output in
``output-images/<agent ID>/<key>-<sha256>`` of its data folder. The row of the output
holds the SHA-256, the type and the size. So the database, a snapshot of the link and
the write history hold no image bytes.

The row decides. ``sweep`` deletes each file that no row names: an old image, the
image of a deleted output and the rest of a write that failed.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Collection
from pathlib import Path

FOLDER = "output-images"
MAX_IMAGE_BYTES = 4 * 1024 * 1024
# For all images of one agent.
MAX_AGENT_BYTES = 32 * 1024 * 1024


def content_type(data: bytes) -> str | None:
    """The type of the image from its first bytes, or ``None``. An SVG image can hold
    a program, so it is not permitted."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def file_name(key: str, sha256: str) -> str:
    """The name of the file. A key has no ``-``."""
    return f"{key}-{sha256}"


class ImageFiles:
    """The files. Each method blocks: call it in a thread."""

    def __init__(self, data_dir: Path) -> None:
        self._root = data_dir / FOLDER

    def write(self, agent_id: str, name: str, data: bytes) -> None:
        """Write a file. Another reader sees the full file or none."""
        folder = self._root / agent_id
        folder.mkdir(parents=True, exist_ok=True)
        part = folder / f"{name}.part"
        with part.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        part.replace(folder / name)

    def read(self, agent_id: str, name: str) -> bytes | None:
        """The bytes of a file, or ``None``."""
        try:
            return (self._root / agent_id / name).read_bytes()
        except FileNotFoundError:
            return None

    def exists(self, agent_id: str, name: str) -> bool:
        """True when the file is there."""
        return (self._root / agent_id / name).is_file()

    def agents(self) -> list[str]:
        """The agents that have a folder."""
        if not self._root.is_dir():
            return []
        return [f.name for f in self._root.iterdir() if f.is_dir()]

    def sweep(self, agent_id: str, keep: Collection[str]) -> None:
        """Delete each file of the agent that is not in ``keep``."""
        folder = self._root / agent_id
        if not folder.is_dir():
            return
        if not keep:
            shutil.rmtree(folder)
            return
        for path in folder.iterdir():
            if path.name not in keep:
                path.unlink(missing_ok=True)
