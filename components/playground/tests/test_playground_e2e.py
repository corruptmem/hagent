"""The playground from end to end: the real app, UI, hagent-cli, Home Assistant and
agent, with the scripted model. ``mise run playground:test`` runs it. It needs Docker
and no model key.

One playground serves all the tests of this file, and they run in the order of the
file: the first one makes the agent that the others use. The playground has its own
name and free ports, so it can run next to another one. It is deleted at the end,
also after a failure.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import play  # the path above

LIGHT = "light.kitchen_lights"
# Not a real key. It stands in the environment of the start, as a key of a person
# does, and it must not reach any container of the scripted mode.
CANARY = "sk-canary-of-the-playground-test"
PHONE = {"width": 390, "height": 844}
WAIT_SECONDS = 60


def until[T](check: Callable[[], T], what: str, seconds: float = WAIT_SECONDS) -> T:
    """The first true value of the check."""
    end = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < end, f"no {what} after {seconds} s"
        time.sleep(0.2)
    return found


def request(
    url: str, method: str = "GET", body: object = None, token: str | None = None
) -> Any:
    headers = {"X-Hagent-UI": "1", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    call = urllib.request.Request(url, data, headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(call, timeout=60) as answer:  # noqa: S310
            text = answer.read()
    except urllib.error.HTTPError as err:
        pytest.fail(f"{method} {url} gave {err.code}: {err.read()[:500]!r}")
    return json.loads(text) if text else None


@dataclass
class World:
    playground: play.Playground
    ha_token: str
    agents: list[str] = field(default_factory=list)

    def app(self, path: str, method: str = "GET", body: object = None) -> Any:
        return request(f"{self.playground.url}/api/{path}", method, body)

    def ha(self, path: str, method: str = "GET", body: object = None) -> Any:
        url = f"{self.playground.ha_url}/api/{path}"
        return request(url, method, body, self.ha_token)

    def light(self) -> str:
        return str(self.ha(f"states/{LIGHT}")["state"])

    def switch(self, service: str) -> None:
        self.ha(f"services/light/{service}", "POST", {"entity_id": LIGHT})

    def inside(self, service: str, command: str) -> str:
        return self.playground.output("exec", "-T", service, "sh", "-c", command)

    def each(self, services: Iterable[str], command: str) -> dict[str, str]:
        """The output of a command in each of the containers, at the same time."""
        names = list(services)
        with ThreadPoolExecutor(len(names)) as pool:
            found = pool.map(lambda name: self.inside(name, command), names)
            return dict(zip(names, found, strict=True))

    def slot(self, agent: str) -> str:
        """The container of the machine of an agent."""
        for name in play.MACHINES:
            env = self.inside(name, "cat /hagent/run/env 2>/dev/null || true")
            identity = self.inside(
                name,
                "[ -S /hagent/ipc/hagent.sock ] && /hagent/bin/hagent-cli"
                " self get --json 2>/dev/null || true",
            )
            if agent in env or agent in identity:
                return name
        pytest.fail(f"no container has the agent {agent}")

    def texts(self, agent: str) -> list[str]:
        page = self.app(f"agents/{agent}/machine/chat?limit=50")
        return [
            entry["text"]
            for entry in page["entries"]
            if entry["type"] == "message"
            and entry["role"] == "agent"
            and entry["state"] == "final"
        ]

    def say(self, agent: str, text: str) -> str:
        """Send a chat message and return the answer."""
        before = len(self.texts(agent))
        self.app(f"agents/{agent}/chat/messages", "POST", {"text": text})
        until(lambda: len(self.texts(agent)) > before, f"answer to {text!r}")
        return self.texts(agent)[0]

    def run(self, agent: str, command: str) -> str:
        """The output of a command that the agent runs."""
        found = re.search(r"```\n(.*)\n```", self.say(agent, f"run: {command}"), re.S)
        assert found
        return found[1]

    def new_agent(self, name: str) -> str:
        image = self.app("machine/new")["image"]
        check = self.app("machine/image/check", "POST", {"url": image})
        base = self.app("agents/defaults")["definition"]
        fields = {"kind": "machine", "name": name, "operator_instructions": None}
        made = self.app(
            "machine/agents",
            "POST",
            {
                "definition": {**base, **fields},
                "image": {"url": check["address"], "sha256": check["sha256"]},
            },
        )
        agent = str(made["id"])
        self.agents.append(agent)
        return agent

    def output_state(self, name: str) -> str | None:
        """The state in HA of the entity with this name."""
        for state in self.ha("states"):
            if str(state["attributes"].get("friendly_name", "")).endswith(name):
                return str(state["state"])
        return None


def shot(page: Page, name: str) -> None:
    """A screenshot for a person, when PLAYGROUND_TEST_SHOTS names a folder."""
    if folder := os.environ.get("PLAYGROUND_TEST_SHOTS"):
        page.wait_for_timeout(1500)
        page.screenshot(path=Path(folder) / f"{name}.png")


def free_ports(count: int) -> int:
    """The first of ``count`` free ports in a row."""
    for first in range(18400, 28400, count):
        held = []
        try:
            for port in range(first, first + count):
                held.append(probe := socket.socket())
                probe.bind(("127.0.0.1", port))
        except OSError:
            continue
        finally:
            for probe in held:
                probe.close()
        return first
    pytest.fail("no free ports")


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    # A copy of the agent, because one test changes its source.
    source = play.configured().agent_dir
    copy = tmp_path_factory.mktemp("copy") / "agent"
    skip = shutil.ignore_patterns(".git", ".venv", "__pycache__", ".*_cache")
    shutil.copytree(source, copy, ignore=skip)
    first = free_ports(2 + play.PAGE_PORTS)
    playground = play.Playground(
        project=f"hagent-playground-test-{os.getpid()}",
        port=first,
        ha_port=first + 1,
        page_port=first + 2,
        scripted=True,
        agent_dir=copy,
    )
    playground.check()
    patch = pytest.MonkeyPatch()
    patch.setenv("HAGENT_OPENAI_API_KEY", CANARY)
    try:
        playground.build()
        started = time.monotonic()
        playground.up()
        print(f"\nstart with built images: {time.monotonic() - started:.1f} s")
        token = playground.output(
            "exec", "-T", "hagentd", "cat", "/playground/secrets/ha_token"
        )
        yield World(playground, token.strip())
    finally:
        if os.environ.get("PLAYGROUND_TEST_LOGS"):
            Path(os.environ["PLAYGROUND_TEST_LOGS"]).write_text(
                playground.output("logs", "--no-color", "--timestamps")
            )
        playground.down()
        images = [f"{playground.project}-{n}" for n in ("app", "web", "machine")]
        sudo = ["sudo"] if os.environ.get(play.SUDO) == "1" else []
        subprocess.run(  # noqa: S603 - the images of this test
            [*sudo, "docker", "image", "rm", *images], check=False, capture_output=True
        )
        patch.undo()


@pytest.fixture(scope="module")
def page() -> Iterator[Page]:
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        context = browser.new_context(
            viewport={"width": PHONE["width"], "height": PHONE["height"]},
            has_touch=True,
            is_mobile=True,
        )
        yield context.new_page()
        browser.close()


def test_a_person_makes_an_agent_and_it_switches_a_light(
    world: World, page: Page
) -> None:
    """Criteria 1, 3 and 7: in the UI, at the width of a phone."""
    world.switch("turn_on")
    page.goto(f"{world.playground.url}/agents/new/machine")
    page.get_by_label("Name", exact=True).fill("Kitchen")
    page.get_by_role("button", name="Create machine agent").click()
    page.wait_for_url(re.compile(r"/agents/[0-9a-f]{32}"), timeout=60_000)
    found = re.search(r"/agents/([0-9a-f]{32})", page.url)
    assert found
    agent = found[1]
    world.agents.append(agent)
    page.goto(f"{world.playground.url}/agents/{agent}/chat")
    page.locator("#chat-text").fill("turn off the kitchen light")
    page.get_by_role("button", name="Send").click()
    approve = page.get_by_role("button", name="Approve all")
    approve.wait_for(timeout=60_000)
    shot(page, "request")
    assert world.light() == "on"
    approve.click()
    until(lambda: world.light() == "off", "change of the light")
    page.get_by_text("The kitchen light is off.").first.wait_for(timeout=30_000)
    # The app saves a version before each change of the definition. The playground has
    # none, and the log shows no error for it.
    assert "Traceback" not in world.playground.output("logs", "hagentd")
    assert world.app(f"agents/{agent}/machine/versions")["versions"] == []
    wide = page.evaluate("document.documentElement.scrollWidth")
    assert wide <= PHONE["width"]
    shot(page, "chat")
    # Home Assistant lets the person in with no login.
    page.goto(f"{world.playground.ha_url}/?more-info-entity-id={LIGHT}")
    page.get_by_text("Kitchen Lights").first.wait_for(timeout=60_000)
    shot(page, "light")


def test_the_agent_uses_the_real_client(world: World) -> None:
    """Criterion 5: the program and the routes of the channel are the real ones."""
    agent = world.agents[0]
    shown = world.run(agent, "hagent-cli self get --json")
    assert agent in json.dumps(json.loads(shown))
    slot = world.slot(agent)
    machine = world.inside(slot, "sha256sum < /hagent/bin/hagent-cli")
    app = world.inside(
        "hagentd",
        'sha256sum < "$(find /opt/hagent -name hagent-cli -type f | head -1)"',
    )
    assert machine == app
    refused = world.run(agent, "hagent-cli ha get-state light.bed_light; echo exit $?")
    assert "not_found" in refused or "scope_denied" in refused
    # The proxy of the app refuses a host that the agent did not ask for.
    world.run(agent, "curl -sS -m 10 https://example.com -o /dev/null; true")
    refusals = world.app(f"agents/{agent}/machine/egress?refused=true")
    assert "example.com" in json.dumps(refusals)


def test_an_entity_of_the_agent_shows_in_home_assistant(world: World) -> None:
    """Criterion 4, the first half."""
    world.run(
        world.agents[0],
        "hagent-cli output set mood --name 'Kitchen Mood' --platform sensor"
        " && hagent-cli output set-value mood calm",
    )
    until(lambda: world.output_state("Kitchen Mood") == "calm", "entity in HA")


def test_a_change_of_a_demo_entity_wakes_the_agent(world: World) -> None:
    """Criterion 4, the second half: the own program of the agent listens to HA."""
    order = json.dumps({"type": "subscribe_events", "event_type": "state_changed"})
    watch = (
        f"hagent-cli ha send-commands '{order}' | while read -r line; do"
        f' case "$line" in *state_changed*{LIGHT}*) hagent-cli inbox add light'
        " 'run: hagent-cli output set-value mood awake';; esac; done"
    )
    world.run(
        world.agents[0],
        f"printf %s {_quoted(watch)} > /srv/watch.sh;"
        "  nohup sh /srv/watch.sh > /srv/watch.log 2>&1 & echo ok",
    )
    time.sleep(1)
    world.switch("turn_on")
    until(lambda: world.output_state("Kitchen Mood") == "awake", "wake of the agent")


def _quoted(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def test_the_page_the_log_and_the_terminal_of_a_machine(world: World) -> None:
    agent = world.agents[0]
    world.run(
        agent,
        "mkdir -p /srv/page && echo own-page > /srv/page/index.html"
        " && (cd /srv/page && nohup python3 -m http.server 8080 --bind 127.0.0.1"
        " > /dev/null 2>&1 &) ; hagent-cli port set page --port 8080 --mode ui",
    )

    def address() -> str | None:
        for port in world.app(f"agents/{agent}/machine/state")["ports"]:
            if port["name"] == "page" and port["state"] == "active":
                return str(port["url"])
        return None

    url = until(address, "port of the agent")
    assert url is not None

    def page() -> bool:
        try:
            with urllib.request.urlopen(url, timeout=10) as answer:  # noqa: S310
                return b"own-page" in answer.read()
        except OSError:
            return False

    until(page, "page of the agent", 20)
    assert world.app(f"agents/{agent}/machine/logs")["lines"]
    # The browser of the tests has an event loop in this thread.
    with ThreadPoolExecutor(1) as pool:
        assert (
            "terminal-42" in pool.submit(asyncio.run, _terminal(world, agent)).result()
        )


async def _terminal(world: World, agent: str) -> str:
    seen = ""
    url = f"{world.playground.url}/api/agents/{agent}/machine/terminal"
    async with (
        asyncio.timeout(20),
        aiohttp.ClientSession(headers={"Origin": world.playground.url}) as http,
        http.ws_connect(url) as socket,
    ):
        while "terminal-42" not in seen:
            message = await socket.receive()
            assert message.type in {aiohttp.WSMsgType.BINARY, aiohttp.WSMsgType.TEXT}
            if message.type is aiohttp.WSMsgType.BINARY:
                if not seen:  # the prompt of the shell
                    await socket.send_bytes(b"echo terminal-$((6*7))\n")
                seen += message.data.decode(errors="replace")
    return seen


def test_two_agents_talk_in_a_room(world: World) -> None:
    first, second = world.agents[0], world.new_agent("Hall")
    room = world.app("rooms", "POST", {"name": "Home", "agents": [first, second]})["id"]

    def senders() -> set[str]:
        history = world.app(f"rooms/{room}/messages")["messages"]
        return {str(m["sender"]["id"]) for m in history}

    ask = {"text": "run: hagent-cli self get", "mention_all": True}
    world.app(f"rooms/{room}/messages", "POST", ask)
    until(lambda: {first, second} <= senders(), "answer of both agents")
    order = (
        "run: hagent-cli output set heard --name 'Hall Heard' --platform sensor"
        " && hagent-cli output set-value heard yes"
    )
    world.run(first, f"hagent-cli room post {room} {_quoted(order)} --mention {second}")
    until(lambda: world.output_state("Hall Heard") == "yes", "work for another agent")


def test_the_agents_work_after_a_restart_of_the_app(world: World) -> None:
    """The app makes new sockets. The running machines must find them."""
    slot = world.slot(world.agents[0])
    before = world.inside(slot, "stat -c '%i %z' /hagent/ipc/hagent.sock")
    world.playground.compose("restart", "hagentd", quiet=True)
    until(lambda: _answers(world), "app after its restart")
    assert "self" in world.run(world.agents[0], "echo self; hagent-cli self get")
    assert world.inside(slot, "stat -c '%i %z' /hagent/ipc/hagent.sock") != before


def _answers(world: World) -> bool:
    try:
        with urllib.request.urlopen(f"{world.playground.url}/api/settings"):  # noqa: S310
            return True
    except OSError:
        return False


def test_a_change_of_the_source_restarts_the_agent(world: World) -> None:
    """Criterion 8."""
    agent = world.agents[0]
    slot = world.slot(agent)
    find = "pgrep -o -f 'python -m agentd'"
    # The start of the first process: the container itself must not start again.
    born = "cut -d' ' -f22 /proc/1/stat"
    container = world.inside(slot, born)
    before = world.inside(slot, find)
    file = world.playground.agent_dir / "agentd/src/agentd/__init__.py"
    file.write_text(file.read_text() + "\nCHANGED = True\n")
    until(
        lambda: (
            world.inside(slot, f"{find} || true").strip() not in {"", before.strip()}
        ),
        "new process of the agent",
        20,
    )
    assert "CHANGED" in world.inside(slot, "cat /srv/agent/src/agentd/__init__.py")
    assert "back" in world.run(agent, "echo back")
    assert world.inside(slot, born) == container


def test_stop_start_and_delete(world: World) -> None:
    agent, other = world.agents
    route = f"agents/{agent}/machine/state"
    world.app(route, "POST", {"action": "stop"})
    until(lambda: world.app(route)["state"] == "stopped", "stopped machine")
    world.app(route, "POST", {"action": "start"})
    until(lambda: world.app(route)["state"] == "running", "running machine")
    assert "again" in world.run(agent, "echo again")
    slot = world.slot(other)
    world.inside(slot, "echo secret > /srv/left-behind")
    world.app(f"agents/{other}", "DELETE")
    until(
        lambda: (
            not world.inside(slot, "ls /srv /hagent/ipc").count("left-behind")
            and "hagent.sock" not in world.inside(slot, "ls /hagent/ipc")
        ),
        "empty container after the delete",
    )


def test_the_containers_are_closed(world: World) -> None:
    """Criterion 9: only this computer connects, no container has a real key, and a
    machine cannot write to the folders that it shares with the app."""
    lines = world.playground.output("ps", "--format", "json").splitlines()
    services = [json.loads(line) for line in lines]
    addresses = {
        port["URL"]
        for service in services
        for port in service["Publishers"] or ()
        if port["PublishedPort"]
    }
    assert addresses == {"127.0.0.1"}
    names = [service["Service"] for service in services]
    show = "cat /proc/[0-9]*/environ 2>/dev/null | tr '\\0' '\\n'"
    for name, env in world.each(names, show).items():
        assert CANARY not in env
        if name in play.MACHINES:
            # The app gives each machine this word in the place of a key.
            assert set(re.findall(r"API_KEY=(.*)", env)) <= {"hagent"}
            assert "playground-no-key" not in env
            for folder in (
                "/hagent/ipc",
                "/hagent/run",
                "/hagent/bin",
                "/playground/ctl",
            ):
                tried = f"touch {folder}/x 2>&1 || true"
                assert "Read-only" in world.inside(name, tried)


def test_no_container_reaches_the_network_of_the_computer(world: World) -> None:
    """A home can have a real Home Assistant. 192.0.2.1 is an address for tests that
    no computer has (RFC 5737)."""
    look = (
        "import socket\n"
        "for name in ('homeassistant', 'homeassistant.lan', 'example.com'):\n"
        "    try: print('FOUND', name, socket.gethostbyname(name))\n"
        "    except OSError: pass\n"
        "for address in ('192.0.2.1', '1.1.1.1'):\n"
        "    try: socket.create_connection((address, 443), 2); print('OPEN', address)\n"
        "    except OSError as err: print(err.errno)\n"
    )
    closed = ("ha", "hagentd", "incus", "model", *play.MACHINES)
    for name, seen in world.each(
        (*closed, "door"), f"python3 -c {_quoted(look)}"
    ).items():
        assert "FOUND" not in seen
        assert "OPEN" not in seen
        if name in closed:
            # 101: no route to this network.
            assert seen.split() == ["101", "101"], name
    running = set(world.ha("config")["components"])
    assert "demo" in running
    assert not running & {"zeroconf", "ssdp", "dhcp", "bluetooth", "usb", "cloud"}


def test_the_set_up_stops_with_no_home_assistant(world: World) -> None:
    """Home Assistant is away, and the set-up runs again."""
    world.playground.compose("stop", "ha", quiet=True)
    started = time.monotonic()
    with pytest.raises(subprocess.CalledProcessError) as caught:
        world.playground.output(
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "-e",
            "PLAYGROUND_PROOF_SECONDS=5",
            "setup",
        )
    assert "did not prove in 5 s" in caught.value.stderr
    assert time.monotonic() - started < 40
