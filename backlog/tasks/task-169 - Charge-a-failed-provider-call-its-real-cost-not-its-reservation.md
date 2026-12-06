---
id: TASK-169
title: 'Charge a failed provider call its real cost, not its reservation'
status: To Do
assignee: []
created_date: '2026-12-06 02:43'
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
- [ ] #1 A call that the provider refuses before it processes the request (HTTP 4xx such as 429 quota/rate limit, 400, 401, 403, 404) records cost 0 with a cost_source that says so.
- [ ] #2 A cancelled, timed-out or cut stream records an estimate from what was sent and streamed (input at the uncached rate capped by the reservation, plus the streamed output estimate), not the full reservation; docs say it is an estimate.
- [ ] #3 The budget totals and the inspect cost routes use the new values; existing rows are not rewritten.
- [ ] #4 A turn that fails on a provider quota or rate-limit error keeps its wake reasons and resumes when the provider accepts calls again (bounded retry/backoff, no tight loop), with a test.
- [ ] #5 Tests cover each case; docs/design.md and docs/api.md match; a changelog fragment exists.
<!-- AC:END -->
