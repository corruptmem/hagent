---
id: TASK-241.8
title: 'Runner: event triggers with no debounce (own writes without the 1 s wait)'
status: To Do
assignee: []
created_date: '2026-12-16 01:08'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 371000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The code-agent runner refuses debounce_seconds below 1 s for a repository with event triggers (MIN_EVENT_DEBOUNCE). The reason: HA sends the state change of a service call before the call answer, so the child decides own at the end of the debounce. A code agent can have event triggers with debounce 0 and a latency target below 1 s (for example presence to light outputs: median < 200 ms). The runner must allow this and keep own-write detection correct.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A repository with event triggers can run with debounce_seconds 0 (configuration and trigger spec); --check and the child start accept it
- [ ] #2 With no service call or output write of the repository in flight, an event change is delivered without delay
- [ ] #3 While a call or write of the repository is in flight, the child holds the changes until its answer (bounded wait), then decides own as now; tests cover a change that arrives before the answer
- [ ] #4 design-machine section 20.3 and the runner docs describe the rule; tests for the latency path and the own path
<!-- AC:END -->
