---
id: TASK-29
title: Prompt cache lifetime setting and cache-write pricing
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:17'
updated_date: '2026-11-22 00:18'
labels:
  - app
  - frontend
dependencies:
  - TASK-24
references:
  - 'https://developers.openai.com/api/docs/guides/prompt-caching'
  - 'https://openrouter.ai/docs/guides/features/prompt-caching'
  - app/src/hagent_app/providers/chat.py
  - app/src/hagent_app/providers/prices.py
priority: medium
type: feature
ordinal: 29000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Providers now let the caller choose how long a prompt cache entry lives, and some charge more for a longer lifetime. With the append-only history (TASK-24), a longer lifetime keeps the cache warm for agents that run every hour or less often.

Provider details (checked 2026-11-21 in the OpenAI and OpenRouter prompt caching guides):

- **OpenAI GPT-5.6 and later:** `prompt_cache_options.ttl` is `"30m"` (default) or `"12h"`. Cache writes cost 1.25x the input rate for 30m and 2.5x for 12h. Cache reads cost 0.1x (0.05x on some GPT-6.x models). An unsupported value returns 400.
- **OpenAI models before GPT-5.6:** `prompt_cache_retention` is `"in_memory"` (about 5 to 10 minutes) or `"24h"`. GPT-5.5 and GPT-5.5 Pro support `"24h"` only. Without Zero Data Retention the default is `"24h"`. There is no cache-write charge.
- **OpenRouter, OpenAI models:** passes `prompt_cache_options` through on GPT-5.6 and later, with the same values and prices. The guide does not mention `prompt_cache_retention`.
- **OpenRouter, Anthropic models:** `cache_control` with `{"type": "ephemeral"}` (5 minutes) or `{"type": "ephemeral", "ttl": "1h"}`. Writes cost 1.25x (5 minutes) or 2x (1 hour); reads cost 0.1x.
- The minimum cacheable prefix is 1,024 tokens on OpenAI. On Anthropic it is 512 to 4,096 tokens, depending on the model.

The meter has one cache-write rate per model (`providers/prices.py`), so it cannot price a write by lifetime.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The agent definition has an optional cache lifetime for the chat model, with an installation-wide default in the settings; the built-in default is the provider default
- [x] #2 The management UI shows only the lifetimes that the selected provider and model support, with the price effect of each (for example "12 hours: cache writes cost 2.5x input")
- [x] #3 The chat adapter sends the lifetime in the correct form for the provider and model generation: `prompt_cache_options.ttl` for OpenAI GPT-5.6 and later, `prompt_cache_retention` for earlier OpenAI models that support it, `cache_control` ttl for Anthropic models on OpenRouter; it sends nothing when the setting is empty
- [x] #4 A definition with a lifetime that the selected model does not support is refused at save with a clear error; a model change that makes the lifetime unsupported is refused in the same way
- [x] #5 The meter records cache-write tokens and prices them at the write rate for the lifetime that the call used; the price table can hold a write rate for each lifetime
- [x] #6 Where the provider returns the cost (OpenRouter), the meter keeps using it; the drift check compares it with the computed cost, including cache writes
- [x] #7 The summary model calls use the same lifetime setting as the chat model, or the provider default if the setting does not apply to the summary model
- [x] #8 Design sections 13.2 and 16 and docs/api.md describe the setting and the cache-write pricing
- [x] #9 Tests cover the request form for each provider and model generation, the refusal of unsupported values and the cost of cache writes for each lifetime; tests do not call a provider API
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. providers/cache.py: lifetime vocabulary, request forms, and the lifetime table as data (BUILT_IN keyed '<provider>:<model>', with write multipliers and the provider default lifetime). The cache_lifetime_overrides setting adds or replaces entries.
2. Definition: models.cache_lifetime (optional). Settings: default_cache_lifetime and cache_lifetime_overrides. PriceOverride gets cache_write_lifetimes.
3. Agents service: refuse a chat-model lifetime that the table does not list for the model (create, update, restore, check_draft), as definition_invalid at models.cache_lifetime.
4. ProvidersComponent.chat_model takes cache_lifetime. It resolves definition value, else settings default; unsupported means provider default. It adds the provider-specific Pydantic AI settings (openai_prompt_cache_options, openai_prompt_cache_retention, openrouter_cache_*). Turns pass the lifetime for chat, review and summary models.
5. Price table: write rate per lifetime (override rate, else input x table multiplier for a sent lifetime, else the layer rate). Meter records cache_lifetime (migration 0301) and the write rate used.
6. API: GET api/agents/cache-lifetimes; inspect calls return cache_lifetime. docs/api.md, design 13.2 and 16.
7. UI: lifetime select in the definition form (only supported lifetimes, with price effect), settings fields, TraceCost CacheLifetime cell.
8. Tests with fakes (mock HTTP transport for request bodies), merge impl2, mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- providers/cache.py holds the lifetime table as data: BUILT_IN keyed '<provider>:<model>', with the request form, the write multiplier of each lifetime and the provider default lifetime. The model IDs come from the genai-prices data and the Pydantic AI known model names. The setting cache_lifetime_overrides adds or replaces entries; an entry with no lifetimes removes the choice. The app never parses model names.
- Request forms use provider-specific Pydantic AI settings, not the unified cache setting (it moves an unsupported value to a near lifetime): openai_prompt_cache_options with openai_cache_instructions (a provider key turns off the Caching capability, so the instruction breakpoint must be asked for again), openai_prompt_cache_retention, and openrouter_cache_tool_definitions, _instructions and _messages with the ttl. A probe with the Caching capability showed the same breakpoints with and without a lifetime; only the ttl changes.
- Resolution: definition models.cache_lifetime, else the setting default_cache_lifetime, applied only where the table lists it; otherwise nothing is sent. Summary and review models get the same value through the model factory (ModelFactory is now a Protocol with a cache_lifetime keyword).
- Save check: AgentService runs a DefinitionCheck on create, update, restore and the task-32 reset. The error is definition_invalid at models.cache_lifetime, type cache_lifetime_unsupported. The router test invocation (check_draft) does not run the check; an unsupported draft value runs with the provider default.
- Meter: migration 0301 adds provider_calls.cache_lifetime and cache_lifetime_sent. A call without a sent lifetime records the table default (for example 30m on GPT-5.6) or NULL. Write rate order: override cache_write_lifetimes, then input x multiplier for a sent lifetime, then the layer rate. genai-prices returns only a total, so the price table adds the difference of the write part. cache_write_rate_pusd holds the rate used, so tokens x rate = cost in the trace.
- API: GET api/agents/cache-lifetimes; inspect calls return cache_lifetime and cache_lifetime_sent. TraceCost fills the task-30 CacheLifetime cell ('12 hours', '30 minutes (provider default)', or '–').
- Merge of impl2 (task-23, 26, 31.1, 32): the prompt cache settings use FormSection and Field, so they get modified marks and reset; both names are in the frontend SETTING_NAMES.

Gaps and open points:
- UNCONFIRMED: whether OpenRouter passes prompt_cache_retention through for OpenAI models before GPT-5.6. The app never sends it through OpenRouter (form openai_retention is for provider openai only). openrouter:openai/gpt-5.5 and earlier have no lifetime choice.
- Conflict: Pydantic AI (OpenAIChatModel) says OpenAI Chat Completions rejects prompt_cache_options.ttl='12h' with a 400; OpenRouter uses the Chat Completions format. The task source says OpenRouter passes the same values. The built-in table follows the task source (30m and 12h for openrouter:openai/gpt-5.6+). If 12h fails live, an override entry with only 30m removes it.
- The pre-5.6 OpenAI list (gpt-5, 5-mini, 5-nano, 5.1 to 5.4 variants: in_memory and 24h) is from the task facts, not checked per model.
- task-30 AC#3 can close: the trace now shows the cache lifetime of each call (vitest 'shows the cache lifetime of each provider call', pytest test_a_trace_shows_the_cache_lifetime_of_each_call). This task did not edit task-30.
- The integration venv of this worktree was incomplete (homeassistant.components.network missing); uv sync --reinstall-package homeassistant fixed it.

Validation: mise run check passes (app 1355 tests, integration 43 + 10, frontend 171 tests, ruff, mypy, eslint, prettier, tsc).

Follow-up after review:
- With the Caching capability of a turn, GPT-5.6 sends prompt_cache_options {mode: implicit, ttl: 30m} without a lifetime. The adapter now sends {mode: implicit, ttl: <lifetime>}, so only the ttl changes.
- Through OpenRouter, the capability adds no breakpoint for OpenAI models. openai_cache_instructions added a prompt_cache_breakpoint part there, and no source confirms that OpenRouter takes it. The adapter now sends only prompt_cache_options through OpenRouter.
- New test test_lifetime_keeps_the_breakpoints_of_the_caching_capability: for each form, a turn-like request (Caching, tools, a cache point) has the same breakpoint count with and without a lifetime, and the lifetime reaches the body.
- 'Sends nothing when the setting is empty' is true for this setting. The Caching capability of an agent turn still asks for the provider default: 30m on GPT-5.6 and later, 5m (cache_control without a chosen ttl) on Anthropic models through OpenRouter.
- Known limitation: an Anthropic turn call without a lifetime caches at 5m, but the trace shows '–', because the Anthropic entry has no default (summary calls run without Caching and do not cache there). The price is still right: the layer cache-write rate is the 5m rate.
- The definition form now warns about an unsupported lifetime only after the lifetime table has loaded.
Validation: mise run check passes (app 1359 tests, integration 43 + 10, frontend 171 tests).

Lead fix request (open items 3 and 4):
- (3) Fixed. RouterComponent.definition_check runs the agents component check (check_definition) for a test invocation with a draft. An unsupported lifetime gives 422 definition_invalid at models.cache_lifetime, as a save does, and no model call. Tests: test_draft_with_an_unsupported_cache_lifetime_is_refused, test_app_wires_the_definition_check_into_the_router.
- (4) Fixed. Table entries have default_needs_markers. Anthropic entries on OpenRouter now have default 5m with default_needs_markers true. MeteredModel keeps such a default only for a request with cache markers: the unified cache setting (Caching capability), a provider cache setting, or a CachePoint in the messages. A turn call without a lifetime records 5m, not sent; the trace shows '5 minutes (provider default)'. An epoch summary (no markers) records no lifetime. The price stays the layer rate (the 5m rate). Tests: test_default_lifetime_is_recorded_when_the_request_has_markers, the extended resolve test, and the vitest trace test with a 5m default row. The cache_lifetime_overrides setting and the settings lifetime table show the flag.
- Items 1 and 2 stay as notes (unchanged).
Validation: mise run check passes (app 1362 tests, integration 43 + 10, frontend 171 tests).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added a prompt cache lifetime setting and cache-write pricing by lifetime. The lifetime table (providers/cache.py) is data with settings overrides. The definition has models.cache_lifetime and the settings have default_cache_lifetime. The chat adapter sends prompt_cache_options.ttl, prompt_cache_retention or cache_control ttl by form, and nothing when no supported lifetime applies. A save refuses an unsupported lifetime. The meter records the lifetime (migration 0301) and prices writes at its rate. The UI lists only supported lifetimes with their price effect and fills the task-30 trace cell. Verified with mise run check: test_providers_cache.py (request bodies through the fake provider API for each provider and generation, table, prices for each lifetime, meter record, provider cost and drift), test_agents_api.py (refusal at create, model change, restore), test_settings.py, test_turns.py (summary lifetime), test_inspect.py, and vitest AgentEditor, Settings and Trace tests. Open: OpenRouter prompt_cache_retention is unconfirmed (not sent); 12h through OpenRouter conflicts with a Pydantic AI note (kept per task source).
<!-- SECTION:FINAL_SUMMARY:END -->
