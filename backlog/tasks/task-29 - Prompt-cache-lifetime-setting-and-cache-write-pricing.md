---
id: TASK-29
title: Prompt cache lifetime setting and cache-write pricing
status: To Do
assignee: []
created_date: '2026-11-21 21:17'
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
- [ ] #1 The agent definition has an optional cache lifetime for the chat model, with an installation-wide default in the settings; the built-in default is the provider default
- [ ] #2 The management UI shows only the lifetimes that the selected provider and model support, with the price effect of each (for example "12 hours: cache writes cost 2.5x input")
- [ ] #3 The chat adapter sends the lifetime in the correct form for the provider and model generation: `prompt_cache_options.ttl` for OpenAI GPT-5.6 and later, `prompt_cache_retention` for earlier OpenAI models that support it, `cache_control` ttl for Anthropic models on OpenRouter; it sends nothing when the setting is empty
- [ ] #4 A definition with a lifetime that the selected model does not support is refused at save with a clear error; a model change that makes the lifetime unsupported is refused in the same way
- [ ] #5 The meter records cache-write tokens and prices them at the write rate for the lifetime that the call used; the price table can hold a write rate for each lifetime
- [ ] #6 Where the provider returns the cost (OpenRouter), the meter keeps using it; the drift check compares it with the computed cost, including cache writes
- [ ] #7 The summary model calls use the same lifetime setting as the chat model, or the provider default if the setting does not apply to the summary model
- [ ] #8 Design sections 13.2 and 16 and docs/api.md describe the setting and the cache-write pricing
- [ ] #9 Tests cover the request form for each provider and model generation, the refusal of unsupported values and the cost of cache writes for each lifetime; tests do not call a provider API
<!-- AC:END -->
