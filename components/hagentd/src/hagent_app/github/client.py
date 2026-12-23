"""The calls of the app to the GitHub REST API.

Three calls (docs.github.com, REST API version ``2022-11-28``):

- ``POST /app-manifests/{code}/conversions`` ("Create a GitHub App from a
  manifest"): the code of the manifest flow is the only credential. The
  answer holds ``id``, ``slug``, ``client_id``, ``owner``, ``permissions``
  and ``pem``, and also ``client_secret`` and ``webhook_secret``, which the
  app does not keep.
- ``GET /app/installations/{installation_id}`` with a JWT ("Get an
  installation for the authenticated app"): ``app_id`` and
  ``permissions`` of the installation.
- ``POST /app/installations/{installation_id}/access_tokens`` with a JWT
  ("Create an installation access token for an app",
  https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app):
  ``token``, ``expires_at`` (one hour) and ``permissions``. The body
  narrows the token: ``permissions`` gives ``contents: write`` only, and
  ``repositories`` gives the repository names, when the caller knows
  them. "The installation access token cannot be granted permissions that
  the app was not granted." The app also checks the ``permissions`` of the
  answer and refuses a token with any other permission.

Rules:

- The app reads only the fields that it needs. It never logs or returns
  an answer body, because a body can hold a secret.
- An error text holds the call name and the HTTP status, and nothing of
  the body. ``GitHubError`` carries it.
- httpx2 logs the URL of each request. The URL of a call holds the
  one-time code or the installation ID, so a filter on the ``httpx2``
  logger drops the records of these calls (``_QuietGitHub``).
- Tests give a fake transport (``httpx2.MockTransport``): no test reaches
  GitHub.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx2

API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
TIMEOUT = httpx2.Timeout(30.0, connect=10.0)
# The code of the manifest flow goes into a URL path: only these characters.
_CODE = re.compile(r"[A-Za-z0-9_-]{1,200}")
# The permissions of the manifest, and the levels that the App and its
# installation may have. ``metadata: read`` comes with each App.
MANIFEST_PERMISSIONS = {"contents": "write"}
ALLOWED_PERMISSIONS: dict[str, frozenset[str]] = {
    "contents": frozenset({"read", "write"}),
    "metadata": frozenset({"read"}),
}


# The paths of the calls whose URL holds a credential.
_SECRET_PATHS = ("/app-manifests/", "/app/installations/")


class _QuietGitHub(logging.Filter):
    """Drop each httpx2 record of a call to these paths."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            text = record.getMessage()
        except TypeError, ValueError:
            return True
        return not any(path in text for path in _SECRET_PATHS)


_HTTPX_LOG = logging.getLogger("httpx2")
if not any(isinstance(f, _QuietGitHub) for f in _HTTPX_LOG.filters):
    _HTTPX_LOG.addFilter(_QuietGitHub())


class GitHubError(Exception):
    """A GitHub call failed. The text holds no part of a secret."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Conversion:
    """The part of the conversion answer that the app keeps."""

    app_id: int
    slug: str
    client_id: str
    owner: str | None
    pem: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Installation:
    """The part of an installation that the app checks."""

    app_id: int
    permissions: dict[str, str]


@dataclass(frozen=True, slots=True)
class AccessToken:
    """An installation token and its end."""

    token: str = field(repr=False)
    expires_at: datetime


def extra_permissions(permissions: object) -> list[str]:
    """The permissions beyond ``ALLOWED_PERMISSIONS``, as ``name:level``."""
    if not isinstance(permissions, dict):
        return ["permissions:unknown"]
    return sorted(
        f"{name}:{level}"
        for name, level in permissions.items()
        if level not in ALLOWED_PERMISSIONS.get(str(name), frozenset())
    )


def valid_code(code: str) -> bool:
    """True when ``code`` can be the code of the manifest flow (it goes
    into a URL path)."""
    return _CODE.fullmatch(code) is not None


class GitHubApi:
    """The GitHub REST calls. ``transport`` replaces the network in
    tests."""

    def __init__(
        self,
        *,
        base_url: str = API_URL,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._transport = transport

    def _client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=self._transport,
            timeout=TIMEOUT,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "hagent",
            },
            follow_redirects=False,
        )

    async def _call(
        self,
        name: str,
        method: str,
        path: str,
        *,
        jwt: str | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = {} if jwt is None else {"Authorization": f"Bearer {jwt}"}
        try:
            async with self._client() as client:
                response = await client.request(
                    method, self._base + path, headers=headers, json=body
                )
        except httpx2.HTTPError as err:
            msg = f"{name}: GitHub cannot be reached ({type(err).__name__})"
            raise GitHubError("github_unreachable", msg) from None
        if response.status_code >= 400:  # noqa: PLR2004 - an HTTP error status
            msg = f"{name}: GitHub answered HTTP {response.status_code}"
            raise GitHubError("github_refused", msg)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            msg = f"{name}: GitHub sent no JSON object"
            raise GitHubError("github_bad_answer", msg)
        return data

    async def convert(self, code: str) -> Conversion:
        """Exchange the code of the manifest flow for the App."""
        if not valid_code(code):
            msg = "the code from GitHub is not valid"
            raise GitHubError("bad_code", msg)
        data = await self._call(
            "the App conversion", "POST", f"/app-manifests/{code}/conversions"
        )
        app_id, slug, pem = data.get("id"), data.get("slug"), data.get("pem")
        client_id = data.get("client_id")
        owner = data.get("owner")
        login = owner.get("login") if isinstance(owner, dict) else None
        if (
            not isinstance(app_id, int)
            or not isinstance(slug, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", slug)
            or not isinstance(client_id, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", client_id)
            or not isinstance(pem, str)
            or "PRIVATE KEY" not in pem
        ):
            msg = "the App conversion: the answer has no App ID, slug, client ID or key"
            raise GitHubError("github_bad_answer", msg)
        extra = extra_permissions(data.get("permissions", {}))
        if extra:
            msg = f"the App has more permissions than it needs: {', '.join(extra)}"
            raise GitHubError("github_permissions", msg)
        return Conversion(
            app_id, slug, client_id, login if isinstance(login, str) else None, pem
        )

    async def installation(self, jwt: str, installation_id: int) -> Installation:
        """The installation ``installation_id`` as the App sees it."""
        data = await self._call(
            "the installation check",
            "GET",
            f"/app/installations/{int(installation_id)}",
            jwt=jwt,
        )
        app_id = data.get("app_id")
        permissions = data.get("permissions")
        if not isinstance(app_id, int) or not isinstance(permissions, dict):
            msg = "the installation check: the answer has no App ID"
            raise GitHubError("github_bad_answer", msg)
        return Installation(app_id, {str(k): str(v) for k, v in permissions.items()})

    async def access_token(
        self, jwt: str, installation_id: int, repositories: Sequence[str] = ()
    ) -> AccessToken:
        """A new installation token with ``contents: write`` only, for
        ``repositories`` (names in the installation account) or, with no
        name, for each repository of the installation. Raise
        ``GitHubError`` when the answer gives the token another
        permission."""
        body: dict[str, Any] = {"permissions": dict(MANIFEST_PERMISSIONS)}
        if repositories:
            body["repositories"] = list(repositories)
        data = await self._call(
            "the installation token",
            "POST",
            f"/app/installations/{int(installation_id)}/access_tokens",
            jwt=jwt,
            body=body,
        )
        token, expires = data.get("token"), data.get("expires_at")
        end = _aware_time(expires)
        if not isinstance(token, str) or not token or end is None:
            msg = "the installation token: the answer has no token or end"
            raise GitHubError("github_bad_answer", msg)
        extra = extra_permissions(data.get("permissions"))
        if extra:
            msg = (
                "the installation token has more permissions than it needs: "
                f"{', '.join(extra)}"
            )
            raise GitHubError("github_permissions", msg)
        return AccessToken(token, end)


def _aware_time(value: object) -> datetime | None:
    """``value`` as a time with a zone, or ``None``."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None
