---
id: TASK-208
title: 'Multi-harness surface: the app hosts agent harnesses behind one interface'
status: In Progress
assignee: []
created_date: '2026-12-08 18:05'
updated_date: '2026-12-08 21:02'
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
- [ ] #1 All subtasks are done
- [ ] #2 No code outside a harness package checks the agent kind, in the app and in the frontend
- [ ] #3 The full test suite passes with no change to test expectations
<!-- AC:END -->
