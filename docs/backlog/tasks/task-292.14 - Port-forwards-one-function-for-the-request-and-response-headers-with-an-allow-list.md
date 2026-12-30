---
id: TASK-292.14
title: >-
  Port forwards: one function for the request and response headers, with an
  allow list
status: To Do
assignee: []
created_date: '2026-12-30 04:47'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 486000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The A2A, `/apis`, webhook and agent page forwards each have their own header rules, and the rules differ.

Source: code review of 2026-12-30, finding F15. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 One function builds the headers of each forward from an allow list.
- [ ] #2 A redirect address of a peer never reaches the caller unchanged.
- [ ] #3 Each forward asks for an answer with no compression.
- [ ] #4 A machine cannot set a transport security header for the host of the UI.
<!-- AC:END -->
