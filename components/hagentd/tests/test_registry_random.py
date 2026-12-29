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
"""

from __future__ import annotations

import asyncio
import copy
import json
import random
from collections.abc import Callable
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.machine.ha_api import event_fate
from hagent_app.tools import registry as registry_module
from hagent_app.tools.registry import HARegistry, RegistrySnapshot, parse_snapshot
from hagent_app.tools.scope import (
    REGISTRY_CHANGING,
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
        self.handler: Callable[[dict[str, Any]], None] = lambda _e: None
        self.new = 0

    # The interface of the client

    async def subscribe_events(self, handler: Any, *_a: Any, **_k: Any) -> Any:
        self.handler = handler
        return self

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

    def rename(self, old: str, new: str) -> None:
        entry = self.data["entity"].pop(old)
        self.data["entity"][new] = {**entry, "entity_id": new}
        self.fire("entity", new, "update", old_entity_id=old, changes={})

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


@pytest.mark.parametrize("seed", range(24))
async def test_no_answer_uses_old_data(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.0)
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
