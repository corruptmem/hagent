"""Files of the working tree (design-code-first 9.6)."""

import os
import tempfile
from pathlib import Path


def write_atomic(path: str | os.PathLike[str], data: str | bytes) -> None:
    """Write ``data`` to ``path`` atomically.

    The function writes a temporary file in the same folder, then renames
    it over ``path``. A reader sees the old file or the new file, never a
    part of the new file.
    """
    target = Path(path)
    raw = data.encode() if isinstance(data, str) else data
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        Path(name).replace(target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
