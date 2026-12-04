"""The installation list of allowed models (TASK-109)."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from hagent_app.agents.component import DefinitionChecker
from hagent_app.agents.definition import AgentDefinition
from hagent_app.providers.allowed_models import (
    DEFAULT_ALLOWED_MODELS,
    ModelNotAllowedError,
    definition_errors,
    model_allowed,
)
from hagent_app.providers.decisions import (
    DecisionAdapter,
    DecisionModel,
    DecisionRequest,
    YesNoQuestion,
)
from hagent_app.providers.errors import ProviderError
from hagent_app.providers.service import ProvidersComponent
from hagent_app.settings import SettingsComponent
from hagent_app.settings.model import parse_patch
from helpers.code import CODE_DEFINITION
from pydantic import ValidationError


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
    patch = parse_patch({"allowed_models": ["openai/*", "openrouter/anthropic/*"]})
    assert patch.changes() == {"allowed_models": ["openai/*", "openrouter/anthropic/*"]}
    assert parse_patch({"allowed_models": None}).changes() == {"allowed_models": None}
    for bad in (["gpt-6"], ["openai/ gpt"], [""], [], [{"provider": "openai"}]):
        with pytest.raises(ValidationError):
            parse_patch({"allowed_models": bad})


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
        guardrails={
            "models": [
                {"provider": "openai", "model": "gpt-5-mini"},
                {"provider": "openrouter", "model": "vendor/other"},
            ]
        },
    )
    assert definition_errors(DEFAULT_ALLOWED_MODELS, definition) == []
    errors = definition_errors(("openai/*",), definition)
    assert [e["loc"] for e in errors] == [
        ["models", "jobs", "advisor"],
        ["models", "refusal_fallback"],
        ["guardrails", "models", 1],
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
    check = DefinitionChecker(None, lambda: patterns)
    definition = _definition()
    assert check(definition) == []
    patterns[:] = ["openrouter/*"]
    assert [e["loc"] for e in check(definition)] == [["models", "chat"]]


class _Settings:
    def __init__(self, patterns: tuple[str, ...]) -> None:
        self.patterns = patterns

    def allowed_models(self) -> tuple[str, ...]:
        return self.patterns


def test_the_provider_refuses_a_model_call_of_an_agent_out_of_the_list() -> None:
    providers = ProvidersComponent(settings=_Settings(("openai/*",)))  # type: ignore[arg-type]
    providers.check_allowed("openai", "gpt-6", "agent-1")
    with pytest.raises(ModelNotAllowedError) as caught:
        providers.check_allowed("openrouter", "vendor/model", "agent-1")
    assert "openrouter/vendor/model" in str(caught.value)
    # A call that the app charges to no agent passes.
    providers.check_allowed("openrouter", "vendor/model", None)


async def test_a_decision_call_out_of_the_list_never_reaches_the_provider() -> None:
    providers = ProvidersComponent(settings=_Settings(("openai/*",)))  # type: ignore[arg-type]

    class _NoHTTP:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(name)

    adapter = DecisionAdapter(_NoHTTP(), _NoHTTP(), providers.check_allowed)  # type: ignore[arg-type]
    request = DecisionRequest(
        model=DecisionModel("openrouter", "vendor/decider"),
        values={"a": 1},
        questions=[YesNoQuestion("warm", "Is it warm?")],
    )
    with pytest.raises(ModelNotAllowedError):
        await adapter.decide(request, agent_id="agent-1")


class _StoredSettings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def stored(self, name: str) -> Any:
        return self.values.get(name)


def test_a_narrowed_list_turns_the_default_fallback_off() -> None:
    """The default refusal fallback model is an OpenRouter model. A list
    with only OpenAI models turns it off, so that each turn still starts."""
    component = SettingsComponent.__new__(SettingsComponent)
    component._service = _StoredSettings({})  # type: ignore[assignment]
    assert component.allowed_models() == DEFAULT_ALLOWED_MODELS
    assert component.refusal_fallback_model() is not None
    component._service = _StoredSettings({"allowed_models": ["openai/*"]})  # type: ignore[assignment]
    assert component.allowed_models() == ("openai/*",)
    assert component.refusal_fallback_model() is None
    component._service = _StoredSettings(  # type: ignore[assignment]
        {
            "allowed_models": ["openai/*"],
            "refusal_fallback_model": {"provider": "openai", "model": "gpt-6"},
        }
    )
    fallback = component.refusal_fallback_model()
    assert fallback is not None
    assert fallback.model == "gpt-6"


def test_the_error_is_a_provider_error() -> None:
    """The turn, rule and decision paths catch ``ProviderError``."""
    assert issubclass(ModelNotAllowedError, ProviderError)
