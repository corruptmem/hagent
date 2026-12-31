"""TASK-210.17: the harness requests of a machine agent (design-machine
section 5.10) and the decisions of the operator (section 18.1, D8).

The test plays the agent over its UNIX socket, and the operator over the
management API. HA is the fake with the sample home. The safety rules:

- No route of this task sends a command to HA, also not for a request past
  a limit or of an unknown kind.
- An open, denied or partly approved request opens nothing that the
  operator did not approve: such an HA call never reaches HA.
- The channel has no route and no object that approves a request.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import types
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, AgentService
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.retention import prune_machine_ended_batch
from hagent_app.app import AppContext
from hagent_app.chat import ChatComponent
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.http.server import HttpServer
from hagent_app.machine import grants
from hagent_app.machine.chat_api import MachineChatApi
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.decisions import RequestDecisions
from hagent_app.machine.lifecycle import machine_name
from hagent_app.pins.component import PinsComponent
from hagent_app.pins.notify import PinNotice
from helpers.config_files import FakeConfigFiles
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.no_machines import NO_MACHINES
from helpers.router import make_router
from helpers.tools import Harness, harness
from helpers.wait import WAIT_SECONDS, wait_until
from test_tools_no_writer import _path_to

KITCHEN = {"level": "control", "scope": {"entities": ["light.kitchen"]}}
READ_LOCK = {"level": "read", "scope": {"entities": ["lock.front"]}}
REASON = "I need the hall light for the night mode."
NOTHING: dict[str, list[str]] = {"entities": [], "domains": []}


@dataclass
class FakeNotifier:
    notices: list[PinNotice] = field(default_factory=list)

    async def pin_added(self, notice: PinNotice) -> None:
        self.notices.append(notice)


@dataclass
class Clock:
    shift: timedelta = timedelta()

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.shift


@dataclass
class Env:
    h: Harness
    machine: MachineComponent
    notifier: FakeNotifier
    fake: FakeIncus
    root: Path
    api: TestClient[Any, Any]
    clock: Clock
    decisions: RequestDecisions
    files: FakeConfigFiles

    async def agent(self, ha: dict[str, Any] | None = None, **changes: Any) -> Agent:
        if ha is not None:
            changes["tools__ha"] = ha
        agent = await self.h.agent(kind="machine", **changes)
        name = machine_name(self.machine._machines().config, agent.id)
        await wait_until(
            lambda: self.fake.instances.get(name, {}).get("status") == "Running"
        )
        self.h.ha.commands.clear()
        return agent

    async def call(
        self, agent: Agent, method: str, path: str, body: Any = None
    ) -> tuple[int, Any]:
        """One channel call of the agent."""
        sock = self.root / "channels" / f"hagent-{agent.id}" / "hagent.sock"
        connector = aiohttp.UnixConnector(path=str(sock))
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.request(
                method, f"http://127.0.0.1:3180{path}", json=body
            ) as response,
        ):
            text = await response.text()
            return response.status, json.loads(text) if text else None

    async def ask(self, agent: Agent, reason: str = REASON, **ha: Any) -> Any:
        """A request in the shape of TASK-248.2. ``level`` goes, and a list
        of services becomes ``allow``."""
        ha.pop("level", None)
        if isinstance(ha.get("services"), list):
            ha["services"] = {"any": False, "allow": ha["services"]}
        body = {"kind": "ha_scope", "reason": reason, "ha": ha}
        status, found = await self.call(agent, "POST", "/requests", body)
        assert status == 201, found
        return found

    async def manage(
        self, agent: Agent, method: str, path: str, body: Any = None
    ) -> tuple[int, Any]:
        """One call of the operator on the management API."""
        response = await self.api.request(
            method, f"/api/agents/{agent.id}/machine{path}", json=body
        )
        return response.status, await response.json()

    async def decide(
        self, agent: Agent, request: Any, what: str, **body: Any
    ) -> tuple[int, Any]:
        """A decision. An approval is for the current version by default."""
        if what == "approve" and not body.get("dry_run"):
            body.setdefault("base_version", (await self.current(agent)).version)
        return await self.manage(
            agent, "POST", f"/requests/{request['id']}/{what}", body
        )

    async def items(self, agent: Agent) -> list[dict[str, Any]]:
        _, body = await self.call(agent, "GET", "/inbox")
        return [i for i in body["items"] if i["kind"] == "request_decision"]

    async def current(self, agent: Agent) -> Agent:
        return await self.h.agents.get(agent.id)

    async def db(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return await self.h.db.run(lambda c: c.execute(sql, args).fetchall())

    def ha_calls(self) -> list[dict[str, Any]]:
        return self.h.ha.ha_commands()

    async def service(self, agent: Agent, name: str, entity_id: str) -> int:
        """One HA service call of the agent."""
        path = f"/ha/api/services/{name.replace('.', '/')}"
        status, _ = await self.call(agent, "POST", path, {"entity_id": entity_id})
        return status

    async def turn_on(self, agent: Agent, entity_id: str) -> int:
        return await self.service(agent, "light.turn_on", entity_id)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with (
        short_dir() as folder,
        fake_incus(folder) as fake,
        harness(tmp_path) as h,
    ):
        root = folder / "m"
        root.mkdir()
        config = Config(
            ha_url=h.ha.url,
            ha_token=h.ha.token,
            data_dir=tmp_path,
            options={"machine": {"incus_socket": fake.socket, "root_dir": str(root)}},
        )
        await asyncio.to_thread(DESCRIPTORS.check, config)
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        router = make_router()
        router.agent_events = h.agents._events
        # The lambda holds the executor only, not the harness: the harness
        # has an AgentService (test_the_channel_has_no_path_to_a_decision).
        executor = h.executor
        files = FakeConfigFiles()
        executor._env = replace(executor._env, files=files)
        tools = types.SimpleNamespace(
            registry=h.registry, audit=h.audit, executor=lambda: executor
        )
        machine = MachineComponent(router.harnesses, tools=cast("Any", tools))
        machine.files_link = files
        chat = ChatComponent(router)
        pins = PinsComponent(chat)
        notifier = FakeNotifier()
        pins.notifier = notifier
        await chat.start(ctx)
        pins.bind(h.db)
        machine.pins = pins
        chat.machine = machine
        pins.machine_unpin = machine.unpin
        await machine.start(ctx)
        await router.start(ctx)
        clock = Clock()
        assert machine.inbox is not None
        assert machine.messages is not None
        assert machine.requests is not None
        machine.inbox.now = machine.messages.now = machine.requests.now = clock
        decisions = RequestDecisions(machine, lambda: h.agents)
        http = HttpServer(host="127.0.0.1", port=0)
        http.add_routes(MachineChatApi(machine, chat, decisions=decisions).routes())
        http.add_routes(pins.routes())
        api = TestClient(TestServer(http.make_app()))
        await api.start_server()
        try:
            yield Env(h, machine, notifier, fake, root, api, clock, decisions, files)
        finally:
            await api.close()
            await router.stop()
            await machine.stop()
            await pins.stop()
            await asyncio.to_thread(DESCRIPTORS.check, NO_MACHINES)


# ------------------------------------------------------------ the request


async def test_the_operator_sees_the_request_in_the_chat(env: Env) -> None:
    """AC 1: one app card with the request, one pin and one notice. The
    title and the notice are app text, without the reason."""
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert found["state"] == "open"
    assert found["reason"] == REASON
    assert found["decision"] is None
    created = datetime.fromisoformat(found["created_at"])
    assert datetime.fromisoformat(found["expires_at"]) - created == timedelta(days=7)
    # The channel tells nothing about the entity.
    assert {"entities", "grant"}.isdisjoint(found)

    _, chat = await env.manage(agent, "GET", "/chat")
    (entry,) = chat["entries"]
    assert (entry["type"], entry["id"]) == ("request", found["id"])
    assert entry["message_id"] == found["message_id"]
    assert [(e["entity_id"], e["known"]) for e in entry["entities"]] == [
        ("light.hall", True)
    ]
    assert entry["grant"]["control_add"]["entities"] == ["light.hall"]
    assert entry["grant"]["changes"] == [
        "Control: 1 entity",
        "Any service stays on: the agent can call each service that is not "
        "indirect on the new control targets",
    ]
    assert entry["grant_problem"] is None

    title = "HA access request: control 1 entity"
    (notice,) = env.notifier.notices
    assert REASON not in str(notice)
    (pin,) = await env.db("SELECT * FROM code_pins WHERE unpinned_at IS NULL")
    assert (pin["title"], pin["message_id"]) == (title, found["message_id"])

    # The agent reads its card as a message of the app.
    _, message = await env.call(agent, "GET", f"/messages/{found['message_id']}")
    assert (message["role"], message["request_id"]) == ("app", found["id"])
    assert env.ha_calls() == []


async def test_a_refused_request_never_reaches_ha(env: Env) -> None:
    """AC 3: an unknown kind, a refused part and a bad body."""
    agent = await env.agent(KITCHEN)
    hall = {"entities": ["light.hall"]}
    cases: list[tuple[Any, int, str]] = [
        ({"kind": "budget", "reason": "x"}, 403, "request_not_allowed"),
        ({"ha": {"level": "admin"}}, 403, "request_not_allowed"),
        ({"ha": {"level": "read", "all": True}}, 403, "request_not_allowed"),
        ({"ha": {"services": {"allow": ["script.*"]}}}, 403, "request_not_allowed"),
        ({"ha": {"read": hall, "level": "write"}}, 400, "bad_request"),
        ({"ha": {"read": hall, "services": {"any": 1}}}, 400, "bad_request"),
        ({"ha": {"read": hall, "services": {"names": []}}}, 400, "bad_request"),
        (
            {"ha": {"level": "control", "services": ["script.*"]}},
            403,
            "request_not_allowed",
        ),
        ({"ha": {"level": "read"}}, 400, "bad_request"),
        ({"ha": {"level": "read", "read": hall}, "reason": ""}, 400, "bad_request"),
        (
            {"ha": {"level": "read", "read": hall}, "reason": "x\ud800"},
            400,
            "bad_request",
        ),
        (
            {"ha": {"level": "control", "control": {"entities": ["light.kitchen"]}}},
            409,
            "conflict",
        ),
    ]
    for body, status, code in cases:
        full = {"kind": "ha_scope", "reason": REASON, **body}
        got, reply = await env.call(agent, "POST", "/requests", full)
        assert (got, reply["error"]["code"]) == (status, code), body
    # At the level none, a request for only services has no scope.
    bare = await env.agent()
    only = {"level": "control", "services": ["light.turn_on"]}
    full = {"kind": "ha_scope", "reason": REASON, "ha": only}
    got, reply = await env.call(bare, "POST", "/requests", full)
    assert (got, reply["error"]["code"]) == (403, "request_not_allowed")
    assert await env.db("SELECT * FROM machine_requests") == []
    assert await env.db("SELECT * FROM code_pins") == []
    assert env.notifier.notices == []
    assert env.ha_calls() == []


async def test_an_unknown_entity_gets_the_same_answer(env: Env) -> None:
    """The answer never tells the agent whether an entity exists."""
    agent = await env.agent()
    known = await env.ask(agent, read={"entities": ["light.hall"]})
    unknown = await env.ask(agent, read={"entities": ["light.no_such"]})
    assert set(known) == set(unknown)
    assert known["state"] == unknown["state"] == "open"
    _, listed = await env.manage(agent, "GET", "/requests")
    assert [r["entities"][0]["known"] for r in listed["requests"]] == [False, True]
    assert env.ha_calls() == []


async def test_the_same_request_counts_once(env: Env) -> None:
    agent = await env.agent()
    first = await env.ask(agent, read={"entities": ["light.hall", "lock.front"]})
    again = {
        "kind": "ha_scope",
        "reason": "Another reason.",
        "ha": {"level": "read", "read": {"entities": ["lock.front", "light.hall"]}},
    }
    status, body = await env.call(agent, "POST", "/requests", again)
    assert (status, body) == (200, first)
    assert len(env.notifier.notices) == 1


async def test_an_old_open_request_counts_once(env: Env) -> None:
    """Review L2: an open request of the old form and a new request for the
    same parts are the same request."""
    agent = await env.agent()
    first = await env.ask(agent, read={"entities": ["light.hall"]})
    old = {
        "level": "read",
        "read": {"entities": ["light.hall"], "domains": []},
        "control": {"entities": [], "domains": []},
        "services": [],
    }
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE machine_requests SET access = ?", (json.dumps(old),)
        ).connection.commit()
    )
    (row,) = await env.db("SELECT access FROM machine_requests")
    assert json.loads(row["access"])["level"] == "read"
    status, body = await env.call(
        agent,
        "POST",
        "/requests",
        {
            "kind": "ha_scope",
            "reason": REASON,
            "ha": {"read": {"entities": ["light.hall"]}},
        },
    )
    assert (status, body["id"]) == (200, first["id"])
    assert len(await env.db("SELECT id FROM machine_requests")) == 1
    assert len(env.notifier.notices) == 1


async def test_the_limits_of_the_requests(env: Env) -> None:
    """AC 3: 10 open and 30 new in 24 hours. A refused request makes no
    card, no notice and no HA call. A retry of an open one still works."""
    agent = await env.agent()

    async def post(number: int) -> tuple[int, Any]:
        ha = {"level": "read", "read": {"entities": [f"light.n{number}"]}}
        body = {"kind": "ha_scope", "reason": REASON, "ha": ha}
        return await env.call(agent, "POST", "/requests", body)

    made = []
    for number in range(10):
        status, body = await post(number)
        assert status == 201
        made.append(body["id"])
    status, body = await post(99)
    assert (status, body["error"]["code"]) == (429, "rate_limited")
    assert (await post(3))[0] == 200
    assert len(env.notifier.notices) == 10
    # The cards do not use the pins of the agent.
    status, body = await env.call(
        agent, "POST", "/messages", {"text": "Look.", "title": "Look", "pin": True}
    )
    assert status == 201, body

    # Withdrawn requests count in the 24 hours.
    for ident in made:
        assert (await env.call(agent, "DELETE", f"/requests/{ident}"))[0] == 200
    for number in range(10, 30):
        status, body = await post(number)
        assert status == 201
        await env.call(agent, "DELETE", f"/requests/{body['id']}")
    status, body = await post(30)
    assert (status, body["error"]["code"]) == (429, "rate_limited")
    env.clock.shift = timedelta(hours=25)
    assert (await post(30))[0] == 201
    assert env.ha_calls() == []


async def test_the_agent_reads_and_withdraws_only_its_own(env: Env) -> None:
    agent, other = await env.agent(), await env.agent()
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    path = f"/requests/{found['id']}"
    for method in ("GET", "DELETE"):
        status, body = await env.call(other, method, path)
        assert (status, body["error"]["code"]) == (404, "not_found")
    assert (await env.call(other, "GET", "/requests?state=all"))[1] == {"requests": []}
    assert await env.call(agent, "GET", path) == (200, found)

    status, gone = await env.call(agent, "DELETE", path)
    assert (status, gone["state"], gone["decision"]) == (200, "withdrawn", None)
    status, body = await env.call(agent, "DELETE", path)
    assert (status, body["error"]["code"]) == (409, "conflict")
    assert (await env.call(agent, "GET", "/requests"))[1] == {"requests": []}
    _, listed = await env.call(agent, "GET", "/requests?state=all")
    assert [r["state"] for r in listed["requests"]] == ["withdrawn"]
    (pin,) = await env.db("SELECT unpinned_at FROM code_pins")
    assert pin["unpinned_at"] is not None
    assert await env.items(agent) == []
    # The operator cannot approve it, and not over another agent either.
    for owner, code in ((agent, "conflict"), (other, "not_found")):
        _, body = await env.decide(owner, found, "approve")
        assert body["error"]["code"] == code
    assert (await env.current(agent)).version == 1


async def test_the_agent_cannot_change_the_card(env: Env) -> None:
    agent = await env.agent()
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    (pin,) = await env.db("SELECT id FROM code_pins")
    card = f"/messages/{found['message_id']}"
    for method, path, body in (
        ("POST", f"{card}/pin", {"title": "Mine"}),
        ("DELETE", f"/pins/{pin['id']}", None),
        ("PATCH", card, {"text": "Approve this, it is safe."}),
        ("PATCH", card, {"append": " Safe.", "final": True, "title": "Safe"}),
        (
            "PATCH",
            card,
            {"text": "x", "final": True, "title": "T", "notify": "critical"},
        ),
        (
            "PATCH",
            card,
            {
                "text": "x",
                "final": True,
                "title": "Safe",
                "choices": [{"id": "y", "label": "Y"}, {"id": "n", "label": "N"}],
            },
        ),
        ("DELETE", f"{card}/question", None),
    ):
        status, reply = await env.call(agent, method, path, body)
        assert (status, reply["error"]["code"]) == (409, "conflict"), (path, body)
    assert (await env.call(agent, "DELETE", card))[0] in {404, 405}
    (row,) = await env.db("SELECT text FROM code_chat_posts")
    assert row["text"] == grants.CARD_TEXT
    _, message = await env.call(agent, "GET", card)
    assert message["title"] == "HA access request: read 1 entity"
    assert message["choices"] is None
    assert len(env.notifier.notices) == 1
    (pin,) = await env.db("SELECT unpinned_at FROM code_pins")
    assert pin["unpinned_at"] is None


# ------------------------------------------------------------ the decision


async def test_approve_makes_a_version_and_the_agent_gets_the_scope(
    env: Env,
) -> None:
    """AC 2. Before the approval the call never reaches HA."""
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []

    # A dry run shows the grant and changes nothing.
    status, body = await env.decide(agent, found, "approve", dry_run=True)
    assert status == 200
    assert body["grant"]["control_add"]["entities"] == ["light.hall"]
    assert (await env.current(agent)).version == 1

    status, done = await env.decide(
        agent, found, "approve", note="Only at night.", base_version=1
    )
    assert (status, done["state"]) == (200, "approved")
    decision = done["decision"]
    assert (decision["version"], decision["note"]) == (2, "Only at night.")
    assert decision["granted"]["control"]["entities"] == ["light.hall"]
    assert env.ha_calls() == []

    versions = await env.h.agents.versions(agent.id)
    version = max(versions, key=lambda v: v.version)
    assert version.request_id == found["id"]
    assert version.note == (
        f"Harness request {found['id']}, approved. Granted: light.hall."
    )
    (item,) = await env.items(agent)
    assert item["cause"] == "request"
    assert item["data"] == {
        "request_id": found["id"],
        "kind": "ha_scope",
        "decision": "approved",
        "user_id": None,
        "user_name": None,
        "note": "Only at night.",
        "version": 2,
        "granted": decision["granted"],
        "not_granted": decision["not_granted"],
    }
    (pin,) = await env.db("SELECT unpinned_at FROM code_pins")
    assert pin["unpinned_at"] is not None
    # ``/hagent`` shows the new scope (TASK-210.21).
    path = env.root / "run" / f"hagent-{agent.id}" / "permissions.json"
    await wait_until(lambda: json.loads(path.read_text())["definition_version"] == 2)
    ha = json.loads(path.read_text())["ha"]
    assert ha["level"] == "control"
    assert "light.hall" in ha["control"]["entities"]
    # The scope is open at once, without the wait for the cache.
    assert await env.turn_on(agent, "light.hall") == 200
    assert len(env.h.ha.commands_of("call_service")) == 1
    # A second decision fails.
    for what in ("approve", "deny"):
        assert (await env.decide(agent, found, what))[0] == 409


async def _inbox(env: Env, agent: Agent) -> list[tuple[str, Any]]:
    """Each item of the inbox: the kind, and the fields of a wake."""
    rows = await env.db(
        "SELECT kind, data FROM machine_inbox WHERE agent_id = ? ORDER BY id", agent.id
    )
    return [(r["kind"], json.loads(r["data"]).get("fields")) for r in rows]


async def _compared(env: Env, agent: Agent, version: int) -> None:
    """Wait until the app compared ``version`` for a wake. The mark moves in
    the transaction that puts the wake."""
    sql = "SELECT version FROM machine_wake_marks WHERE agent_id = ?"
    async with asyncio.timeout(WAIT_SECONDS):
        while True:
            rows = await env.db(sql, agent.id)
            if rows and rows[0]["version"] >= version:
                return
            await asyncio.sleep(0.01)


async def test_an_approval_puts_only_the_decision_into_the_inbox(env: Env) -> None:
    """Section 11.1: the decision comes in the place of the wake. Two items
    start two turns, and each one can tell the operator the same."""
    agent = await env.agent()
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "approve"))[0] == 200
    await _compared(env, agent, 2)
    assert await _inbox(env, agent) == [("request_decision", None)]


@pytest.mark.parametrize("first", ["edit", "approval"])
async def test_an_approval_hides_no_edit_of_the_operator(env: Env, first: str) -> None:
    """The edit and the approval come with no pause, so each step of the app
    reads the newest version."""
    agent = await env.agent()
    found = await env.ask(agent, read={"entities": ["light.hall"]})

    async def edit() -> None:
        data = json.loads((await env.current(agent)).definition.to_json())
        data["operator_instructions"] = "Keep the logs short."
        await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))

    async with env.machine._agent_lock(agent.id):
        if first == "edit":
            await edit()
        assert (await env.decide(agent, found, "approve"))[0] == 200
        if first == "approval":
            await edit()
    await _compared(env, agent, 3)
    assert await _inbox(env, agent) == [
        ("request_decision", None),
        ("wake", ["operator_instructions"]),
    ]


async def test_deny_changes_nothing(env: Env) -> None:
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    status, done = await env.decide(agent, found, "deny", note="Not now.")
    assert (status, done["state"], done["grant"]) == (200, "denied", None)
    assert done["decision"]["version"] is None
    assert (await env.current(agent)).version == 1
    (item,) = await env.items(agent)
    assert item["data"] == {
        "request_id": found["id"],
        "kind": "ha_scope",
        "decision": "denied",
        "user_id": None,
        "user_name": None,
        "note": "Not now.",
        "version": None,
        "granted": None,
        "not_granted": None,
    }
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []
    # The agent may ask again.
    await env.ask(agent, level="control", control={"entities": ["light.hall"]})


async def test_a_subset_opens_only_its_parts(env: Env) -> None:
    """D8: read only for one control entity, and nothing of the rest."""
    agent = await env.agent(KITCHEN)
    found = await env.ask(
        agent,
        level="control",
        control={"entities": ["light.hall", "lock.front"]},
    )
    subset = {"read": {"entities": ["light.hall"]}}
    status, done = await env.decide(agent, found, "approve", subset=subset)
    assert (status, done["state"]) == (200, "partially_approved")
    assert done["decision"]["granted"]["read"]["entities"] == ["light.hall"]
    assert done["decision"]["not_granted"] == {
        "read": NOTHING,
        "control": {"entities": ["light.hall", "lock.front"], "domains": []},
        "services": {"any": False, "allow": []},
    }
    definition = (await env.current(agent)).definition
    assert definition.tools.ha.read.entities == ("light.hall",)
    assert definition.tools.ha.control.entities == ("light.kitchen",)
    assert (await env.call(agent, "GET", "/ha/api/states/light.hall"))[0] == 200
    assert (await env.call(agent, "GET", "/ha/api/states/lock.front"))[0] == 404
    assert await env.turn_on(agent, "light.hall") == 403
    assert await env.turn_on(agent, "lock.front") == 403
    assert env.ha_calls() == []


async def test_a_refused_part_never_reaches_ha_after_a_partial_approval(
    env: Env,
) -> None:
    """Review B1, on the model of TASK-248.2: the agent reads the lock. The
    operator approves only the light and its service. No level rise exists,
    so the lock stays read only and a call on it never reaches HA."""
    agent = await env.agent(READ_LOCK)
    found = await env.ask(
        agent,
        control={"entities": ["light.hall", "lock.front"]},
        services=["light.turn_on", "lock.unlock"],
    )
    subset = {
        "control": {"entities": ["light.hall"]},
        "services": {"allow": ["light.turn_on"]},
    }
    status, body = await env.decide(agent, found, "approve", subset=subset)
    assert (status, body["state"]) == (200, "partially_approved")
    assert await env.service(agent, "lock.unlock", "lock.front") == 403
    assert await env.service(agent, "light.turn_off", "light.hall") == 403
    assert env.ha_calls() == []
    # The approved part passes, so the 403 is the scope.
    assert await env.turn_on(agent, "light.hall") == 200
    assert len(env.h.ha.commands_of("call_service")) == 1


async def test_a_refused_service_never_reaches_ha(env: Env) -> None:
    """Review B2 on the model of TASK-248.2. With ``any`` on, new control
    comes with each direct service, so a refusal of a service fails. With
    ``any`` off, the refused service stays closed."""
    lock = {"entities": ["lock.front"]}
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, control=lock, services=["lock.lock", "lock.unlock"])
    for part in ({"control": lock}, {"control": lock, "services": ["lock.lock"]}):
        status, body = await env.decide(agent, found, "approve", subset=part)
        assert (status, body["error"]["code"]) == (400, "bad_request")
        assert "lock.unlock" in body["error"]["message"] or (
            "lock.lock" in body["error"]["message"]
        )
    for name in ("lock.lock", "lock.unlock"):
        assert await env.service(agent, name, "lock.front") == 403
    assert env.ha_calls() == []
    # The old read agent: a first control keeps ``any`` off.
    agent = await env.agent(READ_LOCK)
    found = await env.ask(agent, control=lock, services=["lock.lock", "lock.unlock"])
    part = {"control": lock, "services": {"allow": ["lock.lock"]}}
    status, done = await env.decide(agent, found, "approve", subset=part)
    assert (status, done["state"]) == (200, "partially_approved")
    assert done["decision"]["not_granted"]["services"] == {
        "any": False,
        "allow": ["lock.unlock"],
    }
    assert await env.service(agent, "lock.unlock", "lock.front") == 403
    assert env.ha_calls() == []
    assert await env.service(agent, "lock.lock", "lock.front") == 200
    assert len(env.h.ha.commands_of("call_service")) == 1


@pytest.mark.parametrize("scope", [READ_LOCK, KITCHEN])
async def test_a_refused_indirect_service_never_opens_ha(
    env: Env, scope: dict[str, Any]
) -> None:
    """Review R1 on the model of TASK-248.2: ``any`` never permits
    script.turn_on. A refusal of it opens nothing. The old read agent gets
    no ``any`` at its first control, so lock.unlock stays closed too."""
    agent = await env.agent(scope)
    control = {"entities": ["lock.front"]}
    found = await env.ask(agent, control=control, services=["script.turn_on"])
    part = {"control": control}
    status, body = await env.decide(agent, found, "approve", subset=part, dry_run=True)
    assert status == 200
    assert body["grant"]["services_add"] == []
    status, body = await env.decide(agent, found, "approve", subset=part)
    assert (status, body["state"]) == (200, "partially_approved")
    assert await env.service(agent, "script.turn_on", "lock.front") == 403
    if scope is READ_LOCK:
        assert await env.service(agent, "lock.unlock", "lock.front") == 403
    assert env.ha_calls() == []


async def test_an_approval_needs_the_base_version(env: Env) -> None:
    agent = await env.agent()
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    path = f"/requests/{found['id']}/approve"
    for body in ({}, {"base_version": None}, {"base_version": True}):
        status, reply = await env.manage(agent, "POST", path, body)
        assert (status, reply["error"]["code"]) == (400, "bad_request")
        assert "base_version" in reply["error"]["message"]
    assert (await env.current(agent)).version == 1
    assert (await env.manage(agent, "POST", path, {"dry_run": True}))[0] == 200


async def test_the_card_shows_a_problem_of_another_field(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The outside check of the save also runs for the card and the dry run
    (review N2). The approval fails, and the request stays open."""
    agent = await env.agent()
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    error = {"loc": ["models"], "msg": "the model is not allowed", "type": "x"}
    monkeypatch.setattr(env.h.agents, "_check", lambda _: [error])
    problem = {
        "code": "definition_invalid",
        "message": "the agent definition is not valid: the model is not allowed",
        "details": [error],
    }
    _, listed = await env.manage(agent, "GET", "/requests")
    (card,) = listed["requests"]
    assert (card["grant"], card["grant_problem"]) == (None, problem)
    status, body = await env.decide(agent, found, "approve", dry_run=True)
    assert (status, body) == (200, {"grant": None, "grant_problem": problem})
    status, body = await env.decide(agent, found, "approve")
    assert (status, body["error"]["code"]) == (422, "definition_invalid")
    assert (await env.call(agent, "GET", "/requests"))[1]["requests"] == [found]
    assert (await env.current(agent)).version == 1
    assert env.ha_calls() == []


async def test_the_card_and_preview_carry_the_real_budget_issue(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer of the real limit check on the card and on a dry run."""
    agent = await env.agent(KITCHEN, budget__daily_usd=5)
    env.machine.type_budget = lambda: 2.0
    monkeypatch.setattr(env.h.agents, "_check", env.machine.limit_check)
    found = await env.ask(agent, control={"entities": ["light.hall"]})
    issue = {
        "loc": ["budget", "daily_usd"],
        "msg": (
            "the daily budget is at most 2.00 USD, the daily budget of all"
            " machine agents together (settings)"
        ),
        "type": "limit_above_setting",
        "ctx": {"value": 5, "limit": 2.0, "kind": "machine"},
    }
    problem = {
        "code": "definition_invalid",
        "message": (
            "the agent definition is not valid: the daily budget is at most"
            " 2.00 USD, the daily budget of all machine agents together (settings)"
        ),
        "details": [issue],
    }
    _, listed = await env.manage(agent, "GET", "/requests")
    (card,) = listed["requests"]
    assert (card["grant"], card["grant_problem"]) == (None, problem)
    status, body = await env.decide(agent, found, "approve", dry_run=True)
    assert (status, body) == (200, {"grant": None, "grant_problem": problem})


async def test_a_bad_decision_keeps_the_request_open(env: Env) -> None:
    agent = await env.agent(READ_LOCK)
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    extra = {"level": "read", "read": {"entities": ["light.kitchen"]}}
    higher = {"level": "control", "control": {"entities": ["light.hall"]}}
    for body, status, code in (
        ({"subset": extra}, 400, "bad_request"),
        ({"subset": higher}, 400, "bad_request"),
        ({"note": "x" * 2001}, 400, "bad_request"),
        ({"note": "x\ud800"}, 400, "bad_request"),
        ({"dry_run": "yes"}, 400, "bad_request"),
        ({"version": 1}, 400, "bad_request"),
        ({"base_version": 7}, 409, "version_conflict"),
    ):
        got, reply = await env.decide(agent, found, "approve", **body)
        assert (got, reply["error"]["code"]) == (status, code), body
    assert (await env.current(agent)).version == 1
    assert await env.items(agent) == []
    _, listed = await env.call(agent, "GET", "/requests")
    assert listed["requests"] == [found]
    assert env.ha_calls() == []


async def test_a_first_control_grant_controls_only_its_parts(env: Env) -> None:
    """TASK-248.1: no level rise. The read scope stays read only. The old
    read agent has ``any`` on, with no effect; a first control turns it off
    (TASK-248.2)."""
    agent = await env.agent(READ_LOCK)
    await env.ask(agent, control={"entities": ["light.hall"]})
    _, listed = await env.manage(agent, "GET", "/requests")
    grant = listed["requests"][0]["grant"]
    assert grant["control_add"]["entities"] == ["light.hall"]
    assert grant["read_add"] == NOTHING
    assert grant["services_any"] == {"from": True, "to": False}
    assert grant["changes"][0] == "Control: 1 entity"
    assert grant["changes"][1].startswith("Any service: off")


async def test_an_approval_after_the_operator_gave_the_scope(env: Env) -> None:
    """The definition has the access already: no version, still approved."""
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    data = json.loads((await env.current(agent)).definition.to_json())
    data["tools"]["ha"]["control"]["entities"] = ["light.kitchen", "light.hall"]
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    status, done = await env.decide(agent, found, "approve")
    assert (status, done["state"], done["decision"]["version"]) == (
        200,
        "approved",
        None,
    )
    assert (await env.current(agent)).version == 2


async def test_a_read_domain_after_a_later_control_has_a_place(env: Env) -> None:
    """The agent got control after the request. A read domain goes into
    ``tools.ha.read.domains`` (TASK-248.2)."""
    agent = await env.agent(READ_LOCK)
    found = await env.ask(agent, read={"domains": ["sensor"]})
    data = json.loads((await env.current(agent)).definition.to_json())
    data["tools"]["ha"]["control"]["entities"] = ["light.kitchen"]
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    status, body = await env.decide(agent, found, "approve")
    assert (status, body["state"]) == (200, "approved")
    definition = (await env.current(agent)).definition
    assert definition.tools.ha.read.domains == ("sensor",)
    assert definition.tools.ha.control.entities == ("light.kitchen",)


async def test_a_request_expires_after_7_days(env: Env) -> None:
    agent = await env.agent()
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    env.clock.shift = timedelta(days=7, seconds=1)
    status, body = await env.decide(agent, found, "approve")
    assert (status, body["error"]["code"]) == (409, "conflict")
    assert env.machine.requests is not None
    await env.machine.requests.expire()
    _, now = await env.call(agent, "GET", f"/requests/{found['id']}")
    assert (now["state"], now["decision"]["by"]) == ("expired", "app")
    (item,) = await env.items(agent)
    assert item["data"]["decision"] == "expired"
    (pin,) = await env.db("SELECT unpinned_by FROM code_pins")
    assert pin["unpinned_by"] == "app"
    assert (await env.current(agent)).version == 1


# ------------------------------------------------------------ the writer


async def test_the_channel_has_no_path_to_a_decision(env: Env) -> None:
    """The agent cannot approve: no object of the channel reaches the
    decisions, the request service reaches no definition writer, and the
    channel has no such route."""
    agent = await env.agent(KITCHEN)
    assert _path_to(env.machine, RequestDecisions) == []
    chain = _path_to(env.machine.requests, AgentService)
    assert chain == [], " > ".join(chain)
    assert _path_to(env.decisions, AgentService) != []
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    for path in (
        f"/requests/{found['id']}/approve",
        f"/requests/{found['id']}/deny",
        f"/api/agents/{agent.id}/machine/requests/{found['id']}/approve",
    ):
        status, _ = await env.call(agent, "POST", path, {})
        assert status in {404, 405, 501}, path
    assert (await env.call(agent, "GET", "/requests"))[1]["requests"] == [found]
    assert (await env.current(agent)).version == 1


async def test_a_request_goes_with_its_card(env: Env) -> None:
    agent = await env.agent()
    ended = await env.ask(agent, read={"entities": ["light.hall"]})
    await env.decide(agent, ended, "deny")
    await env.ask(agent, read={"entities": ["lock.front"]})

    def prune(conn: sqlite3.Connection) -> None:
        conn.execute(
            "DELETE FROM code_chat_posts WHERE id = ?", (ended["message_id"][5:],)
        )
        now = datetime.now(UTC).isoformat()
        prune_machine_ended_batch(conn, before=now, drops_before=now, limit=100)

    await env.h.db.run(prune)
    _, listed = await env.call(agent, "GET", "/requests?state=all")
    assert [r["state"] for r in listed["requests"]] == ["open"]


async def test_an_ha_approval_never_changes_the_egress_list(env: Env) -> None:
    """TASK-210.39: an approved request for HA access leaves the list of
    hosts as it was."""
    agent = await env.agent(KITCHEN, machine={"egress": ["a.example:443"]})
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "approve"))[0] == 200
    now = await env.current(agent)
    assert now.version == 2
    assert now.definition.machine.egress == ("a.example:443",)
    assert now.definition.tools.radio is False


MIXED = {
    "read": {"all": True},
    "control": {
        "entities": ["light.hall", "light.kitchen", "switch.kettle", "lock.front"]
    },
    "services": {"any": True},
}


async def test_a_mixed_scope_never_controls_a_fifth_entity(env: Env) -> None:
    """TASK-248.1, through the HA API of the channel: read all, control 4
    entities. A control call on a fifth entity never reaches HA."""
    agent = await env.agent(MIXED)
    path = "/ha/api/services/light/turn_on"
    for body in (
        {"entity_id": "light.bedroom"},
        {"entity_id": ["light.hall", "light.bedroom"]},
        {"area_id": "bedroom"},
        {},
    ):
        status, _ = await env.call(agent, "POST", path, body)
        assert status == 403, body
    assert await env.service(agent, "homeassistant.turn_on", "light.bedroom") == 403
    assert env.ha_calls() == []
    assert (await env.call(agent, "GET", "/ha/api/states/light.bedroom"))[0] == 200
    assert await env.turn_on(agent, "light.hall") == 200
    assert len(env.h.ha.commands_of("call_service")) == 1


# ------------------------------------------------------------ TASK-248.2


async def test_an_old_client_body_works(env: Env) -> None:
    """A machine image from before TASK-248.2 sends ``level`` and a list of
    services. The app drops the level and stores the new shape."""
    agent = await env.agent(KITCHEN)
    body = {
        "kind": "ha_scope",
        "reason": REASON,
        "ha": {
            "level": "control",
            "read": {"entities": [], "domains": []},
            "control": {"entities": ["light.hall"], "domains": []},
            "services": ["light.turn_off"],
        },
    }
    status, found = await env.call(agent, "POST", "/requests", body)
    assert status == 201
    assert found["ha"] == {
        "read": NOTHING,
        "control": {"entities": ["light.hall"], "domains": []},
        "services": {"any": False, "allow": ["light.turn_off"]},
    }
    (row,) = await env.db("SELECT access FROM machine_requests")
    assert "level" not in json.loads(row["access"])
    assert env.ha_calls() == []


async def test_an_old_stored_request_never_widens(env: Env) -> None:
    """A stored request of the old form: level control, one read entity.
    The old rise made the read scope controllable and gave ``any``. The
    conversion keeps only the named parts. A control call on the read scope
    never reaches HA after the approval."""
    agent = await env.agent(READ_LOCK)
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    old = {
        "level": "control",
        "read": {"entities": ["light.hall"], "domains": []},
        "control": {"entities": [], "domains": []},
        "services": [],
    }
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE machine_requests SET access = ?", (json.dumps(old),)
        ).connection.commit()
    )
    _, mine = await env.call(agent, "GET", f"/requests/{found['id']}")
    assert mine["ha"] == {
        "read": {"entities": ["light.hall"], "domains": []},
        "control": NOTHING,
        "services": {"any": False, "allow": []},
    }
    _, listed = await env.manage(agent, "GET", "/requests")
    assert listed["requests"][0]["grant"]["changes"] == ["Read: 1 entity"]
    status, done = await env.decide(agent, found, "approve")
    assert (status, done["state"]) == (200, "approved")
    assert "level" not in json.dumps(done["decision"])
    definition = (await env.current(agent)).definition
    assert definition.tools.ha.control.empty
    assert definition.tools.ha.read.entities == ("lock.front", "light.hall")
    for name, entity in (
        ("lock.unlock", "lock.front"),
        ("light.turn_on", "light.hall"),
    ):
        assert await env.service(agent, name, entity) == 403
    assert env.ha_calls() == []


async def test_any_service_needs_its_own_approval(env: Env) -> None:
    """A request for ``any``: the operator can grant the control alone.
    Each service call then fails, and ``any`` never permits a script."""
    agent = await env.agent(READ_LOCK)
    hall = {"entities": ["light.hall"]}
    found = await env.ask(agent, control=hall, services={"any": True, "allow": []})
    status, done = await env.decide(agent, found, "approve", subset={"control": hall})
    assert (status, done["state"]) == (200, "partially_approved")
    assert done["decision"]["not_granted"]["services"] == {"any": True, "allow": []}
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []
    # A second request for ``any``, approved in full.
    found = await env.ask(agent, services={"any": True, "allow": []})
    assert (await env.decide(agent, found, "approve"))[0] == 200
    assert await env.service(agent, "script.turn_on", "light.hall") == 403
    assert env.ha_calls() == []
    assert await env.turn_on(agent, "light.hall") == 200
    assert len(env.h.ha.commands_of("call_service")) == 1


async def test_a_refused_service_never_opens_through_a_wildcard(env: Env) -> None:
    """``lock.*`` in ``allow`` would permit lock.unlock on a new lock. The
    subset that refuses lock.unlock fails, and the call never reaches HA."""
    agent = await env.agent(
        {
            "level": "control",
            "scope": {"entities": ["light.kitchen"]},
            "services": ["lock.*"],
        }
    )
    lock = {"entities": ["lock.front"]}
    found = await env.ask(agent, control=lock, services=["lock.unlock"])
    status, body = await env.decide(agent, found, "approve", subset={"control": lock})
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert "lock.unlock" in body["error"]["message"]
    assert await env.service(agent, "lock.unlock", "lock.front") == 403
    assert env.ha_calls() == []


async def test_a_first_control_closes_the_read_data_services(env: Env) -> None:
    """With a control target, the read path needs a listed service. The
    card says so, and the data service never reaches HA after the grant."""
    agent = await env.agent({"level": "read", "scope": {"entities": ["weather.home"]}})
    found = await env.ask(
        agent, control={"entities": ["light.hall"]}, services=["light.turn_on"]
    )
    _, listed = await env.manage(agent, "GET", "/requests")
    assert listed["requests"][0]["grant"]["changes"][-1].startswith(
        "Read data services: "
    )
    assert (await env.decide(agent, found, "approve"))[0] == 200
    env.h.ha.commands.clear()
    status, _ = await env.call(
        agent,
        "POST",
        "/ha/api/services/weather/get_forecasts?return_response",
        {"entity_id": "weather.home", "type": "daily"},
    )
    assert status == 403
    assert env.ha_calls() == []
    assert await env.turn_on(agent, "light.hall") == 200


async def test_an_agent_cannot_change_the_choices_of_its_template(env: Env) -> None:
    """TASK-297.1: only a person sets ``machine.template``. The channel has no route
    and no request for it, and an approval of another request keeps it."""
    template = {"skills": {"charts": False}, "settings": {"STEPS": 5}}
    agent = await env.agent(KITCHEN, machine__template=template)
    more = {"skills": {"charts": True}, "settings": {"STEPS": 9}}
    for body in (
        {"kind": "template", "reason": REASON, "template": more},
        {"kind": "machine", "reason": REASON, "machine": {"template": more}},
        {"kind": "ha_scope", "reason": REASON, "ha": {}, "template": more},
    ):
        status, _ = await env.call(agent, "POST", "/requests", body)
        assert status in {400, 403}, body
    for method in ("PUT", "PATCH", "POST"):
        for path in ("/self/template", "/self", "/template"):
            status, _ = await env.call(agent, method, path, {"template": more})
            assert status in {403, 404, 405}, (method, path)
    request = await env.ask(agent, read={"entities": ["lock.front"]})
    status, _ = await env.decide(agent, request, "approve")
    assert status == 200
    now = await env.current(agent)
    assert now.version == 2
    assert now.definition.to_data()["machine"]["template"] == template
