---
id: TASK-64
title: Agent-defined output entities under the agent's device
status: To Do
assignee: []
created_date: '2026-11-26 01:36'
labels:
  - app
  - integration
  - link
dependencies: []
ordinal: 75000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
User request (2026-11-26): agents should be able to define their own output entities, which the hagent integration creates under the HA device of that agent, instead of the user creating input_number / input_text helpers by hand. First use: the Occupancy agent, with one entity for the room and one for the zone of each person and pet (today a single 'Room / Zone' text).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent creates, updates and deletes its own output entities with self tools (kind output: key, name, platform sensor or binary_sensor, unit, device_class, state_class, options for an enum sensor, icon). They appear under the agent's device through the link, with stable unique IDs; changes publish update entries like schedules
- [ ] #2 The agent sets their values with one tool (output.set, several values per call); its own managed outputs are always in scope; no other agent or service can write them; other agents can read them as normal HA entities
- [ ] #3 Rules and handlers can write managed outputs in writes, with the same validation; backtests and shadow runs never write them
- [ ] #4 Values persist in the app and are restored after an app or HA restart; an entity shows unavailable while the link is down
- [ ] #5 Guardrails: a definition limit on the number of managed outputs (default 100), name and key validation, and the scope check; tests prove an out-of-scope or foreign write never reaches HA
- [ ] #6 Link protocol version bump with backwards compatibility; integration tests for create, update, delete and restore; docs (link.md, design, api, ADR)
<!-- AC:END -->
