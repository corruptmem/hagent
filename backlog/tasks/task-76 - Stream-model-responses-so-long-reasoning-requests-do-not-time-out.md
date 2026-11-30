---
id: TASK-76
title: Stream model responses so long reasoning requests do not time out
status: In Progress
assignee:
  - '@builder'
created_date: '2026-11-30 15:30'
updated_date: '2026-11-30 15:31'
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
