---
id: TASK-66.6
title: agent.toml declarations and sync
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 17:44'
labels:
  - code-first
dependencies:
  - TASK-66.4
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 83000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Validate `agent.toml` at each reload point and sync subscriptions, schedules, managed outputs, the wake schedule, hidden LLM tools and index excludes (design section 6). Reuse the current spec models and limits.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 A valid change creates, changes and deletes exactly the differing subscriptions, schedules and outputs, with update entries in the history
- [ ] #3 An invalid file changes nothing, keeps the last valid version and records an error with the validation messages
- [ ] #4 Declarations past the core limits (counts, intervals, outputs allowlist) are refused
- [ ] #5 A test with a hostile symlink and a hard link in the tree proves that the app reads no file outside the tree (design section 5.4) (agent.toml parser); validation errors never echo file content from outside the tree
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-66.5 review (N3): the bootstrap puts `/code/src` first on `sys.path`. A file `src/hagent/__init__.py` in the agent tree then shadows the client library: `import hagent` loads the file of the tree. This harms only the agent itself. The channel module stays in `sys.modules`, and the app is the boundary. Consider a warning in the manifest check (or in the build check) when the tree holds a top-level `hagent` package or module.

From the TASK-66.5 review (N4/N5): the entry function still receives a plain dict. Give it the typed hagent.Invocation (design 9.1: a discriminated union on kind) when this task reads the entry from agent.toml, and keep the dict form working for code written before the change, or migrate it.
<!-- SECTION:NOTES:END -->
