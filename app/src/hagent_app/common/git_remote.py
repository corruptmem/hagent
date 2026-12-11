"""The forms of a git remote URL, and the redaction of a secret in a text.

The agent repositories of code agents (``repos/remote.py``) and the template
repositories of machine agents (``machine/template.py``) use the same rules.
This module is shared: it imports no harness package.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# ``user@host:path`` (the scp form of an SSH URL).
_SCP = re.compile(
    r"^(?P<user>[A-Za-z0-9._-]+)@(?P<host>[A-Za-z0-9.-]+):(?P<path>[^:].*)$"
)
_HOST = re.compile(r"^[A-Za-z0-9.-]+$")
MAX_URL_CHARS = 2048
# As ``code/redaction.py`` (not imported: that package loads the runtime).
REDACTED = "[redacted]"
MIN_SECRET_CHARS = 8


class RemoteUrlError(ValueError):
    """A remote URL that the app refuses."""


def check_url(url: str, *, local: bool = False) -> str:
    """Return ``url`` when it is an allowed remote URL. Raise
    ``RemoteUrlError`` with the reason. ``local`` also allows a
    ``file:///`` URL: the test transport only."""
    if not url or len(url) > MAX_URL_CHARS:
        msg = f"the remote URL must have 1 to {MAX_URL_CHARS} characters"
        raise RemoteUrlError(msg)
    if url != url.strip() or any(c.isspace() or not c.isprintable() for c in url):
        msg = "the remote URL must not hold a space or a control character"
        raise RemoteUrlError(msg)
    if url.startswith("-"):
        msg = "the remote URL must not start with '-'"
        raise RemoteUrlError(msg)
    scp = _SCP.match(url)
    if scp is not None and "/" not in scp["user"]:
        return url
    parts = urlsplit(url)
    if local and parts.scheme == "file" and not parts.netloc and parts.path:
        return url
    if parts.scheme not in {"https", "ssh"}:
        msg = "the remote URL must be https://, ssh:// or user@host:path"
        raise RemoteUrlError(msg)
    if not parts.hostname or not _HOST.fullmatch(parts.hostname):
        msg = "the remote URL has no valid host"
        raise RemoteUrlError(msg)
    if parts.password is not None or (parts.scheme == "https" and parts.username):
        msg = (
            "the remote URL must not hold a user name, a password or a token; "
            "the secret goes in the secret store"
        )
        raise RemoteUrlError(msg)
    if parts.query or parts.fragment or parts.path in {"", "/"}:
        msg = "the remote URL must name a repository path, with no query"
        raise RemoteUrlError(msg)
    return url


def is_ssh(url: str) -> bool:
    """True for an SSH remote URL."""
    return url.startswith("ssh://") or _SCP.match(url) is not None


def redact_lines(text: str, secret: str | None) -> str:
    """``text`` with each line of ``secret`` replaced."""
    if secret is None:
        return text
    for line in (secret, *secret.splitlines()):
        part = line.strip()
        if len(part) >= MIN_SECRET_CHARS and part in text:
            text = text.replace(part, REDACTED)
    return text
