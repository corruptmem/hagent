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
import base64
import contextlib
import hashlib
import http.client
import http.server
import itertools
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Event, Thread
from typing import IO, Any, cast

import aiohttp
import pytest
from playwright.sync_api import Locator, Page, Route, WebSocket, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import model  # the path above
import play

LIGHT = "light.kitchen_lights"
# The page of the light in HA. From "/", HA goes on to the overview at the first visit,
# and that can close the dialog of the light again.
LIGHT_PAGE = f"home/overview?more-info-entity-id={LIGHT}"
# Not a real key. It stands in the environment of the start, as a key of a person
# does, and it must not reach any container of the scripted mode.
CANARY = "sk-canary-of-the-playground-test"
# It stands in files next to the source of the agent, where a person can keep a key.
SOURCE_CANARY = "canary-in-the-folder-of-the-source"
LEFT = "left-by-the-first-agent"
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1280, "height": 900}
# ``model.DUMMY_KEY``: what the app sends as its key in the scripted mode.
DUMMY_KEY = "playground-no-key"
WAIT_SECONDS = 60
GIB = 1024**3
# The name of this computer in a private network. Loopback works as without a name, so
# the other tests use it.
HOST = "box.example.ts.net"
# The TLS proxy of the test listens here, at the ports of the playground.
PROXY = "127.0.0.2"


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
    # A failed test shows its values.
    ha_token: str = field(repr=False)
    agents: list[str] = field(default_factory=list)

    def app(self, path: str, method: str = "GET", body: object = None) -> Any:
        return request(f"{self.playground.url}/api/{path}", method, body)

    def ha(self, path: str, method: str = "GET", body: object = None) -> Any:
        url = f"{self.playground.ha_url}/api/{path}"
        return request(url, method, body, self.ha_token)

    def calls(self, query: str = "") -> Any:
        """The state of the page with the model calls."""
        return request(f"{self.playground.calls_url}/api/state?{query}")

    def light(self) -> str:
        return str(self.ha(f"states/{LIGHT}")["state"])

    def switch(self, service: str) -> None:
        self.ha(f"services/light/{service}", "POST", {"entity_id": LIGHT})

    def inside(self, service: str, command: str) -> str:
        """The output of a command in a container. The container ends a command that
        hangs: the time limit of pytest cannot end one in a thread of ``each``."""
        limited = ("timeout", str(WAIT_SECONDS), "sh", "-c", command)
        return self.playground.output("exec", "-T", service, *limited)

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
        return [entry["text"] for entry in self.answers(agent)]

    def answers(self, agent: str) -> list[Any]:
        """The newest messages of the agent, the newest first."""
        page = self.app(f"agents/{agent}/machine/chat?limit=50")
        return [
            entry
            for entry in page["entries"]
            if entry["type"] == "message"
            and entry["role"] == "agent"
            and entry["state"] == "final"
        ]

    def say(self, agent: str, text: str) -> str:
        """Send a chat message and return the answer."""

        def newest() -> Any:
            # Not the count: a page with old messages keeps its length.
            return next((entry["id"] for entry in self.answers(agent)), None)

        before = newest()
        self.app(f"agents/{agent}/chat/messages", "POST", {"text": text})
        until(lambda: newest() != before, f"answer to {text!r}")
        return self.texts(agent)[0]

    def run(self, agent: str, command: str) -> str:
        """The output of a command that the agent runs."""
        said = self.say(agent, f"run: {command}")
        found = re.search(r"```\n(.*)\n```", said, re.S)
        assert found, said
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

    def registry(self, kind: str, **change: object) -> None:
        """Change an entry of a registry of HA, as a person does in the UI of HA."""
        self.order(f"config/{kind}_registry/update", **change)

    def order(self, command: str, **fields: object) -> Any:
        """The answer of HA to a command on its WebSocket."""

        async def send() -> Any:
            async with (
                aiohttp.ClientSession() as session,
                session.ws_connect(f"{self.playground.ha_url}/api/websocket") as ws,
            ):
                await ws.receive_json()
                await ws.send_json({"type": "auth", "access_token": self.ha_token})
                assert (await ws.receive_json())["type"] == "auth_ok"
                await ws.send_json({"id": 1, "type": command, **fields})
                answer = await ws.receive_json()
                assert answer["success"], (command, answer.get("error"))
                return answer["result"]

        # Playwright holds the event loop of this thread.
        with ThreadPoolExecutor(1) as pool:
            return pool.submit(lambda: asyncio.run(send())).result()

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


@contextlib.contextmanager
def reserved_ports(count: int) -> Iterator[int]:
    """The first of ``count`` free ports in a row, for this test only.

    The containers take the ports only after the build, and another test can look for
    ports in the meantime. So a socket with the name of the first port stays open until
    the end. It is an abstract socket of Linux: it has no file, all users see it, and
    the kernel removes it with the process. The ports are below the ones that Linux
    gives to connections."""
    for first in range(18400, 28400, count):
        with socket.socket(socket.AF_UNIX) as held:
            try:
                held.bind(f"\0hagent-playground-ports-{first}")
            except OSError:  # another test has them
                continue
            if all(_free(port) for port in range(first, first + count)):
                yield first
                return
    pytest.fail("no free ports")


def _free(port: int) -> bool:
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def finish(playground: play.Playground) -> None:
    """Save the logs when PLAYGROUND_TEST_LOGS names a file, and always delete the
    playground."""
    try:
        if file := os.environ.get("PLAYGROUND_TEST_LOGS"):
            logs = playground.output("logs", "--no-color", "--timestamps")
            Path(file).write_text(logs)
    except (OSError, subprocess.CalledProcessError) as err:
        print(f"no logs: {err}")
    finally:
        playground.down()


def test_a_failure_of_the_logs_does_not_stop_the_clean_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = []

    class Fake:
        def output(self, *_args: str) -> str:
            return "logs"

        def down(self) -> None:
            done.append("down")

    monkeypatch.setenv("PLAYGROUND_TEST_LOGS", str(tmp_path / "missing/logs"))
    finish(cast("play.Playground", Fake()))
    assert done == ["down"]


def test_two_set_ups_at_the_same_time_get_other_ports() -> None:
    """Each set-up is a process that has its ports and did not start its containers."""
    program = (
        "import sys; sys.path[:0] = sys.argv[1:]\n"
        "from test_playground_e2e import reserved_ports\n"
        "with reserved_ports(11) as first:\n"
        "    print(first, flush=True); sys.stdin.read()\n"
    )
    command = [sys.executable, "-c", program, str(Path(__file__).parent)]

    def set_up() -> subprocess.Popen[str]:
        return subprocess.Popen(  # noqa: S603 - a fixed program
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )

    def ports(process: subprocess.Popen[str]) -> int:
        return int(cast("IO[str]", process.stdout).readline())

    running = [set_up() for _ in range(4)]
    try:
        found = [ports(process) for process in running]
        assert len(set(found)) == len(found)
        assert all((first - 18400) % 11 == 0 for first in found)
        # A killed test keeps nothing. Another one can free lower ports by now.
        gone = running.pop(found.index(min(found)))
        gone.kill()
        gone.communicate()
        with reserved_ports(11) as again:
            assert again <= min(found)
    finally:
        for process in running:
            process.kill()
            process.communicate()


def test_ports_that_another_program_has_are_not_free() -> None:
    with reserved_ports(11) as first:
        pass
    with socket.socket() as other:
        other.bind(("127.0.0.1", first + 5))
        with reserved_ports(11) as found:
            assert found != first


def test_the_scripted_model_runs_a_stalled_command_again() -> None:
    """The computer of the tests can have no time for a command for some seconds."""
    agent = play.DEFAULT_AGENT_DIR / "agentd/src/agent_cli/tools.py"
    assert model.STALLED in agent.read_text()
    call = {"type": "function_call", "arguments": '{"command": "echo x"}'}
    ask = {"role": "user", "content": "[inbox item 1] run: echo x"}
    stalled = {"type": "function_call_output", "output": f"{model.STALLED} More."}
    again = model.decide({"input": [ask, call, stalled]})
    assert (again.tool, again.arguments) == ("shell", {"command": "echo x"})
    many = model.decide({"input": [ask, *(call, stalled) * 9]})
    assert model.STALLED in many.text


def test_a_failed_test_does_not_show_the_token_of_home_assistant() -> None:
    assert "token-42" not in repr(World(cast("play.Playground", None), "token-42"))


@pytest.fixture(scope="module")
def first_port() -> Iterator[int]:
    with reserved_ports(3 + play.PAGE_PORTS) as first:
        yield first


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory, first_port: int) -> Iterator[World]:
    # A copy of the agent, because one test changes its source.
    source = play.configured().agent_dir
    copy = tmp_path_factory.mktemp("copy") / "agent"
    skip = shutil.ignore_patterns(".git", ".venv", "__pycache__", ".*_cache", ".env*")
    shutil.copytree(source, copy, ignore=skip, symlinks=True)
    program = copy / "agentd/src/agent_cli"
    for name in ("../../.env", "../.env", ".env", ".env.py", "keys.json"):
        (program / name).write_text(SOURCE_CANARY)
    (program / "link.py").symlink_to("../../.env")
    # One test removes it.
    (program / "removed.py").write_text("REMOVED = False\n")
    playground = play.Playground(
        project=f"hagent-playground-test-{os.getpid()}",
        port=first_port,
        ha_port=first_port + 1,
        calls_port=first_port + 2,
        page_port=first_port + 3,
        host=HOST,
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
        finish(playground)
        images = [f"{playground.project}-{n}" for n in ("app", "web", "machine")]
        sudo = ["sudo"] if os.environ.get(play.SUDO) == "1" else []
        subprocess.run(  # noqa: S603 - the images of this test
            [*sudo, "docker", "image", "rm", *images], check=False, capture_output=True
        )
        patch.undo()


@pytest.fixture(scope="module")
def page() -> Iterator[Page]:
    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            args=[f"--host-resolver-rules=MAP {HOST} {PROXY}"]
        )
        context = browser.new_context(
            viewport={"width": PHONE["width"], "height": PHONE["height"]},
            has_touch=True,
            is_mobile=True,
            ignore_https_errors=True,  # the certificate of the test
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
    press_still(approve)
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
    page.goto(f"{world.playground.ha_url}/{LIGHT_PAGE}")
    page.get_by_text("Kitchen Lights").first.wait_for(timeout=60_000)
    shot(page, "light")
    # The other tests use this agent too. Together, their scripted calls cost more than
    # the default budget of a day, and an agent with no budget does no work.
    current = world.app(f"agents/{agent}")
    definition = current["definition"]
    definition["budget"]["daily_usd"] = 5
    body = {"definition": definition, "base_version": current["version"]}
    world.app(f"agents/{agent}", "PUT", body)


def test_the_agent_uses_the_real_client(world: World) -> None:
    """Criterion 5: the program and the routes of the channel are the real ones."""
    agent = world.agents[0]
    # The JSON has each model of the catalogue, so it is longer than the output of the
    # shell tool. A program in the machine reads it.
    read = "import json, sys; print(json.dumps(json.load(sys.stdin)['agent_id']))"
    shown = world.run(agent, f'hagent-cli self get --json | python3 -c "{read}"')
    assert json.loads(shown) == agent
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


def test_the_page_offers_the_skills_of_the_image(world: World, page: Page) -> None:
    """TASK-297.1: the manifest of the real image, and the choices in the machine."""
    image = world.app("machine/new")["image"]
    shown = world.app("machine/image/check", "POST", {"url": image})["manifest"]
    inside = json.loads(world.run(world.agents[0], "cat /etc/hagent-manifest.json"))
    assert [s["name"] for s in shown["skills"]] == [s["name"] for s in inside["skills"]]
    assert [s["key"] for s in shown["settings"]] == [
        s["key"] for s in inside["settings"]
    ]
    skill = shown["skills"][0]
    page.goto(f"{world.playground.url}/agents/{world.agents[0]}/chat?view=skills")
    group = page.get_by_role("list", name="Skills of the template")
    switch = group.get_by_role("switch").first
    switch.wait_for(timeout=60_000)
    assert switch.is_checked() == skill["default"]
    switch.click()
    read = "cat /hagent/run/template.json"
    until(
        lambda: skill["name"] in json.loads(world.run(world.agents[0], read))["skills"],
        "choice in the machine",
    )
    chosen = json.loads(world.run(world.agents[0], read))["skills"]
    assert chosen == {skill["name"]: not skill["default"]}
    shot(page, "template-skills")
    # The other tests use this agent too.
    until(switch.is_enabled, "end of the save")
    switch.click()


def test_the_facts_fit_in_the_shell_of_the_agent(world: World) -> None:
    """TASK-247: the shell tool shows the last 16 KB. The catalogue is the real one. The
    steps of the instructions find a model that the short text does not have."""
    agent = world.agents[0]
    assert int(world.run(agent, "hagent-cli self get | wc -c")) < 16_000
    facts = world.run(agent, "hagent-cli self get")
    for part in (agent, "daily_usd:", "limits:", "all: hagent-cli self list-models"):
        assert part in facts
    assert int(world.run(agent, "hagent-cli self list-models | wc -l")) > 100
    model = "openai/o4-mini"
    assert model not in facts
    found = world.run(agent, f"hagent-cli self list-models | grep -F {model}")
    assert [model, "true", "-", "-"] in [
        line.split("\t") for line in found.splitlines()
    ]


def test_an_entity_of_the_agent_shows_in_home_assistant(world: World) -> None:
    """Criterion 4, the first half."""
    world.run(
        world.agents[0],
        "hagent-cli output set mood --name 'Kitchen Mood' --platform sensor"
        " && hagent-cli output set-value mood calm",
    )
    until(lambda: world.output_state("Kitchen Mood") == "calm", "entity in HA")


def test_an_agent_finds_an_entity_that_a_person_renamed(world: World) -> None:
    """TASK-289, with the real rules of HA for a name. The scope of the agent has only
    the kitchen light."""
    agent = world.agents[0]

    def find(words: str) -> Any:
        command = f"hagent-cli ha find-entities '{words}' --json"
        return json.loads(world.run(agent, command))["entities"]

    # No other test uses this light: the tests share one HA.
    old = "light.ceiling_lights"
    assert [e["entity_id"] for e in find("ceiling light")] == [old]
    change = {"name": "Night Lamp", "new_entity_id": "light.night_lamp"}
    world.registry("entity", entity_id=old, **change)
    found = until(lambda: find("night lamp"), "new name")
    # HA decides if the name of the device comes first.
    shown = world.ha("states/light.night_lamp")["attributes"]["friendly_name"]
    assert "Night Lamp" in shown
    assert [(e["entity_id"], e["name"], e["readable"]) for e in found] == [
        ("light.night_lamp", shown, False)
    ]
    assert find("ceiling_lights") == []
    # The names give no right to the state.
    state = world.run(agent, "hagent-cli ha get-state light.night_lamp 2>&1; true")
    assert "not_found" in state
    # The own output has the name that HA made from the device and the output.
    outputs = json.loads(world.run(agent, "hagent-cli output list --json"))["outputs"]
    [mood] = [o for o in outputs if o["key"] == "mood"]
    names = {s["entity_id"]: s["attributes"] for s in world.ha("states")}
    assert mood["friendly_name"] == names[mood["entity_id"]]["friendly_name"]
    assert "demo" in world.run(agent, "hagent-cli ha find-integrations")
    assert "light.night_lamp" in world.run(
        agent, "hagent-cli ha get-entity light.night_lamp"
    )


def _fits(page: Page) -> None:
    """Nothing is wider than the phone."""
    wide = page.evaluate("document.documentElement.scrollWidth")
    assert wide <= PHONE["width"]


def _allow_notes(world: World, page: Page, agent: str) -> None:
    """The agent asks for the right to change notes, and a person approves it."""
    chat = f"{world.playground.url}/agents/{agent}/chat"
    reason = "To write down where the light is."
    world.run(agent, f"hagent-cli request create-notes --reason '{reason}'")
    page.goto(chat)
    approve = page.get_by_role("button", name="Approve", exact=True)
    approve.wait_for(timeout=30_000)
    page.get_by_text("the notes of all entities and devices").wait_for()
    _fits(page)
    shot(page, "notes-request")
    press_still(approve)
    until(
        lambda: world.app(f"agents/{agent}")["definition"]["tools"]["notes"],
        "right for notes",
    )
    # The decision wakes the agent. The scripted model then runs its last command again,
    # and the next command must not take the answer of this turn.
    held = "already has the right to change notes"
    until(lambda: held in world.texts(agent)[0], "turn after the approval")
    page.goto(f"{chat}?view=permissions")
    switch = page.get_by_role("switch", name="Change notes")
    switch.wait_for()
    assert switch.is_checked()
    switch.scroll_into_view_if_needed()
    _fits(page)
    shot(page, "notes-switch")


def test_an_agent_reads_and_changes_a_note(world: World, page: Page) -> None:
    """TASK-291, with the service calls and the event of the real HA. A person writes
    a note, approves the request for the right, and puts the old text back, in the UI at
    the width of a phone."""
    agent = world.agents[0]
    chat = f"{world.playground.url}/agents/{agent}/chat"

    def light() -> Any:
        command = f"hagent-cli ha get-entity {LIGHT} --json"
        return json.loads(world.run(agent, command))

    def change(text: str, seen: str) -> str:
        command = f"hagent-cli ha set-note {LIGHT} '{text}' --seen {seen}"
        return world.run(agent, f"{command} 2>&1; true")

    empty = light()
    assert empty["note"] is None
    note = {"entity_id": LIGHT, "note": "Behind the door"}
    world.ha("services/entity_notes/set_note", "POST", note)
    until(lambda: light()["note"] == "Behind the door", "note in the directory")
    assert LIGHT in world.run(agent, "hagent-cli ha find-entities 'behind the door'")

    assert "scope_denied" in change("On the wall", light()["note_version"])
    _allow_notes(world, page, agent)

    # The general service call is no second way.
    service = "entity_notes.set_note"
    data = json.dumps({"entity_id": LIGHT, "note": "Mine"})
    call = f"hagent-cli ha call-service {service} --body '{data}' 2>&1; true"
    assert "ha set-note" in world.run(agent, call)

    assert "conflict" in change("On the wall", empty["note_version"])
    assert light()["note"] == "Behind the door"
    change("On the wall", light()["note_version"])
    assert light()["note"] == "On the wall"

    changes = f"agents/{agent}/notes/changes"
    done = [c for c in world.app(changes)["items"] if c["status"] == "ok"]
    assert [(c["before"], c["after"]) for c in done] == [
        ("Behind the door", "On the wall")
    ]
    page.goto(f"{chat}?view=outputs")
    page.locator("summary", has_text="Notes the agent changed").click()
    back = page.get_by_role("button", name=f"Put the old note of {LIGHT} back")
    back.wait_for()
    back.scroll_into_view_if_needed()
    _fits(page)
    shot(page, "notes-list")
    back.click()
    until(lambda: light()["note"] == "Behind the door", "old text of the note")
    page.get_by_text("The note has the old text now.").first.wait_for()
    shot(page, "notes-restored")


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


# A service of an agent (TASK-266). It takes the changes of its input from the inbox
# `tank`, with no model. Only a high value wakes the model, with an item in `default`.
TANK_SERVICE = """\
import json, subprocess


def inbox(*words):
    command = ["/hagent/bin/hagent-cli", "inbox", *words, "--json"]
    done = subprocess.run(command, check=True, stdout=subprocess.PIPE)
    return json.loads(done.stdout)


while True:
    for item in inbox("read", "--inbox=tank", "--wait=30")["items"]:
        value = item["data"]["data"]["value"]
        if value >= 90:
            wake = "run: hagent-cli output set-value tank full"
            inbox("add", "tank-high", wake, "--key", item["id"])
        inbox("ack", item["id"])
        print(f"took {value:g}", flush=True)
"""


def test_a_service_takes_trigger_items_and_wakes_the_model(world: World) -> None:
    """TASK-266, criterion 2. A change of an input of the agent in HA is a trigger
    item of the inbox that the input names. The machine has no systemd, so the service
    is a process in the background."""
    agent = world.agents[0]
    slot = world.slot(agent)
    program = base64.b64encode(TANK_SERVICE.encode()).decode()
    world.run(
        agent,
        "hagent-cli output set tank --name 'Tank State' --platform sensor"
        " && hagent-cli output set-value tank ok"
        " && hagent-cli input set level --name 'Tank Level' --platform number"
        " --min 0 --max 100 --inbox tank"
        f" && echo {program} | base64 -d > /srv/tank.py"
        " && (nohup python3 /srv/tank.py > /srv/tank.log 2>&1 & echo ok)",
    )

    def entity() -> str | None:
        for state in world.ha("states"):
            name = str(state["attributes"].get("friendly_name", ""))
            if state["entity_id"].startswith("number.") and name.endswith("Tank Level"):
                return str(state["entity_id"])
        return None

    level = until(entity, "input in HA")

    def change(value: int) -> None:
        body = {"entity_id": level, "value": value}
        world.ha("services/number/set_value", "POST", body)

    def calls() -> int:
        """The model calls of this agent."""
        found = world.calls(f"agent={agent}")["agents"]
        return next(int(a["calls"]) for a in found if a["id"] == agent)

    def items(inbox: str) -> list[Any]:
        listed = world.app(f"agents/{agent}/machine/inbox?limit=50")["items"]
        return [item for item in listed if item["inbox"] == inbox]

    def taken() -> str:
        return world.inside(slot, "cat /srv/tank.log")

    try:
        before, default = calls(), len(items("default"))
        for value in (12, 34):
            change(value)
            line = f"took {value}"
            until(lambda: line in taken(), f"item of {value}")  # noqa: B023
        # A turn would call the model at once.
        time.sleep(5)
        assert calls() == before
        assert len(items("default")) == default
        assert [(i["kind"], i["state"]) for i in items("tank")] == [
            ("trigger", "acked"),
            ("trigger", "acked"),
        ]
        assert world.output_state("Tank State") == "ok"

        change(95)
        until(lambda: world.output_state("Tank State") == "full", "turn of the model")
        assert calls() > before
        wake = items("default")[0]
        assert (wake["kind"], wake["data"]["name"]) == ("event", "tank-high")
        until(lambda: items("default")[0]["state"] == "acked", "end of the turn")
    finally:
        world.inside(
            slot,
            "pkill -f 'python3 /srv/tank[.]py';"
            " /hagent/bin/hagent-cli input remove level;"
            " /hagent/bin/hagent-cli output remove tank; true",
        )


def press_still(button: Locator) -> None:
    """Press a button as a person does. Approve and Undo take a press only on a
    button that stayed at its place for 500 ms (TASK-292.16). The pointer on an
    open request card holds the chat."""
    button.wait_for(timeout=60_000)
    # An answer of the agent can still arrive and move the chat below a decided
    # card. So wait until the button rests at one place.
    rests: list[object] = [None, None]

    def rested() -> bool:
        button.hover()
        button.page.wait_for_timeout(700)
        rests.append(button.bounding_box())
        return rests[-1] == rests[-2] == rests[-3]

    until(rested, "a button at rest")
    button.click()


def _quoted(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def test_an_agent_and_a_person_change_automations(  # noqa: PLR0915 - one round
    world: World, page: Page
) -> None:
    """TASK-290: the whole round with a real HA: the rights, a new automation, a run, a
    change, its undo, an edit in HA that comes between, a package, and a change with no
    question."""
    agent = world.agents[0]
    name = "automation.playground_light"
    config = {
        "alias": "Playground light",
        "triggers": [{"trigger": "event", "event_type": "playground_never"}],
        "actions": [
            {"action": "light.turn_on", "target": {"entity_id": "light.bed_light"}}
        ],
    }

    def cli(command: str) -> str:
        return world.run(agent, f"hagent-cli {command}")

    def newest() -> Any:
        return next((entry["id"] for entry in world.answers(agent)), None)

    def press(button: str) -> None:
        """Decide in the chat. The agent answers each decision, so wait for that."""
        before = newest()
        found = page.get_by_role("button", name=button, exact=True)
        press_still(found)
        until(lambda: newest() != before, f"answer to {button!r}")

    def state(entity: str) -> str | None:
        """The state in HA. ``None`` when HA has no such entity."""
        states = world.ha("states")
        return next((s["state"] for s in states if s["entity_id"] == entity), None)

    def stored(ident: str) -> Any:
        found = world.ha(f"config/automation/config/{ident}")
        found.pop("id")
        return found

    def read(entity: str = name) -> Any:
        return json.loads(cli(f"automation get {entity} --json"))

    def change(new: object, base: str) -> str:
        text = _quoted(json.dumps(new))
        return cli(
            f"automation update {name} --base {base} --reason 'You asked for it'"
            f" --config {text}"
        )

    # No right: nothing reaches HA.
    text = _quoted(json.dumps(config))
    create = f"automation create --reason 'You asked for it' --config {text}"
    for refused in ("automation list", f"automation trigger {name}", create):
        assert "scope_denied" in cli(refused)

    page.goto(f"{world.playground.url}/agents/{agent}/chat")
    cli(
        "request create-automations --reason 'To make a light' --view --run-all"
        " --propose"
    )
    press("Approve all")
    rights = world.app(f"agents/{agent}")["definition"]["tools"]["ha"]["automations"]
    assert rights == {
        "view": True,
        "run": {"all": True, "entities": []},
        "propose": True,
        "change": False,
    }

    # HA refuses a wrong content before a person sees it.
    wrong = _quoted(json.dumps({**config, "actions": [{"no": "action"}]}))
    assert "bad_request" in cli(f"automation create --reason x --config {wrong}")

    # The card lists what a blueprint of HA does.
    use = {
        "path": "homeassistant/motion_light.yaml",
        "input": {
            "motion_entity": "binary_sensor.movement_backyard",
            "light_target": {"entity_id": "light.bed_light"},
        },
    }
    motion = _quoted(json.dumps({"alias": "Motion", "use_blueprint": use}))
    assert "open" in cli(f"automation create --reason x --config {motion}")
    (card,) = world.app(f"agents/{agent}/machine/requests")["requests"]
    names = world.app(f"agents/{agent}/machine/requests/{card['id']}/content")["names"]
    assert "light.turn_on" in names["services"]
    assert "light.bed_light" in names["entities"]
    press("Deny")

    # A new automation. HA has nothing before the approval.
    assert "open" in cli(create)
    assert state(name) is None
    page.get_by_text("light.bed_light").first.wait_for(timeout=30_000)
    wide = page.evaluate("document.documentElement.scrollWidth")
    assert wide <= PHONE["width"]
    shot(page, "automation-new")
    press("Approve and add")
    until(lambda: state(name) == "on", "new automation in HA")
    found = read()
    assert (found["config"], found["editable"], found["runs"]) == (config, True, [])
    ident = found["id"]

    # Run it, and switch it.
    world.ha("services/light/turn_off", "POST", {"entity_id": "light.bed_light"})
    until(lambda: state("light.bed_light") == "off", "light off")
    cli(f"automation trigger {name}")
    until(lambda: state("light.bed_light") == "on", "run of the automation")
    assert len(until(lambda: read()["runs"], "run in the traces")) == 1
    cli(f"automation turn-off {name}")
    until(lambda: state(name) == "off", "automation off")
    cli(f"automation turn-on {name}")
    until(lambda: state(name) == "on", "automation on")

    # A change and its undo.
    second = {**config, "description": "The second one", "mode": "restart"}
    assert "open" in change(second, found["digest"])
    assert stored(ident) == config
    press("Approve and change")
    assert stored(ident) == second
    shot(page, "automation-changed")
    press_still(page.get_by_role("button", name="Undo", exact=True).last)
    until(lambda: stored(ident) == config, "undo in HA")
    page.get_by_text("Undone", exact=True).wait_for(timeout=30_000)

    # A person edits it in HA after the proposal: the approval writes nothing.
    assert "open" in change(second, read()["digest"])
    by_hand = {**config, "description": "By hand"}
    world.ha(f"config/automation/config/{ident}", "POST", by_hand)
    approve = page.get_by_role("button", name="Approve and change", exact=True)
    press_still(approve)
    page.get_by_text("changed in Home Assistant since").wait_for(timeout=30_000)
    shot(page, "automation-conflict")
    assert stored(ident) == by_hand
    press("Deny")
    assert "conflict" in change(second, found["digest"])

    # HA cannot edit an automation of a package.
    package = "automation.playground_package"
    shown = read(package)
    assert (shown["editable"], shown["digest"]) == (False, None)
    assert shown["config"]["alias"] == "Playground package"
    assert "not_editable" in cli(
        f"automation update {package} --base x --reason x --config {text}"
    )

    # The operator gives the right to change with no question.
    current = world.app(f"agents/{agent}")
    definition = current["definition"]
    definition["tools"]["ha"]["automations"]["change"] = True
    body = {"definition": definition, "base_version": current["version"]}
    world.app(f"agents/{agent}", "PUT", body)
    direct = _quoted(json.dumps({**config, "alias": "Playground direct"}))
    assert "approved" in cli(
        f"automation create --reason 'You asked for it' --config {direct}"
    )
    until(lambda: state("automation.playground_direct") == "on", "direct change")
    page.get_by_text("Changed by the agent, with no question").wait_for(timeout=30_000)
    shot(page, "automation-direct")
    press_still(page.get_by_role("button", name="Undo", exact=True).last)
    until(lambda: state("automation.playground_direct") is None, "undo of an add")
    # The content is in no log.
    logs = world.playground.output("logs", "hagentd")
    assert "Traceback" not in logs
    assert "The second one" not in logs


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


# How far the cells of the terminal stay inside their box, at the bottom and the right.
_ROOM = """() => {
  const of = (name) => document.querySelector(name).getBoundingClientRect();
  const box = of('.machine-terminal-screen');
  const cells = of('.xterm-screen');
  return [box.bottom - cells.bottom, box.right - cells.right];
}"""


def test_the_terminal_panel_of_a_machine(  # noqa: PLR0915 - one round
    world: World, page: Page
) -> None:
    """TASK-258, criterion 5, on a phone with a touch screen."""
    agent = world.agents[0]
    slot = world.slot(agent)
    sockets: list[WebSocket] = []
    page.on("websocket", sockets.append)
    page.set_viewport_size(PHONE)
    page.goto(f"{world.playground.url}/agents/{agent}/chat")
    page.locator("#chat-text").fill("/terminal")
    page.locator("#chat-text").press("Enter")
    page.get_by_text("Root shell in the machine").wait_for(timeout=30_000)
    screen = page.locator(".machine-terminal-screen")
    lines = page.locator(".xterm-rows > div")

    def shows(pattern: str) -> re.Match[str]:
        def found() -> re.Match[str] | None:
            return re.search(pattern, "\n".join(lines.all_inner_texts()))

        return cast("re.Match[str]", until(found, pattern, 20))

    def enter(command: str) -> None:
        screen.tap()
        page.keyboard.type(f"{command}\n")

    looks = itertools.count()

    def rows() -> int:
        """The rows of the terminal. All of them show, and the shell has as many."""

        # The padding stays free: no cell goes below or beside the box.
        def inside() -> bool:
            bottom, right = page.evaluate(_ROOM)
            return bool(bottom >= 5.5 and right >= 3.5)

        until(inside, "terminal that fits its box", 10)
        # A new name each time: the screen still has the answers from before.
        name = f"rows{next(looks)}"
        enter(f"clear; echo {name}=$(stty size)=")
        size = shows(rf"{name}=(\d+) (\d+)=")
        assert int(size[1]) == lines.count()
        assert page.viewport_size
        wide = page.evaluate("document.documentElement.scrollWidth")
        assert wide <= page.viewport_size["width"]
        return int(size[1])

    enter("echo pid=$$=")
    shell = shows(r"pid=(\d+)=")[1]
    tall = rows()
    shot(page, "terminal-phone")
    page.set_viewport_size({"width": PHONE["height"], "height": PHONE["width"]})
    assert rows() < tall
    shot(page, "terminal-landscape")
    page.set_viewport_size(PHONE)
    assert rows() == tall

    # A key that a phone keyboard does not have.
    enter("clear; sleep 60")
    page.get_by_role("button", name="Control C").tap()
    enter("echo ended=$?=")
    shows("ended=130=")
    # Escape goes to the shell, and the panel stays.
    page.keyboard.press("Escape")
    assert screen.is_visible()

    # A swipe down shows older lines.
    enter("clear; seq 1000 1200")
    shows(r"\b1200\b")
    assert "1150" not in [text.strip() for text in lines.all_inner_texts()]
    finger = page.context.new_cdp_session(page)

    def touch(kind: str, *heights: int) -> None:
        points = [{"x": 195, "y": y} for y in heights]
        finger.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    # Input.synthesizeScrollGesture sends no touchmove here.
    touch("touchStart", 200)
    for y in range(220, 701, 20):
        touch("touchMove", y)
    touch("touchEnd")
    shows(r"\b1150\b")
    finger.detach()

    # The close of the panel closes the socket, and the app ends the shell.
    terminals = [s for s in sockets if "/machine/terminal" in s.url]
    assert [s.is_closed() for s in terminals] == [False]
    page.get_by_role("button", name="Close panel").tap()
    screen.wait_for(state="detached")
    until(terminals[0].is_closed, "close of the socket", 10)
    alive = f"[ -d /proc/{shell} ] && echo alive; true"
    until(lambda: not world.inside(slot, alive).strip(), "end of the shell", 20)


def _refused(world: World, path: str) -> tuple[int, str]:
    """The status and the code of a refusal of the app."""
    try:
        urllib.request.urlopen(f"{world.playground.url}/api/{path}", timeout=60).close()  # noqa: S310
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())["error"]["code"]
    pytest.fail(f"{path} was not refused")


def test_the_files_of_a_machine(world: World, page: Page) -> None:
    """TASK-294: the file panel, with the refusals of a real machine."""
    agent = world.agents[0]
    route = f"agents/{agent}/machine/fs"
    made = world.run(
        agent,
        "mkdir -p /srv/look/inner && cd /srv/look && echo hello-42 > note.txt"
        " && head -c 300000 /dev/urandom > data.bin && ln -s inner to-inner"
        " && ln -s /proc/1/environ kernel && ln -s missing broken && mkfifo pipe"
        " && sha256sum data.bin",
    )
    seen = world.app(f"{route}?path=/srv/look")
    assert {entry["name"]: entry["type"] for entry in seen["entries"]} == {
        "inner": "directory",
        "to-inner": "link",
        "note.txt": "file",
        "data.bin": "file",
        "kernel": "link",
        "broken": "link",
        "pipe": "special",
    }
    assert world.app(f"{route}?path=/srv/look/note.txt")["text"].strip() == "hello-42"
    assert world.app(f"{route}?path=/srv/look/pipe")["kind"] == "special"
    # The system of the image, not of this computer.
    release = world.app(f"{route}?path=/etc/os-release")["text"]
    assert release.strip() == world.run(agent, "cat /etc/os-release").strip()
    address = f"{world.playground.url}/api/{route}/download?path=/srv/look/data.bin"
    with urllib.request.urlopen(address, timeout=60) as answer:  # noqa: S310
        assert hashlib.sha256(answer.read()).hexdigest() == made.split()[0]
    refused = {
        "/srv/look/none": (404, "not_found"),
        "/srv/look/broken": (404, "not_found"),
        "/srv/look/kernel": (403, "kernel_files"),
        "/proc/1/environ": (403, "kernel_files"),
        "/srv/look/../../etc": (400, "bad_request"),
    }
    for path, expected in refused.items():
        assert _refused(world, f"{route}?path={path}") == expected, path
    for path in ("/srv/look/pipe", "/srv/look/inner"):
        status, _ = _refused(world, f"{route}/download?path={path}")
        assert status in {400, 409, 415, 422}, path

    page.set_viewport_size(DESKTOP)
    page.goto(f"{world.playground.url}/agents/{agent}/chat?view=files")
    page.get_by_text("pyproject.toml").first.click()
    page.get_by_text("[project]").first.wait_for()
    shot(page, "machine-files")
    page.set_viewport_size(PHONE)
    world.run(agent, "rm -r /srv/look; echo ok")


def test_the_numbers_the_processes_and_the_ports(world: World, page: Page) -> None:
    """TASK-294: the state panel shows what the kernel of the machine says."""
    agent = world.agents[0]
    slot = world.slot(agent)
    world.run(agent, "hagent-cli port set nobody --port 8099 --mode ui")
    first = _machine(world, agent)
    held = "cd /sys/fs/cgroup; cat cpu.max memory.max memory.swap.max"
    assert world.inside(slot, held).split() == ["100000", "100000", str(2 * GIB), "0"]
    limits = {name: first[name]["limit"] for name in ("cpu", "memory", "disk")}
    assert limits == {"cpu": 1.0, "memory": 2 * GIB, "disk": 2 * GIB}
    listens = {port["name"]: port["listening"] for port in first["ports"]}
    assert (listens["page"], listens["nobody"]) == (True, False)
    commands = [process["command"] for process in first["processes"]["items"]]
    assert any(command.endswith("-m agentd") for command in commands), commands
    assert any("http.server 8080" in command for command in commands), commands
    pids = world.inside(slot, "ls /proc | grep -c '^[0-9]'")
    # The shell of this look has some processes too.
    assert 0 < first["processes"]["count"] <= int(pids)

    world.run(
        agent,
        "head -c 200000000 /dev/zero > /srv/big;"
        " (timeout 8 sh -c 'while :; do :; done' > /dev/null 2>&1 &); echo ok",
    )

    def busy() -> bool:
        found = _machine(world, agent)["cpu"]["used"]
        return found is not None and found > 0.5

    until(busy, "CPU use of the loop", 8)
    after = _machine(world, agent)
    for name in ("memory", "disk"):
        # The files are in memory. The agent can free some of its own.
        assert after[name]["used"] - first[name]["used"] > 150_000_000, name
    current = int(world.inside(slot, "cat /sys/fs/cgroup/memory.current"))
    assert abs(current - after["memory"]["used"]) < 100_000_000

    assert world.app("machine/pool") == {"available": True, "problems": []}
    page.set_viewport_size(DESKTOP)
    page.goto(f"{world.playground.url}/agents/{agent}/chat?view=status")
    page.get_by_text("nothing listens").first.wait_for()
    shot(page, "machine-status")
    page.goto(f"{world.playground.url}/health")
    page.get_by_text("The disk limit of each machine holds.").wait_for()
    shot(page, "system-health")
    page.set_viewport_size(PHONE)
    world.run(agent, "rm /srv/big")


def _machine(world: World, agent: str) -> Any:
    return world.app(f"agents/{agent}/machine/state")


def test_the_log_of_a_machine(world: World, page: Page) -> None:
    """TASK-294: the output of the agent service, and why nothing else is there."""
    agent = world.agents[0]
    processes = _machine(world, agent)["processes"]["items"]
    pid = next(p["pid"] for p in processes if p["command"].endswith("-m agentd"))
    world.run(agent, f"echo from-the-service > /proc/{pid}/fd/1; echo ok")
    route = f"agents/{agent}/machine/logs?source="

    def texts(source: str) -> list[str]:
        return [line["text"] for line in world.app(route + source)["lines"]]

    until(lambda: "from-the-service" in texts("agent"), "line of the service", 10)
    assert any("this machine has no systemd" in text for text in texts("system"))
    page.set_viewport_size(DESKTOP)
    page.goto(f"{world.playground.url}/agents/{agent}/chat?view=logs")
    page.get_by_text("from-the-service").first.wait_for()
    shot(page, "machine-logs")
    page.set_viewport_size(PHONE)


@pytest.fixture
def proxy(world: World, tmp_path: Path) -> Iterator[None]:
    """It does what ``tailscale serve --tls-terminated-tcp`` does: it ends TLS and
    sends the bytes on to the same port of 127.0.0.1."""
    key, cert = str(tmp_path / "key"), str(tmp_path / "cert")
    make = "openssl req -x509 -nodes -newkey rsa:2048"
    command = [*make.split(), "-subj", f"/CN={HOST}", "-keyout", key, "-out", cert]
    subprocess.run(command, check=True, capture_output=True)  # noqa: S603
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    tls.load_cert_chain(cert, key)
    first, ready, ends = world.playground.port, Event(), Event()

    async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.closing(writer), contextlib.suppress(OSError):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()

    async def connected(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        port = writer.get_extra_info("sockname")[1]
        inner_reader, inner_writer = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.gather(copy(reader, inner_writer), copy(inner_reader, writer))

    async def serve() -> None:
        servers: list[asyncio.Server] = []
        try:
            for port in range(first, first + 3 + play.PAGE_PORTS):
                server = await asyncio.start_server(connected, PROXY, port, ssl=tls)
                # One by one: after an error, the clean-up closes the ones before.
                servers.append(server)
            ready.set()
            await asyncio.to_thread(ends.wait)
        finally:
            # The next test needs the same ports. The browser can still have a
            # connection.
            for server in servers:
                server.close()
                server.abort_clients()

    thread = Thread(target=lambda: asyncio.run(serve()), daemon=True)
    thread.start()
    try:
        assert ready.wait(10)
        yield
    finally:
        ends.set()
        thread.join(10)
    assert not thread.is_alive()


@pytest.mark.usefixtures("proxy")
def test_another_computer_uses_https_and_the_name(world: World, page: Page) -> None:
    """TASK-281.5: the UI with its events and its terminal, HA, the model calls and the
    own page of an agent, in a browser that knows only the name."""
    agent, playground = world.agents[0], world.playground
    sockets: list[str] = []
    page.on("websocket", lambda socket: sockets.append(socket.url))
    ui = playground.address(playground.port)
    assert ui.startswith(f"https://{HOST}:")
    page.goto(f"{ui}/agents/{agent}/chat")
    page.locator("#chat-text").fill("run: echo over-$((40+2))")
    page.get_by_role("button", name="Send").click()
    page.get_by_text("over-42").first.wait_for(timeout=30_000)
    state = page.evaluate(
        "async (a) => (await fetch(`/api/agents/${a}/machine/state`)).json()", agent
    )
    (own,) = [port["url"] for port in state["ports"] if port["name"] == "page"]
    assert re.fullmatch(rf"https://{HOST}:\d+/page/", own)
    page.evaluate(
        """async (path) => {
          const socket = new WebSocket(path);
          socket.binaryType = "arraybuffer";
          await new Promise((good, bad) => {
            socket.onmessage = good;
            socket.onerror = bad;
          });
          socket.close();
        }""",
        f"wss://{HOST}:{playground.port}/api/agents/{agent}/machine/terminal",
    )
    page.goto(own)
    page.get_by_text("own-page").wait_for()
    page.goto(f"{playground.address(playground.calls_port)}/#agent={agent}&chat=1")
    page.locator("#chat").get_by_text("turn off the kitchen light").first.wait_for()
    page.goto(f"{playground.address(playground.ha_port)}/{LIGHT_PAGE}")
    page.get_by_text("Kitchen Lights").first.wait_for(timeout=60_000)
    for port, path in (
        (playground.port, "/api/events"),
        (playground.ha_port, "/api/websocket"),
    ):
        assert f"wss://{HOST}:{port}{path}" in sockets


# What ``McpAppView.tsx`` does with the view of an agent. No screen shows this component
# yet, so the test puts the frame in the page of the UI itself.
SHOW_VIEW = """async ([agent, html]) => {
  const answer = await fetch(`/api/agents/${agent}/machine/view`);
  const view = await answer.json();
  const frame = document.createElement("iframe");
  frame.id = "agent-view";
  frame.setAttribute("sandbox", "allow-scripts allow-same-origin");
  frame.referrerPolicy = "no-referrer";
  window.addEventListener("message", (event) => {
    if (event.source !== frame.contentWindow || event.origin !== view.origin) return;
    if (event.data.method !== "ui/notifications/sandbox-proxy-ready") return;
    const method = "ui/notifications/sandbox-resource-ready";
    event.source.postMessage({ jsonrpc: "2.0", method, params: { html } }, view.origin);
  });
  frame.src = view.proxy_url;
  document.body.append(frame);
  return view.origin;
}"""


@contextlib.contextmanager
def other_site(body: str) -> Iterator[str]:
    """The address of a site of this computer with one page. Not a made-up answer of the
    browser: it blocks a frame of loopback in such a page, whatever the header is."""

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *_args: object) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/"
        finally:
            server.shutdown()


@pytest.mark.usefixtures("proxy")
@pytest.mark.parametrize("name", [False, True], ids=["loopback", "https-name"])
def test_the_ui_frames_an_agent_and_no_other_site_frames_the_ui(
    world: World, page: Page, name: bool
) -> None:
    """TASK-292.15, for this computer and for one behind an HTTPS proxy."""
    playground = world.playground
    ui = playground.address(playground.port) if name else playground.url
    answer = page.goto(f"{ui}/agents")
    assert answer is not None
    assert "frame-ancestors 'self'" in answer.headers["content-security-policy"]
    script = "document.querySelector('p').textContent = 'v-' + 6 * 7"
    view = f"<p></p><script>{script}</script>"
    origin = page.evaluate(SHOW_VIEW, [world.agents[0], view])
    assert origin.startswith(ui.rpartition(":")[0])
    assert origin != ui
    inner = page.frame_locator("#agent-view").frame_locator("iframe")
    inner.get_by_text("v-42").wait_for(timeout=30_000)

    # A page with no policy of its own: only the header of the UI can stop the frame.
    with other_site(f'<iframe src="{ui}/agents"></iframe>') as other:
        with page.expect_console_message(
            lambda m: ui in m.text and "frame-ancestors 'self'" in m.text
        ):
            page.goto(other)
        assert page.frame_locator("iframe").locator("#root").count() == 0


def test_other_names_and_sites_are_refused(world: World) -> None:
    playground = world.playground
    ports = (playground.port, playground.calls_port, playground.page_port)

    def status(port: int, host: str, origin: str | None = None) -> int:
        line = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        path = "/api/settings" if port == playground.port else "/"
        headers = {"Host": host} | ({"Origin": origin} if origin else {})
        with contextlib.closing(line):
            line.request("GET", path, headers=headers)
            return line.getresponse().status

    for port in ports:
        assert status(port, f"{HOST}:{port}") != 403
        for wrong in (f"example.com:{port}", f"x.{HOST}:{port}"):
            assert status(port, wrong) == 403
    first = playground.port
    assert status(first, f"{HOST}:{first}", f"https://{HOST}:{first}") == 200
    for origin in ("https://example.com", f"https://{HOST}:{playground.page_port}"):
        assert status(first, f"{HOST}:{first}", origin) == 403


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


def _status(world: World, path: str) -> int:
    try:
        with urllib.request.urlopen(f"{world.playground.url}{path}") as answer:  # noqa: S310
            return int(answer.status)
    except urllib.error.HTTPError as err:
        return err.code
    except OSError:
        return 0


@pytest.fixture
def login(world: World, proxy: None) -> Iterator[None]:
    """The app starts again with the login on, and at the end with the login off."""
    playground = world.playground
    ha = playground.address(playground.ha_port)
    world.inside("hagentd", f"printf %s '{ha}' > /data/login")
    try:
        playground.compose("restart", "hagentd", quiet=True)
        until(lambda: _status(world, "/api/settings") == 401, "app with a login")
        yield
    finally:
        world.inside("hagentd", "rm -f /data/login")
        playground.compose("restart", "hagentd", quiet=True)
        until(lambda: _answers(world), "app without a login")


def _only_the_password(route: Route) -> None:
    """The person selects the login with a password. HA lets a trusted network in with
    no question, but it takes such a code from the address of the browser only."""
    local = {"name": "Home Assistant Local", "id": None, "type": "homeassistant"}
    route.fulfill(json={"providers": [local], "preselect_remember_me": False})


@pytest.mark.usefixtures("login")
def test_a_person_signs_in_with_home_assistant(world: World, page: Page) -> None:
    """TASK-292.33: the browser, the cookies and HA are the real ones. The length of the
    path changes the cookie of the attempt."""
    ui = world.playground.address(world.playground.port)
    password = secrets.token_urlsafe(16)
    user = world.order("auth/current_user")
    change = "config/auth_provider/homeassistant/admin_change_password"
    world.order(change, user_id=user["id"], password=password)
    page.route("**/auth/providers*", _only_the_password)
    for path in ("/", "/agents", f"/agents/{world.agents[0]}/chat"):
        # An open page of the UI goes to the login when its session is gone. This would
        # stop the next ``goto``.
        page.goto("about:blank")
        page.context.clear_cookies()
        page.goto(f"{ui}{path}")
        page.get_by_role("button", name="Sign in with Home Assistant").click()
        page.locator("input[name=username]").fill("playground")
        page.locator("input[name=password]").fill(password)
        with page.expect_response(
            lambda r: r.url.startswith(f"{ui}/api/login/callback"), timeout=60_000
        ) as back:
            page.locator("input[name=password]").press("Enter")
        assert (back.value.status, back.value.headers.get("location")) == (303, path)
        page.wait_for_url(lambda u: u.startswith(ui) and "/api/login" not in u)
        session = page.evaluate("async () => (await fetch('/api/session')).json()")
        assert session["login"] is True
        assert session["person"] == {"id": user["id"], "name": user["name"]}
    page.unroute("**/auth/providers*")
    page.context.clear_cookies()


def test_the_agents_work_after_a_restart_of_the_app(world: World) -> None:
    """The app makes new sockets. The running machines must find them."""
    slot = world.slot(world.agents[0])
    before = world.inside(slot, "stat -c '%i %z' /hagent/ipc/hagent.sock")
    world.playground.compose("restart", "hagentd", quiet=True)
    until(lambda: _answers(world), "app after its restart")
    assert "self" in world.run(world.agents[0], "echo self; hagent-cli self get")
    assert world.inside(slot, "stat -c '%i %z' /hagent/ipc/hagent.sock") != before


def test_the_page_has_the_model_calls_of_each_agent(world: World, page: Page) -> None:
    """TASK-281.3, with the prompts of the real agent. The recorder ran on when the app
    started again, so it has all the calls until now."""
    first, second = world.agents
    # A text that would run as HTML.
    evil = "<img src=x onerror='window.bad=1'><script>window.bad=1</script>"
    assert "<img" in world.run(first, f"echo {_quoted(evil)}")
    # The first chat. A quick check of the room can be the newest one.
    state = world.calls(f"agent={first}&fork=0")
    assert {a["id"]: a["name"] for a in state["agents"]} == {
        first: "Kitchen",
        second: "Hall",
    }
    assert state["faults"] == 0
    rows = state["chat"]["rows"]
    assert state["chat"]["head"]["instructions"]
    assert "shell" in {tool["name"] for tool in state["chat"]["head"]["tools"]}
    calls = [row for row in rows if row["type"] == "call"]
    assert calls[-1]["complete"]
    # The light of the first test: the prompt, the tool call and its result.
    text = json.dumps(state["chat"])
    for part in ("turn off the kitchen light", "function_call_output", "I asked you"):
        assert part in text
    # The first call has no history, and the page has each part of it.
    base = f"{world.playground.calls_url}/api/calls/{first}"
    whole = json.loads(request(f"{base}/0")["request"])
    # The agent ends each call with its meter. The page shows it at the call.
    *parts, meter = whole["input"]
    assert [r["item"] for r in rows[: len(parts)]] == parts
    assert calls[0]["settings"]["meter"].startswith("<meter>")
    assert json.dumps(calls[0]["settings"]["meter"])[1:-1] in json.dumps(meter)
    assert state["chat"]["head"]["tools"] == whole["tools"]
    # No key: not on the page, not in a call, not in a log.
    logs = world.playground.output("logs", "--no-color")
    everything = [logs, json.dumps(state), text]
    everything += [json.dumps(request(f"{base}/{c['number']}")) for c in calls]
    for found in everything:
        assert DUMMY_KEY not in found
        assert CANARY not in found

    page.set_viewport_size(PHONE)
    chat = page.locator("#chat")
    page.goto(f"{world.playground.calls_url}/#agent={first}&chat=1")
    chat.get_by_text("turn off the kitchen light").first.wait_for(timeout=30_000)
    chat.get_by_text(re.compile("^Instructions · ")).first.wait_for()
    chat.get_by_text(re.compile("^Tools · ")).first.wait_for()
    chat.get_by_text("Calls shell").first.wait_for()
    wide = page.evaluate("document.documentElement.scrollWidth")
    assert wide <= PHONE["width"]
    page.locator("main").evaluate("e => e.scrollTop = 0")
    shot(page, "calls-phone")
    chat.get_by_text("<img src=x onerror=").first.wait_for()
    assert chat.locator("img").count() == 0
    assert page.evaluate("window.bad") is None
    page.set_viewport_size(DESKTOP)
    shot(page, "calls-desktop")
    page.locator("#agents").select_option(second)
    page.wait_for_function(f"location.hash.includes('{second}')")
    chat.get_by_text("heard").first.wait_for()
    page.set_viewport_size(PHONE)


def test_new_instructions_start_a_chat_with_a_link(world: World, page: Page) -> None:
    agent = world.agents[0]
    # A skill that a person switches off changes the instructions too.
    old = {fork["number"] for fork in world.calls(f"agent={agent}")["forks"]}
    found = world.app(f"agents/{agent}")
    definition = found["definition"] | {"operator_instructions": "Keep it warm."}
    world.app(
        f"agents/{agent}",
        "PUT",
        {"definition": definition},
    )
    assert "new-brief" in world.run(agent, "echo new-brief")
    chats = {
        fork["number"]: world.calls(f"agent={agent}&fork={fork['number']}")["chat"]
        for fork in world.calls(f"agent={agent}")["forks"]
    }
    (after,) = [
        chat
        for number, chat in chats.items()
        if number not in old and "the instructions changed" in chat["why"]
    ]
    # And not a quick check of the room.
    assert after["parent"] in old
    assert "turn off the kitchen light" in json.dumps(chats[after["parent"]])
    page.goto(f"{world.playground.calls_url}/#agent={agent}&chat={after['number'] + 1}")
    page.get_by_role("link", name="See the chat before that").click()
    page.get_by_role("link", name="Go to it").last.wait_for()


def test_an_agent_makes_a_decision_call(world: World, page: Page) -> None:
    """TASK-287: the client, the route, the scripted model and the page. A decision
    names no agent, so it is below "No known agent"."""
    agent = world.agents[0]
    question = {
        "type": "choice",
        "name": "mode",
        "instructions": "Which mode fits the cellar?",
        "choices": [{"value": "eco", "description": "Small gap."}, {"value": "off"}],
    }
    command = (
        "hagent-cli model decide 'The cellar has 12 degrees.' --json"
        f" --question {_quoted(json.dumps(question))} --model"
    )
    found = json.loads(world.run(agent, f"{command} openai/gpt-6-luna"))
    (answer,) = found["answers"]
    assert (answer["name"], answer["choice"]) == ("mode", "eco")
    refused = world.run(agent, f"{command} openai/gpt-5.2; echo exit $?")
    assert "exit 6" in refused
    assert "openai/gpt-6-luna" in refused

    state = world.calls("agent=unknown")
    (call,) = [r for r in state["chat"]["rows"] if r["type"] == "call"]
    assert call["complete"]
    assert call["output"][0]["answers"] == found["answers"]
    page.goto(f"{world.playground.calls_url}/#agent=unknown")
    chat = page.locator("#chat")
    chat.get_by_text("The cellar has 12 degrees.").first.wait_for(timeout=30_000)
    chat.get_by_text("Which mode fits the cellar?").first.wait_for()
    chat.get_by_text("Question mode · choice").first.wait_for()
    chat.get_by_text("Answer mode · choice").first.wait_for()
    chat.get_by_text("choice: eco").first.wait_for()
    wide = page.evaluate("document.documentElement.scrollWidth")
    assert wide <= PHONE["width"]
    shot(page, "calls-decision")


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
    # The brackets: the command must not find itself.
    find = "pgrep -o -f '[p]ython -m agentd'"
    old = "/srv/agent/src/agent_cli/removed.py"
    assert "REMOVED" in world.inside(slot, f"cat {old}")
    # The start of the first process: the container itself must not start again.
    born = "cut -d' ' -f22 /proc/1/stat"
    container = world.inside(slot, born)
    before = world.inside(slot, find)
    file = world.playground.agent_dir / "agentd/src/agent_cli/__init__.py"
    # A shell of a person in the container (``docker exec``) lives on.
    wait = (
        f"for i in $(seq 100); do now=$({find});"
        f' [ -n "$now" ] && [ "$now" != {before.strip()} ] && echo new && exit;'
        " sleep 0.2; done; exit 1"
    )
    with ThreadPoolExecutor(1) as pool:
        seen = pool.submit(world.inside, slot, wait)
        time.sleep(1)
        file.with_name("removed.py").unlink()
        file.write_text(file.read_text() + "\nCHANGED = True\n")
        assert seen.result() == "new\n"
    assert "CHANGED" in world.inside(slot, "cat /srv/agent/src/agent_cli/__init__.py")
    assert world.inside(slot, f"ls {old} 2>/dev/null || true") == ""
    assert "back" in world.run(agent, "echo back")
    assert world.inside(slot, born) == container


def test_a_dead_agent_starts_again_when_a_child_holds_its_output(world: World) -> None:
    """As with systemd: the end of the agent counts, and its children end with it."""
    agent = world.agents[0]
    slot = world.slot(agent)
    # The brackets: the commands must not find themselves.
    find = "pgrep -o -f '[p]ython -m agentd' || true"
    child = "pgrep -f '[s]leep 987' || true"
    before = world.inside(slot, find).strip()
    hold = f"setsid nohup sleep 987 > /proc/{before}/fd/1 2>&1 & echo ok"
    assert "ok" in world.run(agent, hold)
    assert world.inside(slot, child).strip()
    world.inside(slot, f"kill -9 {before}")

    def again() -> bool:
        return world.inside(slot, find).strip() not in {"", before}

    until(again, "new start of the agent", 20)
    assert world.inside(slot, child).strip() == ""
    assert "alive" in world.run(agent, "echo alive")
    lines = world.app(f"agents/{agent}/machine/logs")["lines"]
    assert "playground: the agent ended with -9" in {line["text"] for line in lines}


def test_an_agent_works_with_sub_agents(world: World) -> None:
    """TASK-295.5: the commands of the skill, word for word but the briefs. An end wakes
    the agent, also a failure, and a helper answers more than one message."""
    agent = world.agents[0]
    slot = world.slot(agent)
    folder = play.configured().agent_dir / "agentd/skills/shell-and-sub-agents"
    text = "".join((folder / n).read_text() for n in ("SKILL.md", "sub-agents.md"))
    blocks = [
        textwrap.dedent(block)
        for block in re.findall(r"^ *```sh\n(.*?)^ *```", text, re.S | re.M)
    ]
    one = next(block for block in blocks if "--one --new search" in block)
    helper = next(block for block in blocks if "--inbox helper" in block)
    turns = "/var/lib/agentd/sessions/main/turns"

    def start(script: str) -> None:
        """The agent runs ``script``. It has more than one line."""
        text = base64.b64encode(script.encode()).decode()
        world.inside(slot, f"echo {text} | base64 -d > /srv/start.sh")
        world.run(agent, "sh /srv/start.sh")

    def woke(text: str) -> None:
        find = f"grep -rlF {shlex.quote(text)} {turns} --include=input.json || true"
        until(lambda: world.inside(slot, find).strip(), f"wake with {text!r}", 60)

    def brief(command: str) -> str:
        return re.sub(
            r"(?<=<<'END'\n).*?(?=END\n)", f"run: {command}\n", one, flags=re.S
        )

    start(brief("echo found-it; echo $TRACEPARENT > trace; pwd"))
    woke("search ended with exit status 0.")
    job = "/srv/jobs/search"
    assert "found-it\n" + job in world.inside(slot, f"cat {job}/result.md")
    first = world.inside(slot, f"cat {job}/trace")
    # It still knows its work.
    world.inside(slot, "tmux kill-session -t search")
    more = brief("echo more; echo $TRACEPARENT > trace").replace("--new", "--continue")
    start(more.replace("result.md", "more.md"))
    woke("search ended with exit status 0. Read /srv/jobs/search/more.md")
    assert "more" in world.inside(slot, f"cat {job}/more.md")
    found = world.inside(slot, "ls -d /var/lib/agentd/sessions/search/turns/*/*")
    assert len(found.split()) == 2
    # Each one belongs to the turn that started it. The server of tmux is older than the
    # second turn.
    second = world.inside(slot, f"cat {job}/trace")
    traces = [first.split("-")[1], second.split("-")[1]]
    assert traces[0] != traces[1]
    for trace in traces:
        assert world.inside(slot, f"grep -rlF {trace} {turns} --include=input.json")
    # A failure of the program itself.
    start(brief("sleep 7542").replace("search", "broken"))
    until(lambda: world.inside(slot, "pgrep -f '^sleep 7542' || true"), "command", 30)
    # Not the shell around it: that one wakes the agent.
    world.inside(
        slot, "pkill -9 -f '^[^ ]*python[^ ]* [^ ]*agent-cli --one --new broken'"
    )
    woke("broken ended with exit status 137.")
    # A helper stays, and each answer wakes the agent.
    world.inside(slot, "tmux kill-server; pkill -f '^sleep 7542'; true")
    start(re.sub(r"'Read .*?'", "'run: echo first-answer'", helper))
    woke("```\\nfirst-answer\\n```")
    world.run(agent, "hagent-cli inbox add ask 'run: echo next-answer' --inbox helper")
    woke("```\\nnext-answer\\n```")
    world.inside(slot, "tmux kill-session -t helper")
    gone = "pgrep -f '[a]gent-cli --new helper' || true"
    until(lambda: not world.inside(slot, gone).strip(), "end of the helper", 30)
    assert "alive" in world.run(agent, "echo alive")


def test_the_programs_of_an_agent_go_on_when_it_starts_again(world: World) -> None:
    """TASK-295.3: ``agentd`` stays, and it is the parent of the server of tmux."""
    agent = world.agents[0]
    slot = world.slot(agent)
    root = world.inside(slot, "pgrep -o -f '[p]ython -m agentd'").strip()
    main = f"pgrep -P {root} -f '[p]ython -m agent_cli'"
    world.run(agent, "tmux new-session -d -s job 'sleep 7541'; echo ok")
    find = "pgrep -f '^[s]leep 7541'"
    before, job = world.inside(slot, main).strip(), world.inside(slot, find).strip()
    assert before and job
    world.inside(slot, f"kill -9 {before}")
    until(
        lambda: world.inside(slot, f"{main} || true").strip() not in {"", before},
        "new start of the main session",
        20,
    )
    assert "alive" in world.run(agent, "echo alive")
    assert world.inside(slot, find).strip() == job
    server = world.inside(slot, "pgrep -f '^[t]mux new-session'").split()[0]
    assert world.inside(slot, f"ps -o ppid= -p {server}").strip() == root
    lines = world.app(f"agents/{agent}/machine/logs?source=agent")["lines"]
    assert any(
        re.match(r"agentd: the agent program ended after .*SIGKILL", line["text"])
        for line in lines
    )
    world.inside(slot, "tmux kill-server")


def test_a_person_reads_why_the_agent_does_not_start(world: World, page: Page) -> None:
    """TASK-293.19: the agent broke its own program."""
    agent = world.agents[0]
    slot = world.slot(agent)
    file = "/srv/agent/src/agent_cli/__init__.py"
    world.inside(slot, f"""sed -i '1i raise ImportError("no night_light")' {file}""")
    # As ``systemctl reload agentd`` in a real machine.
    world.inside(slot, "kill -HUP $(pgrep -o -f '[p]ython -m agentd')")

    def codes() -> set[str]:
        found = world.app(f"agents/{agent}/machine/problems")["problems"]
        return {problem["code"] for problem in found}

    until(lambda: "agent_not_started" in codes(), "the notice", 60)
    page.goto(f"{world.playground.url}/agents/{agent}/chat")
    page.get_by_text("The agent does not start").wait_for()
    log = page.get_by_label("Log of the agent")
    assert "ImportError: no night_light" in log.inner_text()
    _fits(page)
    shot(page, "agent-not-started")
    world.inside(slot, f"sed -i 1d {file}")
    until(lambda: "agent_not_started" not in codes(), "the end of the notice", 60)
    assert "alive" in world.run(agent, "echo alive")


def test_a_person_stops_a_turn_and_the_agent_goes_on(world: World, page: Page) -> None:
    """TASK-293.1: the machine and the process of the agent go on."""
    agent = world.agents[0]
    slot = world.slot(agent)
    find = "pgrep -f '[s]leep 7531' || true"
    born = "pgrep -o -f '[p]ython -m agentd'"
    before = world.inside(slot, born)
    send = {"text": "run: sleep 7531; echo never"}
    world.app(f"agents/{agent}/chat/messages", "POST", send)
    until(lambda: world.inside(slot, find).strip(), "command of the turn")
    page.goto(f"{world.playground.url}/agents/{agent}/chat")
    stop = page.get_by_role("button", name="Stop", exact=True)
    stop.wait_for(timeout=30_000)
    shot(page, "stop")
    stop.click()
    until(lambda: not world.inside(slot, find).strip(), "end of the command", 10)
    page.get_by_text("Stopped before the end").last.wait_for(timeout=30_000)
    ended = world.app(f"agents/{agent}/machine/inbox?state=ended&limit=1")["items"][0]
    assert ended["stopped"]
    assert ended["data"]["ended_by"] == "operator"
    # The next item starts, and no answer of the stopped one comes.
    assert "next" in world.run(agent, "echo next")
    assert not any("never" in text for text in world.texts(agent))
    assert world.inside(slot, born) == before


def test_the_agent_runs_a_session_of_its_own(world: World) -> None:
    """TASK-295.2: a turn in another process, started in the shell of the agent."""
    agent = world.agents[0]
    # One line: the scripted model reads the command up to the end of the line.
    one = "agent-cli --one --new e2e-job --prompt 'run: echo $((6*7))'; echo code $?"
    out = world.run(agent, one)
    assert "42" in out
    assert "code 0" in out
    more = "agent-cli --one --continue e2e-job --json --prompt hello | tail -n 1"
    end = json.loads(world.run(agent, more))
    assert end["type"] == "turn_finished"
    assert end["destination"] == "stdout"
    assert end["cost_usd"] is not None
    assert "code 2" in world.run(
        agent, "agent-cli --one --continue none --prompt x; echo code $?"
    )
    # The turns of both sessions stay, and only root can open them.
    root = "/var/lib/agentd/sessions"
    assert {"e2e-job", "main"} <= set(world.run(agent, f"ls {root}").split())
    assert "700" in world.run(agent, f"stat -c %a {root}/main")
    log = world.run(agent, f"cat {root}/e2e-job/turns/*/0001-*/turn.jsonl | tail -n 1")
    assert json.loads(log)["type"] == "turn_finished"


def _shutdown_items(world: World, agent: str) -> dict[str, Any]:
    """The data of the items about a planned stop that the agent took, by event."""
    page = world.app(f"agents/{agent}/machine/inbox?state=ended&limit=50")
    items = [i for i in page["items"] if i["kind"] == "shutdown"]
    assert all(i["inbox"] == "default" for i in items)
    return {i["data"]["event"]: i["data"] for i in items if i["state"] == "acked"}


def _returned(world: World, agent: str, last: dict[str, Any]) -> None:
    """The agent runs again, and it got the item with the real length."""

    def item() -> dict[str, Any]:
        return _shutdown_items(world, agent).get("ended") or {}

    ended = until(item, "item after the end")
    assert ended["seconds"] == last["seconds"] >= 5
    assert ended["expected_seconds"] == 60
    look = "ls /srv/returned 2>/dev/null || true"
    until(lambda: world.inside(world.slot(agent), look), "work after the return")


def test_a_planned_stop_with_a_restart_of_the_app(world: World, page: Page) -> None:
    """TASK-288, the whole round: notice, ready, maintenance, restart of the app, end,
    and an item with the length."""
    host = "python -m hagent_app.maintenance"
    first, second = world.agents
    slots = [world.slot(agent) for agent in world.agents]
    mood = world.output_state("Kitchen Mood")
    assert mood
    # The scripted agent runs the command of the reason, for each item, with the ID of
    # this item. Only a planned stop takes a "ready", so the second command runs after
    # the end.
    ready = "hagent-cli shutdown ready --shutdown {shutdown_id} 'All is safe'"
    order = f"run: {ready} || touch /srv/returned"
    prepare = 300
    began = time.monotonic()
    planned = json.loads(
        world.inside(
            "hagentd",
            f"{host} start --prepare {prepare} --expected 60 --reason {_quoted(order)}",
        )
    )
    assert planned["state"] == "planned"
    page.goto(f"{world.playground.url}/agents")
    page.get_by_text("All agents stop at").wait_for(timeout=30_000)
    shot(page, "maintenance-planned")

    # Each agent says "ready", so the mode comes long before the time is over.
    reached = json.loads(world.inside("hagentd", f"{host} wait --timeout 120"))
    assert reached["state"] == "maintenance"
    assert time.monotonic() - began < prepare / 2
    notes = {a["agent_id"]: a["note"] for a in reached["current"]["agents"]}
    assert notes == {first: "All is safe", second: "All is safe"}
    for agent in world.agents:
        assert _shutdown_items(world, agent)["planned"]["expected_seconds"] == 60
        assert world.app(f"agents/{agent}/machine/state")["state"] == "stopped"
    page.get_by_text("Maintenance mode since").wait_for(timeout=30_000)
    shot(page, "maintenance-on")

    # A message waits: no machine starts, and no model answers it.
    answers = world.answers(first)
    text = {"text": "run: echo after the stop"}
    world.app(f"agents/{first}/chat/messages", "POST", text)
    world.playground.compose("restart", "hagentd", quiet=True)
    until(lambda: _answers(world), "app after its restart")
    again = json.loads(world.inside("hagentd", f"{host} wait --timeout 60"))
    assert again["state"] == "maintenance"
    assert again["current"]["id"] == planned["current"]["id"]
    time.sleep(5)
    for agent in world.agents:
        assert world.app(f"agents/{agent}/machine/state")["state"] == "stopped"
    for slot in slots:
        assert world.inside(slot, "pgrep -f '[p]ython -m agentd' || true") == ""
    # Not the page: the new message pushes the oldest entry out of a full one.
    assert world.answers(first)[0] == answers[0]
    until(lambda: world.output_state("Kitchen Mood") == mood, "last value in HA")

    # The operator ends the mode in the UI.
    page.goto(f"{world.playground.url}/settings/general/maintenance")
    page.get_by_role("list", name="Agents").wait_for(timeout=30_000)
    shot(page, "maintenance-page")
    page.get_by_role("button", name="End maintenance").first.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_text("2 agents start again.").wait_for()
    shot(page, "maintenance-end")
    dialog.get_by_role("button", name="End maintenance").click()
    page.get_by_text("Last stop").wait_for(timeout=30_000)
    last = world.app("maintenance")["last"]
    for agent in world.agents:
        _returned(world, agent, last)
    until(
        lambda: any("after the stop" in t for t in world.texts(first)),
        "answer to the message that waited",
    )
    shot(page, "maintenance-last")


def test_stop_start_and_delete(world: World) -> None:
    agent, other = world.agents
    route = f"agents/{agent}/machine/state"
    world.app(route, "POST", {"action": "stop"})
    until(lambda: world.app(route)["state"] == "stopped", "stopped machine")
    world.app(route, "POST", {"action": "start"})
    until(lambda: world.app(route)["state"] == "running", "running machine")
    assert "again" in world.run(agent, "echo again")
    _delete(world, other)


def _delete(world: World, agent: str) -> None:
    """Delete the agent and wait until its container is a new one."""
    slot = world.slot(agent)
    # The start of the first process, and what is in the folders of the slot.
    look = "cut -d' ' -f22 /proc/1/stat; ls /hagent/ipc /hagent/run | grep -v :; true"
    before = world.inside(slot, look).split()[0]
    world.app(f"agents/{agent}", "DELETE")
    world.agents.remove(agent)

    def free() -> bool:
        try:
            now = world.inside(slot, look).split()
        except subprocess.CalledProcessError:  # the container starts again
            return False
        return len(now) == 1 and now[0] != before

    until(free, "new container after the delete")


def test_a_new_agent_finds_nothing_of_a_deleted_one(world: World) -> None:
    """The new agent gets the same container."""
    folders = "/srv /root /home /opt /var/lib /var/tmp /tmp /run /dev/shm"
    first = world.new_agent("First")
    world.run(
        first,
        f"for f in {folders}; do echo {LEFT} > $f/{LEFT} || echo failed $f; done;"
        f" setsid nohup sh -c 'while :; do sleep 9; done' {LEFT} > /dev/null 2>&1 &"
        " echo ok",
    )
    slot = world.slot(first)
    find = (
        f"ls {folders} /hagent/ipc /hagent/run; cat /proc/[0-9]*/cmdline | tr '\\0' ' '"
    )
    seen = world.inside(slot, find)
    # One for each folder, and the arguments of the process.
    assert seen.count(LEFT) == len(folders.split()) + 1, seen
    old = {line["cursor"] for line in _log(world, first)}
    assert old
    _delete(world, first)
    deleted = time.time()
    second = world.new_agent("Second")
    assert LEFT not in world.run(second, find)
    assert world.slot(second) == slot
    lines = _log(world, second)
    assert lines
    assert not old & {line["cursor"] for line in lines}
    assert all(_seconds(line["time"]) >= deleted - 5 for line in lines), lines[:2]
    # The agent has its program and its repository, and it can write.
    shown = world.run(second, "cd /srv/agent && git log --oneline | wc -l; id -un")
    assert shown.split() == ["1", "root"]
    # The image still has the file that the person removed.
    assert "removed.py" not in world.run(second, "ls /srv/agent/src/agent_cli")
    refused = world.run(second, "touch /etc/x /usr/x 2>&1; true")
    assert refused.count("Read-only") == 2


def _log(world: World, agent: str) -> list[dict[str, Any]]:
    path = f"agents/{agent}/machine/logs"
    return list(until(lambda: world.app(path)["lines"], "log of the machine"))


def _seconds(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def test_no_machine_sees_the_other_files_of_a_person(world: World) -> None:
    # `-R` follows links, and `-D skip` does not wait for a named pipe of an agent.
    folders = "/playground /srv /hagent /root"
    look = f"grep -D skip -Rl {SOURCE_CANARY} {folders} 2>/dev/null; true"
    assert set(world.each(play.MACHINES, look).values()) == {""}
    names = "ls -A /playground/agentd/src/agent_cli"
    for name, seen in world.each(play.MACHINES, names).items():
        assert "link.py" not in seen
        assert "__main__.py" in seen, name
        assert {Path(line).suffix for line in seen.split()} == {".py", ".md"}, seen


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
            assert DUMMY_KEY not in env
            for folder in (
                "/hagent/ipc",
                "/hagent/run",
                "/hagent/bin",
                "/playground/ctl",
            ):
                tried = f"touch {folder}/x 2>&1 || true"
                assert "Read-only" in world.inside(name, tried)


def test_a_machine_sees_only_itself(world: World) -> None:
    """TASK-294: the view into a machine gives the machine nothing."""
    kinds = ("pid", "mnt", "net", "ipc", "uts", "cgroup")
    look = "; ".join(f"readlink /proc/self/ns/{kind}" for kind in kinds)
    names = [*play.MACHINES, "incus", "hagentd"]
    spaces = [str(Path(f"/proc/self/ns/{kind}").readlink()) for kind in kinds]
    for seen in world.each(names, look).values():
        spaces += seen.split()
    # Each container has its own, and none has the one of this computer.
    assert len(set(spaces)) == len(spaces) == len(kinds) * (len(names) + 1)

    mounts = "cut -d' ' -f5,6 /proc/self/mountinfo"
    shared = {f"/hagent/{name}" for name in ("bin", "ipc", "run")}
    shared |= {
        f"/playground/{name}"
        for name in ("agentd", "ctl", "pristine", "runner.py", "wire.py")
    } | {"/playground/files.py", "/playground/use.py"}
    own = {"/", "/srv", "/root", "/home", "/opt", "/var", "/run", "/tmp"}  # noqa: S108
    docker = {"/etc/hosts", "/etc/hostname", "/etc/resolv.conf"}
    docker |= {"/usr/sbin/docker-init", "/sbin/docker-init"}
    rights = "grep -E '^(CapEff|Seccomp):' /proc/1/status | cut -f2"
    sockets = "find / -xdev -name '*docker*.sock' 2>/dev/null; ls /run; true"
    for name in play.MACHINES:
        found = [line.split() for line in world.inside(name, mounts).splitlines()]
        kept = {
            place: options.split(",")[0]
            for place, options in found
            if not place.startswith(("/proc", "/sys", "/dev"))
        }
        assert kept.keys() - docker == shared | own, name
        assert {kept[place] for place in shared} == {"ro"}, name
        assert dict(found)["/sys/fs/cgroup"].startswith("ro"), name
        # The normal rights of a container of Docker, with its filter of system calls.
        assert world.inside(name, rights).split() == ["00000000a80425fb", "2"], name
        assert "docker" not in world.inside(name, sockets), name

    # The view of one agent has nothing of another one.
    first, second = world.agents
    world.run(first, "mkdir -p /srv/look && echo mine > /srv/look/only-mine")
    path = "machine/fs?path=/srv/look/only-mine"
    assert world.app(f"agents/{first}/{path}")["text"].strip() == "mine"
    assert _refused(world, f"agents/{second}/{path}") == (404, "not_found")


def test_no_container_reaches_the_network_of_the_computer(world: World) -> None:
    """A home can have a real Home Assistant. 192.0.2.1 and 198.51.100.1 are addresses
    for tests that no computer has (RFC 5737)."""
    look = (
        "import socket\n"
        "from concurrent.futures import ThreadPoolExecutor\n"
        "def find(name):\n"
        "    try: print('FOUND', name, socket.gethostbyname(name))\n"
        "    except OSError: pass\n"
        "names = ('homeassistant', 'homeassistant.lan', 'example.com')\n"
        "with ThreadPoolExecutor(3) as pool: list(pool.map(find, names))\n"
        "for address in ('192.0.2.1', '198.51.100.1', 'GATEWAY'):\n"
        "    try: socket.create_connection((address, 443), 2); print('OPEN', address)\n"
        "    except OSError as err: print(err.errno)\n"
    )
    closed = ("ha", "hagentd", "incus", "model", "recorder", *play.MACHINES)
    # The door is the exception: its network has this computer as its gateway. The
    # others have no way to this address.
    route = "import socket, struct\nfor l in open('/proc/net/route'):\n f = l.split()"
    route += "\n if f[1] == '00000000':"
    route += " print(socket.inet_ntoa(struct.pack('<I', int(f[2], 16))))"
    gateway = world.inside("door", f"python3 -c {_quoted(route)}").strip()
    assert gateway
    look = look.replace("GATEWAY", gateway)
    for name, seen in world.each(closed, f"python3 -c {_quoted(look)}").items():
        # 101: no route to this network.
        assert seen.split() == ["101", "101", "101"], (name, seen)
    running = set(world.ha("config")["components"])
    assert "demo" in running
    assert not running & {"zeroconf", "ssdp", "dhcp", "bluetooth", "usb", "cloud"}


def test_the_door_has_connections_only_to_its_fixed_places(
    world: World,
) -> None:
    """The network of the door does not stop others, so look at the real ones."""
    look = (
        "import socket, struct\n"
        "for line in open('/proc/net/tcp').readlines()[1:]:\n"
        "    _, here, there, state = line.split()[:4]\n"
        "    address, port = there.split(':')\n"
        "    ip = socket.inet_ntoa(struct.pack('<I', int(address, 16)))\n"
        "    print(state, int(here.split(':')[1], 16), ip, int(port, 16))\n"
        "for name in ('app', 'ha', 'recorder'):\n"
        "    print(name, socket.gethostbyname(name + '.playground.invalid'))\n"
    )
    local = ("127.0.0.1", world.playground.port)
    # These connections stay open, so the door has one to each of the three.
    with (
        socket.create_connection(local),
        socket.create_connection(("127.0.0.1", world.playground.ha_port)),
        socket.create_connection(("127.0.0.1", world.playground.calls_port)),
    ):
        time.sleep(0.5)
        rows = [
            line.split()
            for line in world.inside("door", f"python3 -c {_quoted(look)}").splitlines()
        ]
    ip = {row[0]: row[1] for row in rows if len(row) == 2}
    first = world.playground.page_port
    pages = range(first, first + play.PAGE_PORTS)
    taken = {8099, 8123, 8001, *pages}
    # Docker answers the names on 127.0.0.11.
    started = {
        (row[2], int(row[3]))
        for row in rows
        if len(row) == 4
        and row[0] != "0A"
        and int(row[1]) not in taken
        and not row[2].startswith("127.")
    }
    allowed = {(ip["app"], 8099), (ip["ha"], 8123), (ip["recorder"], 8001)}
    assert allowed <= started
    assert started <= allowed | {(ip["app"], port) for port in pages}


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
