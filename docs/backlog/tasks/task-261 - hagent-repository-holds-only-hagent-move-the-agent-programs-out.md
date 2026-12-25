---
id: TASK-261
title: 'hagent repository holds only hagent: move the agent programs out'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-23 01:36'
updated_date: '2026-12-25 21:06'
labels:
  - machine
  - cleanup
dependencies: []
priority: high
ordinal: 391000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision of 2026-12-23: this repository holds only the app, the HA integration, a plain machine image and the documented channel API. No program that runs as an agent stays here. The default agent (hagent_agent) and the channel library (hagent_machine) move to a public template repository, hagent-default-template. The code-agent runner (hagent_runner) and the client library hagent (client/) were a bridge for the Climate and Occupancy agents. Each of these two agents gets its own copy in its own repository, also of the default agent, which answers its chat. This replaces the part of the ADR of 2026-12-18 that keeps the runner and the client library. New machines may reach PyPI in general.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No agent program, runner or client library is in this repository
- [ ] #2 A new machine agent starts from hagent-default-template by default
- [ ] #3 Climate and Occupancy run with no file from the machine image runtime folder /usr/local/lib/hagent-agent
- [x] #4 An ADR records the decision and replaces the affected part of the ADR of 2026-12-18
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-25 backlog review at 6339f742. Criterion 4: ADR 2026-12-23 records the decision, and the ADR of 2026-12-18 names the part that it replaces.
<!-- SECTION:NOTES:END -->
