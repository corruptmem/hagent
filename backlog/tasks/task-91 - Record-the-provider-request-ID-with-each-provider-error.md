---
id: TASK-91
title: Record the provider request ID with each provider error
status: Done
assignee:
  - '@builder'
created_date: '2026-12-01 09:48'
updated_date: '2026-12-01 12:37'
labels:
  - providers
dependencies: []
priority: medium
ordinal: 134000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
OpenAI (and OpenRouter) return a request ID header (x-request-id) with each response. Support needs it to look up a request. Today hagent stores only the error text of a failed provider request, so a refused turn (for example 'blocked by our safety systems') has nothing to send to support. Store the request ID with each provider error and show it where the operator sees the error.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A failed provider request records the provider request ID (when the response has one) with the error: in the turn error, the invocation detail and provider_calls
- [x] #2 The code agent chat and the invocation view show the ID next to the error, so the operator can copy it
- [x] #3 Tests with a fake transport cover a 400 refusal, a 5xx and a streamed failure; a response without the header records no ID
- [x] #4 docs/api.md and the CHANGELOG describe the new field
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. providers/errors.py: provider_request_id(err) reads the x-request-id from ModelHTTPError.headers, the SDK APIStatusError.request_id (cause chain), ProviderHTTPError.request_id, or an ID that MeteredModel attaches to an in-stream error (Pydantic AI gives in-stream errors no headers; the ID comes from the SDK AsyncStream response of the open stream).
2. http.py: ProviderHTTPError gets the request ID of the response (decisions, embeddings).
3. meter.py: provider_calls.request_id for a failed call.
4. Migration 1520: request_id on provider_calls, code_turns and invocations.
5. Turn path: TurnOutcome.request_id from the turn exception; wake_store.end_turn and turn_rows.end store it.
6. API: request_id in the transcript turns, the invocation detail and the provider call rows; docs/api.md.
7. UI: show the ID with a copy button next to the turn error (chat transcript, pending chat message), the invocation detail and the provider call errors.
8. Tests: fake transport with headers; 400 refusal, 5xx (retry, one ID per attempt), streamed failure, no header. CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch task-91.
- providers/errors.py: provider_request_id(err) walks the error, its causes, contexts and exception groups. Sources: an attached ID, ProviderHTTPError.request_id, x-request-id in ModelHTTPError.headers, the request_id of an OpenAI SDK error.
- Pydantic AI 2.77 gives an in-stream error (response.failed, OpenRouter error chunk) no headers. MeteredModel.request_stream attaches the x-request-id of the open SDK stream (stream._response.source.response.headers, private; test_provider_request_id pins the shape). No HTTP hook.
- Known gap: an error in the first chunk of an OpenRouter stream has no ID. Pydantic AI raises it while it opens the stream, and the SDK APIError keeps no response. Documented in chat.py, docs/api.md and the CHANGELOG. An httpx response hook on the provider client would close it, if wanted.
- http.py: ProviderHTTPError carries the ID (decisions, embeddings).
- meter.py: provider_calls.request_id for a failed call only. Retried 5xx attempts each keep their own ID; the turn keeps the ID of the last attempt.
- Migration 1520: request_id on provider_calls, code_turns, invocations.
- Turn path: TurnOutcome.request_id (conversation.py except branches, waker catch-all) -> wake_store.end_turn -> turn_rows.end.
- API: invocation list and trace (request_id), trace provider calls, trace code turn, transcript turns, chat entry error.request_id. docs/api.md updated.
- UI: RequestId component (ID in <code>, Copy button, status text) in the transcript turn error, the pending chat bubble, chat entries, trace invocation and turn, and trace provider calls.
- Tests: test_provider_request_id.py (400 refusal plain and streamed, 5xx retried with two IDs, streamed failure OpenAI and OpenRouter, no header, ok call, direct HTTP), test_migration_1520.py, conversation and turn-row tests, vitest for Transcript and Trace. test_migration_1410 now compares the row prefix (new columns at the end).
- mise run check: all passed after the 1410 test fix (3941 passed before the fix, 1 failure fixed and rerun).

Review fixes (second commit):
- Closed the OpenRouter first-chunk gap: OpenRouterChatModel._process_streamed_response (breakpoints.py) attaches the x-request-id of the SDK AsyncStream (public .response.headers) to an error in the first chunk. Test case openrouter_first_chunk. The earlier 'known gap' note no longer holds.
- provider_request_id now reads only known provider errors (isinstance: ProviderHTTPError, openai.APIStatusError, ModelHTTPError) plus the attached attribute. An unrelated error with request_id/headers attributes gives None (test).
- Scope: only conversation turns of code agents set invocations.request_id. Pipeline-agent invocations (router path) and code-agent chat invocations show the ID only on their provider calls in the trace. Removed the chat-entry and pending-bubble UI uses, which never rendered. Wiring the router path is possible follow-up work.
- Remaining private dependency: MeteredModel reads stream._response.source.response.headers for a mid-stream error; test_provider_request_id pins it.
- mise run check: all passed (3944 passed, 11 skipped; frontend 468; integration 74 + 15).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after review; released in 0.5.12.
<!-- SECTION:FINAL_SUMMARY:END -->
