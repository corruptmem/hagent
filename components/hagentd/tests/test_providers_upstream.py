"""The body fields that the app adds to an OpenRouter call (TASK-197, TASK-198)."""

from __future__ import annotations

from hagent_app.providers.config import ProvidersConfig
from hagent_app.providers.service import openrouter_pins


def test_only_an_anthropic_model_has_a_fixed_upstream() -> None:
    on, off = ProvidersConfig(), ProvidersConfig(openrouter_anthropic_first_party=False)
    opus, gpt = "anthropic/claude-opus-5.5", "openai/gpt-5.2"
    assert openrouter_pins("openrouter", "a1", opus, on) == {
        "session_id": f"hagent-a1-{opus}",
        "provider": {"order": ["anthropic"], "allow_fallbacks": False},
    }
    assert openrouter_pins("openrouter", "a1", opus, off) == {
        "session_id": f"hagent-a1-{opus}"
    }
    assert openrouter_pins("openrouter", "a1", gpt, on) == {
        "session_id": f"hagent-a1-{gpt}"
    }
    assert openrouter_pins("anthropic", "a1", opus, on) == {}
