---
id: TASK-208
title: 'Multi-harness surface: the app hosts agent harnesses behind one interface'
status: Done
assignee: []
created_date: '2026-12-08 18:05'
updated_date: '2026-12-09 13:14'
labels:
  - harness
  - architecture
dependencies: []
documentation:
  - docs/decisions/2026-12-08-host-several-agent-harnesses-behind-one-surface.md
priority: high
type: feature
ordinal: 251000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Make the app a surface that hosts agent harnesses behind one harness interface (ADR docs/decisions/2026-12-08-host-several-agent-harnesses-behind-one-surface.md). The first harnesses are pipeline and code. The surface keeps the common parts (registry, budget and meter, HA link and scope, outputs, triggers, operator UI shell, versions). Each harness owns its runtime and its UI tabs. The refactor changes no behaviour.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 All subtasks are done
- [x] #2 No code outside a harness package checks the agent kind, in the app and in the frontend
- [x] #3 The full test suite passes with no change to test expectations
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
AC #3: the harness refactor subtasks (208.1, 208.2, 208.5) changed no test expectation (import paths only); the expectation changes on main come from deliberate behaviour changes of other tasks (settings scopes 208.4, removed settings 82.1, retention).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app is a surface with harnesses behind one interface (208.1); shared helpers in common/ and the pipeline code in its harness (208.2, 208.5); the UI from harness descriptors with the New agent split button and availability (208.3); per-harness settings (208.4); harness budget repair issues (208.6). Released in 0.6.0.
<!-- SECTION:FINAL_SUMMARY:END -->
