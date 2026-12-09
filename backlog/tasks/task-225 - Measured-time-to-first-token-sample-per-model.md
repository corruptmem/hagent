---
id: TASK-225
title: Measured time-to-first-token sample per model
status: Done
assignee: []
created_date: '2026-12-09 14:08'
updated_date: '2026-12-09 16:28'
labels:
  - providers
  - observing
dependencies:
  - TASK-172
priority: low
ordinal: 287000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-172 finding (docs/research/2026-12-09-model-performance-data.md, follow-up 5): run the TTFT and decode-rate SQL of the finding's Metrics table on the live meter, per model and purpose; check that stream_stats is present on enough rows; record the result in the finding. Needs live read access to the database.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The finding holds a measured TTFT and decode-rate table from live data, with no agent names
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Measured on the live meter (14 days, 56,220 streamed calls of 158,980): TTFT p50/p90 and decode rate per model and purpose, recorded in docs/research/2026-12-09-model-performance-data.md. Finding: a call whose output arrives in one event has no decode rate (guard_judge).
<!-- SECTION:FINAL_SUMMARY:END -->
