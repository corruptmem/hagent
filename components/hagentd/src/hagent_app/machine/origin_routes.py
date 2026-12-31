"""The git routes of the channel (TASK-299.1, design-machine section 21.11)::

    http://127.0.0.1:3180/git/<repository>.git

This is the smart HTTP protocol of git. The agent uses it as ``origin``. The socket
of the channel names the agent, so no request has a secret, and an agent reaches only
its own repositories. ``origin.py`` decides, and ``repos/serve.py`` moves the bytes.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
from collections.abc import Awaitable, Callable
from functools import partial
from typing import TYPE_CHECKING, Final

from aiohttp import web

from hagent_app.machine.mirror import MirrorError
from hagent_app.machine.origin import (
    MAX_TRANSFERS,
    ONLY_DELETES,
    STAGE,
    TEXTS,
    OriginError,
    of_program,
    rule,
)
from hagent_app.machine.repos import RepoError, key_of
from hagent_app.repos.serve import (
    RECEIVE,
    UPLOAD,
    WAIT_SECONDS,
    GitHttp,
    RefusedError,
    content_type,
    gone,
    head,
    response,
    version,
)
from hagent_app.repos.wire import ZERO, PushError, packet, read_push, report, staged

if TYPE_CHECKING:
    from hagent_app.machine.repos import MachineRepos
    from hagent_app.repos.push import Revision

GIT_PREFIX: Final = "/git/"
_BASE: Final = GIT_PREFIX + "{name}.git"
_STATUS: Final = {"not_found": 404}


class OriginRoutes:
    """``/git/...`` of the channels of all machines. One object serves them all, so
    the places and the disk space of the open requests have one count."""

    def __init__(self, repos: MachineRepos) -> None:
        self._repos = repos
        self._origins = repos.origins
        self._http = GitHttp(
            lambda: self._origins.limits,
            self._origins.work,
            name="a machine",
            who="this machine",
            transfers=MAX_TRANSFERS,
        )

    def add(self, app: web.Application, agent_id: str) -> None:
        def route(
            handler: Callable[[str, web.Request], Awaitable[web.StreamResponse]],
        ) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
            return partial(self._answer, partial(handler, agent_id))

        app.router.add_get(f"{_BASE}/info/refs", route(self._refs), allow_head=False)
        app.router.add_post(f"{_BASE}/{UPLOAD}", route(self._upload))
        app.router.add_post(f"{_BASE}/{RECEIVE}", route(self._receive))

    async def _answer(
        self,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
        request: web.Request,
    ) -> web.StreamResponse:
        async def checked(request: web.Request) -> web.StreamResponse:
            try:
                return await handler(request)
            except RepoError as err:
                raise RefusedError(_STATUS.get(err.code, 503), err.message) from None
            except OriginError as err:
                raise RefusedError(503, err.message) from None

        return await self._http.answer(checked, request)

    @staticmethod
    def _name(request: web.Request) -> str:
        return request.match_info["name"]

    def _start(self, agent_id: str, request: web.Request) -> tuple[str, Revision]:
        """The name of the repository, and its remote at the start of the request. The
        whole request uses this remote: the wait for the body or for the lock can be
        long, and the client sends its commits to the remote of now."""
        name = self._name(request)
        return name, self._repos.pusher.revision(key_of(agent_id, name))

    async def _refs(self, agent_id: str, request: web.Request) -> web.StreamResponse:
        name, revision = self._start(agent_id, request)
        service = request.query.get("service")
        with self._http.count(agent_id):
            if service == RECEIVE:
                self._http.room()
                async with self._repos.store(agent_id, name) as (key, way):
                    if way == "origin":
                        await self._origins.refresh(key, revision)
                    data = await self._origins.advertise(key, way)
            elif service == UPLOAD:
                version(request)
                async with self._repos.store(agent_id, name) as (key, way):
                    if way == "origin":
                        await self._origins.refresh(key, revision)
                async with (
                    asyncio.timeout(WAIT_SECONDS),
                    contextlib.aclosing(
                        self._origins.upload(key, way, "--http-backend-info-refs")
                    ) as out,
                ):
                    data = b"".join([chunk async for chunk in out])
                return response(data, f"{UPLOAD}-advertisement")
            else:
                raise RefusedError(403, "hagent takes only the smart protocol of git")
        start = packet(b"# service=git-receive-pack\n") + b"0000"
        return response(start + data, f"{RECEIVE}-advertisement")

    async def _upload(self, agent_id: str, request: web.Request) -> web.StreamResponse:
        name, revision = self._start(agent_id, request)
        version(request)
        content_type(request, UPLOAD)
        limit = self._origins.limits.fetch_body_bytes
        with self._http.count(agent_id):
            async with self._http.body(
                request, limit, agent_id, contextlib.nullcontext()
            ) as (body, _):
                async with self._repos.store(agent_id, name) as (key, way):
                    if way == "origin":
                        await self._origins.ready(key, revision)
                async with self._http.transfer():
                    return await self._http.send(
                        request,
                        self._origins.upload(key, way, stdin=body),
                        contextlib.nullcontext(),
                    )

    async def _receive(self, agent_id: str, request: web.Request) -> web.StreamResponse:
        name, revision = self._start(agent_id, request)
        content_type(request, RECEIVE)
        self._http.room()
        kind = f"{RECEIVE}-result"
        limits = self._origins.limits
        try:
            with self._http.count(agent_id):
                # Before the rest of the body: a refused push uses no disk space.
                start = await head(request)
                push = read_push(io.BytesIO(start), limits.objects, rule)
                if push is None:
                    return response(b"", kind)
                if push.new != ZERO:
                    # git writes only the stage: the app decides about the branch.
                    start = staged(push, start, STAGE + push.branch)
                async with (
                    self._http.body(
                        request,
                        limits.body_bytes,
                        agent_id,
                        contextlib.nullcontext(),
                        start,
                    ) as (body, size),
                    self._repos.store(agent_id, name) as (key, way),
                ):
                    refusal: str | None
                    offered: bool | None = None
                    with contextlib.suppress(MirrorError):
                        offered = await self._origins.offered(key, push.branch)
                    if offered is None:
                        refusal = TEXTS["git_failed"]
                    elif offered and push.new != ZERO:
                        refusal = "hagent made this branch; you can only delete it"
                    elif offered or of_program(push.branch):
                        # The rule let only a delete pass.
                        refusal = await self._origins.delete_of_program(
                            key, revision, push
                        )
                    elif way == "copy":
                        refusal = ONLY_DELETES
                    else:
                        refusal = await self._origins.push(
                            key,
                            revision,
                            push,
                            body,
                            size,
                            place=self._http.transfer,
                            gone=lambda: gone(request),
                        )
        except PushError as err:
            if err.push is None:
                raise RefusedError(400, err.message) from None
            return response(report(err.push, err.message), kind)
        return response(report(push, refusal), kind)
