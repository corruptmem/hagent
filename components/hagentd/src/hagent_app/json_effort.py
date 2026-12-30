"""Bounded facts from the effort controls of a model request.

An effort cap must hold also for a field that a provider adds later. So the check
is closed: on a capped model, the relay refuses each field that is not in
``FIELDS``. A request to a model with no cap does not use these facts.

The rules come from the documents of the providers (read 2026-12-29):

- OpenAI: the references "Create a model response" and "Create chat completion",
  and the guide "Reasoning models".
- Anthropic: "Effort", "Per-message effort", "Message threads" and "Thinking
  configuration".
- OpenRouter: "Reasoning tokens" and "Parameters".

The JSON worker can import only the standard library. It passes plain integers and
short texts to the relay, even for large or malformed values.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from hagent_app import json_fields

# Source: THINKING_TOKENS in components/default-template/agentd/src/agent_cli/models.py.
# Independent releases share the channel contract and cannot import each other.
BUDGET_TOKENS = {"minimal": 1024, "low": 2048, "medium": 10_000, "high": 16_384}
# Each value above the largest cap (including xhigh and max) fails every cap.
OVER = max(BUDGET_TOKENS.values()) + 1
ABSENT = -1
# No field of a provider has a longer name. The name goes into the refusal.
_MAX_NAME = 60

# The effort level, the token budget for thinking, and the first field that can
# change the effort in a way that hagent does not check ("" for none).
type Bound = tuple[int, int, str]
# One for each entry of ``FORMS``.
type Effort = tuple[Bound, ...]

# The fields of ``json_fields.FIELDS`` that can hide an effort, for each form:
# - the provider holds the content (``previous_response_id``, ``thread`` ...);
# - another model has an effort of its own (``fallbacks``);
# - ``verbosity`` is the effort of an Anthropic model on OpenRouter.
_HELD = frozenset({"previous_response_id", "conversation", "prompt"})
_HIDES = {
    "openrouter/openai_chat": frozenset({"verbosity"}),
    "openai/openai_responses": _HELD,
    "openrouter/openai_responses": _HELD,
    "anthropic/anthropic_messages": frozenset({"thread", "fallbacks"}),
}
FIELDS: Mapping[str, frozenset[str]] = {
    form: known - _HIDES.get(form, frozenset())
    for form, known in json_fields.FIELDS.items()
}
# The provider and the API of a request.
FORMS = tuple(FIELDS)
_REASONING = frozenset({"effort", "summary", "generate_summary", "context", "mode"})
_OPENROUTER_REASONING = _REASONING | {"max_tokens", "enabled", "exclude"}
_OUTPUT = frozenset({"effort", "format", "task_budget"})
# An effort change inside a conversation, or the effort of a hosted tool.
_NESTED = frozenset(
    {"configuration_update", "output_config", "effort", "reasoning_effort"}
)
_TOOL = _NESTED | {"complexity"}
# The fields of a tool that hold data of the agent.
_TOOL_DATA = frozenset({"input_schema", "parameters", "schema", "input_examples"})


def _level(value: Any) -> int:
    if value == "none":
        return 0
    return BUDGET_TOKENS.get(value, OVER) if isinstance(value, str) else OVER


def _tokens(value: Any) -> int:
    if type(value) is int and 0 < value < OVER:
        return value
    return OVER


def _tool_control(tools: Any) -> str:
    """The first effort control in the definitions of ``tools``."""
    found = [tools]
    while found:
        value = found.pop()
        if isinstance(value, dict):
            if names := _TOOL & value.keys():
                return min(names)
            found.extend(v for k, v in value.items() if k not in _TOOL_DATA)
        elif isinstance(value, list):
            found.extend(value)
    return ""


def _nested(body: Mapping[str, Any]) -> Iterator[str]:
    """The effort controls below the top level: in an item of the conversation, in a
    question of a decision call or in a tool. Text of the agent and the arguments of
    a tool call do not count."""
    for name in ("input", "messages", "questions"):
        items = body.get(name)
        for item in items if isinstance(items, list) else ():
            if not isinstance(item, dict):
                continue
            if item.get("type") == "configuration_update":
                yield "configuration_update"
            if names := _NESTED & item.keys():
                yield min(names)
            # An answer of OpenRouter has its reasoning here, as a text.
            if isinstance(item.get("reasoning"), dict):
                yield "reasoning"
            yield _tool_control(item.get("tools"))
    yield _tool_control(body.get("tools"))


def _other(value: Any, known: frozenset[str], name: str) -> str:
    """The first key of the object ``value`` that is not in ``known``."""
    if not isinstance(value, dict):
        return ""
    other = next((k for k in value if k not in known), None)
    return "" if other is None else f"{name}.{other}"


def _reasoning(value: Any, *, openrouter: bool) -> Bound:
    if not isinstance(value, dict):
        return OVER, ABSENT, ""
    known = _OPENROUTER_REASONING if openrouter else _REASONING
    other = _other(value, known, "reasoning")
    # The mode ``pro`` does more work at each effort.
    if value.get("mode") not in (None, "standard"):
        other = other or "reasoning.mode"
    limits = [_level(value["effort"])] if "effort" in value else []
    if openrouter and "max_tokens" in value:
        limits.append(_tokens(value["max_tokens"]))
    if openrouter and value.get("enabled") is False:
        limits.append(0)
    return max(limits, default=ABSENT), ABSENT, other


def _thinking(value: Any, level: int) -> int:
    """The token budget of the field ``thinking``."""
    kind = value.get("type") if isinstance(value, dict) else None
    match kind:
        case "disabled":
            return 0
        case "enabled":
            return _tokens(value.get("budget_tokens"))
        case "adaptive" | "between_tools" if level != ABSENT:
            return ABSENT
        case _:
            return OVER


def _messages(body: Mapping[str, Any]) -> Bound:
    output = body.get("output_config")
    if isinstance(output, dict):
        level = _level(output["effort"]) if "effort" in output else ABSENT
    else:
        level = ABSENT if output is None else OVER
    budget = _thinking(body["thinking"], level) if "thinking" in body else ABSENT
    return level, budget, _other(output, _OUTPUT, "output_config")


def _bound(form: str, body: Mapping[str, Any]) -> Bound:
    if form.endswith("/anthropic_messages"):
        return _messages(body)
    openrouter = form.startswith("openrouter/")
    level, budget, other = ABSENT, ABSENT, ""
    if "reasoning" in body and "reasoning" in FIELDS[form]:
        level, budget, other = _reasoning(body["reasoning"], openrouter=openrouter)
    if "reasoning_effort" in body:
        level = max(level, _level(body["reasoning_effort"]))
    # OpenRouter gives ``verbosity`` to an Anthropic model as its effort.
    text = body.get("text")
    if openrouter and isinstance(text, dict) and "verbosity" in text:
        other = other or "text.verbosity"
    return level, budget, other


def effort(body: Mapping[str, Any]) -> Effort:
    """The facts of ``body`` for each entry of ``FORMS``: the app knows the API and
    the provider only after the parse."""
    nested = next(filter(None, _nested(body)), "")
    found = []
    for form, known in FIELDS.items():
        level, budget, other = _bound(form, body)
        field = next((k for k in body if k not in known), "") or other or nested
        found.append((level, budget, field[:_MAX_NAME]))
    return tuple(found)


def refusal(request: Effort, form: str, cap: str, *, reasons: bool) -> str | None:
    """Why ``cap`` does not permit the request, or ``None``. ``reasons`` is false
    for a model with no effort: such a request needs none."""
    level, budget, field = request[FORMS.index(form)]
    if field:
        return f"hagent does not know the effect of the field {field!r} on the effort"
    if max(level, budget) > BUDGET_TOKENS[cap]:
        return "the request asks for more, or for no known effort"
    if reasons and level == ABSENT:
        return "the request names no effort, so the default of the provider applies"
    return None
