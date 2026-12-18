"""The settings store and its routes (task-20, design section 7.2).

The API keys never appear in a response, an error, a change event or a log
line. The providers read keys, budgets, price overrides and decision
models from the settings, and a change takes effect without a restart.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import AgentDefinition, AgentService
from hagent_app.agents.definition import ModelRef, Models
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.ha import HAClient, StateCache
from hagent_app.http import ChangeEvent, ChangeEvents, HttpServer
from hagent_app.providers import (
    BudgetExceededError,
    CallSpec,
    DecisionModel,
    DecisionRequest,
    PriceUnknownError,
    ProviderHTTPError,
    ProvidersComponent,
)
from hagent_app.providers.api import catalogue_listing
from hagent_app.providers.decisions import DEFAULT_DECISION_MODELS
from hagent_app.providers.prices import TokenUsage
from hagent_app.settings import SettingsComponent
from hagent_app.storage import Database
from hagent_app.tools.model_access import ModelAccess
from helpers.fake_providers import (
    OPENAI_KEY,
    QUESTIONS,
    VALUES,
    FakeProviders,
    Reply,
    provider_options,
    route,
)

NEW_KEY = "sk-test-settings-SENTINEL-0003-abcd"
APPROVER = "c" * 32


class FakeUpdater:
    """Stands in for genai-prices ``UpdatePrices``. It never fetches."""

    instances: list[FakeUpdater] = []  # noqa: RUF012 - test registry

    def __init__(self) -> None:
        self.running = False
        FakeUpdater.instances.append(self)

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False


@dataclass
class Env:
    settings: SettingsComponent
    providers: ProvidersComponent
    client: TestClient[Any, Any]
    fake: FakeProviders
    events: list[ChangeEvent] = field(default_factory=list)

    async def request(
        self, method: str, path: str, body: Any = None
    ) -> tuple[int, Any]:
        kwargs: dict[str, Any] = {}
        if body is not None:
            kwargs["data"] = body if isinstance(body, str) else json.dumps(body)
        resp = await self.client.request(method, path, **kwargs)
        text = await resp.text()
        return resp.status, json.loads(text) if text else None


async def _start(
    data_dir: Path, options: dict[str, Any], env_vars: dict[str, str]
) -> tuple[Env, Database]:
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
    hub = ChangeEvents()
    settings = SettingsComponent(hub, env=env_vars)
    fake = FakeProviders()
    providers = ProvidersComponent(
        http_client=fake.client(), settings=settings, price_updater=FakeUpdater
    )
    settings.model_known = providers.model_known
    http = HttpServer()
    http.add_routes(settings.routes())
    await settings.start(ctx)
    await providers.start(ctx)
    client: TestClient[Any, Any] = TestClient(TestServer(http.make_app()))
    await client.start_server()
    env = Env(settings, providers, client, fake)
    hub.subscribe(env.events.append)
    return env, db


async def _stop(env: Env, db: Database) -> None:
    await env.client.close()
    await env.providers.stop()
    await env.settings.stop()
    await db.close()


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    started, db = await _start(tmp_path / "a", {}, {})
    try:
        yield started
    finally:
        await _stop(started, db)


def _no_key(text: str) -> None:
    assert NEW_KEY not in text
    assert OPENAI_KEY not in text


async def test_get_shows_keys_only_masked(env: Env) -> None:
    status, body = await env.request("GET", "/api/settings")
    assert status == 200
    # The option key is in use, but the API shows only a hint.
    assert body["keys"]["openai"] == {
        "set": True,
        "hint": "…" + OPENAI_KEY[-4:],
        "source": "options",
        "default_source": "options",
        # A key from the options has no save time.
        "saved_at": None,
    }
    _no_key(json.dumps(body))
    before = datetime.now(UTC)
    status, body = await env.request(
        "PUT", "/api/settings/keys/openai", {"key": NEW_KEY}
    )
    assert status == 200
    saved_at = body["keys"]["openai"].pop("saved_at")
    assert before <= datetime.fromisoformat(saved_at) <= datetime.now(UTC)
    assert body["keys"]["openai"] == {
        "set": True,
        "hint": "…abcd",
        "source": "settings",
        "default_source": "options",
    }
    _no_key(json.dumps(body))
    _no_key(json.dumps([e.to_json() for e in env.events]))
    assert [(e.topic, e.action, e.id) for e in env.events] == [
        ("settings", "updated", "settings")
    ]


async def test_short_key_has_no_hint(env: Env) -> None:
    status, body = await env.request(
        "PUT", "/api/settings/keys/openrouter", {"key": "short-key"}
    )
    assert status == 200
    assert body["keys"]["openrouter"]["hint"] is None
    assert "short-key" not in json.dumps(body)


async def test_invalid_key_errors_hold_no_key(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bad = NEW_KEY + " with space"
    status, body = await env.request("PUT", "/api/settings/keys/openai", {"key": bad})
    assert (status, body["error"]["code"]) == (422, "invalid_key")
    assert NEW_KEY not in json.dumps(body)
    status, body = await env.request(
        "PUT", "/api/settings/keys/openai", {"key": NEW_KEY, "x": 1}
    )
    assert (status, body["error"]["code"]) == (400, "invalid_body")
    assert NEW_KEY not in json.dumps(body)
    status, _ = await env.request("PUT", "/api/settings/keys/other", {"key": NEW_KEY})
    assert status == 404
    _no_key(caplog.text)


async def test_providers_use_the_settings_key_at_once(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    request = DecisionRequest(DecisionModel("openai", "gpt-6-luna"), VALUES, QUESTIONS)
    env.fake.reply(route("openai", "/decisions"), Reply("decision-openai"))
    await env.providers.decisions.decide(request, agent_id="a1")
    assert env.fake.seen[-1].headers["authorization"] == f"Bearer {OPENAI_KEY}"

    await env.request("PUT", "/api/settings/keys/openai", {"key": NEW_KEY})
    env.fake.reply(route("openai", "/decisions"), Reply("decision-openai"))
    await env.providers.decisions.decide(request, agent_id="a1")
    assert env.fake.seen[-1].headers["authorization"] == f"Bearer {NEW_KEY}"

    # An error that echoes the key is redacted, and no log holds the key.
    env.fake.reply(
        route("openai", "/decisions"),
        Reply(status=401, text=f'{{"error": "bad key {NEW_KEY}"}}'),
    )
    with pytest.raises(ProviderHTTPError) as info:
        await env.providers.decisions.decide(request, agent_id="a1")
    _no_key(str(info.value))
    _no_key(caplog.text)

    # A delete returns to the option key.
    status, body = await env.request("DELETE", "/api/settings/keys/openai")
    assert status == 200
    assert body["keys"]["openai"]["source"] == "options"
    env.fake.reply(route("openai", "/decisions"), Reply("decision-openai"))
    await env.providers.decisions.decide(request, agent_id="a1")
    assert env.fake.seen[-1].headers["authorization"] == f"Bearer {OPENAI_KEY}"


async def test_settings_key_wins_over_the_environment(tmp_path: Path) -> None:
    env_key = "sk-env-test-SENTINEL-0004-wxyz"
    env, db = await _start(tmp_path, {}, {"HAGENT_OPENAI_API_KEY": env_key})
    try:
        _, body = await env.request("GET", "/api/settings")
        assert body["keys"]["openai"]["source"] == "environment"
        assert env_key not in json.dumps(body)
        await env.request("PUT", "/api/settings/keys/openai", {"key": NEW_KEY})
        key = env.settings.keys.key("openai")
        assert key is not None
        assert key.reveal() == NEW_KEY
    finally:
        await _stop(env, db)


async def test_key_save_time_survives_a_restart_and_a_delete_clears_it(
    tmp_path: Path,
) -> None:
    """TASK-231.8: ``saved_at`` is the time of the last save of the key."""
    env, db = await _start(tmp_path, {}, {})
    _, body = await env.request("GET", "/api/settings")
    assert body["keys"]["openrouter"]["saved_at"] is None
    _, body = await env.request(
        "PUT", "/api/settings/keys/openrouter", {"key": NEW_KEY}
    )
    saved_at = body["keys"]["openrouter"]["saved_at"]
    assert saved_at is not None
    await _stop(env, db)
    env, db = await _start(tmp_path, {}, {})
    try:
        _, body = await env.request("GET", "/api/settings")
        assert body["keys"]["openrouter"]["saved_at"] == saved_at
        # A new save gives a new time.
        _, body = await env.request(
            "PUT", "/api/settings/keys/openrouter", {"key": NEW_KEY + "2"}
        )
        assert body["keys"]["openrouter"]["saved_at"] > saved_at
        _, body = await env.request("DELETE", "/api/settings/keys/openrouter")
        assert body["keys"]["openrouter"]["saved_at"] is None
    finally:
        await _stop(env, db)


async def test_environment_key_has_no_save_time(tmp_path: Path) -> None:
    env_key = "sk-env-test-SENTINEL-0006-wxyz"
    env, db = await _start(tmp_path, {}, {"HAGENT_OPENAI_API_KEY": env_key})
    try:
        _, body = await env.request("GET", "/api/settings")
        assert body["keys"]["openai"]["source"] == "environment"
        assert body["keys"]["openai"]["saved_at"] is None
    finally:
        await _stop(env, db)


async def test_settings_survive_a_restart(tmp_path: Path) -> None:
    env, db = await _start(tmp_path, {}, {})
    await env.request("PUT", "/api/settings/keys/openrouter", {"key": NEW_KEY})
    await env.request("PATCH", "/api/settings", {"code.daily_budget_usd": 7})
    await _stop(env, db)
    env, db = await _start(tmp_path, {}, {})
    try:
        _, body = await env.request("GET", "/api/settings")
        assert body["keys"]["openrouter"]["source"] == "settings"
        assert body["settings"]["code.daily_budget_usd"] == 7
        assert env.providers.meter.harness_budget_usd("code") == Decimal(7)
    finally:
        await _stop(env, db)


async def test_budgets_follow_the_settings(env: Env) -> None:
    meter = env.providers.meter
    assert meter.harness_budget_usd("code") == Decimal("5.0")
    assert await meter.agent_budget_usd("x" * 32) == Decimal("0.5")
    status, body = await env.request(
        "PATCH",
        "/api/settings",
        {"code.daily_budget_usd": 2.5, "machine.agent_daily_budget_usd": 0.25},
    )
    assert status == 200, body
    assert body["settings"]["code.daily_budget_usd"] == 2.5
    assert body["defaults"]["code.daily_budget_usd"] == 5.0
    assert meter.harness_budget_usd("code") == Decimal("2.5")
    assert await meter.agent_budget_usd("x" * 32) == Decimal("0.25")
    # null returns to the option value.
    await env.request("PATCH", "/api/settings", {"code.daily_budget_usd": None})
    assert meter.harness_budget_usd("code") == Decimal("5.0")
    assert await meter.agent_budget_usd("x" * 32) == Decimal("0.25")


async def test_price_overrides_follow_the_settings(env: Env) -> None:
    usage = TokenUsage(input_tokens=1_000_000, output_tokens=0)
    prices = env.providers.meter.prices
    status, _ = await env.request(
        "PATCH",
        "/api/settings",
        {"price_overrides": {"openai:custom-model": {"input": 3, "output": 9}}},
    )
    assert status == 200
    cost = prices.cost("openai", "custom-model", usage)
    assert (cost.usd, cost.source) == (Decimal(3), "override")
    await env.request("PATCH", "/api/settings", {"price_overrides": None})
    with pytest.raises(PriceUnknownError):
        prices.cost("openai", "custom-model", usage)


def _default_lifetime(providers: ProvidersComponent) -> str | None:
    # The default cache lifetime of a code agent. An agent with no row reads
    # as a machine agent, whose harness has no such setting (TASK-255.3).
    assert providers._settings is not None
    return providers._settings.harness("code").default_cache_lifetime()


async def test_cache_lifetime_settings_follow_the_settings(env: Env) -> None:
    providers = env.providers
    assert providers.cache_table.supported("openai", "custom-model") == ()
    status, body = await env.request(
        "PATCH",
        "/api/settings",
        {
            "code.default_cache_lifetime": "12h",
            "cache_lifetime_overrides": {
                "openai:custom-model": {
                    "form": "openai_ttl",
                    "lifetimes": {"30m": 1.25, "12h": 2.5},
                    "default": "30m",
                }
            },
            "price_overrides": {
                "openai:custom-model": {
                    "input": 2,
                    "cache_write_lifetimes": {"12h": 6},
                }
            },
        },
    )
    assert status == 200
    assert body["settings"]["code.default_cache_lifetime"] == "12h"
    assert _default_lifetime(providers) == "12h"
    assert providers.cache_table.supported("openai", "custom-model") == ("30m", "12h")
    use = providers.cache_table.resolve("openai", "custom-model", "12h")
    usage = TokenUsage(input_tokens=1_000_000, cache_write_tokens=1_000_000)
    cost = providers.meter.prices.cost("openai", "custom-model", usage, use)
    assert cost.usd == Decimal(6)
    await env.request(
        "PATCH",
        "/api/settings",
        {"code.default_cache_lifetime": None, "cache_lifetime_overrides": None},
    )
    assert _default_lifetime(providers) is None
    assert providers.cache_table.supported("openai", "custom-model") == ()


async def test_decision_models_extend_the_built_in_list(env: Env) -> None:
    _, body = await env.request("GET", "/api/settings")
    assert len(body["built_in_decision_models"]) == len(DEFAULT_DECISION_MODELS)
    status, _ = await env.request(
        "PATCH",
        "/api/settings",
        {"code.decision_models": [{"provider": "openrouter", "model": "vendor/new-1"}]},
    )
    assert status == 200
    assert env.providers.decision_models[-1] == DecisionModel(
        "openrouter", "vendor/new-1"
    )
    assert len(env.providers.decision_models) == len(DEFAULT_DECISION_MODELS) + 1


@pytest.mark.parametrize("name", ["code.refusal_fallback_model"])
async def test_a_model_setting_refuses_a_model_that_the_app_does_not_know(
    env: Env, name: str
) -> None:
    """TASK-156 review S1: a typing error in a model setting fails at the
    save, not at each turn."""
    status, body = await env.request(
        "PATCH",
        "/api/settings",
        {name: {"provider": "openai", "model": "gpt-6.2-sool"}},
    )
    assert status == 422
    assert body["error"]["code"] == "model_unknown"
    assert body["error"]["details"][0]["loc"] == [name]
    _, view = await env.request("GET", "/api/settings")
    assert view["settings"][name] is None
    status, body = await env.request(
        "PATCH", "/api/settings", {name: {"provider": "openai", "model": "gpt-6.2-sol"}}
    )
    assert status == 200
    assert body["settings"][name] == {"provider": "openai", "model": "gpt-6.2-sol"}
    # A reset names no model.
    status, _ = await env.request("PATCH", "/api/settings", {name: None})
    assert status == 200


async def test_genai_auto_update_toggle(env: Env) -> None:
    # On by default (TASK-156 review S5): the start began one update.
    started = list(FakeUpdater.instances)
    assert [u.running for u in started[-1:]] == [True]
    FakeUpdater.instances.clear()
    await env.request("PATCH", "/api/settings", {"genai_prices_auto_update": False})
    assert FakeUpdater.instances == []
    assert started[-1].running is False
    await env.request("PATCH", "/api/settings", {"genai_prices_auto_update": True})
    assert [u.running for u in FakeUpdater.instances] == [True]


async def test_anthropic_first_party_toggle(env: Env) -> None:
    """TASK-198: the setting changes the routing of new chat models at
    once, without a restart."""
    opus = "anthropic/claude-opus-5.5"

    def routing() -> object:
        model = env.providers.chat_model("openrouter", opus, agent_id=None)
        return (model.settings or {}).get("openrouter_provider")

    assert routing() == {"order": ["anthropic"], "allow_fallbacks": False}
    status, body = await env.request(
        "PATCH", "/api/settings", {"openrouter_anthropic_first_party": False}
    )
    assert status == 200
    assert body["defaults"]["openrouter_anthropic_first_party"] is True
    assert routing() is None
    await env.request(
        "PATCH", "/api/settings", {"openrouter_anthropic_first_party": None}
    )
    assert routing() == {"order": ["anthropic"], "allow_fallbacks": False}


async def test_anthropic_output_limits(env: Env) -> None:
    """TASK-195: the two general settings set the ``max_tokens`` of a
    new direct Anthropic chat model and of its compaction requests."""
    status, _ = await env.request(
        "PUT", "/api/settings/keys/anthropic", {"key": "sk-ant-test-0005-abcd"}
    )
    assert status == 200

    def limits() -> tuple[object, object]:
        model = env.providers.chat_model("anthropic", "claude-opus-5-5", agent_id=None)
        return (
            (model.settings or {}).get("max_tokens"),
            model._compaction_max_output_tokens,
        )

    assert limits() == (32_000, 16_000)
    status, body = await env.request(
        "PATCH",
        "/api/settings",
        {"anthropic_max_output_tokens": 20_000, "compaction_max_output_tokens": 8_000},
    )
    assert status == 200
    assert body["defaults"]["anthropic_max_output_tokens"] == 32_000
    assert body["defaults"]["compaction_max_output_tokens"] == 16_000
    assert limits() == (20_000, 8_000)
    status, _ = await env.request(
        "PATCH", "/api/settings", {"anthropic_max_output_tokens": 100}
    )
    assert status == 422
    await env.request(
        "PATCH",
        "/api/settings",
        {"anthropic_max_output_tokens": None, "compaction_max_output_tokens": None},
    )
    assert limits() == (32_000, 16_000)


async def test_settings_without_ui_come_from_the_options(tmp_path: Path) -> None:
    """TASK-231.4: the UI has no field for these settings. The value of the
    app options applies, with no stored setting."""
    options = {
        "openrouter_anthropic_first_party": False,
        "anthropic_max_output_tokens": 20_000,
        "compaction_max_output_tokens": 8_000,
        "cache_lifetime_overrides": {
            "openai:test-model": {"form": "openai_ttl", "lifetimes": {"12h": 2.5}}
        },
        "anthropic_api_key": "sk-ant-test-0005-abcd",
    }
    env, db = await _start(tmp_path / "options", options, {})
    try:
        _, body = await env.request("GET", "/api/settings")
        for name in (
            "openrouter_anthropic_first_party",
            "anthropic_max_output_tokens",
            "compaction_max_output_tokens",
            "cache_lifetime_overrides",
        ):
            assert body["settings"][name] is None
        relayed = env.providers.chat_model(
            "openrouter", "anthropic/claude-opus-5.5", agent_id=None
        )
        assert (relayed.settings or {}).get("openrouter_provider") is None
        direct = env.providers.chat_model("anthropic", "claude-opus-5-5", agent_id=None)
        assert (direct.settings or {}).get("max_tokens") == 20_000
        assert direct._compaction_max_output_tokens == 8_000
        assert env.providers.cache_table.supported("openai", "test-model") == ("12h",)
    finally:
        await _stop(env, db)


@pytest.mark.parametrize(
    "body",
    [
        {"code.daily_budget_usd": -1},
        {"code.daily_budget_usd": "5"},
        {"code.agent_daily_budget_usd": True},
        {"price_overrides": {"no-colon": {"input": 1}}},
        {"price_overrides": {"openai:m": {"output": 1}}},
        {"code.decision_models": [{"provider": "other", "model": "m"}]},
        {"code.default_cache_lifetime": "2h"},
        {"cache_lifetime_overrides": {"openai:m": {"form": "other"}}},
        {"cache_lifetime_overrides": {"no-colon": {"form": "openai_ttl"}}},
        {
            "cache_lifetime_overrides": {
                "openrouter:openai/m": {"form": "openai_retention"}
            }
        },
        {
            "cache_lifetime_overrides": {
                "openai:m": {"form": "openai_ttl", "lifetimes": {"1h": 2}}
            }
        },
        {
            "price_overrides": {
                "openai:m": {"input": 1, "cache_write_lifetimes": {"2h": 1}}
            }
        },
        # TASK-159: a removed setting is unknown.
        {"approvals": {"approvers": []}},
        {"guard_judge_model": "openai:gpt-5-mini"},
        {"unknown": 1},
        # TASK-223: a bad model key, tier or note, or an empty label.
        {"model_labels": {"gpt-6-luna": {"tier": "light"}}},
        {"model_labels": {"other:m": {"tier": "light"}}},
        {"model_labels": {"openai:m": {"tier": "huge"}}},
        {"model_labels": {"openai:m": {}}},
        {"model_labels": {"openai:m": {"note": " "}}},
        {"model_labels": {"openai:m": {"note": "x" * 201}}},
        {"model_labels": {"openai:m": {"tier": "light", "other": 1}}},
    ],
)
async def test_invalid_settings_are_refused(env: Env, body: dict[str, Any]) -> None:
    status, data = await env.request("PATCH", "/api/settings", body)
    assert (status, data["error"]["code"]) == (422, "settings_invalid"), data
    assert data["error"]["details"]
    _, after = await env.request("GET", "/api/settings")
    assert all(v is None for v in after["settings"].values())


async def test_invalid_json_and_body(env: Env) -> None:
    status, data = await env.request("PATCH", "/api/settings", "{nope")
    assert (status, data["error"]["code"]) == (400, "invalid_json")
    status, data = await env.request("PATCH", "/api/settings", "[]")
    assert (status, data["error"]["code"]) == (400, "invalid_body")


async def test_not_ready_before_start() -> None:
    settings = SettingsComponent()
    http = HttpServer()
    http.add_routes(settings.routes())
    async with TestClient(TestServer(http.make_app())) as client:
        resp = await client.get("/api/settings")
        assert resp.status == 503
        assert (await resp.json())["error"]["code"] == "not_ready"
    await asyncio.sleep(0)


async def test_meter_enforces_the_definition_budget(tmp_path: Path) -> None:
    """budget.daily_usd of the definition wins; None uses the settings default."""
    env, db = await _start(tmp_path, {}, {})
    try:
        service = AgentService(db, ChangeEvents())
        sample = AgentDefinition(
            kind="code",
            name="Budget agent",
            instructions="Test.",
            models=Models(chat=ModelRef(provider="openai", model="gpt-4o-mini")),
        )
        agent = await service.create(sample)
        meter = env.providers.meter
        # No budget in the definition: the settings default applies.
        assert agent.definition.budget.daily_usd is None
        assert await meter.agent_budget_usd(agent.id) == Decimal("0.5")
        await env.request(
            "PATCH", "/api/settings", {"code.agent_daily_budget_usd": 0.3}
        )
        assert await meter.agent_budget_usd(agent.id) == Decimal("0.3")

        # A definition budget wins over the default, from the next call on.
        current = agent.definition
        changed = current.model_copy(
            update={"budget": current.budget.model_copy(update={"daily_usd": 0.01})}
        )
        updated = await service.update(agent.id, changed, agent.version)
        assert await meter.agent_budget_usd(agent.id) == Decimal("0.01")
        state = await meter.budget_state(agent.id)
        assert state.budget_usd == Decimal("0.01")
        # USD 0.15 for one million input tokens is above USD 0.01.
        spec = CallSpec(agent.id, "openai", "chat", "gpt-4o-mini", "openai")
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(spec, TokenUsage(input_tokens=1_000_000)):
                pass
        assert info.value.scope == "agent"

        # A deleted agent uses the default budget again.
        await service.delete(updated.id, "delete")
        assert await meter.agent_budget_usd(agent.id) == Decimal("0.3")
    finally:
        await _stop(env, db)


async def test_model_labels_reach_the_model_list(env: Env) -> None:
    """TASK-223 AC #1: the setting stores a tier and a note for each model,
    and the model list (catalogue route and list_models tools) returns
    them. The job model defaults are suggestions, not stored values."""
    _, body = await env.request("GET", "/api/settings")
    assert body["settings"]["model_labels"] is None
    assert body["defaults"]["model_labels"] == {}
    suggestions = body["model_label_suggestions"]
    assert suggestions["openai:gpt-6-luna"]["tier"] == "light"
    assert suggestions["openrouter:anthropic/claude-opus-5.5"]["tier"] == "heavy"
    access = ModelAccess(catalogue=partial(catalogue_listing, env.providers))

    async def luna() -> dict[str, Any]:
        listing = await access.list_models(
            provider="openai", text="gpt-6-luna", reasoning=None, limit=50
        )
        found: dict[str, Any] = next(
            m for m in listing["models"] if m["model"] == "gpt-6-luna"
        )
        return found

    # A suggestion is no label.
    assert (await luna())["tier"] is None
    assert (await luna())["note"] is None
    labels = {
        "openai:gpt-6-luna": {"tier": "light", "note": "fast and cheap"},
        "openrouter:openai/gpt-6-luna": {"note": "the twin"},
    }
    status, body = await env.request("PATCH", "/api/settings", {"model_labels": labels})
    assert status == 200, body
    stored = body["settings"]["model_labels"]
    assert stored["openai:gpt-6-luna"] == labels["openai:gpt-6-luna"]
    assert stored["openrouter:openai/gpt-6-luna"] == {"tier": None, "note": "the twin"}
    assert env.settings.model_labels() == labels
    got = await luna()
    assert (got["tier"], got["note"]) == ("light", "fast and cheap")
    # A twin does not share the label.
    assert env.providers.model_label("openrouter", "openai/gpt-6-luna") == {
        "tier": None,
        "note": "the twin",
    }
    assert env.providers.model_label("openai", "gpt-6.2-sol") == {
        "tier": None,
        "note": None,
    }
    await env.request("PATCH", "/api/settings", {"model_labels": None})
    assert (await luna())["tier"] is None
