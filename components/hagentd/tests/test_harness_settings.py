"""Settings for each harness (TASK-208.4).

Only the provider settings and the UX settings are general. Each other
setting is a harness setting with the scoped name ``<kind>.<name>``. Each
harness reads only its own. The upgrade copies each old value into each
harness that read it, an old history entry restores the same way, an agent
cannot change a backstop of any harness, and the budget of one harness
never stops an agent of another harness.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.ha import HAClient, StateCache
from hagent_app.harness.descriptor import (
    DESCRIPTORS,
    HarnessDescriptor,
)
from hagent_app.providers import BudgetExceededError, CallSpec, ProvidersComponent
from hagent_app.providers.meter import harness_payer
from hagent_app.providers.prices import TokenUsage
from hagent_app.settings import SettingsComponent
from hagent_app.settings.model import (
    Actor,
    SettingsPatchError,
    parse_patch,
)
from hagent_app.settings.service import SettingsPersonOnlyError
from hagent_app.storage import Database
from helpers.agents import definition
from helpers.fake_providers import FakeProviders, provider_options

MILLION_INPUT = TokenUsage(input_tokens=1_000_000)


@asynccontextmanager
async def _started(data_dir: Path, **options: Any) -> AsyncIterator[SettingsComponent]:
    """A started settings component and providers component on the
    database in ``data_dir``."""
    await asyncio.to_thread(data_dir.mkdir, parents=True, exist_ok=True)
    db = await Database.open(data_dir / "hagent.db")
    config = Config(
        ha_url="ws://unused.invalid/api/websocket",
        ha_token="unused",  # noqa: S106 - not a secret
        data_dir=data_dir,
        options={"providers": provider_options(**options)},
    )
    ha = HAClient(config.ha_url, config.ha_token)  # never started
    ctx = AppContext(config, db, ha, StateCache(ha), "test-installation")
    settings = SettingsComponent()
    providers = ProvidersComponent(
        http_client=FakeProviders().client(), settings=settings
    )
    await settings.start(ctx)
    await providers.start(ctx)
    settings.providers = providers  # type: ignore[attr-defined]
    try:
        yield settings
    finally:
        await providers.stop()
        await settings.stop()
        await db.close()


# ------------------------------------------------------------------ scopes


def test_a_patch_takes_scoped_names_of_the_harness_only() -> None:
    patch = parse_patch(
        {
            "machine.allowed_models": ["openai/*"],
            "low_credit_threshold_usd": 2,
            "machine.daily_budget_usd": None,
        }
    )
    assert patch.changes() == {
        "machine.allowed_models": ["openai/*"],
        "low_credit_threshold_usd": 2.0,
        "machine.daily_budget_usd": None,
    }
    with _other_harness(), pytest.raises(SettingsPatchError) as info:
        parse_patch(
            {
                # This harness has no trace limits.
                f"{OTHER}.trace_limits": {},
                # No harness has this kind. TASK-255.4 removed "code".
                "robot.daily_budget_usd": 1,
                "code.daily_budget_usd": 1,
                # A harness setting needs its kind.
                "allowed_models": [],
                "machine.trace_limits": {"no_such_limit": 1},
            }
        )
    locs = [d["loc"] for d in info.value.details]
    assert [f"{OTHER}.trace_limits"] in locs
    assert ["robot.daily_budget_usd"] in locs
    assert ["code.daily_budget_usd"] in locs
    assert ["allowed_models"] in locs
    assert any(loc[0] == "machine.trace_limits" for loc in locs)


# The kind of a second harness. The app has one built-in harness, but the
# settings and the budgets of two harnesses must stay apart.
OTHER = "other208"


@contextmanager
def _other_harness() -> Iterator[HarnessDescriptor]:
    other = HarnessDescriptor(kind=OTHER, title="Other", settings=("allowed_models",))
    DESCRIPTORS.register(other)
    try:
        yield other
    finally:
        DESCRIPTORS.unregister(other.kind)


async def test_an_agent_cannot_change_a_backstop_of_any_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path) as settings:
        service = settings.service()
        agent = Actor("agent", "a" * 32)
        for name, value in (
            ("machine.daily_budget_usd", 100.0),
            ("machine.allowed_models", ["openai/*"]),
            ("machine.library_skills_default", []),
            ("machine.record_retention", {"chat_days": 100}),
        ):
            with pytest.raises(SettingsPersonOnlyError, match=name):
                await service.update({name: value}, agent)
            assert service.stored(name) is None
        person = Actor("person", "b" * 32)
        await service.update({"machine.daily_budget_usd": 1.0}, person)
        assert service.stored("machine.daily_budget_usd") == 1.0


# --------------------------------------------------------------- migration


# ------------------------------------------------------------------ budgets


def _spec(agent_id: str | None) -> CallSpec:
    return CallSpec(agent_id, "openai", "chat", "gpt-4o-mini", "openai")


async def _agents(settings: SettingsComponent) -> tuple[str, str]:
    """A machine agent and an agent of the second harness."""
    service = settings.service()
    db = service._db

    def run(conn: sqlite3.Connection) -> tuple[str, str]:
        made = [
            store.create_agent(
                conn,
                store.parse_definition(json.dumps(definition(kind=kind, name=kind))),
            )
            for kind in ("machine", OTHER)
        ]
        return made[0].id, made[1].id

    return await db.run(run)


@pytest.fixture
def _second_harness() -> Iterator[None]:
    with _other_harness():
        yield


@pytest.mark.usefixtures("_second_harness")
async def test_a_harness_budget_stops_only_the_agents_of_its_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path, agent_daily_budget_usd=10.0) as settings:
        machine_id, other_id = await _agents(settings)
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]
        meter = providers.meter
        # gpt-4o-mini: USD 0.15 per million input tokens.
        await settings.service().update(
            {"machine.daily_budget_usd": 0.20, f"{OTHER}.daily_budget_usd": 0.20}
        )
        async with meter.call(_spec(machine_id), MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
        # The machine harness budget has 0.05 left: the next machine call
        # does not fit.
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(_spec(machine_id), MILLION_INPUT):
                pass
        assert (info.value.scope, info.value.payer) == (
            "installation",
            harness_payer("machine"),
        )
        [spent] = await meter.spent_budgets(machine_id)
        assert (spent.scope, spent.harness, spent.agent_id) == (
            "installation",
            "machine",
            None,
        )
        assert spent.to_data()["harness"] == "machine"
        # The other agent is not stopped by the machine budget.
        assert await meter.spent_budgets(other_id) == []
        async with meter.call(_spec(other_id), MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
        # It is stopped by its own harness budget.
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(_spec(other_id), MILLION_INPUT):
                pass
        assert info.value.payer == harness_payer(OTHER)
        state = await meter.harness_state(other_id)
        assert state.spent_usd == Decimal("0.15")
        assert state.budget_usd == Decimal("0.2")


@pytest.mark.usefixtures("_second_harness")
async def test_calls_of_no_agent_pay_from_the_budget_of_their_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path) as settings:
        machine_id, other_id = await _agents(settings)
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]
        meter = providers.meter
        await settings.service().update({f"{OTHER}.daily_budget_usd": 0.20})
        spec = replace(_spec(None), harness=OTHER)
        async with meter.call(spec, MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(_spec(other_id), MILLION_INPUT):
                pass
        assert info.value.payer == harness_payer(OTHER)
        assert (await meter.harness_state(machine_id)).spent_usd == 0
