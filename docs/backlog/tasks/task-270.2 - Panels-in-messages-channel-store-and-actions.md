---
id: TASK-270.2
title: 'Panels in messages: channel, store and actions'
status: Done
assignee: []
created_date: '2026-12-25 21:45'
updated_date: '2027-01-01 03:53'
labels:
  - machine
dependencies:
  - TASK-270.1
documentation:
  - docs/decisions/2026-12-25-show-agent-panels-in-the-chat-with-a2ui.md
parent_task_id: TASK-270
priority: medium
type: feature
ordinal: 436000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A message carries a panel and the agent can update it. An action of a person becomes an inbox item. A panel gives the agent no new right.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An agent posts and updates a panel through the channel and hagent-cli; a bad or too large panel fails with a clear error
- [x] #2 An action makes one inbox item with the person, the panel and the values, in the inbox that the panel names
- [x] #3 Plain text goes with each panel, and a notice uses it
- [x] #4 An action works only for a panel of that agent, and a changed or closed panel refuses an old action; tests prove it
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A message can carry an A2UI panel. The app checks each panel and its limits itself, keeps it with the message, and lets the agent change only the data or replace the panel. A press makes one inbox item with the person, the values, and the data revision that the person saw and the present one. An independent review found 4 faults; all are fixed. Landed as 4c22238c. Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
