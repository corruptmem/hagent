"""Bounded facts from the top-level effort controls of a model request.

The JSON worker can import only the standard library. It passes four integers
to the relay, even for large or malformed values.
"""

from __future__ import annotations

from typing import Any

# Source: THINKING_TOKENS in components/default-template/agentd/src/agentd/models.py.
# Independent releases share the channel contract and cannot import each other.
BUDGET_TOKENS = {"minimal": 1024, "low": 2048, "medium": 10_000, "high": 16_384}
# Each value above the largest cap (including xhigh and max) fails every cap.
OVER = max(BUDGET_TOKENS.values()) + 1
ABSENT = -1

type Effort = tuple[int, int, int, int]


def _level(value: Any) -> int:
    if value == "none":
        return 0
    return BUDGET_TOKENS.get(value, OVER) if isinstance(value, str) else OVER


def _tokens(value: Any) -> int:
    if type(value) is int and 0 < value < OVER:
        return value
    return OVER


def _reasoning(value: Any) -> int:
    if not isinstance(value, dict):
        return OVER
    limits = []
    if "effort" in value:
        limits.append(_level(value["effort"]))
    if "max_tokens" in value:
        limits.append(_tokens(value["max_tokens"]))
    if value.get("enabled") is False:
        limits.append(0)
    return max(limits, default=OVER)


def _thinking(value: Any, output: Any) -> int:
    if not isinstance(value, dict) or not isinstance(output, dict):
        return OVER
    level = _level(output["effort"]) if "effort" in output else ABSENT
    budget = _tokens(value["budget_tokens"]) if "budget_tokens" in value else ABSENT
    match value.get("type"):
        case "disabled":
            return max(0, level, budget)
        case "enabled" if budget != ABSENT:
            return max(level, budget)
        case "adaptive" if level != ABSENT:
            return max(level, budget)
        case _:
            return OVER


def effort(body: dict[str, Any]) -> Effort:
    """Chat Completions, Responses or OpenRouter, and Messages respectively."""
    output = body.get("output_config", {})
    reasoning = body.get("reasoning")
    return (
        _level(body["reasoning_effort"]) if "reasoning_effort" in body else ABSENT,
        _level(reasoning["effort"])
        if isinstance(reasoning, dict) and "effort" in reasoning
        else ABSENT,
        _reasoning(reasoning) if "reasoning" in body else ABSENT,
        _thinking(body["thinking"], output)
        if "thinking" in body
        else _level(output["effort"])
        if isinstance(output, dict) and "effort" in output
        else ABSENT,
    )


def within_cap(request: Effort, cap: str, family: str, provider: str) -> bool:
    """Require a bound in the form the provider reads. Check extra forms too."""
    chat, responses, reasoning, _ = request
    if max(request) > BUDGET_TOKENS[cap]:
        return False
    if family == "anthropic_messages":
        # Without thinking, Messages does not turn on extended thinking.
        return True
    if provider == "openrouter":
        return reasoning != ABSENT or chat != ABSENT
    return (chat if family == "openai_chat" else responses) != ABSENT
