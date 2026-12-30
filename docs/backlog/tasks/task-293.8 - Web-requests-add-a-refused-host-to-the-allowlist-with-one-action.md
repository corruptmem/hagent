---
id: TASK-293.8
title: 'Web requests: add a refused host to the allowlist with one action'
status: Done
assignee: []
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 23:02'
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
- [x] #1 A `not_listed` record with a host has an action that adds exactly `host:port` to `machine.egress` through the normal definition save.
- [x] #2 The action shows the entry and asks for a confirmation. It never offers `*.domain`.
- [x] #3 A record with no host, or with the result `address` or `many_addresses`, has no action.
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A refused host in the web requests has the action Allow. It shows the exact host and port, asks, and saves the definition in the normal way. A small follow-up for hosts with an end time comes after TASK-293.16. On main in 74a3f102.
<!-- SECTION:FINAL_SUMMARY:END -->
