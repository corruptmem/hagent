---
id: TASK-208.1
title: Harness interface and registry; move the code and pipeline runtimes behind it
status: To Do
assignee: []
created_date: '2026-12-08 18:05'
labels:
  - harness
  - app
dependencies: []
documentation:
  - docs/decisions/2026-12-08-host-several-agent-harnesses-behind-one-surface.md
parent_task_id: TASK-208
priority: high
type: task
ordinal: 252000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Define the harness interface (describe, validate definition, provision, start, stop, deliver wake or chat, status, list versions, revert, remove) and a harness registry. Move the router, agents service, waker and API kind checks behind the code and pipeline harnesses. Today about 57 kind checks in 30 app files.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A harness registry returns the harness of an agent; the surface calls it and never checks the kind
- [ ] #2 The code and pipeline harnesses implement the interface with no behaviour change; the full suite passes unchanged
- [ ] #3 A test registers a fake third harness and runs an agent of it through the surface (wake, chat, stop) with no surface change
- [ ] #4 docs/design.md describes the surface and the harness interface
<!-- AC:END -->
