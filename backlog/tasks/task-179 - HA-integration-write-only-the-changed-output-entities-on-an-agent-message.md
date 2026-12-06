---
id: TASK-179
title: 'HA integration: write only the changed output entities on an agent message'
status: To Do
assignee: []
created_date: '2026-12-06 17:12'
labels: []
dependencies: []
type: bug
ordinal: 222000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
HA logs 'Updating state for sensor... (HagentOutputSensor) took 1.4 seconds'. Each agent message (on_message and hello in runtime.py) sends one dispatcher signal to all hagent entities, about 385. Each entity then writes its state, and each write reads about 10 properties. Each property calls find_output, which scans all outputs and copies a dict, and managed_devices, which copies every device. The work is O(entities x outputs) per message and creates much garbage on a host that is short of memory.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An update for one agent writes only the entities of that agent (per-agent signal or an equivalent filter)
- [ ] #2 An entity whose state and attributes did not change does not write its state
- [ ] #3 Output lookup uses an index that the runtime builds once per snapshot, not a scan per property read
- [ ] #4 Device and name lookups do not copy all devices per call
- [ ] #5 Tests (pytest-homeassistant-custom-component) prove: a message for agent A does not write entities of agent B; an unchanged output does not write; changed outputs still update; availability changes still update all affected entities
- [ ] #6 mypy against HA 2026.11 and both integration test suites pass
- [ ] #7 Changelog fragment changes/TASK-<id>.md
<!-- AC:END -->
