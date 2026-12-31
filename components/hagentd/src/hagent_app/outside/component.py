"""The component of the connected programs (TASK-274).

It runs only when the login is on: without it, no person can stand behind a
program. The parts:

- ``access.py``: who has access, and the secrets.
- ``clients.py``, ``oauth.py``, ``pages.py``: how a person gives access.
- ``service.py``: what a program can do. Each call checks the access.
- ``mcp.py``: the way to the service for a coding agent.
- ``git_http.py``, ``push.py``, ``proposals.py``, ``stores.py``: clone a repository
  and propose a change with git.
- ``remote/``: the command-line program for a person or a script.
- ``discovery/``: the texts for a program that knows only the address.
- ``api.py``: the page "Connected programs" of the settings.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Final

from aiohttp import web

from hagent_app import __version__
from hagent_app.agents.service import AgentReader
from hagent_app.http.errors import ApiError
from hagent_app.login.config import LoginOptions, login_options
from hagent_app.outside.access import Accesses
from hagent_app.outside.api import ProgramsApi
from hagent_app.outside.clients import Clients
from hagent_app.outside.discovery import OPEN_ROUTES as DISCOVERY_ROUTES
from hagent_app.outside.discovery import Discovery
from hagent_app.outside.git_http import OPEN_ROUTES as GIT_ROUTES
from hagent_app.outside.git_http import GitEndpoint
from hagent_app.outside.mcp import McpEndpoint
from hagent_app.outside.oauth import MCP_PATH, OPEN_ROUTES, OAuthServer
from hagent_app.outside.proposals import Proposals
from hagent_app.outside.remote import REMOTE_PATH, remote_routes
from hagent_app.outside.service import Machine, OutsideService, Submit

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvents

TOPIC: Final = "programs"


class OutsideComponent:
    """Build it after the login. ``submit`` and ``cancel`` are the ones of
    ``RouterComponent``."""

    name = "outside"
    # The routes that check their caller themselves.
    open_routes: Final = (
        *OPEN_ROUTES,
        *DISCOVERY_ROUTES,
        MCP_PATH,
        REMOTE_PATH,
        *GIT_ROUTES,
    )

    def __init__(  # noqa: PLR0913 - keyword-only parts
        self,
        events: ChangeEvents,
        *,
        submit: Submit,
        cancel: Callable[[str], Awaitable[object]],
        machine: Machine,
        secrets: Callable[[], Sequence[str]],
        clients: Clients | None = None,
    ) -> None:
        self._events = events
        self._submit = submit
        self._cancel = cancel
        self._machine = machine
        self._secrets = secrets
        self._options: LoginOptions | None = None
        self._reader: AgentReader | None = None
        self.accesses: Accesses | None = None
        self.service: OutsideService | None = None
        self.oauth = OAuthServer(
            self._live, self._origin_for, self._agent_names, clients
        )
        # It also serves the agents, so it runs with the login off.
        self.proposals = Proposals(machine, changed=self._publish)
        self._mcp = McpEndpoint(self._parts, self._origin_for, __version__)
        self._git = GitEndpoint(lambda: self.accesses, self._origin_for, self.proposals)
        self._discovery = Discovery(self._origin_for)
        self._api = ProgramsApi(
            self._live, self._agent_names, self._on, self.proposals.recent
        )

    def routes(self) -> list[web.RouteDef]:
        parts = (self._discovery, self.oauth, self._mcp, self._git, self._api)
        found = [route for part in parts for route in part.routes()]
        return [*found, *remote_routes(self._live)]

    async def start(self, ctx: AppContext) -> None:
        self._reader = AgentReader(ctx.db)
        options = login_options(ctx.config)
        if options is not None:
            accesses = Accesses(ctx.db, self._changed)
            await accesses.load()
            self.service = OutsideService(
                ctx.db,
                accesses,
                submit=self._submit,
                cancel=self._cancel,
                machine=self._machine,
                secrets=self._secrets,
                proposals=self.proposals.of_program,
            )
            accesses.on_less = self.service.drop_waiting
            # The app can stop between the end of an access and this step.
            await self.service.drop_waiting()
            self.accesses = accesses
        await self.proposals.start(
            ctx.db, ctx.config.data_dir, self.accesses, self.service
        )
        self._options = options

    async def stop(self) -> None:
        await self.proposals.stop()
        self._options = self.service = self._reader = None
        self.oauth.forget()
        accesses, self.accesses = self.accesses, None
        if accesses is not None:
            await accesses.store_used()

    # ------------------------------------------------------ the login

    def __len__(self) -> int:
        """The number of accesses (``LoginComponent.followers``)."""
        return 0 if self.accesses is None else len(self.accesses)

    def __bool__(self) -> bool:
        return True

    async def match_users(self, names: Mapping[str, str], asked_at: float) -> int:
        """End the access that a removed user gave."""
        if self.accesses is None:
            return 0
        return await self.accesses.match_users(names, asked_at)

    async def sweep(self) -> None:
        if self.accesses is not None:
            await self.accesses.sweep()

    # ------------------------------------------------------ parts

    def _changed(self) -> None:
        self.proposals.accesses_changed()
        self._publish()

    def _publish(self) -> None:
        self._events.publish(TOPIC, "updated", TOPIC)

    def _on(self) -> bool:
        return self._options is not None

    def _live(self) -> Accesses:
        if self.accesses is None:
            raise ApiError(409, "login_off", "programs connect only with the login on")
        return self.accesses

    def _parts(self) -> tuple[Accesses, OutsideService] | None:
        if self.accesses is None or self.service is None:
            return None
        return self.accesses, self.service

    def _origin_for(self, request: web.Request) -> str | None:
        """The ``https`` origin of the UI that the request names in ``Host``."""
        if self._options is None:
            return None
        return self._options.ui_origins.get(request.headers.get("Host", "").lower())

    async def _agent_names(self) -> list[tuple[str, str]]:
        if self._reader is None:
            return []
        agents = await self._reader.list_agents()
        found = [(a.id, a.definition.name) for a in agents]
        return sorted(found, key=lambda a: a[1].casefold())
