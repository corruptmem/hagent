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
import contextlib
import json
import logging
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from hagent_app.agents import Agent
from hagent_app.agents.bounds import _check_ha
from hagent_app.agents.definition import AgentDefinition, HATools
from hagent_app.ha.config_api import MAX_REFUSAL, HAConfigApi
from hagent_app.ha.config_items import digest
from hagent_app.machine import automations as automations_module
from hagent_app.machine import requests as requests_module
from hagent_app.machine.grants import RequestError
from helpers.wait import wait_until
from pydantic import ValidationError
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


def test_an_old_definition_has_no_right_and_keeps_its_data() -> None:
    old = {"read": {"entities": ["light.hall"]}}
    tools = HATools.model_validate(old, strict=False)
    assert tools.automations.empty
    assert "automations" not in tools.model_dump(mode="json")
    rights = HATools.model_validate({"automations": RUN}, strict=False)
    assert rights.model_dump(mode="json")["automations"] == {
        "view": False,
        "run": {"all": False, "entities": [NIGHT]},
        "propose": False,
        "change": False,
    }
    # The rights on automations give no other access.
    assert not rights.enabled
    assert rights.access_level == "none"


def test_admin_has_each_right_and_names_none() -> None:
    rights = HATools(admin=True).automation_rights
    assert rights.view
    assert rights.run.all
    assert rights.propose
    assert rights.change
    with pytest.raises(ValidationError, match="admin takes no automations"):
        HATools.model_validate({"admin": True, "automations": VIEW}, strict=False)
    with pytest.raises(ValidationError, match="not an automation"):
        HATools.model_validate(
            {"automations": {"run": {"entities": ["light.hall"]}}}, strict=False
        )


def test_a_sub_agent_has_only_the_rights_of_its_parent() -> None:
    def errors(child: Any, parent: Any) -> list[str]:
        mine, theirs = (
            HATools.model_validate({"automations": rights}, strict=False)
            for rights in (child, parent)
        )
        return [".".join(map(str, e["loc"][3:])) for e in _check_ha(mine, theirs, "P")]

    parent = {"view": True, "run": {"entities": [NIGHT]}}
    assert errors(parent, parent) == []
    assert errors({"run": {"entities": [NIGHT]}}, {"run": {"all": True}}) == []
    assert errors({"run": {"all": True}}, parent) == ["run.all"]
    child = {"propose": True, "change": True, "run": {"entities": [NIGHT, OTHER]}}
    assert errors(child, parent) == ["propose", "change", "run.entities.1"]
    admin = HATools(admin=True)
    every = HATools.model_validate({"automations": child}, strict=False)
    assert _check_ha(every, admin, "P") == []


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


async def test_run_of_some_automations_shows_only_these(home: Env) -> None:
    agent = await _agent(home, RUN)
    _, found = await home.call(agent, "GET", "/automations")
    assert [a["entity_id"] for a in found["automations"]] == [NIGHT]
    assert "config" not in found["automations"][0]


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


async def test_run_starts_and_switches(home: Env) -> None:
    agent = await _agent(home, RUN)
    path = f"/automations/{NIGHT}/run"
    for action in ("trigger", "turn_off", "turn_on"):
        status, _ = await home.call(agent, "POST", path, {"action": action})
        assert status == 200
    body = {"action": "trigger", "skip_condition": False}
    await home.call(agent, "POST", path, body)
    calls = [
        (c["service"], c["target"], c.get("service_data")) for c in home.ha_calls()
    ]
    target = {"entity_id": [NIGHT]}
    assert calls == [
        ("trigger", target, {"skip_condition": True}),
        ("turn_off", target, None),
        ("turn_on", target, None),
        ("trigger", target, {"skip_condition": False}),
    ]
    for wrong in ({"action": "reload"}, {}, {"action": "trigger", "entity_id": OTHER}):
        status, _ = await home.call(agent, "POST", path, wrong)
        assert status == 400
    assert len(home.ha_calls()) == 4


async def test_a_call_counts_for_the_limit_of_ha_calls(
    home: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop of an agent that starts an automation that calls the agent meets
    the limit of all HA calls."""
    monkeypatch.setattr("hagent_app.machine.ha_api.HA_CALLS", 3)
    agent = await _agent(home, {"run": {"all": True}, "propose": True})
    path = f"/automations/{NIGHT}/run"
    for _ in range(3):
        assert (await home.call(agent, "POST", path, {"action": "trigger"}))[0] == 200
    status, _ = await home.call(agent, "POST", path, {"action": "trigger"})
    assert status == 429
    assert (await _add(home, agent))[0] == 429
    assert len(home.ha_calls()) == 3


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


async def test_a_new_automation_and_its_undo(home: Env) -> None:
    agent = await _agent(home, {"propose": True})
    _, asked = await _add(home, agent, {**NEW, "alias": "Bed time"})
    ident = asked["change"]["automation_id"]
    assert asked["change"]["action"] == "add"
    assert asked["change"]["entity_id"] is None
    assert reached(home) == home.h.ha.commands_of("validate_config")
    _, done = await _approve(home, agent, asked)
    assert done["decision"]["entity_id"] == "automation.bed_time"
    assert done["change"]["entity_id"] == "automation.bed_time"
    assert ident in home.h.ha.automations

    status, undone = await _undo(home, agent, done)
    assert (status, undone["state"]) == (200, "revoked")
    assert ident not in home.h.ha.automations
    assert writes(home)[-1] == ("DELETE", ident, None)
    # The agent learns about it.
    _, box = await home.call(agent, "GET", "/inbox")
    (wake,) = [i for i in box["items"] if i["kind"] == "wake"]
    assert wake["data"]["event"] == "automation_change_undone"
    assert wake["data"]["request_id"] == asked["id"]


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


async def test_two_agents_that_change_one_automation(home: Env) -> None:
    """The second change started from the old content, so it writes nothing."""
    one, two = await _agent(home, PROPOSE), await _agent(home, DIRECT)
    _, asked = await _edit(home, one)
    status, _ = await _edit(home, two, {**CONFIG, "alias": "Two"})
    assert status == 201
    assert (await _approve(home, one, asked))[0] == 409
    assert home.h.ha.automations["night1"]["alias"] == "Two"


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


async def test_a_blueprint_is_filled_before_the_check(home: Env) -> None:
    filled = {"substituted_config": {**CONFIG, "actions": [{"action": "bad"}]}}
    home.h.ha.handlers["blueprint/substitute"] = lambda _h, _m: filled
    agent = await _agent(home, {"propose": True})
    config = {"alias": "B", "use_blueprint": {"path": "a.yaml", "input": {"x": 1}}}
    status, found = await _add(home, agent, config)
    assert status == 400
    assert "HA refuses the actions" in found["error"]["message"]
    filled["substituted_config"] = CONFIG
    status, asked = await _add(home, agent, config)
    assert status == 201
    # HA gets the blueprint, not the filled form.
    await _approve(home, agent, asked)
    assert writes(home)[-1][2] == config


async def test_ha_refuses_a_field_at_the_write(home: Env) -> None:
    """HA has no check of ``mode`` before the write. The request stays open."""
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent, {**NEW, "mode": "fast"})
    status, found = await _approve(home, agent, asked)
    assert status == 400
    assert "Message malformed" in found["error"]["message"]
    assert home.h.ha.automations["night1"]["alias"] == "Night"
    _, listed = await home.manage(agent, "GET", "/requests")
    assert listed["requests"][0]["change"]["writing"] is False


async def test_an_automation_that_ha_cannot_edit(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, one = await home.call(agent, "GET", f"/automations/{PACKAGE}")
    assert one["config"]["alias"] == "Package"
    assert (one["editable"], one["digest"], one["runs"]) == (False, None, None)
    assert "package" in one["problem"]
    body = {"config": NEW, "base": digest(CONFIG), "reason": REASON}
    # With an ID, but not in the file, and with no ID.
    await home.h.ha.add_automation("automation.with_id", "p1", CONFIG, file=False)
    await wait_until(lambda: home.h.states.get("automation.with_id") is not None)
    for name in (PACKAGE, "automation.with_id"):
        status, found = await home.call(agent, "PUT", f"/automations/{name}", body)
        assert (status, found["error"]["code"]) == (409, "not_editable")
        assert "package" in found["error"]["message"]
    assert writes(home) == []


async def test_the_agent_can_take_a_proposal_back(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    status, _ = await home.call(agent, "DELETE", f"/requests/{asked['id']}")
    assert status == 200
    assert (await _approve(home, agent, asked))[0] == 409
    assert writes(home) == []


async def test_a_proposal_expires(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    home.clock.shift = timedelta(days=8)
    assert home.machine.requests is not None
    assert await home.machine.requests.expire() == 1
    assert (await _approve(home, agent, asked))[0] == 409
    assert writes(home) == []


# ------------------------------------------------------- the direct change


async def test_a_direct_change_has_a_card_with_undo(home: Env) -> None:
    agent = await _agent(home, DIRECT)
    status, done = await _edit(home, agent)
    assert (status, done["state"]) == (201, "approved")
    assert done["change"]["direct"] is True
    assert writes(home) == [("POST", "night1", NEW)]
    # No question: no pin that stays, no notice and no item.
    assert home.notifier.notices == []
    assert await home.db("SELECT * FROM code_pins WHERE unpinned_at IS NULL") == []
    assert await home.items(agent) == []
    _, chat = await home.manage(agent, "GET", "/chat")
    (entry,) = chat["entries"]
    assert entry["title"] == f"Automation changed: {NIGHT}"
    status, undone = await _undo(home, agent, entry)
    assert (status, undone["state"]) == (200, "revoked")
    assert home.h.ha.automations["night1"] == {"id": "night1", **CONFIG}


async def test_a_direct_change_that_ha_refuses(home: Env) -> None:
    agent = await _agent(home, DIRECT)
    status, _ = await _edit(home, agent, {**NEW, "mode": "fast"})
    assert status == 400
    (row,) = await home.db("SELECT state FROM machine_requests")
    assert row["state"] == "withdrawn"
    assert await home.db("SELECT * FROM code_pins WHERE unpinned_at IS NULL") == []


async def test_the_limit_of_direct_changes(
    home: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(automations_module, "MAX_DIRECT", 2)
    monkeypatch.setattr(requests_module, "MAX_NEW", 1)
    agent = await _agent(home, DIRECT)
    for name in ("A", "B"):
        assert (await _add(home, agent, {**CONFIG, "alias": name}))[0] == 201
    count = len(writes(home))
    assert (await _add(home, agent, {**CONFIG, "alias": "C"}))[0] == 429
    assert len(writes(home)) == count
    # The direct changes do not use the limit of the other requests.
    await home.ask(agent, read={"entities": ["light.hall"]})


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


async def test_two_operations_of_one_automation_are_impossible(home: Env) -> None:
    """The index of the database is the last line."""
    one, two = await _agent(home, PROPOSE), await _agent(home, PROPOSE)
    for agent in (one, two):
        assert (await _edit(home, agent))[0] == 201
    with pytest.raises(sqlite3.IntegrityError):
        await home.machine.automations.parts.requests.db.run(  # type: ignore[union-attr]
            lambda c: c.execute(
                "UPDATE machine_requests SET access ="
                " json_set(access, '$.started', json('{}'))"
            )
        )


@pytest.mark.parametrize("adds", [True, False])
async def test_an_undo_with_no_answer_is_recorded_later(home: Env, adds: bool) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await (_add(home, agent, NEW) if adds else _edit(home, agent))
    _, done = await _approve(home, agent, asked)
    lost = Lost(home)
    status, found = await _undo(home, agent, done)
    assert (status, found["error"]["code"]) == (503, "ha_unavailable")
    lost.heal()
    _, listed = await home.manage(agent, "GET", "/requests?state=all")
    assert listed["requests"][0]["change"]["writing"] is True
    assert (await _undo(home, agent, done))[0] == 409
    assert await _settle(home) == 0
    await lost.late(CONFIG)
    assert await _settle(home) == 1
    assert await _settle(home) == 0
    _, listed = await home.manage(agent, "GET", "/requests?state=all")
    (card,) = listed["requests"]
    assert (card["state"], card["change"]["writing"]) == ("revoked", False)
    assert [u["by"] for u in card["undos"]] == ["operator"]
    _, box = await home.call(agent, "GET", "/inbox")
    wakes = [i for i in box["items"] if i["kind"] == "wake"]
    assert [w["data"]["event"] for w in wakes] == ["automation_change_undone"]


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


async def test_a_stale_direct_change_has_no_operation(
    home: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody else makes the same edit, and the app stops at the read under
    the lock. This change wrote nothing, so nothing of it is recorded."""
    agent = await _agent(home, DIRECT)
    automations = home.machine.automations
    assert automations is not None
    writer, read = automations.writer, automations.writer.read

    async def stop(ident: str) -> Any:
        if not writer.lock.locked():
            return await read(ident)
        await home.h.ha.add_automation(NIGHT, "night1", NEW)
        raise asyncio.CancelledError

    monkeypatch.setattr(writer, "read", stop)
    with contextlib.suppress(aiohttp.ClientError):
        await _edit(home, agent)
    assert await _settle(home) == 0
    assert await home.db("SELECT * FROM machine_requests") == []


async def test_the_wait_counts_from_the_start_of_the_write(home: Env) -> None:
    """A minute in the queue does not count."""
    agent = await _agent(home, DIRECT)
    automations = home.machine.automations
    assert automations is not None
    async with automations.writer.lock:
        task = asyncio.create_task(_edit(home, agent))
        await wait_until(lambda: bool(home.h.ha.commands_of("validate_config")))
        await asyncio.sleep(0.05)
        home.clock.shift = timedelta(seconds=65)
        Lost(home)
    assert (await task)[0] == 503
    (row,) = await home.db("SELECT id FROM machine_requests")
    ident = f"req-{row['id']}"
    assert (await _release(home, agent, ident))[0] == 409
    home.clock.shift = timedelta(seconds=130)
    assert (await _release(home, agent, ident))[0] == 200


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


async def test_a_late_result_closes_only_its_own_operation(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    automations = home.machine.automations
    assert automations is not None
    Lost(home)
    assert (await _approve(home, agent, asked))[0] == 503
    (old,) = await home.db("SELECT * FROM machine_requests")
    home.clock.shift = timedelta(seconds=65)
    assert (await _release(home, agent, asked["id"]))[0] == 200
    home.h.ha.config_answer = None
    Lost(home)
    assert (await _approve(home, agent, asked))[0] == 503
    (new,) = await home.db("SELECT * FROM machine_requests")
    with pytest.raises(RequestError, match="does not wait for this answer"):
        await automations.done(old, requests_module.access_of(old), item=True)
    assert [dict(r) for r in await home.db("SELECT * FROM machine_requests")] == [
        dict(new)
    ]


async def test_the_end_of_the_wait_records_what_ha_shows(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    lost = Lost(home)
    assert (await _approve(home, agent, asked))[0] == 503
    lost.heal()
    await lost.late(NEW)
    home.clock.shift = timedelta(seconds=61)
    status, found = await _release(home, agent, asked["id"])
    assert (status, found["state"]) == (200, "approved")


async def test_no_connection_is_no_pending_operation(
    home: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HA got nothing, so the request is open at once."""
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    automations = home.machine.automations
    assert automations is not None
    config = automations.parts.config

    async def put(domain: str, ident: str, _item: Any) -> None:
        monkeypatch.setattr(config, "_base", "http://127.0.0.1:1")
        await HAConfigApi.put(config, domain, ident, NEW)

    monkeypatch.setattr(config, "put", put)
    status, _ = await _approve(home, agent, asked)
    assert status == 503
    _, listed = await home.manage(agent, "GET", "/requests")
    assert listed["requests"][0]["change"]["writing"] is False


# --------------------------------------------------- the maintenance mode


async def test_the_maintenance_mode_stops_the_agents_and_not_the_person(
    home: Env,
) -> None:
    """TASK-288: no write of an agent reaches HA, also not of a call that was
    open when the mode began. A person can approve and undo. The recovery of a
    write with no answer only reads."""
    agent = await _agent(home, {**DIRECT, "run": {"all": True}})
    asker = await _agent(home, PROPOSE)
    automations, gate = home.machine.automations, home.machine.gate
    assert automations is not None
    _, asked = await _edit(home, asker)
    home.h.ha.config_calls.clear()
    checks = len(home.h.ha.commands_of("validate_config"))
    async with automations.writer.lock:
        # A new automation waits for its turn when the mode begins. The client of
        # the test does not send a POST again after the cancel.
        waiting = asyncio.create_task(_add(home, agent))
        await wait_until(lambda: len(home.h.ha.commands_of("validate_config")) > checks)
        await asyncio.sleep(0.05)
        assert gate.inside("channel") == 1
        gate.seal()
        assert await gate.drain(0.05) == 0
    with pytest.raises(aiohttp.ClientError):
        await waiting
    run = ("POST", f"/automations/{NIGHT}/run", {"action": "trigger"})
    for status, found in (
        await _edit(home, agent),
        await _add(home, agent),
        await home.call(agent, *run),
    ):
        assert (status, found["error"]["code"]) == (503, "maintenance")
    assert (writes(home), home.h.ha.commands_of("call_service")) == ([], [])

    status, done = await _approve(home, asker, asked)
    assert (status, len(writes(home))) == (200, 1)
    lost = Lost(home)
    assert (await _undo(home, asker, done))[0] == 503
    lost.heal()
    await lost.late(CONFIG)
    count = len(writes(home))
    assert await _settle(home) == 1
    assert len(writes(home)) == count
    card = await _card(home, asker, asked["id"])
    assert card["state"] == "revoked"
    assert home.h.ha.commands_of("call_service") == []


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


async def test_an_approval_works_after_the_right_ended(home: Env) -> None:
    """The approval of a person is itself the permission. The card says it."""
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    _, listed = await home.manage(agent, "GET", "/requests")
    assert listed["requests"][0]["change"]["right_off"] is False
    await _rights(home, agent, propose=False)
    _, listed = await home.manage(agent, "GET", "/requests")
    assert listed["requests"][0]["change"]["right_off"] is True
    assert (await _approve(home, agent, asked))[0] == 200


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


async def test_a_change_stops_before_the_check_when_view_ends(
    home: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await _agent(home, PROPOSE)
    automations = home.machine.automations
    assert automations is not None
    read = automations.writer.read

    async def slow(ident: str) -> Any:
        found = await read(ident)
        await _rights(home, agent, view=False)
        return found

    monkeypatch.setattr(automations.writer, "read", slow)
    status, found = await _edit(home, agent)
    assert (status, found["error"]["code"]) == (403, "scope_denied")
    assert home.h.ha.commands_of("validate_config") == []


async def test_the_same_edit_of_somebody_else_is_no_approval(home: Env) -> None:
    """A person made the proposed edit in HA. An undo would take it back."""
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    await home.h.ha.add_automation(NIGHT, "night1", NEW)
    status, found = await _approve(home, agent, asked)
    assert (status, found["error"]["code"]) == (409, "conflict")
    _, listed = await home.manage(agent, "GET", "/requests")
    assert (listed["requests"][0]["state"], writes(home)) == ("open", [])


async def test_the_name_of_the_automation_moves(home: Env) -> None:
    """The entity ID of the card belongs to another automation now."""
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    _, done = await _approve(home, agent, asked)
    _, again = await _edit(home, agent, CONFIG, base=digest(NEW))
    before = writes(home)
    ha = home.h.ha
    await ha.add_automation("automation.renamed", "night1", NEW)
    await ha.add_automation(NIGHT, "other2", NEW)
    await wait_until(
        lambda: home.h.states.get(NIGHT).attributes["id"] == "other2"  # type: ignore[union-attr]
    )
    status, found = await _approve(home, agent, again)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert "automation.renamed" in found["error"]["message"]
    # The same edit of the other automation is another request.
    status, more = await _edit(home, agent, CONFIG, base=digest(NEW))
    assert (status, more["change"]["automation_id"]) == (201, "other2")
    # The undo needs the entity that has the ID now.
    _, listed = await home.manage(agent, "GET", "/requests?state=all")
    (card,) = [r for r in listed["requests"] if r["id"] == asked["id"]]
    assert card["change"]["target"] == "automation.renamed"
    assert (await _undo(home, agent, done))[0] == 409
    assert (await _undo(home, agent, done, entity_id=NIGHT))[0] == 409
    assert (await _undo(home, agent, done, entity_id=1))[0] == 400
    assert writes(home) == before
    status, _ = await _undo(home, agent, done, entity_id="automation.renamed")
    assert (status, ha.automations["night1"]["alias"]) == (200, "Night")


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


async def test_the_audit_holds_no_wrong_base(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    status, found = await _edit(home, agent, base=SECRET)
    assert (status, found["error"]["code"]) == (400, "bad_request")
    rows = await home.h.audit.entries(agent.id)
    assert SECRET not in repr(rows)
    await home.h.ha.add_automation("automation.with_id", "p1", CONFIG, file=False)
    await wait_until(lambda: home.h.states.get("automation.with_id") is not None)
    body = {"config": NEW, "base": "x", "reason": REASON}
    _, found = await home.call(agent, "PUT", "/automations/automation.with_id", body)
    assert found["error"]["code"] == "not_editable"


async def test_the_card_lists_what_the_blueprint_does(home: Env) -> None:
    filled = {"substituted_config": NEW}
    home.h.ha.handlers["blueprint/substitute"] = lambda _h, _m: filled
    agent = await _agent(home, {"propose": True})
    config = {"alias": "B", "use_blueprint": {"path": "a.yaml", "input": {}}}
    _, asked = await _add(home, agent, config)
    assert "expansion" not in json.dumps(asked)
    path = f"/requests/{asked['id']}/content"
    _, content = await home.manage(agent, "GET", path)
    assert content["names"]["services"] == ["lock.unlock"]
    assert content["names"]["entities"] == ["lock.front"]
    assert content["names"]["blueprint"] == "a.yaml"


async def test_ha_gets_the_keys_in_the_order_of_the_agent(home: Env) -> None:
    """HA renders ``variables`` in their order."""
    agent = await _agent(home, PROPOSE)
    config = {**NEW, "variables": {"z": 2, "a": "{{ z + 1 }}"}}
    _, asked = await _edit(home, agent, config)
    await _approve(home, agent, asked)
    assert list(writes(home)[-1][2]["variables"]) == ["z", "a"]


async def test_ha_that_is_down_writes_nothing(home: Env) -> None:
    agent = await _agent(home, PROPOSE)
    _, asked = await _edit(home, agent)
    home.h.ha.config_answer = lambda _m, _i: web.json_response({}, status=503)
    status, found = await _approve(home, agent, asked)
    assert (status, found["error"]["code"]) == (503, "ha_unavailable")
    home.h.ha.config_answer = None
    assert (await _approve(home, agent, asked))[0] == 200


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


async def test_an_agent_cannot_ask_for_change(home: Env) -> None:
    agent = await _agent(home, VIEW)
    body: dict[str, Any] = {"kind": "automations", "reason": REASON}
    for value, wanted in (
        ({"change": True}, 403),
        ({"view": True, "change": False}, 403),
        ({}, 400),
        ({"view": False}, 400),
        ({"run": []}, 400),
        ({"run": ["light.hall"]}, 400),
        ({"other": True}, 400),
        ({"view": True}, 409),
    ):
        status, _ = await home.call(
            agent, "POST", "/requests", {**body, "automations": value}
        )
        assert status == wanted, value
    # A content does not come in as a plain request.
    status, found = await home.call(
        agent, "POST", "/requests", {"kind": "automation_change", "reason": REASON}
    )
    assert status == 403
    assert "/automations" in found["error"]["message"]


def test_only_the_decisions_use_the_approval() -> None:
    """Only ``RequestDecisions`` reaches the approval of an automation, and only
    the management API holds it (``test_machine_requests.py``)."""
    source = Path(automations_module.__file__).parents[1]
    users = [
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if "automation_decisions import" in path.read_text(encoding="utf-8")
    ]
    assert users == ["machine/decisions.py"]
