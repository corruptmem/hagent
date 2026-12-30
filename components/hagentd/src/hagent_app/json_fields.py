"""The closed lists for the body of a model call.

The provider reads each field that the relay sends, and it adds new ones at any
time. So the check is closed: a field, a tool type or a content type that this
module does not know is refused, and the refusal names it. The rules:

- **Fields**: ``FIELDS`` has the top-level fields of each form (a provider and an
  API family). ``_ONLY`` has the harmless values of the fields that can change the
  price, delay the work or use data that the provider holds.
- **Tools**: a tool that the *program* runs passes. A tool that the *provider* runs
  does not: the provider can then connect to a host that the request names, and
  many of these tools have a fee of their own.
  The operator can permit three kinds for one agent (``providers/provider_tools.py``).
- **Media**: only data inside the request. The provider loads media by URL from
  any host. A file ID names data of the account of the app, so also data of
  another agent.

The arguments of a tool call, a JSON schema and the past work of a provider tool
(``_HISTORY``) are data: nothing runs or loads them.

Sources (read 2026-12-30): the request types of ``openai`` 3.66.0 and ``anthropic``
2.18.0, the API references of OpenAI, Anthropic and OpenRouter, the page "Pricing"
of Anthropic, and the requests of the default agent, Codex CLI 0.180.0, Claude Code
2.1.358 and pi 1.12.0.

The JSON worker imports this module, so it uses only the standard library.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Literal

from hagent_app import json_text
from hagent_app.json_media import Family

# What a request asks for that the relay refuses:
# - ``field``: a field or a value that is not in the lists.
# - ``tool``: a tool that the provider runs. The value is its type.
# - ``mcp``: a remote MCP server. The value is its host, or "" for no plain host.
# - ``url``: media that the provider loads. The value is the host, as for ``mcp``.
type Kind = Literal["field", "tool", "mcp", "url"]
# The kind, the place in the body (``tools[0]``) and the value.
type Finding = tuple[Kind, str, str]
# The value of a set of tools that names no server itself: ``mcp_servers`` has them, and
# each one is a finding of its own.
TOOLSET = "mcp_servers"

MAX_FINDINGS = 32
_MAX_TEXT = 200

_CHAT = frozenset(
    {
        "audio",
        "frequency_penalty",
        "function_call",
        "functions",
        "logit_bias",
        "logprobs",
        "max_completion_tokens",
        "max_tokens",
        "messages",
        "metadata",
        "modalities",
        "model",
        "moderation",
        "n",
        "parallel_tool_calls",
        "prediction",
        "presence_penalty",
        "prompt_cache_key",
        "prompt_cache_options",
        "prompt_cache_retention",
        "reasoning_effort",
        "response_format",
        "safety_identifier",
        "seed",
        "service_tier",
        "stop",
        "store",
        "stream",
        "stream_options",
        "temperature",
        "tool_choice",
        "tools",
        "top_logprobs",
        "top_p",
        "user",
        "verbosity",
        "web_search_options",
    }
)
_RESPONSES = frozenset(
    {
        "background",
        # Codex names its session and its turn here.
        "client_metadata",
        "context_management",
        "conversation",
        "image",
        "include",
        "input",
        "instructions",
        "max_output_tokens",
        "max_tool_calls",
        "metadata",
        "model",
        "moderation",
        "parallel_tool_calls",
        "previous_response_id",
        "prompt",
        "prompt_cache_key",
        "prompt_cache_options",
        "prompt_cache_retention",
        "reasoning",
        "safety_identifier",
        "service_tier",
        "store",
        "stream",
        "stream_options",
        "temperature",
        "text",
        "tool_choice",
        "tools",
        "top_logprobs",
        "top_p",
        "truncation",
        "user",
    }
)
# The relay refuses ``models`` and ``route`` with a text of their own.
_OPENROUTER = frozenset(
    {
        "cache_control",
        "include_reasoning",
        "max_tool_calls",
        "min_p",
        "models",
        "plugins",
        "provider",
        "reasoning",
        "repetition_penalty",
        "route",
        "session_id",
        "structured_outputs",
        "top_a",
        "top_k",
        "transforms",
        "usage",
    }
)
_MESSAGES = frozenset(
    {
        "cache_control",
        "container",
        "context_management",
        "diagnostics",
        "fallbacks",
        "inference_geo",
        "max_tokens",
        "mcp_servers",
        "messages",
        "metadata",
        "model",
        "output_config",
        "output_format",
        "service_tier",
        "speed",
        "stop_sequences",
        "stream",
        "system",
        "temperature",
        "thinking",
        "thread",
        "tool_choice",
        "tools",
        "top_k",
        "top_p",
    }
)
_DECISIONS = frozenset(
    {
        "input",
        "model",
        "prompt_cache_key",
        "prompt_cache_options",
        "questions",
        "safety_identifier",
    }
)
FIELDS: Mapping[str, frozenset[str]] = {
    "openai/openai_chat": _CHAT,
    "openrouter/openai_chat": _CHAT | _OPENROUTER,
    "openai/openai_responses": _RESPONSES,
    "openrouter/openai_responses": _RESPONSES | _OPENROUTER,
    "anthropic/anthropic_messages": _MESSAGES,
    "openai/openai_decisions": _DECISIONS,
}


def _none(value: Any) -> bool:
    """True for a value that asks for nothing."""
    return value is None or value is False or value in ("", [], {})


def _one_of(*names: str) -> Callable[[Any], bool]:
    return lambda value: value is None or (isinstance(value, str) and value in names)


def _count(value: Any) -> bool:
    return value is None or (type(value) is int and value > 0)


_CLEARS = ("clear_tool_uses_", "clear_thinking_")


def _clears(value: Any) -> bool:
    """True for the edits of Anthropic that only remove old tool results or old
    thinking. A compaction is a second model call: the usage of the answer does not
    count it."""
    if _none(value):
        return True
    if not isinstance(value, dict) or value.keys() - {"edits"}:
        return False
    edits = value.get("edits")
    return _none(edits) or (
        isinstance(edits, list)
        and all(
            isinstance(edit, dict)
            and str(edit.get("type")).startswith(
                ("clear_tool_uses_", "clear_thinking_")
            )
            for edit in edits
        )
    )


# The harmless values of a field. The price table has only the standard price of a
# model, so another tier, speed or region has no known price here.
_ONLY: Mapping[str, Callable[[Any], bool]] = {
    # Another price. For OpenAI, the relay replaces ``auto``: it means the tier that
    # the project of the operator has.
    "service_tier": _one_of("auto", "default"),
    "speed": _one_of("standard"),
    "inference_geo": _one_of("global"),
    # The reservation reads these. A value of another type is not in it.
    "max_tokens": _count,
    "max_completion_tokens": _count,
    "max_output_tokens": _count,
    "stream": lambda value: value is None or isinstance(value, bool),
    "stream_options": lambda value: value is None or isinstance(value, dict),
    "audio": _none,
    "modalities": lambda value: _none(value) or value == ["text"],
    "n": _count,
    # Work after the answer, or work that the usage does not count.
    "background": _none,
    "context_management": _clears,
    # Tools of the provider.
    "web_search_options": _none,
    "plugins": _none,
    "container": _none,
    # Data that the provider holds, and other models.
    "conversation": _none,
    "previous_response_id": _none,
    "prompt": _none,
    "thread": _none,
    "fallbacks": _none,
}

# The values for Anthropic that differ. ``max_tokens`` 0 only fills the prompt cache.
_ONLY_ANTHROPIC: Mapping[str, Callable[[Any], bool]] = {
    **_ONLY,
    "service_tier": _one_of("auto", "standard_only"),
    "max_tokens": lambda value: _count(value) or (type(value) is int and value == 0),
}

# The tools that the program runs.
_CHAT_TOOLS = frozenset({"function", "custom"})
_RESPONSES_TOOLS = _CHAT_TOOLS | {
    "apply_patch",
    "computer",
    "computer_use_preview",
    "local_shell",
}
_ANTHROPIC_TOOLS = re.compile(
    r"custom|(?:bash|text_editor|computer|memory)_\d{8}"
    r"|(?:browser|computer)_toolset_\d{8}"
    # Anthropic runs this search. Its documents say that it reads only the tools of the
    # request, in memory, and that it is not metered: a tool that it loads counts as
    # input tokens. So it uses no host and has a known price.
    r"|tool_search_tool_(?:bm25|regex)(?:_\d{8})?"
)
# The other values of ``tool_choice.type``.
_CHOICES = frozenset(
    {"function", "custom", "allowed_tools", "apply_patch", "shell", "local_shell"}
    | {"computer", "computer_use", "computer_use_preview"}
    | {"auto", "any", "tool", "none"}
)

# The types of a part of a message, for each family.
_PARTS: Mapping[Family, frozenset[str]] = {
    "openai_chat": frozenset(
        {"text", "refusal", "image_url", "video_url", "input_audio", "file"}
        | {"thinking", "redacted_thinking"}
    ),
    "openai_responses": frozenset(
        {"input_text", "input_image", "input_file", "output_text", "refusal"}
        | {"summary_text", "reasoning_text", "computer_screenshot", "text"}
        # The text of another agent of Codex (``agent_message``).
        | {"encrypted_content"}
    ),
    "openai_decisions": frozenset(
        {"input_text", "input_image", "output_text", "refusal"}
    ),
    "anthropic_messages": frozenset(
        {"text", "image", "document", "search_result", "tool_use", "tool_result"}
        | {"tool_reference", "browser_state", "tool_addition", "tool_removal"}
        # It can add a tool again (``tool_changes``).
        | {"compaction"}
    ),
}
# The items of the history in ``input``, for the two APIs that have one.
_ITEMS = frozenset(
    {"message", "computer_call_output", "function_call_output", "agent_message"}
    | {"custom_tool_call_output", "tool_search_output", "additional_tools"}
    | {"configuration_update"}
)
# The items and the parts that are only a record: the thinking of the model, a call
# of a tool, a text answer of a tool, the past work of a provider tool, an answer to a
# question of an MCP server that the request names, or the values of a decision call
# (``input_json``).
_HISTORY = frozenset(
    {
        "reasoning",
        "compaction",
        "context_compaction",
        "function_call",
        "custom_tool_call",
    }
    | {"tool_search_call", "computer_call", "local_shell_call", "shell_call"}
    | {"local_shell_call_output", "shell_call_output", "apply_patch_call"}
    | {"apply_patch_call_output", "web_search_call", "file_search_call"}
    | {"code_interpreter_call", "image_generation_call", "program"}
    | {"program_output", "mcp_call", "mcp_list_tools", "mcp_approval_request"}
    | {"mcp_approval_response"}
    | {"thinking", "redacted_thinking", "server_tool_use", "mcp_tool_use"}
    | {"mcp_tool_result", "mcp_tool_listing", "fallback", "input_json"}
    | {"web_search_tool_result", "web_fetch_tool_result", "advisor_tool_result"}
    | {"tool_search_tool_result", "code_execution_tool_result"}
    | {"bash_code_execution_tool_result", "text_editor_code_execution_tool_result"}
)
# The types of a file that a past answer of a tool can hold. The provider reads it as
# new content.
_FILES = frozenset(
    {"document", "image", "file", "image_url", "video_url"}
    | {"input_image", "input_file", "computer_screenshot"}
)
# The fields of a message, an item or a part that hold data of the agent or of an
# answer of the model.
_DATA = frozenset(
    {"tool_calls", "function_call", "arguments", "annotations", "citations"}
    | {"reasoning", "reasoning_details", "reasoning_content", "logprobs"}
    | {"metadata", "phase", "caller", "output_config", "state_changes", "tabs"}
)
# Data that the provider holds: a file, a container, or an earlier audio answer.
_HELD = frozenset({"fileid", "fileids", "containerid", "audio"})
_BASE64 = re.compile(r"[A-Za-z0-9+/_\s-]*+={0,2}\s*+")
# A host that every program reads in the same way: no user, no other port and no
# escape.
_HOST = re.compile(r"https://([A-Za-z0-9.-]{1,253})(?::443)?(?:[/?#].*)?", re.DOTALL)
# The OpenAI models that search the web in each call.
_SEARCHES = re.compile(r"-(?:search|deep-research)(?:[-:]|$)")


# The web search of each form that has a known price and a count in the answer. OpenAI
# has two prices for its older ``web_search_preview``, and OpenRouter does not document
# the names of the providers.
_ROUTED_SEARCH = "openrouter:web_search"
_WEB_SEARCH: Mapping[str, re.Pattern[str]] = {
    "openai/openai_responses": re.compile(r"web_search(?:_\d{4}_\d{2}_\d{2})?"),
    "openrouter/openai_chat": re.compile(_ROUTED_SEARCH),
    "openrouter/openai_responses": re.compile(_ROUTED_SEARCH),
    "anthropic/anthropic_messages": re.compile(r"web_search_\d{8}"),
}
# The most web searches of one call: the relay sets this limit in the request.
MAX_SEARCHES = 10
# The engine that the relay selects when a program leaves the choice to OpenRouter.
_ENGINE = "exa"


# The most results of one search that OpenRouter permits.
_MOST_RESULTS = 25


def _results(value: Any) -> bool:
    return value is None or (type(value) is int and 1 <= value <= _MOST_RESULTS)


def _each(_value: Any) -> bool:
    return True


# The options of the web search of OpenRouter with a known highest price
# (``prices.MOST_SEARCH_USD``). These engines stop at ``max_uses``. Not here: the engine
# ``native`` (the search of the model provider, which can ignore ``max_uses``), its
# options ``x_search`` and ``allow_uncapped_native``, and Firecrawl (a price for each
# result). ``auto`` can select each of them, also by the settings of the OpenRouter
# account, so the relay replaces it.
_SEARCH_OPTIONS: Mapping[str, Callable[[Any], bool]] = {
    "engine": _one_of("auto", "exa", "parallel", "perplexity"),
    "mode": _one_of(
        *("instant", "fast", "auto", "deep-lite", "deep", "deep-reasoning"),
        *("turbo", "basic", "advanced"),
    ),
    "max_results": _results,
    "max_uses": _each,
    "max_total_results": _each,
    "search_context_size": _each,
    "max_characters": _each,
    "user_location": _each,
    "allowed_domains": _each,
    "excluded_domains": _each,
    "include_domains": _each,
    "exclude_domains": _each,
}


def form_of(family: Family, model: str | None) -> str:
    """The key of ``FIELDS`` for a request (``ModelRelay._target``)."""
    if family == "anthropic_messages":
        return "anthropic/anthropic_messages"
    routed = (model or "").startswith("openrouter/") and family != "openai_decisions"
    return f"{'openrouter' if routed else 'openai'}/{family}"


def searches_web(model: str) -> bool:
    """True for a model that searches the web in each call. ``model`` can have a
    provider in front."""
    name = model.lower().removeprefix("openrouter/")
    vendor, _, last = name.rpartition("/")
    searches = vendor in {"", "openai"} and _SEARCHES.search(last) is not None
    return searches or ":online" in name or vendor == "perplexity"


SEARCHES_TEXT = (
    "the model provider searches the web in each call of this model, and hagent does"
    " not permit it. Use another model"
)


def is_web_search(form: str, kind: Any) -> bool:
    """True for a tool type that the operator can permit as ``web_search``."""
    pattern = _WEB_SEARCH.get(form)
    return (
        pattern is not None
        and isinstance(kind, str)
        and pattern.fullmatch(kind) is not None
    )


def _at_most(value: Any, most: int) -> int:
    return min(value, most) if type(value) is int and value >= 0 else most


def _search_tool(body: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The type and the object of the web search of a request. A second one is a
    finding (``_Check._tools``)."""
    tools = body.get("tools")
    for tool in tools if isinstance(tools, list) else []:
        kind = tool.get("type") if isinstance(tool, dict) else None
        if isinstance(kind, str) and any(
            is_web_search(form, kind) for form in _WEB_SEARCH
        ):
            return kind, tool
    return None


def _options(tool: Mapping[str, Any]) -> dict[str, Any]:
    options = tool.get("parameters")
    return options if isinstance(options, dict) else {}


def searches(family: Family, body: Mapping[str, Any]) -> int:
    """The most web searches of the request after ``limit_searches``. Without a web
    search, 0."""
    found = _search_tool(body)
    if found is None:
        return 0
    kind, tool = found
    if family == "anthropic_messages":
        return _at_most(tool.get("max_uses"), MAX_SEARCHES)
    most = _at_most(body.get("max_tool_calls"), MAX_SEARCHES)
    if kind == _ROUTED_SEARCH:
        most = _at_most(_options(tool).get("max_uses"), most)
    return most


def limit_searches(family: Family, body: dict[str, Any]) -> None:
    """Set the limit of the searches in a request that has a web search. The field
    ``max_tool_calls`` of OpenAI and OpenRouter counts each tool that the provider
    runs."""
    found = _search_tool(body)
    if found is None:
        return
    kind, tool = found
    most = searches(family, body)
    if family == "anthropic_messages":
        tool["max_uses"] = most
        return
    body["max_tool_calls"] = _at_most(body.get("max_tool_calls"), MAX_SEARCHES)
    if kind == _ROUTED_SEARCH:
        options = _options(tool)
        engine = options.get("engine")
        if engine in (None, "auto"):
            engine = _ENGINE
        tool["parameters"] = {**options, "engine": engine, "max_uses": most}


def _short(value: Any) -> str:
    """A text for a refusal: short, and with no character that breaks a log."""
    if isinstance(value, dict | list):
        return "an object" if isinstance(value, dict) else "a list"
    text = value if isinstance(value, str) else json_text.dumps(value)
    return text[:_MAX_TEXT].encode("ascii", "backslashreplace").decode()


def _host(url: Any) -> str:
    found = _HOST.fullmatch(url) if isinstance(url, str) else None
    return found[1].lower() if found else ""


def _runs_in_program(kind: str, tool: Mapping[str, Any]) -> bool:
    """True for a tool of the Responses API that a field gives to the program. Without
    the field, the provider runs it."""
    if kind == "shell":
        place = tool.get("environment")
        return isinstance(place, dict) and place.get("type") == "local"
    # The documents of OpenAI do not say what its own tool search costs. OpenRouter
    # runs more than one model turn for it.
    return kind == "tool_search" and tool.get("execution") == "client"


class _Check:
    """The findings of one body."""

    def __init__(self, family: Family, form: str) -> None:
        self._family = family
        self._form = form

    def run(self, body: Mapping[str, Any]) -> Iterator[Finding]:
        known = FIELDS[self._form]
        only = _ONLY_ANTHROPIC if self._family == "anthropic_messages" else _ONLY
        for name, value in body.items():
            if name not in known:
                yield "field", _short(name), ""
            elif name == "mcp_servers":
                yield from self._servers(value)
            elif name in only and not only[name](value):
                yield "field", name, _short(value)
        yield from self._model(body.get("model"))
        yield from self._mode(body.get("reasoning"))
        yield from self._tools("tools", body.get("tools"))
        yield from self._choice(body.get("tool_choice"))
        for name in ("system", "instructions", "prediction"):
            yield from self._values(name, body.get(name))
        yield from self._items("messages", body.get("messages"))
        yield from self._items("input", body.get("input"))
        yield from self._values("questions", body.get("questions"))

    @staticmethod
    def _servers(value: Any) -> Iterator[Finding]:
        if not _none(value):
            for server in value if isinstance(value, list) else [value]:
                url = server.get("url") if isinstance(server, dict) else None
                yield "mcp", "mcp_servers", _host(url)

    @staticmethod
    def _model(model: Any) -> Iterator[Finding]:
        if isinstance(model, str) and searches_web(model):
            yield "tool", "model", "web_search"

    @staticmethod
    def _mode(reasoning: Any) -> Iterator[Finding]:
        """The mode ``pro`` runs more than one answer. The documents do not say that
        the output limit holds for all of them."""
        mode = reasoning.get("mode") if isinstance(reasoning, dict) else None
        if mode not in (None, "standard"):
            yield "field", "reasoning.mode", _short(mode)

    # ------------------------------------------------------------- tools

    def _tools(self, where: str, tools: Any) -> Iterator[Finding]:
        if _none(tools):
            return
        if not isinstance(tools, list):
            yield "field", where, _short(tools)
            return
        searches = 0
        for index, tool in enumerate(tools):
            here = f"{where}[{index}]"
            yield from self._tool(here, tool)
            kind = tool.get("type") if isinstance(tool, dict) else None
            searches += is_web_search(self._form, kind)
            if searches > 1 and is_web_search(self._form, kind):
                # The limit of the searches is on one tool.
                yield "field", here, "a second web search"

    def _tool(self, where: str, tool: Any) -> Iterator[Finding]:
        kind = tool.get("type") if isinstance(tool, dict) else None
        if not isinstance(tool, dict) or not isinstance(kind, str | None):
            yield "field", where, _short(tool)
        elif self._family == "anthropic_messages":
            if kind == "mcp_toolset":
                yield "mcp", where, TOOLSET
            elif kind is not None and not _ANTHROPIC_TOOLS.fullmatch(kind):
                yield "tool", where, _short(kind)
        elif kind is None:
            yield "field", f"{where}.type", ""
        elif self._family == "openai_chat":
            if kind not in _CHAT_TOOLS:
                yield from self._hosted(where, tool)
        elif kind == "mcp":
            # The provider finds a connector or a tunnel by its own name.
            held = not (
                _none(tool.get("connector_id")) and _none(tool.get("tunnel_id"))
            )
            yield "mcp", where, "" if held else _host(tool.get("server_url"))
        elif kind == "namespace":
            yield from self._tools(f"{where}.tools", tool.get("tools"))
        elif kind not in _RESPONSES_TOOLS and not _runs_in_program(kind, tool):
            yield from self._hosted(where, tool)

    @staticmethod
    def _hosted(where: str, tool: Mapping[str, Any]) -> Iterator[Finding]:
        """A tool that OpenAI or OpenRouter runs."""
        yield "tool", where, _short(tool["type"])
        if tool["type"] != _ROUTED_SEARCH:
            return
        for name in tool:
            if name not in {"type", "parameters"}:
                yield "field", f"{where}.{_short(name)}", ""
        options = tool.get("parameters")
        if not isinstance(options, dict | None):
            yield "field", f"{where}.parameters", _short(options)
        for name, value in _options(tool).items():
            known = _SEARCH_OPTIONS.get(name)
            if known is None or not known(value):
                shown = "" if known is None else _short(value)
                yield "field", f"{where}.parameters.{_short(name)}", shown

    @staticmethod
    def _choice(choice: Any) -> Iterator[Finding]:
        kind = choice.get("type") if isinstance(choice, dict) else "auto"
        if not isinstance(kind, str):
            yield "field", "tool_choice", _short(choice)
        elif kind not in _CHOICES:
            yield "tool", "tool_choice", _short(kind)

    # ----------------------------------------------------------- content

    def _items(self, where: str, items: Any) -> Iterator[Finding]:
        """The messages, or the items of ``input``."""
        if items is None or isinstance(items, str):
            return
        if not isinstance(items, list):
            yield "field", where, _short(items)
            return
        for index, item in enumerate(items):
            here = f"{where}[{index}]"
            if not isinstance(item, dict):
                yield "field", here, _short(item)
                continue
            if where == "input":
                kind = item.get("type", "message")
                if isinstance(kind, str) and kind in _HISTORY:
                    yield from self._record(here, item)
                    continue
                if not isinstance(kind, str) or kind not in _ITEMS:
                    yield "field", f"{here}.type", _short(kind)
                    continue
            yield from self._object(here, item)

    def _parts(self, where: str, parts: list[Any]) -> Iterator[Finding]:
        """The parts of a message or of the answer of a tool."""
        for index, part in enumerate(parts):
            here = f"{where}[{index}]"
            if isinstance(part, str):
                continue
            kind = part.get("type") if isinstance(part, dict) else None
            if not isinstance(part, dict) or not isinstance(kind, str):
                yield "field", here, _short(part)
            elif kind in _PARTS[self._family]:
                yield from self._object(here, part)
            elif kind in _HISTORY:
                yield from self._record(here, part)
            else:
                yield "field", f"{here}.type", _short(kind)

    def _record(self, where: str, value: Any) -> Iterator[Finding]:
        """A record of past work. Only a file in it has rules: a URL of the record
        itself says where the answer came from."""
        if isinstance(value, list):
            for index, item in enumerate(value):
                yield from self._record(f"{where}[{index}]", item)
        elif isinstance(value, dict):
            kind = value.get("type")
            if isinstance(kind, str) and kind in _FILES:
                yield from self._object(where, value)
                return
            for name, inner in value.items():
                # ``input`` is the input of a tool call.
                if name not in _DATA and name != "input":
                    yield from self._record(f"{where}.{_short(name)}", inner)

    def _object(  # noqa: PLR0912 - one branch for each kind of field
        self, where: str, value: Mapping[str, Any]
    ) -> Iterator[Finding]:
        """The fields of a message, an item, a part or an object in them. A field
        that no list names can also hold a URL or a tool, so each one counts."""
        call = value.get("type") == "tool_use"
        for name, inner in value.items():
            if name in _DATA or (call and name == "input"):
                continue
            here = f"{where}.{_short(name)}"
            # Some routers also read the names in camel case.
            plain = name.lower().replace("_", "")
            if name in {"content", "output"} and isinstance(inner, list):
                yield from self._parts(here, inner)
            elif name == "tools":
                yield from self._tools(here, inner)
            elif name == "tool" and isinstance(inner, dict):
                yield from self._tool_change(here, inner)
            elif plain.endswith("url"):
                yield from self._url(here, inner)
            elif plain in {"data", "filedata"}:
                if not _inline(inner):
                    yield "url", here, _host(inner)
            elif name == "input_audio":
                yield from self._audio(here, inner)
            elif name == "source" and isinstance(inner, dict):
                yield from self._source(here, inner)
            elif plain in _HELD or name == "prompt_cache_breakpoint":
                # The breakpoint can name a cache lifetime of its own, and the
                # reservation reads only the one of the request.
                ttl = inner.get("ttl") if isinstance(inner, dict) else None
                if plain in _HELD and not _none(inner):
                    yield "field", here, ""
                elif ttl not in (None, "30m"):
                    yield "field", f"{here}.ttl", _short(ttl)
            else:
                yield from self._values(here, inner)

    def _tool_change(self, where: str, tool: Mapping[str, Any]) -> Iterator[Finding]:
        """The tool that a message of Anthropic adds or removes."""
        if "definition" in tool:
            yield from self._tool(f"{where}.definition", tool["definition"])
        elif tool.get("type") != "tool_reference":
            yield "mcp", where, ""

    def _values(self, where: str, value: Any) -> Iterator[Finding]:
        if isinstance(value, dict):
            yield from self._object(where, value)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                yield from self._values(f"{where}[{index}]", item)

    def _url(self, where: str, value: Any) -> Iterator[Finding]:
        if isinstance(value, dict):
            yield from self._object(where, value)
        elif not _none(value) and not (
            isinstance(value, str) and value.startswith("data:")
        ):
            yield "url", where, _host(value)

    def _audio(self, where: str, value: Any) -> Iterator[Finding]:
        """OpenAI has another price for audio, and the price table does not have it.
        OpenRouter sends the cost with the answer."""
        if self._form.startswith("openrouter/"):
            yield from self._values(where, value)
        elif not _none(value):
            yield "field", where, ""

    def _source(self, where: str, value: Mapping[str, Any]) -> Iterator[Finding]:
        """The source of an image or a document of Anthropic."""
        kind = value.get("type")
        if kind == "url":
            yield "url", f"{where}.url", _host(value.get("url"))
        elif kind in ("base64", "text", "content"):
            # The data of the type ``text`` is the text of a document.
            yield from self._object(
                where, {k: v for k, v in value.items() if k != "data" or kind != "text"}
            )
        else:
            yield "field", f"{where}.type", _short(kind)


def _inline(value: Any) -> bool:
    """True for data that is in the request: a data URL or base64."""
    if _none(value):
        return True
    return isinstance(value, str) and (
        value.startswith("data:") or _BASE64.fullmatch(value) is not None
    )


def findings(family: Family, body: Mapping[str, Any]) -> tuple[Finding, ...]:
    """What the relay must refuse in ``body``, each one once."""
    model = body.get("model")
    form = form_of(family, model if isinstance(model, str) else None)
    found: dict[Finding, None] = {}
    hosts: set[str] = set()
    for kind, where, value in _Check(family, form).run(body):
        # The rule for media reads only the host. A long history can have many images.
        if kind == "url" and value in hosts:
            continue
        if kind == "url":
            hosts.add(value)
        found[kind, where[:_MAX_TEXT], value] = None
        if len(found) == MAX_FINDINGS:
            # The rest is not known, so nothing can permit the request.
            return *found, ("field", "...", f"more than {MAX_FINDINGS} refused values")
    return tuple(found)


def text(finding: Finding) -> str:
    """The refusal for the agent."""
    kind, where, value = finding
    match kind:
        case "tool" if where == "model":
            return SEARCHES_TEXT
        case "tool":
            return (
                f"the field {where!r} asks for the tool {value!r}. The model provider"
                " runs this tool, and hagent does not permit it. Remove the tool, or"
                " use a tool that your program runs"
            )
        case "mcp":
            host = f" ({value})" if value not in ("", TOOLSET) else ""
            return (
                f"the field {where!r} names a remote MCP server{host}. The model"
                " provider connects to it, and hagent does not permit it. Connect to"
                " the server from your program"
            )
        case "url":
            host = f" from {value}" if value else ""
            return (
                f"the field {where!r} names media that the model provider loads"
                f"{host}, and hagent does not permit it. Send the media in the"
                " request as base64"
            )
        case _:
            what = f" with the value {value!r}" if value else ""
            return (
                f"the model API of hagent does not pass the field {where!r}{what}."
                " Remove it from the request"
            )
