"""hagent as an OAuth 2.1 authorization server for outside programs (TASK-274.1).

A program asks for access in the browser of a person. The login of hagent says
who the person is, and the consent page asks which agents and which permissions
the program gets. HA only confirms the person: the app never takes, gives or
passes on a token of HA.

Standards: OAuth 2.1 with PKCE (``S256`` only), RFC 8414 (metadata), RFC 9728
(metadata of the MCP endpoint), RFC 8707 (``resource``), RFC 9207 (``iss``), RFC
7009 (revocation), RFC 8628 (short code), and client ID metadata documents.

**Two steps of one request.** ``GET /oauth/authorize`` checks the client and
keeps the request in memory. ``POST /api/oauth/consent`` holds only its ID, so a
form cannot change the client or the return address. The path starts with
``/api/``, so the Origin guard covers it. A request belongs to the person who
opened the page.

**The issuer** is the ``https`` origin of the UI from the options that has the
``Host`` of the request. An unknown ``Host`` gets no answer.

A fault before the client and the return address are known shows a page. A later
one goes back to the program.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, NoReturn
from urllib.parse import urlencode, urlsplit

from aiohttp import web

from hagent_app.common.people import person_of
from hagent_app.http.errors import ApiError, json_response
from hagent_app.ingress.origin import from_origins
from hagent_app.login.sessions import key_of
from hagent_app.outside import pages
from hagent_app.outside.access import (
    ACCESS_SECONDS,
    MESSAGE,
    PERMISSIONS,
    READ,
    Accesses,
    Tokens,
    TooFastError,
    TooManyError,
)
from hagent_app.outside.clients import (
    CLI,
    Client,
    ClientError,
    Clients,
    is_loopback,
    usable_uri,
)

if TYPE_CHECKING:
    from hagent_app.common.people import Person

_LOG = logging.getLogger(__name__)

AUTHORIZE_PATH: Final = "/oauth/authorize"
DEVICE_PAGE_PATH: Final = "/oauth/device"
CONSENT_PATH: Final = "/api/oauth/consent"
TOKEN_PATH: Final = "/oauth/token"  # noqa: S105 - a path
REVOKE_PATH: Final = "/oauth/revoke"
DEVICE_PATH: Final = "/oauth/device_authorization"
MCP_PATH: Final = "/mcp"
WELL_KNOWN: Final = "/.well-known/{tail}"
RESOURCE_TAIL: Final = "oauth-protected-resource"
SERVER_TAIL: Final = "oauth-authorization-server"
# These check their caller themselves: a program has no session.
OPEN_ROUTES: Final = (WELL_KNOWN, TOKEN_PATH, REVOKE_PATH, DEVICE_PATH)

DEVICE_GRANT: Final = "urn:ietf:params:oauth:grant-type:device_code"
ASK_SECONDS: Final = 1800.0
CODE_SECONDS: Final = 60.0
DEVICE_SECONDS: Final = 900.0
DEVICE_INTERVAL: Final = 5
# For each person: a full table drops the oldest one.
MAX_ASKS: Final = 100
MAX_CODES: Final = 100
# For all callers: a full table takes no new one. So a caller with no secret cannot
# drop the short code of a person.
MAX_DEVICES: Final = 1000
# No vowels and no digits: no words, and no letters that look the same.
_LETTERS: Final = "BCDFGHJKLMNPQRSTVWXZ"
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_STATE = re.compile(r"[\x20-\x7e]{0,1000}")
NO_STORE: Final = {"Cache-Control": "no-store", "Pragma": "no-cache"}

# The live agents (ID, name), for the consent page.
type AgentNames = Callable[[], Awaitable[Sequence[tuple[str, str]]]]


class OAuthError(Exception):
    """An error with a code of the standards."""

    def __init__(self, code: str, text: str = "") -> None:
        super().__init__(text or code)
        self.code = code
        self.text = text


@dataclass(slots=True)
class _Ask:
    """A request that waits for the person."""

    id: str
    client: Client
    origin: str
    wanted: tuple[str, ...]
    expires: float
    # The code flow.
    redirect_uri: str = ""
    challenge: str = ""
    state: str | None = None
    # The short code of a device.
    device: _Device | None = None
    person_id: str = ""


@dataclass(slots=True)
class _Code:
    client_id: str
    redirect_uri: str
    challenge: str
    origin: str
    person: Person
    program: str
    agents: frozenset[str]
    permissions: frozenset[str]
    expires: float
    # The access that the code gave. A second use ends it.
    access_id: str | None = None
    used: bool = False
    copied: bool = False


@dataclass(slots=True)
class _Device:
    user_code: str
    client: Client
    origin: str
    wanted: tuple[str, ...]
    expires: float
    polled_at: float = field(default=float("-inf"))
    denied: bool = False
    grant: _Code | None = None


class OAuthServer:
    """The routes. ``origin_for`` gives the ``https`` origin of a request, or
    ``None``. ``on`` is false when the login is off."""

    def __init__(
        self,
        accesses: Callable[[], Accesses],
        origin_for: Callable[[web.Request], str | None],
        agents: AgentNames,
        clients: Clients | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._accesses = accesses
        self._origin_for = origin_for
        self._agents = agents
        self._clients = clients or Clients()
        self._clock = clock
        self._asks: dict[str, _Ask] = {}
        self._codes: dict[str, _Code] = {}
        self._devices: dict[str, _Device] = {}

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get("/.well-known/{tail:.*}", self._well_known),
            web.get(AUTHORIZE_PATH, self._authorize),
            web.get(DEVICE_PAGE_PATH, self._device_page),
            web.post(CONSENT_PATH, self._consent),
            web.post(TOKEN_PATH, self._token),
            web.post(REVOKE_PATH, self._revoke),
            web.post(DEVICE_PATH, self._device),
        ]

    # ------------------------------------------------------------ metadata

    async def _well_known(self, request: web.Request) -> web.Response:
        """The two documents. Each other name is a JSON 404: a program probes
        several names, and the UI must not answer with its start page."""
        origin = self._origin_for(request)
        tail = request.match_info["tail"]
        if origin is None:
            raise ApiError(404, "not_found", "no such document")
        if tail in {RESOURCE_TAIL, f"{RESOURCE_TAIL}{MCP_PATH}"}:
            return json_response(
                {
                    "resource": origin + MCP_PATH,
                    "authorization_servers": [origin],
                    "scopes_supported": [MESSAGE, READ],
                    "bearer_methods_supported": ["header"],
                    "resource_name": "hagent",
                },
                headers=NO_STORE,
            )
        if tail == SERVER_TAIL:
            return json_response(
                {
                    "issuer": origin,
                    "authorization_endpoint": origin + AUTHORIZE_PATH,
                    "token_endpoint": origin + TOKEN_PATH,
                    "revocation_endpoint": origin + REVOKE_PATH,
                    "device_authorization_endpoint": origin + DEVICE_PATH,
                    "scopes_supported": list(PERMISSIONS),
                    "response_types_supported": ["code"],
                    "response_modes_supported": ["query"],
                    "grant_types_supported": [
                        "authorization_code",
                        "refresh_token",
                        DEVICE_GRANT,
                    ],
                    "token_endpoint_auth_methods_supported": ["none"],
                    "revocation_endpoint_auth_methods_supported": ["none"],
                    "code_challenge_methods_supported": ["S256"],
                    "client_id_metadata_document_supported": True,
                    "authorization_response_iss_parameter_supported": True,
                },
                headers=NO_STORE,
            )
        raise ApiError(404, "not_found", "no such document")

    # ------------------------------------------------------------ the request

    async def _authorize(  # noqa: PLR0911 - one answer for each check
        self, request: web.Request
    ) -> web.Response:
        """``GET /oauth/authorize``: check the request, then ask the person."""
        origin = self._origin_for(request)
        person = person_of(request)
        if origin is None or person is None:
            return _off()
        if not _opened(request):
            return pages.message_page("Open this page in a tab.", error=True)
        query = request.query
        if any(len(query.getall(name)) > 1 for name in query):
            return pages.message_page("The program sent a bad request.", error=True)
        try:
            client = await self._clients.find(query.get("client_id", ""))
        except ClientError as err:
            return pages.message_page(str(err), error=True)
        redirect_uri = query.get("redirect_uri", "")
        if not usable_uri(redirect_uri) or not client.accepts(redirect_uri):
            return pages.message_page(
                "The return address does not belong to the program.", error=True
            )
        state = query.get("state")
        if state is not None and not _STATE.fullmatch(state):
            return pages.message_page("The program sent a bad request.", error=True)
        try:
            challenge = _check_code_flow(query)
            _check_resource(query.get("resource"), origin)
            wanted = _wanted(query.get("scope"))
        except OAuthError as err:
            back = _back(
                redirect_uri,
                state,
                origin,
                {"error": err.code, "error_description": err.text},
            )
            if is_loopback(redirect_uri):
                return back
            # Nobody allowed this program yet, and anybody can publish one: hagent
            # must not send the person to its page by itself.
            return pages.message_page(
                "The program sent a bad request.",
                error=True,
                link=back.headers["Location"],
            )
        ask = _Ask(
            id=secrets.token_urlsafe(24),
            client=client,
            origin=origin,
            wanted=wanted,
            expires=self._clock() + ASK_SECONDS,
            redirect_uri=redirect_uri,
            challenge=challenge,
            state=state,
            person_id=person.id,
        )
        self._keep_ask(ask)
        return await self._ask_person(ask, person)

    async def _device_page(self, request: web.Request) -> web.Response:
        """``GET /oauth/device``: the person types the short code."""
        origin = self._origin_for(request)
        person = person_of(request)
        if origin is None or person is None:
            return _off()
        if not _opened(request):
            return pages.message_page("Open this page in a tab.", error=True)
        typed = request.query.get("user_code")
        if not typed:
            return pages.code_page()
        wanted = _user_code(typed)
        now = self._clock()
        device = next(
            (
                d
                for d in self._devices.values()
                if hmac.compare_digest(d.user_code, wanted)
                and d.expires > now
                and d.origin == origin
                and d.grant is None
                and not d.denied
            ),
            None,
        )
        if device is None:
            return pages.code_page(error="hagent does not know this code.")
        ask = _Ask(
            id=secrets.token_urlsafe(24),
            client=device.client,
            origin=origin,
            wanted=device.wanted,
            expires=device.expires,
            device=device,
            person_id=person.id,
        )
        self._keep_ask(ask)
        return await self._ask_person(ask, person)

    def _keep_ask(self, ask: _Ask) -> None:
        _drop_old(self._asks, self._clock())
        mine = [k for k, a in self._asks.items() if a.person_id == ask.person_id]
        for ident in mine[: max(0, len(mine) - MAX_ASKS + 1)]:
            del self._asks[ident]
        self._asks[ask.id] = ask

    async def _ask_person(
        self,
        ask: _Ask,
        person: Person,
        error: str | None = None,
        chosen: Collection[str] = (),
    ) -> web.Response:
        uri = ask.redirect_uri
        code = ask.device.user_code if ask.device is not None else None
        return pages.consent_page(
            pages.Ask(
                id=ask.id,
                program=ask.client.name,
                client=ask.client.id,
                proof=ask.client.host,
                place=urlsplit(uri).netloc if uri else None,
                local=bool(uri) and is_loopback(uri),
                code=None if code is None else f"{code[:4]}-{code[4:]}",
                person=person.name,
                wanted=ask.wanted,
                agents=await self._agents(),
                chosen=chosen,
            ),
            error=error,
        )

    # ------------------------------------------------------------ the answer

    async def _consent(  # noqa: PLR0911 - one answer for each check
        self, request: web.Request
    ) -> web.Response:
        """``POST /api/oauth/consent``: the decision of the person."""
        person = person_of(request)
        if self._origin_for(request) is None or person is None:
            return _off()
        try:
            form = await request.post()
        except (LookupError, ValueError) as err:
            raise ApiError(400, "bad_request", "the form is not a text") from err
        ident = str(form.get("request", ""))
        ask = self._asks.get(ident)
        if (
            ask is None
            or ask.expires <= self._clock()
            or ask.person_id != person.id
            or ask.origin != self._origin_for(request)
        ):
            return pages.message_page(
                "This request is not open any more. Start again in the program.",
                error=True,
            )
        if form.get("decision") != "allow":
            del self._asks[ident]
            if ask.device is not None:
                ask.device.denied = True
                return pages.message_page("The program got no access.")
            return _back(
                ask.redirect_uri,
                ask.state,
                ask.origin,
                {"error": "access_denied", "error_description": "the person said no"},
            )
        known = {ident for ident, _name in await self._agents()}
        agents = frozenset(str(v) for v in form.getall("agent", [])) & known
        permissions = frozenset(
            str(v) for v in form.getall("permission", [])
        ) & frozenset(PERMISSIONS)
        if not agents or not permissions:
            # Exactly the choice of the person, not the wish of the program again.
            ask.wanted = tuple(p for p in PERMISSIONS if p in permissions)
            return await self._ask_person(
                ask, person, "Choose at least one agent and one permission.", agents
            )
        if self._asks.pop(ident, None) is None:
            return pages.message_page("This request has an answer.", error=True)
        code = _Code(
            client_id=ask.client.id,
            redirect_uri=ask.redirect_uri,
            challenge=ask.challenge,
            origin=ask.origin,
            person=person,
            program=ask.client.name,
            agents=agents,
            permissions=permissions,
            expires=self._clock() + CODE_SECONDS,
        )
        _LOG.info(
            "the HA user %s connects the program %s to %d agents",
            person.id,
            ask.client.id,
            len(agents),
        )
        if ask.device is not None:
            if ask.device.grant is not None or ask.device.denied:
                return pages.message_page("This code has an answer.", error=True)
            ask.device.grant = code
            return pages.message_page(
                "The program has access. You can close this page."
            )
        value = secrets.token_urlsafe(32)
        _drop_old(self._codes, self._clock())
        while len(self._codes) >= MAX_CODES:
            del self._codes[next(iter(self._codes))]
        self._codes[key_of(value)] = code
        return _back(ask.redirect_uri, ask.state, ask.origin, {"code": value})

    # ------------------------------------------------------------ the tokens

    async def _token(self, request: web.Request) -> web.Response:
        """``POST /oauth/token``."""
        try:
            origin = self._program_origin(request)
            form = await _form(request)
            match form.get("grant_type"):
                case "authorization_code":
                    tokens = await self._from_code(form, origin)
                case "refresh_token":
                    _check_resource(form.get("resource"), origin)
                    found = await self._accesses().refresh(
                        form.get("refresh_token", ""), form.get("client_id", "")
                    )
                    tokens = found or _no("invalid_grant", "ask the person again")
                case str() as kind if kind == DEVICE_GRANT:
                    tokens = await self._from_device(form, origin)
                case _:
                    _no("unsupported_grant_type")
        except OAuthError as err:
            return _refuse(err)
        except TooManyError as err:
            return _refuse(OAuthError("invalid_grant", str(err)))
        except TooFastError:
            # Not "invalid_grant": the program must keep its refresh token.
            return _refuse(OAuthError("slow_down", "too many new tokens"), 429)
        return json_response(
            {
                "access_token": tokens.access_token,
                "token_type": "Bearer",
                "expires_in": int(ACCESS_SECONDS),
                "refresh_token": tokens.refresh_token,
                "scope": " ".join(sorted(tokens.access.permissions)),
            },
            headers=NO_STORE,
        )

    def _program_origin(self, request: web.Request) -> str:
        """The origin of a request of a program. A page of a browser is no
        program: it sends another ``Origin``."""
        origin = self._origin_for(request)
        if origin is None or not from_origins(request, {origin}):
            raise OAuthError("invalid_request", "use the https address of hagent")
        return origin

    async def _from_code(self, form: Mapping[str, str], origin: str) -> Tokens:
        code = self._codes.get(key_of(form.get("code", "")))
        if code is None:
            raise OAuthError("invalid_grant", "the code is not known")
        if code.used:
            # Somebody else has the code too.
            code.copied = True
            if code.access_id is not None:
                await self._accesses().end([code.access_id])
            raise OAuthError("invalid_grant", "the code was used")
        # One use, also when a check fails.
        code.used = True
        verifier = form.get("code_verifier", "")
        if (
            code.expires <= self._clock()
            or code.origin != origin
            or code.client_id != form.get("client_id")
            or code.redirect_uri != form.get("redirect_uri", code.redirect_uri)
            or not _VERIFIER.fullmatch(verifier)
            or not hmac.compare_digest(_challenge(verifier), code.challenge)
        ):
            raise OAuthError("invalid_grant", "the code does not match the request")
        _check_resource(form.get("resource"), origin)
        return await self._connect(code)

    async def _connect(self, code: _Code) -> Tokens:
        tokens = await self._accesses().connect(
            code.person,
            code.program,
            client_id=code.client_id,
            origin=code.origin,
            agents=code.agents,
            permissions=code.permissions,
        )
        code.access_id = tokens.access.id
        if code.copied:
            # The second use came during the first one.
            await self._accesses().end([tokens.access.id])
            raise OAuthError("invalid_grant", "the code was used")
        return tokens

    async def _revoke(self, request: web.Request) -> web.Response:
        """``POST /oauth/revoke``: the program gives its access back. The answer
        does not tell if the token existed."""
        try:
            self._program_origin(request)
            form = await _form(request)
        except OAuthError as err:
            return _refuse(err)
        await self._accesses().end_secret(form.get("token", ""))
        return json_response({}, headers=NO_STORE)

    # ------------------------------------------------------------ short codes

    async def _device(self, request: web.Request) -> web.Response:
        """``POST /oauth/device_authorization``: a computer with no browser."""
        try:
            origin = self._program_origin(request)
            form = await _form(request)
            if form.get("client_id") != CLI:
                _no("unauthorized_client")
            wanted = _wanted(form.get("scope"))
            client = await self._clients.find(CLI)
            _drop_old(self._devices, self._clock())
            if len(self._devices) >= MAX_DEVICES:
                _no("temporarily_unavailable", "too many codes are open")
        except OAuthError as err:
            return _refuse(err)
        user_code = "".join(secrets.choice(_LETTERS) for _ in range(8))
        value = secrets.token_urlsafe(32)
        device = _Device(
            user_code, client, origin, wanted, self._clock() + DEVICE_SECONDS
        )
        self._devices[key_of(value)] = device
        shown = f"{user_code[:4]}-{user_code[4:]}"
        page = origin + DEVICE_PAGE_PATH
        return json_response(
            {
                "device_code": value,
                "user_code": shown,
                "verification_uri": page,
                "verification_uri_complete": f"{page}?user_code={shown}",
                "expires_in": int(DEVICE_SECONDS),
                "interval": DEVICE_INTERVAL,
            },
            headers=NO_STORE,
        )

    async def _from_device(self, form: Mapping[str, str], origin: str) -> Tokens:
        key = key_of(form.get("device_code", ""))
        device = self._devices.get(key)
        now = self._clock()
        if (
            device is None
            or device.origin != origin
            or form.get("client_id") != device.client.id
        ):
            raise OAuthError("invalid_grant", "the code is not known")
        if device.expires <= now:
            del self._devices[key]
            raise OAuthError("expired_token")
        if device.denied:
            del self._devices[key]
            raise OAuthError("access_denied")
        if now - device.polled_at < DEVICE_INTERVAL - 1:
            device.polled_at = now
            raise OAuthError("slow_down")
        device.polled_at = now
        if device.grant is None:
            raise OAuthError("authorization_pending")
        del self._devices[key]
        return await self._connect(device.grant)

    def forget(self) -> None:
        """Drop each open request."""
        self._asks.clear()
        self._codes.clear()
        self._devices.clear()


def _drop_old[T: (_Ask, _Code, _Device)](kept: dict[str, T], now: float) -> None:
    for old in [k for k, v in kept.items() if v.expires <= now]:
        del kept[old]


def _opened(request: web.Request) -> bool:
    """False when a script or a frame of another page asks for the page. Such a
    request has the cookie of the person when the page is on another port."""
    headers = request.headers
    return (
        "Sec-Purpose" not in headers  # A browser loads the page before a click.
        and headers.get("Sec-Fetch-Mode", "navigate") == "navigate"
        and headers.get("Sec-Fetch-Dest", "document") == "document"
    )


def _off() -> web.Response:
    return pages.message_page(
        "Programs can connect only at the https address of hagent, and only when "
        "the login is on.",
        error=True,
    )


def _user_code(text: str) -> str:
    return "".join(c for c in text.upper() if c in _LETTERS)[:8]


def _no(code: str, text: str = "") -> NoReturn:
    raise OAuthError(code, text)


def _check_code_flow(query: Mapping[str, str]) -> str:
    """The PKCE challenge of the request."""
    if query.get("response_type") != "code":
        _no("unsupported_response_type", "use response_type=code")
    challenge = query.get("code_challenge", "")
    if query.get("code_challenge_method") != "S256" or not (
        _CHALLENGE.fullmatch(challenge)
    ):
        _no("invalid_request", "PKCE with S256 is necessary")
    return challenge


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _check_resource(resource: str | None, origin: str) -> None:
    """RFC 8707: the program names the endpoint for which it wants the token."""
    if resource is None:
        return
    if resource.rstrip("/") not in {origin, origin + MCP_PATH}:
        raise OAuthError("invalid_target", "hagent is another resource")


def _wanted(scope: str | None) -> tuple[str, ...]:
    """The permissions that the consent page selects first. The person decides,
    so an unknown word is no error."""
    asked = set((scope or "").split())
    return tuple(p for p in PERMISSIONS if p in asked) or (MESSAGE, READ)


async def _form(request: web.Request) -> dict[str, str]:
    if request.content_type != "application/x-www-form-urlencoded":
        raise OAuthError("invalid_request", "the body must be a form")
    try:
        form = await request.post()
    except LookupError, ValueError:
        raise OAuthError("invalid_request", "the body is not a text") from None
    if any(len(form.getall(name)) > 1 for name in form):
        raise OAuthError("invalid_request", "a parameter came two times")
    return {k: v for k, v in form.items() if isinstance(v, str)}


def _refuse(err: OAuthError, status: int = 400) -> web.Response:
    body: dict[str, Any] = {"error": err.code}
    if err.text:
        body["error_description"] = err.text
    return json_response(body, status=status, headers=NO_STORE)


def _back(
    redirect_uri: str, state: str | None, origin: str, answer: Mapping[str, str]
) -> web.Response:
    """Send the browser back to the program."""
    values = {**answer, "iss": origin}
    if state is not None:
        values["state"] = state
    joint = "&" if "?" in redirect_uri else "?"
    return web.Response(
        status=303,
        headers={
            "Location": f"{redirect_uri}{joint}{urlencode(values)}",
            "Referrer-Policy": "no-referrer",
            **NO_STORE,
        },
    )
