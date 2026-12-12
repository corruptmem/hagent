---
id: TASK-241.4
title: 'Machine channel: managed outputs on /outputs'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-12 18:40'
updated_date: '2026-12-12 18:40'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 353000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
docs/design-machine.md section 5.3 describes /outputs (declare outputs and devices, publish values, with the output rules of design section 11). The channel does not have it: LATER_PATHS in app/src/hagent_app/machine/channel.py refuses /outputs with not_supported (TASK-210.4). The code-agent runner (TASK-241.1) and every machine agent that publishes values need it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The channel serves every request of design-machine.md section 5.3, with the rules of the code harness output tools: own outputs only, guardrails.max_outputs, the value rate limit, the 1 MiB bound and managed devices
- [ ] #2 A value that a machine agent publishes shows on its HA entity through the link, as for a code agent
- [ ] #3 Tests cover each route, each refusal and that a machine agent cannot change an output of another agent
- [ ] #4 LATER_PATHS no longer lists /outputs; section 5.3 matches the code
<!-- AC:END -->
