---
id: TASK-155
title: Support gpt-6.2-sol prompt cache lifetime
status: Done
assignee: []
created_date: '2026-12-05 00:49'
updated_date: '2026-12-05 00:50'
labels: []
dependencies: []
ordinal: 198000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The cache table does not list gpt-6.2-sol, so an agent cannot use the 30m cache lifetime with it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 gpt-6.2-sol accepts the 30m and 12h cache lifetimes
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added gpt-6.2-sol to the OpenAI TTL model list (30m and 12h).
<!-- SECTION:FINAL_SUMMARY:END -->
