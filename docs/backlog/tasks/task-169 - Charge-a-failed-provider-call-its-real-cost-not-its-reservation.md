---
id: TASK-169
title: 'Charge a failed provider call its real cost, not its reservation'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-06 02:43'
updated_date: '2026-12-06 03:30'
labels:
  - providers
  - cost
  - bug
dependencies: []
priority: medium
ordinal: 212000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When a provider call fails with no usage, the meter records cost_source 'reserved': the full reservation becomes the cost and counts against the daily budgets. 29 Nov to 6 Dec: 22 such code-agent calls recorded 14.08 USD. 4 were OpenAI 429 insufficient_quota (2.77 USD; the provider bills nothing for a refused request), 6 were turn cancels or deadlines (10.68 USD), 10 were trajectory judge calls cancelled at turn end, 1 a request timeout, 1 a stream with no usage report. Also: a turn that fails on a provider quota error (429 insufficient_quota or project spend limit) gets no resume, so its wake reasons are lost until the next trigger.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A call that the provider refuses before it processes the request (HTTP 4xx such as 429 quota/rate limit, 400, 401, 403, 404) records cost 0 with a cost_source that says so.
- [x] #2 A cancelled, timed-out or cut stream records an estimate from what was sent and streamed (input at the uncached rate capped by the reservation, plus the streamed output estimate), not the full reservation; docs say it is an estimate.
- [x] #3 The budget totals and the inspect cost routes use the new values; existing rows are not rewritten.
- [x] #4 A turn that fails on a provider quota or rate-limit error keeps its wake reasons and resumes when the provider accepts calls again (bounded retry/backoff, no tight loop), with a test.
- [x] #5 Tests cover each case; docs/design.md and docs/api.md match; a changelog fragment exists.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce: meter tests for each failure shape (4xx at stream open, 4xx inside an open stream, cancel after open with 0 events, cancel after output, stream with no usage event, request timeout).
2. errors.py: provider_refused(err): ModelQuotaExceededError, ModelRateLimitError, ModelRequestRejectedError, ModelAuthenticationError, ModelHTTPError 4xx (not 408), ProviderHTTPError 4xx.
3. meter.py: MeteredCall keeps the token estimate. A call with no usage that the provider refused records cost 0, cost_source 'refused'. usage_unknown (cut, cancelled or timed-out stream after open, stream with no usage event) records cost_source 'estimated': reservation input at the uncached rate plus the streamed output estimate, at most the reservation; unknown price keeps 'reserved'. Token columns stay the reported usage.
4. Timestamped migration: rebuild provider_calls with the new cost_source CHECK values; rows stay as they are.
5. Frontend: CostSource type and labels for the new values.
6. Resume: conversation detects a quota or rate-limit failure (also in a FallbackExceptionGroup). The waker ends the turn with a provider prefix (no MAX_REQUEUES count), puts all reasons of the turn back, adds resume cause 'provider' with retry_at (backoff 1 min doubling, cap 1 h, retry_after when longer), and maybe_start starts no turn before retry_at; chat messages show a held reason.
7. Tests for each case; docs/design.md, docs/api.md, docstrings; changes/TASK-169.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented. Meter: cost_source 'refused' (provider_refused: quota, rate limit, rejected request, HTTP 4xx except 408; cost 0) and 'estimated' (usage_unknown: reservation input at the uncached rate + streamed output estimate, at most the reservation; stream_stats.estimate keeps the tokens; no price -> 'reserved'). Migration 20261206025138 rebuilds provider_calls for the CHECK; rows unchanged. Reproduction showed a 429 at stream open already cost 0 ('none') on current code: the old 'reserved' 429 rows predate the TASK-76 fix. Resume: TurnOutcome.unavailable (provider_unavailable: quota/402, rate limit/429, also in exception groups); the waker restores every reason of the turn, adds resume cause 'provider' with retries and retry_at (1 min doubling, cap 1 h, retry_after when longer), gates maybe_start until retry_at, error prefix 'provider: ' (no MAX_REQUEUES count). Frontend labels and types. Docs: design.md, design-code-first.md 11.1, api.md.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A provider refusal before processing records cost 0 (cost_source refused); a cancelled, timed-out or cut stream records an estimate (cost_source estimated, at most the reservation); an in-stream error is not a refusal. Migration rebuilds provider_calls for the new CHECK, rows unchanged. A turn stopped by a provider quota or rate limit resumes with backoff (1 min doubling to 1 h, retry_after honoured) and the chat queue shows the hold. Provider and budget stops restore every reason only when the run left no snapshot, else only the chat (no double delivery). Follow-up: TASK-175.
<!-- SECTION:FINAL_SUMMARY:END -->
