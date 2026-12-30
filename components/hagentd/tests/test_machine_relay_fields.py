"""TASK-292.1: the closed lists for the body of a model call. The relay passes what
the program does itself, and it refuses the work and the data of the provider."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, get_type_hints

import pytest
from anthropic.types.beta import message_create_params as anthropic_params
from hagent_app.json_fields import FIELDS, MAX_FINDINGS, findings
from hagent_app.json_media import Family
from openai.types import decision_create_params as decision_params
from openai.types.chat import completion_create_params as chat_params
from openai.types.responses import response_create_params as responses_params

# These names are fixtures.
from test_machine_models import (  # noqa: F401
    KEYS,
    Env,
    _chat_reply,
    _json,
    make_env,
    place,
)

type MakeEnv = Callable[..., Awaitable[Env]]

CHAT = "/llm/openai/v1/chat/completions"
RESPONSES = "/llm/openai/v1/responses"
DECISIONS = "/llm/openai/v1/decisions"
MESSAGES = "/llm/anthropic/v1/messages"
# The path, the family and a good request of each surface.
SURFACES: dict[str, tuple[str, Family, dict[str, Any]]] = {
    "openai/openai_chat": (
        CHAT,
        "openai_chat",
        {"model": "openai/gpt-5.2", "messages": [{"role": "user", "content": "Hi"}]},
    ),
    "openrouter/openai_chat": (
        CHAT,
        "openai_chat",
        {
            "model": "openrouter/openai/gpt-5.2",
            "messages": [{"role": "user", "content": "Hi"}],
        },
    ),
    "openai/openai_responses": (
        RESPONSES,
        "openai_responses",
        {"model": "openai/gpt-5.2", "input": "Hi"},
    ),
    "openrouter/openai_responses": (
        RESPONSES,
        "openai_responses",
        {"model": "openrouter/openai/gpt-5.2", "input": "Hi"},
    ),
    "anthropic/anthropic_messages": (
        MESSAGES,
        "anthropic_messages",
        {
            "model": "anthropic/claude-opus-5-5",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "Hi"}],
        },
    ),
    "openai/openai_decisions": (
        DECISIONS,
        "openai_decisions",
        {
            "model": "openai/gpt-6-luna",
            "input": "Hi",
            "questions": [{"type": "predicate", "name": "q", "instructions": "Is it?"}],
        },
    ),
}
OPENAI_CHAT = "openai/openai_chat"
ROUTED_CHAT = "openrouter/openai_chat"
OPENAI_RESPONSES = "openai/openai_responses"
ROUTED_RESPONSES = "openrouter/openai_responses"
ANTHROPIC = "anthropic/anthropic_messages"
OPENAI_DECISIONS = "openai/openai_decisions"


async def _refused(
    make_env: MakeEnv, form: str, extra: dict[str, Any], field: str
) -> str:
    """Send ``extra`` on the surface ``form``. The answer names ``field``, and the
    provider got nothing. Return the text of the refusal."""
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0)
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    path, _, body = SURFACES[form]
    status, raw, headers = await env.call("POST", path, {**body, **extra})
    assert status == 403, raw
    error = json.loads(raw)["error"]
    if form == ANTHROPIC:
        assert error["type"] == "invalid_request_error"
    else:
        assert error["type"] == "permission_error"
        assert error["code"] == "request_not_allowed"
    assert repr(field) in error["message"]
    assert headers["x-should-retry"] == "false"
    assert env.upstream.seen == []
    assert await env.rows() == []
    assert await env.providers.reservations() == 0
    return str(error["message"])


# --------------------------------------------------------------- the lists

_CHAT_FIELDS = """
    audio frequency_penalty function_call functions logit_bias logprobs
    max_completion_tokens max_tokens messages metadata modalities model moderation n
    parallel_tool_calls prediction presence_penalty prompt_cache_key
    prompt_cache_options prompt_cache_retention reasoning_effort response_format
    safety_identifier seed service_tier stop store stream stream_options temperature
    tool_choice tools top_logprobs top_p user verbosity web_search_options
"""
_RESPONSES_FIELDS = """
    background client_metadata context_management conversation image include input
    instructions max_output_tokens max_tool_calls metadata model moderation
    parallel_tool_calls previous_response_id prompt prompt_cache_key
    prompt_cache_options prompt_cache_retention reasoning safety_identifier
    service_tier store stream stream_options temperature text tool_choice tools
    top_logprobs top_p truncation user
"""
_OPENROUTER_FIELDS = """
    cache_control include_reasoning max_tool_calls min_p models plugins provider
    reasoning repetition_penalty route session_id structured_outputs top_a top_k
    transforms usage
"""
_LISTS = {
    OPENAI_CHAT: _CHAT_FIELDS,
    ROUTED_CHAT: _CHAT_FIELDS + _OPENROUTER_FIELDS,
    OPENAI_RESPONSES: _RESPONSES_FIELDS,
    ROUTED_RESPONSES: _RESPONSES_FIELDS + _OPENROUTER_FIELDS,
    ANTHROPIC: """
        cache_control container context_management diagnostics fallbacks
        inference_geo max_tokens mcp_servers messages metadata model output_config
        output_format service_tier speed stop_sequences stream system temperature
        thinking thread tool_choice tools top_k top_p
    """,
    OPENAI_DECISIONS: """
        input model prompt_cache_key prompt_cache_options questions
        safety_identifier
    """,
}


def test_the_list_of_each_surface_is_fixed() -> None:
    """A new field needs a decision: can it load a URL, run a tool, change the price
    or delay the work?"""
    assert {form: set(names.split()) for form, names in _LISTS.items()} == FIELDS


# The fields of the SDK types that no list has.
_LEFT_OUT = {
    OPENAI_CHAT: set[str](),
    OPENAI_RESPONSES: {
        "access_programs",
        "background_options",
        "storage_routing",
    },
    ANTHROPIC: {
        "betas",  # a header
        "billing_policy",
        "compaction",
        "fallback_credit_token",
        "user_profile_id",
        "workspace_id",
    },
    OPENAI_DECISIONS: set[str](),
}


@pytest.mark.parametrize(
    ("form", "params"),
    [
        (OPENAI_CHAT, chat_params.CompletionCreateParamsStreaming),
        (OPENAI_RESPONSES, responses_params.ResponseCreateParamsStreaming),
        (ANTHROPIC, anthropic_params.MessageCreateParamsStreaming),
        (OPENAI_DECISIONS, decision_params.DecisionCreateParams),
    ],
)
def test_each_field_of_the_sdk_has_a_decision(form: str, params: Any) -> None:
    """An update of an SDK that adds a field fails here."""
    assert set(get_type_hints(params)) - FIELDS[form] <= _LEFT_OUT[form]


@pytest.mark.parametrize("form", SURFACES)
async def test_an_unknown_field_is_refused_by_name(
    make_env: MakeEnv,
    place: str,
    form: str,
) -> None:
    text = await _refused(make_env, form, {"new_field": None}, "new_field")
    assert "does not pass the field" in text


@pytest.mark.parametrize("form", SURFACES)
def test_a_good_request_has_no_findings(form: str) -> None:
    _, family, body = SURFACES[form]
    assert findings(family, body) == ()


# --------------------------------------------------------------- the tools

_FUNCTION = {"type": "function", "name": "t", "parameters": {"type": "object"}}


@pytest.mark.parametrize(
    ("form", "extra", "field", "name"),
    [
        (OPENAI_CHAT, {"tools": [{"type": "web_search"}]}, "tools[0]", "web_search"),
        (
            OPENAI_CHAT,
            {"web_search_options": {"search_context_size": "low"}},
            "web_search_options",
            "",
        ),
        (
            ROUTED_CHAT,
            {"tools": [{"type": "openrouter:web_search"}]},
            "tools[0]",
            "openrouter:web_search",
        ),
        (ROUTED_CHAT, {"plugins": [{"id": "web"}]}, "plugins", ""),
        (
            OPENAI_RESPONSES,
            {"tools": [_FUNCTION, {"type": "web_search"}]},
            "tools[1]",
            "web_search",
        ),
        (
            OPENAI_RESPONSES,
            {"tools": [{"type": "code_interpreter", "container": {"type": "auto"}}]},
            "tools[0]",
            "code_interpreter",
        ),
        (
            OPENAI_RESPONSES,
            {"tools": [{"type": "shell", "environment": {"type": "container_auto"}}]},
            "tools[0]",
            "shell",
        ),
        (
            OPENAI_RESPONSES,
            {"tools": [{"type": "later_tool"}]},
            "tools[0]",
            "later_tool",
        ),
        (
            OPENAI_RESPONSES,
            {"tool_choice": {"type": "web_search"}},
            "tool_choice",
            "web_search",
        ),
        (
            OPENAI_RESPONSES,
            {
                "input": [
                    {
                        "type": "additional_tools",
                        "role": "developer",
                        "tools": [
                            {
                                "type": "namespace",
                                "name": "n",
                                "tools": [{"type": "image_generation"}],
                            }
                        ],
                    }
                ]
            },
            "input[0].tools[0].tools[0]",
            "image_generation",
        ),
        (ROUTED_RESPONSES, {"plugins": [{"id": "web"}]}, "plugins", ""),
        (
            ANTHROPIC,
            {"tools": [{"type": "web_fetch_20260318", "name": "web_fetch"}]},
            "tools[0]",
            "web_fetch_20260318",
        ),
        (
            ANTHROPIC,
            {"tools": [{"type": "code_execution_20260521", "name": "c"}]},
            "tools[0]",
            "code_execution_20260521",
        ),
        (
            ANTHROPIC,
            {
                "messages": [
                    {
                        "role": "system",
                        "content": [
                            {
                                "type": "tool_addition",
                                "tool": {
                                    "type": "tool_definition",
                                    "definition": {
                                        "type": "web_search_20260318",
                                        "name": "web_search",
                                    },
                                },
                            }
                        ],
                    }
                ]
            },
            "messages[0].content[0].tool.definition",
            "web_search_20260318",
        ),
        (OPENAI_DECISIONS, {"tools": [{"type": "web_search"}]}, "tools", ""),
        # Without ``execution``, OpenAI runs the search.
        (OPENAI_RESPONSES, {"tools": [{"type": "tool_search"}]}, "tools[0]", ""),
        (
            OPENAI_RESPONSES,
            {"tools": [{"type": "tool_search", "execution": "server"}]},
            "tools[0]",
            "tool_search",
        ),
        (
            ROUTED_RESPONSES,
            {"tools": [{"type": "tool_search"}]},
            "tools[0]",
            "tool_search",
        ),
    ],
)
async def test_a_tool_of_the_provider_is_refused(
    make_env: MakeEnv, form: str, extra: dict[str, Any], field: str, name: str
) -> None:
    text = await _refused(make_env, form, extra, field)
    assert not name or repr(name) in text


@pytest.mark.parametrize(
    ("model", "searches"),
    [
        ("openrouter/openai/gpt-5.2:online", True),
        ("openrouter/perplexity/sonar", True),
        ("openrouter/openai/gpt-4o-search-preview", True),
        ("openai/gpt-5-search-api", True),
        ("o3-deep-research", True),
        ("openai/gpt-5.2", False),
        ("openrouter/deepseek/deepseek-v4:free", False),
        ("openrouter/vendor/code-search", False),
    ],
)
def test_a_model_that_searches_the_web_in_each_call_counts_as_the_tool(
    model: str, *, searches: bool
) -> None:
    found = findings("openai_chat", {"model": model, "messages": []})
    assert found == ((("tool", "model", "web_search"),) if searches else ())


_MCP = {"type": "mcp", "server_label": "x", "server_url": "https://mcp.example/a"}


@pytest.mark.parametrize(
    ("form", "extra", "field", "host"),
    [
        (OPENAI_CHAT, {"mcp_servers": []}, "mcp_servers", ""),
        (OPENAI_RESPONSES, {"tools": [_MCP]}, "tools[0]", "mcp.example"),
        (
            OPENAI_RESPONSES,
            {"tools": [{"type": "mcp", "connector_id": "connector_x"}]},
            "tools[0]",
            "",
        ),
        (ROUTED_RESPONSES, {"tools": [_MCP]}, "tools[0]", "mcp.example"),
        (
            ANTHROPIC,
            {
                "mcp_servers": [
                    {"type": "url", "name": "x", "url": "https://mcp.example/a"}
                ]
            },
            "mcp_servers",
            "mcp.example",
        ),
        (
            ANTHROPIC,
            {"tools": [{"type": "mcp_toolset", "mcp_server_name": "x"}]},
            "tools[0]",
            "",
        ),
    ],
)
async def test_a_remote_mcp_server_is_refused(
    make_env: MakeEnv, form: str, extra: dict[str, Any], field: str, host: str
) -> None:
    text = await _refused(make_env, form, extra, field)
    assert host in text


# --------------------------------------------------------------- the media

_URL = "https://media.example/a.png"


def _message(key: str, *parts: dict[str, Any]) -> dict[str, Any]:
    return {key: [{"role": "user", "content": list(parts)}]}


_ANSWER = {"type": "input_image", "image_url": _URL}


@pytest.mark.parametrize(
    ("form", "extra", "field"),
    [
        (
            OPENAI_CHAT,
            _message("messages", {"type": "image_url", "image_url": {"url": _URL}}),
            "messages[0].content[0].image_url.url",
        ),
        (
            ROUTED_CHAT,
            _message("messages", {"type": "file", "file": {"file_data": _URL}}),
            "messages[0].content[0].file.file_data",
        ),
        (
            ROUTED_CHAT,
            _message("messages", {"type": "video_url", "video_url": {"url": _URL}}),
            "messages[0].content[0].video_url.url",
        ),
        (
            OPENAI_RESPONSES,
            _message("input", {"type": "input_image", "image_url": _URL}),
            "input[0].content[0].image_url",
        ),
        (
            OPENAI_RESPONSES,
            _message("input", {"type": "input_file", "file_url": _URL}),
            "input[0].content[0].file_url",
        ),
        (
            OPENAI_RESPONSES,
            {
                "input": [
                    {
                        "type": "function_call_output",
                        "call_id": "c",
                        "output": [_ANSWER],
                    }
                ]
            },
            "input[0].output[0].image_url",
        ),
        (
            ROUTED_RESPONSES,
            _message("input", {"type": "input_image", "image_url": _URL}),
            "input[0].content[0].image_url",
        ),
        (
            ANTHROPIC,
            _message(
                "messages", {"type": "image", "source": {"type": "url", "url": _URL}}
            ),
            "messages[0].content[0].source.url",
        ),
        (
            ANTHROPIC,
            _message(
                "messages",
                {
                    "type": "tool_result",
                    "tool_use_id": "t",
                    "content": [
                        {"type": "document", "source": {"type": "url", "url": _URL}}
                    ],
                },
            ),
            "messages[0].content[0].content[0].source.url",
        ),
        (
            OPENAI_DECISIONS,
            _message("input", {"type": "input_image", "image_url": _URL}),
            "input[0].content[0].image_url",
        ),
        (
            OPENAI_DECISIONS,
            {"questions": [{"type": "predicate", "instructions": [_ANSWER]}]},
            "questions[0].instructions[0].image_url",
        ),
    ],
)
async def test_media_by_url_is_refused(
    make_env: MakeEnv, form: str, extra: dict[str, Any], field: str
) -> None:
    text = await _refused(make_env, form, extra, field)
    assert "from media.example" in text
    assert "base64" in text


# ------------------------------------------------- the price and the delay


@pytest.mark.parametrize(
    ("form", "extra", "field"),
    [
        (OPENAI_CHAT, {"service_tier": "priority"}, "service_tier"),
        (OPENAI_CHAT, {"service_tier": "flex"}, "service_tier"),
        (OPENAI_CHAT, {"modalities": ["text", "audio"]}, "modalities"),
        (OPENAI_CHAT, {"audio": {"voice": "alloy", "format": "wav"}}, "audio"),
        (
            OPENAI_CHAT,
            _message(
                "messages",
                {
                    "type": "input_audio",
                    "input_audio": {"data": "AAAA", "format": "wav"},
                },
            ),
            "messages[0].content[0].input_audio",
        ),
        (ROUTED_CHAT, {"service_tier": "priority"}, "service_tier"),
        (OPENAI_RESPONSES, {"background": True}, "background"),
        (OPENAI_RESPONSES, {"service_tier": "priority"}, "service_tier"),
        (OPENAI_RESPONSES, {"reasoning": {"mode": "pro"}}, "reasoning.mode"),
        (
            OPENAI_RESPONSES,
            {"context_management": [{"type": "compaction"}]},
            "context_management",
        ),
        (
            OPENAI_RESPONSES,
            {"input": [{"type": "compaction_trigger"}]},
            "input[0].type",
        ),
        (
            OPENAI_RESPONSES,
            _message(
                "input",
                {
                    "type": "input_text",
                    "text": "x",
                    "prompt_cache_breakpoint": {"mode": "explicit", "ttl": "12h"},
                },
            ),
            "input[0].content[0].prompt_cache_breakpoint.ttl",
        ),
        (ANTHROPIC, {"service_tier": "priority"}, "service_tier"),
        (OPENAI_CHAT, {"service_tier": "scale"}, "service_tier"),
        (OPENAI_CHAT, {"service_tier": "fast"}, "service_tier"),
        (OPENAI_RESPONSES, {"service_tier": "ultrafast"}, "service_tier"),
        (OPENAI_RESPONSES, {"service_tier": "standard_only"}, "service_tier"),
        (ANTHROPIC, {"speed": "fast"}, "speed"),
        (ANTHROPIC, {"inference_geo": "us"}, "inference_geo"),
        (
            ANTHROPIC,
            {"context_management": {"edits": [{"type": "compact_20260112"}]}},
            "context_management",
        ),
        (ANTHROPIC, {"fallbacks": [{"model": "claude-opus-5"}]}, "fallbacks"),
    ],
)
async def test_a_field_that_changes_the_price_or_delays_the_work_is_refused(
    make_env: MakeEnv, form: str, extra: dict[str, Any], field: str
) -> None:
    await _refused(make_env, form, extra, field)


@pytest.mark.parametrize(
    ("form", "extra", "field"),
    [
        (OPENAI_RESPONSES, {"previous_response_id": "resp_1"}, "previous_response_id"),
        (OPENAI_RESPONSES, {"conversation": "conv_1"}, "conversation"),
        (OPENAI_RESPONSES, {"prompt": {"id": "pmpt_1"}}, "prompt"),
        (
            OPENAI_RESPONSES,
            {"input": [{"type": "item_reference", "id": "msg_1"}]},
            "input[0].type",
        ),
        (
            OPENAI_RESPONSES,
            _message("input", {"type": "input_file", "file_id": "file_1"}),
            "input[0].content[0].file_id",
        ),
        (
            ANTHROPIC,
            _message(
                "messages",
                {"type": "image", "source": {"type": "file", "file_id": "file_1"}},
            ),
            "messages[0].content[0].source.type",
        ),
        (ANTHROPIC, {"thread": {"type": "create"}}, "thread"),
        (ANTHROPIC, {"container": "container_1"}, "container"),
    ],
)
async def test_data_that_the_provider_holds_is_refused(
    make_env: MakeEnv, form: str, extra: dict[str, Any], field: str
) -> None:
    """The account of the app is the same for each agent."""
    await _refused(make_env, form, extra, field)


# ------------------------------------------------------- what still passes

_PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/"
_LINK = {"image_url": _URL, "type": "web_search", "file_id": "f", "url": _URL}


@pytest.mark.parametrize(
    ("form", "extra"),
    [
        # A field that asks for nothing.
        (
            OPENAI_RESPONSES,
            {
                "background": False,
                "previous_response_id": None,
                "service_tier": "default",
                "tools": [],
                "tool_choice": "auto",
            },
        ),
        (OPENAI_CHAT, {"n": 1, "service_tier": "default", "modalities": ["text"]}),
        (ANTHROPIC, {"speed": "standard", "inference_geo": "global"}),
        (ANTHROPIC, {"mcp_servers": [], "service_tier": "standard_only"}),
        # Media in the request.
        (
            OPENAI_CHAT,
            _message(
                "messages",
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{_PIXEL}"},
                },
                {"type": "file", "file": {"filename": "a.pdf", "file_data": _PIXEL}},
            ),
        ),
        (
            OPENAI_RESPONSES,
            _message(
                "input",
                {
                    "type": "input_image",
                    "detail": "auto",
                    "image_url": f"data:image/png;base64,{_PIXEL}",
                },
                {
                    "type": "input_file",
                    "filename": "a.pdf",
                    "file_data": f"data:application/pdf;base64,{_PIXEL}",
                },
            ),
        ),
        (
            ROUTED_CHAT,
            _message(
                "messages",
                {
                    "type": "input_audio",
                    "input_audio": {"data": "AAAA", "format": "wav"},
                },
            ),
        ),
        (
            ANTHROPIC,
            _message(
                "messages",
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": _PIXEL,
                    },
                },
                {
                    "type": "document",
                    "source": {
                        "type": "text",
                        "media_type": "text/plain",
                        "data": f"See {_URL}.",
                    },
                },
            ),
        ),
        # A URL in a text, in the arguments of a call or in a schema is data.
        (
            OPENAI_CHAT,
            {
                "messages": [
                    {"role": "user", "content": _URL},
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c",
                                "type": "function",
                                "function": {"name": "t", "arguments": "{}"},
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": "c", "content": _URL},
                ],
                "tools": [
                    {
                        "type": "function",
                        "function": {"name": "t", "parameters": {"properties": _LINK}},
                    }
                ],
            },
        ),
        (
            ANTHROPIC,
            {
                "messages": [
                    {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "id": "t", "name": "t", "input": _LINK}
                        ],
                    }
                ],
                "tools": [{"name": "t", "input_schema": {"properties": _LINK}}],
            },
        ),
        # The past work of a provider tool runs nothing.
        (
            OPENAI_RESPONSES,
            {
                "input": [
                    {
                        "type": "web_search_call",
                        "id": "ws_1",
                        "status": "completed",
                        "action": {"type": "open_page", "url": _URL},
                    }
                ]
            },
        ),
        # The tools of a coding program.
        (
            OPENAI_RESPONSES,
            {
                "tools": [
                    {"type": "custom", "name": "p", "format": {"type": "text"}},
                    {"type": "local_shell"},
                    {"type": "shell", "environment": {"type": "local"}},
                    {"type": "tool_search", "execution": "client"},
                    {"type": "namespace", "name": "n", "tools": [_FUNCTION]},
                ]
            },
        ),
        (
            ANTHROPIC,
            {
                "tools": [
                    {"type": "bash_20250124", "name": "bash"},
                    {"type": "text_editor_20250728", "name": "edit"},
                    # Only the tools of the request, at the price of the input.
                    {"type": "tool_search_tool_regex_20251119", "name": "s"},
                    {"type": "tool_search_tool_bm25_20251119", "name": "t"},
                ]
            },
        ),
    ],
)
async def test_the_work_of_the_program_passes(
    make_env: MakeEnv, form: str, extra: dict[str, Any]
) -> None:
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0)
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    path, _, body = SURFACES[form]
    status, raw, _ = await env.call("POST", path, {**body, **extra})
    assert status == 200, raw
    sent = env.upstream.body()
    assert {name: sent[name] for name in extra} == extra


def _fetched(source: dict[str, Any]) -> dict[str, Any]:
    """The past answer of the tool ``web_fetch`` with a document."""
    return {
        "type": "web_fetch_tool_result",
        "tool_use_id": "srvtoolu_1",
        "content": {
            "type": "web_fetch_result",
            "url": _URL,
            "content": {"type": "document", "source": source, "title": "T"},
        },
    }


_IMAGE = {"type": "image", "source": {"type": "url", "url": _URL}}


@pytest.mark.parametrize(
    ("source", "field"),
    [
        ({"type": "url", "url": _URL}, "source.url"),
        ({"type": "file", "file_id": "file_1"}, "source.type"),
        ({"type": "content", "content": [_IMAGE]}, "source.content[0].source.url"),
        ({"type": "text", "media_type": "text/plain", "data": f"See {_URL}"}, None),
        ({"type": "base64", "media_type": "application/pdf", "data": "JVBE"}, None),
    ],
    ids=["url", "file", "nested", "text", "base64"],
)
async def test_a_document_in_a_past_answer_follows_the_media_rules(
    make_env: MakeEnv, source: dict[str, Any], field: str | None
) -> None:
    """The URL of the past answer itself is only a record."""
    extra = {"messages": [{"role": "assistant", "content": [_fetched(source)]}]}
    if field is None:
        env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0)
        env.upstream.reply = lambda _r: _json(200, _chat_reply())
        path, _, body = SURFACES[ANTHROPIC]
        status, raw, _ = await env.call("POST", path, {**body, **extra})
        assert status == 200, raw
        assert env.upstream.body()["messages"] == extra["messages"]
        return
    where = f"messages[0].content[0].content.content.{field}"
    await _refused(make_env, ANTHROPIC, extra, where)


@pytest.mark.parametrize(
    ("url", "passes"), [(_URL, False), ("data:image/png;base64,iVBO", True)]
)
def test_an_image_in_a_past_answer_follows_the_media_rules(
    url: str, *, passes: bool
) -> None:
    item = {
        "type": "code_interpreter_call",
        "id": "ci_1",
        "container_id": "cntr_1",
        "outputs": [{"type": "image", "url": url}, {"type": "logs", "logs": _URL}],
    }
    found = findings("openai_responses", {"model": "openai/gpt-5.2", "input": [item]})
    wanted = ("url", "input[0].outputs[0].url", "media.example")
    assert found == (() if passes else (wanted,))


def test_the_findings_have_a_limit() -> None:
    """The findings go from the JSON worker to the app. A request that has more must
    not pass, also when each of the first ones is permitted."""
    body = {"model": "openai/m", "tools": [{"type": "web_search"}] * 100}
    found = findings("openai_responses", body)
    assert len(found) == MAX_FINDINGS + 1
    assert found[-1][0] == "field"
    long = findings("openai_chat", {"\ud800" * 100_000: 1})
    [(kind, where, _value)] = long
    assert kind == "field"
    assert where.isascii()
    assert len(where) <= 1200


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://Media.example/a", "media.example"),
        ("https://media.example:443", "media.example"),
        ("https://media.example?x", "media.example"),
        # The provider can read these in another way, so they have no host.
        ("https://media.example:8443/", ""),
        ("https://media.example@other.example/", ""),
        ("https://media.example\\@other.example/", ""),
        ("http://media.example/", ""),
        ("//media.example/", ""),
        (["https://media.example/"], ""),
    ],
)
def test_the_host_of_a_url_has_one_reading(url: Any, host: str) -> None:
    body = _message("input", {"type": "input_image", "image_url": url})
    [(kind, _, value)] = findings("openai_responses", body)
    assert (kind, value) == ("url", host)


# --------------------------------------------------- the real programs

# What each program sent to a fake channel: the default agent in its own tests, and
# three coding programs with the setting that turns the web search of the provider
# off. Each text is "x", and each part is there once.
_REAL = json.loads(
    (Path(__file__).parent / "fixtures/relay_requests.json").read_text("utf-8")
)


@pytest.mark.parametrize(
    "request_", _REAL, ids=[f"{r['client']}-{r['body']['model']}" for r in _REAL]
)
async def test_the_requests_of_real_programs_pass(
    make_env: MakeEnv, request_: dict[str, Any]
) -> None:
    prices = {
        f"{provider}:{model}": {"input": 2, "output": 8}
        for provider, model in (
            ("anthropic", "claude-opus-5-6"),
            ("openai", "gpt-5.6-luna"),
            ("openai", "gpt-6.2-sol"),
            ("openrouter", "deepseek/deepseek-v4"),
        )
    }
    env = await make_env(
        anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0, price_overrides=prices
    )
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    body, betas = request_["body"], request_.get("betas")
    headers = {"anthropic-beta": betas} if betas else None
    status, raw, _ = await env.call("POST", request_["path"], body, headers)
    assert status == 200, raw
    sent = env.upstream.body()
    assert {k: sent[k] for k in body if k != "model"} == {
        k: v for k, v in body.items() if k != "model"
    }
    if betas:
        passed = env.upstream.seen[0].headers["anthropic-beta"].split(",")
        # These two belong to a tool and to a credit of the provider.
        dropped = {"advisor-tool-2026-03-01", "fallback-credit-2026-06-01"}
        assert set(betas.split(",")) - set(passed) <= dropped


# --------------------------------------------------------- the beta headers


async def test_only_the_beta_headers_of_the_list_reach_the_provider(
    make_env: MakeEnv,
) -> None:
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0)
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    path, _, body = SURFACES[ANTHROPIC]
    sent = [
        "claude-code-20250219",
        "interleaved-thinking-2025-05-14",
        "mcp-client-2025-11-20",
        "files-api-2025-04-14",
        "fast-mode-2026-02-01",
        "context-1m-2025-08-07",
        "later-2030-01-01",
        "effort-2025-11-24",
    ]
    for value in (", ".join(sent), "files-api-2025-04-14"):
        status, raw, _ = await env.call("POST", path, body, {"anthropic-beta": value})
        assert status == 200, raw
    first, second = env.upstream.seen
    assert first.headers["anthropic-beta"] == (
        "claude-code-20250219,interleaved-thinking-2025-05-14,effort-2025-11-24"
    )
    assert "anthropic-beta" not in second.headers
