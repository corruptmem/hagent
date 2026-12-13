"""The GitHub component: the connection of the installation to GitHub and
the installation tokens of the push (TASK-66.11.1).

- ``connect`` starts the manifest flow (``flow.py``), ``created`` takes
  the return of GitHub and stores the App (``store.py``), ``install``
  starts the install step, ``installed`` takes its return, and
  ``disconnect`` removes the stored credentials.
- ``push_secret`` is the push secret source of the repos component: an
  installation token (``PushSecret``, user name ``x-access-token``). The
  component keeps a token until 5 minutes before its end, then makes a
  new one. A failure raises ``GitHubError``: the pusher keeps it as the
  push error and tries again with backoff.
- ``secret_values`` gives the private key, each line of its body and each
  token that the component made in the last two hours. They join
  ``inspect_secrets``, so the redaction removes them from each response,
  transcript and brain file.

``api.py`` holds the routes. ``docs/api.md`` describes them.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from hagent_app.github.client import GitHubApi, GitHubError, extra_permissions
from hagent_app.github.flow import (
    FlowError,
    FlowStates,
    app_name,
    check_login,
    create_url,
    install_url,
    manifest,
    return_address,
)
from hagent_app.github.jwt import PrivateKeyError, app_jwt
from hagent_app.github.store import CredentialStore, GitHubCredentials
from hagent_app.repos.remote import TOKEN_USER, PushSecret

if TYPE_CHECKING:
    from aiohttp import web

    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)
# A token is used up to this time before its end.
TOKEN_MARGIN = timedelta(minutes=5)
# The redaction keeps each token this long after it was made.
TOKEN_MEMORY = timedelta(hours=2)
MAX_TOKENS = 50


def _now() -> datetime:
    return datetime.now(UTC)


class NotConnectedError(GitHubError):
    """The installation has no App or no installation."""


class GitHubComponent:
    """The GitHub App of the installation."""

    name = "github"

    def __init__(
        self,
        *,
        api: GitHubApi | None = None,
        clock: Callable[[], datetime] = _now,
        states: FlowStates | None = None,
    ) -> None:
        self.api = api or GitHubApi()
        self._clock = clock
        self.states = states or FlowStates()
        self._store: CredentialStore | None = None
        # The stored credentials, read at start and kept after each write.
        self._creds: GitHubCredentials | None = None
        self._token: tuple[str, datetime] | None = None
        self._made: list[tuple[str, datetime]] = []
        self._mint = asyncio.Lock()
        # Called after each change of the connection (the change event).
        self.on_change: Callable[[], None] | None = None

    def routes(self) -> list[web.RouteDef]:
        from hagent_app.github.api import GitHubRoutes  # noqa: PLC0415 - no cycle

        return GitHubRoutes(self).routes()

    async def start(self, ctx: AppContext) -> None:
        self.bind(CredentialStore(ctx.config.data_dir))

    async def stop(self) -> None:
        self.states.clear()
        self._token = None

    @property
    def store(self) -> CredentialStore:
        if self._store is None:
            msg = "the GitHub component has not started"
            raise RuntimeError(msg)
        return self._store

    def bind(self, store: CredentialStore) -> None:
        """Use ``store`` and read its credentials."""
        self._store = store
        self._creds = store.load()

    def _changed(self) -> None:
        self._token = None
        if self.on_change is not None:
            self.on_change()

    # ----------------------------------------------------------- state

    def credentials(self) -> GitHubCredentials | None:
        return self._creds

    def state(self) -> dict[str, Any]:
        """The connection state for the UI: never the App ID, the key or
        the installation ID."""
        creds = self.credentials()
        if creds is None:
            return {
                "connected": False,
                "slug": None,
                "owner": None,
                "installed": False,
                "manage_url": None,
                "app_url": None,
            }
        return {
            "connected": True,
            "slug": creds.slug,
            "owner": creds.owner,
            "installed": creds.installation_id is not None,
            "manage_url": install_url(creds.slug),
            "app_url": f"https://github.com/apps/{creds.slug}",
        }

    # ------------------------------------------------------------ flow

    def connect(
        self, return_url: object, origin: str | None, organization: object
    ) -> dict[str, Any]:
        """Start the manifest flow. Return the form target and the
        manifest. Raise ``FlowError``."""
        if self.credentials() is not None:
            msg = "GitHub is connected: disconnect first"
            raise FlowError("already_connected", msg)
        address = return_address(return_url, origin)
        org = check_login(organization)
        state = self.states.new("create")
        return {
            "action": create_url(state, org),
            "manifest": manifest(app_name(), address),
        }

    async def created(self, code: object, state: object) -> dict[str, Any]:
        """The return of the manifest flow: exchange ``code`` and store the
        App. A wrong, used or expired state stores nothing."""
        if not isinstance(state, str) or not self.states.take("create", state):
            msg = "the state of the GitHub return is wrong, used or expired"
            raise FlowError("bad_state", msg)
        if not isinstance(code, str):
            msg = "code must be a text"
            raise FlowError("invalid_code", msg)
        if self.credentials() is not None:
            msg = "GitHub is connected: disconnect first"
            raise FlowError("already_connected", msg)
        app = await self.api.convert(code)
        creds = GitHubCredentials(
            app.app_id, app.slug, app.client_id, app.owner, app.pem
        )
        await asyncio.to_thread(self.store.save, creds)
        self._creds = creds
        _LOG.info("connected the GitHub App %s", app.slug)
        self._changed()
        return {"install_url": install_url(app.slug, self.states.new("install"))}

    def install(self) -> dict[str, Any]:
        """Start an install step (a new installation, or one after a
        removal on GitHub)."""
        creds = self.credentials()
        if creds is None:
            msg = "GitHub is not connected"
            raise FlowError("not_connected", msg)
        return {"install_url": install_url(creds.slug, self.states.new("install"))}

    async def installed(self, installation_id: object, state: object) -> None:
        """The return of the install step: check the installation at
        GitHub and store its ID. A wrong, used or expired state, or an
        installation of another App, stores nothing."""
        if state is not None and not isinstance(state, str):
            msg = "state must be a text"
            raise FlowError("bad_state", msg)
        if not self.states.take("install", state):
            msg = "the state of the GitHub install return is wrong, used or expired"
            raise FlowError("bad_state", msg)
        if isinstance(installation_id, str) and installation_id.isdigit():
            installation_id = int(installation_id)
        if (
            not isinstance(installation_id, int)
            or isinstance(installation_id, bool)
            or installation_id <= 0
        ):
            msg = "installation_id must be a positive number"
            raise FlowError("invalid_installation", msg)
        creds = self.credentials()
        if creds is None:
            msg = "GitHub is not connected"
            raise FlowError("not_connected", msg)
        found = await self.api.installation(self._jwt(creds), installation_id)
        if found.app_id != creds.app_id:
            msg = "the installation belongs to another GitHub App"
            raise FlowError("foreign_installation", msg)
        extra = extra_permissions(found.permissions)
        if extra:
            msg = f"the installation has more permissions than it needs: {extra}"
            raise FlowError("github_permissions", msg)
        creds = creds.but(installation_id=installation_id)
        await asyncio.to_thread(self.store.save, creds)
        self._creds = creds
        _LOG.info("installed the GitHub App %s", creds.slug)
        self._changed()

    async def disconnect(self) -> bool:
        """Remove the stored credentials. The App stays on GitHub: the
        operator deletes it there."""
        removed = await asyncio.to_thread(self.store.remove)
        self._creds = None
        self.states.clear()
        if removed:
            _LOG.info("removed the GitHub App credentials")
            self._changed()
        return removed

    # ----------------------------------------------------------- tokens

    def _jwt(self, creds: GitHubCredentials) -> str:
        try:
            return app_jwt(creds.client_id, creds.pem, self._clock())
        except PrivateKeyError as err:
            raise GitHubError("bad_key", str(err)) from None

    async def token(self) -> str:
        """A valid installation token. Raise ``GitHubError``."""
        async with self._mint:
            now = self._clock()
            if self._token is not None and now < self._token[1] - TOKEN_MARGIN:
                return self._token[0]
            creds = self.credentials()
            if creds is None or creds.installation_id is None:
                msg = "GitHub is not connected or the App is not installed"
                raise NotConnectedError("not_connected", msg)
            made = await self.api.access_token(self._jwt(creds), creds.installation_id)
            self._token = (made.token, made.expires_at)
            self._made = [(t, at) for t, at in self._made if now - at < TOKEN_MEMORY]
            self._made = [*self._made[-(MAX_TOKENS - 1) :], (made.token, now)]
            return made.token

    async def push_secret(self, _agent_id: str) -> PushSecret | None:
        """The push secret of an agent: ``None`` with no installation (the
        pusher then records ``no_push_secret``), else a token."""
        creds = self.credentials()
        if creds is None or creds.installation_id is None:
            return None
        return PushSecret("token", await self.token(), TOKEN_USER)

    def secret_values(self) -> list[str]:
        """The key, its lines and the recent tokens, for the redaction."""
        creds = self.credentials()
        values = [] if creds is None else creds.secret_values()
        values += [token for token, _at in self._made]
        if self._token is not None:
            values.append(self._token[0])
        return values
