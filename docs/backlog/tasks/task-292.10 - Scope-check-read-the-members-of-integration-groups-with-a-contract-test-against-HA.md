---
id: TASK-292.10
title: >-
  Scope check: read the members of integration groups, with a contract test
  against HA
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 17:47'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 482000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
HA names the members of some groups in the attribute `group_entities`. The scope check must know each member attribute and target key of HA.

Source: code review of 2026-12-30, findings F11, D5. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A call on a group with a member outside the scope is denied for each member attribute, and HA gets no command.
- [x] #2 The permission matrix test has a case for each attribute.
- [x] #3 A test in the integration project fails when the installed HA package has a member attribute or a target key that the app does not handle.
- [x] #4 `docs/design.md` section 8 names the limit that stays.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "scope"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The scope check reads all member attributes of groups and refuses target keys that it does not know. A contract test compares them with HA 2026.10.4 and 2026.11.1. Joined media players stay a documented limit. Reviewed by a model of another company. On main as f972fa5e; the full check passed (7181 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
