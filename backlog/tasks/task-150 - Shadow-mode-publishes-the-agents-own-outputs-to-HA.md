---
id: TASK-150
title: Shadow mode publishes the agent's own outputs to HA
status: To Do
assignee: []
created_date: '2026-12-04 14:37'
labels:
  - app
  - integration
  - shadow
dependencies: []
priority: high
ordinal: 193000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Today a code agent in shadow mode has no output entities in HA: the link leaves them out and the integration removes them, and output.set only records a shadow value. The operator wants shadow mode to limit only changes to external entities (HA service calls and other writes outside the agent). The agent's own outputs and managed devices (TASK-137) are its own entities and must work in shadow mode exactly as in live mode: created in HA, updated, grouped into devices.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 In shadow mode the agent's outputs and managed devices exist in HA and get the values that output.set writes, as in live mode
- [ ] #2 HA service calls, admin changes and other writes to entities that are not the agent's own outputs stay recorded only (unchanged)
- [ ] #3 A switch between live and shadow no longer removes or recreates output entities; entity IDs and history stay
- [ ] #4 Output history, freshness and the Outputs tab treat shadow output writes as real writes; the shadow/writes route and audit still list the recorded external writes
- [ ] #5 Link protocol and integration updated with a compatible revision; docs/link.md, docs/api.md, docs/design.md describe the rule; tests cover output entities in shadow mode and a mode switch
<!-- AC:END -->
