---
id: TASK-293.20
title: 'Export and restore: take the machines along'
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
ordinal: 537000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each operator who moves the install to a new host, or who loses the host and has only the export. Today each machine agent starts on the new host with an empty machine; the code, the data and the versions of the agent are lost.

Today: `deploy/standalone/README.md:405-407`: "The export does not hold the machines. ... No tool of hagent moves a machine to another host yet."

Size: large.

Source: code review of 2026-12-30, feature S20. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 `python -m hagent_app.backup export --machines` adds, for each machine agent, the root file system of one new version.
- [x] #2 The restore makes each machine again from that file system before the first start of the agent.
- [x] #3 A machine whose export fails is named, and the rest of the export stays valid.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "files"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The export takes the file system of each machine with --machines, and the restore makes the machines again before the first start. A machine that fails is named and the rest stays valid (exit status 3). The export refuses the app of another data folder. Proof: test_backup_machines.py. Not tried on a real Incus: do this before anybody depends on it. On main in 160dee5b.
<!-- SECTION:FINAL_SUMMARY:END -->
