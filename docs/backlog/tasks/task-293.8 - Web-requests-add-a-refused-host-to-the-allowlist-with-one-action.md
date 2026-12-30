---
id: TASK-293.8
title: 'Web requests: add a refused host to the allowlist with one action'
status: To Do
assignee: []
created_date: '2026-12-30 04:51'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: medium
type: feature
ordinal: 525000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each operator, when a program of an agent fails because a host is not on the list and the agent filed no request.

Today: the report panel shows the refused record with host and port (`components/web/src/harnesses/machine/WebRequests.tsx`). The operator types the list by hand in the permissions panel. Nothing leads from a record to the list.

Size: small.

Source: code review of 2026-12-30, feature S8. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A `not_listed` record with a host has an action that adds exactly `host:port` to `machine.egress` through the normal definition save.
- [ ] #2 The action shows the entry and asks for a confirmation. It never offers `*.domain`.
- [ ] #3 A record with no host, or with the result `address` or `many_addresses`, has no action.
<!-- AC:END -->
