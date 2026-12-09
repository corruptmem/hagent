---
id: TASK-202
title: Repair notification for fingerprint churn of issues turns
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 16:33'
updated_date: '2026-12-09 05:14'
labels: []
dependencies: []
priority: medium
ordinal: 245000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agent code that changes its failure fingerprint after each reload never reaches the repeated-fingerprint repair issue. Since TASK-80.2 and TASK-82.4 removed the daily limits, issues turns can then run every 10 min, bounded only by the cost budget. Found in the TASK-66.8 audit (66.8.1 review N2).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After N issues turns with a reload and no fall in the failure count, the app raises the repair notification for the agent, also when the fingerprint changes each time
- [ ] #2 A test covers a fingerprint that changes on each reload
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. At the start of each issues turn (a turn whose wake has failures), read the latest issues turns of the agent from code_turns within QUIET_RESET: the failure fingerprints of each wake and the reloaded flag.
2. Count the pairs in a row, newest first: the older turn reloaded, the newer turn has at least as many failure fingerprints, and at least one new fingerprint (an unchanged fingerprint is the per-fingerprint rule).
3. At REPAIR_AFTER such pairs, raise the repair notification for the agent: a reserved fingerprint row (CHURN_FINGERPRINT) with blocked_at, through the existing blocked path (link, HA issue count). Each later issues turn refreshes last_at, so the issue clears after QUIET_RESET with no issues turn, or by unblock.
4. Tests: a fingerprint that changes on each reload raises it; a fall in the count does not. Docs: waker docstring, design.md; changes/TASK-202.md.
<!-- SECTION:PLAN:END -->
