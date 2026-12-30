---
id: TASK-292.32
title: >-
  One function each for the secrets filter, the origin check and the peer link
  check
status: To Do
assignee: []
created_date: '2026-12-30 04:49'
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
- [ ] #1 Each route that returns stored text calls one filter function with a minimum length of a secret.
- [ ] #2 The UI, the login and the terminal use one origin check that also compares the scheme.
- [ ] #3 A2A and `/apis` use one link check, also after the body of the request.
<!-- AC:END -->
