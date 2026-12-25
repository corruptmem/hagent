---
id: TASK-210
title: >-
  Machine harness: a minimal outer shell around a sandbox that runs its own
  harness
status: In Progress
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-25 21:05'
labels:
  - harness
  - machine
dependencies:
  - TASK-208.1
  - TASK-209.1
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
priority: high
type: feature
ordinal: 260000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add the third harness (working name machine, ADR docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md): one container or microVM per agent with Debian slim and systemd, an HTTP channel on a UNIX socket with standard APIs (model, HA, outputs, A2A, AG-UI), /bin/hagent, a default Pydantic AI agent, limits only from outside, and versions with operator revert.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 All subtasks are done
- [ ] #2 A machine agent runs live on the VM install for 7 days within its budget
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-25 backlog review at 6339f742. In Progress, because most subtasks are Done.
<!-- SECTION:NOTES:END -->
