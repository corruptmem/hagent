---
id: TASK-267
title: 'People: HA login, phone app and direct notices'
status: In Progress
assignee:
  - '@lead'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-25 03:19'
labels:
  - people
  - web
dependencies: []
documentation:
  - docs/decisions/2026-12-25-identify-people-with-the-ha-login.md
priority: high
type: feature
ordinal: 421000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
People talk to agents directly from a phone, and an agent knows who speaks. HA is the identity provider. The management UI becomes an installable web app with Web Push. All people are operators: there are no roles. The ADR holds the decision.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A person signs in with HA on a phone, chats with an agent, and gets a notice of that agent that opens the message
- [ ] #2 An agent can tell two people apart and can send a notice to one of them
<!-- AC:END -->
