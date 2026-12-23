---
id: TASK-233
title: 'Triggers view: show why a trigger gets no events'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 18:23'
updated_date: '2026-12-11 23:49'
labels:
  - ui
dependencies: []
priority: low
ordinal: 326000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When HA refuses the event type of a trigger (TASK-210.31), the last event of the trigger has the outcome denied and the detail 'ha_refused: ...'. The Triggers view shows only denied (<event type>), so it looks the same as a scope denial. The API has the reason.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The Triggers view shows in plain words that Home Assistant refuses the event type, with the reason
- [x] #2 A scope denial has a different text (front-end test for both)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Put the texts of a denied event in help.ts: Home Assistant refused the event type, the scope does not permit the event, the app did not know the registry.
2. Show them in the shared Triggers component (table and card). All harnesses use it. The text of HA and of the agent goes through visible.
3. Test each text, for a code agent and a machine agent. Add both cases to the screenshot harness and look at the screenshots.
4. Update docs/api.md and docs/design-machine.md where they describe the view, and add a fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The shared Triggers component shows a denied event in three lines: what happened, the reason, and what the operator can do. Each harness uses this component: the chat view of code and pipeline agents, and the Subscriptions panel of machine agents.
- ha_refused: Home Assistant refused the event type, with the reason of HA.
- A code of the scope check: the scope does not permit the event. Known codes have plain words.
- registry_unavailable has its own text. It is not a scope denial: the app could not check the scope.
The reason, the event type and the entity ID go through visible().
The test covers each text for the three kinds. The screenshot harness has both cases.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The Triggers view says why a trigger got no event: HA refused the event type (with its reason) or the scope denied it, each with its own text and next step. Front-end tests for each case. Released to the VM on 2026-12-11 (bbbf4e35, full check green: 7551 app tests, 1027 frontend, integration, machine agent).
<!-- SECTION:FINAL_SUMMARY:END -->
