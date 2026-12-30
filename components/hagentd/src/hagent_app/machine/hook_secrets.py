"""The secret of a webhook port (design-machine section 8, TASK-293.17).

The operator can give a webhook port a secret. A call then needs it, in one of two ways:

- ``header``: a header holds the secret. ``Bearer <secret>`` is right too.
- ``hmac``: a header holds the HMAC-SHA256 of the body, with the secret as the key: in
  hex, in hex after ``sha256=``, or in base64.

The app makes the secret and shows it one time. For ``header``, the database holds only
its hash. For ``hmac``, the check needs the secret itself, so the database holds it. No
answer of the API, no log and no request to the machine has it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from multidict import CIMultiDict, CIMultiDictProxy

from hagent_app.machine.port_proxy import reaches_port

HEADER: Final = "header"
HMAC: Final = "hmac"
WAYS: Final = (HEADER, HMAC)
_NAME = re.compile(r"[A-Za-z0-9-]{1,64}")
# The app or its HTTP library reads these headers itself.
_USED = frozenset(
    {
        "accept",
        "accept-encoding",
        "content-encoding",
        "content-length",
        "content-type",
        "origin",
        "sec-fetch-mode",
        "user-agent",
    }
)


class SecretError(Exception):
    """A wrong way or header name."""


@dataclass(frozen=True, slots=True)
class HookSecret:
    """How a call shows the secret. ``key`` is never in a text of this object."""

    way: str
    header: str
    key: str = field(repr=False)

    def to_json(self) -> dict[str, str]:
        return {"way": self.way, "header": self.header}


def make(body: Any) -> tuple[HookSecret, str]:
    """A new secret for ``{"way", "header"}``, and its text. Raise ``SecretError``."""
    if not isinstance(body, Mapping) or set(body) != {"way", "header"}:
        msg = "secret must be null or an object with way and header"
        raise SecretError(msg)
    way, header = body["way"], body["header"]
    if way not in WAYS:
        msg = f"the way of the secret is one of {', '.join(map(repr, WAYS))}"
        raise SecretError(msg)
    if not isinstance(header, str) or not _NAME.fullmatch(header):
        msg = "the header name has 1 to 64 letters, digits and hyphens"
        raise SecretError(msg)
    if header.lower() in _USED or not reaches_port(header):
        msg = f"the header {header} has another use; choose another name"
        raise SecretError(msg)
    text = secrets.token_hex(32)
    return HookSecret(way, header, _hash(text) if way == HEADER else text), text


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def sent(
    secret: HookSecret, headers: CIMultiDict[str] | CIMultiDictProxy[str]
) -> str | None:
    """The value of the header. ``None`` when it is not there exactly one time."""
    found = headers.getall(secret.header, [])
    return found[0].strip() if len(found) == 1 and found[0].strip() else None


def _digest(value: str) -> bytes | None:
    """The 32 bytes of a signature in one of its forms."""
    text = value.removeprefix("sha256=")
    try:
        found = (
            bytes.fromhex(text)
            if len(text) == 64  # noqa: PLR2004 - the hex form
            else base64.b64decode(text, validate=True)
        )
    except ValueError, binascii.Error:
        return None
    return found if len(found) == hashlib.sha256().digest_size else None


def may_sign(value: str) -> bool:
    """``value`` has the form of a signature. Only then does the app read the body."""
    return _digest(value) is not None


def right_value(secret: HookSecret, value: str) -> bool:
    """``value`` is the secret of the way ``header``."""
    scheme, _, rest = value.partition(" ")
    text = rest.strip() if scheme.lower() == "bearer" else value
    return hmac.compare_digest(_hash(text), secret.key)


def right_signature(secret: HookSecret, value: str, body: bytes) -> bool:
    """``value`` is the signature of ``body`` for the way ``hmac``."""
    found = _digest(value)
    wanted = hmac.digest(secret.key.encode(), body, "sha256")
    return found is not None and hmac.compare_digest(found, wanted)
