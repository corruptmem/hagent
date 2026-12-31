"""Model families by model ID (TASK-156).

A pattern rule on the model ID tells a chat model from a model of another
use, and finds the twin of a model. The rules need no model list, so a new
model of a known family needs no code change.
"""

from __future__ import annotations

import re

# The OpenAI chat families: GPT models, the o-series reasoning models and
# the ChatGPT aliases.
_CHAT_FAMILY = re.compile(r"(gpt-|o[0-9]|chatgpt-)")
# A model ID that names another use than chat.
NOT_CHAT = re.compile(
    r"embed|tts|whisper|dall-e|image|moderation|realtime|audio|"
    r"transcribe|speech|computer-use|instruct|davinci|babbage|sora|rerank"
)


def chat_capable(model: str) -> bool:
    """True when the OpenAI model ID names a chat model."""
    return bool(_CHAT_FAMILY.match(model)) and not NOT_CHAT.search(model)


def openrouter_id(provider: str, model: str) -> str | None:
    """The ID of the same model in the OpenRouter list, or ``None``. Anthropic writes
    ``claude-opus-4-5``, and OpenRouter ``anthropic/claude-opus-4.5``."""
    if provider == "openrouter":
        return model
    if provider == "openai":
        return f"openai/{model}"
    if provider != "anthropic":
        return None
    name = re.sub(r"-(latest|[0-9]{8})$", "", model)
    name = re.sub(r"(?<![0-9])([0-9]{1,2})-([0-9]{1,2})(?![0-9])", r"\1.\2", name)
    return f"anthropic/{name.removesuffix('.0')}"


def twin(provider: str, model: str) -> tuple[str, str] | None:
    """The same OpenAI model through the other provider, or ``None``:
    ``openai:<model>`` and ``openrouter:openai/<model>``."""
    if provider == "openai":
        return "openrouter", f"openai/{model}"
    if provider == "openrouter" and model.startswith("openai/"):
        return "openai", model.removeprefix("openai/")
    return None
