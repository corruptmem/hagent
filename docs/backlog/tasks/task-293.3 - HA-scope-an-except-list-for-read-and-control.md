---
id: TASK-293.3
title: 'HA scope: an except list for read and control'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 18:55'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: medium
type: feature
ordinal: 520000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: an operator who gives an agent an area, a floor, a label or a domain, and wants to keep some entities out (a lock, an alarm panel, a garage door in the same room).

Today: a scope only adds (`agents/definition.py`, `HAScope`: `all`, `entities`, `devices`, `areas`, `floors`, `labels`, `domains`). The operator must list each entity by ID, and then a new device of the area is not in the scope.

Size: medium.

Source: code review of 2026-12-30, feature S3. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 `tools.ha.read` and `tools.ha.control` accept an except part (entities, devices, labels, domains). A definition with no except part behaves as today.
- [x] #2 An entity of the except part is refused as a target, as an entity in the service data and as a group member.
- [x] #3 `GET /self/scope` and the permissions panel show the scope after the exceptions.
- [x] #4 The permission matrix test covers each way into a scope together with an exception.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "scope"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Read and Control rules can have exceptions (entities, devices, labels, domains) that win over each other way into the scope; the permissions panel edits them. Not live yet. Reviewed by a model of another company. On main as c475fa16 with the full check.
<!-- SECTION:FINAL_SUMMARY:END -->
