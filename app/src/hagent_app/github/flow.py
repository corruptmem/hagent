"""The manifest flow of the GitHub App: the one-time states, the return
address and the manifest.

Terms:

- **Manifest flow** ("Registering a GitHub App from a manifest",
  docs.github.com): the browser posts a form with the field ``manifest``
  (a JSON text) to ``https://github.com/settings/apps/new?state=<state>``
  (or ``/organizations/<org>/settings/apps/new``). The operator confirms.
  GitHub sends the browser to ``redirect_url`` with ``code`` and
  ``state``. The app exchanges the code within one hour.
- **Install step**: the browser goes to
  ``https://github.com/apps/<slug>/installations/new?state=<state>``. After
  the install, GitHub sends the browser to ``setup_url`` with
  ``installation_id``. The GitHub docs name only ``installation_id``
  ("About the setup URL"). The app reads nothing else of this return.
- **State**: a random one-time value of 256 bits. Each step makes one. A
  state lives for ``STATE_SECONDS``. The return of the manifest flow uses
  its state up before the GitHub call, also when the step then fails. The
  install return uses its state up only after a successful installation
  check: a forged ``installation_id`` (GitHub warns about it) must not end
  the open install step of the operator.
- **Return address**: the page of the UI that GitHub sends the browser
  back to. Both ``redirect_url`` and ``setup_url`` name it. The UI tells
  the app the address of its top page (``return_address``):

  - Standalone install: the UI origin and its base path, for example
    ``https://hagent.example/``.
  - HA app install: the UI runs in the Ingress frame of the HA page. Its
    top page is the Ingress panel of HA, on the HA origin. GitHub sends
    the browser back to the panel. The UI in the frame reads ``code`` and
    ``state`` from its own address or from the address of the top page
    (the frame has the same origin as HA), and posts them to the API.

  The app accepts the address only on the origin of the request
  (``Origin`` header). On a standalone install the Origin guard admits
  only a UI origin. So the return address is always the origin of the
  browser that started the flow.

GitHub does not document that the install page passes ``state`` on to
the setup URL. So the install return accepts a missing state when an
install step is open, and the app checks the installation at the GitHub
API: it must belong to the App (``app_id``). A ``state`` that is given
must match.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Callable
from typing import Literal
from urllib.parse import quote, urlsplit

from hagent_app.github.client import MANIFEST_PERMISSIONS

# The life of a state. GitHub takes the code for one hour.
STATE_SECONDS = 3600.0
# The most open states. A new one pushes out the oldest.
MAX_STATES = 20
GITHUB_URL = "https://github.com"
# A GitHub account or organization name.
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_PATH = re.compile(r"(/[A-Za-z0-9._~%-]*)*")

type Step = Literal["create", "install"]


class FlowError(ValueError):
    """A request of the flow is not valid."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class FlowStates:
    """The open states of the flow, in memory. An app restart ends each
    open flow: the operator starts again."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._open: dict[str, tuple[Step, float]] = {}

    def _prune(self) -> None:
        now = self._clock()
        for value, (_step, end) in list(self._open.items()):
            if end <= now:
                del self._open[value]

    def new(self, step: Step) -> str:
        """A new state for ``step``."""
        self._prune()
        while len(self._open) >= MAX_STATES:
            del self._open[next(iter(self._open))]
        value = secrets.token_urlsafe(32)
        self._open[value] = (step, self._clock() + STATE_SECONDS)
        return value

    def take(self, step: Step, value: str | None) -> bool:
        """Use up the state ``value`` of ``step``. ``True`` when it was open
        and not expired. A state is used up also when the answer is
        ``False``. For the install step, ``None`` uses up the newest open
        install state (GitHub may not pass the state on)."""
        self._prune()
        if value is None:
            if step != "install":
                return False
            found = [v for v, (s, _end) in self._open.items() if s == step]
            if not found:
                return False
            value = found[-1]
        entry = self._open.pop(value, None)
        return entry is not None and entry[0] == step

    def find(self, step: Step, value: str | None) -> str | None:
        """The open, not expired state ``value`` of ``step``, without use:
        ``None`` when there is none. For the install step, ``None`` finds
        the newest open install state. ``use`` then uses it up. The
        install return uses up its state only after the installation check
        (a failed check leaves the step open)."""
        self._prune()
        if value is None:
            if step != "install":
                return None
            found = [v for v, (s, _end) in self._open.items() if s == step]
            return found[-1] if found else None
        entry = self._open.get(value)
        return value if entry is not None and entry[0] == step else None

    def use(self, step: Step, value: str) -> bool:
        """Use up the state ``value`` that ``find`` gave. ``False`` when it
        is no longer open (used, expired or cleared in the meantime)."""
        return self.take(step, value)

    def clear(self) -> None:
        """End each open flow."""
        self._open.clear()


def return_address(value: object, origin: str | None) -> str:
    """The return address of the flow: ``value`` when it is a plain
    ``http(s)`` address on the origin of the request. Raise
    ``FlowError``."""
    if not origin:
        msg = "the request has no Origin header"
        raise FlowError("origin_required", msg)
    if not isinstance(value, str) or len(value) > 2000:  # noqa: PLR2004 - a URL limit
        msg = "return_url must be a text"
        raise FlowError("invalid_return_url", msg)
    parts = urlsplit(value)
    source = urlsplit(origin)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc
        or "@" in parts.netloc
        or parts.query
        or parts.fragment
        or not _PATH.fullmatch(parts.path)
    ):
        msg = "return_url must be a plain http or https address with no query"
        raise FlowError("invalid_return_url", msg)
    if (parts.scheme, parts.netloc.lower()) != (
        source.scheme,
        source.netloc.lower(),
    ):
        msg = "return_url must be on the origin of the request"
        raise FlowError("foreign_return_url", msg)
    return f"{parts.scheme}://{parts.netloc.lower()}{parts.path or '/'}"


def check_login(value: object) -> str | None:
    """An organization name, or ``None`` for the personal account. Raise
    ``FlowError``."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _LOGIN.fullmatch(value):
        msg = "organization must be a GitHub organization name"
        raise FlowError("invalid_organization", msg)
    return value


def manifest(name: str, address: str) -> str:
    """The manifest of the App as JSON text. One permission (repository
    contents, read and write), no webhook, private. ``address`` is the
    return address: the home page, the redirect and the setup URL."""
    data = {
        "name": name,
        "url": address,
        "description": "Pushes the repositories of hagent code agents.",
        # The docs name hook_attributes.url as required; the hook is off.
        "hook_attributes": {"url": address, "active": False},
        "redirect_url": address,
        "setup_url": address,
        "setup_on_update": False,
        "public": False,
        "default_permissions": dict(MANIFEST_PERMISSIONS),
        "default_events": [],
        "request_oauth_on_install": False,
    }
    return json.dumps(data, sort_keys=True)


def app_name() -> str:
    """A name for a new App. App names are unique on GitHub, so it has a
    random part. The operator can change it on the GitHub page."""
    return f"hagent-{secrets.token_hex(3)}"


def create_url(state: str, organization: str | None) -> str:
    """The target of the manifest form."""
    if organization is None:
        base = f"{GITHUB_URL}/settings/apps/new"
    else:
        base = f"{GITHUB_URL}/organizations/{quote(organization)}/settings/apps/new"
    return f"{base}?state={quote(state)}"


def install_url(slug: str, state: str | None = None) -> str:
    """The install page of the App. With a state: the install step."""
    base = f"{GITHUB_URL}/apps/{quote(slug)}/installations/new"
    return base if state is None else f"{base}?state={quote(state)}"
