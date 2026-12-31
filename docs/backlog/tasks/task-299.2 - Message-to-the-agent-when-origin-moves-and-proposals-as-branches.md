---
id: TASK-299.2
title: 'Message to the agent when origin moves, and proposals as branches'
status: To Do
assignee: []
created_date: '2026-12-31 13:38'
labels: []
dependencies:
  - TASK-299.1
parent_task_id: TASK-299
priority: high
ordinal: 557000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent hears about new commits, and takes the proposals of connected programs with the same git commands.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 When main of the remote moves by another writer, the agent gets one inbox message with the new commits. Its own push gives no message. Many commits in a short time give one message
- [ ] #2 Commit texts in the message are marked as data, not as instructions
- [ ] #3 An open proposal is a branch of origin. A merge that the agent pushes closes it as merged. Decline with a reason still works
- [ ] #4 The bundle commands of today keep working for agents that use them
- [ ] #5 The skills and the instructions of the default agent describe the way with origin, and the default agent sets up origin for /srv/agent
<!-- AC:END -->
