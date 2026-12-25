---
id: TASK-268.1
title: Record and show the content of A2A traffic
status: Done
assignee:
  - '@builder'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-25 04:25'
labels:
  - peers
  - web
dependencies: []
documentation:
  - docs/decisions/2026-12-25-let-agents-talk-in-rooms.md
parent_task_id: TASK-268
priority: high
type: feature
ordinal: 428000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
machine_port_calls records an A2A call with no content. A message to an agent with no a2a port is visible only in the inbox of the receiver. The operator needs one view of what two agents send.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The app records the request and the answer of each forwarded A2A call, also for a stream and for a call that fails
- [x] #2 A record does not delay or change the call, and a fault of the record does not fail it
- [x] #3 A body above the size limit is cut and marked; known secrets are removed; the retention deletes old content
- [x] #4 The UI shows the messages of two agents as one read-only thread, for both ways of delivery, on a phone too
- [x] #5 Calls from before this change show with their metadata only
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app records the request and the answer of each A2A message in machine_call_bodies, with secrets removed, 64 KiB for each side and 30 days of retention. The panel /peers shows the messages of two agents as one read-only thread, for both ways of delivery. Old calls to an a2a port show metadata only; old inbox messages show the text that the app already had. Verified by 145 related tests, seven mutations of the security rules, screenshots at 390 and 1440 px, and a green full check on main (2026-12-25). Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
