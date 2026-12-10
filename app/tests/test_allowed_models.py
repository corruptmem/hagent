"""The installation list of allowed models (TASK-109)."""

from __future__ import annotations

import contextlib
import copy
import json
import sqlite3
from typing import Any

import pytest
from hagent_app.agents.component import DefinitionChecker
from hagent_app.agents.definition import AgentDefinition, default_definition_data
from hagent_app.providers.allowed_models import (
    DEFAULT_ALLOWED_MODELS,
    ModelNotAllowedError,
    ModelUnknownError,
    definition_errors,
    model_allowed,
)
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.decisions import (
    DEFAULT_DECISION_MODELS,
    DecisionAdapter,
    DecisionModel,
    DecisionRequest,
    YesNoQuestion,
)
from hagent_app.providers.errors import ProviderError
from hagent_app.providers.openrouter_prices import ListFacts
from hagent_app.providers.service import ProvidersComponent
from hagent_app.settings import SettingsComponent
from hagent_app.settings.model import (
    DEFAULT_REFUSAL_FALLBACK_MODEL,
    SettingsPatchError,
    parse_patch,
)
from hagent_app.storage.migrate import default_source
from helpers.code import CODE_DEFINITION


def _definition(**changes: Any) -> AgentDefinition:
    data = copy.deepcopy(CODE_DEFINITION)
    data.update(changes)
    return AgentDefinition.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    ("patterns", "provider", "model", "allowed"),
    [
        (DEFAULT_ALLOWED_MODELS, "openai", "gpt-6", True),
        (("openai/*",), "openai", "gpt-6", True),
        (("openai/*",), "openrouter", "openai/gpt-6", False),
        (("openrouter/anthropic/claude-*",), "openrouter", "anthropic/claude-x", True),
        (("openrouter/anthropic/claude-*",), "openrouter", "openai/gpt-6", False),
        (("openai/gpt-6",), "openai", "gpt-6-mini", False),
        (("openai/gpt-?",), "openai", "gpt-6", True),
        # A pattern can span the provider and the model (TASK-231.5).
        (("*/gpt-6*",), "openrouter", "openai/gpt-6-mini", True),
        (("*claude*",), "openrouter", "anthropic/claude-x", True),
        (("*claude*",), "openai", "gpt-6", False),
        (("openai/gpt-[56]",), "openai", "gpt-6", True),
        # The match is case sensitive.
        (("OpenAI/*",), "openai", "gpt-6", False),
        ((), "openai", "gpt-6", False),
    ],
)
def test_model_allowed(
    patterns: tuple[str, ...], provider: str, model: str, *, allowed: bool
) -> None:
    assert model_allowed(patterns, provider, model) is allowed


def test_the_setting_takes_patterns_with_no_price_limit() -> None:
    patterns = ["openai/*", "openrouter/anthropic/*"]
    patch = parse_patch({"code.allowed_models": patterns})
    assert patch.changes() == {"code.allowed_models": patterns}
    none = parse_patch({"pipeline.allowed_models": None})
    assert none.changes() == {"pipeline.allowed_models": None}


@pytest.mark.parametrize(
    "entry",
    [
        # With no "/", only a "*" at the start can match the provider.
        "gpt-6",
        "gpt-6*",
        "claude-*",
        "openai:gpt-6-*",
        "openai*",
        "openai/ gpt",
        "* claude",
        "",
        {"provider": "openai"},
    ],
)
def test_the_setting_refuses_an_entry_that_is_no_pattern(entry: object) -> None:
    with pytest.raises(SettingsPatchError):
        parse_patch({"code.allowed_models": ["openai/*", entry]})


def test_the_setting_takes_each_entry_that_an_older_version_stored() -> None:
    """Before TASK-231.5 each entry held a provider and a "/". A save of a
    list from before the upgrade must not fail."""
    patterns = [
        "openai/gpt-6",
        "openrouter/anthropic/claude-*",
        "openrouter/vendor/model:free",
        "my-provider_2/[ab]?",
    ]
    patch = parse_patch({"code.allowed_models": patterns})
    assert patch.changes() == {"code.allowed_models": patterns}


@pytest.mark.parametrize(
    "patterns", [["*"], ["*claude*"], ["*/gpt-6*"], ["openai/gpt-[56]", "openrouter/*"]]
)
def test_the_setting_takes_each_wildcard_pattern(patterns: list[str]) -> None:
    patch = parse_patch({"machine.allowed_models": patterns})
    assert patch.changes() == {"machine.allowed_models": patterns}


def test_an_empty_list_becomes_each_model() -> None:
    patch = parse_patch({"code.allowed_models": []})
    assert patch.changes() == {"code.allowed_models": ["*"]}


def test_the_migration_changes_a_stored_empty_list() -> None:
    """TASK-231.5: only an empty list of allowed models changes."""
    (path,) = (
        item
        for item in default_source().iterdir()
        if item.name.endswith("_allowed_models_empty.sql")
    )
    rows = {
        "code.allowed_models": "[]",
        "machine.allowed_models": " [ ] ",
        "pipeline.allowed_models": '["openai/*"]',
        "code.library_skills_default": "[]",
        "code.decision_models": "[]",
    }
    with contextlib.closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.executemany("INSERT INTO app_settings VALUES (?, ?)", rows.items())
        conn.executescript(path.read_text())
        after = dict(conn.execute("SELECT key, value FROM app_settings"))
    assert after == rows | {
        "code.allowed_models": '["*"]',
        "machine.allowed_models": '["*"]',
    }


def test_definition_errors_name_each_model_out_of_the_list() -> None:
    definition = _definition(
        models={
            "chat": {"provider": "openai", "model": "gpt-5-mini"},
            "refusal_fallback": {"provider": "openrouter", "model": "vendor/big"},
            "jobs": {
                "advisor": {"provider": "openrouter", "model": "vendor/small"},
                "smart_search": {"provider": "openai", "model": "gpt-5-nano"},
            },
        },
        # An old allowlist: the definition drops it (TASK-157).
        guardrails={"models": [{"provider": "openrouter", "model": "vendor/other"}]},
    )
    assert definition_errors(DEFAULT_ALLOWED_MODELS, definition) == []
    errors = definition_errors(("openai/*",), definition)
    assert [e["loc"] for e in errors] == [
        ["models", "jobs", "advisor"],
        ["models", "refusal_fallback"],
    ]
    assert all(e["type"] == "model_not_allowed" for e in errors)
    off = _definition(
        models={
            "chat": {"provider": "openai", "model": "gpt-5-mini"},
            "refusal_fallback": "off",
        }
    )
    assert definition_errors(("openai/*",), off) == []


def test_the_definition_check_uses_the_current_list() -> None:
    patterns: list[str] = ["*"]
    check = DefinitionChecker(None, lambda _kind: patterns)
    definition = _definition()
    assert check(definition) == []
    patterns[:] = ["openrouter/*"]
    assert [e["loc"] for e in check(definition)] == [["models", "chat"]]


class _Settings:
    def __init__(self, patterns: tuple[str, ...]) -> None:
        self.patterns = patterns

    def allowed_models(self) -> tuple[str, ...]:
        return self.patterns

    def for_agent(self, _agent_id: str) -> _Settings:
        return self

    def harness(self, _kind: str) -> _Settings:
        return self

    # The harness of each agent, and its extra decision models (none).
    kind = "pipeline"

    def decision_models(self, _base: object = None) -> list[dict[str, str]]:
        return []


def _providers(patterns: tuple[str, ...]) -> ProvidersComponent:
    """A providers component that knows ``vendor/model`` and
    ``vendor/decider`` from the OpenRouter list (TASK-157)."""
    providers = ProvidersComponent(settings=_Settings(patterns))  # type: ignore[arg-type]
    facts = ListFacts(context_length=1000, reasoning=False, first_seen=None)
    providers.catalogue.set_openrouter({"vendor/model": facts, "vendor/decider": facts})
    return providers


def test_the_provider_refuses_a_model_call_of_an_agent_out_of_the_list() -> None:
    providers = _providers(("openai/*",))
    providers.check_allowed("openai", "gpt-5-mini", "agent-1")
    with pytest.raises(ModelNotAllowedError) as caught:
        providers.check_allowed("openrouter", "vendor/model", "agent-1")
    assert "openrouter/vendor/model" in str(caught.value)
    # A call that the app charges to no agent passes.
    providers.check_allowed("openrouter", "vendor/model", None)


def test_the_provider_refuses_a_model_that_it_does_not_know() -> None:
    """TASK-157: the app checks that it knows the model before the list."""
    providers = _providers(("*",))
    providers.check_allowed("openrouter", "vendor/model", "agent-1")
    with pytest.raises(ModelUnknownError) as caught:
        providers.check_allowed("openrouter", "vendor/nothing", "agent-1")
    assert caught.value.code == "model_unknown"
    assert "self.list_models" in str(caught.value)
    with pytest.raises(ModelUnknownError):
        providers.check_allowed("openai", "gpt-no-such-model", "agent-1")
    # A model that is unknown and also out of the list is unknown.
    with pytest.raises(ModelUnknownError):
        _providers(("openai/*",)).check_allowed("openrouter", "x/y", "agent-1")
    # A cache override makes a model known.
    providers.cache_table = CacheTable(
        {"openai:custom-model": {"form": "openai_ttl", "lifetimes": {"30m": 1.25}}},
        catalogue=providers.catalogue,
    )
    providers.check_allowed("openai", "custom-model", "agent-1")


class _NoHTTP:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(name)


@pytest.mark.parametrize(
    ("patterns", "model", "error"),
    [
        (("openai/*",), "vendor/decider", ModelNotAllowedError),
        (("*",), "vendor/unknown", ModelUnknownError),
    ],
)
async def test_a_decision_call_out_of_the_list_never_reaches_the_provider(
    patterns: tuple[str, ...], model: str, error: type[Exception]
) -> None:
    providers = _providers(patterns)
    adapter = DecisionAdapter(_NoHTTP(), _NoHTTP(), providers.check_decision_allowed)  # type: ignore[arg-type]
    request = DecisionRequest(
        model=DecisionModel("openrouter", model),
        values={"a": 1},
        questions=[YesNoQuestion("warm", "Is it warm?")],
    )
    with pytest.raises(error):
        await adapter.decide(request, agent_id="agent-1")


class _StoredSettings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def stored(self, name: str) -> Any:
        return self.values.get(name)


def test_a_narrowed_list_turns_the_default_fallback_off() -> None:
    """The default refusal fallback model is an OpenRouter model. A list
    with only OpenAI models turns it off, so that each turn still starts."""
    component = SettingsComponent()
    code = component.harness("code")
    component._service = _StoredSettings({})  # type: ignore[assignment]
    assert code.allowed_models() == DEFAULT_ALLOWED_MODELS
    assert code.refusal_fallback_model() is not None
    component._service = _StoredSettings({"code.allowed_models": ["openai/*"]})  # type: ignore[assignment]
    assert code.allowed_models() == ("openai/*",)
    assert code.refusal_fallback_model() is None
    # The list of another harness does not narrow this one.
    component._service = _StoredSettings({"pipeline.allowed_models": ["openai/*"]})  # type: ignore[assignment]
    assert code.allowed_models() == DEFAULT_ALLOWED_MODELS
    component._service = _StoredSettings(  # type: ignore[assignment]
        {
            "code.allowed_models": ["openai/*"],
            "code.refusal_fallback_model": {"provider": "openai", "model": "gpt-6"},
        }
    )
    fallback = code.refusal_fallback_model()
    assert fallback is not None
    assert fallback.model == "gpt-6"


def test_the_error_is_a_provider_error() -> None:
    """The turn, rule and decision paths catch ``ProviderError``."""
    assert issubclass(ModelNotAllowedError, ProviderError)


async def test_each_built_in_model_is_known(providers_env: Any) -> None:
    """TASK-157: the default chat model, the built-in decision models, the
    default refusal fallback model and the default judge model are known
    with no OpenRouter list and no override, so a new installation runs."""
    env = await providers_env()
    providers = env.component
    defaults = AgentDefinition.from_json(json.dumps(default_definition_data()))
    chat = defaults.models.chat
    assert providers.model_known(chat.provider, chat.model)
    for model in DEFAULT_DECISION_MODELS:
        assert providers.model_known(model.provider, model.model, decision=True)
    fallback = DEFAULT_REFUSAL_FALLBACK_MODEL
    assert providers.model_known(fallback["provider"], fallback["model"])


async def test_a_near_miss_openrouter_id_is_unknown(providers_env: Any) -> None:
    """TASK-156 review S4: genai-prices prices an OpenRouter ID under its
    vendor by a rule, so a typing error got the vendor price. That price
    does not make the model known."""
    env = await providers_env()
    providers = env.component
    assert providers.model_known("openrouter", "anthropic/claude-opus-5.5")
    assert not providers.model_known("openrouter", "anthropic/claude-opus-5.5-typo")
    with pytest.raises(ModelUnknownError):
        providers.check_allowed(
            "openrouter", "anthropic/claude-opus-5.5-typo", "agent-1"
        )
    # A dated snapshot of an OpenAI model still prices through its own rule.
    assert providers.model_known("openai", "gpt-6.2-sol-2027-01-01")
    # The OpenAI typing errors stay unknown.
    for model in ("gpt-6.2-sool", "gpt-6-lunaa", "gpt-7"):
        assert not providers.model_known("openai", model)


def test_a_save_refuses_a_model_that_the_app_does_not_know() -> None:
    """TASK-156 review S2: the definition check refuses an unknown chat,
    summary, job or refusal fallback model with model_unknown."""
    known = {("openai", "gpt-6-luna")}
    check = DefinitionChecker(None, None, lambda p, m: (p, m) in known)
    definition = _definition()
    chat = definition.models.chat
    known.add((chat.provider, chat.model))
    assert check(definition) == []
    known.clear()
    errors = check(definition)
    assert [e["type"] for e in errors] == ["model_unknown"]
    assert errors[0]["loc"] == ["models", "chat"]
    assert "self.list_models" in errors[0]["msg"]
    bad = _definition(
        models={
            **CODE_DEFINITION["models"],
            "jobs": {"advisor": {"provider": "openai", "model": "gpt-6.2-sool"}},
            "refusal_fallback": {"provider": "openrouter", "model": "x/y"},
        }
    )
    known.add((bad.models.chat.provider, bad.models.chat.model))
    assert [e["loc"] for e in check(bad)] == [
        ["models", "jobs", "advisor"],
        ["models", "refusal_fallback"],
    ]
