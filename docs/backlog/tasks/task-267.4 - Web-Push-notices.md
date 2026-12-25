---
id: TASK-267.4
title: Web Push notices
status: Done
assignee:
  - '@builder'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-25 06:02'
labels:
  - people
  - web
dependencies:
  - TASK-267.2
  - TASK-267.3
documentation:
  - docs/decisions/2026-12-25-identify-people-with-the-ha-login.md
parent_task_id: TASK-267
priority: high
type: feature
ordinal: 425000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A notice of an agent reaches the installed web app of a person. HA notifications stay for critical notices and for a person with no Web Push device.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A person turns notices on and off for each device, and can send a test notice
- [x] #2 A tap on a notice opens the message in the app
- [x] #3 A critical notice still goes through HA, with the existing critical permission
- [x] #4 A person gets one notice for each message on a device, not one of each path
- [x] #5 The app removes a device that the push service reports as gone, and ends the notices of a person who signs out or loses access
- [x] #6 The message shows whether the notice went out, and to whom
- [x] #7 Tests need no push service
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merged into main 2026-12-25 after the review of the lead. Not deployed. Not tested on a phone or with a real push service. Known: with Web Push only on a tablet that names itself an iPad or Android, the phone gets no normal notice through HA. The notices of a device end after 30 days with no use, because the session ends.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A person turns Web Push notices on for each device, sends a test, and opens the message with a tap. The chat shows who got the notice. A phone or tablet with Web Push replaces the normal HA notice of the person; a computer does not. A critical notice goes through HA. Verified by test_push.py, push.test.tsx, 13 removed security rules that each make a test fail, and a green full check on main (2026-12-25). No real phone and no real push service ran. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
