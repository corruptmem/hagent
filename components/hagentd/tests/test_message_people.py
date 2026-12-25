"""TASK-267.5: an agent names the people who get a notice or a question.

A name is an address, not a permission: each person reads and answers each
message. No test needs a push service or HA.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from hagent_app.common.people import Person
from hagent_app.login.sessions import IDLE_SECONDS, Sessions
from hagent_app.pins.component import MAX_NOTICES
from hagent_app.pins.notify import NoticeSender, PinNotice, PinTargets, Receiver
from hagent_app.storage import Database
from helpers.fake_ha import FakeHA
from test_login import HA_URL, _options, _running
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


async def test_the_list_has_the_id_and_the_name_only(env: Env) -> None:
    agent = await env.machine_agent()
    assert await env.call(agent.id, "GET", "/people") == (200, {"people": []})
    env.machine.people = lambda: [ANN, BOB]
    assert await env.call(agent.id, "GET", "/people") == (
        200,
        {"people": [{"id": "ann", "name": "Ann"}, {"id": "bob", "name": "Bob"}]},
    )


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


async def test_the_app_gives_the_signed_in_people(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    async with _running(fake_ha, tmp_path, _options(ha_url=HA_URL)) as env:
        machine = next(c for c in env.app._components if c.name == "machine")
        assert machine.people() == []  # type: ignore[attr-defined]
        assert env.login.sessions is not None
        await env.login.sessions.create(ANN)
        assert machine.people() == [ANN]  # type: ignore[attr-defined]


async def test_with_the_login_off_nobody_can_be_named(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    async with _running(fake_ha, tmp_path, _options()) as env:
        assert env.login.people() == []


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


async def test_a_named_person_with_no_device_gets_it_through_ha(env: Env) -> None:
    ways = Ways(env, Devices("ann"), PinTargets(("ann", "bob"), SERVICES))
    agent = await env.machine_agent()
    await env.post(agent.id, {**NOTICE, "to": ["bob"]})
    assert await ways.sent() == ([], ["mobile_app_bob"], [])


async def test_a_message_with_no_name_goes_to_everyone(env: Env) -> None:
    ways = Ways(env, Devices("ann", "carl"), PinTargets(("bob",), ("mail",)))
    agent = await env.machine_agent()
    posted = await env.post(agent.id, NOTICE)
    assert posted["to"] is None
    assert await ways.sent() == (["ann", "carl"], ["mobile_app_bob"], ["mail"])


async def test_a_name_adds_no_phone_of_ha(env: Env) -> None:
    """Bob has a phone in HA, but the operator did not choose it. Nobody else
    gets the notice in the place of Bob."""
    ways = Ways(env, Devices("ann"), PinTargets(("ann",), SERVICES))
    agent = await env.machine_agent()
    for _ in range(MAX_NOTICES + 1):
        posted = await env.post(agent.id, {**NOTICE, "to": ["bob"]})
        # It does not count against the limit of the notices.
        assert posted["notice"] == "no_target"
    assert await ways.sent() == ([], [], [])


async def test_the_message_names_a_person_that_no_way_reached(env: Env) -> None:
    ways = Ways(env, Devices("ann"), PinTargets())
    agent = await env.machine_agent()
    await env.post(agent.id, {**NOTICE, "to": ["bob", "ann"]})
    assert await ways.sent() == (["ann"], [], [])
    assert (await _entry(env, agent.id))["notice_to"] == [
        {"kind": "person", "id": "bob", "name": "Bob", "via": [], "ok": False},
        {"kind": "person", "id": "ann", "name": "Ann", "via": ["push"], "ok": True},
    ]


async def test_a_critical_notice_goes_to_the_named_people_only(env: Env) -> None:
    ways = Ways(env, Devices("ann", "carl"), PinTargets(("ann", "bob"), SERVICES))
    agent = await env.machine_agent(machine={"notify_critical": True})
    body = {**NOTICE, "notify": "critical"}
    posted = await env.post(agent.id, {**body, "to": ["bob", "carl"]})
    assert posted["notice"] == "sent"
    assert await ways.sent() == (["carl"], ["mobile_app_bob"], [])
    assert ways.phones.sent == [("mobile_app_bob", True)]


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


async def test_a_later_pin_keeps_the_people(env: Env) -> None:
    ways = Ways(env, Devices("ann", "carl"), PinTargets(("bob",), SERVICES))
    agent = await env.machine_agent()
    posted = await env.post(agent.id, {**NOTICE, "to": ["ann"]})
    status, pinned = await env.call(
        agent.id, "POST", f"/messages/{posted['id']}/pin", {"title": "Leak"}
    )
    assert (status, pinned["to"]) == (200, posted["to"])
    assert await ways.sent() == (["ann", "ann"], [], [])


async def test_a_draft_names_the_people_at_its_end(env: Env) -> None:
    ways = Ways(env, Devices("ann", "carl"), PinTargets())
    agent = await env.machine_agent()
    draft = await env.post(agent.id, {"draft": True, "text": "Water"})
    path = f"/messages/{draft['id']}"
    end = {"append": ".", "final": True, "title": "Leak", "pin": True}
    status, found = await env.call(agent.id, "PATCH", path, {**end, "to": ["x"]})
    assert (status, found["error"]["code"]) == (404, "person_not_found")
    status, found = await env.call(
        agent.id, "PATCH", path, {"append": ".", "to": ["ann"]}
    )
    assert (status, found["error"]["code"]) == (400, "bad_request")
    # Nothing changed, and the agent can end the draft again.
    _, found = await env.call(agent.id, "GET", path)
    assert (found["state"], found["text"], found["to"]) == ("draft", "Water", None)
    assert await ways.sent() == ([], [], [])
    status, found = await env.call(agent.id, "PATCH", path, {**end, "to": ["ann"]})
    assert (status, found["to"]) == (200, [{"id": "ann", "name": "Ann"}])
    assert await ways.sent() == (["ann"], [], [])


async def test_the_message_keeps_the_name_of_its_time(env: Env) -> None:
    Ways(env, Devices("ann"), PinTargets())
    agent = await env.machine_agent()
    posted = await env.post(agent.id, {**NOTICE, "to": ["ann"]})
    env.machine.people = lambda: [Person("ann", "New")]
    _, found = await env.call(agent.id, "GET", f"/messages/{posted['id']}")
    assert found["to"] == [{"id": "ann", "name": "Ann"}]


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


@pytest.mark.parametrize(
    "body",
    [
        {**NOTICE, "to": []},
        {**NOTICE, "to": "ann"},
        {**NOTICE, "to": ["ann", "ann"]},
        {**NOTICE, "to": [{"id": "ann"}]},
        {**NOTICE, "to": [""]},
        {**NOTICE, "to": ["x" * 101]},
        {**NOTICE, "to": [str(n) for n in range(51)]},
        # No notice goes out: the agent must see its error.
        {"text": "Hi", "to": ["ann"]},
        {"text": "Hi", "draft": True, "to": ["ann"]},
        {"text": "Hi", "kind": "step", "to": ["ann"]},
    ],
)
async def test_a_bad_list_of_people_is_refused(env: Env, body: dict[str, Any]) -> None:
    ways = Ways(env, Devices("ann"), PinTargets())
    agent = await env.machine_agent()
    await _refused(env, agent.id, body, "bad_request")
    assert await env.db("SELECT * FROM machine_messages") == []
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
