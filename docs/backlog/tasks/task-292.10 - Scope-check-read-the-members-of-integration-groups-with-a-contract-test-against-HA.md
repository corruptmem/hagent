---
id: TASK-292.10
title: >-
  Scope check: read the members of integration groups, with a contract test
  against HA
status: To Do
assignee: []
created_date: '2026-12-30 04:46'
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
- [ ] #1 A call on a group with a member outside the scope is denied for each member attribute, and HA gets no command.
- [ ] #2 The permission matrix test has a case for each attribute.
- [ ] #3 A test in the integration project fails when the installed HA package has a member attribute or a target key that the app does not handle.
- [ ] #4 `docs/design.md` section 8 names the limit that stays.
<!-- AC:END -->
