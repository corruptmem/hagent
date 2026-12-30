---
id: TASK-292.9
title: 'Repository mirror: accept a repository with more than one pack'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 17:46'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 481000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The mirror checks each Git pack alone and in name order. A repository with two packs, for example after `git gc`, then fails at each sync. The push to the remote of the operator stops too.

Source: code review of 2026-12-30, finding F10. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 `Mirror.sync` passes for a repository with two packs in each order of the pack names (a test makes both orders).
- [x] #2 A repository after `git gc` with a cruft pack syncs.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "files"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The mirror checks each object of a pack with index-pack --fsck-objects, and the fetch checks the links of main. Tests: two packs in both orders, a cruft pack after git gc, a missing and a corrupt object. Reviewed by a model of another company. On main as f972fa5e; the full check passed (7181 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
