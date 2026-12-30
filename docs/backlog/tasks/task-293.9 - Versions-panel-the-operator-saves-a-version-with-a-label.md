---
id: TASK-293.9
title: 'Versions panel: the operator saves a version with a label'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 20:06'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 526000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each operator before a risky step that is no definition change: a change in the terminal panel, an update of packages, or a message that asks the agent for a large change.

Today: `machine/version_api.py:60-67` has list, revert, delete, export and unmount, and no save. Only the agent, the daily task and a definition change save a version.

Size: small.

Source: code review of 2026-12-30, feature S9. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 `POST api/agents/{id}/machine/versions` with an optional label saves a version with the reason `operator`, under the agent lock.
- [x] #2 The retention keeps a fixed number of them and never removes the newest one.
- [x] #3 The versions panel has the control and shows the new version with its label.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "files"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The operator saves a version with a label in the versions panel. A fixed number of these stays, and the newest one never goes. One function decides each removal; a save replaces an older version only after it is confirmed, and versions in use are protected. A property test with random sequences found all seven errors put in on purpose. Two reviews by a model of another company. Not tried on a real Incus. On main in 160dee5b.
<!-- SECTION:FINAL_SUMMARY:END -->
