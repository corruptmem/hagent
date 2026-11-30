---
id: TASK-76
title: Stream model responses so long reasoning requests do not time out
status: In Progress
assignee:
  - '@builder'
created_date: '2026-11-30 15:30'
updated_date: '2026-11-30 15:58'
labels:
  - providers
  - code-first
dependencies: []
priority: high
type: bug
ordinal: 115000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Every chat request goes through one shared httpx client with a 60 s read timeout (providers/http.py DEFAULT_TIMEOUT) and is not streamed, so no byte arrives until the full reply is ready. Reasoning models with large contexts (the code agents on gpt-6.1-terra) often think for more than 60 s, so the request fails with ModelTimeoutError and the whole turn fails (max_retries=0). On 2026-11-30 several hourly code turns failed after about 61 s. Fix: use streamed model requests (Pydantic AI streaming, e.g. run_stream_events / request_stream on the model) for agent turns, code turns and side-model calls, so the read timeout applies between chunks, not to the whole reply. Keep metering exact (usage from the final streamed response, reservations and cache fields unchanged), keep budgets, compaction, tool-result handling, retries, fallback and cancellation working. Add a separate overall per-request limit (configurable) so a stalled stream still ends.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Agent turns, code turns and side-model calls (summary, tool summary, capability models) use streamed requests on OpenAI Responses and OpenRouter
- [ ] #2 A fake provider that sends its first chunk after more than 60 s but keeps the stream alive completes the turn; a stream that stalls longer than the chunk timeout fails with a clear timeout error
- [ ] #3 Metered cost, tokens, cache and reasoning fields of a streamed call equal those of the same call unstreamed, and a test proves it
- [ ] #4 Budget reservations, retries (RetryingModel), fallback and cancellation behave as before, and the existing tests pass
- [ ] #5 The read and overall timeouts are settings in core.toml, documented in docs/api.md or the settings docs
- [ ] #6 mise run check and the smoke test pass
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. MeteredModel(stream=True): request() sends a streamed request through its own metered request_stream and reads it to the end. The graph, hooks and validators stay on the request path. Side models and capability helpers stream too, because every chat model comes from ProvidersComponent.chat_model.
2. Timeouts are built-in Pydantic AI model settings. timeout is the per-chunk read timeout (providers.chat_read_timeout_seconds, default 120 s). request_timeout is the overall limit (providers.chat_request_timeout_seconds, default 900 s).
3. RetryingModel enforces the request deadline itself around all attempts, as FallbackModel does. It never retries ModelRequestTimeout. It retries a stream that fails before its first event (request_stream_until_first_event).
4. Compaction does not stream. Its read timeout is the request limit.
5. Tests: the fake provider sends SSE made from the JSON fixtures. A real-socket SSE server tests keep-alive, stall, request limit and cancellation. Further tests cover metering equality, retry and budget refusal.
6. Docs: design 16 and 18, api.md, app/README.md, DOCS.md, config.yaml schema and translations, CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in commit 1b8eab1.

AC #5 is OPEN. The brief and AC #5 say core.toml, but the agent definition (core.toml) has no providers section. The two timeouts are app options: providers.chat_read_timeout_seconds (default 120) and providers.chat_request_timeout_seconds (default 900). Each is in ProvidersConfig, the HA option schema (hagent/config.yaml), the translations, DOCS.md and docs/api.md (Provider timeout options). SettingsComponent.providers_config uses dataclasses.replace, so the options reach the app. Values per agent would need new definition fields, with these options as defaults. That needs a decision.

AC #6 is partly open. mise run check passed with TMPDIR=/dev/shm/hagent-76: 3799 passed and 11 skipped, plus the integration and frontend tests. The Docker smoke test (mise run smoke-app) did not run. It uses fixed container, volume and network names that other worktrees share.

Design:
- Streaming is at the model level, not the agent level (no event_stream_handler). MeteredModel.request opens a stream and reads it to the end. So the agent graph, ToolResultCollapse, TieredCompaction and the output validators stay on their tested request path. SubAgents, FileUnderstanding and DynamicWorkflow helpers stream too.
- The metering of a streamed call uses the request_stream code that already existed. A test compares the provider_calls rows of one call, streamed and unstreamed, for both providers. The rows have cache-read, cache-write and reasoning tokens and the OpenRouter cost, and all columns except id and the timestamps are equal. The test also compares the response parts, the usage, the reasoning signature and input_transformations.
- RetryingModel overrides _start_request_deadline to return None and enforces request_timeout itself, as FallbackModel does. The graph sets its deadline on the stream before the first event, and the retry wrapper reads that event, so both cannot do it. A spent deadline is never retried. RetryingModel.request retries any retryable failure of the whole streamed read, because the caller has seen nothing yet. RetryingModel.request_stream retries only before the first event.
- Two private Pydantic AI imports: pydantic_ai._fallback.request_stream_until_first_event and pydantic_ai.models._request_timeout. Check both at each Pydantic AI upgrade.

Caveats:
- OpenAI during reasoning is not verified live. hagent requests no reasoning summary. If OpenAI sends no byte for longer than chat_read_timeout_seconds while the model reasons, the request still fails with a timeout and is retried. Raise the setting in that case. OpenRouter sends ': OPENROUTER PROCESSING' comments, and the tests cover them. If OpenAI sends an event type that Pydantic AI 2.77 does not know (for example a keepalive type), Pydantic AI logs a UserWarning for each event.
- The timeout model setting is a float. On a client that the app passes in, it sets connect and pool to 120 s too. Connect was 10 s before. A connect that hangs can now take up to 3 x 120 s, within the 900 s request limit.
- Decisions and embeddings do not stream and keep the 60 s client timeout. They are direct HTTP calls, not Pydantic AI chat models, and AC #1 does not list them.
- Compaction (/responses/compact) does not stream. Its read timeout is chat_request_timeout_seconds.
- Tests: test_providers_streaming.py (13 tests, about 9 s) passed 10 times in a row. The fake provider (helpers/fake_providers.py) now answers a request with stream=true by sending SSE made from the JSON body.
<!-- SECTION:NOTES:END -->
