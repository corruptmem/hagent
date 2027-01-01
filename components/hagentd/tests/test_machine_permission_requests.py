"""TASK-260: the harness requests for the radio permission and for egress
hosts (design-machine section 5.10).

The test plays the agent over its UNIX socket, and the operator over the
management API (``test_machine_requests.py`` has the fixture). The rules:

- A request changes no definition. Only an approval does.
- An approval adds exactly the parts that the card showed.
- The operator sees each wildcard and each local address.
- An undo removes only what the approval added.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition, MachineFields
from hagent_app.machine.grants import RequestError
from hagent_app.machine.request_kinds import parse_request
from test_machine_request_undo import _open_pins, _undo
from test_machine_requests import KITCHEN, REASON, Env, env

__all__ = ["env"]

A, B, C = "a.example.com:443", "b.example.com:443", "c.example.org:8443"
WILD = "*.example.com:443"
RADIO_TITLE = "Radio access request: read the Bluetooth scanners"


async def _post(
    env: Env, agent: Agent, kind: str, inbox: str | None = None, **field: Any
) -> tuple[int, Any]:
    body = {"kind": kind, "reason": REASON, **field}
    if inbox is not None:
        body["inbox"] = inbox
    return await env.call(agent, "POST", "/requests", body)


async def _ask(env: Env, agent: Agent, kind: str, **field: Any) -> Any:
    status, found = await _post(env, agent, kind, **field)
    assert status == 201, found
    return found


async def _hosts(env: Env, agent: Agent) -> tuple[str, ...]:
    return (await env.current(agent)).definition.machine.egress


async def _radio(env: Env, agent: Agent) -> bool:
    return (await env.current(agent)).definition.tools.radio


async def _radio_code(env: Env, agent: Agent) -> str:
    """The error of a radio read. This app runs no radio store, so an agent
    with the permission gets ``radio_unavailable``."""
    _, body = await env.call(agent, "GET", "/radio/scanners")
    code: str = body["error"]["code"]
    return code


async def _edit(
    env: Env, agent: Agent, hosts: list[str] | None = None, radio: bool | None = None
) -> None:
    """An edit of the operator, as /permissions saves it."""
    data = json.loads((await env.current(agent)).definition.to_json())
    if hosts is not None:
        data["machine"]["egress"] = hosts
    if radio is not None:
        data["tools"]["radio"] = radio
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


# ------------------------------------------------------------ the card flow


async def test_a_radio_request_turns_the_permission_on_and_off(env: Env) -> None:
    """AC 1: the card, the approval and the undo. The HA scope stays."""
    agent = await env.agent(KITCHEN)
    before = (await env.current(agent)).definition
    assert await _radio_code(env, agent) == "scope_denied"
    found = await _ask(env, agent, "radio", inbox="sensors")
    assert (found["kind"], found["radio"], found["state"]) == ("radio", True, "open")
    assert found["inbox"] == "sensors"
    assert {"ha", "egress", "grant"}.isdisjoint(found)
    assert (await env.current(agent)).version == 1
    assert await _radio_code(env, agent) == "scope_denied"

    _, chat = await env.manage(agent, "GET", "/chat")
    (entry,) = chat["entries"]
    assert (entry["type"], entry["id"], entry["entities"]) == (
        "request",
        found["id"],
        [],
    )
    assert entry["grant"]["base_version"] == 1
    assert entry["grant"]["add"] == ["radio"]
    assert entry["grant"]["changes"][0].startswith("Radio: on (")
    (notice,) = env.notifier.notices
    assert REASON not in str(notice)
    (pin,) = await env.db("SELECT title FROM code_pins WHERE unpinned_at IS NULL")
    assert pin["title"] == RADIO_TITLE

    status, done = await env.decide(agent, found, "approve", base_version=1)
    assert (status, done["state"]) == (200, "approved")
    assert (done["decision"]["granted"], done["decision"]["not_granted"]) == (
        True,
        False,
    )
    assert await _radio_code(env, agent) == "radio_unavailable"
    now = (await env.current(agent)).definition
    assert now.tools.radio
    assert now.tools.ha == before.tools.ha
    assert now.machine == before.machine
    version = max(await env.h.agents.versions(agent.id), key=lambda v: v.version)
    assert version.request_id == found["id"]
    assert version.note == (
        f"Harness request {found['id']}, approved. Granted: radio access."
    )
    _, items = await env.call(agent, "GET", "/inbox?inbox=sensors")
    (item,) = items["items"]
    assert item["cause_text"] == "Radio access request approved"
    assert (item["data"]["granted"], item["data"]["version"]) == (True, 2)

    status, back = await _undo(env, agent, found)
    assert (status, back["state"], back["decision"]) == (200, "open", None)
    assert back["undos"][0]["taken_back"] == ["radio access"]
    assert back["undos"][0]["decided"]["granted"] is True
    assert not await _radio(env, agent)
    assert await _radio_code(env, agent) == "scope_denied"
    assert await _open_pins(env) == 1
    assert env.ha_calls() == []


async def test_an_approval_adds_exactly_the_hosts(env: Env) -> None:
    """AC 2: the hosts of the request in their one form, next to the hosts
    of the operator. The undo removes only them."""
    agent = await env.agent(KITCHEN, machine={"egress": ["own.example:443"]})
    before = (await env.current(agent)).definition
    found = await _ask(env, agent, "egress", egress=["B.Example.com.:443", A, B])
    assert found["egress"] == [A, B]
    assert "ha" not in found
    _, listed = await env.manage(agent, "GET", "/requests")
    grant = listed["requests"][0]["grant"]
    line = f"Network: adds 2 hosts: {A}, {B}"
    assert grant == {"base_version": 1, "add": [A, B], "changes": [line]}
    assert await _hosts(env, agent) == ("own.example:443",)
    (notice,) = env.notifier.notices
    assert "example" not in str(notice)

    status, done = await env.decide(agent, found, "approve", base_version=1)
    assert (status, done["state"]) == (200, "approved")
    assert (done["decision"]["granted"], done["decision"]["not_granted"]) == (
        [A, B],
        [],
    )
    now = (await env.current(agent)).definition
    assert now.machine.egress == ("own.example:443", A, B)
    assert now.tools == before.tools
    _, facts = await env.call(agent, "GET", "/self")
    assert facts["egress"] == {"allow": ["own.example:443", A, B]}
    (item,) = await env.items(agent)
    assert item["cause_text"] == "Network access request approved"
    assert item["data"]["granted"] == [A, B]

    status, back = await _undo(env, agent, found)
    assert (status, back["state"]) == (200, "open")
    assert back["undos"][0]["taken_back"] == [A, B]
    assert await _hosts(env, agent) == ("own.example:443",)
    # The operator can approve it again.
    assert (await env.decide(agent, found, "approve"))[0] == 200
    assert await _hosts(env, agent) == ("own.example:443", A, B)


async def test_a_host_of_the_standard_list_needs_no_request(env: Env) -> None:
    """TASK-321: only while the switch of the agent is on. An undo takes the own
    entry away and says that the list still opens the host."""
    machine = {"egress": [], "egress_standard": True}
    agent = await env.agent(KITCHEN, machine=machine)
    both = await _ask(env, agent, "egress", egress=[A, B])
    assert (await env.decide(agent, both, "approve"))[0] == 200
    env.machine._standard_hosts = lambda: (WILD,)
    status, body = await _post(env, agent, "egress", egress=["new.example.com:443"])
    assert (status, body["error"]["code"]) == (409, "conflict")
    found = await _ask(env, agent, "egress", egress=["new.example.com:443", C])
    assert found["egress"] == [C]
    status, done = await _undo(env, agent, both)
    still = "(still reachable through the standard list)"
    wanted = [f"{h} {still}" for h in (A, B)]
    assert (status, done["undos"][0]["taken_back"]) == (200, wanted)
    assert (await env.h.agents.get(agent.id)).definition.machine.egress == ()

    other = await env.agent(KITCHEN, name="Other", machine={"egress": []})
    assert (await _ask(env, other, "egress", egress=[A]))["egress"] == [A]


KIND_FIELDS: list[tuple[str, dict[str, Any]]] = [
    ("radio", {}),
    ("notes", {}),
    ("egress", {"egress": [A, WILD]}),
]


@pytest.mark.parametrize(("kind", "field"), KIND_FIELDS)
@pytest.mark.parametrize("end", ["deny", "expire", "withdraw", "dry_run"])
async def test_a_request_without_an_approval_changes_nothing(
    env: Env, kind: str, field: dict[str, Any], end: str
) -> None:
    """AC 5: no version and no other data of the definition."""
    agent = await env.agent(KITCHEN)
    before = await env.current(agent)
    found = await _ask(env, agent, kind, **field)
    assert await env.current(agent) == before
    label = {"radio": "Radio", "notes": "Notes", "egress": "Network"}[kind]
    if end == "deny":
        status, done = await env.decide(agent, found, "deny", note="No.")
        assert (status, done["state"]) == (200, "denied")
        assert done["decision"]["granted"] is None
        (item,) = await env.items(agent)
        assert item["cause_text"] == f"{label} access request denied"
    elif end == "expire":
        env.clock.shift = timedelta(days=8)
        assert env.machine.requests is not None
        assert await env.machine.requests.expire() == 1
        (item,) = await env.items(agent)
        assert item["cause_text"] == f"{label} access request expired"
        assert (await env.decide(agent, found, "approve"))[0] == 409
    elif end == "withdraw":
        assert (await env.call(agent, "DELETE", f"/requests/{found['id']}"))[0] == 200
        assert (await env.decide(agent, found, "approve"))[0] == 409
    else:
        status, body = await env.decide(agent, found, "approve", dry_run=True)
        assert (status, body["grant_problem"]) == (200, None)
        assert body["grant"]["add"]
    assert await env.current(agent) == before
    assert await _radio_code(env, agent) == "scope_denied"


# ------------------------------------------------------------ the refusals


async def test_the_limits_count_each_kind_together(env: Env) -> None:
    """AC 3: 10 open requests of all kinds. The same request again gives the
    open one, also at the limit."""
    agent = await env.agent()
    radio = await _ask(env, agent, "radio")
    await env.ask(agent, read={"entities": ["light.hall"]})
    for number in range(8):
        await _ask(env, agent, "egress", egress=[f"h{number}.example:443"])
    status, body = await _post(env, agent, "egress", egress=[A])
    assert (status, body["error"]["code"]) == (429, "rate_limited")
    assert await _post(env, agent, "radio", radio=True) == (200, radio)
    status, same = await _post(env, agent, "egress", egress=["H1.example:443"])
    assert (status, same["egress"]) == (200, ["h1.example:443"])
    assert len(env.notifier.notices) == 10
    # The 30 of 24 hours count each kind too.
    await env.call(agent, "DELETE", f"/requests/{radio['id']}")
    for _ in range(20):
        found = await _ask(env, agent, "radio")
        await env.call(agent, "DELETE", f"/requests/{found['id']}")
    status, body = await _post(env, agent, "radio")
    assert (status, body["error"]["code"]) == (429, "rate_limited")


class _PausedDb:
    """The database of the request service. Its first call waits, so another
    decision can come between the call of the agent and its transaction."""

    def __init__(self, db: Any) -> None:
        self._db = db
        self.waits, self.go_on = asyncio.Event(), asyncio.Event()

    async def run[T](self, work: Callable[..., T]) -> T:
        if not self.waits.is_set():
            self.waits.set()
            await self.go_on.wait()
        found: T = await self._db.run(work)
        return found


HALL = {"read": {"entities": ["light.hall"]}}
ALL_KINDS: list[tuple[str, dict[str, Any]]] = [
    ("radio", {}),
    ("notes", {}),
    ("egress", {"egress": [A]}),
    ("ha_scope", {"ha": HALL}),
]


@pytest.mark.parametrize("approve", [True, False])
@pytest.mark.parametrize(("kind", "field"), ALL_KINDS)
async def test_a_repeat_during_the_approval_makes_no_second_card(
    env: Env, kind: str, field: dict[str, Any], approve: bool
) -> None:
    """Review M1: the check of the held access and the check of the open
    requests see the same moment."""
    agent = await env.agent(KITCHEN)
    first = await _ask(env, agent, kind, **field)
    requests = env.machine.requests
    assert requests is not None
    db = requests.db
    paused = _PausedDb(db)
    requests.db = paused  # type: ignore[assignment]
    repeat = asyncio.create_task(_post(env, agent, kind, **field))
    await asyncio.wait_for(paused.waits.wait(), 10)
    if approve:
        assert (await env.decide(agent, first, "approve"))[0] == 200
    paused.go_on.set()
    status, body = await repeat
    if approve:
        assert (status, body["error"]["code"]) == (409, "conflict")
    else:
        assert (status, body) == (200, first)
    (row,) = await env.db("SELECT COUNT(*) AS n FROM machine_requests")
    assert (row["n"], len(env.notifier.notices)) == (1, 1)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"kind": "budget"}, "request_not_allowed"),
        ({"kind": "radio", "radio": False}, "bad_request"),
        ({"kind": "radio", "radio": 1}, "bad_request"),
        ({"kind": "radio", "egress": [A]}, "bad_request"),
        ({"kind": "notes", "notes": False}, "bad_request"),
        ({"kind": "notes", "radio": True}, "bad_request"),
        ({"kind": "radio", "reason": " "}, "bad_request"),
        ({"kind": "egress"}, "bad_request"),
        ({"kind": "egress", "egress": []}, "bad_request"),
        ({"kind": "egress", "egress": A}, "bad_request"),
        ({"kind": "egress", "egress": [1]}, "bad_request"),
        ({"kind": "egress", "egress": ["a.example"]}, "bad_request"),
        ({"kind": "egress", "egress": ["*:443"]}, "bad_request"),
        ({"kind": "egress", "egress": ["*.com:443"]}, "bad_request"),
        ({"kind": "egress", "egress": ["a.*.example.com:443"]}, "bad_request"),
        ({"kind": "egress", "egress": ["b\u00fccher.example:443"]}, "bad_request"),
        ({"kind": "egress", "egress": ["https://a.example/"]}, "bad_request"),
        ({"kind": "egress", "egress": [A], "ha": {}}, "bad_request"),
        (
            {"kind": "egress", "egress": [f"h{n}.example:1" for n in range(21)]},
            "bad_request",
        ),
    ],
)
def test_a_wrong_body_is_refused(body: dict[str, Any], code: str) -> None:
    with pytest.raises(RequestError) as err:
        parse_request({"reason": REASON, **body})
    assert err.value.code == code


# ------------------------------------------------------------ what is shown


async def test_an_approval_never_adds_what_the_card_did_not_show(env: Env) -> None:
    """The agent takes its request back and asks for more. The click on the
    old card adds nothing. A click for an old definition adds nothing too."""
    agent = await env.agent()
    old = await _ask(env, agent, "egress", egress=[A])
    await env.call(agent, "DELETE", f"/requests/{old['id']}")
    new = await _ask(env, agent, "egress", egress=[A, WILD])
    assert new["id"] != old["id"]
    assert (await env.decide(agent, old, "approve"))[0] == 409
    assert await _hosts(env, agent) == ()
    await _edit(env, agent, hosts=[C])
    status, body = await env.decide(agent, new, "approve", base_version=1)
    assert (status, body["error"]["code"]) == (409, "version_conflict")
    assert await _hosts(env, agent) == (C,)
    # No route changes a request that is there.
    for method in ("PUT", "PATCH", "POST"):
        status, _ = await env.call(
            agent, method, f"/requests/{new['id']}", {"egress": [C]}
        )
        assert status in {404, 405}
    _, listed = await env.call(agent, "GET", "/requests")
    assert listed["requests"] == [new]


# ------------------------------------------------------------ a part


async def test_a_subset_adds_only_its_hosts(env: Env) -> None:
    agent = await env.agent()
    found = await _ask(env, agent, "egress", egress=[A, B, C, WILD])
    for subset, word in (
        ([], "1 to 20"),
        (["d.example:443"], "not in the request"),
        ({"egress": [A]}, "1 to 20"),
        # The wildcard would open A and B, which the operator refuses.
        ([WILD], A),
        ([WILD, A], B),
    ):
        status, body = await env.decide(agent, found, "approve", subset=subset)
        assert (status, body["error"]["code"]) == (400, "bad_request"), subset
        assert word in body["error"]["message"]
    assert (await env.current(agent)).version == 1

    status, preview = await env.decide(
        agent, found, "approve", dry_run=True, subset=[A, C]
    )
    assert (status, preview["grant"]["add"]) == (200, [A, C])
    status, done = await env.decide(agent, found, "approve", subset=[C, A])
    assert (status, done["state"]) == (200, "partially_approved")
    assert (done["decision"]["granted"], done["decision"]["not_granted"]) == (
        [A, C],
        [WILD, B],
    )
    assert await _hosts(env, agent) == (A, C)
    version = max(await env.h.agents.versions(agent.id), key=lambda v: v.version)
    assert version.note == (
        f"Harness request {found['id']}, partly approved. Granted: {A}, {C}."
        f" Not granted: {WILD}, {B}."
    )


@pytest.mark.parametrize(("kind", "field"), ALL_KINDS)
async def test_a_null_subset_approves_nothing(
    env: Env, kind: str, field: dict[str, Any]
) -> None:
    """Review M2: only a missing ``subset`` means the whole request."""
    agent = await env.agent(KITCHEN)
    found = await _ask(env, agent, kind, **field)
    before = await env.current(agent)
    for more in ({"dry_run": True}, {}):
        status, body = await env.decide(agent, found, "approve", subset=None, **more)
        assert (status, body["error"]["code"]) == (400, "bad_request")
    assert await env.current(agent) == before
    _, listed = await env.call(agent, "GET", "/requests")
    assert listed["requests"] == [found]
    status, done = await env.decide(agent, found, "approve")
    assert (status, done["state"]) == (200, "approved")


# ------------------------------------------------------------ the undo


# --------------------------------------------- the time of a grant (TASK-293.16)


async def _fields(env: Env, agent: Agent) -> MachineFields:
    return (await env.current(agent)).definition.machine


@pytest.mark.parametrize(
    ("duration", "hours"), [("1h", 1), ("1d", 24), ("always", None), (None, None)]
)
async def test_an_approval_gives_a_host_for_a_time(
    env: Env, duration: str | None, hours: int | None
) -> None:
    agent = await env.agent(machine={"egress": ["own.example:443"]})
    found = await _ask(env, agent, "egress", egress=[A, B])
    body = {} if duration is None else {"duration": duration}
    _, seen = await env.decide(agent, found, "approve", dry_run=True, **body)
    assert seen["grant"]["add"] == [A, B]
    start = env.clock()
    status, done = await env.decide(agent, found, "approve", **body)
    assert status == 200
    fields = await _fields(env, agent)
    assert fields.egress == ("own.example:443", A, B)
    (item,) = await env.items(agent)
    _, facts = await env.call(agent, "GET", "/self")
    if hours is None:
        assert fields.egress_ends == {}
        assert "ends_at" not in done["decision"]
        assert "ends" not in facts["egress"]
        return
    end = fields.egress_ends[A]
    assert fields.egress_ends == {A: end, B: end}
    assert abs(end - start - timedelta(hours=hours)) < timedelta(seconds=30)
    assert datetime.fromisoformat(done["decision"]["ends_at"]) == end
    assert item["data"]["ends_at"] == done["decision"]["ends_at"]
    assert facts["egress"]["ends"] == {A: end.isoformat(), B: end.isoformat()}


async def _timed(env: Env, agent: Agent, **hours: float) -> None:
    """The operator gives an end to A or B, in hours from now."""
    data = json.loads((await env.current(agent)).definition.to_json())
    ends = data["machine"].setdefault("egress_ends", {})
    for name, value in hours.items():
        ends[{"a": A, "b": B}[name]] = (
            env.clock() + timedelta(hours=value)
        ).isoformat()
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


async def test_an_approval_makes_no_time_shorter(env: Env) -> None:
    agent = await env.agent(machine={"egress": []})
    found = await _ask(env, agent, "egress", egress=[A, B])
    # The operator adds both while the card is open.
    await _edit(env, agent, hosts=[A, B])
    await _timed(env, agent, b=0.5)
    _, done = await env.decide(agent, found, "approve", duration="1h")
    fields = await _fields(env, agent)
    assert set(fields.egress_ends) == {B}
    end = datetime.fromisoformat(done["decision"]["ends_at"])
    assert fields.egress_ends[B] == end
    # The undo gives B its old time back.
    old = end - timedelta(hours=0.5)
    status, back = await _undo(env, agent, found)
    assert (status, back["undos"][0]["taken_back"]) == (200, [B])
    fields = await _fields(env, agent)
    assert fields.egress == (A, B)
    assert set(fields.egress_ends) == {B}
    assert abs(fields.egress_ends[B] - old) < timedelta(seconds=30)


async def test_the_undo_ignores_an_ended_host_that_the_operator_renewed(
    env: Env,
) -> None:
    """The request never named B, so B is no reason to refuse the undo."""
    agent = await env.agent(machine={"egress": [B]})
    await _timed(env, agent, b=-1)
    found = await _ask(env, agent, "egress", egress=[A])
    assert (await env.decide(agent, found, "approve"))[0] == 200
    await _edit(env, agent, hosts=[B])
    await _timed(env, agent, b=24)
    fields = await _fields(env, agent)
    status, back = await _undo(env, agent, found)
    assert status == 200, back
    undo = back["undos"][0]
    assert undo["taken_back"] == []
    assert [k["part"] for k in undo["kept"]] == [A]
    assert await _fields(env, agent) == fields


async def test_the_undo_keeps_the_grant_of_another_request(env: Env) -> None:
    """Two open requests name B. The undo of the first one keeps it, and the
    undo of the wildcard keeps the host that a later request names."""
    agent = await env.agent()
    first = await _ask(env, agent, "egress", egress=[B, WILD])
    second = await _ask(env, agent, "egress", egress=[A, B])
    assert (await env.decide(agent, first, "approve"))[0] == 200
    # WILD covers A. The approval lists A all the same.
    assert (await env.decide(agent, second, "approve"))[0] == 200
    assert await _hosts(env, agent) == (WILD, B, A)
    status, done = await _undo(env, agent, first)
    assert status == 200
    assert done["undos"][0]["taken_back"] == [WILD]
    (kept,) = done["undos"][0]["kept"]
    assert (kept["part"], second["id"] in kept["reason"]) == (B, True)
    assert await _hosts(env, agent) == (B, A)
    # The second grant did not add B, so its undo keeps B and says why.
    _, done = await _undo(env, agent, second)
    assert done["undos"][0]["taken_back"] == [A]
    assert done["undos"][0]["kept"] == [
        {"part": B, "reason": "the agent had it before this approval"}
    ]
    assert await _hosts(env, agent) == (B,)


async def test_the_undo_keeps_each_change_of_the_operator(env: Env) -> None:
    agent = await env.agent()
    hosts = await _ask(env, agent, "egress", egress=[A, B])
    radio = await _ask(env, agent, "radio")
    assert (await env.decide(agent, hosts, "approve"))[0] == 200
    assert (await env.decide(agent, radio, "approve"))[0] == 200
    # The operator removes A, adds it again, and adds C.
    await _edit(env, agent, hosts=[B], radio=False)
    await _edit(env, agent, hosts=[B, A, C], radio=True)
    status, done = await _undo(env, agent, hosts)
    assert status == 200
    assert done["undos"][0]["taken_back"] == [B]
    assert [k["part"] for k in done["undos"][0]["kept"]] == [A]
    assert await _hosts(env, agent) == (A, C)
    # The switch is the one of the operator now. The request stays approved.
    status, body = await _undo(env, agent, radio)
    assert (status, body["error"]["code"]) == (409, "conflict")
    assert "added again" in body["error"]["message"]
    assert await _radio(env, agent)
    _, listed = await env.call(agent, "GET", f"/requests/{radio['id']}")
    assert listed["state"] == "approved"
    # The operator turns it off: the undo then changes nothing.
    await _edit(env, agent, radio=False)
    version = (await env.current(agent)).version
    status, done = await _undo(env, agent, radio)
    assert (status, done["state"], done["undos"][0]["version"]) == (200, "open", None)
    assert (await env.current(agent)).version == version


async def test_an_undo_after_the_expiry_revokes(env: Env) -> None:
    agent = await env.agent()
    found = await _ask(env, agent, "egress", egress=[A])
    assert (await env.decide(agent, found, "approve"))[0] == 200
    env.clock.shift = timedelta(days=8)
    status, done = await _undo(env, agent, found)
    assert (status, done["state"]) == (200, "revoked")
    assert await _hosts(env, agent) == ()


async def test_the_undo_of_an_ended_grant_takes_nothing(env: Env) -> None:
    agent = await env.agent()
    found = await _ask(env, agent, "egress", egress=[A])
    assert (await env.decide(agent, found, "approve", duration="1h"))[0] == 200
    env.clock.shift = timedelta(hours=2)
    status, back = await _undo(env, agent, found)
    assert status == 200
    undo = back["undos"][0]
    assert undo["taken_back"] == []
    assert undo["kept"] == [{"part": A, "reason": "its time ended"}]


async def test_the_operator_sees_a_wildcard_and_a_local_address(env: Env) -> None:
    agent = await env.agent()
    hosts = [WILD, "192.168.4.5:80", "[fd00::1]:443", "93.184.215.14:443"]
    found = await _ask(env, agent, "egress", egress=hosts)
    _, listed = await env.manage(agent, "GET", "/requests")
    lines = listed["requests"][0]["grant"]["changes"]
    assert lines[0] == f"Network: adds 4 hosts: {', '.join(sorted(hosts))}"
    assert f"Wildcard {WILD}: opens each name below example.com, at each depth" in lines
    local = [x.split(" ")[2] for x in lines if x.startswith("Local address")]
    assert local == ["192.168.4.5:80:", "[fd00::1]:443:"]
    # The proxy closes the ports of hagent also with an entry (section 10.2).
    assert all(
        x.endswith("The ports of hagent itself stay closed")
        for x in lines
        if x.startswith("Local address")
    )
    (pin,) = await env.db("SELECT title FROM code_pins")
    assert pin["title"] == "Network access request: 4 hosts, 1 with a wildcard"
    assert found["egress"] == sorted(hosts)


@pytest.mark.parametrize("duration", ["2h", "", 3600, None, ["1h"]])
async def test_an_unknown_duration_approves_nothing(env: Env, duration: Any) -> None:
    agent = await env.agent()
    found = await _ask(env, agent, "egress", egress=[A])
    status, body = await env.decide(agent, found, "approve", duration=duration)
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert await _hosts(env, agent) == ()
