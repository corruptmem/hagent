---
id: TASK-255.2
title: 'Backlog: archive the tasks of removed harnesses and strip the others'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-18 22:22'
updated_date: '2026-12-18 22:36'
labels:
  - machine
  - backlog
dependencies: []
parent_task_id: TASK-255
ordinal: 380000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Archive the open tasks that only concern the code harness, the pipeline harness or the knowledge stores. Remove the code and pipeline parts from the open tasks that stay. Done tasks stay as history.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 No open task has an acceptance criterion for a removed harness
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Archive the open tasks that only serve the code harness, the pipeline harness or the knowledge stores (list agreed with the operator).
2. Scan the open tasks for code, pipeline, knowledge, sandbox and HA app terms.
3. Edit the description, the acceptance criteria and a plan that names removed parts. Keep implementation notes and final summaries as history.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Archived: TASK-66, 140, 165, 196, 197, 213, 221, 231.6, 232 (comment on each). TASK-66.11 and 66.11.1 stay; a comment ties them to TASK-241 (the CLI cannot change a parent). Edited: 188, 210.12, 210.13 (plan), 231, 231.4 (plan), 241, 241.1, 241.4, 241.5 (plan), 241.7, 248.3, 248.4, 254.3 (reshaped to machine channel routes), 66.11.1. The archive removed links to archived tasks from TASK-198, 210.6 and 235. Check: a scan of the AC blocks of all open tasks finds no criterion for a removed harness.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Archived 9 open tasks of the removed harnesses and stripped code, pipeline, knowledge and HA app parts from 14 open tasks. Verified with a scan of the AC blocks of all open tasks.
<!-- SECTION:FINAL_SUMMARY:END -->
