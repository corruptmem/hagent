---
id: TASK-213
title: 'Anthropic provider: live compaction check and the compaction comparison'
status: To Do
assignee: []
created_date: '2026-12-09 02:12'
labels:
  - feature
  - waiting-operator
dependencies:
  - TASK-195
priority: medium
ordinal: 272000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Split from TASK-195 (2026-12-09): the operator has no Anthropic API key now. When a key exists: run the live checks and the comparison that TASK-195 builds. Waits for the operator's key.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Measure on live use whether the compaction request reads the prompt cache at the cached price; record the result in the design doc
- [ ] #2 Run the comparison on recorded histories (reset plus work log against on-demand summary plus work log: recall answers, follow-on task success where replayable, cost per compaction and per next turn) and report the numbers to the operator before any default changes
<!-- AC:END -->
