---
id: TASK-293.16
title: 'Egress: entries that end by themselves'
status: To Do
assignee: []
created_date: '2026-12-30 04:51'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 533000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each operator who approves a host that an agent needs one time (an install, one download). Today each approval stays for ever, so lists only grow.

Today: an entry is `host:port` or `*.domain:port` with no time (`common/egress_hosts.py`). The approval of an `egress` request adds it for good.

Size: medium.

Source: code review of 2026-12-30, feature S16. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An entry can have an end time. After it, the proxy refuses the host and closes its open connections.
- [ ] #2 The approval of an `egress` request offers "1 hour", "1 day" and "always".
- [ ] #3 An ended entry shows as ended, and the operator can renew or remove it.
<!-- AC:END -->
