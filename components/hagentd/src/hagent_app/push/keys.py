"""The keys and the encryption of Web Push.

- The **VAPID key** (RFC 8292) is an ECDSA key on the curve P-256. A browser
  ties its subscription to the public key, and the push service takes a notice
  only with a token of this key. The file ``KEY_FILE`` in the data folder (mode
  0600) holds the private number in base64url. The export leaves it out.
- The **token** is a JWT with ES256. Apple refuses a token that is valid for
  more than one day, and asks for a new one at most once in an hour.
- The **encryption** (RFC 8291) hides the notice from the push service. The
  library ``http-ece`` does it.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

import http_ece
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

KEY_FILE: Final = "web-push-key"
# The contact of the token. It must be a URL or a mail address. The push service
# sees it, so it names the project and nothing of this installation.
SUBJECT: Final = "https://github.com/corruptmem/hagent"
TOKEN_SECONDS: Final = 12 * 3600
TOKEN_REFRESH_SECONDS: Final = 6 * 3600
_MAX_TOKENS = 100
_NUMBER_BYTES = 32
_POINT_BYTES = 65
_AUTH_BYTES = 16


class KeyFormatError(ValueError):
    """A key of a subscription is not valid."""


def b64(data: bytes) -> str:
    """base64url with no padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(text: str) -> bytes:
    """The bytes of a base64url text. Raise ``KeyFormatError``."""
    try:
        raw = text.rstrip("=").encode("ascii")
        return base64.b64decode(raw + b"=" * (-len(raw) % 4), b"-_", validate=True)
    except (UnicodeEncodeError, binascii.Error) as err:
        msg = "not base64url"
        raise KeyFormatError(msg) from err


def check_device_keys(p256dh: str, auth: str) -> None:
    """Check the two keys of a subscription. Raise ``KeyFormatError``."""
    msg = "p256dh is not a public key on the curve P-256"
    point = unb64(p256dh)
    if len(point) != _POINT_BYTES:
        raise KeyFormatError(msg)
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except ValueError:
        raise KeyFormatError(msg) from None
    if len(unb64(auth)) != _AUTH_BYTES:
        msg = "auth must have 16 bytes"
        raise KeyFormatError(msg)


def encrypt(
    payload: bytes,
    p256dh: str,
    auth: str,
    *,
    salt: bytes | None = None,
    sender: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """The body for a push service (``aes128gcm``). Each call uses a new key
    and a new salt: only a test gives them."""
    body: bytes = http_ece.encrypt(
        payload,
        salt=salt,
        private_key=sender or ec.generate_private_key(ec.SECP256R1()),
        dh=unb64(p256dh),
        auth_secret=unb64(auth),
        version="aes128gcm",
    )
    return body


class VapidKey:
    """The VAPID key of the installation."""

    def __init__(
        self,
        private: ec.EllipticCurvePrivateKey,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._private = private
        self._clock = clock
        self.public = b64(
            private.public_key().public_bytes(
                Encoding.X962, PublicFormat.UncompressedPoint
            )
        )
        # The token of each push service, with the time of its signature.
        self._tokens: dict[str, tuple[str, float]] = {}

    @property
    def secret(self) -> str:
        """The private number, as in the file."""
        number = self._private.private_numbers().private_value
        return b64(number.to_bytes(_NUMBER_BYTES, "big"))

    def authorization(self, origin: str) -> str:
        """The value of ``Authorization`` for the push service ``origin``."""
        now = self._clock()
        token, made = self._tokens.get(origin, ("", 0.0))
        if not token or not 0 <= now - made < TOKEN_REFRESH_SECONDS:
            token = self._sign(origin, now)
            if len(self._tokens) >= _MAX_TOKENS:
                self._tokens.clear()
            self._tokens[origin] = (token, now)
        return f"vapid t={token}, k={self.public}"

    def _sign(self, origin: str, now: float) -> str:
        claims = {"aud": origin, "exp": int(now) + TOKEN_SECONDS, "sub": SUBJECT}
        signing = ".".join(
            b64(json.dumps(part, separators=(",", ":")).encode())
            for part in ({"typ": "JWT", "alg": "ES256"}, claims)
        )
        der = self._private.sign(signing.encode("ascii"), ec.ECDSA(hashes.SHA256()))
        # A JWT holds the two numbers of the signature, not the DER form.
        r, s = decode_dss_signature(der)
        raw = r.to_bytes(_NUMBER_BYTES, "big") + s.to_bytes(_NUMBER_BYTES, "big")
        return f"{signing}.{b64(raw)}"


def load_or_create_key(data_dir: Path) -> VapidKey:
    """The key of the file. Make a new one when there is none."""
    path = data_dir / KEY_FILE
    try:
        number = int.from_bytes(unb64(path.read_text(encoding="ascii").strip()), "big")
        return VapidKey(ec.derive_private_key(number, ec.SECP256R1()))
    except FileNotFoundError, ValueError:
        # No file, or a file with no key. A new key ends the old subscriptions.
        pass
    key = VapidKey(ec.generate_private_key(ec.SECP256R1()))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(key.secret)
    path.chmod(0o600)
    return key
