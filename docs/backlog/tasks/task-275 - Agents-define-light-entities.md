---
id: TASK-275
title: Agents define light entities
status: In Progress
assignee: []
created_date: '2026-12-26 04:16'
updated_date: '2026-12-26 04:21'
labels:
  - machine
  - integration
  - cli
  - web
dependencies: []
references:
  - docs/ha-entities.md
  - docs/link.md
priority: high
type: feature
ordinal: 441000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request of 2026-12-26. A machine agent can make a fan or a thermostat in HA, but no light. A light is an input: a person or an automation controls it in HA, and the agent gets each change and does the work, for example for a lamp that HA does not know or for a group with its own logic.

There is no light output. HA has no feature gate for light.turn_on, so a read-only light would show a control that always fails (the same reason as for climate).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent makes, changes, reads and removes a light through the channel and hagent-cli, on its own device or on a managed device
- [ ] #2 Each colour mode of HA, brightness, the colour temperature range, effects, transition and flash work, or the option table gives the reason why not
- [ ] #3 A change of one field keeps the other fields; waiting changes merge with no lost field; a light that goes on again gets its last brightness and colour
- [ ] #4 The app checks each value and each option and does not trust the integration or the agent
- [ ] #5 An older integration and an older app keep the existing entities working
- [ ] #6 The outputs panel shows a light on a phone, and docs/ha-entities.md, link.md, api.md, design-machine.md and hagent-cli.md describe it
- [ ] #7 A real HA server with the real app and integration proves the light from the action to the inbox item and back
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: entities/light.py (value, patch, action), LightSpec, item field action, merge rule, revision 22 for each item.
2. Integration: light.py, revision 22, tests on HA 2026.10.4, 2026.11.1 and 2026.12.3.
3. hagent-cli: flags of input set, help, tests, docs/hagent-cli.md.
4. Web: types, row, fixtures, help, screenshots.
5. Documents and docs/changes/TASK-275.md.
6. A real HA 2026.12.3 with the real app and integration; also the integration of main (revision 21).
<!-- SECTION:PLAN:END -->
