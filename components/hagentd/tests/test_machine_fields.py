"""TASK-210.13: the definition view of a machine agent shows only the fields
that the machine path reads.

``MACHINE.shown_fields`` is the whitelist of the view. For each path in
it, a probe gives two machine agents two values of the field and reads
what the machine path sees: ``GET /self``, ``GET /self/scope``, the
router, the meter or the peer checks. The values must differ. A new path
with no probe fails ``test_each_shown_field_has_a_probe``.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.harness.descriptor import DESCRIPTORS, HarnessDescriptor
from hagent_app.harness.kinds import MACHINE
from hagent_app.machine.harness import MACHINE_ASSIST_UNSUPPORTED
from hagent_app.outputs.component import OutputsComponent
from hagent_app.outputs.spec import SensorSpec
from hagent_app.peers.service import PeerError
from hagent_app.pins.component import PinsComponent
from hagent_app.providers import ConfigKeySource, Meter, PriceTable, ProvidersConfig
from hagent_app.providers.service import _definition_budgets
from hagent_app.router import InvocationRequest
from hagent_app.router import store as router_store
from hagent_app.router.component import (
    _Lane,
    _set_merge,
    fallback_result,
)
from hagent_app.router.models import InvocationResult
from hagent_app.skills.service import SkillLibrary
from hagent_app.tools.stores import StoreError
from helpers.agents import definition
from helpers.home import DEV_BEDROOM
from helpers.wait import wait_until
from test_machine_harness import (
    RELAY_MODELS,
    Env,
    _env,
    _get,
    _Providers,
    _self,
    _status,
)

type Pair = tuple[Any, Any]
type Probe = Callable[[Env], Awaitable[Pair]]


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=True, models=RELAY_MODELS):
        # A real meter with the budget lookup of the app, so that
        # ``GET /self`` gives the daily budget of the definition.
        config = ProvidersConfig()
        meter = Meter(item.h.db, config, PriceTable(), ConfigKeySource(config))
        meter.budget_lookup = _definition_budgets(item.ctx)
        cast("Any", item.machine)._providers = _MeteredProviders(meter)
        yield item


class _MeteredProviders(_Providers):
    def __init__(self, meter: Meter) -> None:
        super().__init__(RELAY_MODELS)
        self.meter = meter  # type: ignore[assignment]


async def _machine(env: Env, **changes: Any) -> Agent:
    """A machine agent with ``changes``, with its machine running."""
    agent = await env.h.agent(kind="machine", **changes)
    await wait_until(lambda: _status(env, agent.id) == "Running")
    return agent


def _sock(env: Env, agent: Agent) -> Path:
    return env.root / "channels" / f"hagent-{agent.id}" / "hagent.sock"


async def _update(env: Env, agent: Agent, **changes: Any) -> Agent:
    """``agent`` with nested ``changes`` (``peers__accept_from=...``)."""
    data = agent.definition.to_data()
    for key, value in changes.items():
        target = data
        *parents, last = key.split("__")
        for part in parents:
            target = target.setdefault(part, {})
        target[last] = value
    return await env.h.agents.update(
        agent.id, AgentDefinition.from_json(json.dumps(data))
    )


def _facts(key: str, *path: str | int) -> Callable[[Env, Agent], Awaitable[Any]]:
    """Read ``key`` (and ``path`` below it) of ``GET /self``."""

    async def read(env: Env, agent: Agent) -> Any:
        value = (await _self(_sock(env, agent)))[key]
        for part in path:
            value = value[part]
        return value

    return read


def _scope(key: str) -> Callable[[Env, Agent], Awaitable[Any]]:
    """Read ``key`` of ``GET /self/scope``: the scope of the HA path."""

    async def read(env: Env, agent: Agent) -> Any:
        status, data = await _get(_sock(env, agent), "/self/scope")
        assert status == 200
        return data[key]

    return read


async def _control_status(env: Env, agent: Agent) -> int:
    """A control call through the channel. A zero bound stops the first call."""
    connector = aiohttp.UnixConnector(path=str(_sock(env, agent)))
    url = "http://127.0.0.1:3180/ha/api/services/switch/turn_on"
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.post(url, json={"entity_id": "switch.kettle"}) as response,
    ):
        assert response.status in (200, 429)
        return response.status


async def _radio_status(env: Env, agent: Agent) -> int:
    """The status of ``GET /radio/scanners`` (TASK-254.3): 403 without the
    radio group. The test app has no radio store, so with the group the
    executor reaches the tool, which answers ``radio_unavailable`` (503)."""
    status, _ = await _get(_sock(env, agent), "/radio/scanners")
    return status


async def _notes_status(env: Env, agent: Agent) -> int:
    """The status of ``DELETE /notes/<target>`` (TASK-291): 403 without the right.
    The test HA has no notes, so with the right the tool answers 501."""
    connector = aiohttp.UnixConnector(path=str(_sock(env, agent)))
    url = "http://127.0.0.1:3180/notes/light.hall?seen=0123456789ab"
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.delete(url) as response,
    ):
        return response.status


def _pair(
    base: dict[str, Any],
    changed: dict[str, Any],
    observe: Callable[[Env, Agent], Awaitable[Any]],
) -> Probe:
    """A probe: one machine agent with ``base``, one with ``base`` and
    ``changed``, and what the machine path reads for each."""

    async def probe(env: Env) -> Pair:
        first = await _machine(env, **base)
        second = await _machine(env, **{**base, **changed})
        return await observe(env, first), await observe(env, second)

    return probe


# A second harness, with no machine field. The router binds no runtime for it.
OTHER = HarnessDescriptor(kind="other", title="Other")


async def _harness_of(env: Env, agent: Agent) -> str:
    found = env.router.harnesses.find(agent)
    return type(found).__name__


async def _kind(env: Env) -> Pair:
    machine = await _machine(env)
    DESCRIPTORS.register(OTHER)
    try:
        other = await env.h.agent(kind=OTHER.kind)
        return await _harness_of(env, machine), await _harness_of(env, other)
    finally:
        DESCRIPTORS.unregister(OTHER.kind)


def _request(agent: Agent) -> InvocationRequest:
    return InvocationRequest(agent.id, "event", caller={"subscription_id": "s1"})


def _queue(**concurrency: Any) -> Probe:
    """The concurrency mode and queue size of the router for the agent."""

    async def probe(env: Env) -> Pair:
        first = await env.h.agent(kind="machine")
        second = await env.h.agent(kind="machine", concurrency=concurrency)
        return tuple(  # type: ignore[return-value]
            env.router._mode(a, _request(a)) for a in (first, second)
        )

    return probe


def _merge(**concurrency: Any) -> Probe:
    """The merge settings of the lane of an event of the agent."""

    def lane_of(agent: Agent) -> tuple[frozenset[str], int]:
        lane = _Lane("k")
        _set_merge(lane, agent, _request(agent), "queued")
        return lane.coalesce, lane.max_changes

    async def probe(env: Env) -> Pair:
        first = await env.h.agent(kind="machine")
        second = await env.h.agent(kind="machine", concurrency=concurrency)
        return lane_of(first), lane_of(second)

    return probe


def _on_failure(base: dict[str, Any], changed: dict[str, Any]) -> Probe:
    """The result of the router when a machine invocation falls back
    (``machine_busy``, design-machine section 7.2)."""

    async def result(env: Env, on_failure: dict[str, Any]) -> tuple[str, Any]:
        agent = await env.h.agent(kind="machine", on_failure=on_failure)
        request = _request(agent)
        done = await fallback_result(
            env.h.db,
            InvocationResult(uuid.uuid4().hex, agent.id, "error"),
            request,
            agent.definition,
            "runtime_unavailable",
        )
        return done.status, done.result

    async def probe(env: Env) -> Pair:
        return await result(env, base), await result(env, {**base, **changed})

    return probe


async def _peer_row(env: Env, sender: Agent, receiver: Agent) -> str:
    """A peer invocation of ``receiver`` from ``sender`` at depth 1, now."""
    request = InvocationRequest(
        receiver.id,
        "peer",
        text="x",
        caller={"peer": {"agent_id": sender.id, "agent_name": sender.name, "depth": 1}},
    )
    invocation_id = uuid.uuid4().hex

    def run(conn: sqlite3.Connection) -> None:
        router_store.insert(conn, invocation_id, request, status="ok")

    await env.h.db.run(run)
    return invocation_id


class _Rows:
    """The invocation rows as the peer service reads them (``get``)."""

    def __init__(self, env: Env) -> None:
        self._env = env

    async def get(self, invocation_id: str) -> dict[str, Any] | None:
        found: dict[str, Any] | None = await self._env.h.db.run(
            lambda c: router_store.get(c, invocation_id)
        )
        return found


def _peer_limit(field: str, value: int) -> Probe:
    """The peer check of a message to a machine agent: the limits of the
    receiver apply (``peers.max_depth``, ``peers.max_per_hour``)."""

    async def outcome(
        env: Env, sender: Agent, receiver: Agent, invocation_id: str
    ) -> str:
        assert env.h.peers is not None
        try:
            await env.h.peers.service.check(sender, receiver.id, invocation_id)
        except PeerError as err:
            return err.code
        return "ok"

    async def probe(env: Env) -> Pair:
        assert env.h.peers is not None
        env.h.peers.service.use_router(cast("Any", _Rows(env)))
        sender = await env.h.agent(kind=MACHINE.kind, tools__peer=True)
        first = await env.h.agent(kind="machine", peers__accept_from=[sender.id])
        second = await env.h.agent(
            kind="machine",
            peers={"accept_from": [sender.id], field: value},
        )
        sender = await _update(env, sender, peers__send_to=[first.id, second.id])
        # One message of the sender to each receiver in this hour, and an
        # invocation of the sender at depth 1.
        await _peer_row(env, sender, first)
        await _peer_row(env, sender, second)
        started = await _peer_row(env, first, sender)
        return (
            await outcome(env, sender, first, started),
            await outcome(env, sender, second, started),
        )

    return probe


async def _accept_from(env: Env) -> Pair:
    other = await env.h.agent(kind=MACHINE.kind, tools__peer=True)
    first = await _machine(env)
    second = await _machine(env, peers={"accept_from": [other.id]})
    read = _facts("peers", "accept_from")
    return await read(env, first), await read(env, second)


# A scope with one entity. A scope probe adds one target to it.
_KETTLE = {"entities": ["switch.kettle"]}
_TARGETS: dict[str, Any] = {
    "all": True,
    "entities": ["switch.kettle", "light.hall"],
    "devices": [DEV_BEDROOM],
    "areas": ["lounge"],
    "floors": ["upstairs"],
    "labels": ["quiet"],
    "domains": ["lock"],
}


def _ha_probes() -> dict[str, Probe]:
    """The probes of the HA rows (TASK-248): each target of the read and
    the control scope, the services and admin."""
    probes: dict[str, Probe] = {}
    for scope in ("read", "control"):
        base = {f"tools__ha__{scope}": _KETTLE, "tools__ha__services": {"any": True}}
        for target, value in _TARGETS.items():
            changed = {target: value} if target == "all" else {**_KETTLE, target: value}
            probes[f"tools.ha.{scope}.{target}"] = _pair(
                base, {f"tools__ha__{scope}": changed}, _scope(scope)
            )
        probes[f"tools.ha.{scope}.except"] = _pair(
            base, {f"tools__ha__{scope}": {**_KETTLE, "except": _KETTLE}}, _scope(scope)
        )
    control = {"tools__ha__control": _KETTLE}
    probes["tools.ha.services.any"] = _pair(
        {**control, "tools__ha__services": {"allow": ["switch.turn_on"]}},
        {"tools__ha__services": {"any": True}},
        _scope("services"),
    )
    probes["tools.ha.services.allow"] = _pair(
        {**control, "tools__ha__services": {"any": True}},
        {"tools__ha__services": {"any": True, "allow": ["script.turn_on"]}},
        _scope("services"),
    )
    rights = {
        "view": True,
        "run.all": {"all": True},
        "run.entities": {"entities": ["automation.night"]},
        "propose": True,
        "change": True,
    }
    for name, value in rights.items():
        key = name.split(".")[0]
        probes[f"tools.ha.automations.{name}"] = _pair(
            control,
            {"tools__ha__automations": {key: value}},
            _scope("automations"),
        )
    probes["tools.ha.admin"] = _pair(
        {}, {"tools__ha__admin": True}, _facts("ha", "level")
    )
    return probes


class _Notices:
    async def pin_added(self, notice: Any) -> None:
        del notice


class _NoSecrets:
    def secrets(self) -> list[str]:
        return []


async def _notify_critical(env: Env) -> Pair:
    """The notice of a critical message: ``sent`` with the opt-in, else
    ``downgraded`` (TASK-210.16)."""
    pins = PinsComponent(cast("Any", _NoSecrets()))
    pins.notifier = _Notices()
    pins.bind(env.h.db)
    found = []
    for changes in ({}, {"machine": {"notify_critical": True}}):
        agent = await env.h.agent(kind="machine", **changes)
        found.append(
            await pins.machine_notice(
                agent.id,
                pin_id=None,
                message_id="post-" + uuid.uuid4().hex,
                title="Leak",
                level="critical",
                to=None,
            )
        )
    await pins.stop()
    return found[0], found[1]


async def _output_changes(env: Env) -> Pair:
    """The value changes that the outputs store of the ``/outputs`` routes
    accepts in 60 s: the bound of ``guardrails.max_output_changes``
    (TASK-241.5)."""
    outputs = OutputsComponent()
    outputs.bind(env.h.db)
    spec = SensorSpec(key="power", name="Power", platform="sensor", unit="kW")
    found = []
    for bound in (1, 2):
        agent = await env.h.agent(kind="machine", guardrails__max_output_changes=bound)
        await outputs.create(agent.id, "output", spec.to_data())
        accepted = 0
        for value in range(3):
            try:
                await outputs.set_values(agent.id, {"power": value}, context_id="c")
            except StoreError as err:
                assert err.code == "rate_limited"
            else:
                accepted += 1
        found.append(accepted)
    return found[0], found[1]


async def _output_create(env: Env, field: str, first: Any, second: Any) -> Pair:
    """Whether ``OutputsComponent.create`` accepts a sensor output under two
    values of ``guardrails.<field>`` (TASK-241.5)."""
    outputs = OutputsComponent()
    outputs.bind(env.h.db)
    spec = SensorSpec(key="power", name="Power", platform="sensor", unit="kW")
    outcomes: list[str] = []
    for value in (first, second):
        agent = await env.h.agent(kind="machine", **{f"guardrails__{field}": value})
        try:
            await outputs.create(agent.id, "output", spec.to_data())
        except StoreError as err:
            outcomes.append(err.code)
        else:
            outcomes.append("ok")
    return outcomes[0], outcomes[1]


def _output_guardrail(field: str, first: Any, second: Any) -> Probe:
    async def probe(env: Env) -> Pair:
        return await _output_create(env, field, first, second)

    return probe


async def _skills(env: Env) -> Pair:
    """The skills that ``/hagent/run/skills.json`` lists (TASK-210.21)."""
    library = SkillLibrary(env.h.db)
    assert env.machine._metadata is not None
    env.machine._metadata._skills = lambda: library

    async def names(agent: Agent) -> list[str]:
        path = env.root / "meta" / f"hagent-{agent.id}" / "skills.json"
        return [s["name"] for s in json.loads(path.read_text())["skills"]]

    first = await _machine(env)
    second = await _machine(env, skills=[{"name": "notes"}])
    return await names(first), await names(second)


# One probe for each row path of the definition view of a machine agent.
PROBES: dict[str, Probe] = {
    "name": _pair({"name": "First"}, {"name": "Second"}, _facts("name")),
    "kind": _kind,
    **_ha_probes(),
    "inputs.entities": _pair({}, {"inputs__entities": ["light.hall"]}, _scope("read")),
    "inputs.devices": _pair({}, {"inputs__devices": [DEV_BEDROOM]}, _scope("read")),
    "tools.radio": _pair({}, {"tools__radio": True}, _radio_status),
    "tools.notes": _pair({}, {"tools__notes": True}, _notes_status),
    "guardrails.max_outputs": _output_guardrail("max_outputs", 0, 1),
    "guardrails.max_ha_changes": _pair(
        {
            "tools__ha": {"control": _KETTLE, "services": {"any": True}},
            "guardrails__max_ha_changes": 0,
        },
        {"guardrails__max_ha_changes": 1},
        _control_status,
    ),
    "guardrails.max_output_changes": _output_changes,
    "guardrails.output_keys": _output_guardrail("output_keys", ["other_*"], ["power"]),
    "guardrails.output_platforms": _output_guardrail(
        "output_platforms", ["binary_sensor"], ["sensor"]
    ),
    "skills": _skills,
    "peers.accept_from": _accept_from,
    "peers.max_depth": _peer_limit("max_depth", 1),
    "peers.max_per_hour": _peer_limit("max_per_hour", 1),
    # GET /self gives the daily budget of the meter for the agent.
    "budget.daily_usd": _pair(
        {"budget__daily_usd": 0.25},
        {"budget__daily_usd": 0.75},
        _facts("budget", "daily_usd"),
    ),
    "concurrency.mode": _queue(mode="single"),
    "concurrency.queue_size": _queue(queue_size=3),
    "concurrency.coalesce": _merge(coalesce=False),
    "concurrency.coalesce_sources": _merge(coalesce_sources=["schedule"]),
    "concurrency.coalesce_max_changes": _merge(coalesce_max_changes=20),
    "machine.notify_critical": _notify_critical,
    "on_failure.mode": _on_failure({"mode": "no_change"}, {"mode": "error"}),
    "on_failure.value": _on_failure(
        {"mode": "fixed", "value": 1}, {"mode": "fixed", "value": 2}
    ),
}


def test_each_shown_field_has_a_probe() -> None:
    assert MACHINE.shown_fields is not None
    assert sorted(PROBES) == sorted(MACHINE.shown_fields)


@pytest.mark.parametrize("path", sorted(PROBES))
async def test_the_machine_path_reads_each_shown_field(env: Env, path: str) -> None:
    first, second = await PROBES[path](env)
    assert first != second, f"the machine path does not read {path}"


@pytest.mark.parametrize(
    "path",
    [
        "scheduling.min_interval_seconds",
        "models.cache_lifetime",
        "tool_results.summaries",
        "instructions",
        "models.chat.reasoning_effort",
        "guardrails.max_model_calls",
        "knowledge",
        "tools.memory",
        # No /a2a yet: the machine cannot send to a peer.
        "peers.send_to",
        # Assist is not designed for machines (the harness refuses it).
        "assist.enabled",
    ],
)
def test_a_field_that_the_machine_does_not_read_is_not_shown(path: str) -> None:
    assert MACHINE.shown_fields is not None
    assert path not in MACHINE.shown_fields


def test_a_machine_definition_loads_with_assist_off() -> None:
    """A stored ``assist.enabled: true`` loads as false for a machine agent,
    so HA makes no conversation entity for it."""
    data = definition(kind=MACHINE.kind, assist__enabled=True)
    loaded = AgentDefinition.from_json(json.dumps(data))
    assert loaded.assist.enabled is False
    assert loaded.to_data()["assist"]["enabled"] is False


async def test_the_machine_harness_refuses_assist(env: Env) -> None:
    agent = await env.h.agent(kind="machine")
    harness = env.router.harnesses.find(agent)
    assert harness is not None
    assist = InvocationRequest(agent.id, "assist", text="hi", conversation_id="c1")
    refusal = harness.refusal(agent, assist)
    assert refusal is not None
    assert refusal[0] == MACHINE_ASSIST_UNSUPPORTED
    assert harness.refusal(agent, _request(agent)) is None
