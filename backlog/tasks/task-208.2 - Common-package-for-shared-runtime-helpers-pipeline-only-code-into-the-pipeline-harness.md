---
id: TASK-208.2
title: >-
  Common package for shared runtime helpers; pipeline-only code into the
  pipeline harness
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-08 20:56'
labels:
  - harness
  - app
dependencies:
  - TASK-208.1
documentation:
  - docs/decisions/2026-12-08-host-several-agent-harnesses-behind-one-surface.md
parent_task_id: TASK-208
type: task
ordinal: 253000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Move the helpers that code agents take from turns/ (tool call records, model factory, entries, conversation key, review epoch) to a common package. Move pipeline-only packages (rules/, pipeline/, backtest/, the pipeline part of turns/) under the pipeline harness. Keep in the surface only what two harnesses use or the safety model needs.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No harness package imports another harness package
- [ ] #2 The pipeline-only packages live under the pipeline harness; the full suite passes unchanged
- [ ] #3 A test fails when a harness package imports another harness package
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the 208.1 review: move HA_WAIT_SECONDS out of router.component (code/harness.py imports it inside a function to avoid a cycle); the pipeline run (_run_pipeline) still lives in the router.
<!-- SECTION:NOTES:END -->
