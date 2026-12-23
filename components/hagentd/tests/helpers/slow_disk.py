"""The slow file system fake (TASK-220).

It patches the file calls of the code under test, for the paths below one
root. Each patched call is recorded. A call on the event loop thread is
recorded in ``on_loop``; a call in a worker thread sleeps
``SLOW_SECONDS``. So a file call that runs on the loop shows in
``on_loop``, and a slow disk costs the loop no time.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

# The sleep of each slow file call in a worker thread.
SLOW_SECONDS = 0.02
# The patched methods of ``Path``.
PATH_CALLS = (
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
    "replace",
    "chmod",
    "mkdir",
    "unlink",
    "exists",
    "is_dir",
    "is_file",
    "stat",
    "iterdir",
    "glob",
    "open",
)


def on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class SlowDisk:
    """The slow file system fake: it records each file call that ran on the
    loop."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.on_loop: list[str] = []
        self.calls: list[str] = []

    def wrap(self, name: str, call: Callable[..., Any]) -> Callable[..., Any]:
        def slow(*args: Any, **kwargs: Any) -> Any:
            if self._ours(args):
                self.calls.append(name)
                if on_loop():
                    self.on_loop.append(name)
                else:
                    time.sleep(SLOW_SECONDS)
            return call(*args, **kwargs)

        return slow

    def _ours(self, args: tuple[Any, ...]) -> bool:
        if not args:
            return True
        try:
            return Path(args[0]).resolve().is_relative_to(self.root)
        except TypeError:
            return True


@contextlib.contextmanager
def slow_disk(root: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowDisk]:
    """Patch the file calls below ``root`` for the ``with`` block. The
    patches are undone at the end of the block. Patches that the test set
    outside the block stay."""
    disk = SlowDisk(root)
    with monkeypatch.context() as patch:
        for name in PATH_CALLS:
            patch.setattr(Path, name, disk.wrap(name, getattr(Path, name)))
        patch.setattr(shutil, "rmtree", disk.wrap("rmtree", shutil.rmtree))
        patch.setattr(tempfile, "mkdtemp", disk.wrap("mkdtemp", tempfile.mkdtemp))
        yield disk
