"""TASK-210.42 and TASK-248.2: the undo of a decision on a harness request
(design-machine section 5.10).

The test plays the agent over its UNIX socket, and the operator over the
management API (``test_machine_requests.py`` has the fixture). The rules:

- An undo of a grant saves a new definition version without the parts that
  are still from the grant. The agent sees the change as any definition
  change. A call outside the new scope never reaches HA.
- The undo keeps each part that another path changed since the grant, and
  each part that a later grant holds, and says why.
- The undo never gives the agent more access than it has now.
- An undo of a denial opens the request again before its expiry, and is
  refused after it.
- Only the management API can undo, and only with ``X-Hagent-UI``.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.ingress.origin import OriginGuard
from hagent_app.link.component import LinkComponent
from helpers.wait import wait_until
from test_machine_requests import KITCHEN, READ_LOCK, Env, _compared, _inbox, env
from test_origin_guard import STANDALONE, _code, _guard, _request

__all__ = ["env"]


async def _seen(env: Env, request: Any) -> str | None:
    """The ``decision.at`` of the request now, as the card shows it."""
    rows = await env.db(
        "SELECT decision FROM machine_requests WHERE id = ?",
        request["id"].removeprefix("req-"),
    )
    decision = rows[0]["decision"] if rows else None
    return None if decision is None else json.loads(decision).get("at")


async def _undo(
    env: Env, agent: Agent, request: Any, seen: Any = "now"
) -> tuple[int, Any]:
    """An undo of the operator. The card sends the ``decision.at`` that it
    shows."""
    if seen == "now":
        # A request with no decision: any time, so the route reaches the
        # check of the state.
        seen = await _seen(env, request) or "2026-01-01T00:00:00.000000+00:00"
    body = {"decided_at": seen}
    return await env.manage(agent, "POST", f"/requests/{request['id']}/undo", body)


async def _edit(env: Env, agent: Agent, scope: str = "read", **ha: Any) -> None:
    """An edit of the operator in the read or the control scope, as
    /permissions saves it."""
    data = json.loads((await env.current(agent)).definition.to_json())
    for key, value in ha.items():
        data["tools"]["ha"][scope][key] = value
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


async def _open_pins(env: Env) -> int:
    rows = await env.db("SELECT COUNT(*) AS n FROM code_pins WHERE unpinned_at IS NULL")
    return int(rows[0]["n"])


async def test_an_undo_of_a_grant_takes_the_scope_back(env: Env) -> None:
    """AC 1: a new version without the grant. The agent gets a wake,
    ``/hagent`` shows the scope, and the call never reaches HA."""
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "approve"))[0] == 200
    assert await env.turn_on(agent, "light.hall") == 200
    assert await _open_pins(env) == 0

    status, done = await _undo(env, agent, found)
    assert (status, done["state"], done["decision"]) == (200, "open", None)
    (undo,) = done["undos"]
    assert (undo["decision"], undo["version"], undo["by"]) == (
        "approved",
        3,
        "operator",
    )
    assert (undo["taken_back"], undo["kept"]) == (["light.hall"], [])
    assert undo["decided"]["granted"]["control"]["entities"] == ["light.hall"]
    definition = (await env.current(agent)).definition
    assert definition.tools.ha.control.entities == ("light.kitchen",)
    assert definition.tools.ha.access_level == "control"
    version = max(await env.h.agents.versions(agent.id), key=lambda v: v.version)
    assert version.request_id is None
    assert version.note == (
        f"Undo of the grant of harness request {found['id']}. Took back: light.hall."
    )
    # The agent sees the change as any definition change.
    await _compared(env, agent, 3)
    assert await _inbox(env, agent) == [
        ("request_decision", None),
        ("wake", ["tools"]),
    ]
    path = env.root / "meta" / f"hagent-{agent.id}" / "permissions.json"
    await wait_until(lambda: json.loads(path.read_text())["definition_version"] == 3)
    ha = json.loads(path.read_text())["ha"]
    assert "light.hall" not in ha["control"]["entities"]
    # The out-of-scope call never reaches HA.
    env.h.ha.commands.clear()
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []
    # The request is open and pinned again, and the agent sees it open.
    assert await _open_pins(env) == 1
    _, seen = await env.call(agent, "GET", f"/requests/{found['id']}")
    assert seen["state"] == "open"
    # A second undo fails: no decision to undo.
    assert (await _undo(env, agent, found))[0] == 409
    # The operator can decide it again.
    status, denied = await env.decide(agent, found, "deny")
    assert (status, denied["state"]) == (200, "denied")


async def test_an_undo_of_a_partial_grant(env: Env) -> None:
    agent = await env.agent(KITCHEN)
    found = await env.ask(
        agent, level="control", control={"entities": ["light.hall", "lock.front"]}
    )
    subset = {"level": "read", "read": {"entities": ["light.hall"]}}
    assert (await env.decide(agent, found, "approve", subset=subset))[0] == 200
    assert (await env.call(agent, "GET", "/ha/api/states/light.hall"))[0] == 200
    status, done = await _undo(env, agent, found)
    assert status == 200
    assert done["undos"][0]["taken_back"] == ["light.hall (read only)"]
    definition = (await env.current(agent)).definition
    assert definition.tools.ha.read.entities == ()
    assert (await env.call(agent, "GET", "/ha/api/states/light.hall"))[0] == 404


async def test_an_undo_of_a_first_control_grant(env: Env) -> None:
    """TASK-248.1: no level rise. The grant never gave control of the read
    scope, and the undo takes only the control entity back. The request
    asks for ``any``, which the old read agent had already (TASK-248.2)."""
    agent = await env.agent(READ_LOCK)
    found = await env.ask(
        agent, control={"entities": ["light.hall"]}, services={"any": True, "allow": []}
    )
    assert (await env.decide(agent, found, "approve"))[0] == 200
    assert await env.turn_on(agent, "light.hall") == 200
    assert await env.service(agent, "lock.unlock", "lock.front") == 403
    status, done = await _undo(env, agent, found)
    assert status == 200
    assert done["undos"][0]["taken_back"] == ["light.hall"]
    ha = (await env.current(agent)).definition.tools.ha
    assert (ha.access_level, ha.read.entities) == ("read", ("lock.front",))
    assert ha.control.empty
    env.h.ha.commands.clear()
    assert await env.service(agent, "lock.unlock", "lock.front") == 403
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []


async def test_an_undo_keeps_a_later_edit(env: Env) -> None:
    """The operator gave control of the kitchen light after the grant. The
    undo takes only the part of the grant back."""
    agent = await env.agent(READ_LOCK)
    found = await env.ask(
        agent, control={"entities": ["light.hall"]}, services={"any": True, "allow": []}
    )
    assert (await env.decide(agent, found, "approve"))[0] == 200
    await _edit(env, agent, "control", entities=["light.hall", "light.kitchen"])
    status, done = await _undo(env, agent, found)
    assert status == 200
    (undo,) = done["undos"]
    assert (undo["taken_back"], undo["kept"]) == (["light.hall"], [])
    ha = (await env.current(agent)).definition.tools.ha
    assert ha.access_level == "control"
    assert ha.control.entities == ("light.kitchen",)
    assert ha.read.entities == ("lock.front",)
    assert await env.turn_on(agent, "light.kitchen") == 200
    env.h.ha.commands.clear()
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []


async def test_an_undo_keeps_a_part_that_came_back(env: Env) -> None:
    """The operator removed the entity and added it again: it is not from
    the grant any more. Nothing is left to take back, so no version."""
    agent = await env.agent(READ_LOCK)
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "approve"))[0] == 200
    await _edit(env, agent, entities=["lock.front"])
    await _edit(env, agent, entities=["lock.front", "light.hall"])
    status, done = await _undo(env, agent, found)
    assert (status, done["state"]) == (200, "open")
    (undo,) = done["undos"]
    assert (undo["version"], undo["taken_back"]) == (None, [])
    assert undo["kept"] == [
        {
            "part": "light.hall (read only)",
            "reason": "it was removed in version 3 and added again later",
        }
    ]
    assert (await env.current(agent)).version == 4
    assert (await env.call(agent, "GET", "/ha/api/states/light.hall"))[0] == 200


async def test_an_undo_keeps_the_part_of_a_later_grant(env: Env) -> None:
    """A later grant of the same entity must not be lost."""
    agent = await env.agent(READ_LOCK)
    first = await env.ask(agent, read={"entities": ["light.hall"]})
    assert (await env.decide(agent, first, "approve"))[0] == 200
    second = await env.ask(
        agent, control={"entities": ["light.hall"]}, services={"any": True, "allow": []}
    )
    assert (await env.decide(agent, second, "approve"))[0] == 200
    status, done = await _undo(env, agent, first)
    assert status == 200
    (undo,) = done["undos"]
    assert undo["taken_back"] == []
    assert undo["kept"] == [
        {
            "part": "light.hall (read only)",
            "reason": f"the grant of {second['id']} holds it too",
        }
    ]
    assert (await env.current(agent)).version == 3
    assert await env.turn_on(agent, "light.hall") == 200


async def test_an_undo_never_opens_all_services(env: Env) -> None:
    """The first control grant of an old read agent turned ``any`` off
    (TASK-248.2). The operator then gave control of the kitchen light. ``any``
    back would let the agent call each direct service on it. The undo keeps
    ``any`` false, and takes the light and its service back."""
    agent = await env.agent(READ_LOCK)
    found = await env.ask(
        agent, control={"entities": ["light.hall"]}, services=["light.turn_on"]
    )
    assert (await env.decide(agent, found, "approve"))[0] == 200
    await _edit(env, agent, "control", entities=["light.hall", "light.kitchen"])
    status, done = await _undo(env, agent, found)
    assert status == 200, done
    (undo,) = done["undos"]
    assert undo["taken_back"] == ["light.hall", "light.turn_on"]
    assert [k["part"] for k in undo["kept"]] == ["any service"]
    assert "each direct service" in undo["kept"][0]["reason"]
    ha = (await env.current(agent)).definition.tools.ha
    assert ha.control.entities == ("light.kitchen",)
    assert (ha.services.any_, ha.services.allow) == (False, ())
    env.h.ha.commands.clear()
    assert await env.service(agent, "light.toggle", "light.kitchen") == 403
    assert await env.turn_on(agent, "light.kitchen") == 403
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []


async def test_an_undo_takes_the_services_back(env: Env) -> None:
    """``any`` was on before the grant, and the grant kept it (TASK-248.2).
    The undo takes the light and the named services back."""
    agent = await env.agent(KITCHEN)
    found = await env.ask(
        agent,
        control={"entities": ["light.hall"]},
        services=["light.turn_on", "script.turn_on"],
    )
    assert (await env.decide(agent, found, "approve"))[0] == 200
    status, done = await _undo(env, agent, found)
    assert status == 200, done
    (undo,) = done["undos"]
    assert undo["taken_back"] == ["light.hall", "light.turn_on", "script.turn_on"]
    assert undo["kept"] == []
    ha = (await env.current(agent)).definition.tools.ha
    assert (ha.services.any_, ha.services.allow) == (True, ())
    env.h.ha.commands.clear()
    assert await env.service(agent, "script.turn_on", "light.kitchen") == 403
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []


async def test_an_undo_of_a_grant_with_the_same_open_request_revokes_it(
    env: Env,
) -> None:
    """The request cannot open again next to an open request with the same
    access, so it is ``revoked``. The other request stays open."""
    agent = await env.agent(READ_LOCK)
    found = await env.ask(agent, read={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "approve"))[0] == 200
    await _edit(env, agent, entities=["lock.front"])
    again = await env.ask(agent, read={"entities": ["light.hall"]})
    await _edit(env, agent, entities=["lock.front", "light.hall"])
    status, done = await _undo(env, agent, found)
    assert (status, done["state"]) == (200, "revoked")
    _, seen = await env.call(agent, "GET", f"/requests/{again['id']}")
    assert seen["state"] == "open"


async def test_an_undo_of_a_denial_opens_the_request_again(env: Env) -> None:
    """AC 2: before the expiry the request is open, pinned and approvable."""
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "deny"))[0] == 200
    status, done = await _undo(env, agent, found)
    assert (status, done["state"], done["decision"]) == (200, "open", None)
    assert done["undos"][0]["decision"] == "denied"
    assert done["grant"]["control_add"]["entities"] == ["light.hall"]
    assert await _open_pins(env) == 1
    assert (await env.current(agent)).version == 1
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []
    status, approved = await env.decide(agent, found, "approve")
    assert (status, approved["state"]) == (200, "approved")
    assert await env.turn_on(agent, "light.hall") == 200


async def test_a_request_keeps_its_inbox_after_an_undo(env: Env) -> None:
    """TASK-266.2: the second decision goes to the inbox of the request."""
    agent = await env.agent()
    body = {
        "kind": "ha_scope",
        "reason": "For the night mode.",
        "ha": {"read": {"entities": ["light.hall"]}},
        "inbox": "sensors",
    }
    _, found = await env.call(agent, "POST", "/requests", body)
    assert (await env.decide(agent, found, "deny"))[0] == 200
    status, again = await _undo(env, agent, found)
    assert (status, again["state"], again["inbox"]) == (200, "open", "sensors")
    assert (await env.decide(agent, found, "approve"))[0] == 200
    rows = await env.db("SELECT kind, inbox, data FROM machine_inbox ORDER BY id")
    assert [
        (r["kind"], r["inbox"], json.loads(r["data"])["decision"]) for r in rows
    ] == [
        ("request_decision", "sensors", "denied"),
        ("request_decision", "sensors", "approved"),
    ]


async def test_an_undo_of_a_denial_fails_after_the_expiry(env: Env) -> None:
    """AC 2: after the expiry the undo is refused, and nothing changes."""
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "deny"))[0] == 200
    env.clock.shift = timedelta(days=7, seconds=1)
    status, body = await _undo(env, agent, found)
    assert (status, body["error"]["code"]) == (409, "conflict")
    assert "expired" in body["error"]["message"]
    _, seen = await env.call(agent, "GET", f"/requests/{found['id']}")
    assert (seen["state"], seen["undos"]) == ("denied", [])
    assert await _open_pins(env) == 0


async def test_an_undo_of_a_denial_fails_when_the_agent_asked_again(
    env: Env,
) -> None:
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "deny"))[0] == 200
    again = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    status, body = await _undo(env, agent, found)
    assert (status, body["error"]["code"]) == (409, "conflict")
    assert again["id"] in body["error"]["message"]


async def test_an_undo_of_a_denial_sees_an_old_open_twin(env: Env) -> None:
    """Review L2: the open twin is in the old form (``level`` and a list).
    The undo of the denial still sees it and does not open a second card."""
    agent = await env.agent(KITCHEN)
    hall = {"entities": ["light.hall"]}
    found = await env.ask(agent, control=hall, services=["light.turn_on"])
    assert (await env.decide(agent, found, "deny"))[0] == 200
    again = await env.ask(agent, control=hall, services=["light.turn_on"])
    old = {
        "level": "control",
        "read": {"entities": [], "domains": []},
        "control": {"entities": ["light.hall"], "domains": []},
        "services": ["light.turn_on"],
    }
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE machine_requests SET access = ? WHERE id = ?",
            (json.dumps(old), again["id"].removeprefix("req-")),
        ).connection.commit()
    )
    status, body = await _undo(env, agent, found)
    assert (status, body["error"]["code"]) == (409, "conflict")
    assert again["id"] in body["error"]["message"]
    assert await _open_pins(env) == 1


async def test_an_undo_of_a_grant_after_the_expiry_revokes_it(env: Env) -> None:
    """The scope goes back also after the expiry. The request cannot open
    again, so its state is ``revoked``."""
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "approve"))[0] == 200
    env.clock.shift = timedelta(days=7, seconds=1)
    status, done = await _undo(env, agent, found)
    assert (status, done["state"]) == (200, "revoked")
    assert done["decision"]["granted"]["control"]["entities"] == ["light.hall"]
    assert done["undos"][0]["taken_back"] == ["light.hall"]
    assert await _open_pins(env) == 0
    env.h.ha.commands.clear()
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []
    assert (await _undo(env, agent, found))[0] == 409


async def test_only_open_and_ended_requests_refuse_an_undo(env: Env) -> None:
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert (await _undo(env, agent, found))[0] == 409
    assert (await env.call(agent, "DELETE", f"/requests/{found['id']}"))[0] == 200
    assert (await _undo(env, agent, found))[0] == 409
    path = f"/requests/{found['id']}/undo"
    for body in (
        {"decided_at": "x", "note": "x"},
        {},
        {"decided_at": None},
        {"decided_at": ""},
        {"decided_at": 2},
    ):
        status, error = await env.manage(agent, "POST", path, body)
        assert (status, error["error"]["code"]) == (400, "bad_request"), body


async def test_the_channel_cannot_undo(env: Env) -> None:
    agent = await env.agent(KITCHEN)
    found = await env.ask(agent, level="control", control={"entities": ["light.hall"]})
    assert (await env.decide(agent, found, "approve"))[0] == 200
    for path in (
        f"/requests/{found['id']}/undo",
        f"/api/agents/{agent.id}/machine/requests/{found['id']}/undo",
    ):
        status, _ = await env.call(agent, "POST", path, {})
        assert status in {404, 405, 501}, path
    assert (await env.current(agent)).version == 2
    assert await env.turn_on(agent, "light.hall") == 200


async def test_an_undo_needs_the_ui_header() -> None:
    """The guard refuses a change of the management API without ``Origin``
    or ``X-Hagent-UI``, before the route runs."""
    guard: OriginGuard = await _guard(STANDALONE)
    path = f"/api/agents/{'a' * 32}/machine/requests/req-{'b' * 32}/undo"
    host = {"Host": "hagent.example.lan:8099"}
    request = _request("POST", path, headers=host)
    assert await _code(guard, request) == "origin_required"
    request = _request("POST", path, headers={**host, "X-Hagent-UI": "1"})
    assert await _code(guard, request) is None
    assert LinkComponent.exempt_paths


# ------------------------------------------------------------ review fixes


async def _forecast(env: Env, agent: Agent) -> int:
    """A data-only call of the read path."""
    status, _ = await env.call(
        agent,
        "POST",
        "/ha/api/services/weather/get_forecasts?return_response",
        {"entity_id": "weather.home", "type": "daily"},
    )
    return status


async def test_an_undo_never_opens_a_data_only_service(env: Env) -> None:
    """Review B1: ``READ_ALLOWLIST`` opens ``weather.get_forecasts`` on
    each read entity of an agent with no control target. The first control
    grant gave a control target and a service, with ``any`` off. A later
    grant adds ``weather.home`` to the read scope. With the control target,
    the services close the read path. Without it, the read path opens on
    ``weather.home`` (TASK-248.1 review, F4). So the undo keeps the control
    target with the reason, and takes the service back (TASK-248.2)."""
    agent = await env.agent(READ_LOCK)
    first = await env.ask(
        agent, control={"entities": ["light.hall"]}, services=["light.turn_on"]
    )
    assert (await env.decide(agent, first, "approve"))[0] == 200
    second = await env.ask(agent, read={"entities": ["weather.home"]})
    assert (await env.decide(agent, second, "approve"))[0] == 200
    assert await _forecast(env, agent) == 403

    status, done = await _undo(env, agent, first)
    assert status == 200, done
    (undo,) = done["undos"]
    assert undo["taken_back"] == ["light.turn_on"]
    kept = {k["part"]: k["reason"] for k in undo["kept"]}
    assert "weather.get_forecasts on weather.home" in kept["light.hall"]
    assert "any service" in kept
    env.h.ha.commands.clear()
    assert await _forecast(env, agent) == 403
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []


async def test_an_undo_keeps_the_access_of_a_later_grant(env: Env) -> None:
    """Review I1: request B controls ``light.lounge``. The operator gave
    it through the domain of request A, so B named only the entity. The
    undo of A keeps the domain and says why."""
    agent = await env.agent(KITCHEN)
    first = await env.ask(agent, level="control", control={"domains": ["light"]})
    assert (await env.decide(agent, first, "approve"))[0] == 200
    # The operator moves the domain out of control for a moment, so that B
    # asks for the entity.
    await _edit(env, agent, "control", domains=[])
    second = await env.ask(
        agent, level="control", control={"entities": ["light.lounge"]}
    )
    await _edit(env, agent, "control", domains=["light"])
    assert (await env.decide(agent, second, "approve"))[0] == 200
    assert await env.turn_on(agent, "light.lounge") == 200

    status, done = await _undo(env, agent, first)
    assert status == 200, done
    (last,) = done["undos"]
    assert last["taken_back"] == []
    assert last["kept"] == [
        {
            "part": "light.*",
            "reason": "it was removed in version 3 and added again later",
        }
    ]
    assert await env.turn_on(agent, "light.lounge") == 200


async def test_an_undo_of_an_old_level_rise_moves_control_back(env: Env) -> None:
    """Review M2: a grant of the old model raised the level of a read agent
    to control. V-1 and V are stored in the old form. The undo moves the
    target back from ``control`` to ``read``, and a control call on it
    never reaches HA (TASK-248.2)."""
    agent = await env.agent(READ_LOCK)
    found = await env.ask(
        agent, control={"entities": ["lock.front"]}, services=["lock.unlock"]
    )
    assert (await env.decide(agent, found, "approve"))[0] == 200
    # The old form of V-1, V and the decision: a level rise.
    old = {
        1: READ_LOCK,
        2: {
            "level": "control",
            "scope": {"entities": ["lock.front"]},
            "services": ["lock.unlock"],
        },
    }
    granted = {
        "level": "control",
        "read": {"entities": ["lock.front"], "domains": []},
        "control": {"entities": [], "domains": []},
        "services": ["lock.unlock"],
    }

    def store(conn: Any) -> None:
        for version, ha in old.items():
            (row,) = conn.execute(
                "SELECT definition FROM agent_versions WHERE agent_id = ?"
                " AND version = ?",
                (agent.id, version),
            ).fetchall()
            data = json.loads(row["definition"])
            data["tools"]["ha"] = ha
            conn.execute(
                "UPDATE agent_versions SET definition = ? WHERE agent_id = ?"
                " AND version = ?",
                (json.dumps(data), agent.id, version),
            )
        (row,) = conn.execute(
            "SELECT decision FROM machine_requests WHERE id = ?",
            (found["id"].removeprefix("req-"),),
        ).fetchall()
        decision = json.loads(row["decision"])
        decision["granted"] = granted
        conn.execute(
            "UPDATE machine_requests SET decision = ? WHERE id = ?",
            (json.dumps(decision), found["id"].removeprefix("req-")),
        )
        conn.commit()

    await env.h.db.run(store)
    stored = await env.db(
        "SELECT definition FROM agent_versions WHERE agent_id = ? AND version = 2",
        agent.id,
    )
    assert json.loads(stored[0]["definition"])["tools"]["ha"]["level"] == "control"
    # V gives the lock service on the moved target.
    assert await env.service(agent, "lock.unlock", "lock.front") == 200

    status, done = await _undo(env, agent, found)
    assert status == 200, done
    (undo,) = done["undos"]
    assert undo["taken_back"] == [
        "any service",
        "lock.front (control back to read only)",
        "lock.unlock",
    ]
    assert undo["kept"] == []
    ha = (await env.current(agent)).definition.tools.ha
    assert ha.control.empty
    assert ha.read.entities == ("lock.front",)
    assert ha.services.allow == ()
    env.h.ha.commands.clear()
    for name in ("lock.unlock", "lock.lock"):
        assert await env.service(agent, name, "lock.front") == 403
    assert env.ha_calls() == []
    # The read access of V-1 stays.
    assert (await env.call(agent, "GET", "/ha/api/states/lock.front"))[0] == 200
