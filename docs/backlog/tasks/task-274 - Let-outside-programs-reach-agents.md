---
id: TASK-274
title: Let outside programs reach agents
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-26 03:26'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 441000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Programs outside hagent (Claude Code, scripts, other agents) have no good way in: the HTTP API needs a browser session, and an HA token gives far more than one message. A person gives each program its own access: which agents, and what it can do. The access never has the rights of the operator.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each subtask is done and an independent security review found no open serious fault
<!-- AC:END -->
