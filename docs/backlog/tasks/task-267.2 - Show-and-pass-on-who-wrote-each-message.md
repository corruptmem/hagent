---
id: TASK-267.2
title: Show and pass on who wrote each message
status: Done
assignee:
  - '@builder'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-25 05:34'
labels:
  - people
  - machine
dependencies:
  - TASK-267.1
documentation:
  - docs/decisions/2026-12-25-identify-people-with-the-ha-login.md
parent_task_id: TASK-267
priority: high
type: feature
ordinal: 423000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Messages and answers have a user_id field, but the app has no verified user to put in it. The app takes the person from the session, never from the request body.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each operator message, answer, decision on a harness request and definition change records the person of the session
- [x] #2 A user_id in a request body cannot set another person
- [x] #3 The agent gets the ID and the name of the person in the inbox item and in GET /messages, and hagent-cli shows the name
- [x] #4 The chat shows the name of the person on each message; old messages with no person still show
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merged into main 2026-12-25 after the review of the lead. Not deployed. These actions do not record the person: on and off of an agent, unpin and Decline, the removal of an inbox item, and the settings. The criteria do not name them.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each message, answer, pin reply, decision, undo and definition version records the person of the session. No request body can set it. The agent gets user_id and user_name, hagent-cli shows the name, and the chat shows it. Each part of the check passed on main (2026-12-25); one web test ran out of time in the combined run on a full host and passed in the run after it. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
