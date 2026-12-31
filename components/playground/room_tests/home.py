"""The playground of the room tests, for a program: its people, its connected program,
its agents and its rooms. Each function uses an API that a person or a program uses.

The login of the app is on. So each person has a name, and a program can connect. The
app gives a session only at an ``https`` address. ``HOST`` is this address: no network
has the name, and this program sends it in the header ``Host`` to 127.0.0.1.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp
from play import MACHINES, Playground

HOST = "rooms.playground.invalid"
CLI = "/hagent/bin/hagent-cli"
# The most seconds for one step of the set-up.
STEP_SECONDS = 90
NO_LOGIN = 401
ATTEMPT, SESSION = "__Host-Http-hagent_login", "__Host-Http-hagent_session"

type Json = dict[str, Any]


class RefusedError(Exception):
    """hagent or Home Assistant refused a request."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(f"HTTP {status}: {text[:300]}")
        self.status = status


def until[T](
    check: Callable[[], T | None], what: str, seconds: float = STEP_SECONDS
) -> T:
    """The first true value of the check."""
    end = time.monotonic() + seconds
    while not (found := check()):
        if time.monotonic() > end:
            msg = f"no {what} after {seconds:.0f} s"
            raise TimeoutError(msg)
        time.sleep(0.3)
    return found


def request(
    port: int, method: str, path: str, body: Any = None, **headers: str
) -> tuple[int, http.client.HTTPMessage, str]:
    """One request to a port of the playground. A text goes as a form."""
    given = {"Host": f"{HOST}:{port}", "X-Hagent-UI": "1"}
    form = isinstance(body, str)
    given["Content-Type"] = (
        "application/x-www-form-urlencoded" if form else "application/json"
    )
    given |= {k.replace("_", "-"): v for k, v in headers.items()}
    data = body if form or body is None else json.dumps(body)
    line = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        line.request(method, path, data, given)
        answer = line.getresponse()
        return answer.status, answer.headers, answer.read().decode()
    finally:
        line.close()


def _cookie(found: tuple[int, http.client.HTTPMessage, str], name: str) -> str:
    """The cookie that an answer sets."""
    status, headers, text = found
    for value in headers.get_all("Set-Cookie", []):
        if value.startswith(f"{name}="):
            return str(value.partition(";")[0])
    raise RefusedError(status, f"no cookie {name}: {text}")


def _json(found: tuple[int, http.client.HTTPMessage, str]) -> Any:
    status, _, text = found
    if status >= 400:  # noqa: PLR2004 - each HTTP error
        raise RefusedError(status, text)
    return json.loads(text) if text else None


class Home:
    """The playground after the set-up of ``open``."""

    def __init__(self, playground: Playground) -> None:
        self.playground = replace(playground, host=HOST)
        self.sessions: dict[str, str] = {}  # The cookie of each person.
        self._token = ""
        self._played: dict[str, str] = {}  # The container of each played agent.

    # ------------------------------------------------------------- the requests

    def app(self, path: str, method: str = "GET", body: Any = None) -> Any:
        """A request in the name of the first person."""
        return self.of(next(iter(self.sessions)), path, method, body)

    def of(self, person: str, path: str, method: str = "GET", body: Any = None) -> Any:
        cookie, port = self.sessions[person], self.playground.port
        return _json(request(port, method, f"/api/{path}", body, Cookie=cookie))

    def ha(self, path: str, body: Any) -> Any:
        port, bearer = self.playground.ha_port, f"Bearer {self._token}"
        return _json(request(port, "POST", path, body, Authorization=bearer))

    async def _orders(self, orders: list[Json]) -> list[Any]:
        """The answers of Home Assistant to commands on its WebSocket."""
        url = f"{self.playground.ha_url}/api/websocket"
        async with aiohttp.ClientSession() as http_, http_.ws_connect(url) as line:
            await line.receive_json()
            await line.send_json({"type": "auth", "access_token": self._token})
            await line.receive_json()
            found = []
            for number, order in enumerate(orders, 1):
                await line.send_json({"id": number, **order})
                answer = await line.receive_json()
                if not answer.get("success"):
                    raise RefusedError(400, f"{order['type']}: {answer.get('error')}")
                found.append(answer["result"])
            return found

    # --------------------------------------------------------------- the set-up

    def open(self, people: list[str]) -> None:
        """Turn the login on, and sign the people in."""
        inside = self.playground.output
        read = ("exec", "-T", "hagentd", "cat", "/playground/secrets/ha_token")
        self._token = inside(*read).strip()
        ha = self.playground.address(self.playground.ha_port)
        inside("exec", "-T", "hagentd", "sh", "-c", f"printf %s '{ha}' > /data/login")
        self.playground.compose("restart", "hagentd", quiet=True)
        until(self._asks_for_login, "app with a login")
        for name in people:
            self.sessions[name] = self._sign_in(name)
        until(lambda: self._try("machine/new"), "machines")

    def _asks_for_login(self) -> bool:
        try:
            port = self.playground.port
            return request(port, "GET", "/api/settings")[0] == NO_LOGIN
        except OSError, http.client.HTTPException:
            return False

    def _try(self, path: str) -> Any:
        try:
            return self.app(path)
        except RefusedError:
            return None

    def _sign_in(self, name: str) -> str:
        """Make a user of Home Assistant and sign in with it, as a browser does. The
        result is the cookie of the session."""
        login = {"username": name.lower(), "password": secrets.token_urlsafe(24)}
        (made,) = asyncio.run(
            self._orders([{"type": "config/auth/create", "name": name}])
        )
        kind = "config/auth_provider/homeassistant/create"
        create = {"type": kind, "user_id": made["user"]["id"], **login}
        asyncio.run(self._orders([create]))
        port = self.playground.port
        origin = self.playground.address(port)
        found = request(port, "POST", "/api/login", "next=/", Origin=origin)
        attempt, place = _cookie(found, ATTEMPT), found[1].get("Location", "")
        query = {k: v[0] for k, v in parse_qs(urlsplit(place).query).items()}
        keep = ("client_id", "redirect_uri", "code_challenge", "code_challenge_method")
        start = {"handler": ["homeassistant", None], **{k: query[k] for k in keep}}
        flow = self.ha("/auth/login_flow", start)["flow_id"]
        answer = {"client_id": query["client_id"], **login}
        code = self.ha(f"/auth/login_flow/{flow}", answer)["result"]
        back = urlencode({"code": code, "state": query["state"]})
        path = f"/api/login/callback?{back}"
        return _cookie(request(port, "GET", path, Cookie=attempt), SESSION)

    # --------------------------------------------------------------- the agents

    def new_agent(self, name: str, brief: str, more: Mapping[str, Any]) -> str:
        """Make an agent and wait until its machine runs. ``more`` has other fields of
        its definition."""
        image = self.app("machine/new")["image"]
        check = self.app("machine/image/check", "POST", {"url": image})
        base = self.app("agents/defaults")["definition"]
        fields = {"kind": "machine", "name": name, "operator_instructions": brief}
        body = {
            "definition": {**base, **fields, **more},
            "image": {"url": check["address"], "sha256": check["sha256"]},
        }
        agent = str(self.app("machine/agents", "POST", body)["id"])
        route = f"agents/{agent}/machine/state"

        def runs() -> bool:
            now = self.app(route)
            if now["failed"]:
                # The machine of a deleted agent is free only after some seconds.
                with contextlib.suppress(RefusedError):
                    self.app(route, "POST", {"action": "start"})
            return bool(now["state"] == "running")

        until(runs, f"machine of {name} that runs")
        return agent

    def delete_agent(self, agent: str) -> None:
        self.app(f"agents/{agent}", "DELETE")

    def played_agent(self, name: str) -> str:
        """Make an agent that only the script moves: its machine is stopped. The result
        is its ID."""
        agent = self.new_agent(name, "The script of the room tests plays you.", {})
        slot = until(lambda: self._slot(agent), f"machine of {name}")
        route = f"agents/{agent}/machine/state"
        self.app(route, "POST", {"action": "stop"})
        until(lambda: self.app(route)["state"] == "stopped", f"stop of {name}")
        self._played[agent] = slot
        # The members of a room see who hears it.
        self.play(agent, "room", "hearing", "on")
        return agent

    def _slot(self, agent: str) -> str | None:
        for slot in MACHINES:
            script = f"{CLI} self get --json 2>/dev/null || true"
            if agent in self.playground.output("exec", "-T", slot, "sh", "-c", script):
                return slot
        return None

    def play(self, agent: str, *words: str) -> str:
        """Run hagent-cli in the name of a played agent."""
        return self.playground.output("exec", "-T", self._played[agent], CLI, *words)

    # --------------------------------------------------- the connected program

    def program(self, name: str, agent: str, text: str) -> None:
        """Connect a program, and send its message to the agent."""
        access = {"name": name, "agents": [agent], "permissions": ["message"]}
        token = self.app("programs/tokens", "POST", access | {"days": 1})["token"]
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "send_message",
                "arguments": {"agent": agent, "text": text},
            },
        }
        port = self.playground.port
        bearer = f"Bearer {token}"
        found = _json(request(port, "POST", "/mcp", call, Authorization=bearer))
        if "error" in found or found["result"].get("isError"):
            raise RefusedError(400, json.dumps(found))
