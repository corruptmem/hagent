---
id: TASK-293.17
title: 'Webhook ports: the operator can require a secret of the caller'
status: To Do
assignee: []
created_date: '2026-12-30 04:52'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 534000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each agent with a webhook (a Git host, a cloud service). The route needs no login, by design.

Today: `machine/hooks.py` checks the opt-in, the methods, the path prefix and 60 calls in 60 s. Each permitted address can call the hook. A wrong caller uses up the 60 calls and reaches the code of the agent.

Size: small to medium.

Source: code review of 2026-12-30, feature S17. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The opt-in can hold a secret and the way to send it: a header with the value, or an HMAC-SHA256 header over the body.
- [ ] #2 A call without it answers 404 before the rate count, and makes a record.
- [ ] #3 The secret never goes into the machine, a log or an answer of the API.
<!-- AC:END -->
