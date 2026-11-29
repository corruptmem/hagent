"""Reasoning effort (design section 16).

A **reasoning effort** tells a reasoning model how much to think before it
answers. More effort gives more reasoning tokens, and the provider bills
them as output tokens. The agent definition names the effort in
provider-neutral values (``ReasoningEffort``). ``None`` sends nothing, so
the provider default applies. This holds for the model factory and so for
the pipeline agents. The conversation turns of a code agent are different:
with the ``thinking`` capability on, ``None`` sends ``medium``
(``code/capabilities.py``, ``thinking_effort``), and the meter records it.

hagent sends the effort as the Pydantic AI ``thinking`` model setting.
Pydantic AI writes it in the form of each provider:

- OpenAI (Responses API): ``reasoning.effort``. A model that has no
  reasoning (for example ``gpt-4.1``) gets no ``reasoning`` field. A level
  that the model does not accept goes out as the nearest level that it
  accepts (for example ``minimal`` as ``low`` on GPT-5.1 to GPT-5.6).
- OpenRouter: ``reasoning: {"effort": ..., "enabled": true}``. Pydantic AI
  sends ``minimal`` as ``low``. hagent sends the field for every model.
  OpenRouter and the routed model decide what to do with it.

The provider-specific settings (``openai_reasoning_effort``,
``openrouter_reasoning``) are not used: Pydantic AI sends
``openai_reasoning_effort`` also to a model without reasoning, and OpenAI
refuses such a request.
"""

from __future__ import annotations

from typing import Any, Literal, get_args

from pydantic_ai.models import Model

ReasoningEffort = Literal["minimal", "low", "medium", "high"]
EFFORTS: tuple[ReasoningEffort, ...] = get_args(ReasoningEffort)


def reasoning_settings(effort: str | None) -> dict[str, Any]:
    """The Pydantic AI model settings that send ``effort`` (empty for ``None``)."""
    return {} if effort is None else {"thinking": effort}


def effort_applies(model: Model) -> bool:
    """True when Pydantic AI sends a ``thinking`` setting to ``model``.

    This mirrors ``Model._thinking_applies`` of Pydantic AI: the model
    profile must support thinking.
    """
    profile = model.profile
    return bool(
        profile.get("supports_thinking", False)
        or profile.get("thinking_always_enabled", False)
    )
