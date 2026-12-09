---
id: TASK-175
title: Estimate the cost of a billable provider call that records none
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-06 03:27'
updated_date: '2026-12-09 06:07'
labels:
  - providers
  - cost
dependencies: []
priority: low
ordinal: 218000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Follow-up of TASK-169. A cancelled or timed-out unstreamed request, a stream cancelled before its first chunk, and an in-stream error event after hidden reasoning with no visible output record cost_source none with cost 0. The provider can bill these calls.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each case records cost_source estimated with the TASK-169 rule (reserved input at the uncached rate plus an output estimate, at most the reservation), or a documented reason per provider why it bills nothing.
- [x] #2 Tests cover each case; docs match.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. errors.billed_unknown(err): cancel, TimeoutError, ModelRequestTimeout; ModelConnectionError in phase write or read; ProviderHTTPError with sent (new flag: httpx read/write/protocol errors in ProviderHTTP.post); an in-stream ModelAPIError.
2. Meter.call: a failed call with no usage and billed_unknown(err) calls usage_unknown, so the TASK-169 estimate covers every adapter (chat request, stream before first chunk, compaction, decision, embedding). chat._record_failed_stream: an in-stream error with no parts records an estimate.
3. Tests per case; update tests that pinned 'none'. Docs: meter and chat docstrings, design.md, api.md; changes/TASK-175.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built as planned. Per-provider reasons for 'no bill' were not needed: every listed case now records 'estimated'. Still 'none': a transport error in phase pool or connect, a ModelConnectionError with no phase (credential errors, unknown point), and an HTTP error before the stream opens (not a refusal: for example 5xx). The estimate of a call with no streamed output is input only.
Behaviour change: the retried failed stream in test_providers_streaming (response.failed with no usage) and a read timeout before the first chunk now cost the input estimate; their tests changed.
Validation: test_providers_* (incl. new test_billed_unknown, cancel before any answer for stream and unstreamed, direct call after the send, ProviderHTTP sent flag), code conversation, wakes, operator turns, chat, router, handlers, sub-agents, inspect and cross-cutting tests pass (853 + 524).

Fix round (review N4, N5): billed_unknown counts ProviderResponseError (the app raises it only for a 2xx response that does not parse), so such a call records the estimate. design.md and the docstring state that the estimate can count a call that the provider never read.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A billable provider call with no usage records the TASK-169 estimate instead of 'none': a cancelled or timed-out unstreamed request, a stream cancelled or timed out before its first chunk, a transport error after the send, and an in-stream error event with no output. The rule sits in Meter.call (errors.billed_unknown), so it covers chat, compaction, decision and embedding calls. Verified with new and updated provider tests. Left In Progress for the lead to review and merge.
<!-- SECTION:FINAL_SUMMARY:END -->
