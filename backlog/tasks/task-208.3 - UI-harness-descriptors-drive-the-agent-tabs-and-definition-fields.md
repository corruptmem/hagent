---
id: TASK-208.3
title: 'UI: harness descriptors drive the agent tabs and definition fields'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 02:00'
labels:
  - harness
  - frontend
dependencies:
  - TASK-208.1
documentation:
  - docs/decisions/2026-12-08-host-several-agent-harnesses-behind-one-surface.md
parent_task_id: TASK-208
type: task
ordinal: 254000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add an API route that lists the harness descriptors (kind, label, definition fields, tabs, capabilities). The frontend builds the agent screens, the New agent flow and the definition editor from them. Today the frontend checks the kind in about 21 places in 14 files. Read frontend/README.md first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The frontend has no kind checks outside the components of one harness
- [ ] #2 The code and pipeline agent screens look and work as before (frontend tests unchanged)
- [ ] #3 docs/api.md documents the descriptor route
- [ ] #4 The New agent button creates an agent of the default harness (set by the descriptor; the machine harness when it exists, code until then) and has a dropdown for the other harnesses; each harness has its own independent creation screen
- [ ] #5 The descriptor route reports available and an unavailable reason per harness; the UI shows an unavailable harness disabled with its reason in the New agent dropdown, falls back to the first available harness for the default, and shows existing agents of it as unavailable
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the 208.1 review: replace the four definition-field features (operator_instructions, shadow_mode, library_skills, job_models) with a definition_fields set on the descriptor; serve the definition JSON schema with the descriptors (the kind enum is computed once at import); reword definition errors that name 'code agents' (agents/definition.py, agents/store.py).
<!-- SECTION:NOTES:END -->
