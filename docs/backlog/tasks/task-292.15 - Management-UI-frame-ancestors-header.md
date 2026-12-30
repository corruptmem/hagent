---
id: TASK-292.15
title: 'Management UI: frame-ancestors header'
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
ordinal: 487000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The login pages have this header. The index page and the API do not.

Source: code review of 2026-12-30, finding F16. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The index page and the API answers carry `Content-Security-Policy: frame-ancestors 'self'`.
- [ ] #2 The agent pages in their sandbox frames still load (a web test).
<!-- AC:END -->
