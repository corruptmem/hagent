---
id: TASK-293.14
title: List the sessions and end one
status: Done
assignee: []
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 23:18'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 531000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: a person who lost a phone, or an operator who wants one device out.

Today: `POST api/logout` ends only the session of the calling browser (`login/component.py:440-448`). `login/sessions.py` has no list. The other ways are to turn the HA user off, or to wait 30 days.

Size: small.

Source: code review of 2026-12-30, feature S14. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 `GET api/sessions` gives each session: person, device name, start, last use, "this browser". No cookie value and no hash.
- [x] #2 `DELETE api/sessions/{id}` ends one and closes its streams.
- [x] #3 Settings > Account shows the list.
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Settings > Account lists the login sessions with person, device, start and last use, and ends one with its open streams. On main in 8e9d55b8.
<!-- SECTION:FINAL_SUMMARY:END -->
