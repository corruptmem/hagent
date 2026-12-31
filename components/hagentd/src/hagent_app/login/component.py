"""The login routes and the session check (design section 6.1, TASK-267.1).

The option ``login.ha_url`` turns the login on (``config.py``). A person then
signs in with HA (OAuth 2 with PKCE), and the app keeps its own session in a
cookie. All people have the rights of the operator.

**The check.** ``middleware`` runs after the Ingress guard and the Origin
guard. It decides by the route that the router found, not by the text of the
path. Only the routes in ``open_routes`` and the login routes need no session.
Each other route needs one, also a new route and an unknown path. The sandbox
origins of the machine agents use the same check through ``enter``: a browser
sends a cookie to each port of a host.

**The cookies.** The names start with ``__Host-``: a browser accepts such a
cookie only over HTTPS, for one host and with no other path. A newer browser
also knows the prefix ``__Host-Http-``: only an HTTP answer can set that
cookie. Without it, a script of a page on another port of the host could set
the session cookie while the browser has none.

**A page on another port** is the same site for a browser, so ``SameSite`` does
not stop it. It can start a GET with the cookie and with no ``Origin`` header.
So the check refuses an API request whose ``Sec-Fetch-Site`` names another
origin. A browser sets this header, and a page cannot change it.

**The attempt.** ``POST /api/login`` keeps nothing in memory, so no client can
push out the attempt of another one (``_Attempts``). The attempt cookie holds a
random value, the end and the path to open. The app makes the ``state`` and the
PKCE verifier from it with a key that only this process has. The callback uses an
attempt up before it calls HA. It calls HA only when the cookie and the
``state`` match: HA counts a refused code as a failed login of the address of
the app.

**HTTPS.** The app cannot see that a TLS proxy is in front of it, and it trusts
no header for that. The ``https`` origins of ``ingress.ui_origins`` tell it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import re
import secrets
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Protocol
from urllib.parse import quote, unquote, urlsplit

from aiohttp import web
from aiohttp.typedefs import Handler

from hagent_app.build_info import BuildInfo, read_build_info
from hagent_app.common.device_name import device_name
from hagent_app.common.people import PERSON, Person, person_of
from hagent_app.ha.client import HAError
from hagent_app.http.errors import ApiError, json_response
from hagent_app.ingress.client import client_of
from hagent_app.ingress.origin import from_origins
from hagent_app.login import pages
from hagent_app.login.config import LoginOptions, login_options
from hagent_app.login.ha_auth import (
    HaAuth,
    HaLoginError,
    HaRefusedError,
    authorize_url,
)
from hagent_app.login.sessions import (
    MAX_SECONDS,
    Session,
    Sessions,
)

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.config import Config

_LOG = logging.getLogger(__name__)

LOGIN_PATH: Final = "/api/login"
CALLBACK_PATH: Final = "/api/login/callback"
LOGOUT_PATH: Final = "/api/logout"
SESSION_PATH: Final = "/api/session"
SESSIONS_PATH: Final = "/api/sessions"
SESSION_COOKIE: Final = "__Host-Http-hagent_session"
ATTEMPT_COOKIE: Final = "__Host-Http-hagent_login"
ATTEMPT_SECONDS: Final = 1800
# The used attempts that the app remembers. Without the oldest one, its browser
# could send its code again, and HA refuses a code that was used.
MAX_USED: Final = 1000
# The time between two comparisons with the users of HA.
WATCH_SECONDS: Final = 60.0
USERS_COMMAND: Final = "config/auth/list"
_MAX_NEXT = 2000
_CODE = re.compile(r"[\x21-\x7e]{1,512}")
_CONTROL = re.compile(r"[\x00-\x20\x7f\\]")
# The stored form of the session value (``key_of``).
_SESSION: Final = web.RequestKey("session", str)
_OWN_SITE = frozenset({"same-origin", "none"})

# The check of a request on another listener: a block that raises
# ``LoginRequiredError``. The request belongs to the session during the block.
type SessionCheck = Callable[[web.Request], AbstractContextManager[None]]


class Follower(Protocol):
    """Something that belongs to people and ends with them, as a session does:
    the access of a program (``hagent_app.outside``)."""

    def __len__(self) -> int: ...

    async def match_users(self, names: Mapping[str, str], asked_at: float) -> int:
        """End what belongs to a user who is not in ``names``. See
        ``Sessions.match_users``."""

    async def sweep(self) -> None:
        """End what is too old."""


class LoginRequiredError(Exception):
    """The request has no session."""


@dataclass(frozen=True, slots=True)
class _Attempt:
    state: str
    verifier: str
    next_path: str


class _Attempts:
    """The sign-in attempts. The browser keeps each one in its cookie, and the
    ``state`` proves that this process made it."""

    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)
        self._start = time.monotonic()
        # The attempts that a callback used, oldest first.
        self._used: OrderedDict[str, None] = OrderedDict()

    def _now(self) -> int:
        # The time since the start of the app: the host shows its uptime to nobody.
        return int(time.monotonic() - self._start)

    def _attempt(self, value: str, next_path: str, ui_origin: str) -> _Attempt:
        def made(what: str) -> str:
            text = f"{what} {ui_origin} {value}".encode()
            return hmac.new(self._key, text, hashlib.sha256).hexdigest()

        return _Attempt(made("state"), made("verifier"), next_path)

    def new(self, next_path: str, ui_origin: str) -> tuple[str, _Attempt]:
        """The value of the cookie, and the attempt."""
        # No padding: a value with "=" gets quotes, and a browser sends them back.
        path = urlsafe_b64encode(next_path.encode()).decode().rstrip("=")
        value = f"{secrets.token_urlsafe(32)}.{self._now() + ATTEMPT_SECONDS}.{path}"
        return value, self._attempt(value, next_path, ui_origin)

    def use(self, value: str, state: str, ui_origin: str) -> _Attempt | None:
        """The attempt of the cookie, one time. ``None`` when the ``state`` does
        not belong to it, or when it ended."""
        attempt = self._attempt(value, "/", ui_origin)
        if not hmac.compare_digest(attempt.state.encode(), state.encode()):
            return None
        # This process made the value, so its form is right.
        _, end, path = value.split(".")
        if int(end) <= self._now() or value in self._used:
            return None
        self._used[value] = None
        if len(self._used) > MAX_USED:
            self._used.popitem(last=False)
        path += "=" * (-len(path) % 4)
        return replace(attempt, next_path=urlsafe_b64decode(path).decode())


def safe_next(value: object) -> str:
    """The path of the UI to open after the login. ``/`` for each value that
    is not a plain path of the UI."""
    if not isinstance(value, str) or not value or len(value) > _MAX_NEXT:
        return "/"
    try:
        parts = urlsplit(value)
    except ValueError:
        return "/"
    path = unquote(parts.path)
    segments = path.split("/")
    if (
        parts.scheme
        or parts.netloc
        or not value.isascii()
        or not value.startswith("/")
        or value.startswith("//")
        or _CONTROL.search(value)
        or _CONTROL.search(path)
        or "%" in path
        or "" in segments[1:-1]
        or any(s in {".", ".."} for s in segments)
        or segments[1].lower() in {"api", "hooks"}
    ):
        return "/"
    return value


def session_of(request: web.Request) -> str | None:
    """The key of the session of the request (``Session.key``). ``None`` when
    the login is off."""
    return request.get(_SESSION)


def cookie_values(request: web.BaseRequest, name: str) -> list[str]:
    """Each value of a cookie. A page on another port of the host can set
    other cookies, also ones that a strict parser refuses. So this reads only
    the exact name."""
    found = []
    for header in request.headers.getall("Cookie", []):
        for part in header.split(";"):
            key, separator, value = part.strip(" \t").partition("=")
            if separator and key == name:
                found.append(value)
    return found


def _cookie(request: web.BaseRequest, name: str) -> str | None:
    """The value of a cookie. Two cookies with the name: neither counts."""
    found = cookie_values(request, name)
    return found[0] if len(found) == 1 and found[0] else None


def active_users(raw: Any) -> dict[str, str] | None:
    """The name of each active user of ``config/auth/list`` by ID. ``None``
    when the answer is not a list of users: an empty list too, because the
    user of the app is always in it."""
    if not isinstance(raw, list) or not raw:
        return None
    names = {}
    for user in raw:
        if not isinstance(user, dict) or not isinstance(user.get("id"), str):
            return None
        if user.get("is_active") is not False:
            names[user["id"]] = str(user.get("name") or user["id"])
    return names


def check_without_login(config: Config) -> SessionCheck:
    """The check of a listener that has no ``LoginComponent``: it admits
    requests only when the login is off."""
    if login_options(config) is None:
        return lambda _request: nullcontext()

    def refuse(_request: web.Request) -> AbstractContextManager[None]:
        msg = "the login does not run"
        raise LoginRequiredError(msg)

    return refuse


class LoginComponent:
    """A component with the login routes and the session middleware.

    Add ``middleware`` after the Origin guard. ``open_routes`` lists the
    routes (``resource.canonical``) that check their caller themselves, or that
    tell nothing.
    """

    name = "login"

    def __init__(self, *, open_routes: Collection[str] = ()) -> None:
        self._open = frozenset({*open_routes, LOGIN_PATH, CALLBACK_PATH})
        self._ctx: AppContext | None = None
        self._build = BuildInfo()
        self._options: LoginOptions | None = None
        self._auth: HaAuth | None = None
        self.sessions: Sessions | None = None
        self._attempts = _Attempts()
        self._watcher: asyncio.Task[None] | None = None
        self._users_fault = False
        self.followers: list[Follower] = []

    # -------------------------------------------------------- lifecycle

    async def start(self, ctx: AppContext) -> None:
        """Read the build data, the options and the sessions."""
        self._build = read_build_info()
        options = login_options(ctx.config)
        if options is None:
            _LOG.info(
                "the login is off (login.ha_url is empty): each browser at an "
                "allowed address has the rights of the operator"
            )
        else:
            self._auth = HaAuth(ctx.config.ha_url)
            self.sessions = Sessions(ctx.db)
            await self.sessions.load()
            self._watcher = asyncio.create_task(self._watch(), name="login-watch")
            _LOG.info(
                "the login is on: people sign in with HA at %s and open the UI at %s",
                options.ha_origin,
                ", ".join(options.ui_origins.values()),
            )
        self._options = options
        self._ctx = ctx

    async def stop(self) -> None:
        """Refuse each request again. Store the last use of the sessions."""
        self._ctx = None
        task, self._watcher = self._watcher, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        sessions, self.sessions = self.sessions, None
        self._attempts = _Attempts()
        if sessions is not None:
            await sessions.store_seen()

    def people(self) -> list[Person]:
        """The people who are signed in. Empty when the login is off."""
        return [] if self.sessions is None else self.sessions.people()

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return [
            web.get(LOGIN_PATH, self._page),
            web.post(LOGIN_PATH, self._begin),
            web.get(CALLBACK_PATH, self._callback),
            web.post(LOGOUT_PATH, self._logout),
            web.get(SESSION_PATH, self._show),
            web.get(SESSIONS_PATH, self._list),
            web.delete(SESSIONS_PATH + "/{session_id}", self._end),
        ]

    # ------------------------------------------------------------ the check

    @web.middleware
    async def middleware(
        self, request: web.Request, handler: Handler
    ) -> web.StreamResponse:
        """Refuse a request with no session, if its route needs one."""
        resource = request.match_info.route.resource
        if resource is not None and resource.canonical in self._open:
            return await handler(request)
        if self._ctx is None:
            raise ApiError(503, "not_ready", "the app is starting or stopping")
        if self._options is not None and _from_other_origin(request):
            raise ApiError(403, "foreign_origin", "the request comes from another page")
        try:
            with self.enter(request):
                return await handler(request)
        except LoginRequiredError:
            if _is_page_load(request):
                target = safe_next(str(request.rel_url))
                return _redirect(f"{LOGIN_PATH}?next={quote(target, safe='/')}")
            # The hint is for a program that knows only the address of hagent
            # (``outside/discovery``). It is the first answer that it gets.
            msg = (
                "sign in to hagent. A program outside hagent starts at /llms.txt, "
                "with no sign-in"
            )
            raise ApiError(401, "login_required", msg) from None

    @contextmanager
    def enter(self, request: web.Request) -> Iterator[None]:
        """Check the session of the request, and hold the request during the
        block. Raise ``LoginRequiredError``. The person is then in
        ``person_of(request)``. Do nothing when the login is off."""
        if self._ctx is None:
            msg = "the login does not run"
            raise LoginRequiredError(msg)
        if self._options is None:
            yield
            return
        session = self._session(request)
        if session is None or self.sessions is None:
            msg = "the request has no session"
            raise LoginRequiredError(msg)
        request[PERSON] = session.person
        request[_SESSION] = session.key
        with self.sessions.hold(session, request):
            yield

    def _session(self, request: web.BaseRequest) -> Session | None:
        value = _cookie(request, SESSION_COOKIE)
        if value is None or self.sessions is None:
            return None
        return self.sessions.find(value)

    # ------------------------------------------------------------ the routes

    def _on(self) -> LoginOptions | None:
        """The options, or ``None`` when the login is off."""
        if self._ctx is None:
            raise ApiError(503, "not_ready", "the app is starting or stopping")
        return self._options

    async def _page(self, request: web.Request) -> web.Response:
        """``GET api/login``: the page with the button."""
        options = self._on()
        next_path = safe_next(request.query.get("next"))
        if options is None or self._session(request) is not None:
            return _redirect(next_path)
        if _ui_origin(request, options) is None:
            return _other_address(options)
        return pages.login_page(next_path, options.ha_origin)

    async def _begin(self, request: web.Request) -> web.Response:
        """``POST api/login``: go to the login page of HA."""
        options = self._on()
        if options is None:
            raise ApiError(409, "login_off", "the login is off")
        ui_origin = _ui_origin(request, options)
        # The Origin guard compared the host of Origin only. The scheme shows a
        # browser on plain HTTP, which would drop the cookies.
        if ui_origin is None or not from_origins(request, {ui_origin}):
            return _other_address(options)
        next_path = safe_next((await request.post()).get("next"))
        value, attempt = self._attempts.new(next_path, ui_origin)
        response = _redirect(
            authorize_url(options.ha_origin, ui_origin, attempt.state, attempt.verifier)
        )
        _set_cookie(response, ATTEMPT_COOKIE, value, ATTEMPT_SECONDS)
        return response

    async def _callback(self, request: web.Request) -> web.Response:
        """``GET api/login/callback``: HA sends the browser here with a code."""
        options = self._on()
        if options is None:
            return _redirect("/")
        cookie = _cookie(request, ATTEMPT_COOKIE)
        ui_origin = _ui_origin(request, options)
        code = request.query.get("code", "")
        attempt = None
        if cookie is not None and ui_origin is not None and _CODE.fullmatch(code):
            # One use, also when the next steps fail.
            state = request.query.get("state", "")
            attempt = self._attempts.use(cookie, state, ui_origin)
        if attempt is None or ui_origin is None:
            return pages.login_page(
                "/",
                options.ha_origin,
                error="This login is not open any more. Sign in again.",
                status=400,
            )
        auth, sessions = self._auth, self.sessions
        assert auth is not None  # noqa: S101 - set with the options
        assert sessions is not None  # noqa: S101 - set with the options
        try:
            person = await auth.person(code, ui_origin, attempt.verifier)
        except HaLoginError as err:
            _LOG.warning("a login from %s failed: %s", client_of(request), err)
            refused = isinstance(err, HaRefusedError)
            response = pages.login_page(
                attempt.next_path,
                options.ha_origin,
                error=(
                    "Home Assistant refused the login."
                    if refused
                    else "Home Assistant does not answer. Try again."
                ),
                status=403 if refused else 502,
            )
            _drop_cookie(response, ATTEMPT_COOKIE)
            return response
        old = self._session(request)
        device = device_name(request.headers.get("User-Agent", ""))
        value = await sessions.create(person, device)
        if old is not None:
            await sessions.end([old], keep=request)
        _LOG.info("the HA user %s signed in from %s", person.id, client_of(request))
        response = _redirect(attempt.next_path)
        _set_cookie(response, SESSION_COOKIE, value, int(MAX_SECONDS))
        _drop_cookie(response, ATTEMPT_COOKIE)
        return response

    async def _logout(self, request: web.Request) -> web.Response:
        """``POST api/logout``: end the session of this browser."""
        session = self._session(request)
        if session is not None and self.sessions is not None:
            await self.sessions.end([session], keep=request)
            _LOG.info("the HA user %s signed out", session.person.id)
        response = json_response({})
        _drop_cookie(response, SESSION_COOKIE)
        return response

    async def _list(self, request: web.Request) -> web.Response:
        """``GET api/sessions``: the sessions of each person (TASK-293.14). Each
        person has the rights of the operator, so the list is not of one person."""
        found = [] if self.sessions is None else self.sessions.live()
        key = session_of(request)
        return json_response(
            {
                "sessions": [
                    {
                        "id": s.id,
                        "person": {"id": s.person.id, "name": s.person.name},
                        "device": s.device,
                        "created_at": _time(s.created_at),
                        "used_at": _time(s.seen_at),
                        "current": s.key == key,
                    }
                    for s in found
                ]
            },
            headers={"Cache-Control": "no-store"},
        )

    async def _end(self, request: web.Request) -> web.Response:
        """``DELETE api/sessions/{session_id}``: end a session and its open
        requests, but not this request."""
        sessions, ident = self.sessions, request.match_info["session_id"]
        live = [] if sessions is None else sessions.live()
        found = next((s for s in live if s.id == ident), None)
        if sessions is None or found is None:
            raise ApiError(404, "not_found", "no session with this ID")
        own = found.key == session_of(request)
        by = person_of(request)
        await sessions.end([found], keep=request)
        _LOG.info(
            "the HA user %s ended a session of the HA user %s",
            None if by is None else by.id,
            found.person.id,
        )
        response = json_response({})
        if own:
            _drop_cookie(response, SESSION_COOKIE)
        return response

    async def _show(self, request: web.Request) -> web.Response:
        """``GET api/session``: the person of the session, and the build of
        the app (TASK-285). The middleware admits no caller without a
        session when the login is on."""
        person = person_of(request)
        return json_response(
            {
                "login": self._options is not None,
                "person": (
                    None if person is None else {"id": person.id, "name": person.name}
                ),
                "build": asdict(self._build),
            },
            headers={"Cache-Control": "no-store"},
        )

    # ------------------------------------------------------------ the users

    async def _watch(self) -> None:
        """End old sessions, and the sessions of users that HA removed or
        turned off."""
        while True:
            await asyncio.sleep(WATCH_SECONDS)
            try:
                if self.sessions is not None:
                    await self.sessions.sweep()
                    for follower in self.followers:
                        await follower.sweep()
                await self.check_users()
            except Exception:
                _LOG.exception("the check of the sessions failed")

    async def check_users(self) -> None:
        """Compare the sessions and the followers with the user list of HA. Each
        stays when HA is down or gives no list."""
        ctx, sessions = self._ctx, self.sessions
        if ctx is None or sessions is None:
            return
        if not len(sessions) and not any(len(f) for f in self.followers):
            return
        if not ctx.ha.connected:
            return
        asked_at = sessions.now()
        try:
            names = active_users(await ctx.ha.command({"type": USERS_COMMAND}))
            fault = "the answer is not a list of users"
        except (HAError, TimeoutError) as err:
            names, fault = None, str(err)
        if names is None:
            if not self._users_fault:
                _LOG.warning(
                    "cannot read the users of HA (%s): a session of a removed "
                    "user stays open until this works. The HA user of the app "
                    "must be an administrator",
                    fault,
                )
            self._users_fault = True
            return
        self._users_fault = False
        ended = await sessions.match_users(names, asked_at)
        if ended:
            _LOG.info("ended %d sessions of users that HA removed or turned off", ended)
        ended = 0
        for follower in self.followers:
            ended += await follower.match_users(names, asked_at)
        if ended:
            _LOG.info(
                "ended the access of %d programs whose person is no HA user now",
                ended,
            )


def _time(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds")


def _from_other_origin(request: web.Request) -> bool:
    """True for an API request that a page of another origin started. The
    Origin guard checked a request with an ``Origin`` header."""
    if "Origin" in request.headers:
        return False
    site = request.headers.get("Sec-Fetch-Site")
    return (
        site is not None
        and site.strip().lower() not in _OWN_SITE
        and (
            request.path.startswith("/api/")
            or request.rel_url.raw_path.startswith("/api/")
        )
    )


def _is_page_load(request: web.Request) -> bool:
    """True when the browser opens a page of the UI."""
    if request.method != "GET" or request.path.startswith("/api/"):
        return False
    mode = request.headers.get("Sec-Fetch-Mode")
    if mode is not None:
        return mode.strip().lower() == "navigate"
    return "text/html" in request.headers.get("Accept", "")


def _ui_origin(request: web.Request, options: LoginOptions) -> str | None:
    """The ``https`` origin of the UI that the browser uses."""
    return options.ui_origins.get(request.headers.get("Host", "").lower())


def _other_address(options: LoginOptions) -> web.Response:
    return pages.other_address_page(
        list(options.ui_origins.values()), options.ha_origin
    )


def _redirect(location: str) -> web.Response:
    return web.Response(
        status=303,
        headers={
            "Location": location,
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )


def _set_cookie(response: web.Response, name: str, value: str, seconds: int) -> None:
    # SameSite=Lax: the return from HA is a page load that another site starts.
    response.set_cookie(
        name,
        value,
        max_age=seconds,
        path="/",
        secure=True,
        httponly=True,
        samesite="Lax",
    )


def _drop_cookie(response: web.Response, name: str) -> None:
    # A browser refuses a "__Host-" cookie with no Secure, also a deletion.
    response.del_cookie(name, path="/", secure=True, httponly=True, samesite="Lax")
