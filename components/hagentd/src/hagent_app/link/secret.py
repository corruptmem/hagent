"""The shared secret of the integration link (design section 6).

The app creates the secret on the first start and keeps it in the data
directory. Only the owner can read the file (mode 0600). The integration
receives the secret through the config flow: the operator copies it from
``GET api/integration``. ``POST api/integration/secret`` makes a new one.
"""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path

SECRET_FILE = "link_secret"  # noqa: S105 - a file name, not a secret
# 32 random bytes give a 43-character URL-safe text.
SECRET_BYTES = 32
MIN_SECRET_CHARS = 32


def load_or_create_secret(data_dir: Path) -> str:
    """Return the link secret. Create it if the file does not exist."""
    path = data_dir / SECRET_FILE
    try:
        value = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        value = ""
    if len(value) >= MIN_SECRET_CHARS:
        return value
    return create_secret(data_dir)


def create_secret(data_dir: Path) -> str:
    """Write a new link secret and return it. The file holds the old or the new
    secret at each moment, never a part of one. Raise ``OSError``."""
    path = data_dir / SECRET_FILE
    value = secrets.token_urlsafe(SECRET_BYTES)
    part = data_dir / f"{SECRET_FILE}.part"
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(fd, 0o600)
            handle.write(value)
            handle.flush()
            os.fsync(fd)
        part.replace(path)
    except OSError:
        part.unlink(missing_ok=True)
        raise
    return value


def secret_matches(expected: str, header: str | None) -> bool:
    """True if ``header`` is ``Bearer <expected>``. The compare takes constant time."""
    if not header or not expected:
        return False
    scheme, _, given = header.partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(given.strip().encode(), expected.encode())
