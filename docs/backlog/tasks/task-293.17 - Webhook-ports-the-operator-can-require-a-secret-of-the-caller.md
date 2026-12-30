---
id: TASK-293.17
title: 'Webhook ports: the operator can require a secret of the caller'
status: Done
assignee: []
created_date: '2026-12-30 04:52'
updated_date: '2026-12-30 23:19'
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
- [x] #1 The opt-in can hold a secret and the way to send it: a header with the value, or an HMAC-SHA256 header over the body.
- [x] #2 A call without it answers 404 before the rate count, and makes a record.
- [x] #3 The secret never goes into the machine, a log or an answer of the API.
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The operator can require a secret for a webhook port: a header with the secret, or an HMAC-SHA256 of the body. A call without it answers 404 and makes a record. The app makes the secret and shows it one time; an own secret of a service is not possible yet. The export leaves the secret out, and such a port waits for the operator after a restore. A downgrade needs the revert file. On main in 8e9d55b8.
<!-- SECTION:FINAL_SUMMARY:END -->
