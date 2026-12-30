---
id: TASK-293.18
title: 'Files panel: show the files of a version'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:52'
updated_date: '2026-12-30 20:06'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 535000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each operator who needs one file from yesterday, or who wants to see what a version holds before a revert.

Today: the choices are a full revert (stops the machine) or the export of the whole root file system as one tar. `machine/browse.py` reads only the running machine.

Size: medium.

Source: code review of 2026-12-30, feature S18. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The files routes take a version ID and show the folders and files of that version, with the limits of the running machine.
- [x] #2 A read never follows a link out of the snapshot root and never opens a special file.
- [x] #3 It works for a stopped machine.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "files"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The files panel shows the folders and files of a version, also for a stopped machine. It follows no link out of the version and opens no special file. Proof: test_snapshot_files.py, machineFilePanels.test.tsx. Not tried on a real Incus. On main in 160dee5b.
<!-- SECTION:FINAL_SUMMARY:END -->
