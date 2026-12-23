---
id: TASK-66
title: Code-first agents
status: In Progress
assignee: []
created_date: '2026-11-28 04:38'
updated_date: '2026-12-18 22:24'
labels:
  - code-first
dependencies: []
documentation:
  - docs/design-code-first.md
  - docs/decisions/2026-11-28-make-agents-code-first.md
priority: high
type: feature
ordinal: 77000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add a second agent kind, `code`: each agent keeps its logic as a Python entry function in its own git repository, runs it in a warm sandboxed worker, and uses the LLM only to write and fix the code. Both kinds run side by side behind the installation flag `code_agents`. Design: docs/design-code-first.md. Decision: docs/decisions/2026-11-28-make-agents-code-first.md. The subtasks are in build order; each is reviewable and shippable on its own behind the flag.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 All subtasks are done, and a code agent runs live on a real installation
- [ ] #2 With `code_agents` off, pipeline agents behave as before (the full test suite passes unchanged)
- [ ] #3 docs/design.md, docs/api.md and docs/link.md describe the code agent kind where it touches them
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: In Progress: 13 of 16 subtasks are done; TASK-66.11, 66.16 and 66.21 are open.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:24
---
Archived on 2026-12-18 by TASK-255: hagent runs machine agents only. The operator removed the code harness, the pipeline harness and the knowledge stores.
---
<!-- COMMENTS:END -->
