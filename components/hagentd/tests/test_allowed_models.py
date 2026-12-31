"""The installation list of allowed models (TASK-109)."""

from __future__ import annotations

import contextlib
import sqlite3
from typing import Any

import pytest
from hagent_app.providers.allowed_models import (
    DEFAULT_ALLOWED_MODELS,
    ModelNotAllowedError,
    ModelUnknownError,
    model_allowed,
)
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.decisions import (
    DecisionAdapter,
    DecisionModel,
    DecisionRequest,
    YesNoQuestion,
)
from hagent_app.providers.openrouter_prices import ListFacts
from hagent_app.providers.service import ProvidersComponent
from hagent_app.settings.model import (
    SettingsPatchError,
    parse_patch,
)
from hagent_app.storage.migrate import default_source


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
        parse_patch({"machine.allowed_models": ["openai/*", entry]})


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
    kind = "machine"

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
