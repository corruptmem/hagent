---
id: TASK-120
title: Raise the code turn compaction target to 200k tokens
status: Done
assignee: []
created_date: '2026-12-02 08:04'
updated_date: '2026-12-02 09:24'
labels: []
dependencies: []
priority: medium
type: chore
ordinal: 163000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02: the 60k compaction target (a default from TASK-66.8.2, tied to the removed turns.max_tokens budget) made Heating (code) and Occupancy compact in nearly every turn. Raise COMPACTION_TARGET_TOKENS to 200,000. Compare the cost per turn for a day before and after.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 COMPACTION_TARGET_TOKENS is 200,000; docs updated; touched tests pass
- [ ] #2 A day of live cost per turn is compared before and after, and the result recorded
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Superseded by TASK-121's price-aware limit (released 0.5.23); the cost baseline at 60k is in the lead's scratchpad.
<!-- SECTION:FINAL_SUMMARY:END -->
