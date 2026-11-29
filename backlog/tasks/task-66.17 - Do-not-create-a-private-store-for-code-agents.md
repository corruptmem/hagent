---
id: TASK-66.17
title: Do not create a private store for code agents
status: To Do
assignee: []
created_date: '2026-11-29 13:14'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66
priority: low
ordinal: 102000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Design-code-first section 18 replaces the private knowledge store of a code agent with knowledge/ in the tree, and the analysis workspace with workspace/. But POST api/agents still creates a private store for a code agent (seen live: the heating code agent got an empty <name>_private store). Do not create one for kind code, and do not offer the private store, memory or analysis workspace tools to a code agent. Shared stores stay attachable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Creating a code agent creates no private store, and a test proves it
- [ ] #2 Pipeline agents keep their private store, and a test proves it
<!-- AC:END -->
