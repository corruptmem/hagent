---
id: TASK-210.17
title: 'Machine channel: harness requests (HA scope requests with operator approval)'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 01:38'
updated_date: '2026-12-10 05:01'
labels:
  - machine
  - security
dependencies:
  - TASK-210.15
  - TASK-210.16
parent_task_id: TASK-210
ordinal: 297000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the harness request interface of ADR docs/decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md as the spec (TASK-210.15) gives it. The agent requests a change of its limits, first read or service access to HA entities, with a reason. The outer shell owns the request; the chat shows it as a message with Approve and Deny; an approval changes the HA scope of the agent definition through the app (a new definition version), never through the agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The agent requests HA read or service scope with a reason; the operator sees it in the chat with Approve and Deny (test)
- [ ] #2 Approve changes the scope through a new definition version and the agent gets the decision in its inbox; Deny changes nothing (test)
- [ ] #3 A request outside the allowed kinds, or past a runaway limit of open requests, fails with a clear error; no request reaches HA (test)
<!-- AC:END -->
