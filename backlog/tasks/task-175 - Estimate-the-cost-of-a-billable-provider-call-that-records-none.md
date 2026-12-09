---
id: TASK-175
title: Estimate the cost of a billable provider call that records none
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-06 03:27'
updated_date: '2026-12-09 05:00'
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
- [ ] #1 Each case records cost_source estimated with the TASK-169 rule (reserved input at the uncached rate plus an output estimate, at most the reservation), or a documented reason per provider why it bills nothing.
- [ ] #2 Tests cover each case; docs match.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. errors.billed_unknown(err): cancel, TimeoutError, ModelRequestTimeout; ModelConnectionError in phase write or read; an in-stream ModelAPIError.
2. chat.py: an unstreamed request or compaction that ends with such an error calls usage_unknown (estimate: reserved input at the uncached rate, output 0 with no stream). A stream that ends before its first chunk does the same. _record_failed_stream: an in-stream error event with no parts records an estimate, not 'none'.
3. Tests per case; update tests that pinned 'none' for these cases. Docs: meter and chat module docstrings, design.md and api.md cost_source text, changes/TASK-175.md.
<!-- SECTION:PLAN:END -->
