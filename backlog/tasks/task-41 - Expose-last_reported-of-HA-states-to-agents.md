---
id: TASK-41
title: Expose last_reported of HA states to agents
status: To Do
assignee: []
created_date: '2026-11-22 12:52'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 44000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
HA records last_reported each time an entity reports, also when the value stays the same. hagent's state cache and HA tools give agents only last_changed and last_updated, which move only when the value or attributes change. A sensor that reports on change only (most room thermometers) then looks stale after a quiet hour, and an agent cannot tell a live but steady sensor from a dead one that still shows its old value. Keep last_reported in the state cache (from the initial state load, state_changed events and HA state_reported events) and return it from the HA read tools and wherever agents see entity states.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The state cache stores last_reported for each entity: from the initial load, from state_changed events, and from state_reported events (a report with an unchanged value updates only last_reported); an older event never moves it back
- [ ] #2 ha.get_state, ha.find_entities (where it returns states) and the input values shown to agents include last_reported; docs/api.md and docs/design.md describe the three timestamps and when to use each
- [ ] #3 Rule templates can read last_reported (for example states.<entity>.last_reported) in the sandboxed template environment, with a test
- [ ] #4 The subscription and scheduler logic is unchanged: state_reported events do not trigger subscriptions or count as changes
- [ ] #5 Tests with a fake HA cover the load, both event kinds, ordering, and the tool output; an out-of-scope entity still never reaches the agent
<!-- AC:END -->
