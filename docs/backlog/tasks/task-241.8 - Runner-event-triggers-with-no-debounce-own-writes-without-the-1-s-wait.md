---
id: TASK-241.8
title: 'Runner: event triggers with no debounce (own writes without the 1 s wait)'
status: Done
assignee: []
created_date: '2026-12-16 01:08'
updated_date: '2026-12-31 02:56'
labels:
  - machine
  - observing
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
- [x] #1 A repository with event triggers can run with debounce_seconds 0 (configuration and trigger spec); --check and the child start accept it
- [x] #2 With no service call or output write of the repository in flight, an event change is delivered without delay
- [x] #3 While a call or write of the repository is in flight, the child holds the changes until its answer (bounded wait), then decides own as now; tests cover a change that arrives before the answer
- [x] #4 design-machine section 20.3 and the runner docs describe the rule; tests for the latency path and the own path
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. OwnContexts counts service calls and output writes in flight (WebSocket call, output values, testing record); the context ID goes in before the count drops; idle listeners run when the count reaches 0.
2. EventTriggers: debounce 0 delivers inside feed when nothing is in flight; at the end of a debounce with a write in flight, the trigger holds its changes until idle or a 2 s limit, then decides own.
3. Remove MIN_EVENT_DEBOUNCE and check_debounce (child and supervisor).
4. Tests: latency path (no timer), own path with a change before the answer, bounded wait, transport in-flight count, plan accepts 0.
5. design-machine 20.3, 20.7, 20.10; changes/TASK-241.8.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built an in-flight count in OwnContexts (transport.py). A WebSocket service call, an output value write and a testing record count as in flight until the answer. The context ID goes into the set before the count drops, also on a failure. EventTriggers (triggers.py) delivers inside feed when the debounce is 0 and no write is in flight. At the end of a debounce with a write in flight, the trigger holds its changes. The end of the last write (on_idle, release) delivers them, or the hold ends after OWN_WAIT = 2 s. feed never waits: it runs on the WebSocket reader thread, which also reads the call answers. Removed MIN_EVENT_DEBOUNCE and check_debounce (child and supervisor). Default debounce_seconds stays 5 s. Tests in machine-agent/tests/test_runner.py: delivery inside feed with no timer (under 50 ms), a state change before the call answer (own, dropped without include_own_writes), an output write in flight, the bounded wait, a debounce above 0 with a call in flight, a failed call, plan accepts 0. Updated design-machine 20.3, 20.7, 20.10 and added changes/TASK-241.8.md. Not deployed; not measured on a live machine.

Merged bafdc1fe; image version 9 (d3534443). Full check passed (app 8226, frontend 1182, machine-agent 335, integration 133+21). Image 9 built on the VM and put into the Occupancy machine (2026-12-16). Live since 02:23 UTC with debounce_seconds 0: first sample sensor change to output 215 ms end to end. AC latency target not yet measured over a day; stays In Progress.

2026-12-25 backlog review at 6339f742. Criteria 1 to 3: test_runner.py (debounce_zero_is_accepted_with_event_triggers, debounce_zero_delivers_inside_feed, change_before_the_answer_is_own_with_debounce_zero, hold_ends_after_the_bounded_wait). Criterion 4: design-machine.md section 20.3. The task stays In Progress, because the note of the merge asks for the latency over one day on the live machine.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
All criteria are proven, and it is live since 2026-12-16 (first sample 215 ms from sensor change to output). The latency over one day was not measured.
<!-- SECTION:FINAL_SUMMARY:END -->
