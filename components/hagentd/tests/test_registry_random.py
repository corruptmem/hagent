"""TASK-277: random changes of the HA registries, against a full load.

``Model`` is a small HA: it changes its registries with the cascades of HA
Core 2026.11, and it sends each event at once. It serves the commands of a
load slowly, so that changes come between and during them. The test asks the
scope check for many calls at each step. The truth is a snapshot of the model
at that time. The rules:

- A call that the app permits is permitted by the truth, and HA gets the same
  request.
- A final denial (not ``registry_changing``) is a denial by the truth too.
- After the last change, the snapshot is the same as a full load, and each
  answer is the same.

The second test runs whole calls and channel reads. The world changes while
they wait for the audit log and for HA: the registries, the definition, a
malformed event, or a lost link with changes that HA never tells. HA compares
each command with its own registries at the moment when it comes.
"""

from __future__ import annotations

import asyncio
import copy
import json
import random
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.ha import State
from hagent_app.http.events import ChangeEvents
from hagent_app.machine import ha_api
from hagent_app.machine.ha_api import (
    Answer,
    HAFailure,
    HAGateway,
    HAServices,
    event_fate,
)
from hagent_app.tools import ToolContext, ToolExecutor
from hagent_app.tools import registry as registry_module
from hagent_app.tools.base import ToolEnv
from hagent_app.tools.basis import Definitions, Grounds
from hagent_app.tools.registry import HARegistry, RegistrySnapshot, parse_snapshot
from hagent_app.tools.scope import (
    REGISTRY_CHANGING,
    AgentScope,
    ResolvedScope,
    ScopeDeniedError,
    agent_scope,
    check_service_call,
)
from helpers.agents import definition
from helpers.home import AREAS, DEVICES, ENTITIES, FLOORS, LABELS, services
from helpers.wait import wait_until

KINDS = ("entity", "device", "area", "floor", "label")
KEYS = {
    "entity": "entity_id",
    "device": "id",
    "area": "area_id",
    "floor": "floor_id",
    "label": "label_id",
}


class Model:
    """HA with its registries, as the ``HAClient`` of the registry."""

    connected = True
    link = 0

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.data: dict[str, dict[str, dict[str, Any]]] = {
            kind: {e[KEYS[kind]]: {"labels": [], **copy.deepcopy(e)} for e in entries}
            for kind, entries in zip(
                KINDS, (ENTITIES, DEVICES, AREAS, FLOORS, LABELS), strict=True
            )
        }
        self.services = services()
        self.removed: dict[str, dict[str, Any]] = {}
        self.subs: dict[str, tuple[Any, Any]] = {}
        # The event types that HA sends: none while the link is down.
        self.live: set[str] = set()
        self.new = 0

    # The interface of the client

    async def subscribe_events(
        self, handler: Any, event_type: str, *, on_lost: Any = None, **_k: Any
    ) -> Any:
        self.subs[event_type] = (handler, on_lost)
        self.live.add(event_type)
        return self

    def handler(self, event: dict[str, Any]) -> None:
        """Send an event, if the app has a subscription for it now."""
        if event["event_type"] in self.live:
            self.subs[event["event_type"]][0](event)

    async def unsubscribe(self) -> None:
        """The model is its own subscription."""

    def add_connect_listener(self, listener: Any) -> None:
        self.connect = listener

    def add_disconnect_listener(self, listener: Any) -> None:
        self.disconnect = listener

    async def _wait(self) -> None:
        for _ in range(self.rng.randrange(4)):
            await asyncio.sleep(0)

    async def command(self, message: dict[str, Any]) -> Any:
        """Read the registry at one moment. The command and the reply both
        take time, and changes can come in it."""
        await self._wait()
        kind = message["type"]
        if kind == "get_services":
            result: Any = copy.deepcopy(self.services)
        else:
            what = kind.removeprefix("config/").removesuffix("_registry/list")
            result = copy.deepcopy(list(self.data[what].values()))
        await self._wait()
        return result

    def truth(self) -> RegistrySnapshot:
        lists = {k: copy.deepcopy(list(v.values())) for k, v in self.data.items()}
        return parse_snapshot(
            entities=lists["entity"],
            devices=lists["device"],
            areas=lists["area"],
            floors=lists["floor"],
            labels=lists["label"],
            services=copy.deepcopy(self.services),
        )

    # Changes

    def fire(self, kind: str, entry_id: str, action: str, **more: Any) -> None:
        data = {"action": action, f"{kind}_id": entry_id, **more}
        self.handler({"event_type": f"{kind}_registry_updated", "data": data})

    def update(self, kind: str, entry_id: str, **values: Any) -> None:
        self.data[kind][entry_id].update(values)
        self.fire(kind, entry_id, "update", changes={})

    def remove(self, kind: str, entry_id: str) -> None:
        """Remove an entry with the cascade of HA."""
        if kind == "device":
            for e in list(self.data["entity"].values()):
                if e.get("device_id") == entry_id:
                    self.remove("entity", e["entity_id"])
        if kind in {"area", "floor"}:
            holders = ("area",) if kind == "floor" else ("device", "entity")
            for holder in holders:
                for key, e in self.data[holder].items():
                    if e.get(KEYS[kind]) == entry_id:
                        self.update(holder, key, **{KEYS[kind]: None})
        del self.data[kind][entry_id]
        self.fire(kind, entry_id, "remove")
        if kind == "label":
            for holder in ("device", "area", "entity"):
                for key, e in self.data[holder].items():
                    if entry_id in e["labels"]:
                        left = [lb for lb in e["labels"] if lb != entry_id]
                        self.update(holder, key, labels=left)

    def rename(self, old: str, new: str, *, malformed: bool = False) -> None:
        entry = self.data["entity"].pop(old)
        self.data["entity"][new] = {**entry, "entity_id": new}
        more: dict[str, Any] = {"old_entity_id": old, "changes": {"entity_id": old}}
        if malformed:
            wrong: list[dict[str, Any]] = [
                {"changes": {}},
                {"old_entity_id": "light.other"},
                {"changes": 1},
            ]
            more |= self.rng.choice(wrong)
            if self.rng.random() < 0.3:
                del more[self.rng.choice(["old_entity_id", "changes"])]
        self.fire("entity", new, "update", **more)

    def pick(self, kind: str) -> str | None:
        ids = sorted(self.data[kind])
        return self.rng.choice(ids) if ids else None

    def labels(self) -> list[str]:
        ids = sorted(self.data["label"])
        return self.rng.sample(ids, self.rng.randint(0, len(ids)))

    def change(self) -> None:
        """One random change."""
        rng = self.rng
        self.new += 1
        entity, device, area = (self.pick(k) for k in ("entity", "device", "area"))
        maybe = [None, "x"]
        changes: list[Callable[[], Any]] = []
        if entity is not None:
            domain = entity.split(".", 1)[0]
            others = [
                e for e in self.data["entity"] if e != entity and e.startswith(domain)
            ]
            changes += [
                lambda: self.update("entity", entity, area_id=rng.choice([None, area])),
                lambda: self.update("entity", entity, area_id=rng.choice([None, area])),
                lambda: self.update(
                    "entity", entity, device_id=rng.choice([None, device])
                ),
                lambda: self.update("entity", entity, labels=self.labels()),
                lambda: self.update("entity", entity, hidden_by=rng.choice(maybe)),
                lambda: self.update("entity", entity, name=f"N{self.new}"),
                lambda: self.remove("entity", entity),
                lambda: self.rename(entity, f"{domain}.new_{self.new}"),
            ]
            if others:
                # Another entity takes over the ID.
                other = rng.choice(others)

                def swap() -> None:
                    self.rename(entity, f"{domain}.new_{self.new}")
                    self.rename(other, entity)

                changes += [swap, swap]
        if device is not None:
            changes += [
                lambda: self.update("device", device, area_id=rng.choice([None, area])),
                lambda: self.update("device", device, area_id=rng.choice([None, area])),
                lambda: self.update("device", device, labels=self.labels()),
            ]
            if rng.random() < 0.3:
                changes.append(lambda: self.remove("device", device))
        if area is not None:
            floor = self.pick("floor")
            changes += [
                lambda: self.update("area", area, floor_id=rng.choice([None, floor])),
                lambda: self.update("area", area, labels=self.labels()),
            ]
        for kind in ("area", "floor", "label"):
            gone = self.pick(kind)
            if gone is not None and rng.random() < 0.1:
                changes.append(lambda k=kind, g=gone: self.remove(k, g))  # type: ignore[misc]

        def create() -> None:
            domain = rng.choice(["light", "switch", "media_player"])
            entity_id = f"{domain}.made_{self.new}"
            self.data["entity"][entity_id] = {
                "entity_id": entity_id,
                "device_id": rng.choice([None, device]),
                "area_id": rng.choice([None, area]),
                "labels": self.labels(),
            }
            self.fire("entity", entity_id, "create")

        def create_device() -> None:
            device_id = f"{self.new:032x}"
            self.data["device"][device_id] = {
                "id": device_id,
                "area_id": area,
                "labels": self.labels(),
            }
            self.fire("device", device_id, "create")

        def toggle_service() -> None:
            name = "light.turn_on"
            domain, service = name.split(".")
            data = {"domain": domain, "service": service}
            if service in self.services[domain]:
                self.removed[name] = self.services[domain].pop(service)
                self.handler({"event_type": "service_removed", "data": data})
            else:
                self.services[domain][service] = self.removed[name]
                self.handler({"event_type": "service_registered", "data": data})

        changes += [create, create_device, toggle_service]
        rng.choice(changes)()


def _definitions() -> list[AgentDefinition]:
    device = DEVICES[0]["id"]
    targets: list[dict[str, Any]] = [
        {"level": "control", "scope": {"areas": ["kitchen"]}},
        {"level": "control", "scope": {"floors": ["ground"]}},
        {"level": "control", "scope": {"labels": ["quiet", "heating"]}},
        {
            "level": "control",
            "scope": {"devices": [device], "entities": ["lock.front"]},
        },
        {"level": "control", "scope": {"entities": ["light.hall", "light.kitchen"]}},
        {"level": "control", "scope": {"domains": ["light"], "areas": ["lounge"]}},
        {"level": "read", "scope": {"areas": ["kitchen", "lounge"]}},
    ]
    return [
        AgentDefinition.from_json(
            json.dumps(definition(tools__ha=ha, inputs__devices=devices))
        )
        for ha, devices in zip(targets, ([], [], [device], [], [], [], []), strict=True)
    ]


DEFINITIONS = _definitions()


def _calls(rng: random.Random, model: Model, seen: list[str]) -> dict[str, Any]:
    """One random service call. ``seen`` holds old entity and device IDs too."""
    entity = rng.choice(seen)
    domain = entity.split(".", 1)[0] if "." in entity else "light"
    target: dict[str, Any] = {}
    kind = rng.choice(["entity", "entity", "device", "area", "floor", "label"])
    if kind == "entity":
        target["entity_id"] = [entity]
    else:
        ids = sorted({e[KEYS[kind]] for e in model.data[kind].values()} | {"kitchen"})
        target[f"{kind}_id"] = [rng.choice(ids)]
        domain = rng.choice(["light", "light", "switch", "climate", "media_player"])
    call: dict[str, Any] = {"domain": domain, "service": "turn_on", "target": target}
    if domain == "media_player":
        call["service"] = "join"
        call["data"] = {"group_members": [rng.choice(seen)]}
    if domain == "climate":
        call["service"] = "set_temperature"
    return call


def _answer(
    agent: AgentDefinition, reg: RegistrySnapshot, call: dict[str, Any]
) -> tuple[str, Any]:
    try:
        prepared = check_service_call(agent_scope(agent, reg), reg, (), **call)
    except ScopeDeniedError as err:
        return err.code, None
    return "ok", prepared


async def _in_turn(func: Any, /, *args: Any, **kwargs: Any) -> Any:
    """``asyncio.to_thread`` without a thread. Other work still runs before the
    result, but the seed decides the order, not the speed of the computer."""
    await asyncio.sleep(0)
    return func(*args, **kwargs)


@pytest.mark.parametrize("seed", range(24))
async def test_no_answer_uses_old_data(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(asyncio, "to_thread", _in_turn)
    rng = random.Random(seed)  # noqa: S311 - a test, not a secret
    model = Model(rng)
    registry = HARegistry(model)  # type: ignore[arg-type]
    await registry.start()
    counts = {"ok": 0, REGISTRY_CHANGING: 0, "denied": 0}
    seen = [*model.data["entity"], *model.data["device"]]
    try:
        await wait_until(lambda: not registry.stale)
        for _ in range(120):
            if rng.random() < 0.4:
                model.change()
                seen += [*model.data["entity"], *model.data["device"]]
                seen = sorted(set(seen))
            truth, now = model.truth(), registry.current()
            for _ in range(12):
                agent, call = rng.choice(DEFINITIONS), _calls(rng, model, seen)
                (code, prepared), right = (
                    _answer(agent, now, call),
                    _answer(agent, truth, call),
                )
                what = f"seed {seed}: {agent.tools.ha} {call}: {code}, truth {right}"
                if code == "ok":
                    assert right[0] == "ok", what
                    # HA gets the same call. The data scan can also find the
                    # ID of an entity that is gone: it checks more, not less.
                    assert prepared.request() == right[1].request(), what
                    assert prepared.path == right[1].path, what
                    assert prepared.data_entities >= right[1].data_entities, what
                elif code != REGISTRY_CHANGING:
                    assert right[0] != "ok", what
                counts[code if code in counts else "denied"] += 1
                event = {
                    "event_type": "state_changed",
                    "data": {"entity_id": rng.choice(seen)},
                }
                fate = event_fate(agent_scope(agent, now), event)
                assert fate in ("hold", event_fate(agent_scope(agent, truth), event)), (
                    f"seed {seed}: {agent.tools.ha} {event} {fate}"
                )
            await asyncio.sleep(0)
        await wait_until(lambda: registry.settled() is not None)
        # After the burst: the same data and the same answers as a full load.
        truth, now = model.truth(), registry.current()
        assert now == truth, f"seed {seed}"
        for _ in range(200):
            agent, call = rng.choice(DEFINITIONS), _calls(rng, model, seen)
            assert _answer(agent, now, call) == _answer(agent, truth, call), (
                f"seed {seed}: {agent.tools.ha} {call}"
            )
    finally:
        await registry.stop()
    # The test must see each kind of answer, else it proves nothing.
    assert min(counts.values()) > 0, f"seed {seed}: {counts}"


# ------------------------------------------------------- calls that wait


def _state(read: ResolvedScope, entity_id: str) -> State:
    now = datetime.now(UTC)
    state = "permitted" if read.contains(entity_id) else "secret"
    return State(entity_id, state, {}, now, now, {}, now)


class World(Model):
    """The model with a link that can break, service calls, histories and
    agents. It is the HA client, the reader of the agents, the states and the
    audit log of the tool executor and of the channel."""

    ready = True

    def __init__(self, rng: random.Random, events: ChangeEvents) -> None:
        super().__init__(rng)
        self.events = events
        self.agents = {
            f"agent{n}": Agent(f"agent{n}", f"A{n}", True, 1, d, "", "")
            for n, d in enumerate(DEFINITIONS)
        }
        self.asking = ""
        self.wrong: list[str] = []
        self.counts = dict.fromkeys(
            ("sent", "read", "listed", "refused", "lost", "bad"), 0
        )
        self.turmoil = True
        # What the agent may see at the moment of each registry list.
        self.moments: list[dict[str, set[str]]] = []

    # What can happen while a call waits

    async def pause(self) -> None:
        for _ in range(self.rng.randrange(3)):
            if self.turmoil and self.rng.random() < 0.5:
                await self.happen()
            await asyncio.sleep(0)

    async def happen(self) -> None:
        chance = self.rng.random()
        entity = self.pick("entity")
        if chance < 0.1:
            await self.lose_link()
        elif chance < 0.2 and entity is not None:
            self.counts["bad"] += 1
            self.new += 1
            name = f"{entity.split('.', 1)[0]}.bad_{self.new}"
            self.rename(entity, name, malformed=True)
        elif chance < 0.3:
            self.rescope(self.asking)
        else:
            self.change()

    def rescope(self, agent_id: str) -> None:
        agent = self.agents[agent_id]
        new = replace(
            agent, version=agent.version + 1, definition=self.rng.choice(DEFINITIONS)
        )
        self.agents[agent_id] = new
        data = {"version": new.version, "enabled": True}
        self.events.publish("agents", "updated", agent_id, data)

    async def lose_link(self) -> None:
        """Lose the link, change with no event, and connect again as the
        client does: one subscription after the other."""
        if not self.connected:
            return
        self.counts["lost"] += 1
        self.connected = False
        self.link += 1
        self.live.clear()
        for _handler, on_lost in self.subs.values():
            on_lost()
        await self.disconnect()
        for _ in range(self.rng.randrange(3)):
            self.change()
        await asyncio.sleep(0)
        for kind in list(self.subs):
            if self.rng.random() < 0.3:
                self.change()
                await asyncio.sleep(0)
            self.live.add(kind)
        self.connected = True
        await self.connect()

    # The definitions

    async def get_agent(self, agent_id: str) -> Agent | None:
        await asyncio.sleep(0)
        return self.agents.get(agent_id)

    # The commands, as HA gets them

    def scope(self) -> tuple[AgentScope, RegistrySnapshot]:
        """What the agent of the running call may do at this moment."""
        truth = self.truth()
        return agent_scope(self.agents[self.asking].definition, truth), truth

    async def call_service(
        self, domain: str, service: str, data: Any, **more: Any
    ) -> Any:
        self.counts["sent"] += 1
        scope, truth = self.scope()
        call = {"domain": domain, "service": service, "data": data}
        call["target"] = more["target"]
        try:
            check_service_call(scope, truth, (), **call)
        except ScopeDeniedError as err:
            self.wrong.append(f"HA got {call}: {err.code}")
        await self.pause()
        return SimpleNamespace(context_id="c", response=None)

    async def command_of_agent(self, message: dict[str, Any]) -> Any:
        """One registry list, as the channel asks for it."""
        what = message["type"].removeprefix("config/").removesuffix("_registry/list")
        answer = copy.deepcopy(list(self.data[what].values()))
        self.moments.append(self.visible())
        # Quiet moments are needed too, else no list ever ends.
        if self.rng.random() < 0.3:
            await self.pause()
        return answer

    def visible(self) -> dict[str, set[str]]:
        """What each registry list may show at this moment."""
        scope, truth = self.scope()
        entities = [
            e for e in truth.entities.values() if scope.read.contains(e.entity_id)
        ]
        devices = {e.device_id for e in entities if e.device_id is not None}
        areas = {e.area_id for e in entities}
        areas |= {truth.devices[d].area_id for d in devices if d in truth.devices}
        return {
            "entity": {e.entity_id for e in entities},
            "device": devices,
            "area": {a for a in areas if a is not None},
        }

    async def command_sized(self, message: dict[str, Any]) -> tuple[Any, int]:
        ids = message["entity_ids"]
        if not self.scope()[0].read.covers(ids):
            self.wrong.append(f"HA got a read of {ids}")
        await self.pause()
        return {e: [{"s": "on"}] for e in ids}, 10

    # The states: each one says if the agent may read it at this moment

    @property
    def stale(self) -> bool:
        return not self.connected

    def __iter__(self) -> Iterator[Any]:
        read = self.scope()[0].read
        return iter([_state(read, e) for e in sorted(self.data["entity"])])

    def get(self, entity_id: str) -> Any:
        return _state(self.scope()[0].read, entity_id)

    # The audit log

    async def begin(self, *_a: Any, **_k: Any) -> int:
        await self.pause()
        return 1

    async def denied(self, *_a: Any) -> int:
        return 1

    async def refused(self, *_a: Any) -> None:
        self.counts["refused"] += 1

    async def finish(self, *_a: Any, **_k: Any) -> None:
        await self.pause()


class ChannelHA:
    """The HA client of the channel. The world can then tell the lists of an
    agent from the loads of the app."""

    def __init__(self, world: Any) -> None:
        self._world = world
        self.command = world.command_of_agent

    def __getattr__(self, name: str) -> Any:
        return getattr(self._world, name)


KEYS_OF_LISTS = ("entity", "device", "area")


async def _list(world: Any, gateway: HAGateway, which: str) -> None:
    """A registry list. All of it must fit one moment."""
    world.moments.clear()
    try:
        make = await gateway.registry_list(world.asking, which)
        answer = await make()
    except HAFailure:
        return
    world.counts["listed"] += 1
    found = {e[KEYS[which]] for e in answer.data}
    assert any(found <= m[which] for m in world.moments), (which, found, world.moments)
    if await _leaves(world, gateway, answer):
        if which == "entity":
            # HA can have renamed one: the question is only the permission.
            assert world.scope()[0].read.covers(found), found
        else:
            assert found <= world.visible()[which], which


async def _leaves(world: Any, gateway: HAGateway, answer: Answer) -> bool:
    """The app makes the text of the answer. Then the last check."""
    await world.pause()
    try:
        return await gateway.permits(answer)
    except HAFailure:
        return False


async def _ask(
    world: Any, executor: ToolExecutor, gateway: HAGateway, seen: list[str]
) -> None:
    """One call or one read of a random agent."""
    rng = world.rng
    world.asking = rng.choice(sorted(world.agents))
    agent = world.agents[world.asking]
    entities = [e for e in seen if "." in e]
    names = rng.sample(entities, min(3, len(entities)))
    kinds = [
        "tool",
        "tool",
        "call",
        "call",
        "state",
        "states",
        "history",
        "all",
        *KEYS_OF_LISTS,
    ]
    kind = rng.choice(kinds)
    truth = world.truth()
    for _ in range(40):
        call = _calls(rng, world, seen)
        # Most random calls are outside the scope: look for a permitted one.
        if _answer(agent.definition, truth, call)[0] == "ok":
            break
    if kind == "tool":
        await executor.execute(ToolContext(agent), "ha.call_service", call)
        return
    answer: Any
    if kind == "call":
        answer = gateway.call_service(
            agent.id,
            call["domain"],
            call["service"],
            call.get("data"),
            call["target"],
            return_response=False,
        )
    elif kind == "state":
        answer = gateway.state(agent.id, names[0])
    elif kind == "states":
        answer = gateway.states(agent.id)
    elif kind in KEYS_OF_LISTS:
        await _list(world, gateway, kind)
        return
    else:
        asked = names if kind == "history" else None
        answer = gateway.history(agent.id, "2026-12-29T00:00:00Z", None, asked, {})
    try:
        data = await answer
        if kind not in ("call", "state"):
            large = await data()
            data = large.data
    except HAFailure:
        return
    if kind == "call":
        return
    world.counts["read"] += 1
    what = f"{kind} {names} of {world.agents[agent.id].definition}"
    assert "secret" not in repr(data), what
    if kind != "state" and await _leaves(world, gateway, large):
        rows = data if kind == "states" else [r for e in data for r in e]
        read = world.scope()[0].read
        assert read.covers(r["entity_id"] for r in rows), what


@pytest.mark.parametrize("seed", range(24))
async def test_no_wait_makes_an_old_permission_count(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(asyncio, "to_thread", _in_turn)
    monkeypatch.setattr(ha_api, "HA_CALLS", 10_000)
    rng = random.Random(seed)  # noqa: S311 - a test, not a secret
    events = ChangeEvents()
    world: Any = World(rng, events)
    reader: Any = SimpleNamespace(get=world.get_agent)
    registry = HARegistry(world)
    grounds = Grounds(Definitions(reader, events), world, lambda: registry)
    env = ToolEnv(ha=world, states=world, registry=registry, grounds=grounds)
    executor = ToolExecutor(env, world)
    gateway = HAGateway(
        HAServices(
            reader=reader,
            ha=cast(Any, ChannelHA(world)),
            states=world,
            grounds=grounds,
            executor=lambda: executor,
            registry=lambda: registry,
            audit=lambda: world,
        )
    )
    await registry.start()
    seen = [*world.data["entity"], *world.data["device"]]

    try:
        await wait_until(lambda: not registry.stale)
        for _ in range(250):
            if rng.random() < 0.3:
                world.asking = rng.choice(sorted(world.agents))
                await world.happen()
                seen = sorted({*seen, *world.data["entity"], *world.data["device"]})
            if rng.random() < 0.6:
                for _ in range(30):
                    if registry.settled() is not None:
                        break
                    await asyncio.sleep(0)
            await _ask(world, executor, gateway, seen)
            assert world.wrong == [], f"seed {seed}"
        # After the burst, the same data as a full load.
        world.turmoil = False
        await wait_until(lambda: registry.settled() is not None)
        assert registry.current() == world.truth(), f"seed {seed}"
    finally:
        await registry.stop()
    assert min(world.counts.values()) > 0, f"seed {seed}: {world.counts}"
