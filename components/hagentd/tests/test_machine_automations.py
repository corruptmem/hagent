"""TASK-290: the automations of HA for a machine agent (design-machine section
5.17).

The test plays the agent over its UNIX socket and the operator over the
management API. HA is the fake, with its REST API for automations. The safety
rules:

- A call outside the rights never reaches HA.
- Nothing of a proposal reaches HA before a person approves it, and then HA
  gets exactly the content that the person saw.
- The app never overwrites an edit that it did not see.
- No log line and no audit row holds the content.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from typing import Any

import pytest
from aiohttp import web
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.ha.config_api import MAX_REFUSAL, HAConfigApi
from hagent_app.ha.config_items import digest
from hagent_app.machine import automations as automations_module
from helpers.wait import wait_until
from test_machine_requests import KITCHEN, REASON, Env, env

__all__ = ["env"]

NIGHT = "automation.night"
OTHER = "automation.other"
PACKAGE = "automation.package"
SECRET = "code-4711-private"
CONFIG: dict[str, Any] = {
    "alias": "Night",
    "triggers": [{"trigger": "sun", "event": "sunset"}],
    "conditions": [],
    "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}}],
}
NEW: dict[str, Any] = {
    **CONFIG,
    "description": SECRET,
    "actions": [{"action": "lock.unlock", "target": {"entity_id": "lock.front"}}],
}
VIEW = {"view": True}
PROPOSE = {"view": True, "propose": True}
DIRECT = {"view": True, "change": True}
RUN = {"run": {"entities": [NIGHT]}}


@pytest.fixture
async def home(env: Env) -> Env:
    ha = env.h.ha
    await ha.add_automation(NIGHT, "night1", CONFIG)
    await ha.add_automation(OTHER, "other1", {**CONFIG, "alias": "Other"})
    await ha.add_automation(PACKAGE, None, {**CONFIG, "alias": "Package"}, file=False)
    await wait_until(lambda: env.h.states.get(PACKAGE) is not None)
    return env


async def _agent(env: Env, rights: dict[str, Any] | None = None, **ha: Any) -> Agent:
    if rights is not None:
        ha["automations"] = rights
    agent = await env.agent(ha or KITCHEN)
    env.h.ha.config_calls.clear()
    return agent


def reached(env: Env) -> list[Any]:
    """Each call that reached HA."""
    return [*env.ha_calls(), *env.h.ha.config_calls]


def writes(env: Env) -> list[Any]:
    return [c for c in env.h.ha.config_calls if c[0] != "GET"]


async def _edit(
    env: Env, agent: Agent, config: Any = NEW, base: Any = None, **more: Any
) -> tuple[int, Any]:
    body = {"config": config, "base": base or digest(CONFIG), "reason": REASON, **more}
    return await env.call(agent, "PUT", f"/automations/{NIGHT}", body)


async def _add(env: Env, agent: Agent, config: Any = NEW) -> tuple[int, Any]:
    return await env.call(
        agent, "POST", "/automations", {"config": config, "reason": REASON}
    )


async def _approve(env: Env, agent: Agent, request: Any, **body: Any) -> Any:
    body.setdefault("digest", request["change"]["digest"])
    return await env.manage(agent, "POST", f"/requests/{request['id']}/approve", body)


async def _undo(env: Env, agent: Agent, decided: Any, **more: Any) -> tuple[int, Any]:
    body = {"decided_at": decided["decision"]["at"], **more}
    return await env.manage(agent, "POST", f"/requests/{decided['id']}/undo", body)


async def _audit(env: Env, agent: Agent) -> list[tuple[str, str, str]]:
    rows = await env.h.audit.entries(agent.id)
    return [(r.tool, r.decision, r.status) for r in reversed(rows)]


# ------------------------------------------------------------ the definition


# ------------------------------------------------------ outside the rights

ROUTES: list[tuple[str, str, Any]] = [
    ("GET", "/automations", None),
    ("GET", f"/automations/{NIGHT}", None),
    ("POST", f"/automations/{NIGHT}/run", {"action": "trigger"}),
    ("POST", f"/automations/{OTHER}/run", {"action": "turn_off"}),
    ("POST", "/automations", {"config": NEW, "reason": REASON}),
    (
        "PUT",
        f"/automations/{NIGHT}",
        {"config": NEW, "base": digest(CONFIG), "reason": REASON},
    ),
]


@pytest.mark.parametrize(
    ("rights", "allowed"),
    [
        (None, set[int]()),
        (VIEW, {0, 1}),
        (RUN, {0, 2}),
        ({"propose": True}, {4}),
        ({"change": True}, {4}),
        (PROPOSE, {0, 1, 4, 5}),
    ],
)
async def test_a_call_outside_the_rights_never_reaches_ha(
    home: Env, rights: Any, allowed: set[int]
) -> None:
    """The scope of HA gives no right on the automations, also with control of
    each entity."""
    everything = {"control": {"all": True}, "services": {"any": True}}
    agent = await _agent(home, rights, **everything)
    for number, (method, path, body) in enumerate(ROUTES):
        if number in allowed:
            continue
        status, found = await home.call(agent, method, path, body)
        assert (status, found["error"]["code"]) == (403, "scope_denied"), path
        assert reached(home) == []
    denied = [d for _, d, _ in await _audit(home, agent)]
    assert denied == ["denied"] * (len(ROUTES) - len(allowed))
    assert await home.db("SELECT * FROM machine_requests") == []


# ------------------------------------------------------------ view and run


async def test_view_gives_the_list_the_content_and_the_runs(home: Env) -> None:
    home.h.ha.traces["night1"] = [
        {
            "run_id": str(n),
            "state": "stopped",
            "script_execution": "finished",
            "timestamp": {"start": f"2026-12-0{n}T00:00:00", "finish": None},
            "domain": "automation",
        }
        for n in (1, 3, 2)
    ]
    agent = await _agent(home, VIEW)
    _, found = await home.call(agent, "GET", "/automations")
    rows = {a["entity_id"]: a["can_run"] for a in found["automations"]}
    assert rows == dict.fromkeys([NIGHT, OTHER, PACKAGE, "automation.wake"], False)
    status, one = await home.call(agent, "GET", f"/automations/{NIGHT}")
    assert status == 200
    assert one["config"] == CONFIG
    assert (one["editable"], one["digest"]) == (True, digest(CONFIG))
    assert [r["run_id"] for r in one["runs"]] == ["3", "2", "1"]
    status, _ = await home.call(agent, "GET", "/automations/automation.none")
    assert status == 404


# ------------------------------------------------------------ the proposal


async def test_a_person_sees_the_change_and_approves_it(
    home: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    agent = await _agent(home, PROPOSE)
    status, asked = await _edit(home, agent)
    assert status == 201
    assert (asked["kind"], asked["state"]) == ("automation_change", "open")
    assert asked["change"] == {
        "action": "edit",
        "automation_id": "night1",
        "entity_id": NIGHT,
        "name": "Night",
        "base": digest(CONFIG),
        "digest": digest(NEW),
        "direct": False,
        "writing": False,
        "operation": None,
        "undoing": False,
    }
    # The app checked the content with HA. Nothing is written.
    assert len(home.h.ha.commands_of("validate_config")) == 1
    assert writes(home) == []
    # The same change again is the same request.
    assert (await _edit(home, agent))[1]["id"] == asked["id"]

    _, listed = await home.manage(agent, "GET", "/requests")
    (card,) = listed["requests"]
    assert card["title"] == f"Automation request: change {NIGHT}"
    assert card["entities"][0]["entity_id"] == NIGHT
    assert (card["grant"], card["grant_problem"]) == (None, None)
    (notice,) = home.notifier.notices
    assert SECRET not in str(notice)
    _, seen = await home.manage(agent, "GET", f"/requests/{asked['id']}/content")
    assert seen["digest"] == digest(NEW)
    marks = {(line["mark"], line["text"]) for line in seen["diff"]}
    assert ("-", "- action: light.turn_on") in marks
    assert ("+", "- action: lock.unlock") in marks
    assert seen["names"]["services"] == ["lock.unlock"]
    assert seen["names"]["entities"] == ["lock.front"]

    status, done = await _approve(home, agent, asked, note="Good")
    assert (status, done["state"]) == (200, "approved")
    assert writes(home) == [("POST", "night1", NEW)]
    assert done["decision"]["entity_id"] == NIGHT
    (item,) = await home.items(agent)
    assert item["data"]["decision"] == "approved"
    assert item["data"]["note"] == "Good"
    assert item["data"]["entity_id"] == NIGHT
    # The content is in no log and in no audit row.
    assert SECRET not in caplog.text
    rows = await home.db("SELECT * FROM tool_audit")
    assert SECRET not in json.dumps([dict(r) for r in rows])
    assert await _audit(home, agent) == [
        ("automation.propose", "allowed", "ok"),
        ("automation.propose", "allowed", "ok"),
        ("automation.change", "allowed", "ok"),
    ]


async def test_undo_never_loses_a_later_edit(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    _, done = await _approve(home, agent, asked)
    later = {**NEW, "alias": "By hand"}
    await home.h.ha.add_automation(NIGHT, "night1", later)
    before = writes(home)
    status, found = await _undo(home, agent, done)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert writes(home) == before
    assert home.h.ha.automations["night1"]["alias"] == "By hand"


async def test_a_denial_writes_nothing(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    path = f"/requests/{asked['id']}/deny"
    status, denied = await home.manage(agent, "POST", path, {})
    assert (status, denied["state"]) == (200, "denied")
    assert writes(home) == []
    # The undo of a denial opens the request again.
    status, again = await _undo(home, agent, denied)
    assert (status, again["state"]) == (200, "open")
    assert writes(home) == []


async def test_a_change_in_ha_makes_the_approval_fail(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    await home.h.ha.add_automation(NIGHT, "night1", {**CONFIG, "alias": "By hand"})
    status, found = await _approve(home, agent, asked)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert "changed in Home Assistant" in found["error"]["message"]
    assert writes(home) == []
    del home.h.ha.automations["night1"]
    status, found = await _approve(home, agent, asked)
    assert "no longer in Home Assistant" in found["error"]["message"]
    assert writes(home) == []
    _, listed = await home.manage(agent, "GET", "/requests")
    assert listed["requests"][0]["change"]["writing"] is False


async def test_the_approval_names_the_content_that_the_person_saw(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    path = f"/requests/{asked['id']}/approve"
    for body, wanted in (
        ({"digest": digest(CONFIG)}, 409),
        ({"digest": ""}, 400),
        ({"digest": None}, 400),
        ({"digest": digest(NEW), "base_version": 1}, 400),
        # The approval of a permission does not approve an automation.
        ({"base_version": agent.version}, 400),
        ({"dry_run": True}, 400),
    ):
        status, _ = await home.manage(agent, "POST", path, body)
        assert status == wanted, body
    assert writes(home) == []
    # A digest does not approve a permission.
    access = await home.ask(agent, read={"entities": ["light.hall"]})
    status, _ = await home.decide(agent, access, "approve", digest="x")
    assert status == 400


async def test_two_approvals_write_one_time(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    found = await asyncio.gather(*(_approve(home, agent, asked) for _ in range(3)))
    assert sorted(status for status, _ in found) == [200, 409, 409]
    assert len(writes(home)) == 1


async def test_the_agent_must_read_before_it_changes(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    status, found = await _edit(home, agent, base=digest(NEW))
    assert (status, found["error"]["code"]) == (409, "conflict")
    path = f"/automations/{NIGHT}"
    body = {"config": NEW, "reason": REASON}
    assert (await home.call(agent, "PUT", path, body))[0] == 400
    assert (await _edit(home, agent, CONFIG))[0] == 409
    assert (await _edit(home, agent, extra=1))[0] == 400
    assert await home.db("SELECT * FROM machine_requests") == []


async def test_ha_checks_the_content_before_a_person_sees_it(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    wrong = {**NEW, "actions": [{"action": f"bad {SECRET}"}]}
    status, found = await _edit(home, agent, wrong)
    assert (status, found["error"]["code"]) == (400, "bad_request")
    assert "HA refuses the actions" in found["error"]["message"]
    others: list[Any] = [{**NEW, "id": "other1"}, {"alias": "x"}, [], None]
    for config in others:
        assert (await _edit(home, agent, config))[0] == 400
    assert await home.db("SELECT * FROM machine_requests") == []
    # The text of HA quotes the content, so the audit row has only the code.
    rows = await home.h.audit.entries(agent.id)
    assert {r.error for r in rows} == {"bad_request"}


# ------------------------------------------------------- the direct change


async def test_a_right_that_ends_during_the_call_writes_nothing(
    home: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator takes ``change`` away while the app reads HA."""
    agent = await _agent(home, DIRECT)
    automations = home.machine.automations
    assert automations is not None
    writer, read = automations.writer, automations.writer.read
    reached_read, go_on = asyncio.Event(), asyncio.Event()
    count = 0

    async def slow(ident: str) -> Any:
        nonlocal count
        count += 1
        found = await read(ident)
        if count == 2:
            # The read under the lock: the row exists.
            reached_read.set()
            await go_on.wait()
        return found

    monkeypatch.setattr(writer, "read", slow)
    task = asyncio.create_task(_edit(home, agent))
    await reached_read.wait()
    current = await home.current(agent)
    data = current.definition.to_data()
    data["tools"]["ha"]["automations"]["change"] = False
    changed = AgentDefinition.model_validate(data, strict=False, by_alias=True)
    await home.h.agents.update(agent.id, changed, base_version=current.version)
    go_on.set()
    status, found = await task
    assert (status, found["error"]["code"]) == (403, "scope_denied")
    assert writes(home) == []


# ------------------------------------------------------- the lost results


@pytest.mark.parametrize("rights", [PROPOSE, DIRECT])
async def test_a_lost_answer_of_a_write_that_ha_made(home: Env, rights: Any) -> None:
    """The app reads HA again and finds the new content."""
    agent = await _agent(home, rights)
    home.h.ha.config_lost = True
    status, found = await _edit(home, agent)
    if rights is PROPOSE:
        status, found = await _approve(home, agent, found)
        assert status == 200
    assert found["state"] == "approved"


class Lost:
    """HA that gives no answer to a write, and then none to a read. ``late``
    does the write later, as an HA that was slow."""

    def __init__(self, env: Env) -> None:
        self.env, self.broken = env, False
        self.first: tuple[str, str] | None = None
        env.h.ha.config_answer = self._answer

    def _answer(self, method: str, ident: str) -> web.Response | None:
        if method != "GET":
            self.broken, self.first = True, self.first or (method, ident)
        return web.json_response({}, status=502) if self.broken else None

    def heal(self) -> None:
        self.env.h.ha.config_answer = None

    async def late(self, config: Any) -> None:
        assert self.first is not None
        await self.env.h.ha._write_config(*self.first, config)


async def _settle(env: Env) -> int:
    """A new start of the app: only the database knows about the operation."""
    old = env.machine.automations
    assert old is not None
    return await automations_module.Automations(old.parts).settle()


async def _card(env: Env, agent: Agent, ident: str) -> Any:
    _, listed = await env.manage(agent, "GET", "/requests?state=all")
    return next(r for r in listed["requests"] if r["id"] == ident)


async def _release(
    env: Env, agent: Agent, ident: str, operation: str | None = None
) -> tuple[int, Any]:
    """``operation`` is by default the one that the card shows now."""
    if operation is None:
        card = await _card(env, agent, ident)
        operation = card["change"]["operation"] or "none"
    path = f"/requests/{ident}/release"
    return await env.manage(agent, "POST", path, {"operation": operation})


@pytest.mark.parametrize("rights", [PROPOSE, DIRECT])
async def test_a_write_with_no_answer_blocks_until_ha_shows_it(
    home: Env, rights: Any
) -> None:
    """The old content is no proof: HA can still do the write. So no agent and
    no person starts another change of this automation until then."""
    agent, other = await _agent(home, rights), await _agent(home, DIRECT)
    waiting = await _agent(home, PROPOSE)
    _, open_one = await _edit(home, waiting, {**CONFIG, "alias": "Waiting"})
    lost = Lost(home)
    status, found = await _edit(home, agent)
    if rights is PROPOSE:
        status, found = await _approve(home, agent, found)
    assert (status, found["error"]["code"]) == (503, "ha_unavailable")
    (row,) = await home.db(
        "SELECT * FROM machine_requests WHERE agent_id = ?", agent.id
    )
    ident = f"req-{row['id']}"
    assert row["state"] == "open"
    lost.heal()
    # Nobody can decide or withdraw it, and it does not expire.
    assert (await home.call(agent, "DELETE", f"/requests/{ident}"))[0] == 409
    path = f"/requests/{ident}/deny"
    assert (await home.manage(agent, "POST", path, {}))[0] == 409
    home.clock.shift = timedelta(days=6)
    count = len(writes(home))
    for _ in range(2):
        assert await _settle(home) == 0
        for sender, config in ((other, {**CONFIG, "alias": "Two"}), (waiting, NEW)):
            status, found = await _edit(home, sender, config)
            assert (status, found["error"]["code"]) == (409, "conflict")
            assert ident in found["error"]["message"]
        status, found = await _approve(home, waiting, open_one)
        assert (status, ident in found["error"]["message"]) == (409, True)
    assert len(writes(home)) == count
    # Another automation is free.
    assert (await _add(home, other, {**CONFIG, "alias": "Free"}))[0] == 201
    await lost.late(NEW)
    assert await _settle(home) == 1
    (row,) = await home.db("SELECT * FROM machine_requests WHERE id = ?", row["id"])
    assert row["state"] == "approved"
    assert len(await home.items(agent)) == 1
    assert await _settle(home) == 0
    status, _ = await _edit(home, other, CONFIG, base=digest(NEW))
    assert status == 201


async def test_a_person_ends_the_wait(home: Env) -> None:
    """HA never answers. Each direction goes back to the state before."""
    agent, direct = await _agent(home, PROPOSE), await _agent(home, DIRECT)
    _, asked = await _edit(home, agent)
    assert (await _release(home, agent, asked["id"]))[0] == 409
    Lost(home)
    assert (await _approve(home, agent, asked))[0] == 503
    # HA has a minute to end its work.
    assert (await _release(home, agent, asked["id"]))[0] == 409
    home.clock.shift = timedelta(seconds=61)
    # The agent cannot do it: the channel has no such route.
    path = f"/requests/{asked['id']}/release"
    assert (await home.call(agent, "POST", path, {}))[0] in (404, 405)
    status, found = await _release(home, agent, asked["id"])
    assert (status, found["state"]) == (200, "open")
    assert found["change"]["writing"] is False
    home.h.ha.config_answer = None
    status, done = await _approve(home, agent, asked)
    assert status == 200
    # An undo.
    Lost(home)
    assert (await _undo(home, agent, done))[0] == 503
    home.clock.shift = timedelta(seconds=130)
    status, found = await _release(home, agent, asked["id"])
    assert (status, found["state"], found["undos"]) == (200, "approved", [])
    home.h.ha.config_answer = None
    assert (await _undo(home, agent, done))[0] == 200
    # A change with no question.
    lost = Lost(home)
    assert (await _edit(home, direct))[0] == 503
    (row,) = await home.db(
        "SELECT id FROM machine_requests WHERE agent_id = ?", direct.id
    )
    home.clock.shift = timedelta(seconds=200)
    status, found = await _release(home, direct, f"req-{row['id']}")
    assert (status, found["state"]) == (200, "withdrawn")
    lost.heal()
    assert (await _edit(home, direct))[0] == 201


async def test_an_old_card_does_not_release_another_operation(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    lost = Lost(home)
    assert (await _approve(home, agent, asked))[0] == 503
    old = (await _card(home, agent, asked["id"]))["change"]
    assert old["undoing"] is False
    lost.heal()
    await lost.late(NEW)
    assert await _settle(home) == 1
    done = await _card(home, agent, asked["id"])
    assert done["change"]["operation"] is None
    Lost(home)
    assert (await _undo(home, agent, done))[0] == 503
    now = (await _card(home, agent, asked["id"]))["change"]
    assert now["undoing"] is True
    home.clock.shift = timedelta(seconds=65)
    status, found = await _release(home, agent, asked["id"], old["operation"])
    assert (status, found["error"]["code"]) == (409, "conflict")
    path = f"/requests/{asked['id']}/release"
    assert (await home.manage(agent, "POST", path, {}))[0] == 400
    assert (await _card(home, agent, asked["id"]))["change"] == now
    assert (await _release(home, agent, asked["id"], now["operation"]))[0] == 200


# --------------------------------------------------- the maintenance mode


# --------------------------------------------- the findings of the review


async def test_an_approval_after_the_expiry_writes_nothing(
    home: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request expires during the last read of HA."""
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    automations = home.machine.automations
    assert automations is not None
    read = automations.writer.read

    async def slow(ident: str) -> Any:
        found = await read(ident)
        home.clock.shift = timedelta(days=8)
        return found

    monkeypatch.setattr(automations.writer, "read", slow)
    status, found = await _approve(home, agent, asked)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert "expired" in found["error"]["message"]
    assert writes(home) == []


async def _rights(env: Env, agent: Agent, **rights: bool) -> None:
    current = await env.current(agent)
    data = current.definition.to_data()
    data["tools"]["ha"]["automations"] = {
        **data["tools"]["ha"]["automations"],
        **rights,
    }
    changed = AgentDefinition.model_validate(data, strict=False, by_alias=True)
    await env.h.agents.update(agent.id, changed, base_version=current.version)


@pytest.mark.parametrize("package", [True, False])
async def test_a_read_stops_when_the_right_ends(
    home: Env, monkeypatch: pytest.MonkeyPatch, package: bool
) -> None:
    """The right ``view`` ends while HA answers the first call."""
    agent = await _agent(home, VIEW)
    name = PACKAGE if package else NIGHT
    if package:

        async def loaded(_handler: Any, message: Any) -> Any:
            await _rights(home, agent, view=False)
            return {"config": home.h.ha.loaded[message["entity_id"]]}

        home.h.ha.handlers["automation/config"] = loaded
    else:
        get = HAConfigApi.get

        async def slow(self: HAConfigApi, domain: str, ident: str) -> Any:
            found = await get(self, domain, ident)
            await _rights(home, agent, view=False)
            return found

        monkeypatch.setattr(HAConfigApi, "get", slow)
    status, found = await home.call(agent, "GET", f"/automations/{name}")
    assert (status, found["error"]["code"]) == (403, "scope_denied")
    assert home.h.ha.commands_of("trace/list") == []


async def test_no_token_reaches_the_agent(
    home: Env, caplog: pytest.LogCaptureFixture
) -> None:
    """A proxy can repeat the header of the call in its error."""
    caplog.set_level(logging.DEBUG)
    agent = await _agent(home, DIRECT)
    token = home.h.ha.token
    half = len(token) // 2
    texts = [
        f"bad: Authorization: Bearer {token}",
        # The cut of a long text goes through the token.
        "bad: ".ljust(MAX_REFUSAL - half, "x") + token,
    ]
    for text in texts:
        home.h.ha.config_answer = lambda method, _ident, text=text: (
            None
            if method == "GET"
            else web.json_response({"message": text}, status=400)
        )
        status, found = await _edit(home, agent)
        assert status == 400
        assert "bad: " in found["error"]["message"]
        assert token[:half] not in found["error"]["message"]
    assert token not in caplog.text


# ------------------------------------------------ the request for the rights


async def test_an_agent_asks_for_the_rights(home: Env) -> None:
    agent = await _agent(home)
    wanted = {"view": True, "run": [NIGHT], "propose": True}
    body = {"kind": "automations", "reason": REASON, "automations": wanted}
    status, asked = await home.call(agent, "POST", "/requests", body)
    assert status == 201
    assert asked["automations"] == wanted
    _, listed = await home.manage(agent, "GET", "/requests")
    (card,) = listed["requests"]
    assert card["title"] == (
        "Automations access request: view, run 1 automation, propose"
    )
    lines = " ".join(card["grant"]["changes"])
    assert "full rights" in lines
    assert "private" in lines
    status, done = await home.decide(
        agent, asked, "approve", subset={"view": True, "run": [NIGHT]}
    )
    assert (status, done["state"]) == (200, "partially_approved")
    assert done["decision"]["not_granted"] == {"propose": True}
    rights = (await home.current(agent)).definition.tools.ha.automations
    assert rights.view
    assert rights.run.entities == (NIGHT,)
    assert not rights.propose
    # The undo takes the rights back.
    status, _ = await _undo(home, agent, done)
    assert status == 200
    assert (await home.current(agent)).definition.tools.ha.automations.empty


async def test_run_of_some_automations_shows_only_these(home: Env) -> None:
    agent = await _agent(home, RUN)
    _, found = await home.call(agent, "GET", "/automations")
    assert [a["entity_id"] for a in found["automations"]] == [NIGHT]
    assert "config" not in found["automations"][0]


async def test_a_change_that_the_card_cannot_show(
    home: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await _agent(home, PROPOSE)
    base = {**CONFIG, "description": "Hello[U+200B]world"}
    await home.h.ha.add_automation(NIGHT, "night1", base)
    hidden = {**CONFIG, "description": "Hello\u200bworld"}
    _, asked = await _edit(home, agent, hidden, base=digest(base))
    path = f"/requests/{asked['id']}/content"
    _, content = await home.manage(agent, "GET", path)
    assert [d["text"] for d in content["diff"] if d["mark"] in "+-"] == [
        "description: Hello[U+005B]U+200B]world",
        "description: Hello[U+200B]world",
    ]
    monkeypatch.setattr(
        "hagent_app.machine.automation_decisions.diff", lambda *_: [("@", "x")]
    )
    assert (await _approve(home, agent, asked))[0] == 409
    assert writes(home) == []


async def test_undo_puts_the_content_before_back(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    _, done = await _approve(home, agent, asked)
    status, undone = await _undo(home, agent, done)
    assert status == 200
    assert undone["undos"][0]["taken_back"] == [f"the change of {NIGHT}"]
    assert home.h.ha.automations["night1"] == {"id": "night1", **CONFIG}
    # One undo for one decision.
    assert (await _undo(home, agent, done))[0] == 409
