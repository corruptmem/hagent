---
id: TASK-281
title: 'One repository: default template and a playground with the full hagent'
status: In Progress
assignee: []
created_date: '2026-12-29 06:24'
updated_date: '2026-12-29 14:39'
labels:
  - machine
  - tooling
dependencies: []
priority: high
ordinal: 454000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator asked on 2026-12-29 to move hagent-default-template back into this repository as components/default-template, and to run the real hagentd, web UI and hagent-cli in a playground: containers on one computer, with a throwaway Home Assistant and the default agent. The purpose is to test how an agent works with hagent, not to run a real machine. Incus is not necessary: ordinary containers are enough. TASK-261 split the repositories on 2026-12-23, when this repository still held other agent programs. They are gone now.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Both subtasks are done
- [ ] #2 The operator tried the playground and accepts it
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: both subtasks are done. The operator has not tried the playground yet.

2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->
