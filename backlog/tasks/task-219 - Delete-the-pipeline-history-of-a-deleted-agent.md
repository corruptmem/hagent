---
id: TASK-219
title: Delete the pipeline history of a deleted agent
status: To Do
assignee: []
created_date: '2026-12-09 08:51'
labels:
  - app
  - storage
dependencies: []
priority: high
ordinal: 281000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found live 2026-12-09: hagent.db was 12 GB, and 9.2 GB of it was the pipeline turn history (turns 7.6 GB, turn_tool_calls 1.6 GB, about 1 MB per turn) of two agents the operator had deleted (Heating Controller (Old), Occupancy Estimator). Nothing removed it, so every query worked against a 12 GB file on a shared disk: the HA host I/O pressure reached 30%, the UI timed out, the HA backups held the file. The lead removed these rows by hand (turns, turn_tool_calls, turn_compactions, history_entries, history_epochs of the two agents) and ran VACUUM: 2.3 GB. Make it automatic: when an agent is deleted, its pipeline turns, tool calls, compactions and history go (as TASK-66.16 does for code tables); add a retention rule (age and cap per agent) for pipeline turns of live agents; and report the database size in diagnostics with a warning (HA repair issue) above a threshold.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Deleting an agent removes its pipeline turns, turn tool calls, turn compactions and history entries in the background (test)
- [ ] #2 Pipeline turns of live agents have an age and per-agent cap rule with defaults (test)
- [ ] #3 Diagnostics show the database size; a repair issue warns above a threshold (test)
<!-- AC:END -->
