---
id: TASK-292.19
title: 'App start: refuse a database from a newer version'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:47'
updated_date: '2026-12-30 18:23'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 491000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An older app version opens a migrated database with no error and then works on a schema that it does not know.

Source: code review of 2026-12-30, finding F20. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The start on a database with an unknown migration version ends with an error that names the version and the way back.
- [x] #2 A migration that a parallel branch added (a known file, a lower version) still applies.
- [x] #3 The update section of the install guide states the behaviour.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "life"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app refuses a database with a migration that it does not know, and the error names the version and the way back. A lower version of a parallel branch still applies. Reviewed by a model of another company. On main as 3fb2dd99 with the full check. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
