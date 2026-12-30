---
id: TASK-292.32
title: >-
  One function each for the secrets filter, the origin check and the peer link
  check
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 20:27'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 504000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The same check exists in several copies, and the copies differ.

Source: code review of 2026-12-30, findings F47, F49, F59, D7. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each route that returns stored text calls one filter function with a minimum length of a secret.
- [x] #2 The UI, the login and the terminal use one origin check that also compares the scheme.
- [x] #3 A2A and `/apis` use one link check, also after the body of the request.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "edge"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
One filter for secrets (now also for the machine logs and the notes), one origin check with the scheme, and one link check, also after the body. On main in 1cabcc33.
<!-- SECTION:FINAL_SUMMARY:END -->
