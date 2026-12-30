---
id: TASK-293.19
title: 'Chat: tell the operator when the agent service fails at its start'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:52'
updated_date: '2026-12-30 17:44'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 536000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: an operator after the agent changed its own program or its settings file and the service does not start (see the finding on `settings.env`).

Today: the journal in the machine panel, and the `inbox_not_read` warning after some time.

Size: small.

Source: code review of 2026-12-30, feature S19. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 When the unit of the agent fails N times after a machine start, the chat shows one notice with the last lines of the journal.
- [ ] #2 The notice goes away when the agent reads its inbox again.
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The work is part of TASK-295.3 (agentd).
<!-- SECTION:NOTES:END -->
