"""TASK-267.5: an agent names the people who get a notice or a question.

A name is an address, not a permission: each person reads and answers each
message. No test needs a push service or HA.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import pytest
from hagent_app.common.people import Person
from hagent_app.login.sessions import IDLE_SECONDS, Sessions
from hagent_app.pins.notify import NoticeSender, PinNotice, PinTargets, Receiver
from hagent_app.storage import Database
from test_login import db as db  # noqa: PLC0414 - the fixture
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_people import _chat_routes, _ui
from test_push import PHONES, Devices, Phones, Services

ANN = Person("ann", "Ann")
BOB = Person("bob", "Bob")
CARL = Person("carl", "Carl")
CHOICES = [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]
NOTICE = {"text": "Water under the sink.", "title": "Leak", "notify": "normal"}
SERVICES = ("mobile_app_ann", "mobile_app_bob", "mail")


class Ways:
    """The Web Push devices, the phones in HA and the notify services."""

    def __init__(self, env: Env, devices: Devices, targets: PinTargets) -> None:
        self.devices, self.phones, self.services = devices, Phones(PHONES), Services()
        env.machine.people = lambda: [ANN, BOB, CARL]
        env.pins.push = devices
        env.pins.targets = lambda: targets
        env.pins.notifier = NoticeSender(
            self.services,  # type: ignore[arg-type]
            lambda: targets,
            lambda: self.phones,
            push=devices,
        )
        self._env = env

    async def sent(self) -> tuple[list[str], list[str], list[str]]:
        """The people with a Web Push notice, the phones in HA and the services."""
        await asyncio.gather(*self._env.pins._tasks)
        return (
            [user for _kind, user in self.devices.sent],
            [service for service, _critical in self.phones.sent],
            self.services.called,
        )


async def _refused(env: Env, agent_id: str, body: Any, code: str) -> str:
    status, found = await env.call(agent_id, "POST", "/messages", body)
    assert found["error"]["code"] == code, found
    assert status == (404 if code == "person_not_found" else 400)
    return str(found["error"]["message"])


async def _entry(env: Env, agent_id: str) -> dict[str, Any]:
    response = await env.api.get(f"/api/agents/{agent_id}/machine/chat")
    found = (await response.json())["entries"][0]
    assert isinstance(found, dict)
    return found


# --------------------------------------------------- the list of the people (AC1)


async def test_the_people_are_those_with_a_live_session(db: Database) -> None:
    now = [1_000_000.0]
    sessions = Sessions(db, lambda: now[0])
    await sessions.create(Person("b", "bob"))
    now[0] += IDLE_SECONDS - 10
    await sessions.create(Person("a", "Old name"))
    now[0] += 1
    await sessions.create(Person("a", "Zoe"))
    await sessions.create(Person("c", "Carl"))
    # One entry for two sessions of one person, with the newest name.
    assert [(p.id, p.name) for p in sessions.people()] == [
        ("b", "bob"),
        ("c", "Carl"),
        ("a", "Zoe"),
    ]
    # The session of Bob ended, but no sweep ran.
    now[0] += 20
    assert [p.id for p in sessions.people()] == ["c", "a"]


# ------------------------------------------------- only they get the notice (AC2)


async def test_only_the_named_people_get_the_notice(env: Env) -> None:
    ways = Ways(env, Devices("ann", "carl"), PinTargets(("ann", "bob"), SERVICES))
    agent = await env.machine_agent()
    posted = await env.post(agent.id, {**NOTICE, "to": ["ann"]})
    assert posted["to"] == [{"id": "ann", "name": "Ann"}]
    assert posted["notice"] == "sent"
    assert await ways.sent() == (["ann"], [], [])
    # The agent and each person can still read who it is for.
    _, read = await env.call(agent.id, "GET", "/messages")
    assert read["messages"][0]["to"] == posted["to"]
    entry = await _entry(env, agent.id)
    assert entry["to"] == posted["to"]
    assert [r["id"] for r in entry["notice_to"]] == ["ann"]


async def test_a_message_with_no_name_goes_to_everyone(env: Env) -> None:
    ways = Ways(env, Devices("ann", "carl"), PinTargets(("bob",), ("mail",)))
    agent = await env.machine_agent()
    posted = await env.post(agent.id, NOTICE)
    assert posted["to"] is None
    assert await ways.sent() == (["ann", "carl"], ["mobile_app_bob"], ["mail"])


@pytest.mark.parametrize("critical", [True, False])
@pytest.mark.parametrize("to", [(), (ANN,)])
async def test_a_person_who_lost_access_is_not_replaced(
    critical: bool, to: Sequence[Person]
) -> None:
    """The session of Ann ended between the post and the send. An empty list is
    not everyone."""
    devices, phones, services = Devices("carl"), Phones(PHONES), Services()
    sender = NoticeSender(
        services,  # type: ignore[arg-type]
        lambda: PinTargets(("bob",), SERVICES),
        lambda: phones,
        push=devices,
    )
    notice = PinNotice(
        "a" * 32, "Agent", "", "Leak", "c" * 32, critical=critical, to=tuple(to)
    )
    found = await sender.pin_added(notice)
    assert (devices.sent, phones.sent, services.called) == ([], [], [])
    assert found == tuple(Receiver("person", p.id, p.name, (), False) for p in to)


# ------------------------------------------------------- an unknown person (AC3)


@pytest.mark.parametrize("to", [["dan"], ["ann", "dan"], ["Ann"]])
async def test_an_unknown_person_refuses_the_whole_post(
    env: Env, to: list[str]
) -> None:
    """A name is not an ID."""
    ways = Ways(env, Devices("ann"), PinTargets(("bob",), SERVICES))
    agent = await env.machine_agent()
    message = await _refused(env, agent.id, {**NOTICE, "to": to}, "person_not_found")
    assert to[-1] in message
    for table in ("machine_messages", "code_chat_posts", "code_pins"):
        assert await env.db(f"SELECT * FROM {table}") == []  # noqa: S608
    assert await ways.sent() == ([], [], [])


# ----------------------------------------------------- a question to one person


async def test_another_person_can_answer(env: Env) -> None:
    """The answer says who did it. The question keeps its addressee."""
    ways = Ways(env, Devices("ann", "bob"), PinTargets())
    agent = await env.machine_agent()
    asked = await env.post(
        agent.id, {"text": "Start?", "title": "Q", "choices": CHOICES, "to": ["ann"]}
    )
    assert await ways.sent() == (["ann"], [], [])
    base = f"/api/agents/{agent.id}/machine"
    async with _ui(env.ctx.config, env.ctx, _chat_routes(env)) as ui:
        page = await ui.ok(BOB, "GET", f"{base}/chat")
        assert page["entries"][0]["to"] == [{"id": "ann", "name": "Ann"}]
        found = await ui.ok(
            BOB, "POST", f"{base}/messages/{asked['id']}/answer", {"choice": "yes"}
        )
    assert found["to"] == asked["to"]
    assert found["question"]["answer"]["user_id"] == "bob"
    (item,) = await env.read(agent.id, wait=25)
    assert (item["data"]["user_id"], item["data"]["user_name"]) == ("bob", "Bob")
