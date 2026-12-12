---
id: TASK-210.44
title: 'Machine ports: follow-ups of TASK-210.6'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-12 03:49'
updated_date: '2026-12-12 03:51'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
priority: low
ordinal: 349000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Parts that TASK-210.6 left out: (1) the /subscriptions panel has no rows for peer messages and webhooks; (2) a peer message from a code or pipeline agent to a machine agent with an a2a port arrives as an inbox item, not as SendMessage on the port; (3) WebSocket upgrades do not pass on ui and api ports; (4) the description in GET /agents is null, because the definition has no description field; (5) the webhook rate is in memory, so a restart resets it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The /subscriptions panel shows peer messages and webhooks as wake sources
- [ ] #2 A peer message to a machine agent with an a2a port arrives as SendMessage on the port (test)
- [ ] #3 Each other item is built or closed with a reason in the notes
<!-- AC:END -->
