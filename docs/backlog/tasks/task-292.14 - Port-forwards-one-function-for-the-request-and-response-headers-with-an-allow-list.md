---
id: TASK-292.14
title: >-
  Port forwards: one function for the request and response headers, with an
  allow list
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:47'
updated_date: '2026-12-30 20:27'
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
- [x] #1 A redirect address of a peer never reaches the caller unchanged.
- [x] #2 Each forward asks for an answer with no compression.
- [x] #3 A machine cannot set a transport security header for the host of the UI.
- [x] #4 One function builds the headers of each forward: answers by an allow list, requests by one rule that drops the headers of a proxy (decision: a partner names its own headers).
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "edge"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
One function builds the headers of each forward. Answers use an allow list. Requests keep the headers of a partner and lose those that only a proxy may set. Proof: test_port_headers.py. Reviewed by a model of another company. On main in 1cabcc33.
<!-- SECTION:FINAL_SUMMARY:END -->
