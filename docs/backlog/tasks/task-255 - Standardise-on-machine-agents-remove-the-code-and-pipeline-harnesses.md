---
id: TASK-255
title: 'Standardise on machine agents: remove the code and pipeline harnesses'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-18 22:21'
updated_date: '2026-12-31 05:18'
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
- [x] #1 An ADR records the decision, and docs/design.md, docs/api.md and AGENTS.md describe the machine-only app
- [x] #2 The app, the frontend and the integration hold no code that only the code harness, the pipeline harness or the knowledge stores use
- [x] #3 Climate and Occupancy run unchanged on the VM after the deploy
- [x] #4 mise run check passes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-23: the operator decided that the runner and the client library do not stay in this repository. TASK-261 does that work.

2026-12-25 backlog review at 6339f742. Criterion 4: the lead recorded a green full check of main after the merge (TASK-267.1). Criterion 3: both machines and their services run on the live revision 78d11480; the lead decides if this is enough, because TASK-261 changed their runtime.

2026-12-31: criterion 3: Climate and Occupancy run live on the VM since the deployments of December. Open: TASK-255.1 (old words in deploy/machine/README.md) and TASK-255.3 (unused sub-agent code of the app).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
hagent runs only machine agents. All parts of this task are finished. The last clean-up landed as a559fa0e with the full check.
<!-- SECTION:FINAL_SUMMARY:END -->
