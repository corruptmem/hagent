---
id: TASK-286
title: 'Default agent: stop a shell command at the deadline of its turn'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 00:39'
labels:
  - machine
dependencies: []
priority: high
type: bug
ordinal: 465000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When an invocation of the default agent passes its deadline, the turn ends, but a shell command of that turn can keep running in the machine. test_an_invocation_stops_at_its_deadline shows this in about 1 of 3 runs. The command then uses memory and CPU and can still change things. The operator approved the fix and the release of the image v1.2.1 on 2026-12-30.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 When the deadline of an invocation passes, its shell command and the children of the command end, also when the deadline comes while the command starts
- [ ] #2 A stop by the operator and a shutdown of the agent end the command in the same way
- [ ] #3 Tests force the race on purpose, and test_an_invocation_stops_at_its_deadline passes 50 times in a row on a busy computer
- [ ] #4 The image default-template-v1.2.1 is released and new agents use it
<!-- AC:END -->
