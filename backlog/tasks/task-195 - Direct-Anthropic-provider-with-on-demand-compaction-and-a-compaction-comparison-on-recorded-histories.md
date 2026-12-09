---
id: TASK-195
title: >-
  Direct Anthropic provider with on-demand compaction, and a compaction
  comparison on recorded histories
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-07 09:14'
updated_date: '2026-12-09 06:03'
labels:
  - feature
dependencies:
  - TASK-194
priority: medium
ordinal: 238000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
hagent reaches Claude models only through OpenRouter, whose OpenAI-style chat API cannot carry Anthropic on-demand compaction (beta compact-2026-09-04). Pydantic AI 2.79 supports it in AnthropicModel (profile supports_compaction_on_demand for Opus/Sonnet/Haiku 5.5). With a direct provider, the existing NativeCompaction and TASK-99 pre-expiry compaction would give Claude agents a model-written summary read from the warm cache in place of a reset. Public evidence is mixed: a searchable record beats summary-only context on recall (arXiv 2611.39334), self-summary beats discarding strategies (arXiv 2610.31778), and summary plus archive search scored best in one test (hermes-agent PR 135322). No public study compares summary plus work log against reset plus work log for long-running agents, so hagent measures it before it switches. Do not start without the operator's direction; it needs an Anthropic API key.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Provider 'anthropic' in providers/chat.py builds Pydantic AI AnthropicModel with a key from the KeySource; prices, cache lifetimes (5m/1h write multipliers) and cache markers work in the meter; settings and UI list the provider
- [ ] #2 Claude models on the anthropic provider report supports_native_compaction, so NativeCompaction and the TASK-99 pre-expiry compaction apply to them; OpenRouter models keep the reset
- [ ] #3 Credit and spend: the low-credit watcher (TASK-186) handles a provider with no balance endpoint without false warnings
- [ ] #4 The comparison of TASK-122 style (reset plus work log against on-demand summary plus work log, at recorded compaction points) is built and runs end to end on a recorded history with a fake Anthropic model in tests; the live run is TASK-213
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Dependency: pydantic-ai-slim[anthropic]; uv lock (no upgrade).
2. Provider 'anthropic': config (Provider, PROVIDERS, base URL, key env, options key), key sources and redaction, build_chat_model with AnthropicModel (max_retries=0, read timeout, compaction timeout copy of the client), catalogue entries from genai-prices, cache table (anthropic_cache_control on the direct API with anthropic_cache_* settings), widened provider literals; no decision or embedding use.
3. Native compaction: tests that a direct Claude model reports supports_native_compaction and an OpenRouter Claude model does not; a fake Messages API (httpx MockTransport) for compact_messages through MeteredModel; docs and help text.
4. Credit watcher: tests that an Anthropic-only key gives no warning and an Anthropic payment failure does not kick the OpenRouter watcher.
5. Comparison: scripts/compaction_eval.py gets a points mode: recorded compaction points from compacted-steps.jsonl, reset plus work log against on-demand summary plus work log, answers with work log tools, cost of the compaction and the next turn; tests with a fake Anthropic model. The live run is TASK-213.
6. Frontend: provider lists, labels, help text; docs/api.md, design docs, changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-09: waits on the operator.

2026-12-09: the operator said build it without a key. The live cache check and the live comparison moved to TASK-213 (waits for a key). All tests use fakes; no live provider call.

Built on branch anthropic-provider, with fakes only (no key, no live call):
- Provider anthropic: pydantic-ai-slim[anthropic] (anthropic 2.18.0). providers/anthropic_model.py: AnthropicChatModel (max_retries=0, chat read timeout, compaction read timeout = request limit through a client copy, request-id header on stream errors). Key: settings api_key.anthropic, HAGENT_ANTHROPIC_API_KEY, option providers.anthropic_api_key; redaction covers it (SettingsKeySource.all_values over PROVIDERS). Catalogue lists genai-prices claude-* models. Cache table: anthropic_cache_control form for direct claude-* (5m 1.25x, 1h 2x), sent as anthropic_cache_tool_definitions, anthropic_cache_instructions and anthropic_cache (automatic caching, 3 of 4 breakpoints). Chat-only: DecisionModelRef, refusal fallback and embeddings keep openai/openrouter; ModelRef and job models take anthropic.
- Native compaction: supports_native_compaction is true for direct Claude 5.5 (profile flag), false for openrouter anthropic/* and claude-3-haiku. Tests run compact_messages through MeteredModel on a fake Messages API: compaction parameter, compact-2026-09-04 beta, read timeout, meter row, and a later request that sends the summary in place of the history.
- Credits: the watcher kicks only on api_key.openrouter and OpenRouter 402; an Anthropic key or 402 starts no read and gives no warning (tests).
- Collapse of tool results is unverified on the direct provider (moving breakpoint on the newest full result).
- Comparison: scripts/compaction_compare.py (reset vs on-demand summary, both with work log tools, at recorded compaction points from compacted-steps.jsonl); tests run it end to end with the real AnthropicModel on a fake Messages API. Live run: TASK-213.
- Docs: design.md section 16 and lifetime table, design-code-first.md, api.md, app/README.md, hagent/DOCS.md, config.yaml schema; fragment changes/TASK-195.md.
<!-- SECTION:NOTES:END -->
