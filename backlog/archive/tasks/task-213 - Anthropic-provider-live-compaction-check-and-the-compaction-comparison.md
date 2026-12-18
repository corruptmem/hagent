---
id: TASK-213
title: 'Anthropic provider: live compaction check and the compaction comparison'
status: To Do
assignee: []
created_date: '2026-12-09 02:12'
updated_date: '2026-12-18 22:25'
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Limits of the offline comparison (scripts/compaction_compare.py, TASK-195 review Q5 and N3):
- The script runs on a cold cache. The compaction request sends no tool definitions. So its cost is not the live cached price. AC #1 needs a live measurement.
- The rebuilt history at a point lacks the 2 newest messages that the reset kept. Both strategies get the same rebuilt history.
- Follow-on task success is not built. The script measures only recall and cost.
- The compaction request sends max_tokens = --compaction-max-tokens (default: the app setting compaction_max_output_tokens, 16,000), cut to the model maximum, as the app does. It sends no cache settings.
- A failure of the question model or of the baseline (for example 400 prompt too long on the full history) goes into point_error of the rows of its point. rows.json and report.md are written after each point.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:25
---
Archived on 2026-12-18 by TASK-255: hagent runs machine agents only. The operator removed the code harness, the pipeline harness and the knowledge stores.
---
<!-- COMMENTS:END -->
