---
id: TASK-141
title: State-change deliveries carry last_updated and last_reported
status: To Do
assignee: []
created_date: '2026-12-04 12:28'
labels:
  - app
  - scheduler
dependencies: []
priority: medium
ordinal: 184000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Event deliveries of state_changed to agents keep only state, attributes and last_changed of old_state and new_state (scheduler/component.py _slim). An agent cannot tell an attribute-only update or a same-value report from a value change, and cannot merge event times with state reads (the HA tools already return last_updated and last_reported, TASK-41). A live code agent asked for new_state.last_updated. Add both times to each state in the delivery, so the event payload matches the state reads.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each old_state and new_state in a state_changed delivery has last_changed, last_updated and last_reported (last_reported falls back to last_updated when HA omits it, as in the state cache)
- [ ] #2 A missing old_state or new_state stays null
- [ ] #3 Rule, pipeline and backtest event paths that build the same payload give the same fields, or the task notes why they differ
- [ ] #4 The hagent client types and docs (docs/api.md, docs/design.md, client docs) describe the new fields
- [ ] #5 Tests cover the payload fields and the fallback
<!-- AC:END -->
