"""A fake browser and a fake push service for Web Push (TASK-267.4).

``FakePushService`` takes the place of the network. It checks each request as a
real push service does, and opens the body as the browser does. No test sends a
real notice.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import http_ece
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from hagent_app.push.keys import b64, unb64

ORIGIN = "https://push.example.com"


@dataclass
class FakeBrowser:
    """One browser with a subscription."""

    name: str
    private: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )
    auth: bytes = field(default_factory=lambda: secrets.token_bytes(16))

    @property
    def endpoint(self) -> str:
        return f"{ORIGIN}/send/{self.name}"

    def subscription(self) -> dict[str, Any]:
        point = self.private.public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint
        )
        keys = {"p256dh": b64(point), "auth": b64(self.auth)}
        return {"endpoint": self.endpoint, "keys": keys}

    def open(self, body: bytes) -> dict[str, Any]:
        text = http_ece.decrypt(
            body, private_key=self.private, auth_secret=self.auth, version="aes128gcm"
        )
        found = json.loads(text)
        assert isinstance(found, dict)
        return found


@dataclass
class FakePushService:
    """``answers`` gives the status for the name of a browser, one after the
    other. An exception in it is raised. The default is 201."""

    browsers: dict[str, FakeBrowser] = field(default_factory=dict)
    answers: dict[str, list[int | Exception]] = field(default_factory=dict)
    # (browser, notice, headers) of each request.
    sent: list[tuple[str, dict[str, Any], dict[str, str]]] = field(default_factory=list)
    hold: asyncio.Event | None = None
    before: Callable[[], None] = lambda: None

    def browser(self, name: str) -> FakeBrowser:
        return self.browsers.setdefault(name, FakeBrowser(name))

    async def post(self, endpoint: str, headers: Mapping[str, str], body: bytes) -> int:
        name = endpoint.removeprefix(f"{ORIGIN}/send/")
        check_token(headers["Authorization"])
        assert len(body) <= 4096
        assert headers["Content-Encoding"] == "aes128gcm"
        assert int(headers["TTL"]) > 0
        assert headers["Urgency"] in {"very-low", "low", "normal", "high"}
        assert len(headers.get("Topic", "")) <= 32
        self.sent.append((name, self.browser(name).open(body), dict(headers)))
        self.before()
        if self.hold is not None:
            await self.hold.wait()
        queue = self.answers.get(name)
        answer = queue.pop(0) if queue else 201
        if isinstance(answer, Exception):
            raise answer
        return answer

    def names(self) -> list[str]:
        return sorted(name for name, _notice, _headers in self.sent)


def check_token(authorization: str) -> str:
    """Check the VAPID token as Apple describes it. Return the public key."""
    scheme, _, rest = authorization.partition(" ")
    parts = dict(p.strip().split("=", 1) for p in rest.split(","))
    assert scheme == "vapid"
    signing, _, signature = parts["t"].rpartition(".")
    header, claims = (json.loads(unb64(p)) for p in signing.split("."))
    assert header == {"typ": "JWT", "alg": "ES256"}
    assert claims["aud"] == ORIGIN
    assert claims["sub"].startswith(("https://", "mailto:"))
    assert time.time() < claims["exp"] < time.time() + 86_400
    raw = unb64(signature)
    assert len(raw) == 64
    numbers = (int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), unb64(parts["k"])
    )
    public.verify(
        encode_dss_signature(*numbers), signing.encode(), ec.ECDSA(hashes.SHA256())
    )
    return parts["k"]
