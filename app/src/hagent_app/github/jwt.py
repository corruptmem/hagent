"""The JSON Web Token (JWT) of the GitHub App.

A JWT is a signed JSON text. GitHub takes it as the proof that a request
comes from the App ("Generating a JSON Web Token (JWT) for a GitHub App",
docs.github.com). The app signs it with the private key of the App:

- Algorithm RS256: RSA with PKCS #1 v1.5 padding and SHA-256.
- ``iat``: 60 seconds before now, so a small clock skew does no harm.
- ``exp``: at most 10 minutes after now. The app uses 9 minutes.
- ``iss``: the client ID of the App (GitHub recommends it over the App
  ID). The client ID is no secret.

The token lives only for one request. The app never keeps or logs it.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

# The seconds that ``iat`` lies before now, and that ``exp`` lies after now.
SKEW_SECONDS = 60
LIFETIME_SECONDS = 9 * 60


class PrivateKeyError(ValueError):
    """The private key is not an RSA key in PEM form."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def load_key(pem: str) -> rsa.RSAPrivateKey:
    """The RSA private key of ``pem``. Raise ``PrivateKeyError`` with no part of
    the key in the text."""
    try:
        key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    except ValueError, TypeError, UnicodeEncodeError:
        msg = "the private key of the GitHub App is not a PEM key"
        raise PrivateKeyError(msg) from None
    if not isinstance(key, rsa.RSAPrivateKey):
        msg = "the private key of the GitHub App is not an RSA key"
        raise PrivateKeyError(msg)
    return key


def app_jwt(issuer: str, pem: str, now: datetime) -> str:
    """A JWT for the App ``issuer`` (its client ID), signed with ``pem``,
    valid from ``now``."""
    key = load_key(pem)
    issued = int(now.timestamp()) - SKEW_SECONDS
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iat": issued,
        "exp": int(now.timestamp()) + LIFETIME_SECONDS,
        "iss": issuer,
    }
    signing = (
        _b64(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64(json.dumps(claims, separators=(",", ":")).encode())
    )
    signature = key.sign(signing.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return signing + "." + _b64(signature)
