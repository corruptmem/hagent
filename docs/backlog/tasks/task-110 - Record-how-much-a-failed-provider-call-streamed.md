---
id: TASK-110
title: Record how much a failed provider call streamed
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 01:16'
updated_date: '2026-12-02 15:42'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 153000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-101 shows a failed or timed-out provider call with its duration and recorded output tokens, but a streamed call that fails without a usage event records no output, so the trace cannot tell a hung request from a runaway stream (two live 900 s ModelRequestTimeouts on 2026-12-01/02). Record, for each streamed call, the bytes and parts received, the time of the last chunk, and an estimate of output tokens, also when it fails; show them in the trace.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A failed streamed call stores received bytes, part counts by kind, the time of the last chunk and an estimated output token count
- [x] #2 The trace panel shows them for a failed call (for example: ran 15 min, last chunk 2 s before the end, about 40k tokens streamed)
- [x] #3 A non-streamed call (native compaction) is marked as such, so a hang there is visible
- [x] #4 Tests with a fake stream that fails mid-way and one that hangs
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. MeteredModel.request_stream: record stream stats on the MeteredCall (streamed flag, chunk count, received content bytes, part counts by kind from the partial ModelResponse that Pydantic AI gives with stream.get(), first and last chunk times as seconds from the call start, silent seconds at the end, estimated output tokens = bytes / 4). Count chunks and stamp the last chunk with a per-instance wrapper of _get_event_iterator, so Pydantic AI deadlines stay as they are. A stream that never opens records 0 chunks.
2. Unstreamed request and native compaction record {streamed: false}.
3. Meter writes the stats as JSON in a new nullable provider_calls.stream_stats column (timestamp migration). No new store.
4. Inspection API: provider call gets 'stream' (object or null). docs/api.md.
5. Frontend: callError in TraceCost.tsx appends the stream summary (one label).
6. Tests: fake stream that fails mid-way, stream that hangs (before first chunk and after), success, compaction marked unstreamed; frontend label test.
7. changes/TASK-110.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in MeteredModel (providers/chat.py): StreamWatch wraps the private StreamedResponse._get_event_iterator per instance (event count, first and last event times, monotonic clock); parts and bytes come from the partial response of stream.get(). request_stream sets the stats in a finally block, so a stream that never opens records 0 events. Unstreamed request and compact_messages record {streamed: false}. Meter writes MeteredCall.stream as JSON to the new nullable provider_calls.stream_stats (migration 20261202140538). Trace API: provider call field 'stream' (docs/api.md). Frontend: only the failed-call error line in TraceCost.tsx and the type. Tests: test_providers_streaming (success pins the wrapper for OpenAI and OpenRouter; stall before and after first output; connection reset after output; request_timeout hang with keep-alives; compaction marked unstreamed), test_inspect (API field), Trace.test.tsx (label). Estimate is bytes/4 and is a lower limit: hidden reasoning sends no text. 'events' are Pydantic AI events, not SSE chunks; keep-alive comments give no event.

Review fixes: label says '1 part' for a single part; added test_request_timeout_before_the_first_chunk_records_no_output (request limit with only keep-alives records 0 events, the likely shape of the live 900 s timeouts). Decision and embedding calls keep stream_stats NULL; all chat and compaction calls go through MeteredModel.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each provider call records what it streamed (bytes, parts by kind, last-chunk time, estimated output tokens) in provider_calls.stream_stats; the trace panel shows it for failed calls; non-streamed calls are marked. Tests cover mid-stream failure and a hang. Released in 0.5.29.
<!-- SECTION:FINAL_SUMMARY:END -->
