---
id: TASK-208.2
title: >-
  Common package for shared runtime helpers; pipeline-only code into the
  pipeline harness
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 02:45'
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
- [x] #1 No harness package imports another harness package
- [x] #2 The pipeline-only packages live under the pipeline harness; the full suite passes unchanged
- [x] #3 A test fails when a harness package imports another harness package
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add the package hagent_app/common: the names that the surface and the code harness take from turns/ (review sources and keys, review_reason, review_epoch, attachments, FollowUp, ToolCallRecord, ModelFactory, update_entry, conversation_key). turns/ re-imports them.
2. Move HA_WAIT_SECONDS, HA_WAIT_SOURCES and the outage wait check out of router/component.py into router/outage.py. Router and code harness read the module attribute.
3. git mv turns/, rules/ and backtest/ under pipeline/ (pipeline/turns, pipeline/rules, pipeline/backtest). Update imports, string module paths (render worker, diagnostics, caplog loggers).
4. Move _run_pipeline and its helpers into pipeline/harness.py (PipelineHarness). Extend HarnessRun with the write-backs the pipeline needs (fallback fields, chain, pipeline version, turn, inputs, parent guard).
5. Add a test that fails when a harness package imports another (AC #3). Update the allow-list of test_no_kind_checks.py.
6. Update design 6.3 and path docs, the changelog fragment, run the app suite once.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the 208.1 review: move HA_WAIT_SECONDS out of router.component (code/harness.py imports it inside a function to avoid a cycle); the pipeline run (_run_pipeline) still lives in the router.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Shared helpers moved from turns/ to hagent_app/common/. turns/, rules/ and backtest/ moved under pipeline/; the router's pipeline run moved to pipeline/harness.py (PipelineHarness). HA wait constants in router/outage.py. tests/test_harness_imports.py fails on a cross-harness import; tests/test_render_worker_imports.py pins the render worker's module set. Review fixes done; the structural follow-ups are TASK-208.5. Full check: 5145 passed.
<!-- SECTION:FINAL_SUMMARY:END -->
