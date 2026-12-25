---
id: TASK-267.5
title: Agents can address one person
status: Done
assignee:
  - '@builder'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-25 06:32'
labels:
  - people
  - machine
  - cli
dependencies:
  - TASK-267.4
documentation:
  - docs/decisions/2026-12-25-identify-people-with-the-ha-login.md
parent_task_id: TASK-267
priority: medium
type: feature
ordinal: 426000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent lists the people and names the receiver of a notice or a question. All people can still read the message.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A channel route lists the people with ID and name only
- [x] #2 A message can name one or more people; only they get the notice, and a message with no name works as before
- [x] #3 An unknown person gives a stable error and sends nothing
- [x] #4 hagent-cli has a command and an option for both, and its route test passes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merged into main 2026-12-25 after the review of the lead. Not deployed. Decision of the lead: a service of pin_notify gets no notice of a message with named people, also when it is the phone of a named person. The agent gets no_target and the chat says it. To fix it, add the person to the users of pin_notify, or let the person turn on Web Push. Check this setting at the deployment.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
An agent lists the signed-in people (GET /people, hagent-cli person list) and names the receivers of a notice (field to, --to). Only these people get the notice, also after a later pin. An unknown person gives person_not_found and sends nothing. The chat shows for whom a message is. All people can read and answer each message. Verified by test_message_people.py, 15 broken copies that each fail a test, and a green full check on main (2026-12-25). Not tested on a real phone. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
