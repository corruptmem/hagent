---
id: TASK-241.3
title: 'Machine channel: read HA long-term statistics in the read scope'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-12 18:34'
updated_date: '2026-12-12 18:34'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 352000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent can call ha.get_statistics (HA long-term statistics, recorder/statistics_during_period). The machine channel refuses the WebSocket statistics commands (design-machine.md section 5.2), so the runner gives no_machine_equivalent. A ported repository that reads statistics then falls back to other data in silence and does not behave as the live agent. Add a statistics read to the channel, with the read-scope check, and map ha.get_statistics to it in the runner.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The channel gives HA long-term statistics for statistic IDs in the read scope, with the same arguments and result shape as the code-harness tool ha.get_statistics
- [ ] #2 A statistic ID outside the read scope is refused and never reaches HA; a test proves it
- [ ] #3 The runner maps ha.get_statistics to the channel path; a runner test covers it
- [ ] #4 docs/design-machine.md section 5.2 and section 20.10 match the code
<!-- AC:END -->
