---
id: TASK-292.24
title: 'Invocations: concurrency modes that match the machine harness'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 16:20'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 496000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The modes come from a removed harness. `single` never refuses, `restart` can lose the end of an invocation, and the coalesce fields do nothing.

Source: code review of 2026-12-30, findings F26, F27, F67, D8. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 In mode `restart`, a burst of 3 invocations ends each cancelled one with the status `cancelled` and a listener call.
- [ ] #2 The definition of a machine agent has a limit of unanswered items and a rule for one more item (refuse, or replace the oldest).
- [ ] #3 The old modes and the coalesce fields map to these fields, or the definition refuses them.
- [ ] #4 `docs/design.md` section 9.6 and `docs/api.md` describe what the machine harness does.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "router"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
