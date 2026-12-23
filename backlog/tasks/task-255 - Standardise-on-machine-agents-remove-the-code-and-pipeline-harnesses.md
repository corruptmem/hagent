---
id: TASK-255
title: 'Standardise on machine agents: remove the code and pipeline harnesses'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-18 22:21'
updated_date: '2026-12-23 01:37'
labels:
  - machine
  - cleanup
dependencies: []
priority: high
type: chore
ordinal: 378000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-18 that hagent runs machine agents only. All live agents run as machine agents on the VM install. The code harness, the pipeline harness, the knowledge stores and the HA app (add-on) packaging go. The HA app install stays at 0.6.0 until the operator removes it.

These parts stay, because machine agents use them: the machine harness, the code-agent runner (machine-agent/hagent_runner), the client library hagent (client/) and the repository format of agent.toml and handle(), repository push (repos/, github/), the router, the scheduler, outputs, pins, skills, providers and metering, the HA integration and the link.

A removal must not break a load of a database that holds rows of a removed kind. A new migration drops the tables of a removed part. Old migrations stay.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An ADR records the decision, and docs/design.md, docs/api.md and AGENTS.md describe the machine-only app
- [ ] #2 The app, the frontend and the integration hold no code that only the code harness, the pipeline harness or the knowledge stores use
- [ ] #3 Climate and Occupancy run unchanged on the VM after the deploy
- [ ] #4 mise run check passes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-23: the operator decided that the runner and the client library do not stay in this repository. TASK-261 does that work.
<!-- SECTION:NOTES:END -->
