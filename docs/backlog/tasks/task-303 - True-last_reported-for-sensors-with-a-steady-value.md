---
id: TASK-303
title: True last_reported for sensors with a steady value
status: Done
assignee: []
created_date: '2026-12-31 22:02'
updated_date: '2026-12-31 22:55'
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
- [x] #1 With the setting on, each read of a state by an agent shows the true last_reported of HA, also when the value did not change
- [x] #2 The setting is off by default. Off: hagent reads and shows the same times as before
- [x] #3 The time never moves back, and a newer time alone wakes no agent, makes no event and writes nothing to the database
- [x] #4 An older integration or a link that is down gives no error: the times are as before, and the settings page says why
- [x] #5 The work of the read in HA Core with 5,000 entities is measured and stated
- [x] #6 The guides of the agents and docs/link.md say what last_reported means with the setting on and off
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The integration reads the true last_reported from the State objects of HA and sends the changed times over the link (revision 28). The setting is off by default. In a run with a real Home Assistant and 5,000 entities, a steady entity was 2 to 3 s old after each refresh with the setting on. The read costs 15.5 ms of CPU in steps of 3.4 ms (medians). One review by another company's model, 1 MUST, fixed: one read at a time. Landed as 516adb94. Not live. Before anybody switches it on: the new climate programs must run live. A refresh of 30 s needs the app option states.report_refresh_seconds. Known: with the setting off, a reload after a reconnect keeps a later time that the cache has. After the switch goes off, a shown time stands still until the next change.
<!-- SECTION:FINAL_SUMMARY:END -->
