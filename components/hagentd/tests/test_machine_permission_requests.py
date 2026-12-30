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
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition, MachineFields
from hagent_app.machine import channel
from hagent_app.machine.grants import HAView, RequestError
from hagent_app.machine.request_kinds import KINDS, parse_request
from hagent_app.machine.undo import Plan, Version
from hagent_app.pins.notify import PinNotice, notice_text
from helpers.agents import definition
from helpers.gate import Gate
from helpers.wait import wait_until
from test_machine_request_undo import _open_pins, _undo
from test_machine_requests import KITCHEN, REASON, Env, env

__all__ = ["env"]

A, B, C = "a.example.com:443", "b.example.com:443", "c.example.org:8443"
WILD = "*.example.com:443"
NO_HA = HAView(None, None)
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


async def test_an_approval_gives_the_right_to_change_notes(env: Env) -> None:
    """TASK-291: an approval turns ``tools.notes`` on and nothing else. The undo
    turns it off."""

    async def notes() -> bool:
        return (await env.current(agent)).definition.tools.notes

    agent = await env.agent()
    before = json.loads((await env.current(agent)).definition.to_json())
    found = await _ask(env, agent, "notes")
    assert (found["kind"], found["notes"], found["state"]) == ("notes", True, "open")
    assert await notes() is False
    status, done = await env.decide(agent, found, "approve")
    assert (status, done["state"]) == (200, "approved")
    after = json.loads((await env.current(agent)).definition.to_json())
    before["tools"]["notes"] = True
    assert after == before
    assert (await _post(env, agent, "notes"))[0] == 409
    status, back = await _undo(env, agent, found)
    assert (status, back["state"]) == (200, "open")
    assert await notes() is False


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


async def test_a_held_permission_is_a_conflict(env: Env) -> None:
    """AC 3: the whole access is there. A part that is there goes from the
    request."""
    agent = await env.agent(tools__radio=True, machine={"egress": [WILD, C]})
    held: list[tuple[str, dict[str, Any]]] = [
        ("radio", {}),
        ("egress", {"egress": [C]}),
        # The wildcard covers them.
        ("egress", {"egress": [A, "x.y.example.com:443", "*.y.example.com:443"]}),
    ]
    for kind, field in held:
        status, body = await _post(env, agent, kind, **field)
        assert (status, body["error"]["code"]) == (409, "conflict"), field
    assert env.notifier.notices == []
    # Another port and the domain itself are not covered.
    hosts = ["a.example.com:80", "example.com:443"]
    found = await _ask(env, agent, "egress", egress=[A, C, *hosts])
    assert found["egress"] == hosts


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


@pytest.mark.parametrize(("kind", "field"), ALL_KINDS)
async def test_the_title_of_the_card_is_app_text(
    env: Env, kind: str, field: dict[str, Any]
) -> None:
    """Review M3: the card and the pin have the same title. It names the
    permission, as the notice does, and holds no text of the agent."""
    agent = await env.agent(KITCHEN)
    await _ask(env, agent, kind, **field)
    value = field.get("ha") or field.get("egress") or True
    _, listed = await env.manage(agent, "GET", "/requests")
    title = listed["requests"][0]["title"]
    assert " access request: " in title
    assert REASON not in title
    (pin,) = await env.db("SELECT title FROM code_pins")
    (notice,) = env.notifier.notices
    assert pin["title"] == title
    assert notice.title == KINDS[kind].notice_title(KINDS[kind].parse(value))
    assert notice.title.split(":")[0] == title.split(":")[0]
    assert REASON not in str(notice)


def test_no_notice_cuts_its_title() -> None:
    """Second review: the largest request of each kind. The phone notice cuts
    a title after 120 characters."""
    names = [f"light.l{n}" for n in range(100)]
    domains = [f"d{n}" for n in range(10)]
    ha = {
        "read": {"entities": names, "domains": domains},
        "control": {
            "entities": [f"switch.s{n}" for n in range(100)],
            "domains": [f"e{n}" for n in range(10)],
        },
        "services": {"any": True, "allow": [f"switch.x{n}" for n in range(50)]},
    }
    hosts = [f"*.h{n}.example.com:65535" for n in range(20)]
    titles = []
    for name, value in (
        ("ha_scope", ha),
        ("egress", hosts),
        ("radio", True),
        ("notes", True),
    ):
        kind = KINDS[name]
        title = kind.notice_title(kind.parse(value))
        assert notice_text(PinNotice("a", "Box", "p", title))[1] == title
        titles.append(title)
    assert titles == [
        "HA access request: 271 parts (read, control, call any service)",
        "Network access request: 20 hosts, 20 with a wildcard",
        RADIO_TITLE,
        "Notes access request: change the notes of entities and devices",
    ]


@pytest.mark.parametrize("kind", ["ha_scope", "egress"])
async def test_a_repeat_after_a_manual_edit_asks_for_the_rest(
    env: Env, kind: str
) -> None:
    """The operator gives a part by hand. The open card keeps its content, so
    the repeat makes a new request for the rest."""
    agent = await env.agent({"read": {"entities": ["light.kitchen"]}})
    field: dict[str, Any] = {"egress": [A, B]}
    if kind == "ha_scope":
        field = {"ha": {"read": {"entities": ["light.hall", "lock.front"]}}}
    first = await _ask(env, agent, kind, **field)
    data = json.loads((await env.current(agent)).definition.to_json())
    data["machine"]["egress"] = [A]
    data["tools"]["ha"]["read"]["entities"].append("light.hall")
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    rest = await _ask(env, agent, kind, **field)
    assert rest["id"] != first["id"]
    if kind == "egress":
        assert rest["egress"] == [B]
    else:
        assert rest["ha"]["read"]["entities"] == ["lock.front"]
    assert await _post(env, agent, kind, **field) == (200, rest)
    _, listed = await env.call(agent, "GET", "/requests")
    assert {r["id"] for r in listed["requests"]} == {first["id"], rest["id"]}
    assert first in listed["requests"]


async def test_the_card_names_the_host_that_is_still_new(env: Env) -> None:
    """Review S1: the operator adds one host while the card is open."""
    agent = await env.agent()
    await _ask(env, agent, "egress", egress=[A, B])
    for own, new in ((A, B), (B, A)):
        await _edit(env, agent, hosts=[own])
        _, listed = await env.manage(agent, "GET", "/requests")
        grant = listed["requests"][0]["grant"]
        assert grant["add"] == [new]
        assert grant["changes"] == [f"Network: adds 1 host: {new}"]


async def test_a_full_list_is_a_problem_before_the_click(env: Env) -> None:
    """The definition holds at most 200 hosts."""
    agent = await env.agent(
        machine={"egress": [f"h{n}.example:443" for n in range(199)]}
    )
    found = await _ask(env, agent, "egress", egress=[A, B])
    _, listed = await env.manage(agent, "GET", "/requests")
    (shown,) = listed["requests"]
    assert shown["grant"] is None
    assert shown["grant_problem"]["code"] == "definition_invalid"
    assert shown["grant_problem"]["details"][0]["loc"] == ["machine", "egress"]
    assert (await env.decide(agent, found, "approve"))[0] == 422
    assert (await env.current(agent)).version == 1
    assert (await env.decide(agent, found, "approve", subset=[A]))[0] == 200


@pytest.mark.parametrize(("kind", "field"), KIND_FIELDS)
async def test_a_refused_budget_has_its_details(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str, field: dict[str, Any]
) -> None:
    """TASK-278: the card, the dry run and the approval give the issue of the
    real limit check for these kinds too."""
    agent = await env.agent(budget__daily_usd=5)
    env.machine.type_budget = lambda: 2.0
    monkeypatch.setattr(env.h.agents, "_check", env.machine.limit_check)
    found = await _ask(env, agent, kind, **field)
    _, listed = await env.manage(agent, "GET", "/requests")
    (shown,) = listed["requests"]
    problem = shown["grant_problem"]
    assert (shown["grant"], problem["code"]) == (None, "definition_invalid")
    (issue,) = problem["details"]
    assert (issue["loc"], issue["type"]) == (
        ["budget", "daily_usd"],
        "limit_above_setting",
    )
    assert issue["ctx"] == {"value": 5, "limit": 2.0, "kind": "machine"}
    status, body = await env.decide(agent, found, "approve", dry_run=True)
    assert (status, body) == (200, {"grant": None, "grant_problem": problem})
    status, body = await env.decide(agent, found, "approve")
    assert (status, body["error"]["details"]) == (422, [issue])
    assert (await env.current(agent)).version == 1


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


@pytest.mark.parametrize("duration", ["2h", "", 3600, None, ["1h"]])
async def test_an_unknown_duration_approves_nothing(env: Env, duration: Any) -> None:
    agent = await env.agent()
    found = await _ask(env, agent, "egress", egress=[A])
    status, body = await env.decide(agent, found, "approve", duration=duration)
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert await _hosts(env, agent) == ()


async def test_only_hosts_have_a_duration(env: Env) -> None:
    agent = await env.agent()
    found = await _ask(env, agent, "radio")
    status, body = await env.decide(agent, found, "approve", duration="1h")
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert not await _radio(env, agent)


async def _timed(env: Env, agent: Agent, **hours: float) -> None:
    """The operator gives an end to A or B, in hours from now."""
    data = json.loads((await env.current(agent)).definition.to_json())
    ends = data["machine"].setdefault("egress_ends", {})
    for name, value in hours.items():
        ends[{"a": A, "b": B}[name]] = (
            env.clock() + timedelta(hours=value)
        ).isoformat()
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


async def test_the_agent_asks_again_for_an_ended_host(env: Env) -> None:
    agent = await env.agent(machine={"egress": [A, B]})
    await _timed(env, agent, a=-1, b=1)
    _, facts = await env.call(agent, "GET", "/self")
    assert facts["egress"]["allow"] == [B]
    # B is still open: the request leaves it out.
    found = await _ask(env, agent, "egress", egress=[A, B])
    assert found["egress"] == [A]
    ends = (await _fields(env, agent)).egress_ends
    assert (await env.decide(agent, found, "approve", duration="1d"))[0] == 200
    fields = await _fields(env, agent)
    assert fields.egress == (A, B)
    assert fields.egress_ends[A] > ends[A]
    assert fields.egress_ends[B] == ends[B]
    # After the undo, A is an ended host again.
    _, back = await _undo(env, agent, found)
    assert back["undos"][0]["taken_back"] == [A]
    fields = await _fields(env, agent)
    assert (fields.egress, fields.egress_ends) == ((A, B), ends)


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


async def test_an_approval_keeps_the_other_ended_hosts(env: Env) -> None:
    agent = await env.agent(machine={"egress": [B]})
    await _timed(env, agent, b=-1)
    found = await _ask(env, agent, "egress", egress=[A])
    assert (await env.decide(agent, found, "approve"))[0] == 200
    fields = await _fields(env, agent)
    assert (fields.egress, set(fields.egress_ends)) == ((B, A), {B})
    _, back = await _undo(env, agent, found)
    assert (back["undos"][0]["taken_back"], back["undos"][0]["kept"]) == ([A], [])
    fields = await _fields(env, agent)
    assert (fields.egress, set(fields.egress_ends)) == ((B,), {B})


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


async def test_an_approval_that_changes_no_time_names_no_end(env: Env) -> None:
    agent = await env.agent(machine={"egress": []})
    found = await _ask(env, agent, "egress", egress=[A])
    await _edit(env, agent, hosts=[A])
    _, done = await env.decide(agent, found, "approve", duration="1h")
    assert (await _fields(env, agent)).egress_ends == {}
    assert done["decision"]["version"] is None
    assert "ends_at" not in done["decision"]
    (item,) = await env.items(agent)
    assert "ends_at" not in item["data"]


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


async def test_a_new_end_of_the_operator_stays_after_the_undo(env: Env) -> None:
    """The grant ended, and the operator renewed the host by hand."""
    agent = await env.agent()
    found = await _ask(env, agent, "egress", egress=[A, B])
    assert (await env.decide(agent, found, "approve", duration="1h"))[0] == 200
    env.clock.shift = timedelta(hours=2)
    await _edit(env, agent, radio=True)
    await _timed(env, agent, a=24)
    status, body = await _undo(env, agent, found)
    assert (status, body["error"]["code"]) == (409, "conflict")
    assert A in body["error"]["message"]
    assert A in (await _fields(env, agent)).egress_ends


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


async def _approved_twice(env: Env, agent: Agent) -> tuple[Any, Any]:
    """Two approvals of the radio permission. The first one adds nothing,
    and the operator turns the permission off before the second one."""
    first = await _ask(env, agent, "radio")
    await _edit(env, agent, radio=True)
    status, done = await env.decide(agent, first, "approve")
    assert (status, done["decision"]["version"]) == (200, None)
    await _edit(env, agent, radio=False)
    second = await _ask(env, agent, "radio")
    assert (await env.decide(agent, second, "approve"))[0] == 200
    return first, second


async def test_an_older_approval_with_no_version_blocks_no_undo(env: Env) -> None:
    """Review S2: the first approval saw an older definition version."""
    agent = await env.agent()
    first, second = await _approved_twice(env, agent)
    status, done = await _undo(env, agent, second)
    assert (status, done["undos"][0]["taken_back"]) == (200, ["radio access"])
    assert not await _radio(env, agent)
    # An undo of an approval that added nothing takes nothing back.
    await _edit(env, agent, radio=True)
    await env.call(agent, "DELETE", f"/requests/{second['id']}")
    status, done = await _undo(env, agent, first)
    assert (status, done["state"]) == (200, "open")
    assert (done["undos"][0]["version"], done["undos"][0]["taken_back"]) == (None, [])
    assert await _radio(env, agent)


async def test_an_old_approval_of_unknown_order_keeps_its_access(env: Env) -> None:
    """A row from before the column ``seen_version``."""
    agent = await env.agent()
    first, second = await _approved_twice(env, agent)

    def forget(conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE machine_requests SET seen_version = NULL")

    await env.h.db.run(forget)
    status, body = await _undo(env, agent, second)
    assert (status, body["error"]["code"]) == (409, "conflict")
    assert first["id"] in body["error"]["message"]
    assert await _radio(env, agent)


async def test_a_later_approval_with_no_version_keeps_its_host(env: Env) -> None:
    agent = await env.agent()
    first = await _ask(env, agent, "egress", egress=[A, B])
    second = await _ask(env, agent, "egress", egress=[A])
    assert (await env.decide(agent, first, "approve"))[0] == 200
    _, done = await env.decide(agent, second, "approve")
    assert done["decision"]["version"] is None
    _, done = await _undo(env, agent, first)
    assert done["undos"][0]["taken_back"] == [B]
    (kept,) = done["undos"][0]["kept"]
    assert (kept["part"], second["id"] in kept["reason"]) == (A, True)
    assert await _hosts(env, agent) == (A,)


async def test_an_undo_after_the_expiry_revokes(env: Env) -> None:
    agent = await env.agent()
    found = await _ask(env, agent, "egress", egress=[A])
    assert (await env.decide(agent, found, "approve"))[0] == 200
    env.clock.shift = timedelta(days=8)
    status, done = await _undo(env, agent, found)
    assert (status, done["state"]) == (200, "revoked")
    assert await _hosts(env, agent) == ()


async def test_an_undo_of_one_kind_keeps_the_other_kinds(env: Env) -> None:
    agent = await env.agent(KITCHEN)
    ha = await env.ask(agent, control={"entities": ["light.hall"]})
    hosts = await _ask(env, agent, "egress", egress=[A])
    radio = await _ask(env, agent, "radio")
    for found in (ha, hosts, radio):
        assert (await env.decide(agent, found, "approve"))[0] == 200
    assert (await _undo(env, agent, ha))[0] == 200
    now = (await env.current(agent)).definition
    assert now.tools.ha.control.entities == ("light.kitchen",)
    assert (now.machine.egress, now.tools.radio) == ((A,), True)
    assert (await _undo(env, agent, hosts))[0] == 200
    now = (await env.current(agent)).definition
    assert (now.machine.egress, now.tools.radio) == ((), True)


def test_the_new_kinds_need_no_ha() -> None:
    """A radio or host request works while HA is not connected."""

    def machine(*hosts: str) -> AgentDefinition:
        data = definition(kind="machine", machine={"egress": list(hosts)})
        return AgentDefinition.from_json(json.dumps(data))

    kind = KINDS["egress"]
    old, new = machine(C), machine(C, A)
    assert kind.to_ask((A, C), old, NO_HA) == (A,)
    _, merged = kind.merge((A,), (A,), old, 1, NO_HA)
    assert merged == new
    history = [Version(1, old), Version(2, new)]
    assert kind.undo_plan(history, [A], [], NO_HA) == Plan(old, (A,), ())


async def test_only_the_ha_kind_waits_for_changed_registries(env: Env) -> None:
    """TASK-277: HA changed a registry entry, and the app loads it. An undo of
    HA access compares whole scopes, so it says "try again". Hosts and radio
    need no registry."""
    agent = await env.agent(KITCHEN)
    ha = await env.ask(agent, control={"entities": ["light.hall"]})
    assert (await env.decide(agent, ha, "approve"))[0] == 200
    with Gate(env.h.ha):
        await env.h.ha.registry_changed("entity", "lock.front")
        await wait_until(lambda: env.h.registry.state == "changing")
        for kind, field in (("egress", {"egress": [A]}), ("radio", {})):
            found = await _ask(env, agent, kind, **field)
            assert (await env.decide(agent, found, "approve"))[0] == 200
            assert (await _undo(env, agent, found))[0] == 200
        status, body = await _undo(env, agent, ha)
        assert status == 503
        assert "try again in a few seconds" in json.dumps(body)
    await wait_until(lambda: env.h.registry.settled() is not None)
    assert (await _undo(env, agent, ha))[0] == 200


async def test_radio_reads_and_streams_share_one_window(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:

    monkeypatch.setattr(channel, "RADIO_CALLS", 1, raising=False)
    agent = await env.agent(KITCHEN)
    assert await _radio_code(env, agent) == "scope_denied"
    for path in ("/radio/events", "/radio/devices"):
        status, body = await env.call(agent, "GET", path)
        assert status == 429
        assert body["error"]["code"] == "rate_limited"
