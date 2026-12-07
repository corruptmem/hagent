---
id: TASK-186
title: 'Provider: retry in-flight 402s and warn on a low credit balance'
status: To Do
assignee: []
created_date: '2026-12-07 01:16'
labels:
  - providers
  - reliability
dependencies: []
ordinal: 229000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
OpenRouter returns HTTP 402 (ModelQuotaExceededError) with metadata.reason 'in_flight_budget_exhausted' when the balance cannot cover the reserved cost of all in-flight requests. The error says a retry after the in-flight requests settle can succeed, and sends Retry-After. hagent treats every 402 as final (providers/retry.py), so a turn fails while credit remains. Separately, the operator gets no warning before the balance runs out. Retry the in-flight case and warn on a low balance through the existing HA alert path.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A 402 with reason in_flight_budget_exhausted is retried after Retry-After (bounded attempts and total wait); other 402s still fail at once
- [ ] #2 The turn error and the logs name the reason when the retries run out
- [ ] #3 The app reads the provider credit balance periodically (OpenRouter credits endpoint) and raises a low-balance alert or HA repair below a configurable threshold, and clears it when topped up
- [ ] #4 Tests cover the retry decision, the Retry-After wait, and the alert raise and clear without a live provider
<!-- AC:END -->
