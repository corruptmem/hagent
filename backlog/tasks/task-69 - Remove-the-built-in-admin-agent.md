---
id: TASK-69
title: Remove the built-in admin agent
status: To Do
assignee: []
created_date: '2026-11-29 13:40'
labels: []
dependencies: []
priority: medium
ordinal: 106000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-11-29: remove the built-in admin agent entirely. Remove its built-in definition and start-up creation (app/src/hagent_app/builtin/admin.py, builtin/component.py), the admin-only tools (tools/admin.py) and the admin special cases in the scope check, executor, approvals and prompts, the reset-to-built-in-default action for it (TASK-32), its UI entry points, and its docs (docs/design.md, docs/api.md). Add a start-up migration that deletes the existing admin agent with its private store, its chat history and its HA device and entities (through the integration link), and logs it. The built-in reference knowledge store (ID ...0a01, builtin/reference.py) exists for the admin agent: other agents attach it read only, so detach it from every agent in the migration and delete it, or keep it as a plain store if an agent still uses it (decide, explain in the notes). The manage tool group is generic: keep it unless only the admin agent uses it, and say which in the notes. Update hagent/CHANGELOG.md.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A fresh install creates no admin agent, and a test proves it
- [ ] #2 An existing admin agent, its private store and its HA entities are removed at start-up once, and a test proves it
- [ ] #3 No code path names the admin agent any more (grep in the implementation notes), and mise run check passes
- [ ] #4 Other agents that attached the reference store keep working, and a test proves it
<!-- AC:END -->
