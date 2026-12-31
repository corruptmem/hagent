"""Git over HTTPS for the connected programs (TASK-274.4, TASK-299.2)::

    https://<host>/git/<agent ID>/<repository>.git

This is the smart HTTP protocol of git: ``git clone``, ``git fetch`` and
``git push`` work with it. A fetch gives ``main`` and the branches of the program. A
push changes one branch of the program (``branches.py``).

**The check.** The routes are open for the login, and each request brings its
secret: as the password of ``Basic`` (each user name counts) or as ``Bearer``. A
cookie never counts. The answers:

- 403: another host, a page of another origin, or the login is off. Also a missing
  permission: a new secret would not change it.
- 401: no secret, or one that is not valid. git then asks its credential helper.
- 404: each agent and repository outside the access, and each one that does not
  exist.

A fetch needs ``read`` and protocol version 2, a push needs ``propose``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import io
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from functools import partial
from typing import Final

from aiohttp import web

from hagent_app.ingress.origin import from_origins
from hagent_app.machine.repos import RepoError
from hagent_app.outside.access import PROPOSE, READ, Access, Accesses
from hagent_app.outside.branches import ProgramBranches
from hagent_app.outside.push import rule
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
from hagent_app.repos.wire import ZERO, PushError, packet, read_push, report

GIT_PATH: Final = "/git/{agent}/{repository}"
OPEN_ROUTES: Final = tuple(
    f"{GIT_PATH}/{tail}"
    for tail in ("info/refs", "git-upload-pack", "git-receive-pack")
)


class GitEndpoint:
    """The routes. ``accesses`` gives ``None`` while the login is off."""

    def __init__(
        self,
        accesses: Callable[[], Accesses | None],
        origin_for: Callable[[web.Request], str | None],
        branches: ProgramBranches,
    ) -> None:
        self._accesses = accesses
        self._origin_for = origin_for
        self._branches = branches
        # ``service.MAX_GIT`` is another limit: a slow clone must not stop the tool
        # ``read_file``.
        self._http = GitHttp(
            lambda: branches.limits,
            branches.work,
            name="a connected program",
            who="this program",
        )

    def routes(self) -> list[web.RouteDef]:
        refs, upload, receive = OPEN_ROUTES
        return [
            web.get(refs, partial(self._answer, self._refs), allow_head=False),
            web.post(upload, partial(self._answer, self._upload)),
            web.post(receive, partial(self._answer, self._receive)),
        ]

    async def _answer(
        self,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
        request: web.Request,
    ) -> web.StreamResponse:
        async def checked(request: web.Request) -> web.StreamResponse:
            try:
                return await handler(request)
            except RepoError as err:
                status = 404 if err.code == "not_found" else 503
                raise RefusedError(status, err.message) from None

        return await self._http.answer(checked, request)

    # ------------------------------------------------------------ the check

    def _check(self, request: web.Request, permission: str) -> tuple[Access, str, str]:
        """The access, the agent and the repository. Raise ``RefusedError``."""
        accesses = self._accesses()
        origin = self._origin_for(request)
        if accesses is None or origin is None:
            raise RefusedError(
                403, "use the https address of hagent; it needs the login"
            )
        if not from_origins(request, {origin}):
            raise RefusedError(403, "the request comes from another page")
        value = _secret(request)
        access = None if value is None else accesses.find(value, origin)
        if access is None:
            raise RefusedError(
                401,
                "sign in: the password is a token of hagent",
                WWW_Authenticate='Basic realm="hagent"',
            )
        agent_id = request.match_info["agent"]
        name = request.match_info["repository"]
        if agent_id not in access.agents or not name.endswith(".git"):
            raise RefusedError(404, "no such repository")
        if permission not in access.permissions:
            raise RefusedError(
                403,
                f"this program has no permission '{permission}'. A person can give it "
                "in the settings of hagent, under Connected programs",
            )
        return access, agent_id, name.removesuffix(".git")

    def _while_allowed(
        self, access: Access, agent_id: str, permission: str
    ) -> AbstractAsyncContextManager[None]:
        """Stop the work inside when a person ends or narrows the access."""

        def allowed() -> bool:
            accesses = self._accesses()
            now = None if accesses is None else accesses.live(access.id)
            return (
                now is not None
                and agent_id in now.agents
                and permission in now.permissions
            )

        return self._http.while_allowed(
            allowed, "a person ended or changed the access of this program"
        )

    # ------------------------------------------------------------ the routes

    async def _refs(self, request: web.Request) -> web.StreamResponse:
        service = request.query.get("service")
        if service == RECEIVE:
            access, agent_id, name = self._check(request, PROPOSE)
            # git shows the text of this answer, and not the one of the push itself.
            self._http.room()
            with self._http.count(access.id):
                async with self._branches.view(access, agent_id, name) as view:
                    found = await self._branches.git.advertise(view)
            data = packet(b"# service=git-receive-pack\n") + b"0000" + found
            return response(data, f"{RECEIVE}-advertisement")
        access, agent_id, name = self._check(request, READ)
        if service != UPLOAD:
            raise RefusedError(403, "hagent takes only the smart protocol of git")
        version(request)
        with self._http.count(access.id):
            async with self._branches.view(access, agent_id, name) as view:
                pass
            async with asyncio.timeout(WAIT_SECONDS):
                async with contextlib.aclosing(
                    self._branches.git.upload(view, "--http-backend-info-refs")
                ) as out:
                    data = b"".join([chunk async for chunk in out])
        return response(data, f"{UPLOAD}-advertisement")

    async def _upload(self, request: web.Request) -> web.StreamResponse:
        access, agent_id, name = self._check(request, READ)
        version(request)
        content_type(request, UPLOAD)
        with self._http.count(access.id):
            async with self._http.body(
                request,
                self._branches.limits.fetch_body_bytes,
                access.id,
                self._while_allowed(access, agent_id, READ),
            ) as (body, _):
                # The upload of the body can take minutes, so look at the access again.
                access, _, _ = self._check(request, READ)
                # A client can start here, so this step follows the store too.
                async with self._branches.view(access, agent_id, name) as view:
                    pass
                async with self._http.transfer():
                    self._check(request, READ)
                    return await self._http.send(
                        request,
                        self._branches.git.upload(view, stdin=body),
                        self._while_allowed(access, agent_id, READ),
                    )

    async def _receive(self, request: web.Request) -> web.StreamResponse:
        access, agent_id, name = self._check(request, PROPOSE)
        content_type(request, RECEIVE)
        self._http.room()
        kind = f"{RECEIVE}-result"
        limits = self._branches.limits
        allowed = self._while_allowed(access, agent_id, PROPOSE)
        try:
            with self._http.count(access.id):
                # Before the rest of the body: a refused push uses no disk space.
                start = await head(request)
                push = read_push(io.BytesIO(start), limits.objects, rule)
                if push is None:
                    # git tries the sign-in before it sends a large push.
                    return response(b"", kind)
                self._branches.admit(access, push)
                async with self._http.body(
                    request, limits.body_bytes, access.id, allowed, start
                ) as (body, size):
                    branch = await self._branches.push(
                        access,
                        agent_id,
                        name,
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
        note = f"The agent sees this branch as {branch}. It gets a message."
        return response(report(push, None, "" if push.new == ZERO else note), kind)


def _secret(request: web.Request) -> str | None:
    """The secret of the request. Two headers: none counts."""
    found = request.headers.getall("Authorization", [])
    if len(found) != 1:
        return None
    scheme, _, value = found[0].partition(" ")
    value = value.strip()
    if scheme.lower() == "bearer":
        return value or None
    if scheme.lower() != "basic":
        return None
    try:
        text = base64.b64decode(value, validate=True).decode("utf-8")
    except binascii.Error, UnicodeDecodeError:
        return None
    return text.partition(":")[2] or None
