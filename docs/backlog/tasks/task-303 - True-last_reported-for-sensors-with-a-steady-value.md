---
id: TASK-303
title: True last_reported for sensors with a steady value
status: In Progress
assignee: []
created_date: '2026-12-31 22:02'
updated_date: '2026-12-31 22:03'
labels:
  - app
  - integration
dependencies: []
priority: medium
ordinal: 563000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Home Assistant gives an old last_reported for an entity that reports the same value again, because get_states sends a cached text. So a live sensor with a steady value looks lost to each agent that checks its age. The integration can read the true time from the State objects in HA and send it over the link. Programs of an agent can depend on the present behaviour, so the operator decides when it starts.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With the setting on, each read of a state by an agent shows the true last_reported of HA, also when the value did not change
- [ ] #2 The setting is off by default. Off: hagent reads and shows the same times as before
- [ ] #3 The time never moves back, and a newer time alone wakes no agent, makes no event and writes nothing to the database
- [ ] #4 An older integration or a link that is down gives no error: the times are as before, and the settings page says why
- [ ] #5 The work of the read in HA Core with 5,000 entities is measured and stated
- [ ] #6 The guides of the agents and docs/link.md say what last_reported means with the setting on and off
<!-- AC:END -->
